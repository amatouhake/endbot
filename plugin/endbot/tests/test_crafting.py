"""craft: grammar, which grid or table is used, replies, outcome codes and forms."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from endbot_core import forms
from endbot_core.commands import HELP_TOPICS, parse_command
from endbot_core.control import RuntimeControlError
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.i18n import JA, tr
from plain_service import PlainCommandService
from test_command_service import FakeControl, FakeWorld
from test_forms import buttons
from test_groups import GroupControl, messages


class Control(FakeControl):
    craft = None
    error = None

    def request(self, operation, **params):
        if operation == "craft":
            self.calls.append((operation, params))
            if self.error:
                raise self.error
            return {**super().request("status", name=params["name"]), "craft": self.craft}
        return super().request(operation, **params)


class World(FakeWorld):
    block = "minecraft:crafting_table"

    def reachable_block(self, identity_id, block_type, reach, area=None, container=False):
        self.found = (block_type, area)
        return [1, 2, 3]

    def block_info(self, identity_id, coordinates):
        return {"type": self.block}

    def resolve_interaction(self, identity_id, parameters, sender):
        self.resolved = parameters
        return {"blockPosition": [int(value) for value in parameters["coordinates"]], "blockRuntimeId": 9, "face": 1}


class CraftTests(unittest.TestCase):
    def setUp(self):
        self.control, self.world = Control(), World()
        self.service = PlainCommandService(self.control, self.world)
        self.service.execute(["Alice", "spawn"])

    def run_command(self, text, language="en", **found):
        self.control.craft = {"item": "minecraft:stick", "crafts": 1, **found}
        return self.service.execute(["Alice", *text.split()], SimpleNamespace(language=language))

    def sent(self):
        return next(params for name, params in reversed(self.control.calls) if name == "craft")

    def test_grammar(self):
        area = parse_command(["Alice", "blocks", "stone", "within", "4"]).parameters["area"]
        for text, expected in (
            ("craft stick", {"item": "minecraft:stick"}),
            ("craft Stick 4", {"item": "minecraft:stick", "count": 4}),
            ("craft minecraft:torch 2304", {"item": "minecraft:torch", "count": 2304}),
            ("craft iron_pickaxe AT crafting_table", {"item": "minecraft:iron_pickaxe",
                                                      "blockType": "minecraft:crafting_table"}),
            ("craft iron_pickaxe at crafting_table within 4", {"item": "minecraft:iron_pickaxe",
                                                               "blockType": "minecraft:crafting_table", "area": area}),
            ("craft stick 4 with Birch_Planks", {"item": "minecraft:stick", "count": 4,
                                                 "with": "minecraft:birch_planks"}),
            ("craft chest at crafting_table with oak_planks within 4", {
                "item": "minecraft:chest", "with": "minecraft:oak_planks", "blockType": "minecraft:crafting_table",
                "area": area}),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_command(["Alice", *text.split()]).parameters, expected)
        relative = parse_command(["Alice", "craft", "torch", "at", "~", "~", "~1"]).parameters
        self.assertEqual(len(relative["coordinates"]), 3)

    def test_refused_input_is_localized(self):
        for text in ("craft", "craft stick 0", "craft stick 2305", "craft stick at", "craft stick within 4",
                     "craft stick 4 5", "craft st@ck", "craft stick at @cow", "craft stick at 1 2",
                     "craft stick at 1 2 3 within 4", "craft stick with", "craft stick with at crafting_table",
                     "craft stick with b@d", "craft stick with oak_planks with birch_planks", "craft with oak_planks"):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                parse_command(["Alice", *text.split()])
            if hasattr(caught.exception, "template"):
                self.assertIn(caught.exception.template, JA)
        topic = HELP_TOPICS["craft"]
        for line in (topic.summary, *topic.details):
            self.assertIn(line, JA)

    def test_the_own_grid_needs_no_block(self):
        result = self.run_command("craft stick 4", made=4, wanted=4)
        self.assertTrue(result.accepted)
        self.assertTrue(result.message.endswith("crafted stick x4"), result.message)
        self.assertEqual(self.sent(), {"name": "Alice", "item": "minecraft:stick", "count": 4})
        self.assertEqual(result.data["made"], 4)
        self.assertNotIn("craftingTable", result.data)
        self.run_command("craft stick with birch_planks", made=4)
        self.assertEqual(self.sent(), {"name": "Alice", "item": "minecraft:stick", "with": "minecraft:birch_planks"})
        for language, text in (("en", "No crafting recipe makes stick with dirt"),
                               ("ja", "dirt を使って stick を作るレシピはありません")):
            refused = self.run_command("craft stick with dirt", language, made=0, reason="not_an_ingredient")
            self.assertEqual((refused.accepted, refused.code), (False, "invalid_argument"))
            self.assertIn(text, refused.message)
        self.assertTrue(self.run_command("craft stick 4", "ja", made=4).message.endswith("stick を 4 個作りました"))

    def test_a_crafting_table_is_found_and_clicked(self):
        result = self.run_command("craft iron_pickaxe at crafting_table", item="minecraft:iron_pickaxe", made=1)
        self.assertTrue(result.message.endswith("crafted iron_pickaxe x1"), result.message)
        self.assertEqual(self.world.found, ("minecraft:crafting_table", None))
        self.assertEqual(self.sent(), {"name": "Alice", "item": "minecraft:iron_pickaxe", "blockPosition": [1, 2, 3],
                                       "blockRuntimeId": 9, "face": 1, "blockName": "minecraft:crafting_table"})
        self.assertEqual(result.data["craftingTable"], {"type": "minecraft:crafting_table", "x": 1, "y": 2, "z": 3})
        self.run_command("craft iron_pickaxe at 4 5 6", made=1)
        self.assertEqual(self.world.resolved, {"coordinates": [4, 5, 6]})
        self.world.block = "minecraft:chest"
        calls = len(self.control.calls)
        result = self.run_command("craft iron_pickaxe at 4 5 6", made=1)
        self.assertEqual((result.accepted, result.code), (False, "invalid_argument"))
        self.assertIn("chest is not a crafting table", result.message)
        self.assertFalse(any(name == "craft" for name, _ in self.control.calls[calls:]))

    def test_a_short_count_says_why(self):
        for found, expected, reason in (
            ({"made": 4}, "crafted stick x4 (asked for 8; the ingredients ran out)", "missing"),
            ({"made": 4}, "crafted stick x4 (asked for 8; the inventory is full)", "full"),
            ({"made": 4}, "crafted stick x4 (asked for 8; the server refused the rest)", "refused"),
            ({"made": 4}, "crafted stick x4 (asked for 8; it took too long)", "time"),
        ):
            with self.subTest(reason=reason):
                result = self.run_command("craft stick 8", reason=reason, **found)
                self.assertTrue(result.accepted)
                self.assertTrue(result.message.endswith(expected), result.message)
                self.assertEqual((result.data["made"], result.data["reason"]), (4, reason))
        kept = self.run_command("craft stick 8", reason="full", made=4, returned=False)
        self.assertTrue(kept.message.endswith("Some ingredients could not go back into the inventory"), kept.message)
        self.assertFalse(kept.data["returned"])
        japanese = self.run_command("craft stick 8", "ja", reason="full", made=4, returned=False)
        self.assertIn("材料の一部をインベントリに戻せませんでした", japanese.message)

    def test_crafting_nothing_is_an_error_with_its_own_code(self):
        for found, code, english, japanese in (
            ({"reason": "no_recipe"}, "invalid_argument", "No crafting recipe makes stick",
             "stick を作るクラフトのレシピはありません"),
            ({"reason": "needs_crafting_table"}, "invalid_argument",
             "stick needs a crafting table: add at crafting_table", "stick には作業台が必要です"),
            ({"reason": "missing", "needs": [{"item": "any planks", "count": 2}]}, "not_found",
             "Not enough ingredients for stick: one craft takes any planks x2", "1回に 任意の planks x2 が必要です"),
            ({"reason": "refused"}, "conflict", "Nothing was crafted: the server refused the rest",
             "何も作れませんでした"),
            ({"reason": "time"}, "timeout", "Nothing was crafted: it took too long", "時間がかかりすぎました"),
        ):
            with self.subTest(found=found):
                for language, text in (("en", english), ("ja", japanese)):
                    result = self.run_command("craft stick", language, made=0, **found)
                    self.assertEqual((result.accepted, result.code), (False, code))
                    self.assertIn(text, result.message)
                    if found["reason"] == "needs_crafting_table":
                        self.assertEqual(result.data, {"reason": "needs_crafting_table"})
        self.control.error = RuntimeControlError("blocked", "The crafting table did not open")
        for language in ("en", "ja"):
            result = self.service.execute(["Alice", "craft", "stick", "at", "crafting_table"],
                                          SimpleNamespace(language=language))
            self.assertIn(tr(language, "The crafting table did not open"), result.message)
            self.assertEqual(result.code, "blocked")

    def test_the_form_writes_the_typed_command(self):
        for name in ("Alice", "#miners"):
            actions = buttons(forms.bot_screen(forms.BotView(name, "", {"connectionState": "online"}), "Steve"), 2)
            for response, expected in (
                ('["Stick", "", "", ""]', (name, "craft", "stick")),
                ('["stick", "8", "birch_planks", ""]', (name, "craft", "stick", "8", "with", "birch_planks")),
                ('["iron_pickaxe", "", "", "crafting_table within 4"]',
                 (name, "craft", "iron_pickaxe", "at", "crafting_table", "within", "4")),
            ):
                command, = forms.modal_commands(actions["Craft..."].screen, response)
                self.assertEqual(command, expected)
                parse_command(list(command))
            with self.assertRaises(forms.FormResponseError):
                forms.modal_commands(actions["Craft..."].screen, '["stick", "", "birch_planks 64", ""]')

    def test_a_group_crafts_one_member_at_a_time(self):
        class Members(GroupControl):
            def request(self, operation, **params):
                if operation == "craft":
                    self.calls.append((operation, params))
                    return {"name": params["name"], "craft": {"item": "minecraft:stick", "made": 4, "crafts": 1}}
                return super().request(operation, **params)

        with tempfile.TemporaryDirectory() as temporary:
            control = Members()
            service = GroupCommandService(control, World(), GroupStore(Path(temporary) / "groups.json"), lambda _: True)
            service.execute_group(["create", "#miners"])
            for name in ("Alice", "Bob"):
                service.execute([name, "spawn"])
                service.execute_group(["add", "#miners", name])
            crafted = service.execute(["#miners", "craft", "stick", "4"])
            self.assertIn("accepted 2, failed 0", messages(crafted))
            self.assertEqual([params["name"] for name, params in control.calls if name == "craft"], ["Alice", "Bob"])

    def test_a_group_tells_missing_items_from_a_missing_bot(self):
        class Members(GroupControl):
            def request(self, operation, **params):
                if operation == "craft":
                    if params["name"] == "Bob":
                        raise RuntimeControlError("not_found", "Bot Bob does not exist")
                    return {"name": params["name"], "craft": {
                        "item": "minecraft:stick", "made": 0, "crafts": 0, "reason": "missing",
                        "needs": [{"item": "birch_planks", "count": 2}]}}
                if operation == "container":
                    return {"name": params["name"], "container": {
                        "slots": [], "size": 27, "moved": [], "movedCount": 0, "available": 0}}
                return super().request(operation, **params)

        class Chest(World):
            block = "minecraft:chest"

        for world, command, english, japanese in (
            (World(), "craft stick", "Reasons: not enough items 1, missing Bot profile 1",
             "アイテムが足りない 1, Bot プロファイルなし 1"),
            (Chest(), "take stick from chest", "Reasons: not enough items 2", "アイテムが足りない 2"),
        ):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as temporary:
                service = GroupCommandService(Members(), world, GroupStore(Path(temporary) / "groups.json"),
                                              lambda _: True)
                service.execute_group(["create", "#miners"])
                for name in ("Alice", "Bob"):
                    service.execute([name, "spawn"])
                    service.execute_group(["add", "#miners", name])
                self.assertIn(english, messages(service.execute(["#miners", *command.split()])))
                self.assertIn(japanese, messages(service.execute(["#miners", *command.split()],
                                                                 SimpleNamespace(language="ja"))))


if __name__ == "__main__":
    unittest.main()
