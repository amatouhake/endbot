"""Tests for the instance-wide OS lock (state/run/instance.lock)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from endbot_cli.instance_lock import InstanceLockError, hold_instance_lock

LOCK_CHILD = """\
import sys
from pathlib import Path

from endbot_cli.instance_lock import hold_instance_lock

with hold_instance_lock(Path(sys.argv[1]), "test-child"):
    print("locked", flush=True)
    sys.stdin.readline()
"""


class InstanceLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.run_dir = Path(self.directory.name) / "state" / "run"

    def test_a_second_holder_fails_fast_and_process_death_releases_the_lock(self) -> None:
        source_dir = Path(__file__).resolve().parents[1] / "src"
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(source_dir) + os.pathsep + environment.get("PYTHONPATH", "")
        child = subprocess.Popen(
            [sys.executable, "-c", LOCK_CHILD, str(self.run_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=environment,
        )

        def stop_child() -> None:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=30)

        self.addCleanup(stop_child)
        self.assertIn("locked", child.stdout.readline().decode("utf-8"))

        with self.assertRaises(InstanceLockError) as raised, hold_instance_lock(self.run_dir, "test-parent"):
            pass
        self.assertIn("test-child", str(raised.exception))
        self.assertIn("pid", str(raised.exception))

        child.kill()
        child.wait(timeout=30)
        with hold_instance_lock(self.run_dir, "test-parent"):
            pass


if __name__ == "__main__":
    unittest.main()
