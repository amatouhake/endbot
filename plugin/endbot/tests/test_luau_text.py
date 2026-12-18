import json
import unittest
from pathlib import Path

from endbot_core.luau_text import _string
from endbot_core.operations import Operation
from test_operations import generated

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "luau_equivalents.json").read_text(encoding="utf-8"))


class LuauFixtureTests(unittest.TestCase):
    def test_fixtures_render_their_exact_command_and_luau_line(self):
        self.assertGreaterEqual(len(FIXTURES), 10)
        for entry in FIXTURES:
            with self.subTest(operation=entry["operation"], luau=entry["luau"]):
                operation = Operation(entry["operation"], entry["target"], dict(entry["params"]))
                self.assertEqual(operation.text(), entry["command"])
                self.assertEqual(operation.luau(), entry["luau"])


class LuauRenderingTests(unittest.TestCase):
    def test_false_and_an_alias_use_their_luau_spellings(self):
        self.assertEqual(Operation("sneak", "Alice", {"value": False}).luau(), 'bot("Alice"):sneak(false)')
        self.assertEqual(Operation("teleport", "Alice", {"target": "me"}).luau(), 'bot("Alice"):tp("me")')

    def test_strings_escape_quotes_backslashes_and_controls(self):
        self.assertEqual(_string('quote"back\\slash\n\x01\x85'), '"quote\\"back\\\\slash\\n\\x01\\u{85}"')
        operation = Operation("tp", "Alice", {"target": "Major\x01Nelson"})
        self.assertEqual(operation.luau(), 'bot("Alice"):tp("Major\\x01Nelson")')

    def test_every_generated_operation_renders_or_is_declined_without_raising(self):
        count, rendered, declined = 0, 0, 0
        for operation in generated():
            with self.subTest(operation=operation):
                line = operation.luau()
                if operation.target is None or "[" in operation.target:
                    self.assertIsNone(line)
                else:
                    self.assertIsNotNone(line)
                    self.assertFalse(line.endswith(";"))
                count += 1
                rendered += line is not None
                declined += line is None
        self.assertGreater(count, 1000)
        self.assertGreater(rendered, 1000)
        self.assertGreater(declined, 1000)


class LuauNoneTests(unittest.TestCase):
    def test_an_indexed_group_member_has_no_standalone_constructor(self):
        operation = Operation("tp", "#miners[2]", {"target": "me"})
        self.assertIsNone(operation.luau())

    def test_a_root_operation_has_no_bot_or_group_receiver(self):
        self.assertIsNone(Operation("help", None, {"topic": "move"}).luau())
        self.assertIsNone(Operation("list", None, {}).luau())

    def test_an_area_without_an_initial_shape_cannot_start_a_minus_chain(self):
        operation = Operation("destroy", "Alice", {"type": "oak_log", "area": "except 1 2 3"})
        self.assertIsNone(operation.luau())

    def test_an_absolute_area_value_api_luau_would_round_is_declined(self):
        operation = Operation("destroy", "Alice", {"type": "oak_log", "area": "within 0.1234567"})
        self.assertIsNone(operation.luau())
        tiny = Operation("destroy", "Alice", {"type": "oak_log", "area": "within 0.0000001"})
        self.assertIsNone(tiny.luau())

    def test_an_integer_luau_cannot_represent_exactly_is_declined(self):
        operation = Operation("move", "Alice", {"direction": "forward", "ticks": 2**53 + 1})
        self.assertIsNone(operation.luau())
        exact = Operation("move", "Alice", {"direction": "forward", "ticks": 2**53})
        self.assertEqual(exact.luau(), 'bot("Alice"):move("forward", {ticks = 9007199254740992})')

    def test_decimal_relative_area_coordinates_remain_exact(self):
        operation = Operation("destroy", "Alice", {"type": "oak_log", "area": "within ~0.0000001 ~ ~"})
        self.assertEqual(
            operation.luau(),
            'bot("Alice"):destroy("oak_log", {area = area.cell("~0.0000001", "~", "~")})',
        )


if __name__ == "__main__":
    unittest.main()
