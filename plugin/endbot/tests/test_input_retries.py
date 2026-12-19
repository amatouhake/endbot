"""Retryable script-input stops and the endbotd controller heartbeat."""

import threading
import time
import unittest
from unittest.mock import patch

from endbot_core.command_runner import AsyncCommandRunner
from endbot_core.control import RuntimeControlError
from endbot_core.script_inputs import OwnedInputs

IDENTITY = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
THIRD = "33333333-3333-4333-8333-333333333333"


class Control:
    def __init__(self, events=None, capability=False):
        self.events = events
        self.capability = capability
        self.heartbeat_error = None
        self.successful_heartbeats = 0
        self.calls = []

    def request(self, method, **params):
        self.calls.append((method, params, threading.get_ident()))
        if self.events is not None and method in {"capabilities", "heartbeat"}:
            self.events.append(method)
        if method == "capabilities":
            return {"controllerLease": True} if self.capability else {}
        if method == "heartbeat":
            if self.heartbeat_error is not None:
                raise self.heartbeat_error
            self.successful_heartbeats += 1
            return {"leaseTicks": 200}
        return {"identityId": params.get("expectedIdentityId", IDENTITY), "name": params.get("name", "Alice"),
                "connectionState": "online"}


class InlineBridge:
    @staticmethod
    def call(callback):
        return callback()

    @staticmethod
    def post(callback):
        callback()


class PollService:
    def __init__(self, control, events):
        self.control = control
        self.events = events

    def poll_mining(self, authorize):
        self.events.append("mining")

    def poll_inputs(self, authorize):
        self.events.append("inputs")


class Sink:
    def __init__(self):
        self.lines = []

    def write(self, level, line):
        self.lines.append((level, line))


class OwnedInputRetryTests(unittest.TestCase):
    def test_cleanup_after_unavailable_keeps_stopping_entries_and_retry_stops_interact(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None},
            {"identityId": IDENTITY, "channel": "interact", "name": "Alice", "loopId": None},
        ])
        with patch.object(raw, "request", side_effect=RuntimeControlError("unavailable", "offline")) as request:
            self.assertEqual(inputs.cleanup("run1"), ["offline"])
            self.assertEqual(request.call_count, 1)
        self.assertEqual(str(inputs.last_unavailable), "offline")
        owned = inputs.owned("run1")
        self.assertEqual({item["channel"] for item in owned}, {"move", "interact"})
        self.assertTrue(all(item["stopping"] is True for item in owned))

        self.assertEqual(inputs.retry_stopping(), 2)
        self.assertEqual(inputs.owned("run1"), [])
        stops = [(method, params) for method, params, _ in raw.calls]
        self.assertEqual(stops, [
            ("move", {"name": "Alice", "expectedIdentityId": IDENTITY, "direction": "stop"}),
            ("action", {"name": "Alice", "expectedIdentityId": IDENTITY, "action": "interact", "mode": "stop"}),
        ])

    def test_a_retry_drops_an_unknown_or_offline_bot_but_keeps_a_temporary_failure(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None, "stopping": True},
            {"identityId": OTHER, "channel": "jump", "name": "Bob", "loopId": None, "stopping": True},
            {"identityId": THIRD, "channel": "sneak", "name": "Carol", "loopId": None, "stopping": True},
        ])
        errors = iter([
            RuntimeControlError("not_online", "Bot is not online"),
            RuntimeControlError("offline", "Bot is intentionally offline"),
            RuntimeControlError("unavailable", "runtime is not running"),
        ])

        def fail(method, **params):
            raise next(errors)

        with patch.object(raw, "request", side_effect=fail) as request:
            self.assertEqual(inputs.retry_stopping(), 2)
        self.assertEqual(request.call_count, 3)
        self.assertEqual([item["channel"] for item in inputs.owned("run1")], ["sneak"])

    def test_defer_marks_a_runs_entries_stopping_without_any_request(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        changes = []
        inputs.on_change = lambda: changes.append(True)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None},
            {"identityId": IDENTITY, "channel": "interact", "name": "Alice", "loopId": None},
        ])
        inputs.defer("run1")
        self.assertEqual(raw.calls, [])
        self.assertTrue(changes)
        self.assertTrue(inputs.has_stopping())
        owned = inputs.owned("run1")
        self.assertEqual({item["channel"] for item in owned}, {"move", "interact"})
        self.assertTrue(all(item["stopping"] is True for item in owned))
        self.assertEqual(inputs.retry_stopping(), 2)
        self.assertEqual(inputs.owned("run1"), [])

    def test_goto_cleanup_stops_only_its_recorded_navigation_job(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
        ])
        self.assertEqual(inputs.cleanup("run1"), [])
        self.assertEqual(raw.calls[-1][:2], (
            "navigate", {"name": "Alice", "expectedIdentityId": IDENTITY, "mode": "stop", "job": 7},
        ))

    def test_a_scripted_goto_prepare_owns_its_allocated_navigation_job(self):
        class PrepareControl(Control):
            def request(self, method, **params):
                result = super().request(method, **params)
                if method == "navigate":
                    result["inputs"] = {"navigation": {"job": 7, "phase": "preparing"}}
                return result

        inputs = OwnedInputs(PrepareControl())
        with inputs.scope("run1", lambda: None):
            inputs.request("navigate", name="Alice", mode="prepare", timeoutTicks=3600)
        self.assertEqual(inputs.owned("run1"), [
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
        ])

    def test_an_unacknowledged_goto_prepare_is_not_owned_as_an_unconditional_stop(self):
        class LostPrepare(Control):
            def request(self, method, **params):
                if method == "navigate":
                    raise RuntimeControlError("unavailable", "the answer was lost")
                return super().request(method, **params)

        inputs = OwnedInputs(LostPrepare())
        with inputs.scope("run1", lambda: None), self.assertRaises(RuntimeControlError):
            inputs.request("navigate", name="Alice", mode="prepare", timeoutTicks=3600)
        self.assertEqual(inputs.owned("run1"), [])

    def test_move_cleanup_carries_the_job_it_owned(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": 3},
        ])
        self.assertEqual(inputs.cleanup("run1"), [])
        self.assertEqual(raw.calls[-1][:2], (
            "move", {"name": "Alice", "expectedIdentityId": IDENTITY, "direction": "stop", "job": 3},
        ))

    def test_a_conditional_move_cleanup_does_not_disown_goto(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": 3},
        ])
        inputs.adopt("run2", [
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
        ])
        self.assertEqual(inputs.cleanup("run1"), [])
        self.assertEqual(inputs.owned("run2"), [
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
        ])

    def test_navigation_prepare_releases_the_move_it_replaced(self):
        class MoveAndGotoControl(Control):
            def request(self, method, **params):
                result = super().request(method, **params)
                if method == "move":
                    result["inputs"] = {"movement": "forward", "movementJob": 3, "actions": {}}
                elif method == "navigate":
                    result["inputs"] = {
                        "navigation": {"job": 7, "phase": "preparing"}, "movement": None, "actions": {},
                        "ended": {"move": {"job": 3, "reason": "replaced"}},
                    }
                return result

        raw = MoveAndGotoControl()
        inputs = OwnedInputs(raw)
        with inputs.scope("run1", lambda: None):
            inputs.request("move", name="Alice", direction="forward")
        self.assertEqual(inputs.owned("run1"), [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": 3},
        ])

        inputs.request("navigate", name="Alice", mode="prepare", timeoutTicks=3600)
        self.assertEqual(inputs.owned("run1"), [])
        self.assertEqual(inputs.cleanup("run1"), [])
        self.assertFalse(any(
            method == "move" and params.get("direction") == "stop" for method, params, _ in raw.calls
        ))

    def test_cleanup_ends_goto_before_primitive_inputs(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None},
            {"identityId": IDENTITY, "channel": "jump", "name": "Alice", "loopId": None},
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
        ])
        self.assertEqual(inputs.cleanup("run1"), [])
        self.assertEqual([method for method, _, _ in raw.calls], ["navigate", "move", "action"])

    def test_directional_movement_disowns_goto_while_move_stop_does_not_own_movement(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "goto", "name": "Alice", "loopId": 7},
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None},
        ])
        with inputs.scope("run2", lambda: None):
            inputs.request("move", name="Alice", direction="forward")
        self.assertEqual(inputs.owned("run1"), [])
        self.assertEqual([item["channel"] for item in inputs.owned("run2")], ["move"])

    def test_retry_stopping_is_bounded_to_eight_entries(self):
        raw = Control()
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": f"00000000-0000-4000-8000-{index:012x}", "channel": "move",
             "name": f"Bot{index}", "loopId": None, "stopping": True}
            for index in range(9)
        ])
        self.assertEqual(inputs.retry_stopping(), 8)
        self.assertEqual(len(raw.calls), 8)
        self.assertEqual(len(inputs.owned("run1")), 1)


class ControllerHeartbeatTests(unittest.TestCase):
    def make_runner(self, control, events, heartbeat_seconds=0.01, service=None):
        service = service or PollService(OwnedInputs(control), events)
        sink = Sink()
        runner = AsyncCommandRunner(service, InlineBridge(), lambda source: None, log_sink=sink,
                                    heartbeat_seconds=heartbeat_seconds)
        self.addCleanup(runner.close)
        return runner, sink

    def wait_for(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def poll(self, runner):
        runner.poll()
        runner._poll_future.result(2)

    def test_heartbeat_is_sent_only_when_the_capability_is_present(self):
        events = []
        control = Control(events, capability=True)
        runner, _ = self.make_runner(control, events)
        self.poll(runner)
        self.wait_for(lambda: events.count("heartbeat") >= 2)
        lease_events = [event for event in events if event in {"capabilities", "heartbeat"}]
        self.assertEqual(lease_events[:2], ["capabilities", "heartbeat"])
        self.assertIn("mining", events)
        self.assertIn("inputs", events)

    def test_heartbeats_are_spaced_by_their_own_interval(self):
        events = []
        control = Control(events, capability=True)
        self.make_runner(control, events, heartbeat_seconds=0.05)
        self.wait_for(lambda: events.count("heartbeat") == 1)
        time.sleep(0.02)
        self.assertEqual(events.count("heartbeat"), 1)
        self.wait_for(lambda: events.count("heartbeat") >= 2)

    def test_capabilities_are_asked_again_after_a_failure(self):
        events = []
        control = Control(events, capability=True)
        control.heartbeat_error = RuntimeControlError("unavailable", "runtime is not running")
        _, sink = self.make_runner(control, events)
        self.wait_for(lambda: len(sink.lines) == 1)
        capabilities = events.count("capabilities")
        control.heartbeat_error = None
        self.wait_for(lambda: events.count("capabilities") > capabilities)
        self.wait_for(lambda: control.successful_heartbeats >= 1)

    def test_no_capability_means_no_heartbeat(self):
        events = []
        control = Control(events, capability=False)
        self.make_runner(control, events)
        self.wait_for(lambda: events.count("capabilities") == 1)
        time.sleep(0.04)
        self.assertEqual(events.count("capabilities"), 1)
        self.assertNotIn("heartbeat", events)

    def test_heartbeat_failure_neither_stops_the_poll_nor_logs_every_failure(self):
        events = []
        control = Control(events, capability=True)
        control.heartbeat_error = RuntimeControlError("unavailable", "runtime is not running")
        runner, sink = self.make_runner(control, events)
        self.poll(runner)
        self.poll(runner)
        self.wait_for(lambda: len(sink.lines) == 1)
        self.assertEqual(events.count("mining"), 2)
        self.assertEqual(events.count("inputs"), 2)
        self.assertIn("controller heartbeat failed", sink.lines[0][1])
        time.sleep(0.04)
        self.assertEqual(len(sink.lines), 1)

        control.heartbeat_error = None
        self.wait_for(lambda: control.successful_heartbeats >= 1)
        control.heartbeat_error = RuntimeControlError("unavailable", "runtime is not running")
        self.wait_for(lambda: len(sink.lines) == 2)

    def test_heartbeats_continue_while_a_poll_is_blocked(self):
        events = []
        control = Control(events, capability=True)
        entered = threading.Event()
        release = threading.Event()

        class BlockedPollService(PollService):
            def poll_mining(self, authorize):
                entered.set()
                release.wait(2)
                super().poll_mining(authorize)

        service = BlockedPollService(OwnedInputs(control), events)
        runner, _ = self.make_runner(control, events, service=service)
        self.wait_for(lambda: events.count("heartbeat") >= 1)
        runner.poll()
        self.assertTrue(entered.wait(2))
        try:
            heartbeats = events.count("heartbeat")
            self.wait_for(lambda: events.count("heartbeat") >= heartbeats + 2)
            self.assertNotIn("mining", events)
        finally:
            release.set()
        runner._poll_future.result(2)
        self.assertIn("mining", events)

    def test_a_poll_queues_a_stop_retry_on_the_ordered_worker_without_waiting_for_it(self):
        events = []
        raw = Control(events, capability=False)
        inputs = OwnedInputs(raw)
        inputs.adopt("run1", [
            {"identityId": IDENTITY, "channel": "move", "name": "Alice", "loopId": None, "stopping": True}
        ])
        service = PollService(inputs, events)
        runner = AsyncCommandRunner(service, InlineBridge(), lambda source: None)
        self.addCleanup(runner.close)
        self.poll(runner)
        deadline = time.monotonic() + 2
        while not any(method == "move" and params.get("direction") == "stop" for method, params, _ in raw.calls):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        stop = next(call for call in raw.calls if call[0] == "move")
        self.assertNotEqual(stop[2], threading.get_ident())
        deadline = time.monotonic() + 2
        while inputs.owned("run1") and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(inputs.owned("run1"), [])


if __name__ == "__main__":
    unittest.main()
