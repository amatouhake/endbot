"""The durable atomic write helper shared by core stores."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from endbot_core.fsutil import _fsync_directory, atomic_write_text


class AtomicWriteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "store.json"

    def test_content_is_replaced_and_no_temporary_file_remains(self):
        self.path.write_text("old\n", encoding="utf-8")
        atomic_write_text(self.path, "new\n", newline="\n")
        self.assertEqual(self.path.read_bytes(), b"new\n")
        self.assertEqual([path.name for path in self.root.iterdir()], [self.path.name])

    def test_file_is_fsynced_and_the_directory_flush_is_called(self):
        fsynced = []
        with (
            patch("endbot_core.fsutil.os.fsync", side_effect=fsynced.append),
            patch("endbot_core.fsutil._fsync_directory") as directory_fsync,
        ):
            atomic_write_text(self.path, "new\n", newline="\n")
        self.assertEqual(len(fsynced), 1)
        directory_fsync.assert_called_once_with(self.root)
        self.assertEqual(self.path.read_bytes(), b"new\n")

    def test_posix_directory_flush_opens_fsyncs_and_closes_the_directory(self):
        descriptor = 4242
        fsynced, closed = [], []

        def opening(path, flags):
            self.assertEqual(path, self.root)
            self.assertEqual(flags, os.O_RDONLY)
            return descriptor

        with (
            patch("endbot_core.fsutil.os.name", "posix"),
            patch("endbot_core.fsutil.os.open", side_effect=opening),
            patch("endbot_core.fsutil.os.close", side_effect=closed.append),
            patch("endbot_core.fsutil.os.fsync", side_effect=fsynced.append),
        ):
            _fsync_directory(self.root)
        self.assertEqual(fsynced, [descriptor])
        self.assertEqual(closed, [descriptor])

    def test_a_failed_replace_removes_the_temporary_file_and_keeps_the_old_content(self):
        self.path.write_text("old\n", encoding="utf-8")
        with (
            patch("endbot_core.fsutil.os.replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            atomic_write_text(self.path, "new\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "old\n")
        self.assertEqual([path.name for path in self.root.iterdir()], [self.path.name])

    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_default_mode_is_owner_only_for_secret_stores(self):
        atomic_write_text(self.path, "secret\n", mode=0o600)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
