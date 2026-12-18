"""``endbot update`` — install a new application version or roll back (docs/OPERATIONS.md, "Updating and rolling back").

A platform bundle archive (``.zip`` on Windows, ``.tar.gz`` on Linux) produced
by the release pipeline holds one ``endbot-<version>/`` directory with
``app/<newversion>/`` (the private Python with patched Endstone + plugin + CLI,
the private Node.js, and the runtime) plus the ``endbot`` / ``endbot.cmd``
launcher. Update extracts only those into ``app/.staging-<version>/``. Extraction never touches
``state/``, ``endbot.toml``, the server directory, or the current application. The NEW version's doctor
runs against the instance with the staged interpreter, and the staging directory is renamed to
``app/<version>/`` only when that doctor accepts it.
It then switches ``app/current`` (a text file) atomically. A ``bds-version``
FAIL is handled specially: the backup (docs/OPERATIONS.md, "Backups") and a
complete pre-acquisition server snapshot (except worlds and top-level logs) run first,
then the new version's Endstone acquisition step moves the server to the new
lock. If acquisition or the repeated doctor fails, the snapshot restores the
old BDS before the command fails. ``--rollback`` follows ``app/history.json``
back to the most recent verified previous version.

Both directions carry the Group and script stores (docs/ENDBOTD.md P7, see
:mod:`endbot_cli.stores`) right before ``app/current`` switches: an update
makes ``state/`` authoritative, a rollback writes the stores back to the
plugin data folder and the script files back to the server's script folder.
An update driven by a CLI from before endbotd cannot do this; the new version
then migrates on its first ``endbot start`` or ``endbot setup``.

With the web deployed, both directions then redeploy the Worker of the version
now current (docs/WEB.md P9), through that version's own CLI. By then the switch
has happened: a missing token or a refused deploy is a warning, not a failed update.
"""

from __future__ import annotations

import getpass
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from endbot_cli.backup import create_backup
from endbot_cli.bds import BdsError, run_install
from endbot_cli.commands import first_start_tolerable
from endbot_cli.config import ConfigError, load_config
from endbot_cli.fsutil import atomic_write_text
from endbot_cli.instance import LAUNCHER_NAMES, InstancePaths
from endbot_cli.instance_lock import uses_instance_lock
from endbot_cli.runstate import RUNNING, STALE, clean_supervisor_pid, inspect_supervisor
from endbot_cli.stores import StoreError, StoreLayout
from endbot_cli.stores import migrate as migrate_stores
from endbot_cli.stores import rollback as rollback_stores
from endbot_cli.terminal import has_terminal

SUMS_NAME = "SHA256SUMS"
APP_PREFIX = "app"
CURRENT_NAME = "current"
HISTORY_NAME = "history.json"
STAGING_PREFIX = ".staging-"
SNAPSHOT_PREFIX = "update-snapshot-"
DOCTOR_LINE = re.compile(r"^(PASS|WARN|FAIL|SKIP) ([a-z0-9-]+): ")
_SUMS_LINE = re.compile(r"^([0-9a-fA-F]{64})[ \t]+\*?(.+)$")


class UpdateError(RuntimeError):
    """The update cannot proceed; the message names the problem and the fix."""


def _print(message: str) -> None:
    print(message, flush=True)


def _fail(message: str) -> int:
    print(message, file=sys.stderr, flush=True)
    return 1


def _on_windows(windows: bool | None) -> bool:
    return os.name == "nt" if windows is None else windows


def _next_steps(windows: bool) -> str:
    """What to type next; PowerShell runs a launcher in the current folder only with ``.\\`` (step 10)."""
    launcher = ".\\endbot.cmd" if windows else "./endbot"
    return f"update: next steps: {launcher} doctor, then {launcher} start"


def _python_name(windows: bool) -> str:
    return "python/python.exe" if windows else "python/bin/python3"


def _rename_once(source: Path, target: Path) -> None:
    source.rename(target)


def _rename_with_retry(
    source: Path,
    target: Path,
    *,
    rename: Callable[[Path, Path], None] | None = None,
    sleep: Callable[[float], None] | None = None,
    attempts: int = 10,
    delay: float = 0.5,
) -> None:
    """Rename ``source`` while short-lived sharing locks on its tree are still draining."""

    rename = _rename_once if rename is None else rename
    sleep = time.sleep if sleep is None else sleep
    for attempt in range(1, attempts + 1):
        try:
            rename(source, target)
            return
        except PermissionError as error:
            if attempt == attempts:
                raise
            _print(f"update: retrying the move of {source} to {target}: {error}")
            sleep(delay)


# ---------------------------------------------------------------------------
# Archive inspection and extraction (zip-slip safe; no symlinks)


@dataclass(frozen=True, slots=True)
class BundleMember:
    name: str  # exactly as stored in the archive
    parts: tuple[str, ...]  # relative to the bundle root (the single top-level directory is stripped)
    is_dir: bool
    mode: int | None = None  # POSIX permission bits recorded in the archive, when present
    link: str | None = None  # symlink target (tar bundles only)


@dataclass(frozen=True, slots=True)
class BundleInfo:
    version: str
    launchers: tuple[str, ...]


def _safe_parts(name: str) -> tuple[str, ...] | None:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return None
    parts = tuple(part for part in normalized.split("/") if part != "")
    if not parts or any(part in (".", "..") for part in parts):
        return None
    return parts


def _safe_link(parts: tuple[str, ...], link: str) -> bool:
    """True when a symlink stays inside its ``app/<version>/`` tree."""

    if not link or link.startswith("/") or re.match(r"^[A-Za-z]:", link) or "\\" in link:
        return False
    if len(parts) < 3 or parts[0] != APP_PREFIX:
        return False
    resolved = posixpath.normpath(posixpath.join(*parts[2:-1], link) if len(parts) > 3 else link)
    return resolved != ".." and not resolved.startswith("../") and not resolved.startswith("/")


def _strip_root(members: list[BundleMember]) -> list[BundleMember]:
    """Drop the release pipeline's single top-level ``endbot-<version>/`` directory."""

    roots = {member.parts[0] for member in members}
    if len(roots) != 1:
        return members
    root = next(iter(roots))
    if root == APP_PREFIX or root in LAUNCHER_NAMES or not any(len(member.parts) > 1 for member in members):
        return members
    return [
        BundleMember(member.name, member.parts[1:], member.is_dir, member.mode, member.link)
        for member in members
        if len(member.parts) > 1
    ]


def read_members(archive: Path) -> tuple[BundleMember, ...]:
    """Return every archive member with validated path parts relative to the bundle root."""

    members: list[BundleMember] = []
    if _is_zip(archive):
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                parts = _safe_parts(info.filename)
                if parts is None:
                    raise UpdateError(f"{archive}: member {info.filename!r} is not a safe relative path; refusing")
                mode = (info.external_attr >> 16) & 0o7777 or None
                members.append(BundleMember(info.filename, parts, info.is_dir(), mode))
    else:
        with tarfile.open(archive, "r:*") as bundle:
            for info in bundle.getmembers():
                if not (info.isfile() or info.isdir() or info.issym()):
                    raise UpdateError(
                        f"{archive}: member {info.name!r} is not a file, directory, or symlink; refusing"
                    )
                parts = _safe_parts(info.name)
                if parts is None:
                    raise UpdateError(f"{archive}: member {info.name!r} is not a safe relative path; refusing")
                link = info.linkname if info.issym() else None
                members.append(BundleMember(info.name, parts, info.isdir(), info.mode & 0o7777, link))
    members = _strip_root(members)
    if not members:
        raise UpdateError(f"{archive}: the archive is empty")
    roots = {member.parts[0] for member in members}
    if APP_PREFIX not in roots:
        raise UpdateError(
            f"{archive}: expected one endbot-<version>/ directory holding app/, found top-level entries "
            f"{sorted(roots)[:5]}; use a platform bundle produced by the release pipeline"
        )
    for member in members:
        if member.link is not None and not _safe_link(member.parts, member.link):
            raise UpdateError(f"{archive}: symlink {member.name!r} -> {member.link!r} leaves its application tree")
    return tuple(members)


def _is_zip(archive: Path) -> bool:
    return archive.name.lower().endswith(".zip")


def inspect_bundle(members: Sequence[BundleMember], archive: Path) -> BundleInfo:
    """Return the single ``app/<version>/`` and the launcher names in the bundle."""

    versions = sorted(
        # app/current is a file in real bundles; only non-hidden directories holding content name versions.
        {
            member.parts[1]
            for member in members
            if member.parts[0] == APP_PREFIX and len(member.parts) >= 3 and not member.parts[1].startswith(".")
        }
    )
    if len(versions) != 1:
        raise UpdateError(
            f"{archive}: expected exactly one app/<version>/ directory, found {versions or 'none'}; "
            "use a platform bundle produced by the release pipeline"
        )
    version = versions[0]
    if version == CURRENT_NAME:
        raise UpdateError(f"{archive}: app/{CURRENT_NAME}/ is not a valid application version name")
    launchers = tuple(
        sorted({member.parts[0] for member in members if len(member.parts) == 1 and member.parts[0] in LAUNCHER_NAMES})
    )
    if not launchers:
        raise UpdateError(f"{archive}: the bundle has no {' / '.join(sorted(LAUNCHER_NAMES))} launcher at its root")
    return BundleInfo(version=version, launchers=launchers)


def _write_member(target: Path, member: BundleMember, source) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "wb") as handle:
        shutil.copyfileobj(source, handle)
    if os.name != "nt" and member.mode:
        os.chmod(target, member.mode & 0o777)


def extract_bundle(
    archive: Path, members: Sequence[BundleMember], info: BundleInfo, *, app_target: Path, launcher_dir: Path
) -> None:
    """Extract ``app/<version>/`` into ``app_target`` and the launchers into ``launcher_dir``.

    Permission bits recorded in the archive are kept (the private Python,
    Node.js, and the Linux launcher must stay executable), and symlinks are
    recreated only after ``read_members`` proved they stay inside the tree.
    """

    wanted = (APP_PREFIX, info.version)
    by_name = {member.name: member for member in members}
    if _is_zip(archive):
        with zipfile.ZipFile(archive) as bundle:
            for member in members:
                target = _member_target(member, wanted, app_target, launcher_dir, info)
                if target is None or member.is_dir:
                    continue
                with bundle.open(member.name) as source:
                    _write_member(target, member, source)
    else:
        with tarfile.open(archive, "r:*") as bundle:
            for item in bundle.getmembers():
                member = by_name.get(item.name)
                if member is None:
                    continue
                target = _member_target(member, wanted, app_target, launcher_dir, info)
                if target is None or member.is_dir:
                    continue
                if member.link is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(member.link, target)
                    continue
                source = bundle.extractfile(item)
                if source is None:
                    raise UpdateError(f"{archive}: member {item.name!r} cannot be read")
                with source:
                    _write_member(target, member, source)


def _member_target(
    member: BundleMember,
    wanted: tuple[str, str],
    app_target: Path,
    launcher_dir: Path,
    info: BundleInfo,
) -> Path | None:
    parts = member.parts
    if parts[:2] == wanted:
        return app_target.joinpath(*parts[2:]) if len(parts) >= 3 else None
    if len(parts) == 1 and parts[0] in info.launchers:
        return launcher_dir / parts[0]
    return None


# ---------------------------------------------------------------------------
# SHA256SUMS verification


def load_sums(path: Path) -> dict[str, str]:
    """Parse a ``sha256sum``-format file into ``{basename: hex digest}``."""

    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as error:
        raise UpdateError(f"{path} cannot be read: {error}; pass --sums PATH or fix the file") from error
    entries: dict[str, str] = {}
    for line in text.splitlines():
        match = _SUMS_LINE.match(line.strip())
        if match:
            entries[Path(match.group(2).strip().replace("\\", "/")).name] = match.group(1).lower()
    return entries


def sha256_of(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_against_sums(archive: Path, sums_path: Path) -> str:
    """Return the archive's SHA-256; raise :class:`UpdateError` on any mismatch."""

    entries = load_sums(sums_path)
    expected = entries.get(archive.name)
    if expected is None:
        raise UpdateError(f"{sums_path} has no entry for {archive.name}; cannot verify the archive — refusing")
    actual = sha256_of(archive)
    if actual != expected:
        raise UpdateError(
            f"{archive.name} does not match {sums_path} (expected {expected}, found {actual}); "
            "the archive may be corrupted or tampered with — refusing"
        )
    return actual


# ---------------------------------------------------------------------------
# New-version doctor


def run_doctor_subprocess(
    python: Path, instance_root: Path, *, runner: Callable[..., object] = subprocess.run
) -> tuple[int, list[str]]:
    """Run the NEW version's doctor with the new interpreter."""

    command = [str(python), "-m", "endbot_cli", "--instance", str(instance_root), "doctor"]
    try:
        completed = runner(command, check=False, capture_output=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise UpdateError(f"cannot run the new version's doctor ({command[0]}): {error}") from error
    lines = (completed.stdout or "").splitlines()
    lines += [f"(stderr) {line}" for line in (completed.stderr or "").splitlines() if line.strip()]
    return completed.returncode, lines


def parse_doctor_lines(lines: Sequence[str]) -> list[tuple[str, str, str]]:
    """Return ``(status, name, message)`` for every parsed doctor line."""

    results: list[tuple[str, str, str]] = []
    for line in lines:
        match = DOCTOR_LINE.match(line)
        if match:
            results.append((match.group(1), match.group(2), line[match.end() :]))
    return results


def blocking_failures(results: Sequence[tuple[str, str, str]], paths: InstancePaths) -> list[tuple[str, str, str]]:
    """FAILs that block the switch; first-start-tolerable FAILs are allowed."""

    return [result for result in results if result[0] == "FAIL" and not first_start_tolerable(result[1], paths)]


# ---------------------------------------------------------------------------
# The web (docs/WEB.md P9)


def read_web_token(
    environ: Mapping[str, str] | None = None,
    prompt: Callable[[str], str] = getpass.getpass,
    interactive: bool | None = None,
) -> str | None:
    """The API token, or None to skip; the update is already done, so it never insists."""

    from endbot_cli.webdeploy import TOKEN_VARIABLE

    environ = os.environ if environ is None else environ
    token = environ.get(TOKEN_VARIABLE, "").strip()
    if token:
        return token
    if not (has_terminal() if interactive is None else interactive):
        return None
    _print("update: the web is deployed, so its Worker should match this version")
    try:
        return prompt("Cloudflare API token to redeploy it (input hidden, Enter to skip): ").strip() or None
    except (EOFError, KeyboardInterrupt):
        return None


def run_web_deploy_subprocess(
    python: Path, instance_root: Path, token: str, *, runner: Callable[..., object] = subprocess.run
) -> int:
    """Deploy with the version now current: its code and its Worker belong together. The token never goes in argv."""

    from endbot_cli.webdeploy import TOKEN_VARIABLE

    command = [str(python), "-m", "endbot_cli", "--instance", str(instance_root), "web", "deploy"]
    return runner(command, check=False, env={**os.environ, TOKEN_VARIABLE: token}).returncode


def _redeploy_web(
    paths: InstancePaths,
    version: str,
    python: Path,
    web_token: Callable[[], str | None],
    web_deploy: Callable[[Path, Path, str], int],
) -> None:
    web = load_config(paths.endbot_toml).web
    if web.enabled and web.local:
        _print("update: web: localhost mode is on; endbotd serves the new bundle itself after restart, "
               "so the Worker redeploy is skipped")
        return
    if not (web.enabled and web.origin and web.account_id):
        return
    if not (paths.root / "app" / version / "web" / "manifest.json").is_file():
        _print(f"update: WARN web: app/{version} carries no web, so it does not connect to the Worker at {web.origin}")
        return
    stale = "the Worker stays at its current version; if its web protocol differs, the web is offline until"
    token = web_token()
    if token is None:
        _print(f"update: WARN web: no Cloudflare API token; {stale} you run `endbot web deploy`")
        return
    _print(f"update: redeploying the Worker of {version} to {web.origin}")
    try:
        code = web_deploy(python, paths.root, token)
    except OSError as error:
        _print(f"update: WARN web: could not run the deploy ({type(error).__name__}); {stale} you run it again")
        return
    except KeyboardInterrupt:
        _print(f"update: WARN web: the deploy was interrupted; {stale} you run `endbot web deploy`")
        return
    if code != 0:
        _print(f"update: WARN web: the deploy failed (reported above); {stale} `endbot web deploy` succeeds")


# ---------------------------------------------------------------------------
# Commands


def _check_refusals(paths: InstancePaths) -> int | None:
    state = inspect_supervisor(paths.state_run)
    if state.status == RUNNING:
        return _fail(f"FAIL update: a supervisor (pid {state.pid}) is running; run `endbot stop` first")
    if state.status == STALE:
        _print(f"WARN update: stale {paths.state_run / 'supervisor.pid'} (pid {state.pid} is not running); removed")
        clean_supervisor_pid(paths.state_run)
    if not paths.endbot_toml.exists():
        return _fail(f"FAIL update: {paths.endbot_toml} is missing; run `endbot setup` before updating")
    return None


@uses_instance_lock("update")
def run_update(
    paths: InstancePaths,
    archive: Path,
    *,
    sums: Path | None = None,
    verify: bool = True,
    force: bool = False,
    backup_worlds: bool = False,
    windows: bool | None = None,
    doctor: Callable[[Path, Path], tuple[int, list[str]]] | None = None,
    acquire: Callable[[Path, Path], None] | None = None,
    web_token: Callable[[], str | None] = read_web_token,
    web_deploy: Callable[[Path, Path, str], int] = run_web_deploy_subprocess,
) -> int:
    """Run the update sequence (see the module docstring)."""

    refusal = _check_refusals(paths)
    if refusal is not None:
        return refusal
    on_windows = _on_windows(windows)
    doctor = run_doctor_subprocess if doctor is None else doctor
    if acquire is None:

        def acquire(python: Path, server: Path) -> None:
            run_install(python, server)

    try:
        return _run_update(
            paths,
            Path(archive),
            sums=None if sums is None else Path(sums),
            verify=verify,
            force=force,
            backup_worlds=backup_worlds,
            windows=on_windows,
            doctor=doctor,
            acquire=acquire,
            web_token=web_token,
            web_deploy=web_deploy,
        )
    except (UpdateError, BdsError, ConfigError, StoreError) as error:
        return _fail(f"FAIL update: {error}")


def _store_layout(paths: InstancePaths) -> StoreLayout:
    config = load_config(paths.endbot_toml)
    return StoreLayout.for_instance(paths, config.server.resolve(paths.root))


def _run_update(
    paths: InstancePaths,
    archive: Path,
    *,
    sums: Path | None,
    verify: bool,
    force: bool,
    backup_worlds: bool,
    windows: bool,
    doctor: Callable[[Path, Path], tuple[int, list[str]]],
    acquire: Callable[[Path, Path], None],
    web_token: Callable[[], str | None],
    web_deploy: Callable[[Path, Path, str], int],
) -> int:
    if sums is not None and not verify:
        raise UpdateError("--sums and --no-verify contradict each other; choose one")
    if not archive.is_file():
        raise UpdateError(f"{archive} does not exist or is not a file")
    accepted = (".zip",) if windows else (".tar.gz", ".tgz")
    if not archive.name.lower().endswith(tuple(accepted)):
        raise UpdateError(f"{archive} is not a platform bundle ({' or '.join(accepted)} on this platform)")

    if not verify:
        _print("update: WARN: integrity is NOT verified (--no-verify)")
    elif sums is not None:
        _print(f"update: verifying {archive.name} against {sums}")
        verify_against_sums(archive, sums)
    else:
        default_sums = archive.parent / SUMS_NAME
        if not default_sums.is_file():
            raise UpdateError(
                f"no {SUMS_NAME} beside {archive}; cannot verify the archive — refusing. "
                f"Download {SUMS_NAME} from the same release and place it next to the archive, pass --sums PATH, "
                "or pass --no-verify for an archive you built or trust yourself"
            )
        _print(f"update: verifying {archive.name} against {default_sums}")
        verify_against_sums(archive, default_sums)

    members = read_members(archive)
    info = inspect_bundle(members, archive)

    current = _read_current(paths)
    app_root = paths.root / "app"
    target = app_root / info.version
    staging = app_root / f"{STAGING_PREFIX}{info.version}"
    if info.version == current:
        raise UpdateError(
            f"app/{info.version} is the active version (app/current); refusing to replace the application in use "
            "(switch to another version first, or remove the directory yourself)"
        )
    if target.exists() and not force:
        raise UpdateError(f"{target} already exists; re-run with `endbot update --force` to replace it")
    if target.exists():
        shutil.rmtree(target)
    if staging.exists():
        _print(f"update: removing incomplete staging directory {staging} from an earlier attempt")
        _remove_tree_entry(staging)

    app_root.mkdir(parents=True, exist_ok=True)
    launcher_dir = Path(tempfile.mkdtemp(prefix="endbot-update-launcher-"))
    snapshot: Path | None = None
    bds_server: Path | None = None
    renamed = False
    current_written = False
    try:
        try:
            _print(f"update: extracting app/{info.version}/ from {archive.name} into {staging}")
            extract_bundle(archive, members, info, app_target=staging, launcher_dir=launcher_dir)
            staged_python = staging / _python_name(windows)
            if not staged_python.is_file():
                raise UpdateError(
                    f"{archive}: {_python_name(windows)} is missing from app/{info.version}/; "
                    "not a platform bundle"
                )

            _print(f"update: running app/{info.version}'s doctor against {paths.root} ({staged_python})")
            returncode, lines = doctor(staged_python, paths.root)
            for line in lines:
                _print(line)
            if returncode not in (0, 1):
                raise UpdateError(
                    f"the new version's doctor exited with {returncode}; keeping app/current = "
                    f"{current or '(unset)'}"
                )
            results = parse_doctor_lines(lines)
            if returncode == 1 and not any(status == "FAIL" for status, _name, _message in results):
                raise UpdateError(
                    "the new version's doctor failed in an unrecognized output format; "
                    f"keeping app/current = {current or '(unset)'}"
                )
            blocking = blocking_failures(results, paths)
            if blocking and all(name == "bds-version" for _status, name, _message in blocking):
                snapshot, bds_server = _bds_change(
                    paths, staged_python, backup_worlds=backup_worlds, acquire=acquire, current=current
                )
                try:
                    blocking = _recheck(paths, staged_python, doctor)
                except BaseException as error:
                    restored = _restore_bds_snapshot(bds_server, snapshot, current)
                    if isinstance(error, Exception):
                        detail = (
                            f"BDS was restored to the old version; app/current still names {current or '(unset)'}"
                            if restored
                            else "the BDS restore failed; see the snapshot path and manual recovery steps above"
                        )
                        raise UpdateError(
                            f"the new version's doctor could not be re-run after the BDS change: {error}; {detail}"
                        ) from error
                    raise
            if blocking:
                _print(
                    "update: FAIL: the new version's doctor reports problems; "
                    f"keeping app/current = {current or '(unset)'}"
                )
                for status, name, message in blocking:
                    _print(f"update:   {status} {name}: {message}")
                if snapshot is not None and bds_server is not None:
                    _print("update: restoring the pre-update server snapshot")
                    _restore_bds_snapshot(bds_server, snapshot, current)
                _print(f"update: the refused version remains in {staging} for inspection")
                _print("update: fix the problems and re-run")
                return 1

            # The staged doctor and the store migration resolve the instance and server, never their own
            # directory name, so accepting the doctor is the first safe point to publish app/<version>/.
            try:
                _rename_with_retry(staging, target)
            except OSError as error:
                raise UpdateError(
                    f"cannot move the accepted staging directory {staging} into place: {error}"
                ) from error
            renamed = True
            new_python = target / _python_name(windows)

            for message in migrate_stores(_store_layout(paths)):
                _print(f"update: {message}")
            previous = current or "(none)"
            atomic_write_text(paths.app_current, f"{info.version}\n")
            current_written = True
            _record_version_switch(paths, current, info.version)
            for name in info.launchers:
                source = launcher_dir / name
                destination = paths.root / name
                shutil.copyfile(source, destination)
                if os.name != "nt" and not name.lower().endswith(".cmd"):
                    os.chmod(destination, 0o755)
            if snapshot is not None:
                _delete_snapshot(snapshot)
            if backup_worlds and snapshot is None:
                _print(
                    "update: --backup-worlds had no effect: the BDS version did not change, so no backup was made"
                )
            _print(f"update: app/current now names {info.version} (previous {previous} is kept in app/)")
            _print(f"update: launcher {', '.join(info.launchers)} replaced from the archive")
            _redeploy_web(paths, info.version, new_python, web_token, web_deploy)
            _print(_next_steps(windows))
            _print(
                "update: note: `endbot update --rollback` switches app/current back to the previous verified version"
            )
            return 0
        except BaseException:
            if renamed and not current_written and target.exists():
                try:
                    _rename_with_retry(target, staging)
                    renamed = False
                except OSError as error:
                    _print(f"update: WARN: {target} could not be moved back to staging after the failure: {error}")
            if not renamed and staging.exists():
                _print(f"update: the incomplete or refused version remains in {staging} for inspection")
            raise
    finally:
        shutil.rmtree(launcher_dir, ignore_errors=True)


def _read_current(paths: InstancePaths) -> str | None:
    try:
        return paths.app_current.read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None
    except OSError as error:
        raise UpdateError(f"{paths.app_current} cannot be read: {error}; fix the file permissions") from error


# ---------------------------------------------------------------------------
# BDS snapshots and version history


def _server_snapshot_excluded(path: Path) -> bool:
    """Top-level server entries the failure snapshot deliberately never copies or restores."""

    name = path.name.lower()
    return name == "worlds" or name in {"log", "logs"} or path.suffix.lower() == ".log"


def _copy_tree_entry(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        os.symlink(os.readlink(source), target, target_is_directory=source.is_dir())
    elif source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target)


def _remove_tree_entry(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def _unique_snapshot_directory(backups_root: Path, stamp: str) -> Path:
    candidate = backups_root / f"{SNAPSHOT_PREFIX}{stamp}"
    counter = 2
    while candidate.exists():
        candidate = backups_root / f"{SNAPSHOT_PREFIX}{stamp}-{counter}"
        counter += 1
    return candidate


def _ensure_snapshot_outside_server(server: Path, backups_root: Path) -> None:
    """Refuse a layout where every instance-local snapshot would also be inside the server tree."""

    try:
        backups_root.resolve().relative_to(server.resolve())
    except ValueError:
        return
    except OSError as error:
        raise UpdateError(f"cannot check the BDS snapshot location: {error}") from error
    raise UpdateError(
        f"cannot safely update BDS: the snapshot directory {backups_root} would be inside the server directory "
        f"{server}; move the instance or the server so they are separate, then re-run the update"
    )


def _snapshot_server(server: Path, backups_root: Path) -> Path:
    """Copy every non-excluded top-level entry of ``server`` into a temporary sibling snapshot."""

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ")
    snapshot = _unique_snapshot_directory(backups_root, stamp)
    snapshot.mkdir(parents=True)
    if server.is_dir():
        for entry in sorted(server.iterdir(), key=lambda item: item.name):
            if _server_snapshot_excluded(entry):
                continue
            _copy_tree_entry(entry, snapshot / entry.name)
    return snapshot


def _restore_server_snapshot(server: Path, snapshot: Path) -> None:
    """Make every non-excluded top-level entry of ``server`` exactly match ``snapshot``."""

    snapshot_entries = {entry.name for entry in snapshot.iterdir()}
    server.mkdir(parents=True, exist_ok=True)
    for entry in sorted(server.iterdir(), key=lambda item: item.name):
        if _server_snapshot_excluded(entry):
            continue
        if entry.name not in snapshot_entries:
            _remove_tree_entry(entry)
    for entry in sorted(snapshot.iterdir(), key=lambda item: item.name):
        target = server / entry.name
        if target.exists() or target.is_symlink():
            _remove_tree_entry(target)
        _copy_tree_entry(entry, target)


def _delete_snapshot(snapshot: Path) -> None:
    try:
        shutil.rmtree(snapshot)
    except OSError as error:
        _print(f"update: WARN: the BDS snapshot {snapshot} could not be deleted: {error}")


def _restore_bds_snapshot(server: Path, snapshot: Path, current: str | None) -> bool:
    """Restore a failed BDS change; False means the operator must finish it by hand."""

    try:
        _restore_server_snapshot(server, snapshot)
    except Exception as error:  # noqa: BLE001 - any restore failure must end in the manual-recovery message
        _print(f"update: FAIL: the pre-update BDS snapshot could not be restored: {error}")
        _print(
            "update: manual recovery: the snapshot is kept at "
            f"{snapshot}; with Endbot stopped, remove every top-level entry in {server} except worlds/, log/, "
            "logs/, and *.log, then copy every entry from the snapshot into the server directory"
        )
        return False
    _delete_snapshot(snapshot)
    _print(f"update: BDS was restored to the old version; app/current still names {current or '(unset)'}")
    return True


def _read_version_history(app_root: Path) -> list[str] | None:
    """The recorded version switches, or None when no usable history is available."""

    path = app_root / HISTORY_NAME
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(document, list) or any(not isinstance(version, str) for version in document):
        return None
    return list(document)


def _record_version_switch(paths: InstancePaths, current: str | None, version: str) -> None:
    """Append a successful ``app/current`` switch, seeding the outgoing version when needed."""

    history = _read_version_history(paths.root / "app") or []
    # Instances from before history.json still know which version was current immediately before this switch.
    if current and (not history or history[-1] != current):
        history.append(current)
    history.append(version)
    try:
        atomic_write_text(paths.root / "app" / HISTORY_NAME, json.dumps(history) + "\n")
    except OSError as error:
        _print(
            f"update: WARN: app/current switched, but {paths.root / 'app' / HISTORY_NAME} could not be updated: "
            f"{error}; rollback may have to use directory timestamps"
        )


def _valid_history_version(version: str) -> bool:
    return bool(version) and not version.startswith(".") and "/" not in version and "\\" not in version


def _version_has_interpreter(directory: Path, python_name: str) -> bool:
    return directory.is_dir() and (directory / python_name).is_file()


def _bds_change(
    paths: InstancePaths,
    new_python: Path,
    *,
    backup_worlds: bool,
    acquire: Callable[[Path, Path], None],
    current: str | None,
) -> tuple[Path, Path]:
    """Backup and snapshot, then run acquisition; restore the snapshot when acquisition raises."""

    config = load_config(paths.endbot_toml)
    server = config.server.resolve(paths.root)
    _print("update: the new version locks a different BDS version (doctor reports a bds-version FAIL)")
    _print(
        "update: Endstone will overwrite the server executable and the vanilla behavior_packs/, resource_packs/, "
        "definitions/ entries it ships; worlds, server.properties values, allowlist.json, and permissions.json are kept"
    )
    _ensure_snapshot_outside_server(server, paths.backups)
    result = create_backup(server, paths.backups, worlds=backup_worlds, reason="endbot update (BDS version change)")
    _print(
        f"update: backed up {len(result.files)} files into {result.directory} "
        "(manifest.json lists every file's SHA-256)"
    )
    snapshot = _snapshot_server(server, paths.backups)
    _print(f"update: snapshotted the pre-update server into {snapshot} (worlds and logs excluded)")
    _print(f"update: running the new version's Endstone acquisition step for {server}")
    try:
        acquire(new_python, server)
    except BaseException as error:
        restored = _restore_bds_snapshot(server, snapshot, current)
        if isinstance(error, Exception):
            detail = (
                f"BDS was restored to the old version; app/current still names {current or '(unset)'}"
                if restored
                else "the BDS restore failed; see the snapshot path and manual recovery steps above"
            )
            raise UpdateError(f"the new version's Endstone acquisition step failed: {error}; {detail}") from error
        raise
    return snapshot, server


def _recheck(
    paths: InstancePaths,
    new_python: Path,
    doctor: Callable[[Path, Path], tuple[int, list[str]]],
) -> list[tuple[str, str, str]]:
    """Re-run the new doctor after the BDS change; return the blocking FAILs."""

    _print("update: re-running the new version's doctor after the BDS change")
    returncode, lines = doctor(new_python, paths.root)
    for line in lines:
        _print(line)
    if returncode not in (0, 1):
        raise UpdateError(
            f"the new version's doctor exited with {returncode} after the BDS change; keeping the old version"
        )
    results = parse_doctor_lines(lines)
    if returncode == 1 and not any(status == "FAIL" for status, _name, _message in results):
        raise UpdateError(
            "the new version's doctor failed in an unrecognized output format after the BDS change; "
            "keeping the old version"
        )
    return blocking_failures(results, paths)


@uses_instance_lock("update --rollback", label="update")
def run_rollback(
    paths: InstancePaths,
    windows: bool | None = None,
    *,
    web_token: Callable[[], str | None] = read_web_token,
    web_deploy: Callable[[Path, Path, str], int] = run_web_deploy_subprocess,
) -> int:
    """Switch ``app/current`` back to the most recent verified previous version."""

    refusal = _check_refusals(paths)
    if refusal is not None:
        return refusal
    try:
        current = _read_current(paths)
    except UpdateError as error:
        return _fail(f"FAIL update: {error}")
    if current is None:
        return _fail(f"FAIL update: {paths.app_current} is missing or empty; there is no active version to roll back")
    app_root = paths.root / "app"
    if not app_root.is_dir():
        return _fail(f"FAIL update: {app_root} does not exist; there is no previous version to roll back to")

    on_windows = _on_windows(windows)
    python_name = _python_name(on_windows)
    history = _read_version_history(app_root)
    previous: Path | None = None
    if history is not None:
        for version in reversed(history):
            if version == current or not _valid_history_version(version):
                continue
            candidate = app_root / version
            if _version_has_interpreter(candidate, python_name):
                previous = candidate
                break
        if previous is None:
            return _fail(
                "FAIL update: no previous version recorded in app/history.json still exists with its Python interpreter"
            )
    else:
        _print(
            "update: note: version history was unavailable (app/history.json); choosing among verified "
            "version directories by modification time"
        )
        candidates = [
            entry
            for entry in app_root.iterdir()
            if entry.is_dir()
            and entry.name != current
            and not entry.name.startswith(".")
            and _version_has_interpreter(entry, python_name)
        ]
        if not candidates:
            return _fail(
                f"FAIL update: no previous version directory with {_python_name(on_windows)} is present in {app_root}"
            )
        previous = max(candidates, key=lambda entry: (entry.stat().st_mtime, entry.name))

    # Carry Group and script changes back first; the previous version may predate state/ (P7).
    try:
        for message in rollback_stores(_store_layout(paths)):
            _print(f"update: {message}")
    except (StoreError, ConfigError) as error:
        return _fail(f"FAIL update: {error}; app/current still names {current}")
    atomic_write_text(paths.app_current, f"{previous.name}\n")
    _record_version_switch(paths, current, previous.name)
    _print(f"update: app/current now names {previous.name} (was {current}; {current} is kept in app/)")
    _redeploy_web(paths, previous.name, previous / python_name, web_token, web_deploy)
    _print(_next_steps(on_windows))
    _print("update: note: doctor refuses to start when the server's BDS does not match the rolled-back version's lock")
    return 0
