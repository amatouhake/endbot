"""endbotd's /botask worker: prechecks, interpretation outcomes, candidates and the real plugin link."""

import shlex
import threading
import unittest
from types import SimpleNamespace
from typing import ClassVar

from endbot_core import ask
from endbot_core.forms import ActionScreen
from endbot_core.principal import Principal
from endbotd.ask_service import DECISION_LINES, PRECHECK_LINES, REFUSAL_LINES, AskService, _command_argv
from endbotd.decisions import DecisionsError
from test_endbotd_service import OWNER, ServiceHarness
from test_link import ALICE, FakePlayer, wait_for


def noul(yes: float) -> dict:
    return {"type": "noul", "noul": yes, "confidence": yes}


def choice(question: dict, selected: str, confidence: float, probabilities: dict | None = None) -> dict:
    values = {option: 0.01 for option in question["criteria"]}
    values.update(probabilities or {})
    values[selected] = confidence
    return {"type": "choice", "choice": selected, "probabilities": values, "confidence": confidence}


class FakeDecisions:
    def __init__(self, skill="come", confidence=0.94, alternatives=None, target_key=None, block=None,
                 first_answers=None):
        self.skill = skill
        self.confidence = confidence
        self.alternatives = alternatives or {}
        self.target_key = target_key
        self.block = block
        self.first_answers = first_answers
        self.calls = []

    def decide(self, input_text, questions):
        self.calls.append((input_text, questions))
        if self.block is not None:
            self.block.wait(2)
        if "target" in questions:
            question = questions["target"]
            selected = self.target_key
            if selected is None:
                if "any" in question["criteria"]:
                    selected = "any"
                else:
                    selected = next(key for key in question["criteria"] if key != "other")
            return {"target": choice(question, selected, 0.91)}
        if self.first_answers is not None:
            return self.first_answers
        answers = {
            "scope": noul(0.95),
            "skill": choice(questions["skill"], self.skill, self.confidence, self.alternatives),
        }
        if "bot" in questions:
            answers["bot"] = choice(questions["bot"], next(iter(questions["bot"]["criteria"])), 0.93)
        for key in questions:
            if key.startswith("n"):
                answers[key] = choice(questions[key], "count", 0.92)
        return answers


class ManualClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class CandidateControl:
    def __init__(self):
        self.calls = []
        self.entities = []
        self.fail = False

    def request(self, operation, **parameters):
        self.calls.append((operation, parameters))
        if self.fail:
            raise ValueError("runtime down")
        if operation == "entities":
            return {"entities": list(self.entities)}
        raise ValueError(operation)


class CandidateWorld:
    def __init__(self):
        self.describe_calls = []
        self.inventory_calls = []
        self.slots = []
        self.fail = False

    def describe_entities(self, identity, ids):
        self.describe_calls.append((identity, list(ids)))
        if self.fail:
            raise ValueError("world down")
        return {}

    def inventory(self, name, identity):
        self.inventory_calls.append((name, identity))
        if self.fail:
            raise ValueError("world down")
        return {"slots": list(self.slots)}


IDENTITY = "00000000-0000-4000-8000-000000000001"


class DirectHarness:
    def __init__(self, *, ask_enabled=True, scripting=True, bots=None, decisions=None, per_minute=6, threshold=0.8,
                 chain_problem=None):
        self.clock = ManualClock()
        self.bots = [
            {"name": "Alice", "identityId": IDENTITY, "connectionState": "online"},
        ] if bots is None else bots
        self.control = CandidateControl()
        self.world = CandidateWorld()
        self.decisions = FakeDecisions() if decisions is None else decisions
        self.deliveries = []
        self.runs = []
        self.logs = []
        config = SimpleNamespace(
            ask_enabled=ask_enabled,
            ask_confirm_below=threshold,
            ask_per_minute=per_minute,
            ask_key_path="unused-key-path",
            ask_model="model",
            ask_timeout=1.0,
        )
        self.service = AskService(
            config,
            bots=lambda principal: list(self.bots),
            control=self.control,
            world=self.world,
            scripting_enabled=lambda: scripting,
            chain_problem=lambda: chain_problem,
            run=self.run,
            deliver=self.deliver,
            log=self.log,
            decisions=self.decisions,
            clock=self.clock,
        )
        self.principal = Principal("player", name="Owner", player_id="player-1", language="en")

    def run(self, argv, principal):
        self.runs.append((list(argv), principal))
        return True

    def deliver(self, to, lines, view=None):
        self.deliveries.append((to, list(lines), view))

    def log(self, level, message):
        self.logs.append((level, message))

    def close(self):
        self.service.close()

    def finish(self):
        return wait_for(lambda: self.logs, timeout=2)

    def last_chat(self):
        return self.deliveries[-1][1][-1]


class AskServicePrecheckTests(unittest.TestCase):
    def harness(self, **kwargs):
        harness = DirectHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def test_each_step_one_refusal_is_localized_and_never_calls_the_api(self):
        cases = [
            ("not_player", {}, Principal("console")),
            ("disabled", {"ask_enabled": False}, None),
            ("scripting_disabled", {"scripting": False}, None),
            ("empty", {}, None),
            ("chain_shadowed", {"chain_problem": "chain_shadowed"}, None),
            ("scripts_unavailable", {"chain_problem": "scripts_unavailable"}, None),
        ]
        for code, options, principal in cases:
            with self.subTest(code=code):
                harness = self.harness(**options)
                sender = harness.principal if principal is None else principal
                sentence = "   " if code == "empty" else "Alice come"
                self.assertFalse(harness.service.submit(sentence, sender))
                target = "console" if sender.kind == "console" else sender.player_id
                self.assertEqual(harness.deliveries, [(target, [f"Endbot: {PRECHECK_LINES[code]}"], None)])
                self.assertEqual(harness.decisions.calls, [])
                self.assertEqual(harness.runs, [])
                self.assertIn(f"code={code} ", harness.logs[-1][1])

    def test_no_online_bot_is_refused_in_the_worker_without_calling_the_api(self):
        harness = self.harness(bots=[])
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.deliveries[0], ("player-1", ["Endbot: Thinking..."], None))
        self.assertEqual(harness.last_chat(), f"Endbot: {PRECHECK_LINES['no_online_bot']}")
        self.assertEqual(len(harness.deliveries), 2)
        self.assertEqual(harness.decisions.calls, [])
        self.assertEqual(harness.runs, [])
        self.assertEqual(len(harness.logs), 1)
        self.assertIn("code=no_online_bot ", harness.logs[-1][1])

    def test_a_bot_list_failure_is_refused_in_the_worker_without_calling_the_api(self):
        harness = self.harness()

        def failing_bots(_principal):
            raise RuntimeError("runtime down")

        harness.service._bots = failing_bots
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.deliveries[0], ("player-1", ["Endbot: Thinking..."], None))
        self.assertEqual(harness.last_chat(), f"Endbot: {PRECHECK_LINES['bot_list_unavailable']}")
        self.assertEqual(len(harness.deliveries), 2)
        self.assertEqual(harness.decisions.calls, [])
        self.assertEqual(harness.runs, [])
        self.assertEqual(len(harness.logs), 1)
        self.assertIn("code=bot_list_unavailable ", harness.logs[-1][1])

    def test_the_bot_list_is_read_on_a_worker_thread_after_the_slot_is_reserved(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        threads = []
        harness = self.harness()

        def slow_bots(_principal):
            threads.append(threading.current_thread().name)
            entered.set()
            if not release.wait(2):
                raise RuntimeError("test release missing")
            return list(harness.bots)

        harness.service._bots = slow_bots
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(entered.wait(2))
        self.assertTrue(threads[0].startswith("endbotd-ask"))
        self.assertFalse(harness.service.submit("Alice come", harness.principal))
        self.assertEqual(harness.last_chat(), f"Endbot: {PRECHECK_LINES['in_flight']}")
        release.set()
        self.assertTrue(harness.finish())

    def test_the_per_minute_limit_counts_completed_requests(self):
        harness = self.harness(per_minute=1)
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        harness.clock.advance(1)
        self.assertFalse(harness.service.submit("Alice come", harness.principal))
        self.assertEqual(harness.last_chat(), f"Endbot: {PRECHECK_LINES['over_rate_limit']}")
        self.assertEqual(len(harness.decisions.calls), 1)

    def test_a_player_may_have_only_one_request_in_flight(self):
        release = threading.Event()
        self.addCleanup(release.set)
        decisions = FakeDecisions(block=release)
        harness = self.harness(decisions=decisions)
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(wait_for(lambda: decisions.calls, timeout=2))
        self.assertFalse(harness.service.submit("Alice come", harness.principal))
        self.assertEqual(harness.last_chat(), f"Endbot: {PRECHECK_LINES['in_flight']}")
        release.set()
        self.assertTrue(harness.finish())


class AskServiceOutcomeTests(unittest.TestCase):
    def harness(self, **kwargs):
        harness = DirectHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def test_generated_chain_argv_keeps_the_raw_message_tail_and_round_trips_quotes(self):
        plan = ask.Plan('A "B"', "stop", None, None, None, "stop", 0.9)
        text = ask.command(plan)
        argv = _command_argv(text)
        self.assertEqual(argv[:2], ["run", "chain"])
        self.assertEqual(argv[2], text[len("/botscript run chain "):])
        self.assertEqual(shlex.split(" ".join(argv)), ["run", "chain", 'A "B"', "stop"])

    def test_plan_echoes_the_command_and_submits_typed_botscript_argv_as_the_player(self):
        harness = self.harness()
        secret_sentence = "Alice come SECRET_SENTENCE"
        self.assertTrue(harness.service.submit(secret_sentence, harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
        self.assertEqual(harness.deliveries[0], ("player-1", ["Endbot: Thinking..."], None))
        self.assertEqual(harness.deliveries[1][1], ['Endbot: Running /botscript run chain Alice "come"'])
        self.assertTrue(harness.finish())
        self.assertFalse(any(secret_sentence in message for _level, message in harness.logs))
        self.assertIn("outcome=plan skill=come confidence=0.94 code=ok", harness.logs[-1][1])

    def test_low_confidence_becomes_a_stateless_form_of_commands_plus_cancel(self):
        decisions = FakeDecisions(confidence=0.6, alternatives={"stop": 0.3})
        harness = self.harness(decisions=decisions)
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        _to, lines, view = harness.deliveries[1]
        self.assertEqual(lines, [])
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.title, "Which did you mean?")
        self.assertEqual(len(view.items), 3)
        first, second, cancel = view.items
        self.assertEqual(first.text, '/botscript run chain Alice "come"')
        self.assertEqual(second.text, '/botscript run chain Alice "stop"')
        self.assertEqual(first.action.commands, (("run", "chain", 'Alice "come"'),))
        self.assertEqual(second.action.commands, (("run", "chain", 'Alice "stop"'),))
        self.assertEqual((first.action.command, second.action.command), ("botscript", "botscript"))
        self.assertEqual(cancel.text, "Cancel")
        self.assertEqual(cancel.action.commands, ())
        self.assertTrue(harness.finish())
        self.assertIn("outcome=candidates", harness.logs[-1][1])

    def test_every_interpreter_refusal_reason_has_its_player_line(self):
        for reason, template in REFUSAL_LINES.items():
            with self.subTest(reason=reason):
                harness = self.harness()
                harness.service._interpret = lambda *_args, reason=reason: ask.Refusal(reason)
                self.assertTrue(harness.service.submit("Alice come", harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), f"Endbot: {template}")
                self.assertEqual(harness.runs, [])
                self.assertIn(f"code={reason} ", harness.logs[-1][1])

    def test_an_extraction_refusal_never_calls_the_api(self):
        harness = self.harness()
        self.assertTrue(harness.service.submit("x" * 201, harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.decisions.calls, [])
        self.assertEqual(harness.last_chat(), f"Endbot: {REFUSAL_LINES['too_long']}")
        self.assertIn("code=too_long ", harness.logs[-1][1])

    def test_a_malformed_decisions_answer_is_the_bad_answer_refusal(self):
        harness = self.harness(decisions=FakeDecisions(first_answers={}))
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), f"Endbot: {REFUSAL_LINES['bad_answer']}")
        self.assertIn("code=bad_answer ", harness.logs[-1][1])

    def test_every_decisions_error_code_has_its_player_line(self):
        class FailingDecisions:
            def __init__(self, code):
                self.code = code
                self.calls = []

            def decide(self, input_text, questions):
                self.calls.append((input_text, questions))
                raise DecisionsError(self.code)

        for code, template in DECISION_LINES.items():
            with self.subTest(code=code):
                harness = self.harness(decisions=FailingDecisions(code))
                self.assertTrue(harness.service.submit("Alice come", harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), f"Endbot: {template}")
                self.assertEqual(harness.runs, [])
                self.assertIn(f"outcome=error skill=- confidence=0.00 code={code}", harness.logs[-1][1])

    def test_a_surroundings_read_failure_is_a_refusal(self):
        harness = self.harness(decisions=FakeDecisions(skill="hit"))
        harness.control.fail = True
        harness.control.entities = [{"runtimeId": 1, "type": "minecraft:zombie"}]
        self.assertTrue(harness.service.submit("Alice hit", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), "Endbot: could not read the Bot's surroundings")
        self.assertEqual(harness.runs, [])


class AskServiceCandidateTests(unittest.TestCase):
    def harness(self, **kwargs):
        harness = DirectHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def test_hit_collects_deduplicated_valid_nearby_types_without_entity_details(self):
        harness = self.harness(decisions=FakeDecisions(skill="hit"))
        harness.control.entities = [
            {"runtimeId": 1, "type": "minecraft:zombie"},
            {"runtimeId": 2, "type": "minecraft:zombie"},
            {"runtimeId": 3, "type": "minecraft:cow"},
            {"runtimeId": 4, "type": "minecraft:player"},
            {"runtimeId": 5, "type": "not a type"},
            {"runtimeId": 6, "type": "123"},
            {"runtimeId": 7},
            "malformed",
        ]
        self.assertTrue(harness.service.submit("Alice hit", harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.control.calls, [("entities", {"name": "Alice", "limit": 64})])
        self.assertEqual(harness.world.describe_calls, [])
        target = harness.decisions.calls[1][1]["target"]
        descriptions = list(target["criteria"].values())
        self.assertEqual(descriptions[:2], ["minecraft:zombie", "minecraft:cow"])
        self.assertEqual(len([text for text in descriptions if "zombie" in text]), 1)
        self.assertNotIn("minecraft:player", descriptions)
        self.assertEqual(harness.runs[0][0], ["run", "chain", 'Alice "hit"'])

    def test_give_collects_inventory_item_types_once(self):
        harness = self.harness(decisions=FakeDecisions(skill="give"))
        harness.world.slots = [
            {"name": "minecraft:apple"},
            {"name": "minecraft:apple"},
            {"name": "minecraft:stone"},
        ]
        self.assertTrue(harness.service.submit("Alice give", harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.world.inventory_calls, [("Alice", IDENTITY)])
        target = harness.decisions.calls[1][1]["target"]
        self.assertEqual(list(target["criteria"].values())[:2], ["minecraft:apple", "minecraft:stone"])
        self.assertEqual(harness.runs[0][0], ["run", "chain", 'Alice "give minecraft:apple"'])

    def test_a_bot_made_private_during_the_first_decision_is_not_read(self):
        harness = self.harness(decisions=FakeDecisions(skill="give"))
        harness.world.slots = [{"name": "minecraft:apple"}]
        original = harness.decisions.decide

        def decide(text, questions):
            answers = original(text, questions)
            harness.bots = []  # the owner made Alice private while the API answered
            return answers

        harness.decisions.decide = decide
        self.assertTrue(harness.service.submit("Alice give", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.world.inventory_calls, [])
        self.assertEqual(harness.runs, [])
        self.assertEqual(harness.last_chat(), "Endbot: could not read the Bot's surroundings")

    def test_mine_uses_the_fixed_block_list_without_world_or_runtime_reads(self):
        harness = self.harness(decisions=FakeDecisions(skill="mine"))
        self.assertTrue(harness.service.submit("Alice mine", harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.control.calls, [])
        self.assertEqual((harness.world.describe_calls, harness.world.inventory_calls), ([], []))
        target = harness.decisions.calls[1][1]["target"]
        self.assertEqual(next(iter(target["criteria"].values())), ask.MINE_CANDIDATES[0][1])
        self.assertNotIn("any", target["criteria"])
        self.assertEqual(harness.runs[0][0], ["run", "chain", f'Alice "mine {ask.MINE_CANDIDATES[0][0]}"'])


class EndbotAskLinkTests(ServiceHarness):
    scripting: ClassVar[dict] = {"enabled": True}
    ask_enabled = True
    ask_confirm_below = 0.8

    def test_candidate_reads_use_the_read_only_runtime_control(self):
        self.assertIs(self.service.ask_service._control, self.service._runtime_control)
        self.assertIsNot(self.service.ask_service._control, self.service._inputs)

    def prepare(self):
        link = self.link()
        player = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(link, player)
        self.console(link, "add", "Alice")
        sender = Principal("player", player_id=ALICE)
        self.script_submissions = []
        original_submit = self.service.runner.submit

        def record_submit(argv, principal, *, command="bot"):
            self.script_submissions.append((list(argv), principal, command))
            return True

        self.service.runner.submit = record_submit
        self.addCleanup(setattr, self.service.runner, "submit", original_submit)
        return link, player, sender

    def install_decisions(self, decisions):
        self.service.ask_service._decisions = decisions
        return decisions

    def add_bot(self, name, identity, state="online"):
        self.control.bots[name] = {
            "identityId": identity,
            "name": name,
            "desiredState": "online",
            "connectionState": state,
        }

    def test_chain_problem_reports_a_missing_store_and_a_built_in_chain(self):
        self.assertIsNone(self.service._chain_problem())
        store = self.service.scripts.store
        self.service.scripts.store = None
        self.addCleanup(setattr, self.service.scripts, "store", store)
        self.assertEqual(self.service._chain_problem(), "scripts_unavailable")

    def test_a_missing_script_store_is_a_refusal_not_a_link_error(self):
        link, _player, sender = self.prepare()
        self.add_bot("Alice", IDENTITY)
        decisions = self.install_decisions(FakeDecisions())
        store = self.service.scripts.store
        self.service.scripts.store = None
        self.addCleanup(setattr, self.service.scripts, "store", store)
        self.assertEqual(self.submit(link, sender, "botask", "Alice come"), {"accepted": False, "code": "refused"})
        self.assertEqual(decisions.calls, [])

    def test_plan_crosses_the_link_echoes_and_reaches_runner_submit_with_the_player_principal(self):
        link, player, sender = self.prepare()
        self.add_bot("Alice", IDENTITY)
        decisions = self.install_decisions(FakeDecisions())
        secret_sentence = 'Alice come; say "hi" SECRET_SENTENCE'
        answer = self.submit(link, sender, "botask", secret_sentence)
        self.assertEqual(answer, {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: self.script_submissions, timeout=2))
        argv, principal, command = self.script_submissions[0]
        self.assertEqual((argv, command), (["run", "chain", 'Alice "come"'], "botscript"))
        self.assertEqual(decisions.calls[0][0], secret_sentence)
        self.assertEqual((principal.kind, principal.player_id, principal.xuid, principal.name),
                         ("player", ALICE, OWNER, "Alice"))
        self.assertTrue(wait_for(
            lambda: 'Endbot: Running /botscript run chain Alice "come"' in player.messages, timeout=2))
        self.assertIn("Endbot: Thinking...", player.messages)
        self.assertFalse(any(secret_sentence in message for _level, message in self.logs))

    def test_a_candidates_form_crosses_the_link_with_commands_and_cancel(self):
        link, player, sender = self.prepare()
        self.add_bot("Alice", IDENTITY)
        self.install_decisions(FakeDecisions(confidence=0.6, alternatives={"stop": 0.3}))
        self.assertEqual(self.submit(link, sender, "botask", "Alice come"), {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: self.views, timeout=2))
        self.assertEqual(self.views[0][0], player.name)
        view = self.views[0][1]
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.title, "Which did you mean?")
        self.assertEqual([item.text for item in view.items], [
            '/botscript run chain Alice "come"',
            '/botscript run chain Alice "stop"',
            "Cancel",
        ])
        self.assertEqual(view.items[0].action.commands, (("run", "chain", 'Alice "come"'),))
        self.assertEqual(view.items[-1].action.commands, ())

    def test_other_players_private_and_offline_bots_are_not_offered(self):
        link, _player, sender = self.prepare()
        mine = "00000000-0000-4000-8000-000000000002"
        secret = "00000000-0000-4000-8000-000000000003"
        offline = "00000000-0000-4000-8000-000000000004"
        self.add_bot("Mine", mine)
        self.add_bot("Secret", secret)
        self.add_bot("Offline", offline, state="offline")
        ownership = self.service.commands.ownership
        ownership.set_owner("bots", secret, "xuid:2535400000000099", "Bob")
        ownership.set_visibility("bots", secret, "private")
        decisions = self.install_decisions(FakeDecisions())
        self.assertEqual(self.submit(link, sender, "botask", "come"), {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: self.script_submissions, timeout=2))
        questions = decisions.calls[0][1]
        offered = set(questions["bot"]["criteria"].values())
        self.assertIn("Mine", offered)
        self.assertNotIn("Secret", offered)
        self.assertNotIn("Offline", offered)
        self.assertEqual(self.script_submissions[0][0], ["run", "chain", 'Mine "come"'])


if __name__ == "__main__":
    unittest.main()
