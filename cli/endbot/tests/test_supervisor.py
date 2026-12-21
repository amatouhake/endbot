"""Supervision tests with fake children (docs/OPERATIONS.md, "Start and stop").

Every child is a small Python script run with ``sys.executable``; no
POSIX-only signals are used so the suite runs on Windows and Linux.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fakeinstance import (
    LineFeed,
    fake_endbotd_command,
    fake_runtime_command,
    fake_server_command,
    free_port,
    write_runtime_config,
)

from endbot_cli.processes import process_alive
from endbot_cli.runstate import (
    ENDBOTD_PID,
    RUNTIME_PID,
    SERVER_PID,
    SUPERVISOR_PID,
    append_console_line,
    request_stop,
)
from endbot_cli.supervisor import Supervisor, SupervisorOptions


def dead_pid() -> int:
    """Return the PID of a process that has already exited."""

    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=30)
    return child.pid


class SupervisorTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.run_dir = self.root / "state" / "run"
        secrets = self.root / "state" / "secrets"
        self.port = free_port()
        self.token_path = secrets / "control.token"
        self.starts_file = self.root / "runtime-starts.log"
        self.runtime_config = write_runtime_config(
            self.root / "state" / "generated" / "endbot-runtime.json",
            data_dir=self.root / "state",
            token_path=self.token_path,
            private_path=secrets / "owner-private.pem",
            public_path=secrets / "owner-public.pem",
            control_port=self.port,
        )
        self.echo_lines: list[str] = []
        self.result: dict = {}
        self.supervisor: Supervisor | None = None
        self.thread: threading.Thread | None = None
        self.set_env(FAKE_RUNTIME_STARTS_FILE=str(self.starts_file))

    def set_env(self, **values: str) -> None:
        for key, value in values.items():
            os.environ[key] = value
            self.addCleanup(os.environ.pop, key, None)

    def options(self, **overrides) -> SupervisorOptions:
        values = {
            "run_dir": self.run_dir,
            "runtime_command": tuple(fake_runtime_command(self.runtime_config)),
            "server_command": tuple(fake_server_command()),
            "endbotd_command": tuple(fake_endbotd_command()),
            "control_token_file": self.token_path,
            "control_host": "127.0.0.1",
            "control_port": self.port,
            "ready_timeout": 15.0,
            "stop_timeout": 8.0,
            "runtime_stop_timeout": 4.0,
            "poll_interval": 0.05,
            "restart_initial_backoff": 0.05,
            "restart_max_backoff": 0.2,
            "restart_max_failures": 5,
            "restart_failure_window": 300.0,
            "runtime_control_timeout": 3.0,
        }
        values.update(overrides)
        return SupervisorOptions(**values)

    def start_supervisor(self, options: SupervisorOptions | None = None, stdin=None, **checks) -> Supervisor:
        self.supervisor = Supervisor(
            options or self.options(),
            stdin=stdin,
            echo=self.echo_lines.append,
            **checks,
        )

        def target() -> None:
            self.result["code"] = self.supervisor.run()

        self.thread = threading.Thread(target=target, daemon=True, name="supervisor-under-test")
        self.thread.start()
        self.addCleanup(self.join, 30.0)
        return self.supervisor

    def wait_for(self, text: str, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(text in line for line in self.echo_lines):
                return
            time.sleep(0.05)
        self.fail(f"did not see {text!r} within {timeout:g}s; echo so far: {self.echo_lines[-20:]}")

    def join(self, timeout: float = 30.0) -> int:
        if self.thread is None:
            return self.result.get("code")
        self.thread.join(timeout)
        if self.thread.is_alive():
            request_stop(self.run_dir)
            self.thread.join(5)
            self.fail(f"supervisor did not exit; echo so far: {self.echo_lines[-20:]}")
        self.thread = None
        return self.result["code"]

    def last_exit(self) -> dict:
        return json.loads((self.run_dir / "last-exit.json").read_text(encoding="utf-8"))

    def starts(self) -> int:
        return len(self.starts_file.read_text(encoding="utf-8").splitlines())


class HappyPathTests(SupervisorTestCase):
    def test_leftover_request_files_are_discarded_before_the_new_run(self) -> None:
        self.run_dir.mkdir(parents=True)
        request_stop(self.run_dir)
        append_console_line(self.run_dir, "say stale")
        self.start_supervisor()
        self.wait_for("fake BDS ready")
        self.assertFalse((self.run_dir / "stop.request").exists())
        self.assertFalse((self.run_dir / "console.request").exists())
        self.assertTrue(any("discarded stale stop.request and console.request" in line for line in self.echo_lines))
        self.assertFalse(any("[console] say stale" in line for line in self.echo_lines))
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_a_broken_terminal_does_not_prevent_a_signal_stop_request(self) -> None:
        def broken_echo(_line: str) -> None:
            raise OSError("terminal is closed")

        supervisor = Supervisor(self.options(), stdin=None, echo=broken_echo)
        supervisor.request_stop("interrupt (signal 1) received")
        self.assertTrue(supervisor._stop_flag.is_set())

    def test_supervisor_has_no_controller_request_file_channel(self):
        # Step 5 (docs/ENDBOTD.md P8): the CLI asks endbotd directly; the supervisor forwards nothing.
        self.start_supervisor()
        self.wait_for("fake BDS ready")
        self.assertFalse((self.run_dir / "controller-requests").exists())
        self.assertFalse((self.run_dir / "controller-session.json").exists())
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_happy_start_then_stop_request_stops_cleanly(self) -> None:
        self.start_supervisor()
        self.wait_for("fake BDS ready")
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        self.assertTrue(any("stopped cleanly" in line for line in self.echo_lines))
        record = self.last_exit()
        self.assertEqual(record["serverExit"], 0)
        self.assertEqual(record["runtimeExit"], 0)
        self.assertFalse(record["unclean"])
        self.assertFalse((self.run_dir / "supervisor.pid").exists())

    def test_console_request_lines_reach_the_bds_console(self) -> None:
        self.start_supervisor()
        self.wait_for("fake BDS ready")
        append_console_line(self.run_dir, "say hello")
        append_console_line(self.run_dir, "list")
        self.wait_for("[console] say hello")
        self.wait_for("[console] list")
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_supervisor_stdin_lines_reach_the_bds_console(self) -> None:
        feed = LineFeed()
        self.start_supervisor(stdin=feed)
        self.wait_for("fake BDS ready")
        feed.feed("from-stdin")
        self.wait_for("[console] from-stdin")
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_per_start_logs_are_written(self) -> None:
        self.start_supervisor()
        self.wait_for("fake BDS ready")
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        record = self.last_exit()
        log_dir = Path(record["logDir"])
        self.assertTrue((log_dir / "runtime.log").is_file())
        self.assertTrue((log_dir / "server.log").is_file())
        self.assertIn("fake BDS ready", (log_dir / "server.log").read_text(encoding="utf-8"))

    def test_endbotd_log_round_trips_non_ascii_text_through_the_utf8_capture(self) -> None:
        line = "unicode log: αβγ café"
        environment = {
            "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "cp932",
            "FAKE_ENDBOTD_UNICODE_LINE": line,
        }
        with patch.dict(os.environ, environment):
            self.start_supervisor()
            self.wait_for("fake BDS ready")
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        log_dir = Path(self.last_exit()["logDir"])
        self.assertIn(line, (log_dir / "endbotd.log").read_text(encoding="utf-8"))


class PreviousRunTests(SupervisorTestCase):
    def running_leftover(self) -> subprocess.Popen:
        leftover = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

        def stop_leftover() -> None:
            if leftover.poll() is None:
                leftover.kill()
            leftover.wait(timeout=30)

        self.addCleanup(stop_leftover)
        return leftover

    def test_a_live_recorded_child_pid_refuses_to_start(self) -> None:
        leftover = self.running_leftover()
        self.run_dir.mkdir(parents=True)
        (self.run_dir / SERVER_PID).write_text(f"{leftover.pid}\n", encoding="utf-8")

        code = Supervisor(self.options(), stdin=None, echo=self.echo_lines.append).run()
        self.assertEqual(code, 1)
        self.assertTrue(any("leftover BDS process" in line for line in self.echo_lines), self.echo_lines)
        self.assertTrue(any(str(leftover.pid) in line for line in self.echo_lines), self.echo_lines)
        self.assertTrue(any("taskkill" in line or "kill" in line for line in self.echo_lines), self.echo_lines)
        self.assertFalse(self.starts_file.exists(), "no replacement child may start after the refusal")
        self.assertTrue((self.run_dir / SERVER_PID).exists(), "the live process's PID file is evidence, not stale")

    def test_the_same_basename_at_a_different_path_counts_as_pid_reuse(self) -> None:
        leftover = self.running_leftover()
        self.run_dir.mkdir(parents=True)
        (self.run_dir / SERVER_PID).write_text(f"{leftover.pid}\n", encoding="utf-8")
        different_path = self.root / "different" / Path(sys.executable).name
        options = self.options(server_command=(str(different_path), "-m", "fake_server"))
        supervisor = Supervisor(options, stdin=None, echo=self.echo_lines.append)
        with patch(
            "endbot_cli.supervisor._process_image_name",
            return_value=os.path.realpath(sys.executable),
        ):
            self.assertFalse(supervisor.previous_processes_block_start())
        self.assertFalse((self.run_dir / SERVER_PID).exists())

    def test_an_unverifiable_live_process_is_named_with_its_recorded_command_path(self) -> None:
        leftover = self.running_leftover()
        self.run_dir.mkdir(parents=True)
        (self.run_dir / SERVER_PID).write_text(f"{leftover.pid}\n", encoding="utf-8")
        supervisor = Supervisor(self.options(), stdin=None, echo=self.echo_lines.append)
        with patch("endbot_cli.supervisor._process_image_name", return_value=None):
            self.assertTrue(supervisor.previous_processes_block_start())
        self.assertTrue(any("identity could not be verified" in line for line in self.echo_lines), self.echo_lines)
        self.assertTrue(any(sys.executable in line for line in self.echo_lines), self.echo_lines)
        self.assertTrue((self.run_dir / SERVER_PID).exists())

    def test_dead_recorded_pids_are_removed_before_starting(self) -> None:
        self.run_dir.mkdir(parents=True)
        for name in (SUPERVISOR_PID, RUNTIME_PID, ENDBOTD_PID, SERVER_PID):
            (self.run_dir / name).write_text(f"{dead_pid()}\n", encoding="utf-8")
        supervisor = Supervisor(self.options(), stdin=None, echo=self.echo_lines.append)
        self.assertFalse(supervisor.previous_processes_block_start())
        for name in (SUPERVISOR_PID, RUNTIME_PID, ENDBOTD_PID, SERVER_PID):
            self.assertFalse((self.run_dir / name).exists(), name)


class RestartWindowTests(SupervisorTestCase):
    def supervisor_for_window(self) -> Supervisor:
        supervisor = Supervisor(
            self.options(restart_failure_window=10.0, restart_max_failures=5),
            stdin=None,
            echo=self.echo_lines.append,
        )
        supervisor._wait = lambda _seconds: True
        return supervisor

    def restart_at(self, supervisor: Supervisor, at: float) -> int | None:
        with patch("endbot_cli.supervisor.time.monotonic", return_value=at):
            return supervisor._restart(supervisor._runtime)

    def test_failures_spaced_inside_the_sliding_window_eventually_hit_the_limit(self) -> None:
        supervisor = self.supervisor_for_window()
        for at in (0.0, 1.9, 3.8, 5.7):
            self.assertEqual(self.restart_at(supervisor, at), 0)
        self.assertEqual(self.restart_at(supervisor, 7.6), 1)
        self.assertEqual(len(supervisor._runtime.failures), 5)
        self.assertTrue(any("failure 5 of 5" in line for line in self.echo_lines))

    def test_failures_older_than_the_window_are_dropped_individually(self) -> None:
        supervisor = self.supervisor_for_window()
        supervisor._runtime.failures.extend([0.0, 6.0])
        self.assertEqual(self.restart_at(supervisor, 11.0), 0)
        self.assertEqual(supervisor._runtime.failures, [6.0, 11.0])
        self.assertTrue(any("failure 2 of 5" in line for line in self.echo_lines))


class SupervisionPolicyTests(SupervisorTestCase):
    def test_bds_self_exit_stops_the_runtime_and_keeps_its_code(self) -> None:
        self.set_env(FAKE_BDS_EXIT_AFTER="0.3", FAKE_BDS_EXIT_CODE="7")
        self.start_supervisor()
        self.assertEqual(self.join(), 7)
        self.assertTrue(any("BDS exited with code 7" in line for line in self.echo_lines))
        self.assertTrue(any("graceful shutdown" in line for line in self.echo_lines))
        record = self.last_exit()
        self.assertEqual(record["serverExit"], 7)
        self.assertFalse(record["unclean"])

    def test_runtime_crash_restarts_with_backoff(self) -> None:
        self.set_env(FAKE_RUNTIME_CRASH_ON_START="1", FAKE_RUNTIME_CRASH_DELAY="0.1")
        self.start_supervisor()
        self.wait_for("runtime is back")
        self.assertTrue(any("restarting the runtime" in line for line in self.echo_lines))
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        self.assertEqual(self.starts(), 2)

    def test_runtime_crash_gives_up_after_five_failures_and_stops_bds(self) -> None:
        self.set_env(FAKE_RUNTIME_CRASH_ON_START="all", FAKE_RUNTIME_CRASH_DELAY="0.02")
        self.start_supervisor(self.options(restart_initial_backoff=0.02, restart_max_backoff=0.05))
        self.assertEqual(self.join(), 1)
        self.assertTrue(any("giving up" in line for line in self.echo_lines))
        self.assertTrue(any("fake BDS: stopping" in line for line in self.echo_lines))
        self.assertEqual(self.starts(), 5)
        self.assertTrue(self.last_exit()["unclean"])

    def test_runtime_that_never_reports_ready_fails_the_start(self) -> None:
        self.set_env(FAKE_RUNTIME_CRASH_IMMEDIATE="1")
        self.start_supervisor(self.options(ready_timeout=2.0))
        self.assertEqual(self.join(), 1)
        self.assertTrue(any("did not report endbot_runtime_ready" in line for line in self.echo_lines))


class KeepEndbotdAfterBdsTests(SupervisorTestCase):
    """docs/WEB.md P10: with the web enabled, BDS exiting stops only the runtime."""

    def start_until_bds_stopped(self, **arguments) -> None:
        self.set_env(FAKE_BDS_EXIT_AFTER="0.3", FAKE_BDS_EXIT_CODE="7")
        self.start_supervisor(self.options(keep_endbotd_after_bds=True), **arguments)
        self.wait_for("BDS is stopped")
        # A BDS started again from here must not exit on its own.
        os.environ.pop("FAKE_BDS_EXIT_AFTER")

    def wait_for_second_bds(self) -> None:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and sum("fake BDS ready" in line for line in self.echo_lines) < 2:
            time.sleep(0.05)
        self.assertEqual(sum("fake BDS ready" in line for line in self.echo_lines), 2)

    def test_exit_stops_endbotd_and_keeps_the_bds_code(self) -> None:
        self.start_until_bds_stopped()
        self.assertTrue(any("graceful shutdown" in line for line in self.echo_lines))
        self.assertFalse(any("stopping endbotd" in line for line in self.echo_lines))
        self.assertTrue(process_alive(self.supervisor._endbotd.process.pid))
        self.assertIsNotNone(self.supervisor._runtime.process.poll())
        self.assertFalse((self.run_dir / "server.pid").exists())
        self.assertFalse((self.run_dir / "runtime.pid").exists())
        self.assertTrue((self.run_dir / "endbotd.pid").exists())
        append_console_line(self.run_dir, "exit")
        self.assertEqual(self.join(), 7)
        self.assertEqual(self.last_exit()["serverExit"], 7)
        self.assertEqual(self.last_exit()["endbotdExit"], 0)
        self.assertFalse(self.last_exit()["unclean"])

    def test_start_runs_the_runtime_then_bds_with_the_same_endbotd(self) -> None:
        self.start_until_bds_stopped()
        endbotd = self.supervisor._endbotd.process.pid
        append_console_line(self.run_dir, "start")
        self.wait_for_second_bds()
        self.assertEqual(self.starts(), 2)
        self.assertEqual(self.supervisor._endbotd.process.pid, endbotd)
        # BDS is back: console lines reach it again, and a stop stops all three.
        append_console_line(self.run_dir, "say back")
        self.wait_for("[console] say back")
        log = self.supervisor._log_dir / "server.log"
        self.assertEqual(log.read_text(encoding="utf-8").count("fake BDS ready"), 2)
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        self.assertEqual(self.last_exit()["serverExit"], 0)

    def test_a_stop_request_while_bds_is_stopped_stops_endbotd(self) -> None:
        self.start_until_bds_stopped()
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        self.assertEqual(self.last_exit()["serverExit"], 7)
        self.assertEqual(self.starts(), 1)
        self.assertTrue(any("stopping endbotd" in line for line in self.echo_lines))

    def test_stdin_takes_start_and_other_lines_are_refused(self) -> None:
        feed = LineFeed()
        self.start_until_bds_stopped(stdin=feed)
        feed.feed("say hello")
        self.wait_for("this line was not sent: say hello")
        feed.feed("exit")
        self.assertEqual(self.join(), 7)

    def test_a_refused_restart_stays_stopped_and_a_later_start_works(self) -> None:
        answers = ["port is busy", None]
        self.start_until_bds_stopped(pre_restart_check=lambda: answers.pop(0))
        append_console_line(self.run_dir, "start")
        self.wait_for("refusing to start BDS: port is busy")
        self.assertEqual(self.starts(), 1)
        append_console_line(self.run_dir, "start")
        self.wait_for_second_bds()
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)
        self.assertEqual(self.starts(), 2)

    def start_stopped_with_refresh(self, refresh) -> None:
        self.set_env(FAKE_BDS_EXIT_AFTER="0.3", FAKE_BDS_EXIT_CODE="7")
        self.start_supervisor(
            self.options(keep_endbotd_after_bds=True, refresh_runtime_config=refresh)
        )
        self.wait_for("BDS is stopped")
        os.environ.pop("FAKE_BDS_EXIT_AFTER")

    def test_a_bds_restart_refreshes_the_runtime_config_before_the_runtime_starts(self) -> None:
        seen: list[int] = []
        self.start_stopped_with_refresh(lambda: seen.append(self.starts()))
        # The first start generated the config; nothing refreshes there.
        self.assertEqual(seen, [])
        append_console_line(self.run_dir, "start")
        self.wait_for_second_bds()
        # The refresh ran after the first runtime start and before the second.
        self.assertEqual(seen, [1])
        self.assertEqual(self.starts(), 2)
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_a_refresh_failure_only_warns_and_the_restart_continues(self) -> None:
        def broken() -> None:
            raise OSError("generated config is locked")

        self.start_stopped_with_refresh(broken)
        append_console_line(self.run_dir, "start")
        self.wait_for("could not refresh the runtime config: generated config is locked")
        self.wait_for_second_bds()
        self.assertEqual(self.starts(), 2)
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 0)

    def test_a_failed_auth_recheck_stops_the_runtime_again(self) -> None:
        answers = [None, "local-bot-auth: broken"]
        self.start_until_bds_stopped(pre_server_check=lambda: answers.pop(0))
        append_console_line(self.run_dir, "start")
        self.wait_for("refusing to start BDS: local-bot-auth: broken")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and self.supervisor._runtime.process.poll() is None:
            time.sleep(0.05)
        self.assertIsNotNone(self.supervisor._runtime.process.poll())
        append_console_line(self.run_dir, "exit")
        self.assertEqual(self.join(), 7)

    def test_endbotd_is_restarted_while_bds_is_stopped_but_the_runtime_is_not(self) -> None:
        starts = self.root / "endbotd-starts.log"
        self.set_env(FAKE_ENDBOTD_STARTS_FILE=str(starts))
        self.start_until_bds_stopped()
        self.supervisor._endbotd.process.kill()
        self.wait_for("endbotd is back")
        self.assertEqual(len(starts.read_text(encoding="utf-8").splitlines()), 2)
        self.assertEqual(self.starts(), 1)
        append_console_line(self.run_dir, "exit")
        self.assertEqual(self.join(), 7)


class StopEscalationTests(SupervisorTestCase):
    def test_stop_escalates_to_killing_a_bds_that_ignores_stop(self) -> None:
        pid_file = self.root / "bds.pid"
        self.set_env(FAKE_BDS_IGNORE_STOP="1", FAKE_BDS_PID_FILE=str(pid_file))
        self.start_supervisor(self.options(stop_timeout=0.6))
        self.wait_for("fake BDS ready")
        bds_pid = None
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and bds_pid is None:
            if pid_file.exists():
                bds_pid = int(pid_file.read_text(encoding="utf-8"))
            time.sleep(0.05)
        self.assertIsNotNone(bds_pid)
        request_stop(self.run_dir)
        self.assertEqual(self.join(), 1)
        self.assertTrue(any("UNCLEAN" in line for line in self.echo_lines))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and process_alive(bds_pid):
            time.sleep(0.05)
        self.assertFalse(process_alive(bds_pid), "the ignored-stop BDS survived the escalation")


if __name__ == "__main__":
    unittest.main()
