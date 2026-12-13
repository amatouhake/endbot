"""The CLI's durable atomic text write."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from endbot_cli.fsutil import _fsync_directory, atomic_write_text


class AtomicWriteTextTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "current"

    def test_content_is_written_and_the_file_is_fsynced(self):
        fsynced = []
        with (
            patch("endbot_cli.fsutil.os.fsync", side_effect=fsynced.append),
            patch("endbot_cli.fsutil._fsync_directory") as directory_fsync,
        ):
            atomic_write_text(self.path, "1.0.0\n")
        self.assertEqual(len(fsynced), 1)
        directory_fsync.assert_called_once_with(self.root)
        self.assertEqual(self.path.read_bytes(), b"1.0.0\n")
        self.assertEqual([path.name for path in self.root.iterdir()], [self.path.name])

    def test_posix_directory_flush_opens_fsyncs_and_closes_the_directory(self):
        descriptor = 4242
        fsynced, closed = [], []

        def opening(path, flags):
            self.assertEqual(path, self.root)
            self.assertEqual(flags, os.O_RDONLY)
            return descriptor

        with (
            patch("endbot_cli.fsutil.os.name", "posix"),
            patch("endbot_cli.fsutil.os.open", side_effect=opening),
            patch("endbot_cli.fsutil.os.close", side_effect=closed.append),
            patch("endbot_cli.fsutil.os.fsync", side_effect=fsynced.append),
        ):
            _fsync_directory(self.root)
        self.assertEqual(fsynced, [descriptor])
        self.assertEqual(closed, [descriptor])

    def test_a_failed_replace_removes_the_temporary_file(self):
        self.path.write_text("old\n", encoding="utf-8")
        with (
            patch("endbot_cli.fsutil.os.replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            atomic_write_text(self.path, "new\n")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "old\n")
        self.assertEqual([path.name for path in self.root.iterdir()], [self.path.name])


if __name__ == "__main__":
    unittest.main()
