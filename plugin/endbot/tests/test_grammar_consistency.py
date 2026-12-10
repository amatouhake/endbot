"""One grammar for the same thing in every command (#306 E).

Both spellings parse, and every form that parsed before keeps its meaning.
"""

import re
import tempfile
import unittest
from pathlib import Path

from endbot_core import forms
from endbot_core.commands import BLOCK_FACES, MINING_REASONS, CommandSyntaxError, parse_command
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.operations import OPERATIONS, Operation, parse_operation
from endbot_core.principal import Principal
from plain_service import PlainCommandService
from test_command_service import FakeControl, FakeWorld
from test_groups import GroupControl

ROOT = Path(__file__).resolve().parents[3]

REL = "relative"
# What these lines parsed to before any of this (at 193c4f0), generated from the parser then. They must not change.
# One of them means something else now, by owner decision (#306 Q-E1a): `tp ... facing me`. It parses to the same
# command, but the world reads `me` after `facing` as whoever sent it, as in `tp me`, where it used to look for a
# player called me. That is the only old form whose meaning changed.
OLD_FORMS = (
    ("spawn", "spawn", {}),
    ("spawn at 1 2 3", "spawn", {"coordinates": [1.0, 2.0, 3.0]}),
    ("spawn at ~ ~1 ~", "spawn", {"coordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]}),
    ("spawn at ~~1~", "spawn", {"coordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]}),
    ("spawn at 1 2 3 facing 90 0", "spawn", {"coordinates": [1.0, 2.0, 3.0], "rotation": [90.0, 0.0]}),
    ("spawn at 1 2 3 facing 1e2 0", "spawn", {"coordinates": [1.0, 2.0, 3.0], "rotation": [100.0, 0.0]}),
    ("spawn at 1 2 3 in nether", "spawn", {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether"}),
    ("spawn at 1 2 3 facing 90 0 in nether", "spawn",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether", "rotation": [90.0, 0.0]}),
    ("spawn at 1 2 3 in nether facing 90 0", "spawn",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether", "rotation": [90.0, 0.0]}),
    ("spawn at 1 2 3 FACING 90 0 IN Nether", "spawn",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "Nether", "rotation": [90.0, 0.0]}),
    # Odd but accepted: a repeated clause replaces the earlier one, and a clause word can be a dimension.
    ("spawn at 1 2 3 facing 1 2 facing 3 4", "spawn", {"coordinates": [1.0, 2.0, 3.0], "rotation": [3.0, 4.0]}),
    ("spawn at 1 2 3 in a in b", "spawn", {"coordinates": [1.0, 2.0, 3.0], "dimension": "b"}),
    ("spawn at 1 2 3 in in", "spawn", {"coordinates": [1.0, 2.0, 3.0], "dimension": "in"}),
    ("spawn at 1 2 3 in facing", "spawn", {"coordinates": [1.0, 2.0, 3.0], "dimension": "facing"}),
    ("spawn at 1 2 3 in facing facing 1 2", "spawn",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "facing", "rotation": [1.0, 2.0]}),
    ("tp Steve", "teleport", {"target": "Steve"}),
    ("tp me", "teleport", {"target": "me"}),
    ("tp facing", "teleport", {"target": "facing"}),
    ("tp 1 2 3", "teleport", {"coordinates": [1.0, 2.0, 3.0]}),
    ("tp ~ ~ ~", "teleport", {"coordinates": [(REL, 0.0), (REL, 0.0), (REL, 0.0)]}),
    ("tp ~~~", "teleport", {"coordinates": [(REL, 0.0), (REL, 0.0), (REL, 0.0)]}),
    ("tp 1 2 3 90 0", "teleport", {"coordinates": [1.0, 2.0, 3.0], "rotation": [90.0, 0.0]}),
    ("tp 1 2 3 facing Steve", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "Steve"}),
    ("tp 1 2 3 FACING Steve", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "Steve"}),
    ("tp 1 2 3 facing 4 5 6", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingCoordinates": [4.0, 5.0, 6.0]}),
    ("tp 1 2 3 facing ~ ~1 ~", "teleport",
     {"coordinates": [1.0, 2.0, 3.0], "facingCoordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]}),
    # A player may be called in or facing.
    ("tp 1 2 3 facing in", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "in"}),
    ("tp 1 2 3 facing facing", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "facing"}),
    # The approved change of meaning (see above): the same command, and `me` is now the sender.
    ("tp 1 2 3 facing me", "teleport", {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "me"}),
    ("tp in nether 1 2 3", "teleport", {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether"}),
    ("tp IN nether 1 2 3", "teleport", {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether"}),
    ("tp in in 1 2 3", "teleport", {"coordinates": [1.0, 2.0, 3.0], "dimension": "in"}),
    ("tp in nether 1 2 3 90 0", "teleport",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether", "rotation": [90.0, 0.0]}),
    ("tp in nether 1 2 3 facing Steve", "teleport",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether", "facingTarget": "Steve"}),
    ("tp in nether 1 2 3 facing 4 5 6", "teleport",
     {"coordinates": [1.0, 2.0, 3.0], "dimension": "nether", "facingCoordinates": [4.0, 5.0, 6.0]}),
    ("look 90 0", "look", {"pitch": 0.0, "yaw": 90.0}),
    ("look at 1 2 3", "look", {"targetCoordinates": [1.0, 2.0, 3.0]}),
    ("look AT 1 2 3", "look", {"targetCoordinates": [1.0, 2.0, 3.0]}),
    ("look at ~ ~ ~", "look", {"targetCoordinates": [(REL, 0.0), (REL, 0.0), (REL, 0.0)]}),
    ("look at ~~~", "look", {"targetCoordinates": [(REL, 0.0), (REL, 0.0), (REL, 0.0)]}),
    ("entities", "entities", {}),
    ("entity", "entity", {}),
    ("entity @12", "entity", {"entity": "id", "runtimeId": "12"}),
    ("entity @cow", "entity", {"entity": "type", "type": "minecraft:cow"}),
    ("entity @nearest", "entity", {"entity": "nearest"}),
    ("interact", "interact", {"crosshair": True}),
    ("interact 1 2 3", "interact", {"coordinates": [1.0, 2.0, 3.0]}),
    ("interact 1 2 3 up", "interact", {"coordinates": [1.0, 2.0, 3.0], "face": 1, "faceName": "up"}),
    ("interact 1 2 3 UP", "interact", {"coordinates": [1.0, 2.0, 3.0], "face": 1, "faceName": "up"}),
    ("interact 1 2 3 up continuous", "interact",
     {"coordinates": [1.0, 2.0, 3.0], "face": 1, "faceName": "up", "mode": "continuous"}),
    ("interact 1 2 3 interval 10", "interact",
     {"coordinates": [1.0, 2.0, 3.0], "intervalTicks": 10, "mode": "interval"}),
    ("interact chest", "interact", {"blockType": "minecraft:chest"}),
    ("interact @cow", "interact", {"entity": "type", "type": "minecraft:cow"}),
    ("destroy", "destroy", {}),
    ("destroy 1 2 3", "destroy", {"coordinates": [1.0, 2.0, 3.0]}),
    ("destroy 1 2 3 up", "destroy", {"coordinates": [1.0, 2.0, 3.0], "face": 1}),
    ("destroy 1 2 3 UP", "destroy", {"coordinates": [1.0, 2.0, 3.0], "face": 1}),
    ("destroy stone", "destroy", {"blockType": "minecraft:stone"}),
    ("destroy Stone", "destroy", {"blockType": "minecraft:stone"}),
)

# What Operation.argv wrote before (at 193c4f0), after the target and the operation. Writers must not change.
OLD_ARGV = (
    ("spawn", {}, []),
    ("spawn", {"x": 1, "y": 2, "z": 3}, ["at", "1", "2", "3"]),
    ("spawn", {"x": "~", "y": "~1", "z": "~"}, ["at", "~", "~1", "~"]),
    ("spawn", {"x": 1, "y": 2, "z": 3, "yaw": 90, "pitch": 0}, ["at", "1", "2", "3", "facing", "90", "0"]),
    ("spawn", {"x": 1, "y": 2, "z": 3, "dimension": "nether"}, ["at", "1", "2", "3", "in", "nether"]),
    ("spawn", {"x": 1, "y": 2, "z": 3, "yaw": 90.5, "pitch": -10, "dimension": "nether"},
     ["at", "1", "2", "3", "facing", "90.5", "-10", "in", "nether"]),
    ("tp", {"target": "Steve"}, ["Steve"]),
    ("tp", {"target": "Mr Steve"}, ["'Mr Steve'"]),
    ("tp", {"x": 1, "y": 2, "z": 3}, ["1", "2", "3"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "yaw": 90, "pitch": 0}, ["1", "2", "3", "90", "0"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "dimension": "nether"}, ["in", "nether", "1", "2", "3"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "yaw": 90, "pitch": 0, "dimension": "nether"},
     ["in", "nether", "1", "2", "3", "90", "0"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "facing": "Steve"}, ["1", "2", "3", "facing", "Steve"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "facing": "Steve", "dimension": "nether"},
     ["in", "nether", "1", "2", "3", "facing", "Steve"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "facingX": 4, "facingY": "~1", "facingZ": 6},
     ["1", "2", "3", "facing", "4", "~1", "6"]),
    ("tp", {"x": 1, "y": 2, "z": 3, "facingX": 4, "facingY": 5, "facingZ": 6, "dimension": "end"},
     ["in", "end", "1", "2", "3", "facing", "4", "5", "6"]),
    ("look", {"yaw": 90, "pitch": 0}, ["90", "0"]),
    ("look", {"x": 1, "y": 2, "z": 3}, ["at", "1", "2", "3"]),
    ("entities", {}, []),
    ("entity", {}, []),
    ("entity", {"target": "@cow"}, ["@cow"]),
    ("interact", {}, []),
    ("interact", {"mode": "continuous"}, ["continuous"]),
    ("interact", {"x": 1, "y": 2, "z": 3}, ["1", "2", "3"]),
    ("interact", {"x": 1, "y": 2, "z": 3, "face": "up"}, ["1", "2", "3", "up"]),
    ("interact", {"x": 1, "y": 2, "z": 3, "face": "up", "interval": 10}, ["1", "2", "3", "up", "interval", "10"]),
    ("interact", {"x": 1, "y": 2, "z": 3, "face": "up", "mode": "continuous", "ticks": 40, "count": 3},
     ["1", "2", "3", "up", "continuous", "for", "40", "count", "3"]),
    ("interact", {"x": 1, "y": 2, "z": 3, "mode": "continuous", "count": 4},
     ["1", "2", "3", "continuous", "count", "4"]),
    ("interact", {"x": "~", "y": "~-1", "z": "~", "face": "down", "mode": "stop"}, ["~", "~-1", "~", "down", "stop"]),
    ("interact", {"target": "chest", "interval": 20, "area": "within 5"}, ["chest", "interval", "20", "within", "5"]),
    ("interact", {"target": "@cow", "mode": "continuous"}, ["@cow", "continuous"]),
    ("destroy", {}, []),
    ("destroy", {"mode": "continuous", "ticks": 40, "count": 2, "area": "within 5"},
     ["continuous", "for", "40", "count", "2", "within", "5"]),
    ("destroy", {"x": 1, "y": 2, "z": 3}, ["1", "2", "3"]),
    ("destroy", {"x": 1, "y": 2, "z": 3, "face": "up"}, ["1", "2", "3", "up"]),
    ("destroy", {"x": "~", "y": "~-1", "z": "~", "face": "down"}, ["~", "~-1", "~", "down"]),
    ("destroy", {"type": "oak_log", "mode": "continuous", "count": 5}, ["oak_log", "continuous", "count", "5"]),
    ("drop", {}, []),
    ("drop", {"selector": "all"}, ["all"]),
    ("drop", {"selector": 5}, ["5"]),
    ("drop", {"selector": "stone", "count": 5}, ["stone", "5"]),
    ("hold", {"item": "stone"}, ["stone"]),
)


def parsed(*tokens):
    command = parse_command(["Alice", *tokens])
    return command.operation, command.parameters


def parameters(*tokens):
    return parse_command(["Alice", *tokens]).parameters


def round_trips(test, operation):
    """The registry writes the operation, reads it back, and the command parser accepts what was written."""
    argv = operation.argv()
    test.assertEqual(parse_operation(argv), operation)
    return parse_command(argv)


class OldFormTests(unittest.TestCase):
    def test_every_form_that_parsed_before_parses_to_the_same_command(self):
        for typed, operation, expected in OLD_FORMS:
            with self.subTest(typed=typed):
                self.assertEqual(parsed(*typed.split()), (operation, expected))

    def test_the_registry_writes_what_it_wrote_before_and_reads_it_back(self):
        for name, params, tail in OLD_ARGV:
            with self.subTest(operation=name, params=params):
                operation = Operation(name, "Alice", params)
                self.assertEqual(operation.argv(), ["Alice", name, *tail])
                round_trips(self, operation)


class DimensionTests(unittest.TestCase):
    """`in <dimension>` may lead or follow in both spawn and tp (E1b)."""

    def test_tp_takes_the_dimension_after_the_destination_as_spawn_does(self):
        leading = parameters("tp", "in", "nether", "1", "2", "3")
        self.assertEqual(parameters("tp", "1", "2", "3", "in", "nether"), leading)
        self.assertEqual(parameters("tp", "1", "2", "3", "IN", "nether"), leading)
        for tail in (["90", "0"], ["facing", "Steve"], ["facing", "4", "5", "6"]):
            with self.subTest(tail=tail):
                self.assertEqual(parameters("tp", "1", "2", "3", *tail, "in", "nether"),
                                 parameters("tp", "in", "nether", "1", "2", "3", *tail))
        self.assertEqual(parameters("tp", "~~~", "in", "end"), parameters("tp", "in", "end", "~", "~", "~"))

    def test_spawn_takes_the_dimension_before_at_as_tp_does(self):
        self.assertEqual(parameters("spawn", "in", "nether", "at", "1", "2", "3"),
                         parameters("spawn", "at", "1", "2", "3", "in", "nether"))
        self.assertEqual(parameters("spawn", "IN", "nether", "AT", "1", "2", "3", "facing", "90", "0"),
                         parameters("spawn", "at", "1", "2", "3", "facing", "90", "0", "in", "nether"))

    def test_a_player_called_in_is_still_a_player(self):
        self.assertEqual(parameters("tp", "1", "2", "3", "facing", "in"),
                         {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "in"})
        self.assertEqual(parameters("tp", "1", "2", "3", "facing", "in", "in", "nether"),
                         {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "in", "dimension": "nether"})

    def test_the_dimension_is_given_once_and_only_with_coordinates(self):
        for typed in (
            ["tp", "in", "nether", "1", "2", "3", "in", "end"],
            ["spawn", "in", "nether", "at", "1", "2", "3", "in", "end"],
            ["tp", "Steve", "in", "nether"], ["tp", "in", "nether", "Steve"], ["tp", "1", "2", "3", "in"],
            ["spawn", "in", "nether"], ["spawn", "in", "nether", "1", "2", "3"],
            ["tp", "in", "nether", "in", "2", "3"],
        ):
            with self.subTest(typed=typed), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", *typed])

    def test_the_registry_still_writes_tp_with_a_leading_dimension_and_spawn_with_a_trailing_one(self):
        self.assertEqual(Operation("tp", "Alice", {"x": 1, "y": 2, "z": 3, "dimension": "nether"}).argv(),
                         ["Alice", "tp", "in", "nether", "1", "2", "3"])
        self.assertEqual(Operation("spawn", "Alice", {"x": 1, "y": 2, "z": 3, "dimension": "nether"}).argv(),
                         ["Alice", "spawn", "at", "1", "2", "3", "in", "nether"])


class CaseTests(unittest.TestCase):
    """drop and hold fold case, as block types, entity types, faces and clause words do (E3)."""

    def test_drop_keywords_slots_and_items_fold_case(self):
        for typed, expected in (
            (["Stack"], {"stack": True}),
            (["STACK"], {"stack": True}),
            (["ALL"], {"selector": "all"}),
            (["Offhand"], {"selector": "offhand"}),
            (["HEAD"], {"selector": "head"}),
            (["Stone"], {"selector": "minecraft:stone"}),
            (["Minecraft:Stone"], {"selector": "minecraft:stone"}),
            (["Stone", "5"], {"selector": "minecraft:stone", "count": 5}),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(parameters("drop", *typed), expected)

    def test_hold_items_fold_case(self):
        self.assertEqual(parameters("hold", "Stone"), {"item": "stone"})
        self.assertEqual(parameters("hold", "STONE"), {"item": "stone"})
        self.assertEqual(parameters("hold", "Minecraft:Diamond_Pickaxe"), {"item": "minecraft:diamond_pickaxe"})

    def test_lower_case_drop_and_hold_keep_their_meaning(self):
        for typed, expected in (
            (["drop"], {"stack": False}),
            (["drop", "stack"], {"stack": True}),
            (["drop", "all"], {"selector": "all"}),
            (["drop", "5"], {"selector": "5"}),
            (["drop", "36"], {"selector": "36"}),
            (["drop", "offhand"], {"selector": "offhand"}),
            (["drop", "head"], {"selector": "head"}),
            (["drop", "stone"], {"selector": "minecraft:stone"}),
            (["drop", "minecraft:stone"], {"selector": "minecraft:stone"}),
            (["drop", "stone", "5"], {"selector": "minecraft:stone", "count": 5}),
            (["hold", "stone"], {"item": "stone"}),
            (["hold", "minecraft:stone"], {"item": "minecraft:stone"}),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(parameters(*typed), expected)

    def test_what_drop_and_hold_refused_is_still_refused(self):
        for typed in (
            ["drop", "37"], ["drop", "0"], ["drop", "Stack", "5"], ["drop", "ALL", "5"], ["drop", "5", "5"],
            ["drop", "stone", "0"], ["drop", "a", "b", "c"], ["hold"], ["hold", "a", "b"], ["hold", "st@ne"],
        ):
            with self.subTest(typed=typed), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", *typed])

    def test_the_hold_and_drop_forms_fold_case_too(self):
        self.assertEqual(forms.modal_commands(forms.hold_modal("Alice"), '["Diamond_Pickaxe"]'),
                         (("Alice", "hold", "diamond_pickaxe"),))
        item = next(button.action.screen for button in forms.drop_screen("Alice").items
                    if button.text == "An item...")
        self.assertEqual(forms.modal_commands(item, '["Stone", "5"]'), (("Alice", "drop", "stone", "5"),))
        # A reserved word stays an item in this form, however it is typed.
        self.assertEqual(forms.modal_commands(item, '["ALL", ""]'), (("Alice", "drop", "minecraft:all"),))
        self.assertEqual(forms.modal_commands(item, '["Head", ""]'), (("Alice", "drop", "minecraft:head"),))


class FacingTests(unittest.TestCase):
    """`facing` takes angles, a player or a point in both spawn and tp (E1a)."""

    PLACES = (("spawn", "at"), ("tp",))

    def test_facing_takes_one_two_or_three_tokens_in_both_commands(self):
        for place in self.PLACES:
            for aim, expected in (
                (["Steve"], {"facingTarget": "Steve"}),
                (["90", "0"], {"rotation": [90.0, 0.0]}),
                (["4", "5", "6"], {"facingCoordinates": [4.0, 5.0, 6.0]}),
                (["~", "~1", "~"], {"facingCoordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]}),
                (["~~1~"], {"facingCoordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]}),
                # One token is always a player, whatever it looks like.
                (["90"], {"facingTarget": "90"}),
                (["in"], {"facingTarget": "in"}),
                # `me` is kept as typed, as `tp me` keeps it: the world reads it as whoever sent the command.
                (["me"], {"facingTarget": "me"}),
                (["ME"], {"facingTarget": "ME"}),
            ):
                with self.subTest(place=place, aim=aim):
                    self.assertEqual(parameters(*place, "1", "2", "3", "facing", *aim),
                                     {"coordinates": [1.0, 2.0, 3.0], **expected})
                    self.assertEqual(parameters(*place, "1", "2", "3", "FACING", *aim, "in", "nether"),
                                     {"coordinates": [1.0, 2.0, 3.0], **expected, "dimension": "nether"})
                    self.assertEqual(parameters(*place, "1", "2", "3", "in", "nether", "facing", *aim),
                                     {"coordinates": [1.0, 2.0, 3.0], **expected, "dimension": "nether"})

    def test_tp_facing_angles_is_its_bare_pair(self):
        self.assertEqual(parameters("tp", "1", "2", "3", "facing", "90", "0"),
                         parameters("tp", "1", "2", "3", "90", "0"))
        self.assertEqual(parameters("tp", "in", "end", "1", "2", "3", "facing", "90", "0"),
                         parameters("tp", "in", "end", "1", "2", "3", "90", "0"))

    def test_facing_refuses_what_it_cannot_read(self):
        for place in self.PLACES:
            for aim in ([], ["a", "b"], ["1", "2", "3", "4"], ["a", "b", "c"], ["Steve", "in"], ["90", "0", "in"]):
                with self.subTest(place=place, aim=aim), self.assertRaises(CommandSyntaxError):
                    parse_command(["Alice", *place, "1", "2", "3", "facing", *aim])
        # tp says where it looks once: the bare pair and a facing clause exclude each other, and no clause repeats.
        for tail in (["90", "0", "facing", "Steve"], ["90"], ["90", "0", "5"], ["facing", "Steve", "facing", "Bob"],
                     ["in", "nether", "in", "end"]):
            with self.subTest(tail=tail), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", "tp", "1", "2", "3", *tail])

    def test_the_registry_gives_spawn_the_facing_options_tp_has(self):
        place = {"x": 1, "y": 2, "z": 3}
        for options, tail, expected in (
            ({"facing": "Steve"}, ["facing", "Steve"], {"facingTarget": "Steve"}),
            ({"facing": "Mr Steve"}, ["facing", "'Mr Steve'"], {"facingTarget": "Mr Steve"}),
            ({"facing": "90"}, ["facing", "90"], {"facingTarget": "90"}),
            ({"facing": "Steve", "dimension": "nether"}, ["facing", "Steve", "in", "nether"],
             {"facingTarget": "Steve", "dimension": "nether"}),
            ({"facingX": 4, "facingY": "~1", "facingZ": 6}, ["facing", "4", "~1", "6"],
             {"facingCoordinates": [4.0, (REL, 1.0), 6.0]}),
            ({"facingX": 4, "facingY": 5, "facingZ": 6, "dimension": "end"}, ["facing", "4", "5", "6", "in", "end"],
             {"facingCoordinates": [4.0, 5.0, 6.0], "dimension": "end"}),
        ):
            with self.subTest(options=options):
                operation = Operation("spawn", "Alice", {**place, **options})
                self.assertEqual(operation.argv(), ["Alice", "spawn", "at", "1", "2", "3", *tail])
                self.assertEqual(round_trips(self, operation).parameters,
                                 {"coordinates": [1.0, 2.0, 3.0], **expected})
                # tp takes the same options and reads them the same way.
                self.assertEqual(round_trips(self, Operation("tp", "Alice", {**place, **options})).parameters,
                                 {"coordinates": [1.0, 2.0, 3.0], **expected})

    def test_spawn_hands_the_facing_clause_to_the_world_as_tp_does(self):
        world = FakeWorld()
        service = PlainCommandService(FakeControl(), world)
        result = service.execute(["Alice", "spawn", "at", "1", "2", "3", "facing", "Steve", "in", "nether"])
        self.assertTrue(result.accepted, result.messages)
        self.assertEqual(world.placements[-1][1], {"coordinates": [1.0, 2.0, 3.0], "facingTarget": "Steve",
                                                   "dimension": "nether", "resolved": True})

    def test_half_a_pair_of_options_is_refused_before_it_can_read_as_a_player(self):
        # `spawn at 1 2 3 facing 90` is now the player called 90; a lone yaw must not be written as that.
        for name in ("spawn", "tp"):
            for options in ({"yaw": 90}, {"pitch": 0}, {"facingX": 1}, {"facingX": 1, "facingZ": 3}):
                with self.subTest(operation=name, options=options), self.assertRaises(ValueError):
                    Operation(name, "Alice", {"x": 1, "y": 2, "z": 3, **options}).argv()


class SpawnAtPlayerTests(unittest.TestCase):
    """`spawn at <player>` places a Bot at a player, as `tp <player>` sends it there (E1c)."""

    def test_one_word_after_at_is_a_player(self):
        for word in ("Steve", "me", "ME", "5"):
            with self.subTest(word=word):
                self.assertEqual(parameters("spawn", "at", word), {"target": word})
                self.assertEqual(parameters("spawn", "AT", word), parameters("tp", word))
        self.assertEqual(parameters("spawn", "at", "in"), {"target": "in"})
        # Coordinates written as one word are still coordinates.
        self.assertEqual(parameters("spawn", "at", "~~1~"), {"coordinates": [(REL, 0.0), (REL, 1.0), (REL, 0.0)]})

    def test_a_player_takes_no_clause_as_in_tp(self):
        for tail in (["Steve", "Bob"], ["Steve", "in", "nether"], ["Steve", "facing", "Bob"], []):
            with self.subTest(tail=tail), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", "spawn", "at", *tail])
        with self.assertRaises(CommandSyntaxError):
            parse_command(["Alice", "spawn", "in", "nether", "at", "Steve"])
        with self.assertRaises(CommandSyntaxError):
            parse_command(["Alice", "spawn", "Steve"])

    def test_the_registry_has_the_shape_and_old_spawns_write_what_they_wrote(self):
        for target, word in (("Steve", "Steve"), ("me", "me"), ("Mr Steve", "'Mr Steve'")):
            with self.subTest(target=target):
                operation = Operation("spawn", "Alice", {"target": target})
                self.assertEqual(operation.argv(), ["Alice", "spawn", "at", word])
                self.assertEqual(round_trips(self, operation).parameters, {"target": target})
        self.assertEqual(Operation("spawn", "Alice", {}).argv(), ["Alice", "spawn"])
        self.assertEqual(Operation("spawn", "Alice", {"x": 1, "y": 2, "z": 3}).argv(),
                         ["Alice", "spawn", "at", "1", "2", "3"])
        with self.assertRaises(ValueError):
            Operation("spawn", "Alice", {"target": "Steve", "dimension": "nether"}).argv()

    def test_the_service_hands_the_player_to_the_world(self):
        world = FakeWorld()
        service = PlainCommandService(FakeControl(), world)
        result = service.execute(["Alice", "spawn", "at", "Steve"], object())
        self.assertTrue(result.accepted, result.messages)
        self.assertEqual(world.placements[-1][1], {"target": "Steve", "resolved": True})

    def test_the_form_offers_players_and_opens_on_coordinates(self):
        modal = forms.spawn_at_modal("Alice", "en", ("Steve", "Some Name"))
        picker, _place, _dimension = modal.controls
        self.assertEqual(picker.options, ("Steve", "Some Name", forms.TELEPORT_COORDINATES))
        self.assertEqual(picker.default_index, 2)
        self.assertEqual(forms.modal_commands(modal, '[2, "1 64 ~2", 0]'),
                         (("Alice", "spawn", "at", "1", "64", "~2"),))
        self.assertEqual(forms.modal_commands(modal, '[1, "~ ~ ~", 0]'), (("Alice", "spawn", "at", "'Some Name'"),))
        self.assertEqual(parameters("spawn", "at", "'Some Name'"), {"target": "Some Name"})
        # Without players to pick from (a group's form) it asks for the place and its dimension only.
        alone = forms.spawn_at_modal("#miners", "en")
        self.assertEqual(len(alone.controls), 2)
        self.assertEqual(forms.modal_commands(alone, '["1 64 2", 0]'), (("#miners", "spawn", "at", "1", "64", "2"),))


COW = {"runtimeId": "7", "type": "minecraft:cow", "distance": 3.2}


class SeenWorld(FakeWorld):
    """A world that knows where entity 7 stands."""

    def describe_entities(self, identity_id, runtime_ids):
        return {key: {"position": {"x": 4.0, "y": 64.0, "z": -2.0}} for key in runtime_ids if key == "7"}


def seeing(control_class):
    class Seeing(control_class):
        """A runtime that sees one cow, and nothing of another type."""

        def request(self, operation, **parameters):
            if operation != "entities":
                return super().request(operation, **parameters)
            self.calls.append((operation, parameters))
            found = parameters.get("type", COW["type"]) == COW["type"] and parameters.get("runtimeId", "7") == "7"
            return {**self.bots[parameters["name"]], "entities": [dict(COW)] if found else []}

    return Seeing()


class LookAtTests(unittest.TestCase):
    """`look at <player>` and `look at @<entity>` turn once toward who is named (E1d)."""

    def setUp(self):
        self.control, self.world = seeing(FakeControl), SeenWorld()
        self.service = PlainCommandService(self.control, self.world)
        self.service.execute(["Alice", "spawn"], object())
        self.identity = self.control.bots["Alice"]["identityId"]
        self.world.rotation = {"yaw": 90.0, "pitch": -10.0}
        self.control.calls.clear()

    def test_one_word_after_at_is_a_player_or_an_entity(self):
        for word, expected in (
            ("Steve", {"targetPlayer": "Steve"}),
            ("me", {"targetPlayer": "me"}),
            ("0", {"targetPlayer": "0"}),
            ("@cow", {"entity": "type", "type": "minecraft:cow"}),
            ("@Minecraft:Cow", {"entity": "type", "type": "minecraft:cow"}),
            ("@nearest", {"entity": "nearest"}),
            ("@12", {"entity": "id", "runtimeId": "12"}),
        ):
            with self.subTest(word=word):
                self.assertEqual(parameters("look", "at", word), expected)
                self.assertEqual(parameters("look", "AT", word), expected)
        self.assertEqual(parameters("look", "at", "@cow"), parameters("entity", "@cow"))

    def test_the_old_looks_keep_their_meaning_and_the_rest_is_refused(self):
        self.assertEqual(parameters("look", "90", "0"), {"yaw": 90.0, "pitch": 0.0})
        self.assertEqual(parameters("look", "at", "1", "2", "3"), {"targetCoordinates": [1.0, 2.0, 3.0]})
        for tail in (["at"], ["at", "@"], ["at", "@bad!type"], ["at", "Steve", "Bob"], ["at", "@cow", "@pig"],
                     ["Steve"], ["@cow"], ["at", "1", "2"]):
            with self.subTest(tail=tail), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", "look", *tail])

    def test_the_registry_has_the_shape_and_old_looks_write_what_they_wrote(self):
        for target, word, expected in (
            ("Steve", "Steve", {"targetPlayer": "Steve"}),
            ("Mr Steve", "'Mr Steve'", {"targetPlayer": "Mr Steve"}),
            ("@cow", "@cow", {"entity": "type", "type": "minecraft:cow"}),
            ("@nearest", "@nearest", {"entity": "nearest"}),
            ("@12", "@12", {"entity": "id", "runtimeId": "12"}),
        ):
            with self.subTest(target=target):
                operation = Operation("look", "Alice", {"target": target})
                self.assertEqual(operation.argv(), ["Alice", "look", "at", word])
                self.assertEqual(round_trips(self, operation).parameters, expected)
        self.assertEqual(Operation("look", "Alice", {"yaw": 90, "pitch": 0}).argv(), ["Alice", "look", "90", "0"])
        self.assertEqual(Operation("look", "Alice", {"x": 1, "y": 2, "z": 3}).argv(),
                         ["Alice", "look", "at", "1", "2", "3"])

    def test_a_player_is_handed_to_the_world_and_the_bot_turns_once(self):
        result = self.service.execute(["Alice", "look", "at", "Steve"], object())
        self.assertTrue(result.accepted, result.messages)
        self.assertEqual(self.world.look_targets, [(self.identity, {"player": "Steve"})])
        # A named player needs nobody else: the sender is not sent along.
        self.assertEqual(self.world.look_senders, [()])
        self.assertEqual([call[0] for call in self.control.calls], ["status", "look"])
        self.assertEqual(self.control.calls[-1], ("look", {"name": "Alice", "yaw": 90.0, "pitch": -10.0}))
        self.assertIn("look set to yaw=90.0 pitch=-10.0", result.message)

    def test_look_at_me_goes_to_the_world_with_who_asked(self):
        """`me` is whoever sent the command, as in `tp me` (#306 Q-E1a); the world turns it into a player."""
        sender = object()
        for word in ("me", "ME"):
            with self.subTest(word=word):
                self.world.look_targets.clear()
                self.world.look_senders.clear()
                result = self.service.execute(["Alice", "look", "at", word], sender)
                self.assertTrue(result.accepted, result.messages)
                self.assertEqual(self.world.look_targets, [(self.identity, {"player": word})])
                self.assertEqual(self.world.look_senders, [(sender,)])
        # No other look carries the sender, so none of them starts to depend on who asked.
        for tail in (["at", "1", "64", "2"], ["at", "@cow"], ["at", "men"], ["90", "-10"]):
            with self.subTest(tail=tail):
                self.world.look_senders.clear()
                self.assertTrue(self.service.execute(["Alice", "look", *tail], sender).accepted)
                self.assertEqual([given for given in self.world.look_senders if given], [])

    def test_an_entity_is_found_as_entity_finds_it_and_aimed_half_a_block_up(self):
        for word, selector in (("@cow", {"type": "minecraft:cow"}), ("@nearest", {}), ("@7", {"runtimeId": "7"})):
            with self.subTest(word=word):
                self.control.calls.clear()
                self.world.look_targets.clear()
                result = self.service.execute(["Alice", "look", "at", word], object())
                self.assertTrue(result.accepted, result.messages)
                self.assertEqual(self.control.calls[:2], [("status", {"name": "Alice"}),
                                                          ("entities", {"name": "Alice", **selector})])
                self.assertEqual(self.world.look_targets, [(self.identity, [4.0, 64.5, -2.0])])
                self.assertEqual(self.control.calls[-1][0], "look")

    def test_no_such_entity_fails_as_entity_does_and_sends_no_look(self):
        for word in ("@pig", "@99"):
            with self.subTest(word=word):
                self.control.calls.clear()
                looked = self.service.execute(["Alice", "look", "at", word], object())
                asked = self.service.execute(["Alice", "entity", word], object())
                self.assertFalse(looked.accepted)
                self.assertIn("No matching entity within 16 blocks", looked.message)
                self.assertIn("No matching entity within 16 blocks", asked.message)
                self.assertNotIn("look", [call[0] for call in self.control.calls])

    def test_each_member_of_a_group_turns_from_where_it_stands(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        control, world = seeing(GroupControl), SeenWorld()
        world.rotation = {"yaw": 90.0, "pitch": -10.0}
        service = GroupCommandService(control, world, GroupStore(Path(temporary.name) / "groups.json"), lambda _: True)
        for name in ("Alice", "Bob"):
            service.execute([name, "spawn"])
        service.execute_group(["create", "#miners"])
        for name in ("Alice", "Bob"):
            service.execute_group(["add", "#miners", name])
        members = [control.bots[name]["identityId"] for name in ("Alice", "Bob")]
        steve = Principal("player", name="Steve", player_id="00000000-0000-4000-8000-000000000002")
        for word, target in (("Steve", {"player": "Steve"}), ("@cow", [4.0, 64.5, -2.0]), ("me", {"player": "me"})):
            with self.subTest(word=word):
                control.calls.clear()
                world.look_targets.clear()
                world.look_senders.clear()
                result = service.execute(["#miners", "look", "at", word], steve)
                self.assertIn("accepted 2, failed 0", "\n".join(result.messages))
                self.assertEqual(world.look_targets, [(identity, target) for identity in members])
                # Every member turns to the one who sent `look at me`; no other look says who asked.
                self.assertEqual(world.look_senders, [(steve,) if word == "me" else ()] * 2)
                (batch,) = [p for op, p in control.calls if op == "groupInputBatch"]
                # The batch carries angles only: the runtime never sees who was named.
                self.assertEqual([(entry["method"], entry["params"]["yaw"], entry["params"]["pitch"])
                                  for entry in batch["requests"]], [("look", 90.0, -10.0)] * 2)
                asked = [p for op, p in control.calls if op == "entities"]
                self.assertEqual([p.get("expectedIdentityId") for p in asked], members if word == "@cow" else [])

    def test_the_look_form_takes_a_point_a_player_or_an_entity(self):
        modal = forms.look_modal("Alice", None)
        for text, expected in (
            ("", ("Alice", "look", "90", "-15")),
            ("1 64 ~2", ("Alice", "look", "at", "1", "64", "~2")),
            ("Steve", ("Alice", "look", "at", "Steve")),
            ("me", ("Alice", "look", "at", "me")),
            ("Some Name",("Alice", "look", "at", "'Some Name'")),
            ("A Longer Name", ("Alice", "look", "at", "'A Longer Name'")),
            (" @Cow ", ("Alice", "look", "at", "@cow")),
            ("@nearest", ("Alice", "look", "at", "@nearest")),
        ):
            with self.subTest(text=text):
                (command,) = forms.modal_commands(modal, f'[90, -15, "{text}"]')
                self.assertEqual(command, expected)
                parse_command(list(command))
        for text in ("1 2", "~ ~", "@bad!type", "@cow @pig"):
            with self.subTest(text=text), self.assertRaises(forms.FormResponseError):
                forms.modal_commands(modal, f'[90, -15, "{text}"]')


class EntityListTests(unittest.TestCase):
    """`entities [@<type>] [limit <1-64>]` lists one type, and more than ten (E2)."""

    def setUp(self):
        self.control, self.world = seeing(FakeControl), SeenWorld()
        self.service = PlainCommandService(self.control, self.world)
        self.service.execute(["Alice", "spawn"], object())
        self.control.calls.clear()

    def test_a_type_and_a_limit_are_read_and_the_bare_command_is_what_it_was(self):
        self.assertEqual(parsed("entities"), ("entities", {}))
        for tail, expected in (
            (["@cow"], {"type": "minecraft:cow"}),
            (["@Minecraft:Cow"], {"type": "minecraft:cow"}),
            (["limit", "1"], {"limit": 1}),
            (["LIMIT", "64"], {"limit": 64}),
            (["@zombie", "limit", "20"], {"type": "minecraft:zombie", "limit": 20}),
        ):
            with self.subTest(tail=tail):
                self.assertEqual(parameters("entities", *tail), expected)

    def test_what_is_not_a_type_or_a_limit_is_refused(self):
        # `@` is required, one entity is `entity`'s to show, and nothing here takes an area.
        for tail in (["cow"], ["@nearest"], ["@12"], ["@bad!type"], ["limit"], ["limit", "0"], ["limit", "65"],
                     ["limit", "x"], ["limit", "5", "@cow"], ["@cow", "@pig"], ["@cow", "5"],
                     ["@cow", "limit", "5", "limit", "6"], ["within", "8"], ["@cow", "within", "8"]):
            with self.subTest(tail=tail), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", "entities", *tail])

    def test_the_registry_writes_the_type_then_the_limit(self):
        self.assertEqual(Operation("entities", "Alice", {}).argv(), ["Alice", "entities"])
        for options, tail, expected in (
            ({"type": "@cow"}, ["@cow"], {"type": "minecraft:cow"}),
            ({"limit": 20}, ["limit", "20"], {"limit": 20}),
            ({"limit": 64, "type": "@zombie"}, ["@zombie", "limit", "64"], {"type": "minecraft:zombie", "limit": 64}),
        ):
            with self.subTest(options=options):
                operation = Operation("entities", "Alice", options)
                self.assertEqual(operation.argv(), ["Alice", "entities", *tail])
                self.assertEqual(round_trips(self, operation).parameters, expected)
        for options in ({"type": "cow"}, {"limit": 65}, {"type": "@nearest"}):
            with self.subTest(options=options), self.assertRaises((ValueError, CommandSyntaxError)):
                parse_command(Operation("entities", "Alice", options).argv())

    def test_the_runtime_is_asked_for_the_type_and_the_limit(self):
        for tail, asked in ((["@cow", "limit", "20"], {"type": "minecraft:cow", "limit": 20}), ([], {}),
                            (["limit", "64"], {"limit": 64})):
            with self.subTest(tail=tail):
                self.control.calls.clear()
                result = self.service.execute(["Alice", "entities", *tail], object())
                self.assertTrue(result.accepted, result.messages)
                self.assertEqual(self.control.calls, [("entities", {"name": "Alice", **asked})])
                self.assertEqual(result.message, "Endbot: Alice: nearby: cow @7 (3.2m)")
        nothing = self.service.execute(["Alice", "entities", "@pig"], object())
        self.assertIn("no entities nearby", nothing.message)

    def test_chat_names_ten_and_counts_the_rest_while_the_data_holds_them_all(self):
        herd = [{"runtimeId": str(index), "type": "minecraft:sheep", "distance": float(index)}
                for index in range(1, 26)]
        control = self.control

        class Herd(type(control)):
            def request(self, operation, **parameters):
                if operation == "entities":
                    return {**self.bots[parameters["name"]], "entities": herd[:parameters.get("limit", 10)]}
                return super().request(operation, **parameters)

        control.__class__ = Herd
        ten = self.service.execute(["Alice", "entities"], object())
        self.assertEqual(ten.message.count("sheep @"), 10)
        self.assertNotIn("(+", ten.message)
        many = self.service.execute(["Alice", "entities", "limit", "25"], object())
        self.assertEqual(many.message.count("sheep @"), 10)
        self.assertTrue(many.message.endswith("sheep @10 (10.0m) (+15)"), many.message)
        self.assertEqual([entity["selector"] for entity in many.data["entities"]],
                         [f"@{index}" for index in range(1, 26)])

    def test_the_form_asks_a_type_and_how_many_and_blank_is_the_plain_list(self):
        modal = forms.entities_modal("Alice")
        for values, expected in (
            ('["", ""]', ("Alice", "entities")),
            ('[" Zombie ", ""]', ("Alice", "entities", "@zombie")),
            ('["@cow", "20"]', ("Alice", "entities", "@cow", "limit", "20")),
            ('["", "64"]', ("Alice", "entities", "limit", "64")),
        ):
            with self.subTest(values=values):
                (command,) = forms.modal_commands(modal, values)
                self.assertEqual(command, expected)
                parse_command(list(command))
        for values in ('["nearest", ""]', '["12", ""]', '["cow", "0"]', '["cow", "65"]', '["a b", ""]', '["", "x"]'):
            with self.subTest(values=values), self.assertRaises(forms.FormResponseError):
                forms.modal_commands(modal, values)


class FaceTests(unittest.TestCase):
    """A block face is said the same two ways for interact and destroy in the registry (E4)."""

    @staticmethod
    def shapes(name):
        return {tuple(key for key, _ in shape["positional"]): shape for shape in OPERATIONS[name]}

    def test_interact_and_destroy_take_the_face_as_an_option_and_as_a_fourth_field(self):
        for name in ("interact", "destroy"):
            with self.subTest(operation=name):
                shapes = self.shapes(name)
                option = shapes[("x", "y", "z")]["options"]["face"]
                self.assertEqual(option, dict(shapes[("x", "y", "z", "face")]["positional"])["face"])
                self.assertEqual(option["choices"], list(BLOCK_FACES))
                self.assertNotIn("clause", option)
                # Written straight after the coordinates, before any mode word: the argv never changes.
                self.assertEqual(next(iter(shapes[("x", "y", "z")]["options"])), "face")

    def test_both_spellings_are_one_operation_with_one_argv(self):
        for name, parameter in (("interact", "faceName"), ("destroy", None)):
            with self.subTest(operation=name):
                operation = Operation(name, "Alice", {"x": 1, "y": 64, "z": 2, "face": "up"})
                self.assertEqual(operation.argv(), ["Alice", name, "1", "64", "2", "up"])
                command = round_trips(self, operation)
                self.assertEqual(command.parameters["face"], BLOCK_FACES["up"])
                self.assertEqual(command.parameters.get("faceName"), "up" if parameter else None)
        repeated = Operation("interact", "Alice", {"x": 1, "y": 64, "z": 2, "face": "up", "interval": 20, "count": 3})
        self.assertEqual(repeated.argv()[2:], ["1", "64", "2", "up", "interval", "20", "count", "3"])
        round_trips(self, repeated)

    def test_no_operation_has_two_shapes_under_one_label(self):
        """The web names a shape's button by its prefix and positional fields, and Luau picks a shape by them."""
        for name, shapes in OPERATIONS.items():
            labels = [(*shape["prefix"], *(key for key, _ in shape["positional"])) for shape in shapes]
            with self.subTest(operation=name):
                self.assertEqual(len(labels), len(set(labels)), labels)


class MiningReasonTests(unittest.TestCase):
    def test_every_mining_reason_shown_is_one_the_runtime_gives(self):
        """A reason nothing produces is a sentence nobody can read, and it says things that are not true (E5)."""
        source = (ROOT / "runtime" / "src" / "protocol-session.js").read_text(encoding="utf-8")
        produced = set(re.findall(r"stopMining\('([^']+)'", source))
        produced |= set(re.findall(r"stopMining \(reason = '([^']+)'", source))
        self.assertIn("stopped", produced)
        self.assertEqual(sorted(set(MINING_REASONS) - produced), [])


if __name__ == "__main__":
    unittest.main()
