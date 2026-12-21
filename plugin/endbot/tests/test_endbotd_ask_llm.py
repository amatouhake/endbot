"""LLM planning mode of endbotd's /botask worker, with fake LLM, control and world."""

from __future__ import annotations

import json
import shlex
import unittest

from endbot_core.forms import ActionScreen
from endbotd.ask_service import REFUSAL_LINES, _chain_command, _command_argv
from endbotd.llm import LlmError
from test_endbotd_ask import (
    IDENTITY2,
    CandidateControl,
    CandidateWorld,
    DirectHarness,
    bot_profile,
    quoted_chat,
)
from test_link import wait_for
from test_planner import recipes_with


class FakeLlm:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def generate(self, contents):
        self.calls.append([dict(turn, parts=[dict(part) for part in turn["parts"]]) for turn in contents])
        if not self.answers:
            raise AssertionError("unexpected LLM call")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class LlmControl(CandidateControl):
    def __init__(self, recipes=None):
        super().__init__()
        self.recipes = recipes

    def request(self, operation, **parameters):
        if operation == "recipe":
            self.calls.append((operation, parameters))
            if self.recipes is None:
                return {"recipe": {"item": parameters["item"], "crafting": [], "smelting": []}}
            item = parameters["item"].removeprefix("minecraft:")
            return {"recipe": self.recipes(item)}
        return super().request(operation, **parameters)


class LlmWorld(CandidateWorld):
    def __init__(self):
        super().__init__()
        self.visible_blocks = []
        self.phase = "day"
        self.visible_calls = []
        self.scan_cancels = []
        self.scan_status_calls = []

    def visible_scan_begin(self, identity, limit):
        self.visible_calls.append((identity, limit))
        if self.fail:
            raise ValueError("world down")
        return {"scanId": "scan-1", "total": 1}

    def visible_scan_status(self, scan_id):
        self.scan_status_calls.append(scan_id)
        if self.fail:
            raise ValueError("world down")
        state = getattr(self, "scan_state", "complete")
        return {"scanId": scan_id, "state": state, "done": 1, "total": 1,
                "complete": state == "complete", "blocks": list(self.visible_blocks)}

    def visible_scan_cancel(self, scan_id):
        self.scan_cancels.append(scan_id)
        return {"canceled": True}

    def world_time(self):
        if self.fail:
            raise ValueError("world down")
        return {"time": 1000, "phase": self.phase}


def answer_steps(*steps, note="I will do that."):
    return json.dumps({"steps": list(steps), "note": note})


class LlmHarness(DirectHarness):
    def __init__(self, llm=None, **kwargs):
        super().__init__(**kwargs)
        self.control = LlmControl()
        self.world = LlmWorld()
        self.service._control = self.control
        self.service._world = self.world
        self.llm = FakeLlm(answer_steps("come")) if llm is None else llm
        self.service._llm = self.llm
        self.service.config.ask_mode = "llm"
        self.service.config.ask_llm_model = "gemini-3.5-flash-lite"
        self.prepare_context()

    def prepare_context(self):
        self.world.slots = [
            {"slot": "1", "name": "minecraft:apple", "count": 2},
            {"slot": "2", "name": "minecraft:oak_log", "count": 3},
            {"slot": "offhand", "name": "minecraft:torch", "count": 9},
        ]
        self.world.visible_blocks = [
            "minecraft:dirt",
            "minecraft:crafting_table",
            "minecraft:lit_furnace",
            "minecraft:chest",
        ]
        self.control.entities = [
            {"runtimeId": "9", "type": "minecraft:cow", "position": {"x": 1, "y": 64, "z": 2}, "nameTag": "secret"},
            {"runtimeId": "10", "type": "minecraft:player", "position": {"x": 2, "y": 64, "z": 2}},
        ]


class AskServiceLlmTests(unittest.TestCase):
    def harness(self, **kwargs):
        harness = LlmHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    def context_json(self, harness):
        prompt = harness.llm.calls[0][0]["parts"][0]["text"]
        return json.loads(prompt.split("## Context\n", 1)[1].split("\n\n## Request", 1)[0])

    def test_a_single_step_runs_immediately_and_the_context_has_only_allowed_facts(self):
        secret_sentence = "mine dirt until full and bring it"
        harness = self.harness()
        self.assertTrue(harness.service.submit(secret_sentence, harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
        self.assertEqual(harness.deliveries[1][1], ['Endbot: Running /botscript run chain Alice "come"'])
        self.assertTrue(harness.finish())

        context = self.context_json(harness)
        self.assertEqual(
            list(context),
            ["bot", "time_of_day", "inventory", "visible_blocks_nearby", "stations_nearby", "entities_nearby"],
        )
        self.assertEqual(context["bot"], "Alice")
        self.assertEqual(context["time_of_day"], "day")
        self.assertEqual(context["inventory"], {"apple": 2, "oak_log": 3})
        self.assertNotIn("torch", context["inventory"])  # equipment slots are not chain inventory
        self.assertEqual(context["visible_blocks_nearby"], ["chest", "crafting_table", "dirt", "lit_furnace"])
        self.assertEqual(context["stations_nearby"], ["chest", "crafting_table", "furnace"])
        self.assertEqual(context["entities_nearby"], ["cow"])
        self.assertEqual(harness.world.scan_cancels, [])
        prompt = harness.llm.calls[0][0]["parts"][0]["text"]
        self.assertNotIn("Owner", prompt)
        self.assertNotIn("position", prompt)
        self.assertNotIn("runtimeId", prompt)
        self.assertNotIn("nameTag", prompt)
        self.assertFalse(any(secret_sentence in message for _level, message in harness.logs))
        self.assertIn("mode=llm steps=1 fallback=no repair=no", harness.logs[-1][1])

    def test_a_slow_scan_uses_its_partial_result_at_the_time_limit_and_is_canceled(self):
        harness = self.harness()
        harness.world.scan_state = "reading"
        harness.world.visible_blocks = ["minecraft:birch_log"]
        harness.service._sleep = lambda seconds: harness.clock.advance(seconds)
        self.assertTrue(harness.service.submit("come here", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))

        context = self.context_json(harness)
        self.assertEqual(context["visible_blocks_nearby"], ["birch_log"])
        self.assertEqual(harness.world.scan_cancels, ["scan-1"])
        self.assertGreater(len(harness.world.scan_status_calls), 1)
        self.assertTrue(harness.finish())

    def test_two_or_more_steps_open_a_stateless_run_this_plan_form(self):
        harness = self.harness(llm=FakeLlm(answer_steps("walk right 30", "come", note="Walking first.")))
        sentence = "walk right for 30 seconds then come back"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        to, lines, view = harness.deliveries[1]
        self.assertEqual((to, lines), ("player-1", []))
        self.assertIsInstance(view, ActionScreen)
        self.assertEqual(view.title, "Run this plan?")
        self.assertEqual(view.content, f'"{sentence}"\n\nWalking first.\n1. walk right 30\n2. come')
        self.assertEqual(len(view.items), 2)
        run, cancel = view.items
        self.assertEqual(run.text, "Run")
        self.assertEqual(run.action.command, "botscript")
        self.assertEqual(run.action.commands, (("run", "chain", 'Alice "walk right 30; come"'),))
        self.assertEqual(cancel.text, "Cancel")
        self.assertEqual(cancel.action.commands, ())
        self.assertEqual(harness.runs, [])
        self.assertTrue(harness.finish())
        self.assertIn("mode=llm steps=2", harness.logs[-1][1])

    def test_refuse_and_ask_are_single_sanitised_quoted_lines_without_fallback(self):
        cases = (
            (json.dumps({"refuse": "§cI cannot\nbuild that\x07"}), "I cannotbuild that", "model_refuse"),
            (json.dumps({"ask": "Which chest?"}), "Which chest?", "model_ask"),
        )
        for raw, expected, code in cases:
            with self.subTest(code=code):
                harness = self.harness(llm=FakeLlm(raw))
                sentence = "do something unclear"
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), quoted_chat(sentence, expected))
                self.assertEqual((harness.runs, harness.decisions.calls), ([], []))
                self.assertIn(f"code={code} ", harness.logs[-1][1])

    def test_make_expands_through_the_recipe_operation_with_per_request_caching(self):
        harness = self.harness(llm=FakeLlm(answer_steps("make torch 4", "give torch 4")))
        harness.control.recipes = recipes_with()
        harness.world.slots = [
            {"slot": "1", "name": "minecraft:coal", "count": 6},
            {"slot": "2", "name": "minecraft:oak_planks", "count": 2},
        ]
        self.assertTrue(harness.service.submit("make me four torches", harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.deliveries) == 2, timeout=2))
        view = harness.deliveries[1][2]
        self.assertIsInstance(view, ActionScreen)
        self.assertIn("1. craft stick 4", view.content)
        self.assertIn("2. craft torch 4", view.content)
        self.assertIn("3. give torch 4", view.content)
        run = view.items[0]
        self.assertEqual(
            run.action.commands,
            (("run", "chain", 'Alice "craft stick 4; craft torch 4; give torch 4"'),),
        )
        recipe_calls = [parameters for operation, parameters in harness.control.calls if operation == "recipe"]
        self.assertEqual(recipe_calls, [
            {"name": "Alice", "item": "minecraft:torch"},
            {"name": "Alice", "item": "minecraft:stick"},
        ])
        self.assertTrue(harness.finish())

    def test_one_repair_turn_corrects_a_plan_and_the_repair_contents_are_multi_turn(self):
        bad = answer_steps("give diamond 10")
        fixed = answer_steps("come", note="Coming instead.")
        harness = self.harness(llm=FakeLlm(bad, fixed))
        self.assertTrue(harness.service.submit("bring me diamonds", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
        self.assertEqual(len(harness.llm.calls), 2)
        repair = harness.llm.calls[1]
        self.assertEqual([turn["role"] for turn in repair], ["user", "model", "user"])
        self.assertEqual(repair[1]["parts"][0]["text"], bad)
        self.assertIn("That plan cannot run:", repair[2]["parts"][0]["text"])
        self.assertIn("Reply with corrected JSON only.", repair[2]["parts"][0]["text"])
        self.assertTrue(harness.finish())
        self.assertIn("repair=yes", harness.logs[-1][1])

    def test_debug_log_writes_sentence_model_answers_problem_and_expanded_steps(self):
        bad = answer_steps("give diamond 10")
        fixed = answer_steps("give apple all")
        harness = self.harness(llm=FakeLlm(bad, fixed))
        harness.service.config.ask_debug_log = True
        sentence = "bring me everything"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "give apple all"'], harness.principal)])

        debug = [(level, message) for level, message in harness.logs if message.startswith("/botask debug ")]
        self.assertEqual([level for level, _message in debug], ["info"] * 6)
        messages = [message for _level, message in debug]
        self.assertTrue(all(message.startswith("/botask debug 000001: ") for message in messages))
        self.assertIn(f"sentence: {sentence}", messages[0])
        self.assertIn('context: {"bot":"Alice"', messages[1])
        self.assertIn("model answer turn 1: ", messages[2])
        self.assertIn(bad, messages[2])
        self.assertIn("planner problem: ", messages[3])
        self.assertIn("would have 0 diamond", messages[3])
        self.assertIn("model answer turn 2: ", messages[4])
        self.assertIn(fixed, messages[4])
        self.assertIn('expanded steps: ["give apple all"]', messages[5])
        self.assertTrue(all(len(message) <= 2000 for message in messages))
        self.assertFalse(any("x-goog-api-key" in message for _level, message in harness.logs))
        self.assertTrue(harness.finish())

    def test_debug_log_lines_are_capped_and_control_characters_are_replaced(self):
        harness = self.harness()
        harness.service.config.ask_debug_log = True
        sentence = "\n" + "x" * 2100
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(wait_for(lambda: len(harness.logs) >= 2, timeout=2))
        level, message = harness.logs[0]
        self.assertEqual(level, "info")
        self.assertTrue(message.startswith("/botask debug 000001: sentence: ?xxxx"))
        self.assertEqual(len(message), 2000)
        self.assertNotIn("\n", message)
        self.assertTrue(harness.finish())

    def test_a_second_plan_problem_is_a_localized_refusal_not_fallback(self):
        bad = answer_steps("give diamond 10")
        harness = self.harness(llm=FakeLlm(bad, bad))
        sentence = "bring me diamonds"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        self.assertIn('Endbot: "bring me diamonds": I could not make a plan that works:', harness.last_chat())
        self.assertEqual(harness.decisions.calls, [])
        self.assertEqual(harness.runs, [])
        self.assertIn("code=bad_plan ", harness.logs[-1][1])
        self.assertIn("repair=yes", harness.logs[-1][1])

    def test_rate_limit_unavailable_and_bad_json_fall_back_to_decisions(self):
        cases = (
            LlmError("rate_limited"),
            LlmError("unavailable"),
            LlmError("bad_response"),
            "not json",
        )
        for failure in cases:
            with self.subTest(failure=failure):
                harness = self.harness(llm=FakeLlm(failure))
                self.assertTrue(harness.service.submit("Alice come", harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
                self.assertEqual(len(harness.decisions.calls), 1)
                self.assertTrue(harness.finish())
                self.assertIn("fallback=yes", harness.logs[-1][1])

    def test_missing_or_rejected_key_never_falls_back(self):
        cases = (
            ("no_key", "natural-language commands are not set up; ask the operator to save an API key"),
            ("unauthorized", "the API key was rejected; ask the operator to replace it"),
        )
        for code, message in cases:
            with self.subTest(code=code):
                harness = self.harness(llm=FakeLlm(LlmError(code)))
                self.assertTrue(harness.service.submit("Alice come", harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), quoted_chat("Alice come", message))
                self.assertEqual((harness.decisions.calls, harness.runs), ([], []))
                self.assertIn("fallback=no", harness.logs[-1][1])

    def test_an_empty_expanded_plan_sends_the_sanitised_note_as_a_chat_line(self):
        harness = self.harness(llm=FakeLlm(answer_steps("make apple 1", note="§aAlready carrying one.")))
        self.assertTrue(harness.service.submit("make an apple", harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), "Endbot: Already carrying one.")
        self.assertEqual(harness.runs, [])
        self.assertIn("outcome=done", harness.logs[-1][1])

    def test_an_everything_step_reaches_chain_unexpanded(self):
        harness = self.harness(llm=FakeLlm(answer_steps("give everything", note="Everything you carry.")))
        self.assertTrue(harness.service.submit("give me everything you have", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "give everything"'], harness.principal)])
        self.assertTrue(harness.finish())

    def test_a_namespaced_chest_is_an_item_through_the_planner_path(self):
        harness = self.harness(llm=FakeLlm(answer_steps("give minecraft:chest 1")))
        harness.world.slots.append({"slot": "3", "name": "minecraft:chest", "count": 1})
        self.assertTrue(harness.service.submit("give me one chest", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "give minecraft:chest 1"'], harness.principal)])
        self.assertTrue(harness.finish())

    def test_several_bots_need_a_name_and_an_unknown_vocative_is_refused_before_the_llm(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        for sentence, reason in (
            ("come here", REFUSAL_LINES["no_bot"].format(bots="Alice, Bob")),
            ("Goldie, come here", REFUSAL_LINES["unknown_bot"].format(bots="Alice, Bob")),
        ):
            with self.subTest(sentence=sentence):
                harness = self.harness(bots=bots)
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
                self.assertEqual(harness.llm.calls, [])
                self.assertEqual(harness.runs, [])

    def test_a_leading_visible_vocative_selects_among_several_bots(self):
        bots = [bot_profile("Alice"), bot_profile("Bob", IDENTITY2)]
        for sentence in ("Alice, come", "Aliceに砂を掘らせて"):
            with self.subTest(sentence=sentence):
                harness = self.harness(bots=bots)
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
                self.assertEqual(len(harness.llm.calls), 1)
                self.assertTrue(harness.finish())

    def test_a_bot_name_that_is_only_an_item_word_does_not_select_among_several_bots(self):
        bots = [bot_profile("Alice"), bot_profile("Apple", IDENTITY2)]
        sentence = "Put an apple into the chest"
        harness = self.harness(bots=bots)
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        reason = REFUSAL_LINES["no_bot"].format(bots="Alice, Apple")
        self.assertEqual(harness.last_chat(), quoted_chat(sentence, reason))
        self.assertEqual(harness.llm.calls, [])
        self.assertEqual(harness.runs, [])

    def test_leading_adverbs_are_not_unknown_bot_names_with_one_bot(self):
        for sentence in ("Now come here", "First walk right, then come back"):
            with self.subTest(sentence=sentence):
                harness = self.harness()
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
                self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
                self.assertEqual(len(harness.llm.calls), 1)
                self.assertTrue(harness.finish())

    def test_chain_command_quoting_round_trips_a_spaced_bot_name_and_joined_steps(self):
        command = _chain_command('A "Bot" Name', ["walk right 30", "come"])
        argv = _command_argv(command)
        self.assertEqual(shlex.split(" ".join(argv)), ["run", "chain", 'A "Bot" Name', "walk right 30; come"])

    def test_a_world_read_failure_is_the_existing_surroundings_refusal(self):
        harness = self.harness()
        harness.world.fail = True
        sentence = "come here"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), quoted_chat(sentence, "could not read the Bot's surroundings"))
        self.assertEqual((harness.llm.calls, harness.decisions.calls, harness.runs), ([], [], []))
        self.assertIn("code=surroundings ", harness.logs[-1][1])

    def test_a_recipe_read_failure_is_the_existing_surroundings_refusal(self):
        class BrokenRecipes:
            def __call__(self, item):
                raise ValueError("runtime down")

        harness = self.harness(llm=FakeLlm(answer_steps("make torch 1")))
        harness.control.recipes = BrokenRecipes()
        harness.world.slots = []
        sentence = "make a torch"
        self.assertTrue(harness.service.submit(sentence, harness.principal))
        self.assertTrue(harness.finish())
        self.assertEqual(harness.last_chat(), quoted_chat(sentence, "could not read the Bot's surroundings"))
        self.assertEqual((harness.decisions.calls, harness.runs), ([], []))
        self.assertIn("code=surroundings ", harness.logs[-1][1])

    def test_a_repair_refusal_or_question_is_deliberate_and_never_falls_back(self):
        bad = answer_steps("give diamond 10")
        for raw, code in ((json.dumps({"refuse": "I cannot correct that"}), "model_refuse"),
                          (json.dumps({"ask": "Which item instead?"}), "model_ask")):
            with self.subTest(code=code):
                harness = self.harness(llm=FakeLlm(bad, raw))
                sentence = "bring me diamonds"
                self.assertTrue(harness.service.submit(sentence, harness.principal))
                self.assertTrue(harness.finish())
                self.assertEqual(harness.decisions.calls, [])
                self.assertIn(f"code={code} ", harness.logs[-1][1])
                self.assertIn("repair=yes", harness.logs[-1][1])

    def test_a_repair_answer_that_sanitises_to_nothing_is_unreadable_and_falls_back(self):
        bad = answer_steps("give diamond 10")
        harness = self.harness(llm=FakeLlm(bad, json.dumps({"refuse": "\x00"})))
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.runs, [(["run", "chain", 'Alice "come"'], harness.principal)])
        self.assertEqual(len(harness.decisions.calls), 1)
        self.assertTrue(harness.finish())
        self.assertIn("fallback=yes", harness.logs[-1][1])
        self.assertIn("repair=yes", harness.logs[-1][1])

    def test_decision_mode_does_not_call_the_llm(self):
        harness = self.harness()
        harness.service.config.ask_mode = "decision"
        self.assertTrue(harness.service.submit("Alice come", harness.principal))
        self.assertTrue(wait_for(lambda harness=harness: harness.runs, timeout=2))
        self.assertEqual(harness.llm.calls, [])
        self.assertEqual(len(harness.decisions.calls), 1)
        self.assertTrue(harness.finish())


if __name__ == "__main__":
    unittest.main()
