"""Locate the built web UI bundle and map its asset paths safely."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import unquote

_BROWSER_PROTOCOL = json.loads((Path(__file__).parent / "web_protocol.schema.json").read_text(encoding="utf-8"))[
    "version"
]


class WebBundleError(RuntimeError):
    """The web UI bundle is missing or does not belong to this endbotd."""


def _installed_version_directory(module_file: Path) -> Path | None:
    """The ``app/<version>`` directory when endbotd runs from an installed application."""

    return next(
        (
            parent.parent
            for parent in module_file.parents
            if parent.name == "python" and parent.parent.parent.name == "app"
        ),
        None,
    )


def _source_bundle(module_file: Path) -> Path | None:
    """``<repo>/web/dist/bundle`` when this module is in the repository layout."""

    try:
        root = module_file.parents[3]
    except IndexError:
        return None
    if module_file.parent != root / "core" / "src" / "endbotd":
        return None
    return root / "web" / "dist" / "bundle"


def _validate_bundle(candidate: Path, fix: str) -> Path:
    try:
        bundle = candidate.resolve()
    except OSError as error:
        raise WebBundleError(f"web bundle directory {candidate} cannot be resolved: {error}; {fix}") from error

    manifest = bundle / "manifest.json"
    if not manifest.is_file():
        raise WebBundleError(f"web bundle {bundle} has no manifest.json; {fix}")
    try:
        document = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise WebBundleError(f"web bundle manifest {manifest} cannot be read as JSON: {error}; {fix}") from error
    protocol = document.get("protocol") if isinstance(document, dict) else None
    if isinstance(protocol, bool) or protocol != _BROWSER_PROTOCOL:
        raise WebBundleError(
            f"web bundle manifest {manifest} has protocol {protocol!r}, but this endbotd needs "
            f"protocol {_BROWSER_PROTOCOL}; use the web bundle built with this Endbot version"
        )

    index = bundle / "assets" / "index.html"
    try:
        regular = index.is_file()
        size = index.stat().st_size if regular else 0
    except OSError as error:
        raise WebBundleError(f"web bundle asset {index} cannot be read: {error}; {fix}") from error
    if not regular:
        raise WebBundleError(f"web bundle asset {index} is missing or is not a regular file; {fix}")
    if size == 0:
        raise WebBundleError(f"web bundle asset {index} is empty; {fix}")
    return bundle


def resolve_bundle(config_dir: Path, bundle_directory: str | Path | None = None) -> Path:
    """Return the validated web UI bundle directory.

    ``bundle-directory`` wins. Without it, an endbotd installed under
    ``app/<version>/python`` uses the sibling ``app/<version>/web``; a source
    checkout uses ``<repo>/web/dist/bundle``. Relative configured paths resolve
    against ``config_dir``.
    """

    if bundle_directory is not None:
        configured = Path(bundle_directory)
        if not configured.is_absolute():
            configured = Path(config_dir) / configured
        return _validate_bundle(
            configured,
            "set web.bundle-directory to the dist/bundle directory produced by the web build, "
            "or remove it to use the installed bundle",
        )

    module_file = Path(__file__).resolve()
    installed = _installed_version_directory(module_file)
    if installed is not None:
        return _validate_bundle(
            installed / "web",
            "reinstall Endbot, or rebuild the application bundle with the web bundle included",
        )

    source = _source_bundle(module_file)
    if source is not None:
        fix = "run `npm run build` in web/, or set web.bundle-directory to a built bundle"
        if source.exists():
            return _validate_bundle(source, fix)
        raise WebBundleError(f"web bundle {source} is missing; {fix}")
    raise WebBundleError(
        "no web bundle found: endbotd is neither in an installed app/<version> tree nor in a source checkout "
        "with web/dist/bundle; reinstall Endbot or set web.bundle-directory to a built bundle"
    )


def safe_asset_path(bundle: Path, url_path: str) -> Path | None:
    """Map an HTTP URL path to a file path under ``<bundle>/assets``.

    The leading URL-root slash is optional here. Anything that is absolute in
    filesystem terms, contains a parent traversal, a backslash or NUL, or
    resolves through a symlink outside the assets directory returns ``None``.
    """

    if not isinstance(url_path, str) or "\\" in url_path or "\x00" in url_path:
        return None
    try:
        decoded = unquote(url_path, errors="strict")
    except UnicodeDecodeError:
        return None
    if "\\" in decoded or "\x00" in decoded:
        return None
    relative = decoded.removeprefix("/")
    if not relative:
        relative = "index.html"
    elif relative.endswith("/"):
        relative += "index.html"

    posix = PurePosixPath(relative)
    windows = PureWindowsPath(relative)
    if posix.is_absolute() or windows.is_absolute() or windows.drive:
        return None
    if any(part == ".." for part in posix.parts):
        return None

    assets = Path(bundle) / "assets"
    try:
        root = assets.resolve()
        candidate = assets.joinpath(*posix.parts).resolve()
        candidate.relative_to(root)
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate
