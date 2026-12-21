"""`endbot ask` key management against a temporary instance."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fakeinstance import build_instance

from endbot_cli.__main__ import main
from endbot_cli.instance_lock import hold_instance_lock
from endbot_cli.lock import load_lock

KEY = "test-ask-key-that-is-never-printed"


class AskCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.paths = build_instance(self.root, load_lock())

    def run_main(self, argv: list[str], input_text: str = "") -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdin", io.StringIO(input_text)), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(["--instance", str(self.root), *argv])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_set_key_stdin_writes_only_the_key_file_and_reports_its_path(self) -> None:
        code, stdout, stderr = self.run_main(["ask", "set-key", "--stdin"], KEY + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(stderr, "")
        self.assertEqual(stdout, f"API key saved to {self.paths.ask_key}\n")
        self.assertEqual(self.paths.ask_key.read_text(encoding="utf-8"), KEY + "\n")
        self.assertNotIn(KEY, stdout + stderr)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.paths.ask_key.stat().st_mode), 0o600)

    def test_set_key_prompts_with_getpass_when_a_terminal_exists(self) -> None:
        with patch("endbot_cli.askcmd.has_terminal", return_value=True), \
                patch("endbot_cli.askcmd.getpass.getpass", return_value=KEY) as prompt:
            code, stdout, stderr = self.run_main(["ask", "set-key"])
        self.assertEqual(code, 0, stderr)
        prompt.assert_called_once_with("Gemini API key (input hidden): ")
        self.assertEqual(self.paths.ask_key.read_text(encoding="utf-8"), KEY + "\n")
        self.assertNotIn(KEY, stdout + stderr)

    def test_set_key_without_a_terminal_does_not_prompt_and_suggests_stdin(self) -> None:
        with patch("endbot_cli.askcmd.getpass.getpass", side_effect=AssertionError("prompted")):
            code, stdout, stderr = self.run_main(["ask", "set-key"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("--stdin", stderr)
        self.assertFalse(self.paths.ask_key.exists())

    def test_set_key_refuses_empty_whitespace_control_and_overlong_keys(self) -> None:
        cases = (
            ("empty", "\n"),
            ("space inside", "abc def\n"),
            ("leading whitespace", " abc\n"),
            ("control inside", "abc\x01def\n"),
            ("too long", "x" * 513 + "\n"),
        )
        for name, input_text in cases:
            with self.subTest(name=name):
                code, stdout, stderr = self.run_main(["ask", "set-key", "--stdin"], input_text)
                self.assertEqual(code, 1)
                self.assertEqual(stdout, "")
                self.assertFalse(self.paths.ask_key.exists())
                if input_text.strip():
                    self.assertNotIn(input_text.strip(), stderr)

    def test_set_key_accepts_a_512_character_key(self) -> None:
        key = "x" * 512
        code, _stdout, stderr = self.run_main(["ask", "set-key", "--stdin"], key + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(self.paths.ask_key.read_text(encoding="utf-8"), key + "\n")

    def test_the_key_is_not_an_argument(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            main(["--instance", str(self.root), "ask", "set-key", KEY])
        self.assertEqual(raised.exception.code, 2)
        self.assertNotIn(KEY, stderr.getvalue())
        self.assertFalse(self.paths.ask_key.exists())

    def test_set_key_also_works_while_the_instance_lock_is_held(self) -> None:
        # `endbot start` holds this lock for the whole run.
        with hold_instance_lock(self.paths.state_run, "start"):
            code, _stdout, stderr = self.run_main(["ask", "set-key", "--stdin"], KEY + "\n")
        self.assertEqual(code, 0, stderr)
        self.assertTrue(self.paths.ask_key.is_file())

    def test_clear_key_says_whether_the_file_existed(self) -> None:
        code, stdout, stderr = self.run_main(["ask", "clear-key"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("No API key was set", stdout)

        self.paths.ask_key.write_text(KEY + "\n", encoding="utf-8")
        code, stdout, stderr = self.run_main(["ask", "clear-key"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("API key deleted", stdout)
        self.assertFalse(self.paths.ask_key.exists())
        self.assertNotIn(KEY, stdout + stderr)

    def test_status_reports_configuration_and_key_presence_never_the_key(self) -> None:
        code, stdout, stderr = self.run_main(["ask", "status"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("disabled\n", stdout)
        self.assertIn("key: not set\n", stdout)
        self.assertIn("debug-log: false\n", stdout)
        self.assertIn("mode: decision\n", stdout)
        self.assertIn("model: gemini-decision-2\n", stdout)
        self.assertIn("llm-model: gemini-3.5-flash-lite\n", stdout)
        self.assertIn("confirm-below: 0.8\n", stdout)

        with self.paths.endbot_toml.open("a", encoding="utf-8") as stream:
            stream.write(
                "\n[ask]\nenabled = true\ndebug-log = true\nmodel = 'gemini-decision-2.1'\nconfirm-below = 0.65\n"
            )
        self.paths.ask_key.write_text(KEY + "\n", encoding="utf-8")
        code, stdout, stderr = self.run_main(["ask", "status"])
        self.assertEqual((code, stderr), (0, ""))
        self.assertIn("enabled\n", stdout)
        self.assertIn("key: set\n", stdout)
        self.assertIn("debug-log: true\n", stdout)
        self.assertIn("mode: decision\n", stdout)
        self.assertIn("model: gemini-decision-2.1\n", stdout)
        self.assertIn("llm-model: gemini-3.5-flash-lite\n", stdout)
        self.assertIn("confirm-below: 0.65\n", stdout)
        self.assertNotIn(KEY, stdout)

    def test_status_names_a_config_error_without_touching_the_key(self) -> None:
        self.paths.endbot_toml.write_text("not valid = [", encoding="utf-8")
        self.paths.ask_key.write_text(KEY + "\n", encoding="utf-8")
        code, stdout, stderr = self.run_main(["ask", "status"])
        self.assertEqual(code, 1)
        self.assertEqual(stdout, "")
        self.assertIn("FAIL ask status:", stderr)
        self.assertNotIn(KEY, stderr)


if __name__ == "__main__":
    unittest.main()
