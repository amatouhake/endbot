"""Read-only health checks for one Endbot instance (docs/OPERATIONS.md, "Checking health").

Every check prints one ``PASS`` / ``WARN`` / ``FAIL`` / ``SKIP`` line and
configuration, policy and world data are never changed. Live queries use transient IPC files.
Exit code is 0 when no check FAILs and 1 otherwise;
WARN marks items the operator must act on (for example a pending controller)
but that do not violate a safety invariant.
"""

from __future__ import annotations

import importlib.metadata
import json
import math
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from endbot_cli.allowlist import AllowlistError, entry_matches, read_allowlist
from endbot_cli.compat import tomllib
from endbot_cli.config import ConfigError, EndbotConfig, load_config
from endbot_cli.configgen import BDS_DEFAULT_LEVEL_NAME
from endbot_cli.control_client import RuntimeControlClient, RuntimeControlError
from endbot_cli.controllers import ControllersError, ControllerState, load_controllers
from endbot_cli.instance import InstancePaths
from endbot_cli.leveldat import LevelDatError, parse_level_dat
from endbot_cli.lock import LockData, LockError, bds_versions_match, load_lock
from endbot_cli.netcheck import loopback_tcp_port_problem
from endbot_cli.properties import (
    PreflightError,
    direct_signalling_bind_problem,
    parse_properties,
    verify_runtime_properties,
    verify_server_properties,
)
from endbot_cli.secret_permissions import broad_grants, posix_fix, posix_mode, read_dacl_entries, windows_fix

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"
SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class CheckResult:
    status: str
    name: str
    message: str

    def line(self) -> str:
        return f"{self.status} {self.name}: {self.message}"


@dataclass(frozen=True, slots=True)
class DoctorContext:
    paths: InstancePaths
    live: bool = False
    timeout: float = 5.0
    installed_endstone_version: Callable[[], str | None] | None = None
    lock: LockData = field(default_factory=load_lock)

    def endstone_version(self) -> str | None:
        if self.installed_endstone_version is not None:
            return self.installed_endstone_version()
        return detect_endstone_version()


def detect_endstone_version() -> str | None:
    """Installed ``endstone`` distribution version, or None when not installed."""

    try:
        return importlib.metadata.version("endstone")
    except importlib.metadata.PackageNotFoundError:
        return None


def check_config(paths: InstancePaths) -> tuple[CheckResult, EndbotConfig | None]:
    try:
        config = load_config(paths.endbot_toml)
    except ConfigError as error:
        return CheckResult(FAIL, "config", str(error)), None
    return CheckResult(PASS, "config", f"{paths.endbot_toml} loads"), config


def check_server_dir(config: EndbotConfig, paths: InstancePaths) -> tuple[CheckResult, Path | None]:
    server = config.server.resolve(paths.root)
    if not server.is_dir():
        return (
            CheckResult(
                FAIL,
                "server-dir",
                f"{server} does not exist; fix key 'server.path' in {paths.endbot_toml} or run `endbot setup`",
            ),
            None,
        )
    return CheckResult(PASS, "server-dir", f"{server} exists"), server


def check_server_properties(
    server: Path, transport: str = "nethernet", signalling: str | None = None
) -> tuple[CheckResult, dict[str, str] | None]:
    name = "server-properties"
    properties_path = server / "server.properties"
    try:
        properties = parse_properties(properties_path)
    except FileNotFoundError:
        return (
            CheckResult(
                FAIL,
                name,
                f"{properties_path} is missing; restore it or run `endbot setup` (it writes the safety defaults)",
            ),
            None,
        )
    except (PreflightError, OSError) as error:
        return (
            CheckResult(
                FAIL,
                name,
                f"{error}; fix {properties_path} "
                "(required: online-mode=true, allow-cheats=false; no contradictory legacy transport line)",
            ),
            None,
        )
    try:
        verify_server_properties(properties_path)
    except PreflightError as error:
        return (
            CheckResult(
                FAIL,
                name,
                f"{properties_path}: {error}; set online-mode=true and allow-cheats=false (safety invariants)",
            ),
            properties,
        )
    try:
        runtime_messages = verify_runtime_properties(properties_path, transport)
    except PreflightError as error:
        return (
            CheckResult(
                FAIL,
                name,
                f"{properties_path}: {error}",
            ),
            properties,
        )
    if signalling == "direct":
        bind_problem = direct_signalling_bind_problem(properties)
        if bind_problem is not None:
            return (
                CheckResult(FAIL, name, f"{properties_path}: {bind_problem}"),
                properties,
            )
    transport_message = runtime_messages[0].removeprefix("PASS ")
    return (
        CheckResult(PASS, name, f"online-mode=true, allow-cheats=false, {transport_message} in {properties_path}"),
        properties,
    )


def check_world(server: Path, properties: dict[str, str] | None) -> CheckResult:
    name = "world"
    if properties is None:
        return CheckResult(SKIP, name, "server.properties is unreadable")
    # A missing level-name is valid BDS: the server uses the default world,
    # and configgen resolves the same default when locating level.dat.
    level_name = properties.get("level-name") or BDS_DEFAULT_LEVEL_NAME
    level_dat = server / "worlds" / level_name / "level.dat"
    if not level_dat.is_file():
        if level_dat.parent.is_dir():
            return CheckResult(
                FAIL,
                name,
                f"{level_dat} is missing but {level_dat.parent} exists; "
                "config generation falls back to the directory name and discovery may miss the server; "
                "restore level.dat from a backup or remove the incomplete world directory",
            )
        return CheckResult(SKIP, name, f"{level_dat} does not exist yet; world history is checked after world creation")
    try:
        summary = parse_level_dat(level_dat.read_bytes())
    except (LevelDatError, OSError) as error:
        return CheckResult(FAIL, name, f"{error}; restore the world from a backup before certifying it")
    unsafe = summary.unsafe_flags()
    if unsafe:
        return CheckResult(
            FAIL,
            name,
            f"{level_dat} has achievement-disabling history ({', '.join(unsafe)}); Endbot does not change world flags",
        )
    details = f"{level_dat}: no creative/experiment history"
    if summary.game_type is not None:
        details += f", GameType={summary.game_type}"
    if summary.cheats_enabled:
        return CheckResult(WARN, name, f"{details}, but cheatsEnabled is set")
    if summary.game_type not in (None, 0):
        return CheckResult(WARN, name, f"{details}, but GameType is not survival (0)")
    if summary.other_experiment_keys:
        return CheckResult(
            WARN,
            name,
            f"{details}, but unknown experiment keys are recorded: {', '.join(summary.other_experiment_keys)}",
        )
    return CheckResult(PASS, name, details)


def check_capacity(config: EndbotConfig, paths: InstancePaths, properties: dict[str, str] | None) -> CheckResult:
    """Report the Bot slot budget: max-players minus the slots kept for players.

    The limits come from ``[limits]`` in endbot.toml, which ``endbot start`` generates into
    endbotd.toml; load_config has already rejected non-integer or negative values.
    """

    name = "capacity"
    if properties is None:
        return CheckResult(SKIP, name, "server.properties is unreadable")
    raw = properties.get("max-players", "10")
    try:
        max_players = int(raw)
    except (TypeError, ValueError):
        return CheckResult(WARN, name, f"max-players={raw!r} is not an integer; Bot capacity is unchecked")
    max_bots = config.limits.max_bots
    reserved = config.limits.reserved_player_slots
    per_controller = config.limits.max_bots_per_controller
    if max_bots == 0 and reserved == 0 and per_controller == 0:
        return CheckResult(
            WARN,
            name,
            f"no Bot limit and no reserved slots in [limits] of {paths.endbot_toml}; "
            f"a controller can fill all {max_players} slots",
        )
    room = max_players - reserved
    if room <= 0:
        return CheckResult(
            WARN,
            name,
            f"max-players={max_players} with reserved-player-slots={reserved} leaves no slot for a Bot",
        )
    if max_bots > room:
        return CheckResult(
            WARN,
            name,
            f"max-bots={max_bots} cannot apply: {max_players} slots minus {reserved} reserved = {room}",
        )
    budget = f"at most {max_bots} Bots" if max_bots > 0 else f"Bots up to {room}"
    if per_controller > 0:
        budget += f", at most {per_controller} per controller"
    return CheckResult(PASS, name, f"{max_players} slots, {reserved} reserved for players, {budget}")


def check_bds_version(server: Path, lock: LockData) -> CheckResult:
    name = "bds-version"
    version_file = server / "version.txt"
    try:
        found = version_file.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        return CheckResult(
            FAIL,
            name,
            f"{version_file} is missing; Endstone treats a server without version.txt as older than supported and "
            "would re-download BDS and the vanilla packs over the existing ones "
            '(docs/INSTALL.md, "Adopting an existing server"); '
            "restore version.txt or run `endbot setup` before ever starting the server",
        )
    except OSError as error:
        return CheckResult(FAIL, name, f"{version_file} cannot be read: {error}; fix the file permissions")
    if not found:
        return CheckResult(FAIL, name, f"{version_file} is empty; write the installed BDS version into it")
    try:
        matches = bds_versions_match(found, lock.bds_version)
    except LockError as error:
        return CheckResult(FAIL, name, f"{version_file} {error}; restore it to the installed BDS version")
    if not matches:
        return CheckResult(
            FAIL,
            name,
            f"{version_file} says {found!r} but endstone.lock locks {lock.bds_version!r}; "
            "run `endbot update` to move to the locked pair (never let Endstone re-download BDS during start)",
        )
    return CheckResult(PASS, name, f"{version_file} says {found!r}, matching locked BDS {lock.bds_version!r}")


def check_endstone_version(context: DoctorContext) -> CheckResult:
    name = "endstone-version"
    installed = context.endstone_version()
    if installed is None:
        return CheckResult(
            FAIL,
            name,
            f"the endstone distribution is not installed; install locked {context.lock.endstone_package_version!r}",
        )
    if installed != context.lock.endstone_package_version:
        return CheckResult(
            FAIL,
            name,
            f"installed endstone {installed!r} does not match locked {context.lock.endstone_package_version!r}; "
            "install the locked package",
        )
    return CheckResult(PASS, name, f"installed endstone {installed!r} matches the lock")


def check_local_bot_auth(server: Path, paths: InstancePaths) -> CheckResult:
    name = "local-bot-auth"
    try:
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import load_pem_private_key, load_pem_public_key
    except ImportError as error:  # pragma: no cover - cryptography is a hard dependency
        return CheckResult(FAIL, name, f"cryptography is not installed ({error}); reinstall the endbot CLI package")

    endstone_toml = server / "endstone.toml"
    try:
        document = tomllib.loads(endstone_toml.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CheckResult(
            FAIL,
            name,
            f"{endstone_toml} is missing; create it with [local-bot-auth] (generated on every start) "
            "or run `endbot setup`",
        )
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return CheckResult(FAIL, name, f"{endstone_toml} cannot be parsed: {error}; fix or regenerate it")

    section = document.get("local-bot-auth")
    if not isinstance(section, dict):
        return CheckResult(
            FAIL,
            name,
            f"key '[local-bot-auth]' is missing from {endstone_toml}; add it "
            '(docs/OPERATIONS.md, "Generated files")',
        )
    if section.get("enabled") is not True:
        return CheckResult(
            FAIL,
            name,
            f"key 'local-bot-auth.enabled' in {endstone_toml} must be true (found {section.get('enabled')!r}); "
            "set enabled = true to allow local Bots",
        )
    key_file = section.get("public-key-file")
    if not isinstance(key_file, str) or not key_file:
        return CheckResult(
            FAIL,
            name,
            f"key 'local-bot-auth.public-key-file' in {endstone_toml} must be a non-empty string path "
            "to owner-public.pem",
        )
    public_path = Path(key_file)
    if not public_path.is_absolute():
        public_path = endstone_toml.parent / public_path
    try:
        public_key = load_pem_public_key(public_path.read_bytes())
    except FileNotFoundError:
        return CheckResult(FAIL, name, f"{public_path} does not exist; point 'public-key-file' at owner-public.pem")
    except (OSError, ValueError) as error:
        return CheckResult(
            FAIL, name, f"{public_path} cannot be loaded as a PEM public key: {error}; regenerate the key pair"
        )
    if not isinstance(public_key, ec.EllipticCurvePublicKey) or public_key.curve.name != "secp384r1":
        return CheckResult(
            FAIL, name, f"{public_path} is not an EC P-384 public key; generate the owner key pair again"
        )

    try:
        private_bytes = paths.owner_private_key.read_bytes()
    except FileNotFoundError:
        return CheckResult(
            WARN,
            name,
            f"[local-bot-auth] is enabled with a P-384 key ({public_path}), but {paths.owner_private_key} is missing; "
            "key match is not verified",
        )
    except OSError as error:
        return CheckResult(FAIL, name, f"{paths.owner_private_key} cannot be read: {error}; fix the file permissions")
    try:
        private_key = load_pem_private_key(private_bytes, password=None)
    except (ValueError, TypeError) as error:
        return CheckResult(
            FAIL, name, f"{paths.owner_private_key} cannot be loaded as a PEM private key: {error}; restore it"
        )
    if not isinstance(private_key, ec.EllipticCurvePrivateKey):
        return CheckResult(
            FAIL, name, f"{paths.owner_private_key} is not an EC private key; restore the owner key pair"
        )
    if private_key.public_key().public_numbers() != public_key.public_numbers():
        return CheckResult(
            FAIL,
            name,
            f"{public_path} does not match {paths.owner_private_key}; restore the pair or regenerate both keys",
        )
    return CheckResult(PASS, name, f"enabled, {public_path} is a P-384 key matching {paths.owner_private_key}")


_WEB_ORIGIN = re.compile(r"(https://[a-z0-9.-]+(:(?!443$)[0-9]{1,5})?|http://localhost(:(?!80$)[0-9]{1,5})?)")


def local_web_origin(port: int) -> str:
    return "http://localhost" if port == 80 else f"http://localhost:{port}"


def _saved_controller_rows(config: EndbotConfig, paths: InstancePaths, state: ControllerState,
                           server: Path | None) -> list[dict]:
    """The offline effective-controller rows: the saved configuration the next endbotd start applies."""

    from endbot_cli.controller_status import load_policy, saved_report

    policy = load_policy(paths.state_controllers.parent / "controller-policy.json")
    legacy = {}
    if server is not None:
        error, document = _load_plugin_config(server)
        if error is not None:
            raise ControllersError("cannot read legacy authorization from plugin config")
        if document is not None:
            legacy = document.get("authorization", {})
    return saved_report(config.controllers.gamertags, state, policy, legacy)


def _local_web_bundle_check(paths: InstancePaths) -> tuple[str, str]:
    """Resolve the bundle exactly as endbotd does; an unavailable resolver is a limitation of this CLI."""

    bundle_directory = None
    error, document = _load_endbotd_config(paths)
    if error is None and isinstance(document, dict) and isinstance(document.get("web"), dict):
        configured = document["web"].get("bundle-directory")
        if isinstance(configured, str) and configured:
            bundle_directory = configured
    try:
        from endbotd.web_assets import WebBundleError, resolve_bundle
    except (ImportError, OSError) as error:
        return WARN, f"the web bundle cannot be checked because endbotd.web_assets cannot be imported ({error})"
    try:
        resolve_bundle(paths.state_generated, bundle_directory)
    except WebBundleError as error:
        return FAIL, str(error)
    return PASS, "the web bundle resolves"


def _local_web_access_check(config: EndbotConfig, paths: InstancePaths, server: Path | None) -> tuple[str, str]:
    try:
        state = load_controllers(paths.state_controllers)
        rows = _saved_controller_rows(config, paths, state, server)
    except (ControllersError, OSError, ValueError, TypeError, KeyError) as error:
        return WARN, f"controllers cannot be checked offline: {error}"
    able = [row for row in rows if row["state"] in ("allowed", "conditional")]
    if able:
        count = f"{len(able)} controller{'s' if len(able) != 1 else ''}"
        return PASS, f"{count} can sign in with the saved configuration"
    return WARN, "no controller can sign in with the saved configuration for next start"


def _check_local_web(context: DoctorContext, config: EndbotConfig, paths: InstancePaths,
                     server: Path | None) -> CheckResult:
    """Offline localhost-mode checks, then the listener itself with --live."""

    name = "web"
    origin = local_web_origin(config.web.local_port)
    findings: list[tuple[str, str]] = []

    from endbot_cli.runstate import RUNNING, inspect_supervisor

    if inspect_supervisor(paths.state_run).status == RUNNING:
        findings.append((PASS, "the port check is skipped while Endbot is running"))
    else:
        problem = loopback_tcp_port_problem(config.web.local_port)
        findings.append((FAIL, problem) if problem else (PASS, "the local port is free"))
    findings.append(_local_web_bundle_check(paths))
    findings.append(_local_web_access_check(config, paths, server))

    problems = [(status, message) for status, message in findings if status in (WARN, FAIL)]
    if problems:
        status = FAIL if any(item[0] == FAIL for item in problems) else WARN
        return CheckResult(status, name, f"{origin}: " + "; ".join(message for _status, message in problems))
    if not context.live:
        details = "; ".join(message for _status, message in findings)
        return CheckResult(PASS, name, f"{origin}: {details}; `endbot doctor --live` checks the listener")

    from endbot_cli.endbotd_client import EndbotdError, web_request

    try:
        result = web_request(paths.state_run, paths.endbotd_token, config.endbotd.link_port, "status", timeout=5)
    except (OSError, EndbotdError) as error:
        return CheckResult(WARN, name, f"cannot ask endbotd about the local web: {error}")
    return CheckResult(PASS if result.get("linked") else FAIL, name, result["messages"][0])


def check_web(context: DoctorContext, config: EndbotConfig, paths: InstancePaths,
              server: Path | None = None) -> CheckResult:
    """Cloudflare settings or localhost offline checks, then endbotd's web state with --live (docs/WEB.md)."""
    name = "web"
    if not config.web.enabled:
        return CheckResult(SKIP, name, "the web is off")
    if config.web.local:
        return _check_local_web(context, config, paths, server)
    if not config.web.origin:
        return CheckResult(WARN, name, "[web] enabled but no origin; run `endbot web deploy`")
    if not _WEB_ORIGIN.fullmatch(config.web.origin):
        # The rule endbotd applies: it keeps the web off otherwise.
        return CheckResult(FAIL, name, f"[web] origin {config.web.origin!r} must be exactly https://host, lowercase; "
                                       "run `endbot web deploy`")
    key = paths.state_secrets / "web-link.key"
    if not key.is_file() or key.is_symlink():
        return CheckResult(FAIL, name, f"{key} is missing or not a regular file; run `endbot web deploy`")
    if not context.live:
        return CheckResult(PASS, name, f"origin {config.web.origin}; `endbot doctor --live` checks the link")
    from endbot_cli.endbotd_client import EndbotdError, web_request

    try:
        result = web_request(paths.state_run, paths.endbotd_token, config.endbotd.link_port, "status", timeout=5)
    except (OSError, EndbotdError) as error:
        return CheckResult(WARN, name, f"cannot ask endbotd about the link: {error}")
    # The message names a protocol mismatch and its fix.
    return CheckResult(PASS if result.get("linked") else FAIL, name, result["messages"][0])


def check_trusted_site(config: EndbotConfig, paths: InstancePaths) -> CheckResult:
    """[web.trusted-site] (docs/WEB.md P12): a broken section keeps the site off, so the operator should know."""
    name = "web-trusted-site"
    site = config.web.trusted_site
    if not site or site.get("enabled") is not True:
        return CheckResult(SKIP, name, "the trusted site is off")
    if config.web.local:
        return CheckResult(WARN, name, "the trusted site is ignored in localhost mode")
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    if site.get("mode") not in ("link", "sign-in"):
        return CheckResult(FAIL, name, f"mode must be link or sign-in, found {site.get('mode')!r}")
    if not isinstance(site.get("name"), str) or not site["name"]:
        return CheckResult(FAIL, name, "name is missing; it is shown on the sign-in button")
    for key in ("issuer", "start-url"):
        try:
            parts = urlsplit(site[key]) if isinstance(site.get(key), str) else None
        except ValueError:
            parts = None
        if parts is None or parts.scheme != "https" or not parts.hostname:
            return CheckResult(FAIL, name, f"{key} must be an https:// URL")
    issuer = site["issuer"]
    try:
        port = urlsplit(issuer).port
    except ValueError:
        port = -1
    origin = f"https://{urlsplit(issuer).hostname}" + (f":{port}" if port not in (None, 443) else "")
    if not issuer.isascii() or issuer != origin:
        # What a browser sends as Origin; anything else would refuse every sign-in.
        return CheckResult(FAIL, name, "issuer must be exactly the site's origin: lowercase, with no path or "
                                       f"trailing slash, found {issuer!r}")
    entries = site.get("keys")
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        return CheckResult(FAIL, name, "keys must list 1 or 2 keys")
    kids = set()
    for entry in entries:
        kid, file = (entry.get("kid"), entry.get("public-key-file")) if isinstance(entry, dict) else (None, None)
        if not isinstance(kid, str) or not kid or not isinstance(file, str) or not file:
            return CheckResult(FAIL, name, "each key needs kid and public-key-file")
        if kid in kids:
            return CheckResult(FAIL, name, f"kid {kid} is listed twice")
        kids.add(kid)
        path = Path(file) if Path(file).is_absolute() else paths.root / file
        try:
            key = load_pem_public_key(path.read_bytes())
        except (OSError, ValueError, TypeError) as error:
            return CheckResult(FAIL, name, f"key {kid} cannot be read from {path}: {error}")
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP384R1):
            return CheckResult(FAIL, name, f"key {kid} in {path} must be a P-384 public key")
    off = "" if config.web.enabled and config.web.origin else "; [web] is not enabled and deployed, so it stays off"
    return CheckResult(WARN if off else PASS, name,
                       f"trusted site {site['name']!r}, mode {site['mode']}, {len(kids)} keys{off}")


def check_ask(config: EndbotConfig, paths: InstancePaths) -> CheckResult:
    """Offline /botask readiness; the key contents are never read and no network call is made."""

    name = "ask"

    def result(status: str, message: str) -> CheckResult:
        if config.ask.debug_log:
            warning = ("debug-log is on: sentences and model answers are written "
                       "to the local log")
            return CheckResult(WARN, name, f"{message}; {warning}")
        return CheckResult(status, name, message)

    if not config.ask.enabled:
        return result(PASS, "disabled")

    key = paths.ask_key
    if not key.is_file():
        return result(WARN, "enabled but no API key; run `endbot ask set-key`")
    if not config.scripting.enabled:
        return result(WARN, "/botask runs the built-in chain script, so scripting must be enabled")
    try:
        mode = os.stat(key, follow_symlinks=False).st_mode
    except (OSError, ValueError) as error:
        return result(WARN, f"{key} cannot be inspected ({error}); its permissions could not be checked")
    if not stat.S_ISLNK(mode):
        inspect = _windows_secret_problem if os.name == "nt" else _posix_secret_problem
        problem = inspect(key)
        if problem is not None:
            return result(WARN, problem)
    confirm_below = f"{config.ask.confirm_below:g}"
    if config.ask.mode == "llm":
        message = (
            f"enabled, mode llm, model {config.ask.llm_model}, fallback model {config.ask.model}, "
            f"confirm below {confirm_below}"
        )
    else:
        message = f"enabled, mode decision, model {config.ask.model}, confirm below {confirm_below}"
    return result(PASS, message)


def check_control_token(paths: InstancePaths) -> CheckResult:
    name = "control-token"
    try:
        token = paths.control_token.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return CheckResult(
            FAIL,
            name,
            f"{paths.control_token} is missing; the runtime creates it on first start "
            '(docs/OPERATIONS.md, "Directory layout")',
        )
    except (OSError, UnicodeDecodeError) as error:
        return CheckResult(FAIL, name, f"{paths.control_token} cannot be read: {error}; fix the file permissions")
    if len(token) < 32:
        return CheckResult(
            FAIL, name, f"{paths.control_token} holds only {len(token)} characters; at least 32 are required"
        )
    return CheckResult(PASS, name, f"{paths.control_token} is present and readable ({len(token)} characters)")


def check_grant_revisions(paths: InstancePaths) -> CheckResult:
    """``state/grant-revisions.json`` (docs/ENDBOTD.md P4); endbotd refuses to start when it is corrupt."""

    from uuid import UUID

    name = "grant-revisions"
    path = paths.state_controllers.parent / "grant-revisions.json"
    remedy = "endbotd will not start; stop Endbot and delete it, which safely resets every revision to 0"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CheckResult(PASS, name, "no revocations recorded; every grant revision is 0")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return CheckResult(FAIL, name, f"{path} cannot be read ({error}); {remedy}")
    entries = document.get("revisions", {}) if isinstance(document, dict) else None
    try:
        valid = (
            document.get("version") == 1
            and not set(document) - {"version", "revisions"}
            and isinstance(entries, dict)
            and len({str(UUID(key)) for key in entries}) == len(entries)
            and all(type(value) is int and value >= 1 for value in entries.values())
        )
    except (AttributeError, ValueError):
        valid = False
    if not valid:
        return CheckResult(FAIL, name, f"{path} is not a version 1 grant revisions file; {remedy}")
    count = f"{len(entries)} revoked identit{'y' if len(entries) == 1 else 'ies'}"
    return CheckResult(PASS, name, f"{path} records {count}")


def _is_xuid_key(value: object) -> bool:
    """Mirror ``endbot_core.enrollment._is_xuid`` so the CLI stays independent of the core package."""

    return isinstance(value, str) and value.isascii() and value.isdecimal() and value != "0"


def check_controller_roles(paths: InstancePaths) -> CheckResult:
    """``state/controller-roles.json`` (BOT-024 3a); endbotd refuses to start when it is corrupt."""

    name = "controller-roles"
    path = paths.state_controllers.parent / "controller-roles.json"
    remedy = "endbotd will not start; stop Endbot and delete it, which makes every controller a scripter again"
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CheckResult(PASS, name, "no roles recorded; every controller is a scripter")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return CheckResult(FAIL, name, f"{path} cannot be read ({error}); {remedy}")
    entries = document.get("roles", {}) if isinstance(document, dict) else None
    pending = document.get("pending", {}) if isinstance(document, dict) else None
    valid = (
        isinstance(document, dict)
        and document.get("version") == 1
        and not set(document) - {"version", "roles", "pending"}
        and isinstance(entries, dict)
        and all(_is_xuid_key(key) and role in ("scripter", "controller") for key, role in entries.items())
        and isinstance(pending, dict)
        and all(
            isinstance(key, str) and 0 < len(key) <= 256 and key.isprintable()
            and role in ("scripter", "controller")
            for key, role in pending.items()
        )
    )
    if not valid:
        return CheckResult(FAIL, name, f"{path} is not a version 1 controller roles file; {remedy}")
    count = f"{len(entries)} role{'s' if len(entries) != 1 else ''}"
    if pending:
        count += f" and {len(pending)} pending"
    return CheckResult(PASS, name, f"{path} records {count}")


def check_ownership(paths: InstancePaths) -> CheckResult:
    """``state/ownership.json`` (BOT-024 4a); endbotd refuses to start when it is corrupt."""

    from uuid import UUID

    name = "ownership"
    path = paths.state_controllers.parent / "ownership.json"
    remedy = "endbotd will not start; stop Endbot and delete it, which makes every Bot and Group unowned and shared"

    def valid_identity(key) -> bool:
        if not isinstance(key, str):
            return False
        try:
            UUID(key)
        except ValueError:
            return False
        return True

    def valid_owner(value) -> bool:
        return (
            isinstance(value, str)
            and 0 < len(value) <= 128
            and value.startswith(("xuid:", "player:"))
            and value not in ("xuid:", "player:")
        )

    def valid_entry(value) -> bool:
        return (
            isinstance(value, dict)
            and not set(value) - {"owner", "ownerName", "visibility"}
            and valid_owner(value.get("owner"))
            and (
                value.get("ownerName") is None
                or (isinstance(value.get("ownerName"), str) and len(value["ownerName"]) <= 64)
            )
            and value.get("visibility") in ("shared", "private")
        )

    def valid_entries(table) -> bool:
        if not isinstance(table, dict):
            return False
        identities = []
        for key, value in table.items():
            if not valid_identity(key) or not valid_entry(value):
                return False
            identities.append(str(UUID(key)))
        return len(set(identities)) == len(identities)

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return CheckResult(PASS, name, "no owners recorded; every Bot and Group is shared")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return CheckResult(FAIL, name, f"{path} cannot be read ({error}); {remedy}")
    try:
        valid = (
            isinstance(document, dict)
            and document.get("version") == 1
            and not set(document) - {"version", "bots", "groups"}
            and valid_entries(document.get("bots", {}))
            and valid_entries(document.get("groups", {}))
        )
        bots, groups = document.get("bots", {}), document.get("groups", {})
    except (AttributeError, TypeError, ValueError):
        valid = False
        bots, groups = {}, {}
    if not valid:
        return CheckResult(FAIL, name, f"{path} is not a version 1 ownership file; {remedy}")
    count = (f"{len(bots)} Bot{'s' if len(bots) != 1 else ''} and "
             f"{len(groups)} Group{'s' if len(groups) != 1 else ''}")
    return CheckResult(PASS, name, f"{path} records {count}")


def _valid_trigger_owner(value) -> bool:
    """Mirror ``endbot_core.trigger_store`` so the CLI stays independent of the core package."""

    if not isinstance(value, str) or not 0 < len(value) <= 128:
        return False
    if value == "console":
        return True
    if value.startswith("xuid:"):
        return value[5:].isascii() and value[5:].isdecimal()
    if value.startswith("player:"):
        try:
            from uuid import UUID

            UUID(value[7:])
        except (TypeError, ValueError):
            return False
        return True
    return False


def _trigger_json_safe(value) -> bool:
    if value is None or type(value) in (bool, int, str):
        return True
    if type(value) is float:
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_trigger_json_safe(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _trigger_json_safe(item) for key, item in value.items())
    return False


def _independent_trigger_statuses(path: Path) -> list[str]:
    """Read ``triggers.json`` without the core package, applying the store's rules."""

    if path.is_symlink():
        raise ValueError("the file must not be a symlink")
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("the file is not an object")  # noqa: TRY004 - persisted JSON schema validation
    if set(document) - {"schemaVersion", "triggers"}:
        raise ValueError("the file has an unknown field")
    if type(document.get("schemaVersion")) is not int or document["schemaVersion"] != 1:
        raise ValueError("schemaVersion must be 1")
    rows = document.get("triggers")
    if not isinstance(rows, list):
        raise ValueError("triggers must be a list")  # noqa: TRY004 - persisted JSON schema validation
    fields = {
        "name", "owner", "ownerName", "visibility", "kind", "filter", "script", "arguments",
        "approved", "status", "reason", "policy", "stats",
    }
    policy_fields = {"concurrency": ("skip", "queue", "parallel"), "cooldown": (0, 72000),
                     "startsPerMinute": (1, 60), "queue": (1, 16)}
    stats_fields = {"starts", "missed", "skipped", "lastStart", "lastGap", "lastError"}
    statuses: list[str] = []
    keys = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError(f"trigger {index} has missing or unknown fields")
        name, owner = row["name"], row["owner"]
        if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9_-]{1,32}", name) is None:
            raise ValueError(f"trigger {index} has an invalid name")
        if not _valid_trigger_owner(owner):
            raise ValueError(f"trigger {index} has an invalid owner")
        owner_name = row["ownerName"]
        if owner_name is not None and (not isinstance(owner_name, str) or len(owner_name) > 64):
            raise ValueError(f"trigger {index} has an invalid ownerName")
        if row["visibility"] not in ("private", "shared"):
            raise ValueError(f"trigger {index} has an invalid visibility")
        kind = row["kind"]
        if not isinstance(kind, str) or re.fullmatch(r"[a-z]+\.[a-z][a-z_]*", kind) is None:
            raise ValueError(f"trigger {index} has an invalid kind")
        if not isinstance(row["filter"], dict) or not _trigger_json_safe(row["filter"]):
            raise ValueError(f"trigger {index} has an invalid filter")
        script = row["script"]
        if not isinstance(script, str) or not 1 <= len(script) <= 32:
            raise ValueError(f"trigger {index} has an invalid script")
        arguments = row["arguments"]
        if (
            not isinstance(arguments, list)
            or len(arguments) > 32
            or any(not isinstance(item, str) or len(item) > 256 for item in arguments)
        ):
            raise ValueError(f"trigger {index} has invalid arguments")
        approved = row["approved"]
        if (
            not isinstance(approved, dict)
            or set(approved) != {"revision", "declaration", "paramsHash"}
            or not isinstance(approved.get("revision"), str)
            or not isinstance(approved.get("declaration"), list)
            or any(not isinstance(item, str) for item in approved.get("declaration", []))
            or not isinstance(approved.get("paramsHash"), str)
        ):
            raise ValueError(f"trigger {index} has an invalid approved declaration")
        status = row["status"]
        if status not in ("armed", "paused", "disabled"):
            raise ValueError(f"trigger {index} has an invalid status")
        reason = row["reason"]
        if reason is not None and (not isinstance(reason, str) or len(reason) > 128):
            raise ValueError(f"trigger {index} has an invalid reason")
        if status == "armed" and reason is not None:
            raise ValueError(f"trigger {index} has a reason while armed")
        policy = row["policy"]
        if not isinstance(policy, dict) or set(policy) != set(policy_fields):
            raise ValueError(f"trigger {index} has an invalid policy")
        if policy["concurrency"] not in policy_fields["concurrency"]:
            raise ValueError(f"trigger {index} has an invalid policy concurrency")
        for key in ("cooldown", "startsPerMinute", "queue"):
            low, high = policy_fields[key]
            if type(policy[key]) is not int or not low <= policy[key] <= high:
                raise ValueError(f"trigger {index} has an invalid policy {key}")
        stats = row["stats"]
        if not isinstance(stats, dict) or set(stats) != stats_fields:
            raise ValueError(f"trigger {index} has invalid stats")
        for key in ("starts", "missed", "skipped"):
            if type(stats[key]) is not int or stats[key] < 0:
                raise ValueError(f"trigger {index} has invalid stats {key}")
        for key in ("lastStart", "lastGap"):
            value = stats[key]
            if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                raise ValueError(f"trigger {index} has invalid stats {key}")
        last_error = stats["lastError"]
        if last_error is not None and (not isinstance(last_error, str) or len(last_error) > 256):
            raise ValueError(f"trigger {index} has an invalid stats lastError")
        key = (owner, name)
        if key in keys:
            raise ValueError(f"duplicate trigger {owner}/{name}")
        keys.add(key)
        statuses.append(status)
    return statuses


def check_triggers(paths: InstancePaths) -> CheckResult:
    """``state/triggers.json`` (EVENTS E6); endbotd refuses to start when it is corrupt."""

    name = "triggers"
    path = paths.state_controllers.parent / "triggers.json"
    remedy = "endbotd will not start; stop Endbot and fix or delete it, which removes every trigger"
    if not path.exists() and not path.is_symlink():
        return CheckResult(PASS, name, "no triggers recorded")
    try:
        try:
            from endbot_core.trigger_store import load_triggers
        except ImportError:
            statuses = _independent_trigger_statuses(path)
        else:
            statuses = [trigger.status for trigger in load_triggers(path)]
    except (OSError, UnicodeDecodeError, TypeError, ValueError) as error:
        return CheckResult(FAIL, name, f"{path} cannot be read as a triggers file ({error}); {remedy}")
    count = len(statuses)
    armed = statuses.count("armed")
    return CheckResult(PASS, name, f"{path} records {count} trigger{'s' if count != 1 else ''}, {armed} armed")


def check_stores(paths: InstancePaths, server: Path | None) -> CheckResult:
    """Which store layout is authoritative (docs/ENDBOTD.md P7): the marker and both layouts."""

    from endbot_cli import stores

    name = "stores"
    layout = stores.StoreLayout.for_instance(paths, server if server is not None else paths.root / "server")
    try:
        marker = stores.read_marker(layout)
    except stores.StoreError as error:
        return CheckResult(FAIL, name, str(error))
    state = f"state/ ({stores.describe(layout.state, layout.scripts)})"
    if server is None:
        plugin = "the plugin data folder (server directory unavailable)"
    else:
        plugin = f"the plugin data folder ({stores.describe(layout.plugin_data, layout.plugin_scripts)})"
    if marker == stores.STATE_STORES:
        left = stores.script_files(layout.plugin_scripts)
        if left:
            return CheckResult(
                WARN, name, f"state/ is authoritative, but {len(left)} script files in {layout.plugin_scripts} "
                f"are ignored; move them to {layout.scripts}",
            )
        return CheckResult(PASS, name, f"{state} is authoritative (stores 2); {plugin} is kept but not read")
    # WARN, not FAIL: an update from a version before endbotd runs this doctor through the old CLI,
    # which would refuse to switch on a FAIL it does not know (P7 amendment of 2026-10-29).
    return CheckResult(
        WARN, name, f"{plugin} is authoritative ({'stores 1' if marker else 'no ' + layout.marker.name}); "
        "the next `endbot start` or `endbot setup` moves the stores into state/",
    )


def _load_plugin_config(server: Path) -> tuple[str | None, dict | None]:
    """Return ``(parse_error, document)``; both are None when the file does not exist yet."""

    plugin_config = server / "plugins" / "endbot" / "config.toml"
    try:
        document = tomllib.loads(plugin_config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return f"{plugin_config} cannot be parsed: {error}; delete it to regenerate on start", None
    return None, document


def check_plugin_port(server: Path, config: EndbotConfig, paths: InstancePaths) -> CheckResult:
    """The plugin dials endbotd: same link port and the same token file as endbotd.toml."""

    name = "plugin-port"
    plugin_config = server / "plugins" / "endbot" / "config.toml"
    error, document = _load_plugin_config(server)
    if error is not None:
        return CheckResult(FAIL, name, error)
    if document is None:
        return CheckResult(SKIP, name, "plugins/endbot/config.toml is not generated yet (generated on every start)")
    link = document.get("endbotd")
    if link is None and "runtime" in document:
        # Written by a version before endbotd; start regenerates it. WARN so that version's update can switch.
        return CheckResult(WARN, name, f"{plugin_config} predates endbotd; `endbot start` regenerates it")
    port = link.get("port") if isinstance(link, dict) else None
    if isinstance(port, bool) or not isinstance(port, int):
        return CheckResult(
            FAIL,
            name,
            f"key 'endbotd.port' in {plugin_config} must be an integer; delete the file to regenerate on start",
        )
    if port != config.endbotd.link_port:
        return CheckResult(
            FAIL,
            name,
            f"plugin link port {port} does not match 'endbotd.link-port' {config.endbotd.link_port} in endbot.toml; "
            "delete plugins/endbot/config.toml to regenerate it on start",
        )
    token_file = link.get("token-file")
    if not isinstance(token_file, str) or Path(token_file).resolve() != paths.endbotd_token.resolve():
        return CheckResult(
            FAIL, name, f"the plugin does not read {paths.endbotd_token}; delete {plugin_config} to regenerate it"
        )
    if "runtime" in document:
        return CheckResult(
            FAIL, name, f"{plugin_config} still carries the runtime token settings; delete it to regenerate it"
        )
    return CheckResult(PASS, name, f"the plugin links to endbotd on port {port}")


def check_endbotd_token(paths: InstancePaths) -> CheckResult:
    name = "endbotd-token"
    try:
        token = paths.endbotd_token.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        # WARN: an update from a version before endbotd must not stop on a file only `endbot start` creates.
        return CheckResult(WARN, name, f"{paths.endbotd_token} is missing; `endbot start` creates it")
    except (OSError, UnicodeDecodeError) as error:
        return CheckResult(FAIL, name, f"{paths.endbotd_token} cannot be read: {error}; fix the file permissions")
    if len(token) < 32:
        return CheckResult(FAIL, name, f"{paths.endbotd_token} is too short; delete it and run `endbot start`")
    return CheckResult(PASS, name, f"{paths.endbotd_token} is present and readable ({len(token)} characters)")


def _generated_secret_paths(paths: InstancePaths) -> list[Path]:
    """Secret file paths written into the generated runtime/endbotd configuration.

    The generated files normally repeat the InstancePaths values. Reading them here keeps the
    permission check attached to what the runtime is actually configured to open, without making
    a missing or corrupt generated file a secrets-permissions problem of its own.
    """

    configured: list[Path] = []
    runtime_config = paths.state_generated / "endbot-runtime.json"
    try:
        document = json.loads(runtime_config.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        document = None
    if isinstance(document, dict):
        for key in ("controlTokenPath", "ownerPrivateKeyPath"):
            value = document.get(key)
            if isinstance(value, str) and value:
                configured.append(Path(value) if Path(value).is_absolute() else paths.root / value)

    error, endbotd_config = _load_endbotd_config(paths)
    if error is None and isinstance(endbotd_config, dict):
        for section_name in ("link", "runtime"):
            section = endbotd_config.get(section_name)
            value = section.get("token-file") if isinstance(section, dict) else None
            if isinstance(value, str) and value:
                configured.append(Path(value) if Path(value).is_absolute() else paths.root / value)
    return configured


def _secret_permission_paths(paths: InstancePaths) -> tuple[list[Path], list[str]]:
    """Existing secret paths to inspect, plus non-fatal enumeration problems.

    Windows ACLs inherit from the instance directory. POSIX modes do not, but the instance
    directory is still the simplest private boundary for every secret the runtime creates later.
    """

    candidates: list[Path] = []
    seen: set[str] = set()
    problems: list[str] = []

    def add(path: Path) -> None:
        key = os.path.normcase(os.path.abspath(os.fspath(path)))
        if key not in seen:
            seen.add(key)
            candidates.append(path)

    add(paths.root)
    add(paths.state_secrets)
    try:
        entries = sorted(paths.state_secrets.iterdir())
    except FileNotFoundError:
        entries = []
    except OSError as error:
        entries = []
        problems.append(f"{paths.state_secrets} cannot be listed ({error}); files in it could not be checked")
    for entry in entries:
        try:
            if stat.S_ISREG(os.stat(entry, follow_symlinks=False).st_mode):
                add(entry)
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            problems.append(f"{entry} cannot be inspected ({error}); its permissions could not be checked")

    for path in (
        paths.state_secrets / "web-link.key",
        paths.control_token,
        paths.endbotd_token,
        paths.ask_key,
        paths.owner_private_key,
        *_generated_secret_paths(paths),
    ):
        add(path)

    existing: list[Path] = []
    for path in candidates:
        try:
            mode = os.stat(path, follow_symlinks=False).st_mode
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            problems.append(f"{path} cannot be inspected ({error}); its permissions could not be checked")
            continue
        if stat.S_ISLNK(mode):
            continue
        existing.append(path)
    return existing, problems


def _windows_secret_problem(path: Path) -> str | None:
    try:
        entries = read_dacl_entries(path)
    except OSError as error:
        return f"{path}: the ACL could not be read ({error}); its permissions could not be checked"
    grants = broad_grants(entries)
    if not grants:
        return None
    principal_names = list(dict.fromkeys(f"{grant.principal} ({grant.sid})" for grant in grants))
    principals = ", ".join(principal_names)
    return f"{path} grants read or write access to {principals}; {windows_fix(path)}"


def _posix_secret_problem(path: Path) -> str | None:
    try:
        mode = posix_mode(path)
    except (OSError, ValueError) as error:
        return f"{path}: the mode could not be read ({error}); its permissions could not be checked"
    if not mode & 0o077:
        return None
    kind = "directory" if path.is_dir() else "file"
    return f"{path} is a {kind} with group/world permission bits (mode {mode:04o}); {posix_fix(path)}"


def check_secrets_permissions(paths: InstancePaths) -> CheckResult:
    """Broad Windows principals or POSIX group/world bits on the instance's secrets.

    This is a WARN, not a FAIL, because the host account boundary is an operator policy.
    Missing optional secret files are simply absent from the count.
    """

    name = "secrets-permissions"
    checked, problems = _secret_permission_paths(paths)
    inspect = _windows_secret_problem if os.name == "nt" else _posix_secret_problem
    problems.extend(problem for path in checked if (problem := inspect(path)) is not None)
    if problems:
        return CheckResult(WARN, name, "; ".join(problems))
    count = f"{len(checked)} path{'s' if len(checked) != 1 else ''}"
    if os.name == "nt":
        return CheckResult(PASS, name, f"{count} checked; no broad principal has read or write access")
    return CheckResult(PASS, name, f"{count} checked; no group/world permission bits")


def _load_endbotd_config(paths: InstancePaths) -> tuple[str | None, dict | None]:
    target = paths.state_generated / "endbotd.toml"
    try:
        return None, tomllib.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        return f"{target} cannot be parsed: {error}; delete it to regenerate on start", None


def check_endbotd_config(config: EndbotConfig, paths: InstancePaths) -> CheckResult:
    name = "endbotd-config"
    target = paths.state_generated / "endbotd.toml"
    error, document = _load_endbotd_config(paths)
    if error is not None:
        return CheckResult(FAIL, name, error)
    if document is None:
        return CheckResult(SKIP, name, f"{target} is not generated yet (generated on every start)")
    link, runtime = document.get("link"), document.get("runtime")
    if not isinstance(link, dict) or not isinstance(runtime, dict):
        return CheckResult(FAIL, name, f"{target} lacks [link] or [runtime]; delete it to regenerate on start")
    if link.get("port") != config.endbotd.link_port or runtime.get("port") != config.runtime.control_port:
        return CheckResult(
            FAIL, name, f"{target} does not match the ports in endbot.toml; delete it to regenerate on start"
        )
    return CheckResult(
        PASS, name, f"endbotd listens on port {link['port']} and drives the runtime on port {runtime['port']}"
    )


def check_endbotd_link(paths: InstancePaths) -> CheckResult:
    """Read the latest endbotd.log: a refused plugin link means mixed versions (docs/ENDBOTD.md P2)."""

    name = "endbotd-link"
    logs = paths.state_run / "logs"
    try:
        latest = max((entry for entry in logs.iterdir() if (entry / "endbotd.log").is_file()),
                     key=lambda entry: entry.name, default=None)
    except OSError:
        latest = None
    if latest is None:
        return CheckResult(SKIP, name, "no endbotd.log yet (written on every start)")
    try:
        lines = (latest / "endbotd.log").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        return CheckResult(WARN, name, f"{latest / 'endbotd.log'} cannot be read: {error}")
    # /botask debug lines quote what players typed; never read them as endbotd's own link messages.
    lines = [line for line in lines if "/botask debug " not in line]
    refused = [line for line in lines if "Endbot plugin link refused" in line]
    if any("another link protocol" in line or "different operation registries" in line or "speaks link protocol"
           in line for line in refused):
        return CheckResult(
            FAIL, name, f"endbotd refused the plugin: {refused[-1].split('refused: ', 1)[-1]}; the plugin and "
            "endbotd come from different Endbot versions (reinstall with `endbot update`)"
        )
    if refused:
        return CheckResult(WARN, name, f"endbotd refused a plugin link: {refused[-1].split('refused: ', 1)[-1]}")
    if any("linked" in line and "Endbot plugin" in line for line in lines):
        return CheckResult(PASS, name, f"the plugin linked to endbotd in the start of {latest.name}")
    return CheckResult(SKIP, name, f"the plugin had not linked yet in the start of {latest.name}")


def check_allowlist(
    server: Path, properties: dict[str, str], config: EndbotConfig, state: ControllerState
) -> CheckResult:
    """Section 7 allow-list check (read-only): humans must pass BDS's allow-list."""

    name = "allowlist"
    allowlist_path = server / "allowlist.json"
    if (properties.get("allow-list") or "").strip().lower() != "true":
        return CheckResult(PASS, name, "allow-list is off; controllers are not filtered")
    try:
        entries = read_allowlist(allowlist_path)
    except AllowlistError as error:
        return CheckResult(WARN, name, f"{error}; BDS treats allowlist.json as its own file, fix it by hand")
    if not config.controllers.gamertags:
        return CheckResult(PASS, name, "allow-list=true; no controllers are configured (nothing to allow-list)")
    missing: list[str] = []
    for tag in config.controllers.gamertags:
        binding = state.find(tag)
        xuid = binding.xuid if binding is not None else None
        if not any(entry_matches(entry, tag, xuid) for entry in entries):
            missing.append(tag)
    if not missing:
        return CheckResult(PASS, name, f"allow-list=true and every configured controller is in {allowlist_path}")
    return CheckResult(
        WARN,
        name,
        f"allow-list=true but {allowlist_path} is missing {', '.join(missing)}; while the server runs, fix each with "
        "`endbot console allowlist add <GamerTag>`, or add it to allowlist.json while the server is stopped",
    )


def check_operators(server: Path, properties: dict[str, str]) -> CheckResult:
    """Section 7 operator check (read-only): operators can cheat without disabling achievements.

    The locked Endstone lets permissions alone decide who runs a command, so an
    operator can use /give, /gamemode, or /tp with allow-cheats=false and the
    world keeps achievements enabled. That is upstream behavior, not an Endbot
    safety violation, so it is a WARN the operator can knowingly accept.
    """

    name = "operators"
    consequence = (
        "operators can run cheat commands such as /give or /gamemode while allow-cheats=false "
        "keeps achievements enabled (docs/SECURITY.md)"
    )
    if (properties.get("default-player-permission-level") or "").strip().lower() == "operator":
        return CheckResult(
            WARN,
            name,
            f"default-player-permission-level=operator makes every player an operator; {consequence}; "
            "set it to member unless that is intended",
        )
    permissions_path = server / "permissions.json"
    try:
        document = json.loads(permissions_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return CheckResult(PASS, name, "no permissions.json; nobody is an operator")
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return CheckResult(WARN, name, f"{permissions_path} cannot be read ({error}); operators cannot be checked")
    if not isinstance(document, list):
        return CheckResult(WARN, name, f"{permissions_path} is not a JSON list; operators cannot be checked")
    operators = [
        entry
        for entry in document
        if isinstance(entry, dict) and str(entry.get("permission", "")).lower() == "operator"
    ]
    if not operators:
        return CheckResult(PASS, name, f"no operator entries in {permissions_path}")
    count = f"{len(operators)} operator entr{'y' if len(operators) == 1 else 'ies'}"
    return CheckResult(
        WARN,
        name,
        f"{count} in {permissions_path}; {consequence}; "
        "keep only operators you trust with that, or remove them while the server is stopped",
    )


def check_controllers(config: EndbotConfig, state: ControllerState) -> list[CheckResult]:
    name = "controllers"
    if not config.controllers.gamertags:
        return [
            CheckResult(
                WARN, name, "no bootstrap controllers configured; inspect runtime overrides with controllers list"
            )
        ]
    results: list[CheckResult] = []
    for gamertag in config.controllers.gamertags:
        binding = state.find(gamertag)
        if binding is None:
            results.append(
                CheckResult(WARN, name, f"{gamertag} is pending; join once with this GamerTag to bind it")
            )
        else:
            results.append(
                CheckResult(
                    PASS,
                    name,
                    f"{gamertag} is bound (since {binding.bound_at}); bootstrap only, runtime policy may override",
                )
            )
    configured = {tag.casefold() for tag in config.controllers.gamertags}
    for binding in state.bindings:
        if binding.gamertag.casefold() not in configured:
            results.append(
                CheckResult(
                    WARN,
                    name,
                    f"{binding.gamertag} has a binding but is not in [controllers].gamertags; "
                    "bootstrap grant is revoked on next start; runtime grants are separate",
                )
            )
    return results


def check_effective_controllers(context, config, state, server) -> list[CheckResult]:
    from endbot_cli.endbotd_client import controllers_request
    from endbot_cli.runstate import RUNNING, inspect_supervisor

    name = "controllers-effective"
    try:
        live = context.live and inspect_supervisor(context.paths.state_run).status == RUNNING
        if live:
            result = controllers_request(context.paths.state_run, context.paths.endbotd_token,
                                         config.endbotd.link_port, "list", timeout=context.timeout)
            if not result["ok"]:
                return [CheckResult(FAIL, name, "; ".join(result["messages"]))]
            rows = result["entries"]
        else:
            rows = _saved_controller_rows(config, context.paths, state, server)
        source = "live" if live else "saved configuration for next start"
        if not rows:
            return [CheckResult(WARN, name, f"{source}: no player controllers; server console is authorized")]
        return [
            CheckResult(
                PASS if row["state"] == "allowed" else WARN,
                name,
                f"{row['name']}: {row['state']} - {row['reason']} ({source})",
            )
            for row in rows
        ]
    except (OSError, ValueError, TypeError, KeyError) as error:
        return [CheckResult(FAIL, name, str(error))]


def check_controllers_legacy(server: Path, paths: InstancePaths) -> CheckResult:
    """Legacy entries live in endbotd.toml, or in the plugin config before the first endbotd start."""

    name = "controllers-legacy"
    error, document = _load_endbotd_config(paths)
    if error is not None:
        return CheckResult(SKIP, name, "state/generated/endbotd.toml cannot be parsed (see endbotd-config)")
    if document is None:
        error, document = _load_plugin_config(server)
        if error is not None:
            return CheckResult(SKIP, name, "plugins/endbot/config.toml cannot be parsed (see plugin-port)")
    if document is None:
        return CheckResult(SKIP, name, "endbotd.toml is not generated yet (generated on every start)")
    authorization = document.get("authorization")
    if not isinstance(authorization, dict):
        return CheckResult(PASS, name, "no legacy [authorization] pre-bound entries")
    legacy = sum(
        1
        for key in ("allowed-uuids", "allowed-xuids")
        for entry in (authorization.get(key) or [])
        if isinstance(entry, str) and entry
    )
    if legacy == 0:
        return CheckResult(PASS, name, "no legacy [authorization] pre-bound entries")
    return CheckResult(
        WARN,
        name,
        f"{legacy} legacy [authorization] pre-bound entries; migrate them to [controllers].gamertags",
    )


def check_runtime(context: DoctorContext, config: EndbotConfig | None, paths: InstancePaths) -> CheckResult:
    name = "runtime"
    if not context.live:
        return CheckResult(SKIP, name, "runtime reachability is only checked with --live")
    if config is None:
        return CheckResult(SKIP, name, "endbot.toml is invalid; control port is unknown")
    client = RuntimeControlClient(
        "127.0.0.1", config.runtime.control_port, paths.control_token, timeout=context.timeout
    )
    try:
        client.request("ping")
    except RuntimeControlError as error:
        return CheckResult(
            FAIL, name, f"runtime on 127.0.0.1:{config.runtime.control_port} did not answer ping: {error}"
        )
    return CheckResult(PASS, name, f"runtime answered ping on 127.0.0.1:{config.runtime.control_port}")


def run_doctor(context: DoctorContext) -> list[CheckResult]:
    """Run every check of docs/OPERATIONS.md, "Checking health", in order and return one or more results per check."""

    paths = context.paths
    results: list[CheckResult] = []

    config_result, config = check_config(paths)
    results.append(config_result)

    server: Path | None = None
    if config is None:
        results.append(CheckResult(SKIP, "server-dir", "endbot.toml is invalid"))
    else:
        server_result, server = check_server_dir(config, paths)
        results.append(server_result)

    properties: dict[str, str] | None = None
    if server is None:
        results.append(CheckResult(SKIP, "server-properties", "server directory is unavailable"))
        results.append(CheckResult(SKIP, "world", "server directory is unavailable"))
        results.append(CheckResult(SKIP, "capacity", "server directory is unavailable"))
    else:
        properties_result, properties = check_server_properties(
            server, config.server.transport, config.server.nethernet_signalling
        )
        results.append(properties_result)
        results.append(check_world(server, properties))
        results.append(check_capacity(config, paths, properties))

    if server is None:
        results.append(CheckResult(SKIP, "bds-version", "server directory is unavailable"))
        results.append(CheckResult(SKIP, "local-bot-auth", "server directory is unavailable"))
        results.append(CheckResult(SKIP, "plugin-port", "server directory is unavailable"))
        results.append(CheckResult(SKIP, "controllers-legacy", "server directory is unavailable"))
    else:
        results.append(check_bds_version(server, context.lock))
        results.append(check_local_bot_auth(server, paths))
        if config is None:
            results.append(CheckResult(SKIP, "plugin-port", "endbot.toml is invalid"))
        else:
            results.append(check_plugin_port(server, config, paths))
        results.append(check_controllers_legacy(server, paths))

    results.append(check_endstone_version(context))
    results.append(check_control_token(paths))
    results.append(check_endbotd_token(paths))
    results.append(check_secrets_permissions(paths))
    if config is None:
        results.append(CheckResult(SKIP, "endbotd-config", "endbot.toml is invalid"))
    else:
        results.append(check_endbotd_config(config, paths))
        results.append(check_web(context, config, paths, server))
        results.append(check_trusted_site(config, paths))
        results.append(check_ask(config, paths))
    results.append(check_endbotd_link(paths))

    state: ControllerState | None = None
    if config is None:
        results.append(CheckResult(SKIP, "controllers", "endbot.toml is invalid"))
    else:
        try:
            state = load_controllers(paths.state_controllers)
        except ControllersError as error:
            results.append(CheckResult(FAIL, "controllers", str(error)))
        else:
            results.extend(check_controllers(config, state))
            results.extend(check_effective_controllers(context, config, state, server))
    results.append(check_grant_revisions(paths))
    results.append(check_controller_roles(paths))
    results.append(check_ownership(paths))
    results.append(check_triggers(paths))
    results.append(check_stores(paths, server))

    if server is None:
        results.append(CheckResult(SKIP, "allowlist", "server directory is unavailable"))
    elif config is None:
        results.append(CheckResult(SKIP, "allowlist", "endbot.toml is invalid"))
    elif properties is None:
        results.append(CheckResult(SKIP, "allowlist", "server.properties is unreadable"))
    else:
        results.append(check_allowlist(server, properties, config, state or ControllerState()))

    if server is None:
        results.append(CheckResult(SKIP, "operators", "server directory is unavailable"))
    elif properties is None:
        results.append(CheckResult(SKIP, "operators", "server.properties is unreadable"))
    else:
        results.append(check_operators(server, properties))

    results.append(check_runtime(context, config, paths))
    return results


def exit_code(results: list[CheckResult]) -> int:
    return 1 if any(result.status == FAIL for result in results) else 0
