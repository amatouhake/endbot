"""container/take/put: grammar, what is clicked, replies, outcome codes, forms and Groups."""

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

CHEST = {"size": 27, "slots": [{"slot": "1", "name": "minecraft:stone", "count": 5},
                               {"slot": "9", "name": "minecraft:iron_pickaxe", "count": 1,
                                "durability": {"remaining": 210, "max": 250}}]}


class Control(FakeControl):
    container = CHEST
    error = None

    def request(self, operation, **params):
        if operation == "container":
            self.calls.append((operation, params))
            if self.error:
                raise self.error
            return {**super().request("status", name=params["name"]), "container": self.container}
        return super().request(operation, **params)


class World(FakeWorld):
    seen = "block"
    block = "minecraft:chest"

    def target(self, identity_id):
        return {"kind": self.seen, "block": {"x": 4, "y": 5, "z": 6, "face": "north", "type": self.block}}

    def reachable_block(self, identity_id, block_type, reach, area=None, container=False):
        return [1, 2, 3]

    def block_info(self, identity_id, coordinates):
        return {"type": self.block}

    def resolve_interaction(self, identity_id, parameters, sender):
        self.resolved = parameters
        return {"blockPosition": [int(value) for value in parameters["coordinates"]], "blockRuntimeId": 9,
                "face": parameters.get("face", 1)}


class ContainerTests(unittest.TestCase):
    def setUp(self):
        self.control, self.world = Control(), World()
        self.service = PlainCommandService(self.control, self.world)
        self.service.execute(["Alice", "spawn"])

    def run_command(self, text, **result):
        self.control.container = {**CHEST, **result}
        return self.service.execute(["Alice", *text.split()])

    def test_grammar(self):
        area = parse_command(["Alice", "blocks", "stone", "within", "4"]).parameters["area"]
        for text, expected in (
            ("container", {"crosshair": True}),
            ("container ~ ~-1 ~", {"coordinates": ["~", "~-1", "~"]}),
            ("container chest within 4", {"blockType": "minecraft:chest", "area": area}),
            ("take all", {"crosshair": True, "selector": "all"}),
            ("take 54 5 from chest", {"blockType": "minecraft:chest", "selector": "54", "count": 5}),
            ("take Iron_Ingot FROM chest", {"blockType": "minecraft:chest", "selector": "minecraft:iron_ingot"}),
            ("take chest from chest", {"blockType": "minecraft:chest", "selector": "minecraft:chest"}),
            ("put minecraft:all 3456", {"crosshair": True, "selector": "minecraft:all", "count": 3456}),
            ("put all into barrel within 4", {"blockType": "minecraft:barrel", "area": area, "selector": "all"}),
            ("put oak_log 8 into furnace fuel", {"blockType": "minecraft:furnace", "selector": "minecraft:oak_log",
                                                 "count": 8, "fuel": True}),
            ("put coal into chest within 4 fuel", {"blockType": "minecraft:chest", "area": area,
                                                   "selector": "minecraft:coal", "fuel": True}),
            ("put raw_iron 8 into furnace input", {"blockType": "minecraft:furnace", "selector": "minecraft:raw_iron",
                                                   "count": 8, "input": True}),
            ("put raw_iron into chest within 4 input", {"blockType": "minecraft:chest", "area": area,
                                                        "selector": "minecraft:raw_iron", "input": True}),
        ):
            with self.subTest(text=text):
                parameters = parse_command(["Alice", *text.split()]).parameters
                if "coordinates" in expected:
                    self.assertEqual(len(parameters["coordinates"]), 3)
                else:
                    self.assertEqual(parameters, expected)

    def test_refused_input_is_localized(self):
        for text in ("container @cow", "container 1 2", "container within 4", "container 1 2 3 within 4", "take",
                     "take from chest", "take stone from", "take stone 5 6", "take stone into chest", "take all 5",
                     "take 55", "take 0", "put 37", "put 01", "put stone 0", "put stone 3457", "put custom:stone",
                     "put st@ne", "take all within 4", "take stone fuel", "put stone fuel into chest",
                     "put stone into chest fuel within 4", "put stone into chest fuel extra",
                     "put stone into chest fuel fuel", "put stone input into chest",
                     "put stone into chest input within 4", "put stone into chest input extra",
                     "put stone into chest input input", "put stone into chest fuel input",
                     "put stone into chest input fuel"):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                parse_command(["Alice", *text.split()])
            if hasattr(caught.exception, "template"):
                self.assertIn(caught.exception.template, JA)
        for operation in ("container", "take", "put"):
            topic = HELP_TOPICS[operation]
            for line in (topic.summary, *topic.details):
                self.assertIn(line, JA)
        for message in ("put all is not meaningful in this container", "This container has no fuel slot",
                        "This container has no input slot", "The item is not a fuel",
                        "The item does not smelt in this block",
                        "The item neither smelts in this block nor burns as fuel",
                        "Only blaze_powder can go into brewing stand fuel"):
            self.assertIn(message, JA)

    def test_looking_lists_the_contents(self):
        result = self.run_command("container chest")
        self.assertIn("chest at 1 2 3: 1: stone x5, 9: iron_pickaxe x1 (210/250)", result.message)
        self.assertEqual(result.data["container"], {"type": "minecraft:chest", "x": 1, "y": 2, "z": 3, "size": 27})
        sent = self.control.calls[-2][1] if self.control.calls[-1][0] == "status" else self.control.calls[-1][1]
        self.assertEqual(sent, {"name": "Alice", "blockPosition": [1, 2, 3], "blockRuntimeId": 9, "face": 1,
                                "blockName": "minecraft:chest"})
        self.assertIn("chest at 4 5 6 is empty", self.run_command("container", slots=[]).message)
        self.assertEqual(self.world.resolved, {"coordinates": [4, 5, 6], "face": 2})
        furnace_slots = [{"slot": "1", "label": "input", "name": "minecraft:oak_log", "count": 3},
                         {"slot": "2", "label": "fuel"}, {"slot": "3", "label": "output"}]
        result = self.run_command("container furnace", slots=furnace_slots)
        self.assertIn("chest at 1 2 3: 1: input: oak_log x3, 2: fuel, 3: output", result.message)

    def test_moves_report_what_really_moved(self):
        moved = [{"item": "minecraft:iron_ingot", "count": 20}]
        for text, found, expected, reason in (
            ("take iron_ingot 20 from chest", {"available": 64}, "took iron_ingot x20 from chest", None),
            ("take iron_ingot 32 from chest", {"available": 20},
             "took iron_ingot x20 from chest (asked for 32; there are no more)", "missing"),
            ("take iron_ingot 32 from chest", {"available": 64, "reason": "full"},
             "took iron_ingot x20 from chest (asked for 32; the inventory is full)", "full"),
            ("put all into chest", {"available": 64, "reason": "full"},
             "put iron_ingot x20 into chest (the container is full)", "full"),
            ("put raw_iron 32 into furnace", {"available": 64, "reason": "slot"},
             "put iron_ingot x20 into chest (asked for 32; its slot is full or holds another item)", "slot"),
            ("put all into chest", {"available": 64, "reason": "interrupted"},
             "put iron_ingot x20 into chest (the visit ended early)", "interrupted"),
        ):
            with self.subTest(text=text, found=found):
                result = self.run_command(text, moved=moved, movedCount=20, **found)
                self.assertTrue(result.accepted)
                self.assertTrue(result.message.endswith(expected), result.message)
                self.assertEqual((result.data["count"], result.data["reason"]), (20, reason))
        sent = next(params for name, params in reversed(self.control.calls) if name == "container")
        self.assertEqual(sent["move"], {"direction": "put", "selector": "all"})
        self.run_command("put coal 8 into furnace fuel", moved=moved, movedCount=8, available=8)
        sent = next(params for name, params in reversed(self.control.calls) if name == "container")
        self.assertEqual(sent["move"], {"direction": "put", "selector": "minecraft:coal", "count": 8, "fuel": True})
        self.run_command("put raw_iron 8 into furnace input", moved=moved, movedCount=8, available=8)
        sent = next(params for name, params in reversed(self.control.calls) if name == "container")
        self.assertEqual(sent["move"], {"direction": "put", "selector": "minecraft:raw_iron", "count": 8,
                                        "input": True})

    def test_moving_nothing_is_an_error_with_its_own_code(self):
        for found, code in (({"available": 0}, "not_found"), ({"available": 5, "reason": "full"}, "conflict"),
                            ({"available": 5, "reason": "refused"}, "conflict"),
                            ({"available": 5, "reason": "time"}, "timeout")):
            result = self.run_command("take stone from chest", moved=[], movedCount=0, **found)
            self.assertEqual((result.accepted, result.code), (False, code))
        self.control.error = RuntimeControlError("blocked", "The container did not open")
        for language in ("en", "ja"):
            result = self.service.execute(["Alice", "container"], SimpleNamespace(language=language))
            self.assertIn(tr(language, "The container did not open"), result.message)
            self.assertEqual(result.code, "blocked")
        self.world.seen = "entity"
        self.assertFalse(self.service.execute(["Alice", "take", "all"]).accepted)

    def test_forms_write_the_typed_commands(self):
        for name in ("Alice", "#miners"):
            actions = buttons(forms.bot_screen(forms.BotView(name, "", {"connectionState": "online"}), "Steve"), 2)
            for button, response, expected in (
                ("Look inside...", '[""]', (name, "container")),
                ("Look inside...", '["chest within 4"]', (name, "container", "chest", "within", "4")),
                ("Take items...", '["Stone", "5", "1 2 3"]', (name, "take", "stone", "5", "from", "1", "2", "3")),
                ("Put items in...", '["all", "", "", false]', (name, "put", "all")),
                ("Put items in...", '["coal", "8", "furnace", true]',
                 (name, "put", "coal", "8", "into", "furnace", "fuel")),
            ):
                command, = forms.modal_commands(actions[button].screen, response)
                self.assertEqual(command, expected)
                parse_command(list(command))

    def test_a_group_visits_one_member_at_a_time(self):
        class Members(GroupControl):
            def request(self, operation, **params):
                if operation == "container":
                    self.calls.append((operation, params))
                    return {"name": params["name"], "container": {**CHEST, "available": 5, "movedCount": 5, "moved": [
                        {"item": "minecraft:stone", "count": 5}]}}
                return super().request(operation, **params)

        with tempfile.TemporaryDirectory() as temporary:
            control = Members()
            service = GroupCommandService(control, World(), GroupStore(Path(temporary) / "groups.json"), lambda _: True)
            service.execute_group(["create", "#miners"])
            for name in ("Alice", "Bob"):
                service.execute([name, "spawn"])
                service.execute_group(["add", "#miners", name])
            taken = service.execute(["#miners", "take", "all", "from", "chest"])
            self.assertIn("accepted 2, failed 0", messages(taken))
            self.assertEqual(len([1 for name, _ in control.calls if name == "container"]), 2)
            self.assertIn("stone x5", messages(service.execute(["#miners", "container", "chest"])))


if __name__ == "__main__":
    unittest.main()
