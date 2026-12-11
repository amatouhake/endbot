"""Repeat, duration and count across every action target (#306 A1 to A8)."""

import unittest

from endbot_core.commands import ENTITY_WATCH_POLLS, WAITING_NOTICE_POLLS, CommandSyntaxError, parse_command
from endbot_core.control import RuntimeControlError
from endbot_core.events import Event, reason
from endbot_core.link import resolve_interaction_batch
from endbot_core.operations import Operation, parse_operation
from endbot_core.principal import Principal
from plain_service import PlainCommandService

IDENTITY = "00000000-0000-4000-8000-000000000001"


def parameters(*arguments):
    return parse_command(["Alice", *arguments]).parameters


class GrammarTests(unittest.TestCase):
    def test_every_interact_target_takes_the_same_repeat_clauses(self):
        repeat = {"mode": "interval", "intervalTicks": 20, "durationTicks": 100, "count": 3}
        clauses = ["interval", "20", "for", "100", "count", "3"]
        for target, expected in (
            ([], {"crosshair": True}),
            (["1", "64", "2"], {"coordinates": [1.0, 64.0, 2.0]}),
            (["1", "64", "2", "up"], {"coordinates": [1.0, 64.0, 2.0], "face": 1, "faceName": "up"}),
            (["chest"], {"blockType": "minecraft:chest"}),
        ):
            with self.subTest(target=target):
                command = parse_command(["Alice", "interact", *target, *clauses])
                self.assertEqual((command.operation, command.parameters), ("interact", {**expected, **repeat}))
                self.assertEqual(parameters("interact", *target, "continuous")["mode"], "continuous")
                # once is the one click every target had before, and stop ends the repeat.
                self.assertEqual(parameters("interact", *target, "once"), expected)
                self.assertEqual(parameters("interact", *target, "stop"), {"action": "interact", "mode": "stop"})
        entity = parse_command(["Alice", "interact", "@cow", *clauses])
        self.assertEqual(entity.parameters, {"action": "interact", **repeat, "target": {"type": "minecraft:cow"}})

    def test_repeat_words_are_never_read_as_a_block_type(self):
        self.assertEqual(parameters("interact", "continuous"), {"crosshair": True, "mode": "continuous"})
        self.assertEqual(parameters("interact", "once"), {"crosshair": True})
        self.assertEqual(parameters("interact", "count", "5"), {"crosshair": True, "mode": "continuous", "count": 5})
        self.assertEqual(parameters("interact", "chest", "interval", "20"),
                         {"blockType": "minecraft:chest", "mode": "interval", "intervalTicks": 20})

    def test_an_area_narrows_a_repeated_block_type(self):
        command = parse_command(["Alice", "interact", "chest", "continuous", "within", "5"])
        self.assertEqual((command.parameters["mode"], command.parameters["area"]["within"]["radius"]),
                         ("continuous", 5.0))

    def test_interact_refuses_what_is_not_a_target_or_a_repeat(self):
        for arguments in (["1", "2"], ["1", "2", "3", "sideways"], ["chest", "once", "for", "5"], ["5"],
                          ["chest", "count", "0"], ["chest", "count", "72001"], ["continuous", "count"],
                          ["chest", "hold", "5"]):
            with self.subTest(arguments=arguments), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", "interact", *arguments])

    def test_jump_and_crosshair_attack_take_a_count(self):
        self.assertEqual(parameters("jump", "count", "3"), {"action": "jump", "mode": "continuous", "count": 3})
        self.assertEqual(parameters("jump", "interval", "10", "count", "3"),
                         {"action": "jump", "mode": "interval", "intervalTicks": 10, "count": 3})
        self.assertEqual(parameters("attack", "continuous", "for", "50", "count", "2"),
                         {"action": "attack", "mode": "continuous", "durationTicks": 50, "count": 2})
        self.assertEqual(parameters("jump"), {"action": "jump", "mode": "once"})
        for arguments in (["jump", "once", "count", "2"], ["attack", "stop", "count", "2"], ["jump", "count", "72001"]):
            with self.subTest(arguments=arguments), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", *arguments])

    def test_use_counts_presses_so_it_needs_hold_or_interval(self):
        self.assertEqual(parameters("use", "interval", "20", "count", "3"),
                         {"action": "use", "mode": "interval", "intervalTicks": 20, "count": 3})
        self.assertEqual(parameters("use", "hold", "30", "count", "3"),
                         {"action": "use", "mode": "continuous", "holdTicks": 30, "count": 3})
        self.assertEqual(parameters("use", "count", "2", "interval", "40", "hold", "30", "for", "200"),
                         {"action": "use", "mode": "interval", "intervalTicks": 40, "holdTicks": 30,
                          "durationTicks": 200, "count": 2})
        self.assertEqual(parameters("use", "hold", "30"), {"action": "use", "mode": "once", "holdTicks": 30})
        # A plain held use is one press, however long it lasts.
        for arguments in (["count", "3"], ["continuous", "count", "3"], ["for", "100", "count", "3"],
                          ["once", "hold", "30", "count", "3"], ["stop", "count", "3"]):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(CommandSyntaxError, "use"):
                parse_command(["Alice", "use", *arguments])

    def test_one_count_limit_for_every_action(self):
        self.assertEqual(parameters("attack", "@9", "count", "72000")["count"], 72000)
        self.assertEqual(parameters("destroy", "count", "72000")["blockCount"], 72000)
        with self.assertRaises(CommandSyntaxError):
            parse_command(["Alice", "attack", "@9", "count", "72001"])

    def test_destroy_takes_once_and_stop_after_a_block_type_like_an_entity_target(self):
        self.assertEqual(parameters("destroy", "oak_log", "once"), {"blockType": "minecraft:oak_log"})
        self.assertEqual(parameters("destroy", "oak_log", "stop"), {"mode": "stop"})
        self.assertEqual(parameters("attack", "@cow", "stop"), {"action": "attack", "mode": "stop"})

    def test_the_registry_writes_and_reads_the_new_forms(self):
        for operation in (
            Operation("interact", "Alice", {"mode": "continuous"}),
            Operation("interact", "Alice", {"interval": 20, "ticks": 100, "count": 3}),
            Operation("interact", "Alice", {"x": 1, "y": 64, "z": 2, "mode": "continuous", "count": 4}),
            Operation("interact", "Alice", {"x": "~", "y": "~-1", "z": "~", "face": "up", "interval": 10}),
            Operation("interact", "Alice", {"target": "chest", "interval": 20, "area": "within 5"}),
            Operation("interact", "Alice", {"mode": "stop"}),
            Operation("jump", "Alice", {"interval": 10, "count": 3}),
            Operation("attack", "Alice", {"mode": "continuous", "count": 2}),
            Operation("destroy", "Alice", {"type": "oak_log", "mode": "stop"}),
            Operation("destroy", "Alice", {"type": "oak_log", "mode": "once"}),
            Operation("use", "Alice", {"interval": 20, "count": 3}),
            Operation("use", "Alice", {"mode": "continuous", "hold": 30, "count": 3}),
        ):
            with self.subTest(operation=operation):
                argv = operation.argv()
                self.assertEqual(parse_operation(argv), operation)
                parse_command(argv)  # the command parser accepts what the registry writes


class Runtime:
    """The runtime side of an interact job: one job per channel, a click due when asked."""

    def __init__(self):
        self.calls = []
        self.actions = {}
        self.inputs = {}  # movementJob, sprint and sneak, as the runtime's status carries them
        self.name = "Alice"
        self.jobs = 0
        self.refuse_click = False
        self.unavailable = False

    def status(self):
        return {"identityId": IDENTITY, "name": self.name, "connectionState": "online",
                "inputs": {"actions": {name: dict(state) for name, state in self.actions.items()}, **self.inputs}}

    def request(self, operation, **params):
        self.calls.append((operation, params))
        if self.unavailable:
            raise RuntimeControlError("unavailable", "control port refused")
        if operation == "action":
            if params["mode"] == "stop":
                self.actions.pop(params["action"], None)
            else:
                self.jobs += 1
                self.actions[params["action"]] = {"mode": params["mode"], "job": self.jobs,
                                                 "target": params.get("target")}
        if operation == "profiles":
            return [self.status()]
        if operation == "move":
            self.inputs.pop("movementJob", None)
            if params["direction"] != "stop":
                self.jobs += 1
                self.inputs["movementJob"] = self.jobs
        if operation == "flag":
            self.inputs[params["flag"]] = params["value"]
        if operation == "stop":
            self.actions.clear()
            self.inputs.clear()
        if operation == "sight":
            state = self.actions.get(params["action"])
            return {**self.status(), "current": bool(state) and state["job"] == params["job"]}
        if operation == "supply":
            state = self.actions.get("interact")
            current = bool(state) and state["job"] == params["job"]
            if current and ("block" in params or "entity" in params):
                if self.refuse_click:
                    raise RuntimeControlError("invalid_request", "A block interaction is already pending")
                state.pop("due", None)
            return {**self.status(), "current": current}
        return self.status()

    def supplied(self):
        return [params for operation, params in self.calls if operation == "supply"]

    def sighted(self):
        return [params for operation, params in self.calls if operation == "sight"]


class World:
    def __init__(self):
        self.requests = []
        self.result = {"block": {"blockPosition": [1, 64, 2], "blockRuntimeId": 42, "face": 1}}
        # What entity_sight answers for every Bot asked about, and each call's identities.
        self.visible, self.sights, self.blind = ["9"], [], False

    def entity_sight(self, identities):
        self.sights.append(list(identities))
        if self.blind:
            raise RuntimeError("the world link is down")
        return {identity: list(self.visible) for identity in identities}

    def block_info(self, identity, coordinates):
        return {"x": 4, "y": 63, "z": -2, "type": "minecraft:lever", "states": {}}

    def resolve_area(self, identity, area):
        return {**area, "resolved": True}

    def resolve_interaction_batch(self, requests):
        self.requests.append(requests)
        return [dict(self.result) for _ in requests]


class InteractJobTests(unittest.TestCase):
    def setUp(self):
        self.runtime, self.world = Runtime(), World()
        self.service = PlainCommandService(self.runtime, self.world)
        self.source = Principal("console")

    def start(self, *arguments):
        return self.service.execute(["Alice", "interact", *arguments], self.source)

    def poll(self, authorize=lambda _: True):
        return self.service.poll_inputs(authorize)

    def test_a_repeating_block_interaction_starts_an_interact_job(self):
        result = self.start("chest", "interval", "20", "count", "3")
        self.assertIn("interact chest started every 20 ticks up to 3 times", result.messages[0])
        # The same job a script waits on for an entity target.
        self.assertEqual(result.data, {"name": "Alice", "identityId": IDENTITY, "job": {"kind": "interact", "id": 1}})
        operation, params = self.runtime.calls[-1]
        self.assertEqual(operation, "action")
        self.assertEqual(params, {"name": "Alice", "action": "interact", "mode": "interval", "intervalTicks": 20,
                                  "count": 3, "target": {"supplied": True, "label": "chest"}})
        self.assertIn("interact continuous started", self.start("continuous").messages[0])
        self.assertEqual(self.runtime.calls[-1][1]["target"], {"supplied": True, "label": "crosshair"})

    def test_each_poll_renews_the_job_and_clicks_only_when_one_is_due(self):
        self.start("chest", "continuous", "within", "5")
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.runtime.supplied(), [{"name": "Alice", "job": 1}])
        self.assertEqual(self.world.requests, [])
        self.runtime.actions["interact"]["due"] = True
        self.assertEqual(self.poll(), [])
        request, = self.world.requests[0]
        self.assertEqual((request["identityId"], request["blockType"], request["area"]["resolved"]),
                         (IDENTITY, "minecraft:chest", True))
        self.assertEqual(self.runtime.supplied()[-1], {"name": "Alice", "job": 1, "block": self.world.result["block"]})

    def test_relative_coordinates_are_fixed_when_the_job_starts(self):
        self.start("~", "~-1", "~", "up", "continuous")
        self.assertEqual(self.runtime.calls[-1][1]["target"]["label"], "4 63 -2 up")
        self.runtime.actions["interact"]["due"] = True
        self.poll()
        self.assertEqual(self.world.requests[0], [{"identityId": IDENTITY, "coordinates": [4, 63, -2], "face": 1}])

    def test_the_crosshair_clicks_an_entity_when_it_is_on_one(self):
        self.start("continuous")
        self.runtime.actions["interact"]["due"] = True
        self.world.result = {"entity": {"runtimeId": "77"}}
        self.poll()
        self.assertEqual(self.world.requests[0], [{"identityId": IDENTITY, "crosshair": True}])
        self.assertEqual(self.runtime.supplied()[-1], {"name": "Alice", "job": 1, "entity": {"runtimeId": "77"}})

    def test_a_job_with_nothing_to_click_says_so_once(self):
        self.start("chest", "continuous")
        self.world.result = {}
        notices = []
        for _ in range(WAITING_NOTICE_POLLS * 3):
            self.runtime.actions["interact"]["due"] = True
            notices += self.poll()
        self.assertEqual(notices, [(self.source, "info",
                                    "Endbot: Alice: interact chest is waiting: nothing to act on in reach")])

    def test_a_click_the_runtime_refuses_is_tried_again(self):
        self.start("chest", "continuous")
        self.runtime.refuse_click = True
        self.runtime.actions["interact"]["due"] = True
        self.assertEqual(self.poll(), [])
        self.runtime.refuse_click = False
        self.poll()
        self.assertNotIn("due", self.runtime.actions["interact"])

    def test_an_ended_or_replaced_job_is_forgotten_without_a_notice(self):
        self.start("chest", "continuous")
        self.runtime.actions["interact"]["job"] = 9  # another command took the channel
        self.assertEqual(self.poll(), [])
        before = len(self.runtime.calls)
        self.assertEqual(self.poll(), [])
        self.assertEqual(len(self.runtime.calls), before)

    def test_a_revoked_permission_ends_the_job_with_a_warning(self):
        self.start("chest", "continuous")
        notices = self.poll(lambda _: False)
        self.assertEqual(notices, [(self.source, "warning",
                                    "Endbot: Alice: interact chest stopped: control permission revoked")])
        self.assertEqual(self.runtime.calls[-1], ("action", {"name": "Alice", "action": "interact", "mode": "stop"}))
        self.assertEqual(self.poll(), [])

    def test_a_failed_world_call_ends_the_job_with_a_warning(self):
        self.start("chest", "continuous")
        self.runtime.actions["interact"]["due"] = True
        self.world.result = {"error": {"code": "internal", "message": "boom"}}
        (_, level, text), = self.poll()
        self.assertEqual(level, "warning")
        self.assertIn("interact chest stopped", text)
        self.assertNotIn("interact", self.runtime.actions)

    def test_an_unreachable_runtime_is_retried(self):
        self.start("chest", "continuous")
        self.runtime.unavailable = True
        self.assertEqual(self.poll(), [])
        self.runtime.unavailable = False
        self.runtime.actions["interact"]["due"] = True
        self.poll()
        self.assertEqual(len(self.world.requests), 1)

    def test_an_entity_repeat_starts_with_what_the_bot_sees_and_is_told_again_on_every_poll(self):
        # #306 B3: the first sight list goes with the start, so the first swing waits for no poll.
        self.world.visible = ["9", "12"]
        result = self.service.execute(["Alice", "attack", "@zombie", "continuous"], self.source)
        self.assertIn("attack @zombie continuous started", result.messages[0])
        started = [params for operation, params in self.runtime.calls if operation == "action"][-1]
        self.assertEqual((started["target"], started["visible"]), ({"type": "minecraft:zombie"}, ["9", "12"]))
        job = self.runtime.actions["attack"]["job"]
        # Every poll, not one in ENTITY_WATCH_POLLS, and with what the world sees then.
        self.world.visible = []
        self.assertEqual(self.poll(), [])
        self.world.visible = ["12"]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.runtime.sighted(), [
            {"name": "Alice", "action": "attack", "job": job, "visible": []},
            {"name": "Alice", "action": "attack", "job": job, "visible": ["12"]}])
        self.assertEqual(self.world.sights, [[IDENTITY]] * 3)
        self.assertEqual(self.runtime.supplied(), [])  # the runtime aims by itself, as before

    def test_a_repeating_attack_without_a_target_is_told_what_the_bot_sees_on_every_poll(self):
        # #306 B3: the crosshair's attack picks its entity in the runtime, among what the world reports.
        self.world.visible = ["9", "12"]
        result = self.service.execute(["Alice", "attack", "continuous"], self.source)
        self.assertIn("attack continuous started", result.messages[0])
        started = [params for operation, params in self.runtime.calls if operation == "action"][-1]
        self.assertEqual((started.get("target"), started["visible"]), (None, ["9", "12"]))
        job = self.runtime.actions["attack"]["job"]
        self.world.visible = []
        self.assertEqual(self.poll(), [])
        self.world.visible = ["12"]
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.runtime.sighted(), [
            {"name": "Alice", "action": "attack", "job": job, "visible": []},
            {"name": "Alice", "action": "attack", "job": job, "visible": ["12"]}])
        # It swings at air when nothing is in sight, so it never says that it waits.
        self.runtime.actions["attack"]["waiting"] = False
        self.assertEqual([notice for _ in range(ENTITY_WATCH_POLLS * 2) for notice in self.poll()], [])
        # A single attack takes the channel and its own list, and is not followed: the old watch goes.
        self.service.execute(["Alice", "attack"], self.source)
        self.assertEqual([params for operation, params in self.runtime.calls if operation == "action"][-1]["visible"],
                         ["12"])
        before = len(self.runtime.sighted())
        self.poll()
        self.assertEqual(len(self.runtime.sighted()), before + 1)  # answered: no longer the running job
        self.poll()
        self.assertEqual(len(self.runtime.sighted()), before + 1)

    def test_jump_and_use_repeats_are_not_followed(self):
        for arguments in (["jump", "continuous"], ["use", "continuous"]):
            self.service.execute(["Alice", *arguments], self.source)
        asked = len(self.runtime.calls)
        self.poll()
        self.assertEqual((len(self.runtime.calls), self.world.sights), (asked, []))

    def test_a_sighted_entity_repeat_says_once_that_it_waits_and_stays_followed(self):
        self.service.execute(["Alice", "interact", "@cow", "interval", "20"], self.source)
        self.assertEqual(self.poll(), [])
        self.runtime.actions["interact"]["waiting"] = True
        self.assertEqual(self.poll(), [(self.source, "info",
                                        "Endbot: Alice: interact @cow is waiting: nothing to act on in reach")])
        before = len(self.runtime.sighted())
        self.assertEqual([notice for _ in range(3) for notice in self.poll()], [])
        # The job needs its sight for as long as it runs: the reports go on.
        self.assertEqual(len(self.runtime.sighted()), before + 3)
        # A job that ended in the runtime is forgotten, without a notice.
        self.runtime.actions.clear()
        self.assertEqual(self.poll(), [])
        asked = len(self.runtime.calls)
        self.assertEqual(self.poll(), [])
        self.assertEqual(len(self.runtime.calls), asked)

    def test_a_world_that_cannot_answer_leaves_the_repeat_to_its_lease(self):
        self.service.execute(["Alice", "attack", "@9", "continuous"], self.source)
        self.world.blind = True
        # No sight to report: nothing is sent, so the runtime's list goes stale and the repeat waits. The look
        # once a second still follows the job.
        self.assertEqual(self.look(), [])
        self.assertEqual(self.runtime.sighted(), [])
        self.assertEqual([operation for operation, _ in self.runtime.calls].count("status"), 2)
        self.runtime.actions.clear()  # the runtime ended it: controller timed out
        self.assertEqual(self.look(), [])
        asked = len(self.runtime.calls)
        self.assertEqual(self.look(), [])
        self.assertEqual(len(self.runtime.calls), asked)

    def test_one_world_call_serves_every_entity_repeat_of_a_poll(self):
        self.service.execute(["Alice", "attack", "@zombie", "continuous"], self.source)
        self.service.execute(["Alice", "interact", "@cow", "interval", "20"], self.source)
        self.service.execute(["Alice", "interact", "chest", "interval", "20"], self.source)  # replaces the cow job
        self.world.sights.clear()
        self.poll()
        self.assertEqual(self.world.sights, [[IDENTITY]])
        self.assertEqual([params["action"] for params in self.runtime.sighted()], ["attack"])

    def test_an_entity_repeat_that_finds_nothing_says_so_once(self):
        # Without a world nothing reports a sight, and the runtime keeps the job by itself.
        self.service = PlainCommandService(self.runtime, None)
        self.service.execute(["Alice", "attack", "@9", "continuous"], self.source)

        def look(authorize=lambda _: True):
            return [notice for _ in range(ENTITY_WATCH_POLLS) for notice in self.poll(authorize)]

        # The runtime aims an entity repeat itself: no click is supplied. The console's permission is never
        # revoked, so its repeat is not followed for that either.
        self.assertEqual(look(lambda _: False), [])
        self.assertIn("attack", self.runtime.actions)
        self.runtime.actions["attack"]["waiting"] = True
        self.assertEqual(look(), [(self.source, "info",
                                   "Endbot: Alice: attack @9 is waiting: nothing to act on in reach")])
        before = len(self.runtime.calls)
        self.assertEqual(look(), [])
        self.assertEqual(self.runtime.supplied(), [])
        self.assertEqual(len(self.runtime.calls), before)  # said once, then no longer followed

    def test_a_revoked_permission_ends_every_input_its_player_started(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        for arguments in (["move", "forward"], ["jump", "continuous"], ["attack", "@9", "continuous"],
                          ["use", "interval", "20"], ["sprint", "on"], ["sneak", "on"]):
            self.assertTrue(self.service.execute(["Alice", *arguments], steve).accepted, arguments)
        self.assertEqual(self.look(), [])  # permitted: nothing is touched
        self.assertEqual(sorted(self.runtime.actions), ["attack", "jump", "use"])

        notices = self.look(lambda source: source.xuid != steve.xuid)
        self.assertEqual(sorted(text for _, _, text in notices), sorted(
            f"Endbot: Alice: {channel} stopped: control permission revoked"
            for channel in ("move", "jump", "attack", "use", "sprint", "sneak")))
        self.assertEqual({(source.kind, source.xuid, level) for source, level, _ in notices},
                         {("job", steve.xuid, "warning")})
        self.assertEqual(self.runtime.actions, {})
        self.assertEqual(self.runtime.inputs, {"sprint": False, "sneak": False})
        self.assertEqual(self.look(lambda source: False), [])  # the entity repeat's own watch sees it gone
        before = len(self.runtime.calls)
        self.assertEqual(self.look(lambda source: False), [])  # forgotten: nothing is asked again
        self.assertEqual(len(self.runtime.calls), before)

    def look(self, authorize=lambda _: True):
        return [notice for _ in range(ENTITY_WATCH_POLLS) for notice in self.poll(authorize)]

    def test_an_input_from_before_a_regrant_ends_and_one_started_since_goes_on(self):
        from dataclasses import replace

        before = Principal("player", name="Steve", xuid="2535400000000001", grant_revision=1,
                           player_id="0000000a-0000-4000-8000-00000000000b")
        since = replace(before, grant_revision=2)
        for order in ((before, since), (since, before)):
            with self.subTest(first=order[0].grant_revision):
                self.service.execute(["Alice", "stop"], self.source)
                for source in order:
                    channel = "move" if source is before else "jump"
                    self.service.execute(["Alice", channel, *(["forward"] if channel == "move" else ["continuous"])],
                                         source)
                notices = self.look(lambda source: source.grant_revision == 2)
                self.assertEqual([text for _, _, text in notices],
                                 ["Endbot: Alice: move stopped: control permission revoked"])
                self.assertIn("jump", self.runtime.actions)

    def test_an_input_a_script_run_started_ends_with_its_owners_permission(self):
        run = Principal("run", name="Steve", xuid="2535400000000001", run_id="r1",
                        player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], run)
        notices = self.look(lambda source: False)
        self.assertEqual([(source.kind, source.run_id, text) for source, _, text in notices],
                         [("run", "r1", "Endbot: Alice: move stopped: control permission revoked")])

    def test_a_renamed_bot_is_found_by_its_identity(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], steve)
        self.runtime.name = "Alicia"
        self.assertEqual([text for _, _, text in self.look(lambda source: False)],
                         ["Endbot: Alicia: move stopped: control permission revoked"])
        self.assertIn(("move", {"name": "Alicia", "direction": "stop"}), self.runtime.calls)

    def test_an_input_that_ended_or_that_someone_else_took_over_is_only_forgotten(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], steve)
        self.service.execute(["Alice", "jump", "continuous"], steve)
        self.service.execute(["Alice", "sprint", "on"], steve)
        # The console takes the movement and the sprint over; the jump ends by itself.
        self.service.execute(["Alice", "move", "left"], self.source)
        self.service.execute(["Alice", "sprint", "on"], self.source)
        del self.runtime.actions["jump"]
        self.assertEqual(self.look(lambda source: source.kind == "console"), [])
        self.assertEqual(self.runtime.inputs, {"movementJob": 3, "sprint": True})
        self.assertNotIn(("move", {"name": "Alice", "direction": "stop"}), self.runtime.calls)

    def test_stop_and_a_single_click_end_the_starters_claim(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], steve)
        self.service.execute(["Alice", "attack", "continuous"], steve)
        self.service.execute(["Alice", "sneak", "on"], steve)
        self.service.execute(["Alice", "attack", "once"], steve)
        self.service.execute(["Alice", "stop"], steve)
        self.assertEqual(self.service._input_owners, {})

    def test_a_bot_made_private_ends_the_inputs_of_those_who_no_longer_see_it(self):
        from endbot_core.ownership import OwnershipStore

        owner = Principal("player", name="Owner", xuid="2535400000000009",
                          player_id="0000000a-0000-4000-8000-000000000009")
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.ownership = OwnershipStore(bots_default="shared")
        self.service.ownership.record("bots", IDENTITY, owner)
        self.service.execute(["Alice", "move", "forward"], steve)
        self.service.execute(["Alice", "jump", "continuous"], owner)
        self.assertEqual(self.look(), [])
        self.service.ownership.set_visibility("bots", IDENTITY, "private")
        notices = self.look()
        self.assertEqual([(source.xuid, text) for source, _, text in notices],
                         [(steve.xuid, "Endbot: Alice: move stopped: the Bot became private")])
        self.assertNotIn("movementJob", self.runtime.inputs)
        self.assertIn("jump", self.runtime.actions)  # the owner's own input goes on

    def test_an_unreachable_runtime_keeps_the_input_to_end_on_the_next_look(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], steve)
        self.runtime.unavailable = True
        self.assertEqual(self.look(lambda source: False), [])
        self.runtime.unavailable = False
        self.assertEqual([text for _, _, text in self.look(lambda source: False)],
                         ["Endbot: Alice: move stopped: control permission revoked"])

    def test_closing_the_service_leaves_typed_inputs_running(self):
        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        self.service.execute(["Alice", "move", "forward"], steve)
        self.service.close()
        self.assertIn("movementJob", self.runtime.inputs)

    def test_closing_the_service_stops_its_block_interactions(self):
        self.start("chest", "continuous")
        self.service.execute(["Alice", "attack", "@9", "continuous"], self.source)
        self.service.close()
        self.assertEqual(list(self.runtime.actions), ["attack"])

    def test_a_notice_from_the_poll_worker_is_not_a_second_job_finished_occurrence(self):
        from endbotd.runtime_kinds import RuntimeKinds

        raised = []

        class Hub:
            def raise_occurrence(self, source, occurrence):
                raised.append(occurrence)

        kinds = RuntimeKinds(Hub(), control=None)
        kinds.on_event(Event(self.source, "job.ended", {"bot": "Alice", "job": "interact chest",
                                                         "reason": reason("control permission revoked"),
                                                         "occurrence": False}, "warning"))
        # The job record raises that end, with the job's kind (test_job_finished).
        self.assertEqual(raised, [])
        kinds.on_event(Event(self.source, "job.ended", {"bot": "Alice", "job": "destroy", "reason": reason("x")}))
        self.assertEqual([occurrence["job"] for occurrence in raised], ["mining"])


class StatusTests(unittest.TestCase):
    def test_status_lists_every_running_input(self):
        summary = PlainCommandService._timed_inputs_summary({
            "movement": "forward", "sprint": True, "sneak": False, "actions": {
                "attack": {"mode": "continuous", "intervalTicks": 1},
                "jump": {"mode": "interval", "intervalTicks": 20},
                "interact": {"mode": "interval", "intervalTicks": 8, "remainingCount": 2,
                             "target": {"supplied": True, "label": "chest"}},
            }})
        self.assertEqual(summary, "inputs: move forward, attack continuous, jump interval 20, "
                                  "interact chest interval 8 2 left, sprint")
        crosshair = PlainCommandService._timed_inputs_summary({"actions": {
            "interact": {"mode": "continuous", "target": {"supplied": True, "label": "crosshair"}}}})
        self.assertEqual(crosshair, "inputs: interact continuous")
        self.assertIsNone(PlainCommandService._timed_inputs_summary({"movement": None, "actions": {}}))


class BatchWorld:
    def __init__(self, seen):
        self.seen = seen
        self.calls = []

    def target(self, identity):
        return self.seen

    def reachable_block(self, identity, block_type, reach, area=None):
        self.calls.append(("reachable_block", block_type, reach, area))
        if block_type == "minecraft:air":
            raise ValueError("No air in sight")
        return [5, 64, 5]

    def resolve_interaction(self, identity, parameters, sender):
        self.calls.append(("resolve_interaction", parameters, sender))
        if parameters["coordinates"] == [0, 0, 0]:
            raise RuntimeError("broken")
        return {"blockPosition": parameters["coordinates"], "blockRuntimeId": 7, "face": parameters.get("face", 3)}


class BatchTests(unittest.TestCase):
    def test_each_target_kind_resolves_to_one_click(self):
        world = BatchWorld({"kind": "block", "block": {"x": 1, "y": 2, "z": 3, "face": "east"}})
        results = resolve_interaction_batch(world, [
            {"identityId": "a", "crosshair": True},
            {"identityId": "a", "blockType": "minecraft:chest", "area": {"within": 1}},
            {"identityId": "a", "coordinates": [9, 9, 9], "face": 0},
            {"identityId": "a", "blockType": "minecraft:air"},
            {"identityId": "a", "coordinates": [0, 0, 0]},
        ])
        self.assertEqual(results[0], {"block": {"blockPosition": [1, 2, 3], "blockRuntimeId": 7, "face": 5}})
        self.assertEqual(results[1]["block"]["blockPosition"], [5, 64, 5])
        self.assertIn(("reachable_block", "minecraft:chest", 6.0, {"within": 1}), world.calls)
        self.assertEqual(results[2]["block"]["face"], 0)
        self.assertEqual(results[3], {})  # nothing to click now
        self.assertEqual(results[4]["error"]["code"], "failed")  # one job's failure stays with its item

    def test_the_crosshair_may_be_an_entity_or_nothing(self):
        entity = BatchWorld({"kind": "entity", "entity": {"runtimeId": 12, "type": "minecraft:cow"}})
        self.assertEqual(resolve_interaction_batch(entity, [{"identityId": "a", "crosshair": True}]),
                         [{"entity": {"runtimeId": "12"}}])
        nothing = BatchWorld({"kind": None})
        self.assertEqual(resolve_interaction_batch(nothing, [{"identityId": "a", "crosshair": True}]), [{}])

    def test_malformed_input_fails_the_whole_call(self):
        world = BatchWorld({"kind": None})
        for requests in ("x", [1], [{"identityId": ""}], [{"identityId": "a"}],
                         [{"identityId": "a", "crosshair": True, "blockType": "minecraft:chest"}]):
            with self.subTest(requests=requests), self.assertRaises(ValueError):
                resolve_interaction_batch(world, requests)


if __name__ == "__main__":
    unittest.main()
