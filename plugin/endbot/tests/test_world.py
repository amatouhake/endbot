import math
import sys
import types
import unittest
from types import SimpleNamespace
from uuid import UUID

if "endstone.level" not in sys.modules:
    endstone = types.ModuleType("endstone")
    level = types.ModuleType("endstone.level")
    level.Location = type("Location", (), {})
    sys.modules["endstone"] = endstone
    sys.modules["endstone.level"] = level

from endbot_core.i18n import LocalizedError
from endbot_core.pathfinding import BLOCK_TOP_EPSILON, standing_cell

import endstone_endbot.world as world_module
from endstone_endbot.visible_scans import VisibleScanService
from endstone_endbot.world import EYE_HEIGHT, EndstoneWorld


class FakeLocation:
    def __init__(self, dimension, x, y, z, pitch=0, yaw=0):
        self.dimension = dimension
        self.x, self.y, self.z = x, y, z
        self.pitch, self.yaw = pitch, yaw


class FakePlayer:
    def __init__(self, identity, name, location):
        self.unique_id = UUID(identity)
        self.name = name
        self.location = location
        self.teleports = []

    def teleport(self, target):
        self.teleports.append(target)
        if hasattr(target, "location"):
            self.location = target.location
        else:
            self.location = target
        return True


class FakeServer:
    def __init__(self):
        self.dimensions = {}
        for name in ("Overworld", "Nether", "TheEnd"):
            dimension = SimpleNamespace(name=name)
            dimension.get_block_at = lambda x, y, z: SimpleNamespace(data=SimpleNamespace(runtime_id=42))
            self.dimensions[name] = dimension
        self.level = SimpleNamespace(get_dimension=lambda name: self.dimensions.get(name))
        self.players = {}
        self.dispatched = []

    def get_player(self, key):
        return self.players.get(str(key).casefold())

    def dispatch_command(self, *args):
        self.dispatched.append(args)
        raise AssertionError("vanilla commands must not be used")


class WorldTests(unittest.TestCase):
    def mining_blocks(self, cells):
        def at(x, y, z):
            name = cells.get((x, y, z), "air")
            return SimpleNamespace(
                type=f"minecraft:{name}", data=SimpleNamespace(runtime_id=42 if name != "air" else 1)
            )

        self.alice.location.dimension.get_block_at = at

    def test_mining_targets_bot_sight_and_resolves_entry_face(self):
        self.mining_blocks({(0, 65, 2): "stone"})
        target = self.world.resolve_mining(str(self.alice.unique_id), {}, self.steve)
        self.assertEqual(target["blockPosition"], [0, 65, 2])
        self.assertEqual(target["face"], 2)
        self.assertEqual(target["blockName"], "minecraft:stone")
        self.assertEqual(self.server.dispatched, [])

    def test_continuous_mining_preserves_sight_and_waits_at_air_or_bedrock(self):
        identity = str(self.alice.unique_id)
        self.alice.location.x = 0.3
        self.mining_blocks({(0, 65, 2): "stone", (0, 65, 3): "dirt"})
        first = self.world.resolve_mining(identity, {"continuous": True}, None)
        self.assertEqual((first["yaw"], first["pitch"]), (0, 0))
        self.mining_blocks({(0, 65, 3): "dirt"})
        self.assertEqual(self.world.resolve_mining(identity, {"continuous": True}, None)["blockPosition"], [0, 65, 3])
        for cells in ({}, {(0, 65, 2): "bedrock", (0, 65, 3): "stone"}, {(0, 65, 7): "stone"}):
            self.mining_blocks(cells)
            self.assertIsNone(self.world.resolve_mining(identity, {"continuous": True}, None))

    def test_mining_relative_coordinates_use_bot_and_choose_top_face(self):
        self.mining_blocks({(0, 63, 0): "dirt"})
        target = self.world.resolve_mining(
            str(self.alice.unique_id), {"coordinates": [("relative", 0), ("relative", -1), ("relative", 0)]}, self.steve
        )
        self.assertEqual(target["blockPosition"], [0, 63, 0])
        self.assertEqual(target["face"], 1)
        self.assertGreater(target["pitch"], 60)

    def test_mining_rejects_occluded_distant_air_and_bedrock_targets(self):
        stone = {"x": 0, "y": 65, "z": 1, "type": "minecraft:stone"}
        for cells, coordinates, message, code, data in (
            ({(0, 65, 1): "stone", (0, 65, 2): "dirt"}, [0, 65, 2], "blocked by stone at 0 65 1", "blocked",
             {"obstruction": stone}),
            ({(0, 65, 9): "dirt"}, [0, 65, 9], r"out of reach \(maximum 6 blocks\)", "out_of_reach", None),
            ({}, [0, 65, 2], "air or liquid", "not_a_target", None),
            ({(0, 65, 2): "water"}, [0, 65, 2], "air or liquid", "not_a_target", None),
            ({(0, 65, 2): "bedrock"}, [0, 65, 2], "bedrock cannot be destroyed", "unbreakable", None),
            ({(0, 65, 2): "barrier"}, [0, 65, 2], "barrier cannot be destroyed", "unbreakable", None),
        ):
            self.mining_blocks(cells)
            with self.assertRaisesRegex(ValueError, message) as caught:
                self.world.resolve_mining(str(self.alice.unique_id), {"coordinates": coordinates}, None)
            self.assertEqual((caught.exception.code, caught.exception.data), (code, data))

    def test_explicit_targets_aim_past_grass_and_torches_but_not_leaves_glass_or_slabs(self):
        # BOT-028: a named block is aimed at through blocks without a collision box only.
        identity = str(self.alice.unique_id)
        for cover in ("short_grass", "torch", "snow_layer", "tall_grass"):
            self.mining_blocks({(0, 65, 1): cover, (0, 65, 2): "oak_log"})
            self.assertEqual(self.world.resolve_mining(identity, {"coordinates": [0, 65, 2]}, None)["blockPosition"],
                             [0, 65, 2])
        for cover in ("oak_leaves", "glass", "oak_slab", "oak_fence", "glass_pane"):
            self.mining_blocks({(0, 65, 1): cover, (0, 65, 2): "oak_log"})
            with self.assertRaises(ValueError) as caught:
                self.world.resolve_mining(identity, {"coordinates": [0, 65, 2]}, None)
            self.assertEqual(caught.exception.code, "blocked")
            self.assertEqual(caught.exception.data["obstruction"]["type"], f"minecraft:{cover}")

    def test_the_crosshair_stops_at_grass_and_torches_like_a_players(self):
        identity = str(self.alice.unique_id)
        for cover in ("short_grass", "torch", "oak_leaves"):
            self.mining_blocks({(0, 65, 1): cover, (0, 65, 2): "oak_log"})
            self.assertEqual(self.world.resolve_mining(identity, {}, None)["blockPosition"], [0, 65, 1])
        self.mining_blocks({(0, 65, 1): "light_block_15", (0, 65, 2): "oak_log"})
        self.assertEqual(self.world.resolve_mining(identity, {}, None)["blockPosition"], [0, 65, 2])

    def test_a_block_exposed_only_on_its_far_side_is_blocked_by_its_near_cover(self):
        # Exposed (air beyond it) but every side facing the Bot is covered: listed, not reachable.
        identity = str(self.alice.unique_id)
        cells = {(0, 65, 2): "oak_log", (0, 65, 1): "dirt", (0, 66, 2): "dirt", (0, 64, 2): "dirt",
                 (1, 65, 2): "dirt", (-1, 65, 2): "dirt"}
        self.mining_blocks(cells)
        with self.assertRaises(ValueError) as caught:
            self.world.resolve_mining(identity, {"coordinates": [0, 65, 2]}, None)
        self.assertEqual(caught.exception.code, "blocked")
        self.assertEqual(caught.exception.data["obstruction"], {"x": 0, "y": 65, "z": 1, "type": "minecraft:dirt"})
        info = self.world.block_info(identity, [0, 65, 2])
        self.assertEqual((info["reachable"], info["reachCode"], info["obstruction"]["type"]),
                         (False, "blocked", "minecraft:dirt"))

    def setUp(self):
        world_module.Location = FakeLocation
        self.server = FakeServer()
        overworld = self.server.dimensions["Overworld"]
        self.alice = FakePlayer("00000000-0000-4000-8000-000000000001", "Alice", FakeLocation(overworld, 0, 64, 0))
        self.steve = FakePlayer(
            "00000000-0000-4000-8000-000000000002",
            "Steve",
            FakeLocation(overworld, 8, 70, 9, 20, 30),
        )
        for player in (self.alice, self.steve):
            self.server.players[str(player.unique_id)] = player
            self.server.players[player.name.casefold()] = player
        self.visible_scans = VisibleScanService()
        self.world = EndstoneWorld(self.server, visible_scans=self.visible_scans)

    def visible_types(self, identity):
        begun = self.world.visible_scan_begin(identity, world_module.SEARCH_LIMIT_MAX)
        for _ in range(200):
            self.visible_scans.tick()
            report = self.world.visible_scan_status(begun["scanId"])
            if report["state"] == "complete":
                return report["blocks"]
        self.fail("visible scan did not finish")

    def test_visible_block_types_use_the_wide_visibility_rule(self):
        identity = str(self.alice.unique_id)
        self.mining_blocks({
            (0, 65, 2): "stone",
            (0, 65, 3): "dirt",
            (2, 65, 0): "bedrock",
            (2, 65, 1): "water",
            (0, 65, 8): "oak_log",
            (0, 65, 15): "birch_log",
            (0, 65, 17): "spruce_log",
        })
        self.assertEqual(self.visible_types(identity), [
            "minecraft:stone", "minecraft:dirt", "minecraft:oak_log", "minecraft:birch_log",
        ])

    def test_visible_block_types_are_not_limited_to_the_reachable_block_candidate_filter(self):
        identity = str(self.alice.unique_id)
        self.alice.location.x = 0.5
        self.alice.location.z = 0.5
        self.mining_blocks({(0, 71, 0): "crafting_table"})
        self.assertEqual(self.visible_types(identity), ["minecraft:crafting_table"])
        self.server.create_block_data = lambda _block_type: SimpleNamespace()
        with self.assertRaises(LocalizedError):
            self.world.reachable_block(identity, "minecraft:crafting_table", 6.0)

    def test_the_visible_type_scan_stops_at_the_type_limit(self):
        identity = str(self.alice.unique_id)
        cells = {}
        horizontal = sorted(
            ((dx, dz) for dx in range(-5, 6) for dz in range(-5, 6) if dx * dx + dz * dz <= 25),
            key=lambda offset: offset[0] * offset[0] + offset[1] * offset[1],
        )
        for index, (dx, dz) in enumerate(horizontal[:world_module.SEARCH_LIMIT_MAX + 1]):
            cells[(dx, 65, dz)] = f"scan_type_{index}"
        self.mining_blocks(cells)
        read_block = self.alice.location.dimension.get_block_at
        reads = 0

        def counting(x, y, z):
            nonlocal reads
            reads += 1
            return read_block(x, y, z)

        self.alice.location.dimension.get_block_at = counting
        self.assertEqual(len(self.visible_types(identity)), world_module.SEARCH_LIMIT_MAX)
        self.assertLess(reads, 1000)

    def test_the_flat_visible_type_scan_is_not_truncated_by_a_total_read_budget(self):
        identity = str(self.alice.unique_id)
        reads = 0

        def flat(x, y, z):
            nonlocal reads
            reads += 1
            name = "stone" if y < 64 else "air"
            return SimpleNamespace(type=f"minecraft:{name}", data=SimpleNamespace(runtime_id=1))

        self.alice.location.dimension.get_block_at = flat
        self.assertEqual(self.visible_types(identity), ["minecraft:stone"])
        self.assertGreater(reads, 10_000)

    def test_the_time_of_day_is_the_level_time_modulo_24000_with_its_phase(self):
        # #306 Q-C10 a: the fields a world.time occurrence carries.
        for level_time, expected in ((0, {"time": 0, "phase": "day"}), (12500, {"time": 12500, "phase": "sunset"}),
                                     (24000 * 7 + 18000, {"time": 18000, "phase": "night"}),
                                     (47999, {"time": 23999, "phase": "sunrise"})):
            with self.subTest(level_time=level_time):
                self.server.level.time = level_time
                self.assertEqual(self.world.world_time(), expected)

    def test_online_players_are_the_names_of_humans_only_in_a_fixed_order(self):
        # #306 Q-C10 b: a player without an XUID is a Bot, as for player.join; nothing but names is given.
        def player(name, xuid):
            return SimpleNamespace(name=name, xuid=xuid, unique_id=name, location=object(), inventory=object())

        self.server.online_players = [player("walker", "2535400000000003"), player("MinerBot", ""),
                                      player("Builder", "2535400000000004"), player("OtherBot", None),
                                      player("anna", "2535400000000005")]
        self.assertEqual(self.world.online_players(), ["anna", "Builder", "walker"])
        self.server.online_players = []
        self.assertEqual(self.world.online_players(), [])

    def test_tp_player_uses_actor_api_not_vanilla_command(self):
        result = self.world.teleport(str(self.alice.unique_id), {"target": "Steve"}, self.steve)
        self.assertIn("Overworld", result)
        self.assertIs(self.alice.teleports[-1], self.steve)
        self.assertEqual(self.server.dispatched, [])

    def test_cross_dimension_relative_tp_and_rotation(self):
        result = self.world.teleport(
            str(self.alice.unique_id),
            {"dimension": "nether", "coordinates": [("relative", 2), 80.0, -3.0], "rotation": [90, 10]},
            self.steve,
        )
        location = self.alice.teleports[-1]
        self.assertEqual((location.dimension.name, location.x, location.y, location.z), ("Nether", 10.0, 80.0, -3.0))
        self.assertEqual((location.yaw, location.pitch), (90, 10))
        self.assertIn("Nether", result)

    def test_console_default_spawn_leaves_placement_to_bds(self):
        self.assertIsNone(self.world.default_spawn(object()))

    def test_pending_spawn_placement_targets_uuid_only(self):
        placement = self.world.default_spawn(self.steve)
        placement = self.world.resolve_spawn_placement(placement, self.steve)
        self.server.players.pop(str(self.alice.unique_id))
        self.server.players.pop(self.alice.name.casefold())
        self.assertFalse(self.world.queue_spawn_placement(str(self.alice.unique_id), placement))
        unrelated = FakePlayer("00000000-0000-4000-8000-000000000003", "Bob", self.steve.location)
        self.assertFalse(self.world.apply_pending_placement(unrelated))
        self.server.players[str(self.alice.unique_id)] = self.alice
        self.server.players[self.alice.name.casefold()] = self.alice
        self.assertTrue(self.world.apply_pending_placement(self.alice))
        self.assertEqual(self.alice.location.x, self.steve.location.x)

    def test_spawn_placement_reconciles_a_player_who_joined_before_queueing(self):
        placement = self.world.resolve_spawn_placement(self.world.default_spawn(self.steve), self.steve)

        self.assertTrue(self.world.queue_spawn_placement(str(self.alice.unique_id), placement))

        self.assertEqual(self.alice.location.x, self.steve.location.x)
        self.assertFalse(self.world.apply_pending_placement(self.alice))

    def test_rejected_spawn_placement_remains_pending_for_retry(self):
        placement = self.world.resolve_spawn_placement(self.world.default_spawn(self.steve), self.steve)
        original_teleport = self.alice.teleport
        self.alice.teleport = lambda target: False

        self.assertFalse(self.world.queue_spawn_placement(str(self.alice.unique_id), placement))
        self.assertEqual(self.alice.location.x, 0)

        self.alice.teleport = original_teleport
        self.assertTrue(self.world.apply_pending_placement(self.alice))
        self.assertEqual(self.alice.location.x, self.steve.location.x)
        self.assertFalse(self.world.apply_pending_placement(self.alice))

    def test_spawn_placement_exception_does_not_consume_request(self):
        placement = self.world.resolve_spawn_placement(self.world.default_spawn(self.steve), self.steve)
        original_teleport = self.alice.teleport

        def reject(_target):
            raise RuntimeError("teleport listener failed")

        self.alice.teleport = reject
        with self.assertRaisesRegex(RuntimeError, "teleport listener failed"):
            self.world.queue_spawn_placement(str(self.alice.unique_id), placement)

        self.alice.teleport = original_teleport
        self.assertTrue(self.world.apply_pending_placement(self.alice))
        self.assertEqual(self.alice.location.x, self.steve.location.x)

    def test_pending_spawn_placement_can_be_cleared_before_resume(self):
        placement = self.world.resolve_spawn_placement(self.world.default_spawn(self.steve), self.steve)
        self.server.players.pop(str(self.alice.unique_id))
        self.server.players.pop(self.alice.name.casefold())
        self.world.queue_spawn_placement(str(self.alice.unique_id), placement)

        self.world.clear_pending_placement(str(self.alice.unique_id))

        self.server.players[str(self.alice.unique_id)] = self.alice
        self.server.players[self.alice.name.casefold()] = self.alice
        self.assertFalse(self.world.apply_pending_placement(self.alice))
        self.assertEqual(self.alice.location.x, 0)

    def test_spawn_resolution_rejects_missing_and_unknown_console_dimensions(self):
        with self.assertRaisesRegex(ValueError, "dimension is required"):
            self.world.resolve_spawn_placement({"coordinates": [1, 64, 2]}, None)
        with self.assertRaisesRegex(ValueError, "Unknown dimension"):
            self.world.resolve_spawn_placement(
                {"coordinates": [1, 64, 2], "dimension": "missing:dimension"},
                None,
            )

    def test_relative_facing_uses_the_command_source_reference(self):
        self.world.teleport(
            str(self.alice.unique_id),
            {
                "coordinates": [100.0, 64.0, 100.0],
                "facingCoordinates": [("relative", 1), ("relative", 0), ("relative", 0)],
            },
            self.steve,
        )
        location = self.alice.teleports[-1]
        # From the eyes at the destination, as the view will start there.
        expected = self.world._facing([100.0, 64.0 + EYE_HEIGHT, 100.0], [9.0, 70.0, 9.0])
        self.assertAlmostEqual(location.yaw, expected[0])
        self.assertAlmostEqual(location.pitch, expected[1])

    def test_interaction_is_relative_to_the_bot_in_its_dimension_with_public_block_runtime_id(self):
        # `~` follows the Bot (as destroy and block do), not the sender, and needs no player sender.
        self.mining_blocks({(1, 64, -3): "chest"})
        for sender in (self.steve, None):
            result = self.world.resolve_interaction(
                str(self.alice.unique_id),
                {"coordinates": [("relative", 1), 64.9, -2.1], "face": 1},
                sender,
            )
            self.assertEqual(result, {"blockPosition": [1, 64, -3], "blockRuntimeId": 42, "face": 1})

    def test_look_at_resolves_the_bot_uuid_not_the_duplicate_name_ghost(self):
        overworld = self.server.dimensions["Overworld"]
        ghost = FakePlayer(
            "00000000-0000-4000-8000-000000000009",
            "Alice",
            FakeLocation(overworld, 500, 1, -500),
        )
        self.server.players[str(ghost.unique_id)] = ghost
        self.server.players[ghost.name.casefold()] = ghost
        self.assertIs(self.server.get_player("Alice"), ghost)

        yaw, pitch = self.world.look_at(str(self.alice.unique_id), [8.0, 70.0, 9.0])

        expected = self.world._facing([0.0, 64.0 + EYE_HEIGHT, 0.0], [8.0, 70.0, 9.0])
        self.assertAlmostEqual(yaw, expected[0])
        self.assertAlmostEqual(pitch, expected[1])
        ghost_facing = self.world._facing([500.0, 1.0, -500.0], [8.0, 70.0, 9.0])
        self.assertNotAlmostEqual(yaw, ghost_facing[0])

    def test_look_at_keeps_relative_coordinates_relative_to_the_bot(self):
        yaw, pitch = self.world.look_at(str(self.steve.unique_id), [("relative", 1), 64.0, ("relative", -1)])
        expected = self.world._facing([8.0, 70.0 + EYE_HEIGHT, 9.0], [9.0, 64.0, 8.0])
        self.assertAlmostEqual(yaw, expected[0])
        self.assertAlmostEqual(pitch, expected[1])

    def test_look_at_and_facing_coordinates_aim_from_the_eyes(self):
        # A point level with the eyes is straight ahead; the same destroy and interact measure from.
        _, pitch = self.world.look_at(str(self.steve.unique_id), [("relative", 0), 70.0 + EYE_HEIGHT, ("relative", 4)])
        self.assertAlmostEqual(pitch, 0.0)
        self.world.teleport(str(self.alice.unique_id), {
            "coordinates": [100.0, 64.0, 100.0], "facingCoordinates": [100.0, 64.0 + EYE_HEIGHT, 104.0]}, self.steve)
        self.assertAlmostEqual(self.alice.teleports[-1].pitch, 0.0)

    def test_facing_a_player_looks_at_their_eyes(self):
        # Both stand, so feet to feet is the same angle as eyes to eyes.
        self.world.teleport(str(self.alice.unique_id), {"coordinates": [8.0, 70.0, 5.0], "facingTarget": "Steve"},
                            self.steve)
        self.assertAlmostEqual(self.alice.teleports[-1].pitch, 0.0)

    def test_look_at_reports_a_bot_missing_from_the_world(self):
        with self.assertRaisesRegex(ValueError, "Bot is not present in the world"):
            self.world.look_at("00000000-0000-4000-8000-00000000dead", [1.0, 64.0, 2.0])

    def test_standing_cell_holds_exact_block_tops_and_only_epsilon_noise_below_them(self):
        self.assertEqual(standing_cell([0.2, 64.0, -0.1]), [0, 64, -1])
        self.assertEqual(standing_cell([0.0, math.nextafter(64.0, 0.0), 0.0]), [0, 64, 0])
        self.assertEqual(standing_cell([0.0, 64.0 - BLOCK_TOP_EPSILON / 2, 0.0]), [0, 64, 0])
        self.assertEqual(standing_cell([0.0, 64.0 - 2 * BLOCK_TOP_EPSILON, 0.0]), [0, 63, 0])
        self.assertEqual(standing_cell([0.0, 64.5, 0.0]), [0, 64, 0])
        self.assertEqual(standing_cell([0.0, math.nextafter(-64.0, -65.0), 0.0]), [0, -64, 0])
        with self.assertRaises(ValueError):
            standing_cell([0.0, math.inf, 0.0])

    def test_resolve_goto_a_player_target_uses_standing_cells_and_radius_one(self):
        result = self.world.resolve_goto(str(self.alice.unique_id), {"target": "Steve"}, self.steve)
        self.assertEqual(result, {
            "dimension": "overworld", "start": [0, 64, 0], "goal": [8, 70, 9],
            "goalRadius": 1, "targetKind": "player",
        })
        result = self.world.resolve_goto(str(self.alice.unique_id), {"target": "me"}, self.steve)
        self.assertEqual(result["goal"], [8, 70, 9])
        for dimension, expected in (("Nether", "nether"), ("TheEnd", "the_end")):
            self.alice.location.dimension = self.server.dimensions[dimension]
            self.steve.location.dimension = self.server.dimensions[dimension]
            try:
                result = self.world.resolve_goto(str(self.alice.unique_id), {"target": "Steve"}, self.steve)
                self.assertEqual(result["dimension"], expected)
            finally:
                self.alice.location.dimension = self.server.dimensions["Overworld"]
                self.steve.location.dimension = self.server.dimensions["Overworld"]
        with self.assertRaisesRegex(ValueError, "goto me requires a player command source"):
            self.world.resolve_goto(str(self.alice.unique_id), {"target": "me"}, object())

    def test_resolve_goto_coordinates_are_absolute_or_sender_relative_and_radius_zero(self):
        absolute = self.world.resolve_goto(
            str(self.alice.unique_id), {"coordinates": [10.5, 64.0, -3.2]}, object())
        self.assertEqual(absolute, {
            "dimension": "overworld", "start": [0, 64, 0], "goal": [10, 64, -4],
            "goalRadius": 0, "targetKind": "coordinates",
        })
        relative = self.world.resolve_goto(
            str(self.alice.unique_id),
            {"coordinates": [["relative", 2], 80.0, ["relative", -1]]},
            self.steve,
        )
        self.assertEqual(relative["goal"], [10, 80, 8])
        with self.assertRaisesRegex(ValueError, "Relative coordinates require a player command source"):
            self.world.resolve_goto(
                str(self.alice.unique_id), {"coordinates": [["relative", 0], 64.0, 0.0]}, object())

    def test_resolve_goto_rejects_an_offline_or_other_dimension_target_and_bad_alternatives(self):
        with self.assertRaisesRegex(LocalizedError, "Player Nobody is not online"):
            self.world.resolve_goto(str(self.alice.unique_id), {"target": "Nobody"}, self.steve)
        self.steve.location.dimension = self.server.dimensions["Nether"]
        try:
            with self.assertRaises(LocalizedError) as raised:
                self.world.resolve_goto(str(self.alice.unique_id), {"target": "Steve"}, self.steve)
            self.assertEqual(raised.exception.template, "Player {name} is in another dimension")
        finally:
            self.steve.location.dimension = self.server.dimensions["Overworld"]
        for parameters in ({}, {"target": "Steve", "coordinates": [1.0, 64.0, 1.0]}):
            with self.subTest(parameters=parameters), self.assertRaisesRegex(ValueError, "exactly one"):
                self.world.resolve_goto(str(self.alice.unique_id), parameters, self.steve)

    def test_resolve_goto_refuses_riding_sneaking_and_an_open_container_with_reason_codes(self):
        cases = (
            ("vehicle", object(), "riding", "Bot is riding; dismount before walking"),
            ("is_sneaking", True, "sneaking", "Bot is sneaking; sneak off before walking"),
            ("open_container", object(), "container_open", "Bot is using a container"),
        )
        for attribute, value, code, template in cases:
            setattr(self.alice, attribute, value)
            try:
                with self.subTest(code=code), self.assertRaises(LocalizedError) as raised:
                    self.world.resolve_goto(str(self.alice.unique_id), {"target": "Steve"}, self.steve)
                self.assertEqual((raised.exception.code, raised.exception.template), (code, template))
            finally:
                delattr(self.alice, attribute)

    def test_terrain_world_methods_resolve_the_dimension_and_delegate_to_the_service(self):
        calls = []

        def begin(dimension, origin, size):
            calls.append(("begin", dimension, origin, size))
            return {"readId": "read", "total": 1}

        service = SimpleNamespace(
            begin=begin,
            status=lambda read_id, snapshot=False: {"readId": read_id, "snapshot": snapshot},
            cancel=lambda read_id: read_id == "read",
        )
        world = EndstoneWorld(self.server, service)

        begun = world.terrain_begin("overworld", [0, -64, 0], [1, 1, 1])
        self.assertEqual(begun, {"readId": "read", "total": 1})
        self.assertEqual(calls, [("begin", self.server.dimensions["Overworld"], [0, -64, 0], [1, 1, 1])])
        self.assertEqual(world.terrain_status("read", snapshot=True), {"readId": "read", "snapshot": True})
        self.assertEqual(world.terrain_cancel("read"), {"canceled": True})
        with self.assertRaisesRegex(LocalizedError, "Unknown dimension"):
            world.terrain_begin("nowhere", [0, 0, 0], [1, 1, 1])


if __name__ == "__main__":
    unittest.main()
