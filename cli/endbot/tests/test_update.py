"""Tests for `endbot update` (extract, doctor gate, switch, rollback) — docs/OPERATIONS.md, "Updating and rolling back".

Synthetic bundle archives and fake new-version doctor/acquisition hooks only:
no network, no real BDS, no real bundled Python.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fakeinstance import build_bds_dir, simulate_bds_download

from endbot_cli.instance import InstancePaths
from endbot_cli.lock import load_lock
from endbot_cli.updatecmd import (
    UpdateError,
    _rename_with_retry,
    read_web_token,
    run_doctor_subprocess,
    run_rollback,
    run_update,
    run_web_deploy_subprocess,
)


def make_bundle_zip(path: Path, version: str, *, launcher: str | None = "endbot.cmd", with_python: bool = True) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        if with_python:
            bundle.writestr(f"app/{version}/python/python.exe", b"fake python")
        bundle.writestr(f"app/{version}/node/node.exe", b"fake node")
        bundle.writestr(f"app/{version}/runtime/src/cli.js", b"// runtime\n")
        if launcher is not None:
            bundle.writestr(launcher, b"@echo off\r\nrem launcher v2\r\n")
        bundle.writestr("LICENSE", b"license text\n")
    return path


def make_sums(archive: Path, digest: str | None = None, name: str | None = None) -> Path:
    sums = archive.parent / "SHA256SUMS"
    actual = digest or hashlib.sha256(archive.read_bytes()).hexdigest()
    sums.write_text(f"{actual}  {name or archive.name}\n", encoding="utf-8")
    return sums


def make_app_version(root: Path, version: str) -> Path:
    """Create a fake installed version with both platform interpreters (rollback validation tests)."""

    app = root / "app" / version
    (app / "python" / "bin").mkdir(parents=True)
    (app / "python" / "python.exe").write_bytes(b"fake python")
    (app / "python" / "bin" / "python3").write_bytes(b"fake python")
    return app


def file_bytes(root: Path) -> dict[str, bytes]:
    """Every regular file under ``root``, keyed by its POSIX relative path."""

    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class FakeDoctor:
    """Queued fake for the new version's doctor; records (python, instance) calls."""

    def __init__(self, *responses: tuple[int, list[str]]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, python: Path, instance_root: Path) -> tuple[int, list[str]]:
        self.calls.append((Path(python), Path(instance_root)))
        if not self.responses:
            return 0, ["PASS config: ok"]
        return self.responses.pop(0)


class RecordingAcquire:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, Path]] = []

    def __call__(self, python: Path, server: Path) -> None:
        self.calls.append((Path(python), Path(server)))
        simulate_bds_download(Path(server))


class MutatingAcquire(RecordingAcquire):
    """A fake acquisition that really changes existing files and adds one, like a BDS replacement."""

    def __call__(self, python: Path, server: Path) -> None:
        super().__call__(python, server)
        server = Path(server)
        (server / "version.txt").write_text("26.99.1", encoding="utf-8")
        (server / "bedrock_server").write_bytes(b"new-bds-binary")
        (server / "new-bds.dll").write_bytes(b"added by the new BDS")
        (server / "behavior_packs" / "vanilla" / "contents.json").write_text('{"new": true}\n', encoding="utf-8")


class FailingAcquire(MutatingAcquire):
    def __call__(self, python: Path, server: Path) -> None:
        super().__call__(python, server)
        raise RuntimeError("download interrupted")


class UpdateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.paths = InstancePaths.for_root(self.root)
        self.lock = load_lock()
        build_bds_dir(self.root / "server", version="26.70", worlds=True)
        self.paths.endbot_toml.parent.mkdir(exist_ok=True)
        self.paths.endbot_toml.write_text(
            "[server]\npath = 'server'\n[controllers]\ngamertags = []\n[runtime]\ncontrol-port = 19142\n",
            encoding="utf-8",
        )
        make_app_version(self.root, "0.1.0")
        (self.root / "app" / "0.1.0" / "keep.txt").write_text("old app\n", encoding="utf-8")
        self.paths.app_current.write_text("0.1.0\n", encoding="utf-8")
        self.archive = make_bundle_zip(self.root / "endbot-0.2.0-test.zip", "0.2.0")

    def run_update(self, archive: Path | None = None, **kwargs) -> tuple[int, str, str]:
        kwargs.setdefault("doctor", FakeDoctor())
        kwargs.setdefault("acquire", RecordingAcquire())
        kwargs.setdefault("windows", True)
        kwargs.setdefault("verify", False)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_update(self.paths, self.archive if archive is None else archive, **kwargs)
        return code, stdout.getvalue(), stderr.getvalue()


class RenameRetryTests(UpdateTestCase):
    def test_permission_errors_are_retried_with_the_injected_sleep(self) -> None:
        source = Path("staging")
        target = Path("target")
        calls: list[tuple[Path, Path]] = []
        sleeps: list[float] = []

        def rename(rename_source: Path, rename_target: Path) -> None:
            calls.append((rename_source, rename_target))
            if len(calls) < 3:
                raise PermissionError(5, "Access is denied")

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            _rename_with_retry(source, target, rename=rename, sleep=sleeps.append)

        self.assertEqual(calls, [(source, target)] * 3)
        self.assertEqual(sleeps, [0.5, 0.5])
        self.assertEqual(stdout.getvalue().count("update: retrying the move of"), 2)
        self.assertIn("Access is denied", stdout.getvalue())

    def test_the_last_permission_error_is_not_retried(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def rename(_source: Path, _target: Path) -> None:
            nonlocal calls
            calls += 1
            raise PermissionError(32, "The process cannot access the file because it is being used by another process")

        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(PermissionError):
            _rename_with_retry(Path("staging"), Path("target"), rename=rename, sleep=sleeps.append)

        self.assertEqual(calls, 10)
        self.assertEqual(sleeps, [0.5] * 9)
        self.assertEqual(stdout.getvalue().count("update: retrying the move of"), 9)

    def test_other_os_errors_are_not_retried(self) -> None:
        calls = 0
        sleeps: list[float] = []
        failure = OSError("not a sharing error")

        def rename(_source: Path, _target: Path) -> None:
            nonlocal calls
            calls += 1
            raise failure

        with self.assertRaises(OSError) as raised:
            _rename_with_retry(Path("staging"), Path("target"), rename=rename, sleep=sleeps.append)

        self.assertIs(raised.exception, failure)
        self.assertEqual(calls, 1)
        self.assertEqual(sleeps, [])

    def test_update_retries_a_transient_sharing_error_when_moving_staging(self) -> None:
        original_rename = Path.rename
        real_retry = _rename_with_retry
        staging = self.root / "app" / ".staging-0.2.0"
        target = self.root / "app" / "0.2.0"
        denied: list[tuple[Path, Path]] = []

        def deny_first_staging_move(path: Path, destination: Path) -> None:
            if path == staging and destination == target and not denied:
                denied.append((path, destination))
                raise PermissionError(5, "Access is denied")
            original_rename(path, destination)

        def retry_without_sleep(source: Path, destination: Path, **kwargs) -> None:
            kwargs["sleep"] = lambda _seconds: None
            real_retry(source, destination, **kwargs)

        with (
            patch.object(Path, "rename", deny_first_staging_move),
            patch("endbot_cli.updatecmd._rename_with_retry", retry_without_sleep),
        ):
            code, out, err = self.run_update()

        self.assertEqual(code, 0, err)
        self.assertEqual(denied, [(staging, target)])
        self.assertEqual(out.count("update: retrying the move of"), 1)
        self.assertTrue(target.is_dir())
        self.assertFalse(staging.exists())

    def test_the_failure_rollback_move_also_retries_a_transient_sharing_error(self) -> None:
        original_rename = Path.rename
        real_retry = _rename_with_retry
        staging = self.root / "app" / ".staging-0.2.0"
        target = self.root / "app" / "0.2.0"
        denied: list[tuple[Path, Path]] = []

        def deny_first_move_back(path: Path, destination: Path) -> None:
            if path == target and destination == staging and not denied:
                denied.append((path, destination))
                raise PermissionError(32, "The process cannot access the file because it is being used")
            original_rename(path, destination)

        def retry_without_sleep(source: Path, destination: Path, **kwargs) -> None:
            kwargs["sleep"] = lambda _seconds: None
            real_retry(source, destination, **kwargs)

        def fail_current_write(_path: Path, _text: str) -> None:
            raise UpdateError("current write failed")

        with (
            patch.object(Path, "rename", deny_first_move_back),
            patch("endbot_cli.updatecmd._rename_with_retry", retry_without_sleep),
            patch("endbot_cli.updatecmd.atomic_write_text", fail_current_write),
        ):
            code, out, err = self.run_update()

        self.assertEqual(code, 1)
        self.assertIn("current write failed", err)
        self.assertEqual(denied, [(target, staging)])
        self.assertEqual(out.count("update: retrying the move of"), 1)
        self.assertTrue(staging.is_dir())
        self.assertFalse(target.exists())
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")


class ExtractSwitchTests(UpdateTestCase):
    def test_happy_path_extracts_switches_and_replaces_the_launcher(self) -> None:
        old_endbot_toml = self.paths.endbot_toml.read_bytes()
        state_file = self.root / "state" / "secrets" / "control.token"
        state_file.parent.mkdir(parents=True)
        state_file.write_text("token\n", encoding="utf-8")

        doctor = FakeDoctor((0, ["PASS config: ok"]))
        code, out, err = self.run_update(doctor=doctor)
        self.assertEqual(code, 0, err)
        self.assertTrue((self.root / "app" / "0.2.0" / "python" / "python.exe").is_file())
        self.assertTrue((self.root / "app" / "0.2.0" / "runtime" / "src" / "cli.js").is_file())
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.2.0\n")
        self.assertEqual((self.root / "endbot.cmd").read_bytes(), b"@echo off\r\nrem launcher v2\r\n")
        self.assertTrue((self.root / "app" / "0.1.0" / "keep.txt").is_file())
        self.assertEqual(self.paths.endbot_toml.read_bytes(), old_endbot_toml)
        self.assertEqual(state_file.read_text(encoding="utf-8"), "token\n")
        self.assertFalse((self.root / "server" / "endstone.toml").exists())
        staged_python = self.root / "app" / ".staging-0.2.0" / "python" / "python.exe"
        self.assertEqual(doctor.calls, [(staged_python, self.root)])
        self.assertFalse((self.root / "app" / ".staging-0.2.0").exists())
        history = json.loads((self.root / "app" / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history, ["0.1.0", "0.2.0"])
        self.assertIn("app/current now names 0.2.0", out)
        self.assertIn("--rollback", out)

    def test_existing_target_is_refused_without_force(self) -> None:
        (self.root / "app" / "0.2.0").mkdir()
        code, _out, err = self.run_update()
        self.assertEqual(code, 1)
        self.assertIn("--force", err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")

    def test_force_replaces_an_existing_target(self) -> None:
        (self.root / "app" / "0.2.0").mkdir()
        (self.root / "app" / "0.2.0" / "stale.txt").write_text("stale\n", encoding="utf-8")
        code, _out, err = self.run_update(force=True)
        self.assertEqual(code, 0, err)
        self.assertFalse((self.root / "app" / "0.2.0" / "stale.txt").exists())

    def test_replacing_the_current_version_is_refused_even_with_force(self) -> None:
        current_archive = make_bundle_zip(self.root / "endbot-0.1.0-test.zip", "0.1.0")
        code, _out, err = self.run_update(current_archive, force=True)
        self.assertEqual(code, 1)
        self.assertIn("active version", err)
        self.assertEqual((self.root / "app" / "0.1.0" / "keep.txt").read_text(encoding="utf-8"), "old app\n")

    def test_bundle_without_python_is_refused(self) -> None:
        broken = make_bundle_zip(self.root / "endbot-0.3.0-test.zip", "0.3.0", with_python=False)
        code, _out, err = self.run_update(broken)
        self.assertEqual(code, 1)
        self.assertIn("python", err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertFalse((self.root / "app" / "0.3.0").exists())
        self.assertTrue((self.root / "app" / ".staging-0.3.0").is_dir())

    def test_bundle_without_launcher_is_refused(self) -> None:
        broken = make_bundle_zip(self.root / "endbot-0.3.0-test.zip", "0.3.0", launcher=None)
        code, _out, err = self.run_update(broken)
        self.assertEqual(code, 1)
        self.assertIn("launcher", err)

    def test_zip_slip_member_is_refused(self) -> None:
        evil = self.root / "endbot-0.2.1-test.zip"
        with zipfile.ZipFile(evil, "w") as bundle:
            bundle.writestr("app/0.2.1/python/python.exe", b"x")
            bundle.writestr("../evil.txt", b"evil")
            bundle.writestr("endbot.cmd", b"launcher")
        code, _out, err = self.run_update(evil)
        self.assertEqual(code, 1)
        self.assertIn("safe relative path", err)
        self.assertFalse((self.root / "evil.txt").exists())

    def test_wrong_archive_type_for_this_platform_is_refused(self) -> None:
        tarball = self.root / "endbot-0.2.0-test.tar.gz"
        tarball.write_bytes(b"not really a tarball")
        code, _out, err = self.run_update(tarball)
        self.assertEqual(code, 1)
        self.assertIn(".zip", err)

    def test_missing_archive_is_refused(self) -> None:
        code, _out, err = self.run_update(self.root / "no-such.zip")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", err)


class SumsTests(UpdateTestCase):
    def test_sums_mismatch_refuses_before_extraction(self) -> None:
        make_sums(self.archive, digest="0" * 64)
        code, _out, err = self.run_update(verify=True)
        self.assertEqual(code, 1)
        self.assertIn("does not match", err)
        self.assertFalse((self.root / "app" / "0.2.0").exists())

    def test_matching_sums_beside_the_archive_are_used_by_default(self) -> None:
        make_sums(self.archive)
        code, _out, err = self.run_update(verify=True)
        self.assertEqual(code, 0, err)

    def test_explicit_sums_path_is_used(self) -> None:
        sums = self.root / "elsewhere" / "SUMS"
        sums.parent.mkdir()
        sums.write_text(
            f"{hashlib.sha256(self.archive.read_bytes()).hexdigest()}  {self.archive.name}\n", encoding="utf-8"
        )
        code, _out, err = self.run_update(sums=sums, verify=True)
        self.assertEqual(code, 0, err)

    def test_sums_without_an_entry_for_the_archive_refuses(self) -> None:
        sums = self.root / "SHA256SUMS"
        sums.write_text("d  other-file.zip\n", encoding="utf-8")
        code, _out, err = self.run_update(sums=sums, verify=True)
        self.assertEqual(code, 1)
        self.assertIn("no entry", err)

    def test_missing_sums_refuses_and_leaves_the_instance_untouched(self) -> None:
        before = file_bytes(self.root)
        code, _out, err = self.run_update(verify=True)
        self.assertEqual(code, 1)
        self.assertIn("no SHA256SUMS", err)
        self.assertIn("same release", err)
        self.assertIn("--sums PATH", err)
        self.assertIn("--no-verify", err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertFalse((self.root / "app" / "0.2.0").exists())
        self.assertFalse((self.root / "app" / ".staging-0.2.0").exists())
        after = file_bytes(self.root)
        after.pop("state/run/instance.lock", None)
        self.assertEqual(after, before)

    def test_no_verify_proceeds_and_warns(self) -> None:
        code, out, err = self.run_update(verify=False)
        self.assertEqual(code, 0, err)
        self.assertIn("WARN: integrity is NOT verified (--no-verify)", out)

    def test_no_verify_with_sums_is_refused(self) -> None:
        code, _out, err = self.run_update(sums=make_sums(self.archive), verify=False)
        self.assertEqual(code, 1)
        self.assertIn("contradict", err)
        self.assertFalse((self.root / "app" / "0.2.0").exists())


class DoctorGateTests(UpdateTestCase):
    def test_other_doctor_fail_keeps_the_old_version(self) -> None:
        doctor = FakeDoctor((1, ["FAIL config: endbot.toml is broken", "PASS server-dir: ok"]))
        code, out, _err = self.run_update(doctor=doctor)
        self.assertEqual(code, 1)
        self.assertIn("keeping app/current", out)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertFalse((self.root / "app" / "0.2.0").exists())
        self.assertTrue((self.root / "app" / ".staging-0.2.0").is_dir())  # kept for inspection
        self.assertIn(".staging-0.2.0", out)

    def test_first_start_tolerable_failures_do_not_block(self) -> None:
        # The instance has never started: state/secrets has no keys or token yet.
        doctor = FakeDoctor(
            (1, ["FAIL control-token: missing", "FAIL local-bot-auth: missing", "FAIL endstone-version: other problem"])
        )
        code, _out, _err = self.run_update(doctor=doctor)
        self.assertEqual(code, 1)  # endstone-version still blocks
        doctor = FakeDoctor((1, ["FAIL control-token: missing", "FAIL local-bot-auth: missing"]))
        code, _out, err = self.run_update(
            doctor=doctor, archive=make_bundle_zip(self.root / "endbot-0.2.2-test.zip", "0.2.2")
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.2.2\n")

    def test_crashing_doctor_keeps_the_old_version(self) -> None:
        doctor = FakeDoctor((3, ["Traceback (most recent call last)"]))
        code, _out, err = self.run_update(doctor=doctor)
        self.assertEqual(code, 1)
        self.assertIn("exited with 3", err)

    def test_unparseable_doctor_failure_keeps_the_old_version(self) -> None:
        doctor = FakeDoctor((1, ["something went wrong in a future format"]))
        code, _out, err = self.run_update(doctor=doctor)
        self.assertEqual(code, 1)
        self.assertIn("unrecognized output format", err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")


class BdsChangeTests(UpdateTestCase):
    def test_bds_version_mismatch_triggers_backup_and_install_step(self) -> None:
        doctor = FakeDoctor(
            (1, ["FAIL bds-version: version.txt says '26.70' but endstone.lock locks '26.99.1'"]),
            (0, ["PASS bds-version: matching locked BDS"]),
        )
        acquire = RecordingAcquire()
        code, out, err = self.run_update(doctor=doctor, acquire=acquire)
        self.assertEqual(code, 0, err)
        self.assertEqual(
            acquire.calls,
            [(self.root / "app" / ".staging-0.2.0" / "python" / "python.exe", self.root / "server")],
        )
        self.assertEqual(len(doctor.calls), 2)
        backups = [entry for entry in self.paths.backups.iterdir() if entry.is_dir()]
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "manifest.json").is_file())
        self.assertTrue((backups[0] / "server.properties").is_file())
        self.assertFalse((backups[0] / "worlds").exists())
        self.assertIn("re-running the new version's doctor", out)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.2.0\n")
        self.assertEqual(list(self.paths.backups.glob("update-snapshot-*")), [])
        history = json.loads((self.root / "app" / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history, ["0.1.0", "0.2.0"])

    def test_bds_change_with_backup_worlds_copies_worlds(self) -> None:
        doctor = FakeDoctor((1, ["FAIL bds-version: mismatch"]), (0, ["PASS bds-version: ok"]))
        code, out, err = self.run_update(doctor=doctor, acquire=RecordingAcquire(), backup_worlds=True)
        self.assertEqual(code, 0, err)
        backups = [entry for entry in self.paths.backups.iterdir() if entry.is_dir()]
        self.assertTrue((backups[0] / "worlds" / "world" / "level.dat").is_file())
        self.assertNotIn("--backup-worlds had no effect", out)

    def test_still_failing_doctor_after_bds_change_restores_the_old_bds(self) -> None:
        before = file_bytes(self.root / "server")
        doctor = FakeDoctor(
            (1, ["FAIL bds-version: mismatch"]),
            (1, ["FAIL bds-version: still mismatched"]),
        )
        code, out, _err = self.run_update(doctor=doctor, acquire=MutatingAcquire())
        self.assertEqual(code, 1)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertIn("keeping app/current", out)
        self.assertIn("BDS was restored to the old version", out)
        self.assertEqual(file_bytes(self.root / "server"), before)
        self.assertFalse((self.root / "server" / "new-bds.dll").exists())
        self.assertEqual((self.root / "server" / "version.txt").read_text(encoding="utf-8"), "26.70")
        self.assertEqual(list(self.paths.backups.glob("update-snapshot-*")), [])
        self.assertFalse((self.root / "app" / "0.2.0").exists())
        self.assertTrue((self.root / "app" / ".staging-0.2.0").is_dir())

    def test_acquisition_raising_restores_the_old_bds(self) -> None:
        before = file_bytes(self.root / "server")
        doctor = FakeDoctor((1, ["FAIL bds-version: mismatch"]))
        code, out, err = self.run_update(doctor=doctor, acquire=FailingAcquire())
        self.assertEqual(code, 1)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertIn("download interrupted", err)
        self.assertIn("BDS was restored to the old version", out)
        self.assertEqual(file_bytes(self.root / "server"), before)
        self.assertFalse((self.root / "server" / "new-bds.dll").exists())
        self.assertEqual(list(self.paths.backups.glob("update-snapshot-*")), [])
        self.assertFalse((self.root / "app" / "0.2.0").exists())
        self.assertTrue((self.root / "app" / ".staging-0.2.0").is_dir())

    def test_the_restore_never_touches_worlds_or_logs(self) -> None:
        class TouchingAcquire(MutatingAcquire):
            def __call__(self, python: Path, server: Path) -> None:
                super().__call__(python, server)
                server = Path(server)
                (server / "worlds" / "world" / "written-during-acquisition.tmp").write_bytes(b"world")
                (server / "logs").mkdir(exist_ok=True)
                (server / "logs" / "acquisition.log").write_text("new log\n", encoding="utf-8")

        log = self.root / "server" / "logs" / "acquisition.log"
        log.parent.mkdir()
        log.write_text("old log\n", encoding="utf-8")
        doctor = FakeDoctor((1, ["FAIL bds-version: mismatch"]), (1, ["FAIL bds-version: still mismatched"]))
        code, _out, _err = self.run_update(doctor=doctor, acquire=TouchingAcquire())
        self.assertEqual(code, 1)
        self.assertTrue((self.root / "server" / "worlds" / "world" / "written-during-acquisition.tmp").is_file())
        self.assertEqual(log.read_text(encoding="utf-8"), "new log\n")
        self.assertFalse((self.root / "server" / "new-bds.dll").exists())
        self.assertEqual((self.root / "server" / "version.txt").read_text(encoding="utf-8"), "26.70")

    def test_recheck_raising_restores_the_old_bds(self) -> None:
        before = file_bytes(self.root / "server")
        calls = 0

        def doctor(_python: Path, _root: Path) -> tuple[int, list[str]]:
            nonlocal calls
            calls += 1
            if calls == 1:
                return 1, ["FAIL bds-version: mismatch"]
            raise RuntimeError("doctor crashed")

        code, out, err = self.run_update(doctor=doctor, acquire=MutatingAcquire())
        self.assertEqual(code, 1)
        self.assertIn("doctor crashed", err)
        self.assertIn("BDS was restored to the old version", out)
        self.assertEqual(file_bytes(self.root / "server"), before)
        self.assertEqual(list(self.paths.backups.glob("update-snapshot-*")), [])
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")


class BackupWorldsMessageTests(UpdateTestCase):
    message = "--backup-worlds had no effect"

    def test_backup_worlds_without_a_bds_change_says_no_backup_was_made(self) -> None:
        code, out, err = self.run_update(backup_worlds=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count(self.message), 1)
        self.assertIn("the BDS version did not change, so no backup was made", out)

    def test_no_backup_worlds_flag_says_nothing(self) -> None:
        code, out, err = self.run_update()
        self.assertEqual(code, 0, err)
        self.assertNotIn(self.message, out)

    def test_a_refused_update_says_nothing(self) -> None:
        doctor = FakeDoctor((1, ["FAIL config: broken"]))
        code, out, _err = self.run_update(doctor=doctor, backup_worlds=True)
        self.assertEqual(code, 1)
        self.assertNotIn(self.message, out)


class RollbackTests(UpdateTestCase):
    def rollback(self) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = run_rollback(self.paths, windows=True)
        return code, stdout.getvalue(), stderr.getvalue()

    def install(self, version: str, mtime: int | None = None) -> Path:
        app = make_app_version(self.root, version)
        if mtime is not None:
            os.utime(app, (mtime, mtime))
        return app

    def test_rollback_without_history_falls_back_to_verified_mtime_and_ignores_staging(self) -> None:
        self.install("0.2.0", 2_000_000_000)
        staging = self.install(".staging-0.9.0", 2_000_000_100)
        broken = self.root / "app" / "0.8.0"
        broken.mkdir()
        os.utime(broken, (2_000_000_200, 2_000_000_200))
        os.utime(self.root / "app" / "0.1.0", (1_000_000_000, 1_000_000_000))
        self.paths.app_current.write_text("0.2.0\n", encoding="utf-8")
        code, out, err = self.rollback()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertIn("history was unavailable", out)
        self.assertIn("app/current now names 0.1.0", out)
        self.assertTrue(staging.is_dir())
        history = json.loads((self.root / "app" / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history, ["0.2.0", "0.1.0"])

    def test_rollback_skips_a_newer_directory_that_is_not_in_history(self) -> None:
        self.install("0.2.0", 2_000_000_000)
        self.install("0.3.0", 2_000_000_100)
        os.utime(self.root / "app" / "0.1.0", (1_000_000_000, 1_000_000_000))
        (self.root / "app" / "history.json").write_text('["0.1.0", "0.2.0"]\n', encoding="utf-8")
        self.paths.app_current.write_text("0.2.0\n", encoding="utf-8")
        code, out, err = self.rollback()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertNotIn("0.3.0", out)
        history = json.loads((self.root / "app" / "history.json").read_text(encoding="utf-8"))
        self.assertEqual(history, ["0.1.0", "0.2.0", "0.1.0"])

    def test_rollback_skips_a_history_entry_whose_interpreter_is_missing(self) -> None:
        self.install("0.2.0")
        (self.root / "app" / "0.2.0" / "python" / "python.exe").unlink()
        self.install("0.3.0")
        (self.root / "app" / "history.json").write_text(
            '["0.1.0", "0.2.0", "0.3.0"]\n', encoding="utf-8"
        )
        self.paths.app_current.write_text("0.3.0\n", encoding="utf-8")
        code, _out, err = self.rollback()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")

    def test_rollback_without_a_previous_version_refuses(self) -> None:
        code, _out, err = self.rollback()
        self.assertEqual(code, 1)
        self.assertIn("no previous version", err)

    def test_rollback_refuses_while_a_supervisor_runs(self) -> None:
        self.paths.state_run.mkdir(parents=True)
        (self.paths.state_run / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
        code, _out, err = self.rollback()
        self.assertEqual(code, 1)
        self.assertIn("supervisor", err)


class RefusalTests(UpdateTestCase):
    def test_running_supervisor_refuses_the_update(self) -> None:
        self.paths.state_run.mkdir(parents=True)
        (self.paths.state_run / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")
        code, _out, err = self.run_update()
        self.assertEqual(code, 1)
        self.assertIn("supervisor", err)

    def test_missing_endbot_toml_refuses_the_update(self) -> None:
        self.paths.endbot_toml.unlink()
        code, _out, err = self.run_update()
        self.assertEqual(code, 1)
        self.assertIn("endbot setup", err)


class WebRedeployTests(UpdateTestCase):
    """docs/WEB.md P9: the Worker follows the version now current, and never holds the update back."""

    def setUp(self) -> None:
        super().setUp()
        self.deploys: list[tuple[Path, Path, str]] = []
        self.deploy_code = 0
        self.token: str | None = "cf-token"
        self.current_at_deploy: list[str] = []

    def web_on(self) -> None:
        with self.paths.endbot_toml.open("a", encoding="utf-8") as handle:
            handle.write("[web]\nenabled = true\norigin = 'https://endbot.example'\naccount-id = 'a1'\n"
                         "worker-name = 'endbot'\n")

    def local_web_on(self) -> None:
        with self.paths.endbot_toml.open("a", encoding="utf-8") as handle:
            handle.write("[web]\nenabled = true\nlocal = true\nlocal-port = 20144\n")

    def web_token(self) -> str | None:
        return self.token

    def web_deploy(self, python: Path, root: Path, token: str) -> int:
        self.deploys.append((python, root, token))
        self.current_at_deploy.append(self.paths.app_current.read_text(encoding="utf-8").strip())
        return self.deploy_code

    def archive_with_web(self) -> Path:
        with zipfile.ZipFile(self.archive, "a") as bundle:
            bundle.writestr("app/0.2.0/web/manifest.json", "{}")
        return self.archive

    def update(self, **kwargs) -> tuple[int, str, str]:
        return self.run_update(self.archive_with_web(), web_token=self.web_token, web_deploy=self.web_deploy, **kwargs)

    def rollback(self, *, with_web: bool) -> tuple[int, str]:
        (self.root / "app" / "0.2.0").mkdir()
        os.utime(self.root / "app" / "0.1.0", (2_000_000_000, 2_000_000_000))
        os.utime(self.root / "app" / "0.2.0", (2_000_000_001, 2_000_000_001))
        self.paths.app_current.write_text("0.2.0\n", encoding="utf-8")
        if with_web:
            (self.root / "app" / "0.1.0" / "web").mkdir()
            (self.root / "app" / "0.1.0" / "web" / "manifest.json").write_text("{}", encoding="utf-8")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = run_rollback(self.paths, True, web_token=self.web_token, web_deploy=self.web_deploy)
        return code, stdout.getvalue()

    def test_without_the_web_nothing_asks_for_a_token(self) -> None:
        def refuse() -> None:
            raise AssertionError("asked for a token")

        code, _out, err = self.run_update(self.archive_with_web(), web_token=refuse, web_deploy=self.web_deploy)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.deploys, [])

    def test_web_enabled_but_never_deployed_asks_nothing(self) -> None:
        with self.paths.endbot_toml.open("a", encoding="utf-8") as handle:
            handle.write("[web]\nenabled = true\n")
        self.assertEqual(self.update()[0], 0)
        self.assertEqual(self.deploys, [])

    def test_localhost_mode_skips_the_update_redeploy_without_asking_for_a_token(self) -> None:
        self.local_web_on()

        def refuse_token() -> str:
            raise AssertionError("asked for a Cloudflare token")

        def refuse_deploy(_python: Path, _root: Path, _token: str) -> int:
            raise AssertionError("redeployed the Worker")

        code, out, err = self.run_update(
            self.archive_with_web(), web_token=refuse_token, web_deploy=refuse_deploy
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("localhost mode is on"), 1)
        self.assertIn("serves the new bundle itself after restart", out)
        self.assertNotIn("Cloudflare API token", out)

    def test_an_update_redeploys_with_the_new_version_after_the_switch(self) -> None:
        self.web_on()
        code, out, err = self.update()
        self.assertEqual(code, 0, err)
        self.assertEqual(self.deploys, [(self.root / "app" / "0.2.0" / "python" / "python.exe", self.root, "cf-token")])
        self.assertEqual(self.current_at_deploy, ["0.2.0"])
        self.assertNotIn("cf-token", out + err)

    def test_a_refused_update_redeploys_nothing(self) -> None:
        self.web_on()
        doctor = FakeDoctor((1, ["FAIL config: broken"]))
        self.assertEqual(self.update(doctor=doctor)[0], 1)
        self.assertEqual(self.deploys, [])

    def test_no_token_completes_the_update_and_says_the_web_may_be_offline(self) -> None:
        self.web_on()
        self.token = None
        code, out, _err = self.update()
        self.assertEqual(code, 0)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.2.0\n")
        self.assertEqual(self.deploys, [])
        self.assertIn("offline until you run `endbot web deploy`", out)

    def test_a_failed_deploy_completes_the_update_and_says_so(self) -> None:
        self.web_on()
        self.deploy_code = 1
        code, out, _err = self.update()
        self.assertEqual(code, 0)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.2.0\n")
        self.assertIn("the deploy failed", out)

    def test_a_deploy_that_cannot_start_completes_the_update(self) -> None:
        self.web_on()

        def broken(_python: Path, _root: Path, _token: str) -> int:
            raise FileNotFoundError("python")

        code, out, _err = self.run_update(self.archive_with_web(), web_token=self.web_token, web_deploy=broken)
        self.assertEqual(code, 0)
        self.assertIn("could not run the deploy", out)

    def test_a_new_version_without_the_web_says_so_and_asks_nothing(self) -> None:
        self.web_on()
        code, out, _err = self.run_update(web_token=self.web_token, web_deploy=self.web_deploy)
        self.assertEqual(code, 0)
        self.assertEqual(self.deploys, [])
        self.assertIn("carries no web", out)

    def test_localhost_mode_skips_the_rollback_redeploy_without_asking_for_a_token(self) -> None:
        self.local_web_on()

        def refuse_token() -> str:
            raise AssertionError("asked for a Cloudflare token")

        def refuse_deploy(_python: Path, _root: Path, _token: str) -> int:
            raise AssertionError("redeployed the Worker")

        (self.root / "app" / "0.2.0").mkdir()
        self.paths.app_current.write_text("0.2.0\n", encoding="utf-8")
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = run_rollback(self.paths, True, web_token=refuse_token, web_deploy=refuse_deploy)
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue().count("localhost mode is on"), 1)
        self.assertIn("serves the new bundle itself after restart", stdout.getvalue())

    def test_a_rollback_redeploys_with_the_older_version(self) -> None:
        self.web_on()
        code, _out = self.rollback(with_web=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.deploys, [(self.root / "app" / "0.1.0" / "python" / "python.exe", self.root, "cf-token")])
        self.assertEqual(self.current_at_deploy, ["0.1.0"])

    def test_a_rollback_before_the_web_says_so(self) -> None:
        self.web_on()
        code, out = self.rollback(with_web=False)
        self.assertEqual(code, 0)
        self.assertEqual(self.deploys, [])
        self.assertIn("carries no web", out)

    def test_a_rollback_with_no_token_still_switches(self) -> None:
        self.web_on()
        self.token = None
        code, out = self.rollback(with_web=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.paths.app_current.read_text(encoding="utf-8"), "0.1.0\n")
        self.assertIn("offline until", out)


class WebTokenTests(unittest.TestCase):
    def test_the_environment_needs_no_prompt(self) -> None:
        def refuse(_prompt: str) -> str:
            raise AssertionError("prompted")

        self.assertEqual(read_web_token({"CLOUDFLARE_API_TOKEN": " t "}, refuse, False), "t")

    def test_no_terminal_means_no_token_and_no_prompt(self) -> None:
        def refuse(_prompt: str) -> str:
            raise AssertionError("prompted")

        self.assertIsNone(read_web_token({}, refuse, False))

    def test_a_service_with_no_stdin_means_no_token(self) -> None:
        closed = io.StringIO()
        closed.close()
        for stdin in (None, closed):
            with self.subTest(stdin=stdin), patch("sys.stdin", stdin):
                self.assertIsNone(read_web_token({}))

    def test_enter_skips(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(read_web_token({}, lambda _prompt: "  ", True))
            self.assertEqual(read_web_token({}, lambda _prompt: "t\n", True), "t")

    def test_an_interrupted_prompt_skips(self) -> None:
        for error in (EOFError, KeyboardInterrupt):
            def interrupted(_prompt: str, error: type[BaseException] = error) -> str:
                raise error

            with contextlib.redirect_stdout(io.StringIO()):
                self.assertIsNone(read_web_token({}, interrupted, True))


class SubprocessTests(unittest.TestCase):
    def test_the_web_deploy_gets_its_token_from_the_environment_never_argv(self) -> None:
        seen = {}

        def runner(command, **kwargs):
            seen.update(command=command, **kwargs)
            return SimpleNamespace(returncode=3)

        code = run_web_deploy_subprocess(Path("py"), Path("root"), "secret-token", runner=runner)
        self.assertEqual(code, 3)
        self.assertEqual(seen["command"], ["py", "-m", "endbot_cli", "--instance", "root", "web", "deploy"])
        self.assertEqual(seen["env"]["CLOUDFLARE_API_TOKEN"], "secret-token")
        self.assertNotIn("secret-token", " ".join(seen["command"]))

    def test_doctor_subprocess_uses_the_exact_documented_command(self) -> None:
        class Runner:
            def __init__(self) -> None:
                self.commands: list[list[str]] = []

            def __call__(self, command, **kwargs):
                self.commands.append(list(command))
                return SimpleNamespace(returncode=0, stdout="PASS config: ok\n", stderr="")

        runner = Runner()
        returncode, lines = run_doctor_subprocess(Path("py"), Path("inst"), runner=runner)
        self.assertEqual(returncode, 0)
        self.assertEqual(lines, ["PASS config: ok"])
        self.assertEqual(runner.commands, [["py", "-m", "endbot_cli", "--instance", "inst", "doctor"]])


if __name__ == "__main__":
    unittest.main()
