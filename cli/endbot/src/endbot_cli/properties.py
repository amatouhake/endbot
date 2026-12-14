"""``server.properties`` parsing, the safety-invariant check, and a
round-trip-preserving editor.

``edit_properties`` (used by ``endbot setup``, docs/INSTALL.md, "New server")
changes only the requested keys: comments, blank lines, ordering, key text,
separators, and the line endings of untouched lines are preserved byte for
byte, so editing an existing server's ``server.properties`` never disturbs
anything the operator wrote.

NOTE: the parser and ``REQUIRED_PROPERTIES`` check are duplicated from
``scripts/preflight.py`` on purpose so the CLI package has no repo-level
dependencies and the script keeps working standalone. A later task should make
``scripts/preflight.py`` a thin wrapper (or remove it) and delete this copy.
"""

from __future__ import annotations

import codecs
import ipaddress
import re
from collections.abc import Mapping
from pathlib import Path

from endbot_cli.config import DEFAULT_TRANSPORT, TRANSPORTS

REQUIRED_PROPERTIES = {
    "online-mode": "true",
    "allow-cheats": "false",
}


class PreflightError(ValueError):
    pass


def parse_properties(path: Path) -> dict[str, str]:
    properties: dict[str, str] = {}
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise PreflightError(f"{path}:{line_number}: expected key=value")
        key, value = (part.strip() for part in line.split("=", 1))
        if not key:
            raise PreflightError(f"{path}:{line_number}: empty property name")
        if key in properties:
            raise PreflightError(f"{path}:{line_number}: duplicate property {key!r}")
        properties[key] = value
    return properties


def verify_server_properties(path: Path) -> list[str]:
    properties = parse_properties(path)
    messages: list[str] = []
    for key, expected in REQUIRED_PROPERTIES.items():
        if key not in properties:
            raise PreflightError(f"required property {key!r} is missing")
        actual = properties[key].lower()
        if actual != expected:
            raise PreflightError(f"{key} must be {expected}, found {properties[key]!r}")
        messages.append(f"PASS {key}={expected}")
    return messages


def verify_runtime_properties(path: Path, transport: str = DEFAULT_TRANSPORT) -> list[str]:
    """Validate the Bot transport and any legacy BDS ``transport`` key.

    BDS 1.26.70 removed the ``transport`` setting together with RakNet: the server is
    NetherNet-only whether the key is present or not. Instances adopted or updated from an
    older BDS often still carry ``transport=nethernet``; accept that as inert, but refuse a
    stale contradictory value so the operator removes it deliberately.
    """
    if transport not in TRANSPORTS:
        raise PreflightError(f"unsupported Endbot transport {transport!r}; Endbot and BDS 1.26.70 are NetherNet-only")
    properties = parse_properties(path)
    actual = properties.get("transport")
    if actual is None:
        return ["PASS no legacy transport line"]
    if actual.lower() != transport:
        raise PreflightError(
            f"legacy transport must be absent or {transport}, found {actual!r}; "
            f"remove the legacy transport line from {path} (BDS 1.26.70 no longer reads it)"
        )
    return [f"PASS legacy transport={transport} (inert in BDS 1.26.70)"]


def direct_signalling_bind_problem(properties: Mapping[str, str]) -> str | None:
    """Whether ``server-ip`` puts BDS 1.26.70's TCP signalling listener outside IPv4 loopback.

    BDS 1.26.70 uses ``server-ip`` only for that HTTP listener. Endbot's direct
    NetherNet signalling is deliberately IPv4-loopback-only, so an empty, wildcard or
    127.0.0.1 bind works and a bind to one LAN/public interface or to IPv6-only
    loopback does not. ``lan`` signalling does not use the HTTP listener and is the
    operator's alternative.
    """

    raw = properties.get("server-ip")
    if raw is None or raw == "":
        return None
    value = raw
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return (
            f"server-ip {raw!r} is not a raw IPv4 or IPv6 address; BDS 1.26.70 uses it as the TCP "
            "signalling bind. Clear it, or use 127.0.0.1 or a wildcard address, for direct NetherNet signalling"
        )
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    effective = mapped or address
    if effective.is_unspecified or effective == ipaddress.IPv4Address("127.0.0.1"):
        return None
    return (
        f"server-ip {raw!r} binds the BDS TCP signalling listener away from loopback; direct NetherNet "
        "signalling uses 127.0.0.1. Clear server-ip, use 127.0.0.1 or a wildcard address, or set "
        "nethernet-signalling = 'lan' in endbot.toml"
    )


_LINE_ENDING = re.compile(r"(\r\n|\n|\r)$")


def _split_ending(line: str) -> tuple[str, str]:
    match = _LINE_ENDING.search(line)
    if match is None:
        return line, ""
    return line[: match.start()], match.group(1)


def edit_properties(path: Path, updates: Mapping[str, str]) -> list[str]:
    """Set ``updates`` in a ``.properties`` file, preserving everything else.

    Round-trip preserving: a line whose key is not updated is emitted exactly as
    it was read (comments included); an updated line keeps its key text and
    separator and only replaces the value. Missing keys are appended at the end.
    A missing file is created holding just the requested keys. The file is only
    rewritten when something actually changes.

    Returns one message per requested key describing what happened.
    """

    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = None
    if raw is None:
        text, had_bom = "", False
    else:
        had_bom = raw.startswith(codecs.BOM_UTF8)
        text = raw.decode("utf-8-sig")
    lines = text.splitlines(keepends=True)

    messages: list[str] = []
    changed: dict[str, str] = {}
    for index, line in enumerate(lines):
        body, ending = _split_ending(line)
        stripped = body.strip()
        if not stripped or stripped.startswith(("#", "!")) or "=" not in body:
            continue
        key = body.split("=", 1)[0].strip()
        if key not in updates or key in changed:
            continue
        wanted = updates[key]
        old = body.split("=", 1)[1]
        if old.strip() == wanted:
            changed[key] = wanted
            messages.append(f"{key}={wanted} already set")
            continue
        leading = re.match(r"\s*", old).group(0)
        lines[index] = body[: body.index("=") + 1] + leading + wanted + ending
        changed[key] = wanted
        messages.append(f"set {key}={wanted} (was {old.strip()!r})")

    appended: list[str] = []
    for key, wanted in updates.items():
        if key in changed:
            continue
        appended.append(f"{key}={wanted}\n")
        messages.append(f"added {key}={wanted} (was missing)")

    new_text = "".join(lines)
    if appended and new_text and not new_text.endswith(("\n", "\r")):
        new_text += "\n"
    new_text += "".join(appended)

    if new_text != text or raw is None:
        payload = new_text.encode("utf-8")
        if had_bom:
            payload = codecs.BOM_UTF8 + payload
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return messages
