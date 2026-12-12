import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import check_portability as cp

ROOT = Path(__file__).resolve().parents[1]


class CheckPortabilityTests(unittest.TestCase):
    """Runs the checker against a throwaway git repository."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        subprocess.run(("git", "init", "-q"), cwd=self.root, check=True)
        patcher = mock.patch.object(cp, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.write_text(text, encoding="utf-8", newline="\n")
        subprocess.run(("git", "add", relative), cwd=self.root, check=True)
        return path

    def link(self, relative: str, target: str) -> Path:
        path = self.root / relative
        try:
            os.symlink(target, path)
        except OSError as exc:
            self.skipTest(f"platform cannot create symlinks: {exc}")
        return path

    def run_main(self) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cp.main()
        return code, out.getvalue(), err.getvalue()

    def test_clean_repo_passes_and_reports_file_count(self) -> None:
        self.write("a.txt", "hello\n")
        self.write("b.txt", "world\n")
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertIn("portability check passed (2 files inspected)", out)

    def test_forbidden_marker_reports_file_and_line(self) -> None:
        marker = "/" + "home" + "/"
        self.write("ok.txt", "all good\n")
        self.write("bad.txt", f"first\nleaked {marker}alice\n")
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("bad.txt:2", err)
        self.assertIn("forbidden marker", err)
        self.assertNotIn("ok.txt", err)

    def test_non_utf8_file_is_skipped(self) -> None:
        marker = "/" + "Users" + "/"
        path = self.root / "blob.bin"
        path.write_bytes(b"head " + marker.encode() + b" \xff tail")
        subprocess.run(("git", "add", "blob.bin"), cwd=self.root, check=True)
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertIn("1 files inspected", out)

    def test_absolute_and_parent_symlink_targets_are_reported(self) -> None:
        self.write("real.txt", "x\n")
        self.link("abs_link", str(self.root / "real.txt"))
        self.link("up_link", ".." + "/" + "outside.txt")
        code, _, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("abs_link: non-portable symlink target", err)
        self.assertIn("up_link: non-portable symlink target", err)

    def test_relative_symlink_is_not_reported(self) -> None:
        self.write("real.txt", "x\n")
        self.link("rel_link", "real.txt")
        code, out, err = self.run_main()
        self.assertEqual(code, 0, err)
        self.assertIn("2 files inspected", out)


if __name__ == "__main__":
    unittest.main()
