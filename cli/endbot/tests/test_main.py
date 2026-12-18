"""Tests for the `endbot` command-line entry point."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from fakeinstance import build_instance

from endbot_cli.__main__ import main
from endbot_cli.doctor import detect_endstone_version
from endbot_cli.instance import InstancePaths
from endbot_cli.lock import load_lock


class WebRevokeArgumentTests(unittest.TestCase):
    def test_exactly_one_of_a_target_or_site_sessions(self) -> None:
        from endbot_cli.commands import run_web_revoke

        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stderr(io.StringIO()) as stderr:
            paths = InstancePaths.for_root(Path(directory))
            self.assertEqual(run_web_revoke(paths, None), 1)
            self.assertEqual(run_web_revoke(paths, "Alice", site_sessions=True), 1)
        self.assertIn("either", stderr.getvalue())


class SecretArgumentTests(unittest.TestCase):
    def test_a_secret_typed_as_an_argument_is_refused_without_echoing_it(self) -> None:
        secret = "AIzaSyNOTAREALKEY0123456789"
        for command in (["ask", "set-key"], ["web", "rotate-key"], ["web", "deploy"]):
            for extra in ([secret], [f"--key={secret}"], [f"--stdin={secret}"], [f"--replace-worker={secret}"],
                          [f"--confirm-domain-change={secret}"]):
                with self.subTest(command=command, extra=extra), \
                        contextlib.redirect_stderr(io.StringIO()) as stderr, \
                        contextlib.redirect_stdout(io.StringIO()) as stdout, \
                        self.assertRaises(SystemExit) as raised:
                    main([*command, *extra])
                self.assertEqual(raised.exception.code, 2)
                self.assertNotIn(secret, stderr.getvalue() + stdout.getvalue())
                self.assertIn("never arguments", stderr.getvalue())

    def test_a_flag_without_its_value_is_refused_without_echoing_other_arguments(self) -> None:
        secret = "AIzaSyNOTAREALKEY0123456789"
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as raised:
            main(["web", "deploy", secret, "--account-id"])
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn(secret, stderr.getvalue())

    def test_other_commands_still_report_unrecognized_arguments(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()) as stderr, self.assertRaises(SystemExit) as raised:
            main(["stop", "surplus"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("unrecognized arguments: surplus", stderr.getvalue())


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.lock = load_lock()
        self.paths = build_instance(self.root, self.lock)

    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_doctor_prints_one_line_per_check(self) -> None:
        code, stdout, stderr = self.run_main(["--instance", str(self.root), "doctor"])
        # The endstone-version result depends on the environment it runs in.
        expected_code = 0 if detect_endstone_version() == self.lock.endstone_package_version else 1
        self.assertEqual(code, expected_code)
        self.assertEqual(stderr, "")
        lines = stdout.splitlines()
        self.assertIn("config", lines[0])
        for line in lines:
            self.assertRegex(line, r"^(PASS|WARN|FAIL|SKIP) [a-z-]+: .+")

    def test_doctor_before_the_first_start_warns_about_missing_secrets(self) -> None:
        self.paths.control_token.unlink(missing_ok=True)
        self.paths.owner_public_key.unlink(missing_ok=True)
        (self.paths.state_run / "last-exit.json").unlink(missing_ok=True)
        _code, stdout, _stderr = self.run_main(["--instance", str(self.root), "doctor"])
        self.assertIn("WARN control-token:", stdout)
        self.assertIn("expected before the first `endbot start`", stdout)
        self.assertNotIn("FAIL control-token:", stdout)

        self.paths.state_run.mkdir(parents=True, exist_ok=True)
        (self.paths.state_run / "last-exit.json").write_text("{}", encoding="utf-8")
        _code, stdout, _stderr = self.run_main(["--instance", str(self.root), "doctor"])
        self.assertIn("FAIL control-token:", stdout)

    def test_setup_is_wired_and_still_dry_run_only(self) -> None:
        empty = Path(self.directory.name) / "empty"
        empty.mkdir()
        code, stdout, stderr = self.run_main(
            ["--instance", str(empty), "setup", "--fresh", "--controller", "ExampleTag"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr, "")
        self.assertIn("plan (fresh)", stdout)
        self.assertIn("download BDS", stdout)
        self.assertFalse((empty / "endbot.toml").exists())

    def test_setup_refuses_an_instance_that_already_exists(self) -> None:
        code, _stdout, stderr = self.run_main(["--instance", str(self.root), "setup", "--fresh"])
        self.assertEqual(code, 1)
        self.assertIn("endbot.toml already exists", stderr)

    def test_setup_transport_option_reaches_the_dry_run_plan(self) -> None:
        empty = self.root / "empty"
        empty.mkdir()
        code, out, err = self.run_main(["--instance", str(empty), "setup", "--fresh", "--transport", "nethernet"])
        self.assertEqual(code, 0, err)
        self.assertIn("transport = 'nethernet'", out)
        self.assertFalse((empty / "endbot.toml").exists())

    def test_update_requires_exactly_one_of_archive_or_rollback(self) -> None:
        code, _stdout, stderr = self.run_main(["--instance", str(self.root), "update"])
        self.assertEqual(code, 2)
        self.assertIn("exactly one", stderr)
        code, _stdout, stderr = self.run_main(["--instance", str(self.root), "update", "bundle.zip", "--rollback"])
        self.assertEqual(code, 2)
        self.assertIn("exactly one", stderr)

    def test_update_verifies_by_default(self) -> None:
        from unittest.mock import patch

        with patch("endbot_cli.__main__.run_update", return_value=0) as handler:
            code, _stdout, stderr = self.run_main(["--instance", str(self.root), "update", "bundle.zip"])
        self.assertEqual(code, 0, stderr)
        handler.assert_called_once_with(
            self.paths,
            Path("bundle.zip"),
            sums=None,
            verify=True,
            force=False,
            backup_worlds=False,
        )

    def test_update_no_verify_is_wired(self) -> None:
        from unittest.mock import patch

        with patch("endbot_cli.__main__.run_update", return_value=0) as handler:
            code, _stdout, stderr = self.run_main(
                ["--instance", str(self.root), "update", "bundle.zip", "--no-verify"]
            )
        self.assertEqual(code, 0, stderr)
        handler.assert_called_once_with(
            self.paths,
            Path("bundle.zip"),
            sums=None,
            verify=False,
            force=False,
            backup_worlds=False,
        )

    def test_update_no_verify_and_sums_is_a_usage_error(self) -> None:
        code, _stdout, stderr = self.run_main(
            ["--instance", str(self.root), "update", "bundle.zip", "--sums", "SHA256SUMS", "--no-verify"]
        )
        self.assertEqual(code, 2)
        self.assertIn("contradict", stderr)

    def test_update_rollback_is_wired(self) -> None:
        code, _stdout, stderr = self.run_main(["--instance", str(self.root), "update", "--rollback"])
        self.assertEqual(code, 1)
        self.assertIn("app", stderr)  # no previous version in this instance

    def test_missing_instance_directory_fails(self) -> None:
        missing = self.root / "missing"
        code, stdout, stderr = self.run_main(["--instance", str(missing), "doctor"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--instance", stderr)

    def test_live_flag_is_accepted(self) -> None:
        code, stdout, _ = self.run_main(["--instance", str(self.root), "doctor", "--live"])
        self.assertIn("runtime", stdout)
        self.assertIn(code, (0, 1))

    def test_controller_management_subcommands_reach_live_console_handler(self):
        from unittest.mock import patch

        cases = (
            ("add", "Player With Spaces", None),
            ("add", "Player With Spaces", "controller"),
            ("remove", "Player", None),
            ("list", None, None),
        )
        for operation, target, role in cases:
            arguments = ["--instance", str(self.root), "controllers", operation]
            if target is not None:
                arguments.append(target)
            if role is not None:
                arguments.extend(["--role", role])
            with patch("endbot_cli.__main__.run_controllers_live", return_value=0) as handler:
                code, _, _ = self.run_main(arguments)
            self.assertEqual(code, 0)
            handler.assert_called_once_with(self.paths, operation, target, role)

    def test_controller_role_rejects_an_unknown_value(self):
        with self.assertRaises(SystemExit) as raised:
            self.run_main(["--instance", str(self.root), "controllers", "add", "Player", "--role", "admin"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
