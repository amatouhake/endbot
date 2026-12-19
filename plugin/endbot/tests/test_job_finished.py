"""The job.finished event kind for every job a Bot keeps doing (issue 306 C1).

The record of running jobs is driven directly, through the real OccurrenceHub, and from the command service.
"""

import time
import unittest

from endbot_core.control import RuntimeControlError
from endbot_core.operations import EVENTS
from endbot_core.principal import Principal
from endbot_core.watches import WatchBuffer
from endbotd.occurrences import OccurrenceHub
from endbotd.runtime_kinds import RuntimeKinds
from plain_service import PlainCommandService

ALICE, BOB = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class Runtime:
    """Bots with the input state the runtime reports: one job per channel and the last end of each."""

    def __init__(self):
        self.bots = {"Alice": self._bot(ALICE, "Alice"), "Bob": self._bot(BOB, "Bob")}
        self.calls = []
        self.sequence = 0

    @staticmethod
    def _bot(identity, name):
        return {"identityId": identity, "name": name, "connectionState": "online",
                "inputs": {"actions": {}, "ended": {}, "teleports": 0}}

    def request(self, operation, **params):
        self.calls.append((operation, params))
        if operation == "profiles":
            return list(self.bots.values())
        bot = self.bots.get(params.get("name"))
        if bot is None:
            raise RuntimeControlError("not_found", f"Bot {params.get('name')} does not exist")
        inputs = bot["inputs"]
        if operation == "move":
            self.end(bot["name"], "move", "stopped" if params["direction"] == "stop" else "replaced")
            if params["direction"] != "stop":
                self.sequence += 1
                inputs["movementJob"] = self.sequence
        elif operation == "action":
            self.end(bot["name"], params["action"], "stopped" if params["mode"] == "stop" else "replaced")
            if params["mode"] not in ("stop", "once"):
                self.sequence += 1
                inputs["actions"][params["action"]] = {"mode": params["mode"], "job": self.sequence}
        elif operation == "flag":
            inputs[params["flag"]] = params["value"]
        return {key: value for key, value in bot.items()}

    def end(self, name, kind, reason):
        """The runtime ends what runs on a channel, keeping the end as its status reports it."""
        inputs = self.bots[name]["inputs"]
        job = inputs.pop("movementJob", None) if kind == "move" else (inputs["actions"].pop(kind, None) or {}).get(
            "job")
        if job is not None:
            inputs["ended"][kind] = {"job": job, "reason": reason}

    def statuses(self):
        return [call for call in self.calls if call[0] == "status"]


class World:
    def teleport(self, identity, parameters, sender):
        return "Overworld 1.00 64.00 2.00"

    def entity_sight(self, identities):
        return {identity: [] for identity in identities}


class JobFinishedTests(unittest.TestCase):
    def setUp(self):
        self.runtime = Runtime()
        self.hub = OccurrenceHub(EVENTS, lambda interest: None)
        self.kinds = RuntimeKinds(self.hub, self.runtime, log=lambda level, message: None)
        self.service = PlainCommandService(self.runtime, World())
        self.service.jobs = self.kinds
        self.source = Principal("console")

    def watch(self, filter_=None):
        buffer = WatchBuffer("job.finished")
        subscription = self.hub.subscribe("job.finished", filter_ or {}, buffer.on_item, buffer.on_gap)
        self.addCleanup(self.hub.unsubscribe, subscription)
        return buffer

    def items(self, buffer):
        found = []
        while True:
            result = buffer.wait(0, lambda: None)
            if not result["ok"]:
                return found
            found.append(result["data"])

    def run_command(self, *arguments):
        result = self.service.execute(list(arguments), self.source)
        self.assertTrue(result.accepted, result.messages)
        return result

    def test_an_input_ended_by_a_revoke_is_one_occurrence_with_that_reason(self):
        from endbot_core.commands import ENTITY_WATCH_POLLS

        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        finished = self.watch()
        for arguments in (["move", "forward"], ["jump", "continuous"], ["sprint", "on"]):
            self.assertTrue(self.service.execute(["Alice", *arguments], steve).accepted)
        self.kinds.sample_jobs()
        notices = [notice for _ in range(ENTITY_WATCH_POLLS) for notice in self.service.poll_inputs(lambda _: False)]
        self.assertEqual(len(notices), 3)
        self.kinds.sample_jobs()
        self.kinds.sample_jobs()
        # The stop this worker sent is not read as a command's `stopped`, and a flag is no job.
        self.assertEqual(sorted((item["job"], item["reason"]) for item in self.items(finished)),
                         [("jump", "control permission revoked"), ("move", "control permission revoked")])
        self.assertIs(self.runtime.bots["Alice"]["inputs"]["sprint"], False)

    def test_every_input_job_that_ends_by_itself_is_one_occurrence(self):
        finished = self.watch()
        for command, kind, reason in (
            (["move", "forward", "for", "40"], "move", "duration elapsed"),
            (["jump", "count", "3"], "jump", "count reached"),
            (["attack", "interval", "20", "count", "2"], "attack", "count reached"),
            (["use", "hold", "30", "count", "2"], "use", "count reached"),
            (["interact", "@cow", "interval", "20", "for", "100"], "interact", "duration elapsed"),
        ):
            with self.subTest(kind=kind):
                self.run_command("Alice", *command)
                self.kinds.sample_jobs()
                self.assertEqual(self.items(finished), [])  # still running
                self.runtime.end("Alice", kind, reason)
                self.kinds.sample_jobs()
                self.kinds.sample_jobs()
                self.assertEqual(self.items(finished),
                                 [{"kind": "job.finished", "bot": "Alice", "job": kind, "reason": reason}])

    def test_a_job_a_command_stopped_or_replaced_raises_nothing(self):
        finished = self.watch()
        self.run_command("Alice", "move", "forward")
        self.run_command("Alice", "move", "backward")  # replaced
        self.run_command("Alice", "move", "stop")  # stopped
        self.run_command("Alice", "attack", "continuous")
        self.run_command("Alice", "attack", "stop")
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished), [])
        self.assertEqual(self.kinds._jobs, {})

    def test_a_job_that_ended_by_itself_before_the_next_one_started_is_still_reported(self):
        finished = self.watch()
        self.run_command("Alice", "move", "forward", "for", "5")
        self.runtime.end("Alice", "move", "duration elapsed")
        # No sample in between: the next command reads how the first job stands before it takes the channel.
        self.run_command("Alice", "move", "backward", "for", "5")
        self.run_command("Alice", "move", "left", "for", "5")  # replaces the second
        self.runtime.end("Alice", "move", "duration elapsed")
        self.kinds.sample_jobs()
        self.assertEqual([item["reason"] for item in self.items(finished)], ["duration elapsed", "duration elapsed"])

    def test_goto_finishes_with_the_runtime_end_reason(self):
        finished = self.watch({"job": "goto"})
        self.kinds.started("Alice", ALICE, "goto", 7)
        inputs = self.runtime.bots["Alice"]["inputs"]
        inputs["navigation"] = {"job": 7, "phase": "walking"}
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished), [])
        inputs.pop("navigation")
        inputs["ended"]["goto"] = {"job": 7, "reason": "stuck"}
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished),
                         [{"kind": "job.finished", "bot": "Alice", "job": "goto", "reason": "stuck"}])

    def test_goto_interaction_endings_are_reported_unlike_commanded_stops(self):
        finished = self.watch({"job": "goto"})
        inputs = self.runtime.bots["Alice"]["inputs"]
        for reason in ("mining started", "container opened"):
            with self.subTest(reason=reason):
                self.kinds.started("Alice", ALICE, "goto", 7)
                inputs["navigation"] = {"job": 7, "phase": "walking"}
                inputs["ended"].pop("goto", None)
                self.kinds.sample_jobs()
                inputs.pop("navigation")
                inputs["ended"]["goto"] = {"job": 7, "reason": reason}
                self.kinds.sample_jobs()
                self.assertEqual(self.items(finished),
                                 [{"kind": "job.finished", "bot": "Alice", "job": "goto", "reason": reason}])

    def test_tp_finishes_when_the_bot_has_acknowledged_the_teleport(self):
        finished = self.watch({"job": "tp"})
        result = self.run_command("Alice", "tp", "1", "64", "2")
        self.assertEqual(result.data["job"], {"kind": "tp", "id": 1})
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished), [])
        self.runtime.bots["Alice"]["inputs"]["teleports"] = 1
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished),
                         [{"kind": "job.finished", "bot": "Alice", "job": "tp", "reason": "arrived"}])

    def test_the_filters_pick_the_bot_and_the_job(self):
        alice_moves, bob = self.watch({"bot": "Alice", "job": "move"}), self.watch({"bot": "Bob"})
        for name in ("Alice", "Bob"):
            self.run_command(name, "move", "forward", "for", "5")
            self.run_command(name, "jump", "count", "1")
            self.runtime.end(name, "move", "duration elapsed")
            self.runtime.end(name, "jump", "count reached")
        self.kinds.sample_jobs()
        self.assertEqual([(item["bot"], item["job"]) for item in self.items(alice_moves)], [("Alice", "move")])
        self.assertEqual(sorted((item["bot"], item["job"]) for item in self.items(bob)),
                         [("Bob", "jump"), ("Bob", "move")])

    def test_a_job_the_worker_ends_reports_the_worker_reason_once(self):
        finished = self.watch()
        self.service.world.block_info = lambda identity, coordinates: {"x": 1, "y": 64, "z": 2,
                                                                      "type": "minecraft:lever", "states": {}}
        self.run_command("Alice", "interact", "1", "64", "2", "continuous")
        self.runtime.request = self._supplying(self.runtime.request)
        notices = self.service.poll_inputs(lambda source: False)
        self.assertEqual([notice[2] for notice in notices],
                         ["Endbot: Alice: interact 1 64 2 stopped: control permission revoked"])
        # The runtime now shows the job as stopped; that is the worker's stop, not a second end.
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished), [{"kind": "job.finished", "bot": "Alice", "job": "interact",
                                                 "reason": "control permission revoked"}])

    def _supplying(self, request):
        def supplied(operation, **params):
            if operation == "supply":
                return {**self.runtime.bots[params["name"]], "current": True}
            return request(operation, **params)
        return supplied

    def test_a_watch_made_after_the_job_was_last_seen_running_may_have_missed_its_end(self):
        early = self.watch()
        self.run_command("Alice", "move", "forward", "for", "5")
        self.run_command("Alice", "jump", "count", "9")
        self.kinds.sample_jobs()
        self.runtime.end("Alice", "move", "duration elapsed")
        time.sleep(0.002)
        late = self.watch()  # the move may have ended before this watch was made
        self.kinds.sample_jobs()
        self.assertEqual([item["job"] for item in self.items(early)], ["move"])
        self.assertEqual(self.items(late), [])
        # The jump was seen running after the late watch was made, so its end reaches both.
        self.runtime.end("Alice", "jump", "count reached")
        self.kinds.sample_jobs()
        self.assertEqual([item["job"] for item in self.items(early)], ["jump"])
        self.assertEqual([item["job"] for item in self.items(late)], ["jump"])

    def test_nothing_reads_a_status_for_jobs_while_no_one_wants_the_kind(self):
        self.run_command("Alice", "move", "forward", "for", "5")
        self.run_command("Alice", "move", "backward", "for", "5")
        self.assertFalse(self.kinds.sample_jobs())
        self.assertEqual(self.runtime.statuses(), [])
        # A watch made while the job runs still learns of its end.
        finished = self.watch()
        self.assertTrue(self.kinds.sample_jobs())
        self.runtime.end("Alice", "move", "duration elapsed")
        self.kinds.sample_jobs()
        self.assertEqual([item["reason"] for item in self.items(finished)], ["duration elapsed"])
        self.assertFalse(self.kinds.sample_jobs())  # nothing recorded any more

    def test_a_disconnected_bot_ends_its_jobs_and_a_forgotten_one_is_dropped(self):
        finished = self.watch()
        self.run_command("Alice", "move", "forward")
        self.run_command("Alice", "tp", "1", "64", "2")
        self.run_command("Bob", "move", "forward")
        self.runtime.bots["Alice"].update(connectionState="offline", inputs={})
        del self.runtime.bots["Bob"]
        self.kinds.sample_jobs()
        self.assertEqual(sorted((item["bot"], item["job"], item["reason"]) for item in self.items(finished)),
                         [("Alice", "move", "disconnected"), ("Alice", "tp", "disconnected")])
        self.assertEqual(self.kinds._jobs, {})

    def test_an_unreachable_runtime_keeps_the_jobs_for_the_next_sample(self):
        finished = self.watch()
        self.run_command("Alice", "move", "forward", "for", "5")
        request, self.runtime.request = self.runtime.request, self._refusing
        self.kinds.sample_jobs()
        self.assertEqual(self.items(finished), [])
        self.runtime.request = request
        self.runtime.end("Alice", "move", "duration elapsed")
        self.kinds.sample_jobs()
        self.assertEqual([item["reason"] for item in self.items(finished)], ["duration elapsed"])

    @staticmethod
    def _refusing(operation, **params):
        raise RuntimeControlError("unavailable", "control port refused")

    def test_the_monitor_thread_samples_jobs_while_the_kind_is_watched(self):
        monitor = RuntimeKinds(self.hub, self.runtime, poll_seconds=5, idle_seconds=0.01).start()
        self.addCleanup(monitor.close)
        self.service.jobs = monitor
        finished = self.watch()
        self.run_command("Alice", "move", "forward", "for", "5")
        self.runtime.end("Alice", "move", "duration elapsed")
        deadline = time.monotonic() + 2
        found = []
        while not found and time.monotonic() < deadline:
            found = self.items(finished)
            time.sleep(0.01)
        self.assertEqual([item["job"] for item in found], ["move"])


if __name__ == "__main__":
    unittest.main()
