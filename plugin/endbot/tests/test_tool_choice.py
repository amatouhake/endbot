"""Choosing and holding the item that breaks a block best (`hold best`, `destroy ... tool best`)."""

import unittest

from endbot_core import tools
from endbot_core.commands import CommandSyntaxError, parse_command
from endbot_core.i18n import LocalizedError
from endbot_core.tool_table import BLOCKS
from plain_service import PlainCommandService
from test_command_service import FakeControl, FakeWorld


def tool(slot, name, remaining=None, maximum=None, efficiency=0, silk_touch=0, fortune=0):
    entry = {"slot": str(slot), "name": f"minecraft:{name}", "count": 1}
    if silk_touch:
        entry["silkTouch"] = silk_touch
    if fortune:
        entry["fortune"] = fortune
    if maximum is not None:
        entry["durability"] = {"remaining": maximum if remaining is None else remaining, "max": maximum}
    if efficiency:
        entry["efficiency"] = efficiency
    return entry


WOODEN = 59
STONE = 131
IRON = 250
DIAMOND = 1561


class BreakTimeTests(unittest.TestCase):
    def test_vanilla_break_times(self):
        # Hardness 1.5 stone: a hand cannot make it drop (x100), a pickaxe can (x30).
        self.assertEqual(tools.break_ticks("stone", None), (150, False))
        self.assertEqual(tools.break_ticks("stone", "minecraft:wooden_pickaxe"), (23, True))
        self.assertEqual(tools.break_ticks("stone", "minecraft:diamond_pickaxe"), (6, True))
        # Obsidian drops only from a diamond or netherite pickaxe.
        self.assertEqual(tools.break_ticks("obsidian", "minecraft:iron_pickaxe")[1], False)
        self.assertEqual(tools.break_ticks("obsidian", "minecraft:diamond_pickaxe"), (132, True))
        self.assertEqual(tools.break_ticks("minecraft:dirt", None), (15, True))
        self.assertEqual(tools.break_ticks("short_grass", None), (0, True))

    def test_efficiency_adds_its_level_squared_plus_one_to_a_matching_tool_only(self):
        self.assertEqual(tools.break_ticks("stone", "minecraft:iron_pickaxe", 0)[0], 8)
        self.assertEqual(tools.break_ticks("stone", "minecraft:iron_pickaxe", 2)[0], 5)  # speed 6 + 5
        self.assertEqual(tools.break_ticks("stone", "minecraft:diamond_pickaxe", 5)[0], 2)  # speed 8 + 26
        self.assertEqual(tools.break_ticks("stone", "minecraft:diamond_shovel", 5), tools.break_ticks("stone", None))

    def test_the_table_covers_survival_blocks_and_leaves_out_unbreakable_ones(self):
        for name in ("stone", "deepslate", "oak_log", "dirt", "sand", "obsidian", "oak_leaves", "web", "glass"):
            self.assertTrue(tools.known(name), name)
        for name in ("bedrock", "barrier", "air", "water", "not_a_block"):
            self.assertFalse(tools.known(name), name)
        self.assertGreater(len(BLOCKS), 1000)


class ChoiceTests(unittest.TestCase):
    def test_only_tools_about_as_fast_as_the_fastest_are_taken(self):
        slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND), tool(2, "stone_pickaxe", maximum=STONE),
                 tool(3, "iron_pickaxe", maximum=IRON)]
        # Deepslate (hardness 3): diamond 12 ticks, iron 15, stone 23; only diamond is within one tick.
        choice = tools.choose("deepslate", slots, held=2)
        self.assertEqual((choice.slot, choice.item), (1, "minecraft:diamond_pickaxe"))
        # Leaves break as fast by hand as with a pickaxe: no tool is spent on them.
        hand = tools.choose("oak_leaves", slots, held=1)
        self.assertEqual((hand.slot, hand.item), (4, None))

    def test_within_one_tick_the_least_durable_tool_wins_then_the_least_left(self):
        slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND), tool(2, "golden_pickaxe", maximum=32),
                 tool(3, "iron_pickaxe", remaining=10, maximum=IRON), tool(4, "iron_pickaxe", maximum=IRON)]
        # Netherrack (0.4) breaks at once with any of them: the golden pickaxe is the cheapest.
        self.assertEqual(tools.choose("netherrack", slots, held=1).slot, 2)
        slots = [tool(1, "iron_pickaxe", maximum=IRON), tool(2, "iron_pickaxe", remaining=10, maximum=IRON)]
        self.assertEqual(tools.choose("stone", slots, held=1).slot, 2)

    def test_efficiency_counts(self):
        slots = [tool(1, "iron_pickaxe", maximum=IRON), tool(2, "diamond_pickaxe", maximum=DIAMOND, efficiency=5)]
        self.assertEqual(tools.choose("obsidian", slots, held=1).slot, 2)

    def test_a_tool_that_makes_the_block_drop_beats_a_faster_one_that_does_not(self):
        slots = [tool(1, "iron_pickaxe", maximum=IRON, efficiency=5), tool(2, "diamond_pickaxe", maximum=DIAMOND)]
        choice = tools.choose("obsidian", slots, held=1)
        self.assertEqual((choice.slot, choice.drops), (2, True))
        nothing = tools.choose("obsidian", [tool(1, "stone_pickaxe", maximum=STONE)], held=1)
        self.assertFalse(nothing.drops)

    def test_ties_keep_the_held_slot_then_the_hotbar(self):
        slots = [tool(3, "dirt"), tool(5, "dirt"), tool(12, "dirt")]
        self.assertTrue(tools.choose("oak_leaves", slots, held=5).held)
        full = [tool(slot, "dirt") for slot in range(1, 10)] + [tool(12, "wooden_shovel", maximum=WOODEN)]
        self.assertEqual(tools.choose("dirt", full, held=1).slot, 12)  # a shovel from the main inventory

    def test_spare_leaves_worn_tools_and_falls_back_to_a_hand(self):
        slots = [tool(1, "diamond_pickaxe", remaining=3, maximum=DIAMOND), tool(2, "stone_pickaxe", maximum=STONE)]
        self.assertEqual(tools.choose("stone", slots, held=1, spare=5).slot, 2)
        worn = [tool(slot, "wooden_pickaxe", remaining=1, maximum=WOODEN) for slot in range(1, 10)]
        with self.assertRaises(LookupError):
            tools.choose("stone", worn, held=1, spare=1)
        self.assertEqual(tools.choose("stone", worn[:8], held=1, spare=1).slot, 9)

    def test_silk_touch_narrows_the_choice_and_never_falls_back_to_a_hand(self):
        slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND),
                 tool(2, "stone_pickaxe", maximum=STONE, silk_touch=1)]
        choice = tools.choose("stone", slots, held=1, enchantment="silk_touch")
        self.assertEqual((choice.slot, choice.silk_touch), (2, 1))
        with self.assertRaises(LookupError):
            tools.choose("stone", [tool(1, "dirt")], held=1, enchantment="silk_touch")

    def test_fortune_takes_the_highest_level_then_the_usual_ranking(self):
        slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND, fortune=1),
                 tool(2, "iron_pickaxe", maximum=IRON, fortune=3),
                 tool(3, "iron_pickaxe", remaining=10, maximum=IRON, fortune=3)]
        choice = tools.choose("stone", slots, held=1, enchantment="fortune")
        self.assertEqual((choice.slot, choice.fortune), (3, 3))

    def test_fortune_ranks_only_items_that_make_the_block_drop(self):
        slots = [tool(1, "diamond_shovel", maximum=DIAMOND, fortune=3),
                 tool(2, "iron_pickaxe", maximum=IRON, fortune=1)]
        choice = tools.choose("diamond_ore", slots, held=1, enchantment="fortune")
        self.assertEqual((choice.slot, choice.drops), (2, True))

    def test_spare_applies_before_an_enchanted_choice(self):
        slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND),
                 tool(2, "iron_pickaxe", remaining=1, maximum=IRON, fortune=3),
                 tool(3, "iron_pickaxe", remaining=2, maximum=IRON, fortune=2)]
        self.assertEqual(tools.choose("stone", slots, held=1, spare=1, enchantment="fortune").slot, 3)
        with self.assertRaises(LookupError):
            tools.choose("stone", slots[:2], held=1, spare=1, enchantment="fortune")

    def test_silk_touch_and_shears_blocks_drop_only_to_those_items(self):
        silk = tool(1, "iron_pickaxe", maximum=IRON, silk_touch=1)
        plain = tool(3, "stone_pickaxe", maximum=STONE)
        for block in ("glass", "red_stained_glass_pane", "ice", "blue_ice", "sculk", "large_amethyst_bud", "tube_coral",
                      "dead_fire_coral_wall_fan", "infested_stone", "chiseled_bookshelf", "bush"):
            choice = tools.choose(block, [silk, plain], held=3)
            self.assertEqual((choice.slot, choice.drops), (1, True), block)
        # Without Silk Touch nothing drops, so the cheapest item, a hand, breaks it.
        self.assertEqual(tools.choose("glass", [plain], held=3), tools.Choice(1, None, 9, False, False))
        for block in ("tinted_glass", "hard_glass", "hard_red_stained_glass_pane", "oak_leaves", "mangrove_roots"):
            self.assertTrue(tools.break_ticks(block, None)[1], block)
        shears = tool(2, "shears", maximum=238)
        axe = tool(4, "golden_axe", maximum=32)
        for block in ("glow_lichen", "vine", "seagrass", "nether_sprouts", "hanging_roots", "short_dry_grass"):
            choice = tools.choose(block, [axe, shears], held=4)
            self.assertEqual((choice.item, choice.drops), ("minecraft:shears", True), block)

    def test_the_special_drop_lists_name_blocks_of_the_table(self):
        for names in (tools.SILK_TOUCH_ONLY, tools.SHEARS_ONLY, tools.SHEARS_OR_SILK_TOUCH):
            for name in names:
                self.assertIn(name, BLOCKS)
                self.assertIsNone(BLOCKS[name][2], name)  # a block with its own tool tier is not listed here

    def test_spare_counts_two_uses_for_a_sword_and_none_for_an_instant_block(self):
        self.assertEqual(tools.wear("bamboo", "minecraft:wooden_sword"), 2)
        self.assertEqual(tools.wear("stone", "minecraft:wooden_pickaxe"), 1)
        self.assertEqual(tools.wear("short_grass", "minecraft:wooden_sword"), 0)
        self.assertEqual(tools.wear("seagrass", "minecraft:shears"), 1)
        for remaining, item in ((1, None), (2, "minecraft:shears")):
            shears = tool(1, "shears", remaining=remaining, maximum=238)
            self.assertEqual(tools.choose("seagrass", [shears], held=1, spare=1).item, item, remaining)
        worn = tool(1, "wooden_sword", remaining=2, maximum=WOODEN)
        self.assertIsNone(tools.choose("bamboo", [worn], held=1, spare=1).item)
        sound = tool(1, "wooden_sword", remaining=3, maximum=WOODEN)
        self.assertEqual(tools.choose("bamboo", [sound], held=1, spare=1).item, "minecraft:wooden_sword")
        full = [tool(slot, "wooden_sword", remaining=5, maximum=WOODEN) for slot in range(1, 10)]
        self.assertEqual(tools.choose("short_grass", full, held=1, spare=5).slot, 1)  # breaking it wears nothing
        with self.assertRaises(LookupError):
            tools.choose("bamboo", full, held=1, spare=5)

    def test_blocks_not_in_the_table_keep_the_held_item(self):
        self.assertIsNone(tools.choose("minecraft:bedrock", [tool(1, "diamond_pickaxe", maximum=DIAMOND)], held=1))
        self.assertIsNone(tools.choose("example:modded_ore", [], held=1))

    def test_one_item_is_chosen_among_its_own_stacks_only(self):
        axe = "minecraft:iron_axe"
        slots = [tool(1, "stone_pickaxe", maximum=STONE), tool(2, "iron_axe", maximum=IRON),
                 tool(15, "iron_axe", remaining=10, maximum=IRON)]
        self.assertEqual(tools.choose("stone", slots, held=1, only=axe).slot, 15)
        self.assertEqual(tools.choose("stone", slots, held=1, spare=10, only=axe).slot, 2)
        self.assertEqual(tools.choose("example:ore", slots, held=1, only=axe).item, axe)
        for spare, only in ((None, "minecraft:iron_shovel"), (IRON, axe)):
            with self.subTest(only=only), self.assertRaises(LookupError):
                tools.choose("stone", slots, held=1, spare=spare, only=only)

    def test_equipment_and_odd_slots_are_not_chosen(self):
        slots = [{"slot": "offhand", "name": "minecraft:diamond_pickaxe", "count": 1}, tool(1, "dirt"),
                 {"slot": "37", "name": "minecraft:diamond_pickaxe", "count": 1}]
        choice = tools.choose("stone", slots, held=1)
        self.assertEqual((choice.slot, choice.item), (1, "minecraft:dirt"))  # a hand, not the offhand pickaxe


class ParseTests(unittest.TestCase):
    def test_hold_best(self):
        self.assertEqual(parse_command(["A", "hold", "best"]).parameters, {"best": True})
        self.assertEqual(parse_command(["A", "hold", "BEST", "spare", "5", "for", "Stone"]).parameters,
                         {"best": True, "spare": 5, "blockType": "minecraft:stone"})
        self.assertEqual(parse_command(["A", "hold", "best", "with", "SILK_TOUCH"]).parameters,
                         {"best": True, "enchantment": "silk_touch"})
        self.assertEqual(parse_command(["A", "hold", "best", "with", "fortune", "spare", "5", "for", "stone"])
                         .parameters,
                         {"best": True, "enchantment": "fortune", "spare": 5, "blockType": "minecraft:stone"})
        for bad in (["for"], ["spare", "0"], ["spare", "x"], ["for", "stone", "for", "dirt"], ["stone"],
                    ["with"], ["with", "unbreaking"], ["with", "silk_touch", "with", "fortune"]):
            with self.subTest(bad=bad), self.assertRaises(CommandSyntaxError):
                parse_command(["A", "hold", "best", *bad])
        with self.assertRaisesRegex(CommandSyntaxError, "hold best or destroy"):
            parse_command(["A", "hold", "stone", "with", "fortune"])

    def test_tool_rides_on_every_destroy_that_breaks(self):
        cases = {
            "": {},
            "1 64 2 up": {"coordinates": [1.0, 64.0, 2.0], "face": 1},
            "oak_log": {"blockType": "minecraft:oak_log"},
            "continuous count 4": {"mode": "continuous", "blockCount": 4},
        }
        for words, expected in cases.items():
            with self.subTest(words=words):
                command = parse_command(["A", "destroy", *words.split(), "tool", "best", "spare", "3"])
                self.assertEqual(command.parameters, {**expected, "toolChoice": "best", "spare": 3})
        within = parse_command(["A", "destroy", "stone", "tool", "best", "within", "6"]).parameters
        self.assertEqual((within["blockType"], within["toolChoice"]), ("minecraft:stone", "best"))
        enchanted = parse_command(
            ["A", "destroy", "continuous", "with", "FORTUNE", "tool", "best", "spare", "3"]).parameters
        self.assertEqual(enchanted, {"mode": "continuous", "toolChoice": "best", "spare": 3,
                                     "enchantment": "fortune"})
        for typed in ("Diamond_Pickaxe", "minecraft:diamond_pickaxe"):
            command = parse_command(["A", "destroy", "stone", "tool", typed])
            self.assertEqual(command.parameters["toolChoice"], "minecraft:diamond_pickaxe")
        for bad in ("stop tool best", "spare 3", "tool", "tool b@d", "tool best tool best",
                    "tool iron_pickaxe with fortune", "with fortune", "tool best with unbreaking",
                    "tool best with silk_touch with fortune"):
            with self.subTest(bad=bad), self.assertRaises(CommandSyntaxError):
                parse_command(["A", "destroy", *bad.split()])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.control = FakeControl()
        self.world = FakeWorld()
        self.service = PlainCommandService(self.control, self.world)
        self.service.execute(["Alice", "spawn"])
        self.control.bots["Alice"]["selectedHotbarSlot"] = 1
        # The worn diamond pickaxe in the main inventory breaks stone as fast and is spent first.
        self.slots = [tool(1, "diamond_pickaxe", maximum=DIAMOND), tool(2, "dirt"),
                      tool(20, "diamond_pickaxe", remaining=100, maximum=DIAMOND)]
        self.world.inventory = lambda name, identity=None: {"name": name, "slots": list(self.slots)}
        self.sight = {"kind": "block", "block": {"x": 1, "y": 64, "z": 2, "face": "up", "type": "minecraft:stone"}}
        self.world.target = lambda identity: self.sight

    def requests(self, *methods):
        return [call for call in self.control.calls if call[0] in methods]

    def test_hold_best_swaps_in_the_cheapest_pickaxe_for_the_block_in_sight(self):
        result = self.service.execute(["Alice", "hold", "best"])
        self.assertTrue(result.accepted, result.message)
        self.assertEqual(self.requests("swap", "hotbar"), [("swap", {"name": "Alice", "a": 20, "b": 1})])
        self.assertIn("moved diamond_pickaxe from slot 20 to hotbar 1", result.message)
        self.assertEqual(result.data["item"], "minecraft:diamond_pickaxe")
        self.assertTrue(result.data["changed"])

    def test_hold_best_for_a_block_type_selects_a_hotbar_slot_or_keeps_the_held_one(self):
        leaves = self.service.execute(["Alice", "hold", "best", "for", "oak_leaves"])
        self.assertEqual(self.requests("swap", "hotbar"), [("hotbar", {"name": "Alice", "slot": 2})])
        self.assertIn("selected dirt in hotbar 2", leaves.message)
        self.control.calls.clear()
        self.control.bots["Alice"]["selectedHotbarSlot"] = 2
        held = self.service.execute(["Alice", "hold", "best", "for", "oak_leaves"])
        self.assertEqual(self.requests("swap", "hotbar"), [])
        self.assertIn("already held", held.message)

    def test_hold_best_keeps_the_item_for_an_unknown_block_and_needs_a_block(self):
        unknown = self.service.execute(["Alice", "hold", "best", "for", "example:ore"])
        self.assertTrue(unknown.accepted)
        self.assertIn("no break data for example:ore", unknown.message)
        self.assertFalse(unknown.data["known"])
        self.sight = {"kind": "none"}
        self.assertFalse(self.service.execute(["Alice", "hold", "best"]).accepted)
        self.assertEqual(self.requests("swap", "hotbar"), [])

    def test_hold_best_with_nothing_left_to_hold_is_an_error(self):
        self.slots = [tool(slot, "wooden_pickaxe", remaining=1, maximum=WOODEN) for slot in range(1, 10)]
        result = self.service.execute(["Alice", "hold", "best", "spare", "2"])
        self.assertFalse(result.accepted)
        self.assertIn("would drop below 2 uses left", result.message)

    def test_hold_best_with_fortune_names_the_enchanted_choice(self):
        self.slots.append(tool(21, "iron_pickaxe", maximum=IRON, fortune=3))
        result = self.service.execute(["Alice", "hold", "best", "for", "stone", "with", "fortune"])
        self.assertTrue(result.accepted, result.message)
        self.assertEqual(self.requests("swap"), [("swap", {"name": "Alice", "a": 21, "b": 1})])
        self.assertIn("hold best for stone with fortune: moved iron_pickaxe (fortune 3) from slot 21 to hotbar 1",
                      result.message)
        self.assertEqual(result.data["enchantment"], "fortune")

    def test_hold_best_with_an_enchantment_and_no_candidate_is_an_error(self):
        result = self.service.execute(["Alice", "hold", "best", "with", "silk_touch"])
        self.assertFalse(result.accepted)
        self.assertIn("nothing with silk_touch to hold", result.message)
        self.assertEqual(self.requests("swap", "hotbar"), [])

    def test_destroy_tool_best_holds_the_tool_before_it_starts_breaking(self):
        self.service.execute(["Alice", "destroy", "1", "64", "2", "tool", "best"])
        methods = [call[0] for call in self.requests("swap", "hotbar", "mine")]
        self.assertEqual(methods, ["swap", "mine"])
        self.control.calls.clear()
        self.service.execute(["Alice", "destroy", "1", "64", "2"])
        self.assertEqual([call[0] for call in self.requests("swap", "hotbar", "mine")], ["mine"])

    def test_a_continuous_loop_picks_again_for_every_new_block_and_forgets_on_stop(self):
        self.service.execute(["Alice", "destroy", "continuous", "tool", "best", "spare", "5"])
        self.control.calls.clear()
        self.service.poll_mining(lambda _: True)
        self.assertEqual([call[0] for call in self.requests("swap", "hotbar", "mine")], ["swap", "mine"])
        self.assertEqual(self.requests("mine")[0][1]["mode"], "continue")
        # The next block is dirt, which a hand breaks as fast: the dirt stack in hotbar 2 is taken.
        self.world.resolve_mining = lambda *args: {"blockPosition": [1, 63, 2], "blockRuntimeId": 7,
                                                   "blockName": "minecraft:dirt", "face": 1}
        self.control.calls.clear()
        self.service.poll_mining(lambda _: True)
        self.assertEqual(self.requests("hotbar"), [("hotbar", {"name": "Alice", "slot": 2})])
        self.service.execute(["Alice", "destroy", "stop"])
        self.assertEqual(self.service._mining_tools, {})

    def test_a_loop_without_tool_never_switches(self):
        self.service.execute(["Alice", "destroy", "continuous"])
        self.service.poll_mining(lambda _: True)
        self.assertEqual(self.requests("swap", "hotbar"), [])

    def test_destroy_single_with_an_enchantment_and_no_candidate_is_refused(self):
        result = self.service.execute(["Alice", "destroy", "1", "64", "2", "tool", "best", "with", "fortune"])
        self.assertFalse(result.accepted)
        self.assertIn("nothing with fortune to hold", result.message)
        self.assertEqual(self.requests("swap", "hotbar", "mine"), [])

    def test_the_typed_entry_keeps_the_enchantment_with_tool_best_only(self):
        from endbot_core.operations import Operation

        with self.assertRaisesRegex(CommandSyntaxError, "hold best or destroy"):
            self.service.execute_operation(
                Operation("destroy", "Alice", {"tool": "iron_pickaxe", "enchantment": "fortune"}))

    def test_a_continuous_loop_passes_the_enchantment_to_every_choice(self):
        self.slots.append(tool(21, "iron_pickaxe", maximum=IRON, fortune=3))
        self.service.execute(["Alice", "destroy", "continuous", "tool", "best", "with", "fortune"])
        self.control.calls.clear()
        self.service.poll_mining(lambda _: True)
        self.assertEqual(self.requests("swap"), [("swap", {"name": "Alice", "a": 21, "b": 1})])
        self.assertEqual(self.requests("mine")[0][1]["mode"], "continue")

    def test_a_continuous_loop_with_no_enchanted_candidate_ends_with_a_message(self):
        self.service.execute(["Alice", "destroy", "continuous", "tool", "best", "with", "fortune"])
        notices = self.service.poll_mining(lambda _: True)
        self.assertEqual(len(notices), 1)
        _, level, text = notices[0]
        self.assertEqual(level, "warning")
        self.assertEqual(text, "Endbot: Alice: destroy continuous stopped: nothing with fortune to hold")
        self.assertEqual(self.service._mining_tools, {})

    def test_destroy_with_one_item_holds_it_or_is_refused(self):
        self.service.execute(["Alice", "destroy", "1", "64", "2", "tool", "dirt"])
        self.assertEqual([call[0] for call in self.requests("hotbar", "mine")], ["hotbar", "mine"])
        for words, text in ((("iron_axe",), "No iron_axe in the inventory"),
                            (("diamond_pickaxe", "spare", "9000"), "Every diamond_pickaxe would drop below 9000")):
            self.control.calls.clear()
            result = self.service.execute(["Alice", "destroy", "1", "64", "2", "tool", *words])
            self.assertFalse(result.accepted)
            self.assertIn(text, result.message)
            self.assertEqual(self.requests("swap", "hotbar", "mine"), [])

    def test_a_loop_with_one_item_ends_when_it_is_gone(self):
        self.service.execute(["Alice", "destroy", "continuous", "tool", "dirt"])
        self.service.poll_mining(lambda _: True)
        self.assertEqual(self.requests("hotbar"), [("hotbar", {"name": "Alice", "slot": 2})])
        self.slots = self.slots[:1]
        self.service.poll_mining(lambda _: True)
        self.assertEqual(self.service._mining_tools, {})


class ErrorTypeTests(unittest.TestCase):
    def test_a_missing_hold_is_a_localized_error(self):
        service = PlainCommandService(FakeControl(), None)
        with self.assertRaises(ValueError):
            service._hold_best(None, "Alice", "id", 1, "stone")
        world = FakeWorld()
        world.inventory = lambda name, identity=None: {"slots": []}
        with self.assertRaises(LocalizedError):
            PlainCommandService(FakeControl(), world)._hold_best(None, "Alice", "id", None, "stone")


if __name__ == "__main__":
    unittest.main()
