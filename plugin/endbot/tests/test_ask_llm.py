"""Pure prompt, context, answer parsing and chat sanitisation for LLM /botask planning."""

from __future__ import annotations

import json
import unittest

from endbot_core.ask_llm import (
    MAX_CONTEXT_TYPES,
    BadAnswer,
    build_context,
    parse_answer,
    prompt_text,
    sanitize_model_text,
)


class ContextTests(unittest.TestCase):
    def test_the_context_has_only_the_allowed_keys_with_bare_capped_types(self) -> None:
        context = build_context(
            bot="Bot One",
            time_of_day="sunset",
            inventory={"minecraft:oak_log": 3, "oak_log": 2, "minecraft:air": 0, "bad item": 5, "apple": 0},
            visible_blocks=["minecraft:oak_log", "oak_log", "minecraft:lit_furnace", "not a block"],
            stations_nearby=["minecraft:chest", "chest", "minecraft:furnace"],
            entities=["minecraft:zombie", "zombie", "minecraft:player", "not an entity"],
        )
        self.assertEqual(
            list(context),
            ["bot", "time_of_day", "inventory", "visible_blocks_nearby", "stations_nearby", "entities_nearby"],
        )
        self.assertEqual(context["inventory"], {"oak_log": 5})
        self.assertEqual(context["visible_blocks_nearby"], ["lit_furnace", "oak_log"])
        self.assertEqual(context["stations_nearby"], ["chest", "furnace"])
        self.assertEqual(context["entities_nearby"], ["zombie"])

    def test_every_type_list_is_capped_at_64(self) -> None:
        blocks = [f"block_{index}" for index in range(MAX_CONTEXT_TYPES + 20)]
        context = build_context(
            bot="Bot",
            time_of_day="day",
            inventory={},
            visible_blocks=blocks,
            stations_nearby=blocks,
            entities=blocks,
        )
        for key in ("visible_blocks_nearby", "stations_nearby", "entities_nearby"):
            self.assertEqual(len(context[key]), MAX_CONTEXT_TYPES)

    def test_the_prompt_places_the_json_context_before_the_request(self) -> None:
        context = build_context(
            bot="Bot", time_of_day="night", inventory={"minecraft:torch": 2},
            visible_blocks=["minecraft:coal_ore"], stations_nearby=["minecraft:furnace"], entities=["minecraft:cow"],
        )
        text = prompt_text(context, "make light")
        self.assertIn("## Step language", text)
        self.assertIn("make <item> [count]", text)
        self.assertIn("give everything / drop everything / put everything [into chest|barrel]", text)
        self.assertIn("A make/craft request ends with make only", text)
        self.assertIn("「作って」 alone does not mean bring it", text)
        self.assertIn('持ち物全部渡して → {"steps": ["give everything"]', text)
        self.assertIn("write it as minecraft:chest /\n  minecraft:barrel", text)
        self.assertIn("After into/from write plain chest or barrel", text)
        self.assertIn("are steps you have, not future events", text)
        self.assertLess(text.index("## Context"), text.index("## Request"))
        encoded = text.split("## Context\n", 1)[1].split("\n\n## Request", 1)[0]
        self.assertEqual(json.loads(encoded), context)
        self.assertTrue(text.endswith("## Request\nmake light"))
        self.assertNotIn("x", context)
        self.assertNotIn("position", encoded)
        self.assertNotIn("runtimeId", encoded)


class ParseTests(unittest.TestCase):
    def test_valid_answer_shapes(self) -> None:
        steps = parse_answer('{"steps":["mine sand 8","give sand 8"],"note":"done"}')
        self.assertEqual(steps.steps, ("mine sand 8", "give sand 8"))
        self.assertEqual(steps.note, "done")
        self.assertEqual(parse_answer('{"refuse":"no"}').refuse, "no")
        self.assertEqual(parse_answer('{"ask":"which one?"}').ask, "which one?")

    def test_a_note_written_as_the_last_step_is_read_as_the_note(self) -> None:
        for step in ('note: \\"渡します。\\"', "note: 渡します。", '\\"note\\": \\"渡します。\\"', "Note:渡します。"):
            with self.subTest(step=step):
                answer = parse_answer('{"steps":["mine dirt 6","give dirt 6","' + step + '"]}')
                self.assertEqual(answer.steps, ("mine dirt 6", "give dirt 6"))
                self.assertEqual(answer.note, "渡します。")
        self.assertEqual(parse_answer('{"steps":["come","note: b"],"note":"a"}').note, "a")
        # Only as the last of several steps: anything else is left for the planner to refuse.
        self.assertEqual(parse_answer('{"steps":["note: a"]}').steps, ("note: a",))
        self.assertEqual(parse_answer('{"steps":["note: a","come"]}').steps, ("note: a", "come"))

    def test_steps_may_omit_the_note_and_are_limited_to_16_non_empty_strings(self) -> None:
        self.assertEqual(parse_answer('{"steps":["come"]}').note, "")
        parse_answer('{"steps":[' + ",".join('"come"' for _ in range(16)) + "]}")
        invalid = (
            '{"steps":[]}',
            '{"steps":[' + ",".join('"come"' for _ in range(17)) + "]}",
            '{"steps":[" "]}',
            '{"steps":["come",3]}',
            '{"steps":"come"}',
        )
        for text in invalid:
            with self.subTest(text=text[:60]), self.assertRaises(BadAnswer):
                parse_answer(text)

    def test_any_other_shape_is_a_bad_answer(self) -> None:
        invalid = (
            "not json",
            "[]",
            "{}",
            '{"steps":["come"],"refuse":"no"}',
            '{"steps":["come"],"extra":true}',
            '{"refuse":""}',
            '{"ask":""}',
            '{"refuse":"no","ask":"which"}',
            '{"note":"hello"}',
            '{"steps":["come"],"steps":["stop"]}',
        )
        for text in invalid:
            with self.subTest(text=text), self.assertRaises(BadAnswer):
                parse_answer(text)
        with self.assertRaises(BadAnswer):
            parse_answer("[" * 2000 + "]" * 2000)


class SanitiseTests(unittest.TestCase):
    def test_colors_controls_and_length_are_removed_for_chat(self) -> None:
        text = "§lred§r line one\nline two\x00 end"
        self.assertEqual(sanitize_model_text(text), "red line oneline two end")
        capped = sanitize_model_text("x" * 250)
        self.assertEqual(len(capped), 200)
        self.assertTrue(capped.endswith("..."))


if __name__ == "__main__":
    unittest.main()
