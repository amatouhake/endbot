"""endbotd's /botask worker: prechecks, interpretation outcomes, candidates and the real plugin link."""

import json
import shlex
import threading
import unittest
from dataclasses import replace
from types import SimpleNamespace
from typing import ClassVar

from endbot_core import ask
from endbot_core.forms import ActionScreen
from endbot_core.principal import Principal
from endbotd.ask_service import (
    DECISION_LINES,
    PRECHECK_LINES,
    REFUSAL_LINES,
    AskService,
    _command_argv,
    _quoted_sentence,
)
from endbotd.decisions import DecisionsError
from test_endbotd_service import OWNER, CapacityWorld, ServiceHarness
from test_link import ALICE, FakePlayer, wait_for


def noul(yes: float) -> dict:
    return {"type": "noul", "noul": yes, "confidence": yes}


def choice(question: dict, selected: str, confidence: float, probabilities: dict | None = None) -> dict:
    values = {option: 0.01 for option in question["criteria"]}
    values.update(probabilities or {})
    values[selected] = confidence
    return {"type": "choice", "choice": selected, "probabilities": values, "confidence": confidence}


def quoted_chat(sentence: str, reason: str) -> str:
    return f'Endbot: "{_quoted_sentence(sentence)}": {reason}'


class FakeDecisions:
    def __init__(self, skill="come", confidence=0.94, alternatives=None, target_key=None, block=None,
                 first_answers=None, bot_choice=None, direction="forward", time_choice="duration"):
        self.skill = skill
        self.confidence = confidence
        self.alternatives = alternatives or {}
        self.target_key = target_key
        self.block = block
        self.first_answers = first_answers
        self.bot_choice = bot_choice
        self.direction = direction
        self.time_choice = time_choice
        self.calls = []

    def decide(self, input_text, questions):
        self.calls.append((input_text, questions))
        if self.block is not None:
            self.block.wait(2)
        if "scope" not in questions:
            answers = {}
            if "target" in questions:
                question = questions["target"]
                selected = self.target_key
                if selected is None:
                    if "any" in question["criteria"]:
                        selected = "any"
                    else:
                        selected = next(key for key in question["criteria"] if key != "other")
                answers["target"] = choice(question, selected, 0.91)
            if "direction" in questions:
                answers["direction"] = choice(questions["direction"], self.direction, 0.91)
            if "time" in questions:
                answers["time"] = choice(questions["time"], self.time_choice, 0.91)
            return answers
        if self.first_answers is not None:
            return self.first_answers
        answers = {
            "scope": noul(0.95),
            "skill": choice(questions["skill"], self.skill, self.confidence, self.alternatives),
        }
        if "bot" in questions:
            selected = self.bot_choice or next(iter(questions["bot"]["criteria"]))
            answers["bot"] = choice(questions["bot"], selected, 0.93)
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
IDENTITY2 = "00000000-0000-4000-8000-000000000002"


def bot_profile(name, identity=IDENTITY):
    return {"name": name, "identityId": identity, "connectionState": "online"}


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
        self.assertEqual(harness.last_chat(), quoted_chat("Alice come", PRECHECK_LINES["no_online_bot"]))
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
        self.assertEqual(harness.last_chat(), quoted_chat("Alice come", PRECHECK_LINES["bot_list_unavailable"]))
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

    def test_a_tp_decision_becomes_the_tp_chain_step_without_a_second_request(self):
        harness = self.harness(decisions=FakeDecisions(skill="tp"))
        self.assertTrue(harness.service.submit("Alice teleport to me", harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "tp"'], harness.principal)])
        self.assertEqual(len(harness.decisions.calls), 1)
        self.assertEqual((harness.control.calls, harness.world.inventory_calls), ([], []))
        self.assertTrue(harness.finish())
        self.assertIn("outcome=plan skill=tp confidence=0.94 code=ok", harness.logs[-1][1])

    def test_low_confidence_becomes_a_stateless_form_of_commands_plus_cancel(self):
        decisions = FakeDecisions(confidence=0.6, alternatives={"stop": 0.3})
        harness = self.harness(decisions=decisions)
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        _to, lines, view = harness.deliveries[1]
        self.assertEqual(lines, [])
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.title, "Which did you mean?")
        self.assertEqual(view.content, '"Alice come"')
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

    def test_an_unnamed_request_opens_one_button_per_bot(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        harness = self.harness(bots=bots, decisions=FakeDecisions(bot_choice="unnamed"))
        self.assertTrue(harness.service.submit("come", harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        _to, lines, view = harness.deliveries[1]
        self.assertEqual(lines, [])
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.content, '"come"')
        self.assertEqual([item.text for item in view.items], [
            '/botscript run chain Alice "come"',
            '/botscript run chain Bob "come"',
            "Cancel",
        ])
        self.assertEqual(len(harness.decisions.calls), 1)

    def test_other_refuses_an_unlisted_named_bot_and_opens_no_form(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        decisions = FakeDecisions(bot_choice="other")
        harness = self.harness(bots=bots, decisions=decisions)
        sentence = "Goldie come here"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        reason = REFUSAL_LINES["unknown_bot"].format(bots="Alice, Bob")
        self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
        self.assertIsNone(harness.deliveries[-1][2])
        self.assertEqual(harness.runs, [])
        self.assertEqual(len(decisions.calls), 1)
        self.assertIn("code=unknown_bot ", harness.logs[-1][1])

    def test_unnamed_bot_dependent_target_skills_refuse_with_bot_names_without_world_reads(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        for skill in ("hit", "give", "hold", "drop"):
            with self.subTest(skill=skill):
                decisions = FakeDecisions(skill=skill, bot_choice="unnamed")
                harness = self.harness(bots=bots, decisions=decisions)
                sentence = f"{skill} something"
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                reason = REFUSAL_LINES["no_bot"].format(bots="Alice, Bob")
                self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
                self.assertEqual((harness.control.calls, harness.world.inventory_calls), ([], []))
                self.assertEqual(len(decisions.calls), 1)

    def test_quoted_sentences_are_sanitized_and_capped(self):
        self.assertEqual(_quoted_sentence("§cred\nnext\x07"), "rednext")
        self.assertEqual(_quoted_sentence("x" * 61), "x" * 57 + "...")
        self.assertEqual(len(_quoted_sentence("x" * 100)), 60)

    def test_a_japanese_refusal_quotes_the_sentence_with_corner_brackets(self):
        harness = self.harness(decisions=FakeDecisions(first_answers={}))
        harness.principal = Principal("player", name="Owner", player_id="player-1", language="ja")
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), "Endbot: 「Alice come」: 回答を読み取れませんでした")

    def test_every_interpreter_refusal_reason_has_its_player_line(self):
        for reason, template in REFUSAL_LINES.items():
            with self.subTest(reason=reason):
                harness = self.harness()
                bot = "Alice" if "{bot}" in template else None
                harness.service._interpret = lambda *_args, reason=reason, bot=bot: ask.Refusal(reason, bot=bot)
                self.assertTrue(harness.service.submit("Alice come", harness.principal))
                self.assertTrue(harness.finish())
                player_reason = template.format(bot="Alice", bots="Alice")
                self.assertEqual(harness.last_chat(), quoted_chat("Alice come", player_reason))
                self.assertEqual(harness.runs, [])
                self.assertIn(f"code={reason} ", harness.logs[-1][1])

    def test_an_extraction_refusal_never_calls_the_api(self):
        harness = self.harness()
        sentence = "x" * 201
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.decisions.calls, [])
        self.assertEqual(harness.last_chat(), quoted_chat(sentence, REFUSAL_LINES["too_long"]))
        self.assertIn("code=too_long ", harness.logs[-1][1])

    def test_a_malformed_decisions_answer_is_the_bad_answer_refusal(self):
        harness = self.harness(decisions=FakeDecisions(first_answers={}))
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), quoted_chat("Alice come", REFUSAL_LINES["bad_answer"]))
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
                self.assertEqual(harness.last_chat(), quoted_chat("Alice come", template))
                self.assertEqual(harness.runs, [])
                self.assertIn(f"outcome=error skill=- confidence=0.00 code={code}", harness.logs[-1][1])

    def test_a_surroundings_read_failure_is_a_refusal(self):
        harness = self.harness(decisions=FakeDecisions(skill="hit"))
        harness.control.fail = True
        harness.control.entities = [{"runtimeId": 1, "type": "minecraft:zombie"}]
        self.assertTrue(harness.service.submit("Alice hit", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), quoted_chat("Alice hit", "could not read the Bot's surroundings"))
        self.assertEqual(harness.runs, [])


class AskServiceCandidateTests(unittest.TestCase):
    def harness(self, **kwargs):
        harness = DirectHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def test_empty_inventory_and_surroundings_have_their_own_refusals(self):
        cases = (
            ("give", REFUSAL_LINES["no_items"].format(bot="Alice")),
            ("hold", REFUSAL_LINES["no_items"].format(bot="Alice")),
            ("drop", REFUSAL_LINES["no_items"].format(bot="Alice")),
            ("hit", REFUSAL_LINES["no_entities"].format(bot="Alice")),
        )
        for skill, reason in cases:
            with self.subTest(skill=skill):
                harness = self.harness(decisions=FakeDecisions(skill=skill))
                sentence = f"Alice {skill} something"
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
                self.assertEqual(len(harness.decisions.calls), 1)

    def test_target_other_has_the_matching_item_or_entity_refusal(self):
        cases = (
            ("give", REFUSAL_LINES["no_matching_item"].format(bot="Alice")),
            ("hold", REFUSAL_LINES["no_matching_item"].format(bot="Alice")),
            ("drop", REFUSAL_LINES["no_matching_item"].format(bot="Alice")),
            ("hit", REFUSAL_LINES["no_matching_entity"].format(bot="Alice")),
        )
        for skill, reason in cases:
            with self.subTest(skill=skill):
                harness = self.harness(decisions=FakeDecisions(skill=skill, target_key="other"))
                harness.world.slots = [{"name": "minecraft:apple"}]
                harness.control.entities = [{"runtimeId": 1, "type": "minecraft:zombie"}]
                sentence = f"Alice {skill} something"
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
                self.assertEqual(len(harness.decisions.calls), 2)

    def test_unnamed_mine_still_resolves_its_target_before_offering_bots(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        decisions = FakeDecisions(skill="mine", bot_choice="unnamed")
        harness = self.harness(bots=bots, decisions=decisions)
        self.assertTrue(harness.service.submit("mine something", harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        view = harness.deliveries[1][2]
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(len(decisions.calls), 2)
        self.assertEqual([item.text for item in view.items[:2]], [
            f'/botscript run chain Alice "mine {ask.MINE_CANDIDATES[0][0]}"',
            f'/botscript run chain Bob "mine {ask.MINE_CANDIDATES[0][0]}"',
        ])

    def test_unnamed_give_with_one_online_bot_reads_that_bots_inventory(self):
        decisions = FakeDecisions(skill="give", bot_choice="unnamed")
        harness = self.harness(decisions=decisions)
        harness.world.slots = [{"name": "minecraft:apple"}]
        self.assertTrue(harness.service.submit("give something", harness.principal))
        self.assertTrue(wait_for(lambda: harness.runs, timeout=2))
        self.assertEqual(harness.world.inventory_calls, [("Alice", IDENTITY)])
        self.assertEqual(len(decisions.calls), 2)
        self.assertEqual(harness.runs[0][0], ["run", "chain", 'Alice "give minecraft:apple"'])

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

    def test_hold_and_drop_collect_inventory_item_types_once(self):
        for skill in ("hold", "drop"):
            with self.subTest(skill=skill):
                harness = self.harness(decisions=FakeDecisions(skill=skill))
                harness.world.slots = [
                    {"name": "minecraft:apple"},
                    {"name": "minecraft:apple"},
                    {"name": "minecraft:stone"},
                ]
                self.assertTrue(harness.service.submit(f"Alice {skill}", harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(harness.world.inventory_calls, [("Alice", IDENTITY)])
                target = harness.decisions.calls[1][1]["target"]
                self.assertEqual(list(target["criteria"].values())[:2], ["minecraft:apple", "minecraft:stone"])
                self.assertEqual(harness.runs[0][0], ["run", "chain", f'Alice "{skill} minecraft:apple"'])

    def test_multi_word_inventory_literals_resolve_without_a_target_decision(self):
        for skill in ("give", "hold", "drop"):
            with self.subTest(skill=skill):
                harness = self.harness(decisions=FakeDecisions(skill=skill))
                harness.world.slots = [
                    {"name": "minecraft:apple"},
                    {"name": "minecraft:golden_apple"},
                ]
                self.assertTrue(harness.service.submit(f"Alice {skill} a golden apple", harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(len(harness.decisions.calls), 1)
                self.assertEqual(
                    harness.runs[0][0],
                    ["run", "chain", f'Alice "{skill} minecraft:golden_apple"'],
                )

    def test_walk_and_wait_use_second_round_questions_without_world_reads(self):
        cases = (
            ("walk", "Alice walk", {"direction": "back"}, "direction", "walk back"),
            ("wait", "Alice wait 30秒", {"time_choice": "duration"}, "time", "wait 30"),
            ("wait", "Alice 夜まで待って", {"time_choice": "night"}, "time", "wait night"),
        )
        for skill, sentence, options, key, step in cases:
            with self.subTest(sentence=sentence):
                harness = self.harness(decisions=FakeDecisions(skill=skill, **options))
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(len(harness.decisions.calls), 2)
                self.assertEqual(set(harness.decisions.calls[1][1]), {key})
                self.assertEqual((harness.control.calls, harness.world.inventory_calls), ([], []))
                self.assertEqual(harness.runs[0][0], ["run", "chain", f'Alice "{step}"'])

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
        self.assertEqual(harness.last_chat(), quoted_chat("Alice give", "could not read the Bot's surroundings"))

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


class AskLlmLinkWorld(CapacityWorld):
    def inventory(self, name, identity_id=None):
        return {"slots": [{"slot": "1", "name": "minecraft:apple", "count": 2}]}

    def visible_scan_begin(self, identity_id, limit):
        return {"scanId": "scan", "total": 1}

    def visible_scan_status(self, scan_id):
        return {"scanId": scan_id, "state": "complete", "done": 1, "total": 1,
                "complete": True, "blocks": ["minecraft:dirt", "minecraft:crafting_table"]}

    def visible_scan_cancel(self, scan_id):
        return {"canceled": True}

    def world_time(self):
        return {"time": 1000, "phase": "day"}


class WireFakeLlm:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def generate(self, contents):
        self.calls.append(contents)
        return self.answer


class EndbotAskLinkTests(ServiceHarness):
    scripting: ClassVar[dict] = {"enabled": True}
    ask_enabled = True
    ask_confirm_below = 0.8

    def test_candidate_reads_use_the_read_only_runtime_control(self):
        self.assertIs(self.service.ask_service._control, self.service._runtime_control)
        self.assertIsNot(self.service.ask_service._control, self.service._inputs)

    def prepare(self, world=None):
        link = self.link() if world is None else self.link(world=world)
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
        self.assertEqual(view.content, '"Alice come"')
        self.assertEqual([item.text for item in view.items], [
            '/botscript run chain Alice "come"',
            '/botscript run chain Alice "stop"',
            "Cancel",
        ])
        self.assertEqual(view.items[0].action.commands, (("run", "chain", 'Alice "come"'),))
        self.assertEqual(view.items[-1].action.commands, ())

    def test_an_llm_multi_step_plan_crosses_the_link_as_a_run_this_plan_form(self):
        link, player, sender = self.prepare(world=AskLlmLinkWorld())
        self.add_bot("Alice", IDENTITY)
        self.service.ask_service.config = replace(self.service.ask_service.config, ask_mode="llm")
        answer = json.dumps({"steps": ["walk right 30", "come"], "note": "Walking first."})
        llm = WireFakeLlm(answer)
        self.service.ask_service._llm = llm
        original_request = self.control.request

        def request(operation, **parameters):
            if operation == "entities":
                return {"entities": [{"runtimeId": "9", "type": "minecraft:cow"}]}
            return original_request(operation, **parameters)

        self.control.request = request
        self.assertEqual(self.submit(link, sender, "botask", "walk right then come"), {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: self.views, timeout=2))
        self.assertEqual(self.views[0][0], player.name)
        view = self.views[0][1]
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.title, "Run this plan?")
        self.assertEqual(view.content, '"walk right then come"\n\nWalking first.\n1. walk right 30\n2. come')
        self.assertEqual(view.items[0].action.commands, (("run", "chain", 'Alice "walk right 30; come"'),))
        self.assertEqual(view.items[1].action.commands, ())
        self.assertEqual(len(llm.calls), 1)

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
