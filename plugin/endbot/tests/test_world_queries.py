import unittest
from types import SimpleNamespace

from endbot_core import areas
from endbot_core.commands import CommandSyntaxError, parse_command, strip_colors
from plain_service import PlainCommandService

from endstone_endbot.world import EndstoneWorld


def within(radius):
    return {"within": {"shape": "sphere", "radius": radius}, "except": []}


BOT = {"identityId": "00000000-0000-4000-8000-000000000001", "name": "Alice", "desiredState": "online",
       "connectionState": "online"}


class Block:
    def __init__(self, block_type, states=None):
        self.type = block_type
        self.data = SimpleNamespace(block_states=states or {}, runtime_id=1)


class Dimension:
    name = "Overworld"

    def __init__(self, blocks, actors=()):
        self.blocks, self.actors = blocks, list(actors)

    def get_block_at(self, x, y, z):
        return self.blocks.get((x, y, z), Block("minecraft:air"))


def world(blocks, actors=(), yaw=0.0, pitch=0.0, position=(0.5, 64.0, 0.5), players=()):
    """``players`` are ``(runtime ID, x, y, z, dimension name or None for the Bot's)``; the Bot is a player too."""
    dimension = Dimension(blocks, actors)
    location = SimpleNamespace(x=position[0], y=position[1], z=position[2], yaw=yaw, pitch=pitch, dimension=dimension)
    bot = SimpleNamespace(location=location, runtime_id=1, type="minecraft:player")
    online = [bot, *(SimpleNamespace(runtime_id=runtime_id, type="minecraft:player", location=SimpleNamespace(
        x=x, y=y, z=z, dimension=dimension if name is None else SimpleNamespace(name=name)))
        for runtime_id, x, y, z, name in players)]
    def create_block_data(name):
        if name == "minecraft:start":
            raise RuntimeError("unknown block")
        return SimpleNamespace(runtime_id=1)

    return EndstoneWorld(SimpleNamespace(get_player=lambda _identity: bot, create_block_data=create_block_data,
                                         online_players=online))


def actor(runtime_id, actor_type, x, y, z):
    return SimpleNamespace(runtime_id=runtime_id, type=actor_type, location=SimpleNamespace(x=x, y=y, z=z))


class WorldQueryTests(unittest.TestCase):
    def test_target_hits_the_nearer_of_block_and_entity(self):
        log = {(0, 65, 3): Block("minecraft:oak_log")}  # straight ahead along +Z at eye height
        hit = world(log).target(BOT["identityId"])
        self.assertEqual(hit["kind"], "block")
        self.assertEqual((hit["block"]["x"], hit["block"]["y"], hit["block"]["z"], hit["block"]["type"]),
                         (0, 65, 3, "minecraft:oak_log"))
        self.assertEqual(hit["block"]["face"], "north")
        cow = actor(9, "minecraft:cow", 0.5, 65.0, 2.0)
        self.assertEqual(world(log, [cow]).target(BOT["identityId"])["entity"]["runtimeId"], "9")
        player = actor(10, "minecraft:player", 0.5, 65.0, 2.0)
        self.assertEqual(world(log, [player]).target(BOT["identityId"])["kind"], "block")
        self.assertIsNone(world({}).target(BOT["identityId"])["kind"])

    def sight(self, blocks, actors, **options):
        return world({cell: Block(f"minecraft:{name}") for cell, name in blocks.items()}, actors,
                     **options).entity_sight([BOT["identityId"]])[BOT["identityId"]]

    def test_entity_sight_lists_what_no_filling_block_hides(self):
        # #306 B3. The Bot's eyes are at (0.5, 65.62, 0.5); the cow stands three blocks ahead along +Z.
        cow = actor(9, "minecraft:cow", 0.5, 64.0, 3.5)
        self.assertEqual(self.sight({}, [cow]), ["9"])
        # Flowering leaves and the chorus flower fill their cell, whatever their names share with plants.
        for name in ("stone", "glass", "oak_leaves", "ice", "chest", "soul_sand", "azalea_leaves_flowered",
                     "flowering_azalea", "chorus_flower", "endbot_unknown_block"):
            with self.subTest(stops=name):
                self.assertEqual(self.sight({(0, 64, 2): name, (0, 65, 2): name}, [cow]), [])
        for name in ("oak_fence", "cobblestone_wall", "oak_slab", "oak_stairs", "glass_pane", "iron_bars",
                     "iron_door", "trapdoor", "water", "lava", "short_grass", "torch", "snow_layer", "ladder",
                     "poppy", "rail"):
            with self.subTest(passes=name):
                self.assertEqual(self.sight({(0, 64, 2): name, (0, 65, 2): name}, [cow]), ["9"])

    def test_entity_sight_reaches_the_upper_body_over_a_low_wall(self):
        cow = actor(9, "minecraft:cow", 0.5, 64.0, 3.5)
        # The line to where the runtime aims (half a block up) ends in the wall; the one a block up clears it.
        self.assertEqual(self.sight({(0, 64, 2): "stone"}, [cow]), ["9"])
        self.assertEqual(self.sight({(0, 64, 2): "stone", (0, 65, 2): "stone"}, [cow]), [])
        # A ceiling right above the entity does not hide it from a Bot on the same floor.
        self.assertEqual(self.sight({(0, 66, 3): "stone"}, [cow]), ["9"])

    def test_entity_sight_skips_far_entities_and_entities_inside_a_block(self):
        near, far = actor(9, "minecraft:cow", 0.5, 64.0, 2.5), actor(8, "minecraft:cow", 0.5, 64.0, 5.5)
        beyond = actor(6, "minecraft:cow", 0.5, 64.0, 8.5)  # over 7 blocks from the eyes
        self.assertEqual(self.sight({}, [far, beyond, near]), ["9", "8"])
        buried = {(0, 64, 2): "stone", (0, 65, 2): "stone"}
        self.assertEqual(self.sight(buried, [near]), [])

    def test_entity_sight_ranks_drops_after_targets_for_the_limit_but_still_lists_them(self):
        # Drops at the Bot's feet do not crowd out a cow a few blocks off; a fireball in reach can still be named.
        drops = [actor(100 + index, "minecraft:item", 0.5, 64.0, 1.0) for index in range(300)]
        cow = actor(9, "minecraft:cow", 0.5, 64.0, 3.5)
        seen = self.sight({}, [*drops, cow])
        self.assertEqual(seen[0], "9")
        self.assertEqual(len(seen), 256)
        fireball = actor(8, "minecraft:fireball", 0.5, 65.0, 2.5)
        self.assertEqual(self.sight({}, [fireball, cow]), ["9", "8"])

    def test_entity_sight_lists_other_players_by_the_same_line_and_never_the_bot_itself(self):
        # An attack without a target can pick a player. The Bot (runtime ID 1) is a player in its own reach.
        cow = actor(9, "minecraft:cow", 0.5, 64.0, 3.5)
        open_air = [(7, 0.5, 64.0, 2.5, None)]
        self.assertEqual(self.sight({}, [cow], players=open_air), ["7", "9"])
        self.assertEqual(self.sight({(0, 64, 1): "stone", (0, 65, 1): "stone"}, [cow], players=open_air), [])
        self.assertEqual(self.sight({(0, 64, 1): "oak_fence", (0, 65, 1): "oak_fence"}, [cow], players=open_air),
                         ["7", "9"])
        # One in another dimension at the same coordinates is not there.
        self.assertEqual(self.sight({}, [cow], players=[(7, 0.5, 64.0, 2.5, "Nether")]), ["9"])
        # A dimension that lists its players among its entities names each once.
        listed = actor(7, "minecraft:player", 0.5, 64.0, 2.5)
        self.assertEqual(self.sight({}, [cow, listed, actor(1, "minecraft:player", 0.5, 64.0, 0.5)],
                                    players=open_air), ["7", "9"])

    def test_entity_sight_has_no_entry_for_a_bot_that_is_not_in_the_world(self):
        absent = EndstoneWorld(SimpleNamespace(get_player=lambda _identity: None))
        self.assertEqual(absent.entity_sight([BOT["identityId"]]), {})

    def test_entity_sight_reads_each_cell_once_for_every_bot_of_a_dimension(self):
        reads = []

        class Counting(Dimension):
            def get_block_at(self, x, y, z):
                reads.append((x, y, z))
                return super().get_block_at(x, y, z)

        dimension = Counting({}, [actor(9, "minecraft:cow", 0.5, 64.0, 3.5)])
        bots = {identity: SimpleNamespace(location=SimpleNamespace(x=0.5, y=64.0, z=0.5, dimension=dimension),
                                          runtime_id=runtime_id, type="minecraft:player")
                for runtime_id, identity in enumerate((BOT["identityId"], "00000000-0000-4000-8000-000000000002"), 1)}
        both = EndstoneWorld(SimpleNamespace(get_player=lambda identity: bots[str(identity)],
                                             online_players=list(bots.values())))
        # Each Bot sees the other, which stands where it does, and never itself.
        self.assertEqual(both.entity_sight(list(bots)),
                         dict(zip(bots, (["2", "9"], ["1", "9"]), strict=True)))
        self.assertEqual(len(reads), len(set(reads)))

    def test_block_info_resolves_relative_coordinates_and_states(self):
        blocks = {(0, 63, 0): Block("minecraft:wheat", {"growth": 7})}
        info = world(blocks).block_info(BOT["identityId"], [("relative", 0), ("relative", -1), ("relative", 0)])
        self.assertEqual(info, {"x": 0, "y": 63, "z": 0, "type": "minecraft:wheat", "states": {"growth": 7},
                                "reachable": True})

    def test_find_blocks_skips_hidden_blocks_and_sorts_by_distance(self):
        stone = Block("minecraft:stone")
        ore = Block("minecraft:diamond_ore")
        blocks = {(3, 64, 0): ore, (1, 64, 0): ore}
        # A buried ore: every neighbour solid.
        buried = (0, 60, 5)
        blocks[buried] = ore
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            blocks[(buried[0] + dx, buried[1] + dy, buried[2] + dz)] = stone
        found = world(blocks).find_blocks(BOT["identityId"], "minecraft:diamond_ore", 10)
        self.assertEqual([(entry["x"], entry["y"], entry["z"]) for entry in found], [(1, 64, 0), (3, 64, 0)])
        self.assertEqual(len(world(blocks).find_blocks(BOT["identityId"], "minecraft:diamond_ore", 1)), 1)


    def test_blocks_lists_blocks_seen_through_leaves_glass_and_partial_shapes(self):
        # BOT-030: what touches a block light passes is listed; aiming still stops at it (BOT-028).
        log = Block("minecraft:oak_log")
        for cover in ("minecraft:oak_leaves", "minecraft:glass", "minecraft:oak_slab", "minecraft:oak_fence",
                      "minecraft:ice", "minecraft:short_grass"):
            blocks = {(0, 64, 3): log}
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                blocks[(dx, 64 + dy, 3 + dz)] = Block(cover)
            found = world(blocks).find_blocks(BOT["identityId"], "minecraft:oak_log", 10)
            self.assertEqual([(entry["x"], entry["y"], entry["z"]) for entry in found], [(0, 64, 3)], cover)
            plant = cover == "minecraft:short_grass"
            self.assertEqual(found[0]["reachable"], plant, cover)
            info = world(blocks).block_info(BOT["identityId"], [0, 64, 3])
            self.assertEqual(info["reachable"], plant, cover)
            if not plant:
                self.assertEqual((info["reachCode"], info["obstruction"]),
                                 ("blocked", {"x": 0, "y": 64, "z": 2, "type": cover}), cover)

    def test_reachable_is_false_past_six_blocks_and_for_air(self):
        blocks = {(0, 65, 6): Block("minecraft:oak_log"), (0, 65, 7): Block("minecraft:oak_log")}
        found = world(blocks).find_blocks(BOT["identityId"], "minecraft:oak_log", 10, within(12))
        self.assertEqual([(entry["z"], entry["reachable"]) for entry in found], [(6, True), (7, False)])
        far = world(blocks).block_info(BOT["identityId"], [0, 65, 7])
        self.assertEqual((far["reachable"], far["reachCode"]), (False, "out_of_reach"))
        self.assertNotIn("obstruction", far)
        # A side touching the 6-block limit, with every aimed point just past it, is out of reach, not blocked
        # (found at exactly 6.0 on BDS, 2026-11-02).
        edge = world({(0, 65, 6): Block("minecraft:oak_log")}, position=(0.5, 64.0, 0.0)).block_info(
            BOT["identityId"], [0, 65, 6])
        self.assertEqual((edge["reachable"], edge["reachCode"]), (False, "out_of_reach"))
        self.assertNotIn("obstruction", edge)
        air = world(blocks).block_info(BOT["identityId"], [0, 65, 2])
        self.assertEqual((air["reachable"], air["reachCode"]), (False, "not_a_target"))

    def test_a_block_around_the_eye_is_blocked_and_says_so(self):
        # The Bot's head is in the target cell: no side faces the eye, so there is nothing to aim at.
        target = {(0, 65, 0): Block("minecraft:oak_log")}
        info = world(target, position=(0.5, 64.0, 0.0)).block_info(BOT["identityId"], [0, 65, 0])
        self.assertEqual((info["reachable"], info["reachCode"]), (False, "blocked"))
        self.assertNotIn("obstruction", info)
        with self.assertRaisesRegex(ValueError, "overlaps the Bot's eye"):
            world(target, position=(0.5, 64.0, 0.0)).resolve_mining(
                BOT["identityId"], {"coordinates": [0, 65, 0]}, None)

    def test_find_blocks_stops_early_but_keeps_the_nearest_matches(self):
        ore = Block("minecraft:diamond_ore")
        blocks = {(x, 64, 0): ore for x in range(-6, 7) if x}
        reads = []
        dimension_get = Dimension.get_block_at

        def counting(self, x, y, z):
            reads.append((x, y, z))
            return dimension_get(self, x, y, z)

        Dimension.get_block_at = counting
        try:
            found = world(blocks).find_blocks(BOT["identityId"], "minecraft:diamond_ore", 2, within(12))
        finally:
            Dimension.get_block_at = dimension_get
        self.assertEqual(sorted((entry["x"], entry["distance"]) for entry in found), [(-1, 1.1), (1, 1.1)])
        self.assertLess(len(reads), 2000)  # a full radius-12 scan reads over 7000 cells

    def test_a_sphere_area_scans_its_sphere_not_its_bounding_box(self):
        ore = Block("minecraft:diamond_ore")
        blocks = {(0, 64, 5): ore}
        considered = []
        contains = areas.contains

        def counting(area, cell):
            considered.append(cell)
            return contains(area, cell)

        areas.contains = counting
        try:
            found = world(blocks).find_blocks(BOT["identityId"], "minecraft:diamond_ore", 10, within(6))
        finally:
            areas.contains = contains
        self.assertEqual([entry["z"] for entry in found], [5])
        # The old bounding-box radius-12 scan checked 8,925 cells; the radius-6 sphere checks 1,357.
        self.assertLess(len(considered), 2000)

    def test_an_entity_behind_the_block_is_not_the_target_and_mushroom_stems_hide_ores(self):
        log = {(0, 65, 2): Block("minecraft:oak_log")}
        cow = actor(9, "minecraft:cow", 0.5, 65.0, 2.4)  # past the log face (1.5) but before its centre (2.0)
        self.assertEqual(world(log, [cow]).target(BOT["identityId"])["kind"], "block")
        ore = Block("minecraft:diamond_ore")
        stem = Block("minecraft:mushroom_stem")
        blocks = {(0, 60, 5): ore}
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            blocks[(dx, 60 + dy, 5 + dz)] = stem
        self.assertEqual(world(blocks).find_blocks(BOT["identityId"], "minecraft:diamond_ore", 10), [])

    def test_rafts_and_wood_boats_are_standable_and_coordinates_stay_in_the_world(self):
        from endstone_endbot.world import _standable_half_width

        for kind in ("minecraft:oak_boat", "minecraft:bamboo_raft", "minecraft:cherry_chest_boat", "minecraft:boat"):
            self.assertEqual(_standable_half_width(kind), 0.7, kind)
        self.assertIsNone(_standable_half_width("minecraft:cow"))
        for coordinates in ([30_000_001, 64, 0], [float("inf"), 64, 0], [1e308, 64, 0]):
            with self.assertRaisesRegex(ValueError, "within the world"):
                world({}).block_info(BOT["identityId"], coordinates)


class Control:
    def request(self, method, **params):
        return BOT


class FakeQueries:
    def target(self, identity):
        return {"kind": "entity", "block": None, "distance": 2.0,
                "entity": {"runtimeId": "9", "type": "minecraft:cow"}}

    def block_info(self, identity, coordinates):
        self.coordinates = coordinates
        return {"x": 0, "y": 63, "z": 0, "type": "minecraft:wheat", "states": {"growth": 7}}

    def find_blocks(self, identity, block_type, limit, area=None):
        self.search = (block_type, limit, area)
        return [{"x": 1, "y": 64, "z": 0, "distance": 1.2}]

    def resolve_area(self, identity, area):
        from endbot_core.areas import resolve_area

        self.resolved = area
        return resolve_area(area, [10.5, 64.0, 10.5])


def sphere(radius, at=None):
    return {"shape": "sphere", "radius": radius, **({} if at is None else {"at": at})}


RELATIVE_FEET = [("relative", 0.0), ("relative", -1.0), ("relative", 0.0)]


class QueryCommandTests(unittest.TestCase):
    def test_parsing(self):
        self.assertEqual(parse_command(["Alice", "blocks", "OAK_LOG", "limit", "3"]).parameters,
                         {"type": "minecraft:oak_log", "limit": 3})
        self.assertEqual(parse_command(["Alice", "blocks", "oak_log", "within", "16"]).parameters,
                         {"type": "minecraft:oak_log", "limit": 10, "area": {"within": sphere(16.0), "except": []}})
        self.assertEqual(
            parse_command(["Alice", "blocks", "oak_log", "within", "4", "of", "~", "~10", "~", "limit", "4"])
            .parameters,
            {"type": "minecraft:oak_log", "limit": 4,
             "area": {"within": sphere(4.0, [("relative", 0.0), ("relative", 10.0), ("relative", 0.0)]),
                      "except": []}})
        # Clauses go in any order; except alone narrows the default sphere.
        self.assertEqual(parse_command(["Alice", "blocks", "oak_log", "except", "~", "~-1", "~", "limit", "2"])
                         .parameters,
                         {"type": "minecraft:oak_log", "limit": 2,
                          "area": {"within": None, "except": [{"shape": "cell", "at": RELATIVE_FEET}]}})
        for arguments in (["blocks"], ["blocks", "oak_log", "within", "17"], ["blocks", "oak_log", "within"],
                          ["blocks", "oak_log", "within", "1", "2"],
                          ["blocks", "oak_log", "within", "1", "within", "2"],
                          ["blocks", "oak_log", "limit", "2", "limit", "3"], ["blocks", "oak_log", "limit", "65"],
                          ["block", "1", "2"], ["target", "x"]):
            with self.subTest(arguments=arguments), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", *arguments])

    def test_the_removed_blocks_forms_name_the_new_syntax(self):
        for arguments in (["blocks", "oak_log", "radius", "12"], ["blocks", "oak_log", "at", "1", "2", "3"],
                          ["blocks", "oak_log", "radius", "5", "at", "~", "~10", "~"]):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(CommandSyntaxError, "within <r>"):
                parse_command(["Alice", *arguments])

    def test_replies_and_data(self):
        queries = FakeQueries()
        service = PlainCommandService(Control(), queries)
        target = service.execute(["Alice", "target"])
        self.assertEqual(target.messages, ("Endbot: Alice: looking at cow @9 (2.0m)",))
        self.assertEqual(target.data["entity"]["runtimeId"], "9")
        block = service.execute(["Alice", "block", "~", "~-1", "~"])
        self.assertEqual(block.messages, ("Endbot: Alice: block at 0 63 0: wheat [growth=7]",))
        self.assertEqual(block.data["states"], {"growth": 7})
        found = service.execute(["Alice", "blocks", "oak_log"])
        self.assertEqual(queries.search, ("minecraft:oak_log", 10, None))
        self.assertEqual(found.data["radius"], 8)
        # An area resolves its ~ against the Bot when the command is accepted.
        found = service.execute(["Alice", "blocks", "oak_log", "within", "12", "except", "~", "~-1", "~"])
        self.assertEqual(queries.search, ("minecraft:oak_log", 10, {
            "within": {"shape": "sphere", "radius": 12.0, "at": [10.5, 64.0, 10.5]},
            "except": [{"shape": "cell", "at": [10, 63, 10]}]}))
        self.assertEqual(found.data["area"], "within 12 except ~ ~-1 ~")
        self.assertEqual(found.messages, ("Endbot: Alice: oak_log: 1 64 0 (1.2m)",))
        self.assertEqual(found.data["blocks"][0]["x"], 1)
        # A fully absolute area needs no world call to resolve.
        queries.resolved = None
        service.execute(["Alice", "blocks", "oak_log", "within", "0", "60", "0", "4", "66", "4"])
        self.assertIsNone(queries.resolved)
        self.assertEqual(queries.search[2]["within"], {"shape": "box", "from": [0, 60, 0], "to": [4, 66, 4]})
        queries.find_blocks = lambda *args: []
        none = service.execute(["Alice", "blocks", "oak_log", "within", "3"])
        self.assertEqual(none.messages, ("Endbot: Alice: no exposed oak_log in the area",))

    def test_block_and_blocks_replies_say_what_is_in_reach(self):
        queries = FakeQueries()
        service = PlainCommandService(Control(), queries)
        cover = {"x": 0, "y": 64, "z": 2, "type": "minecraft:oak_leaves"}
        for reach, note in (({"reachable": True}, "in reach"),
                            ({"reachable": False, "reachCode": "out_of_reach"}, "out of reach"),
                            ({"reachable": False, "reachCode": "blocked", "obstruction": cover},
                             "blocked by oak_leaves at 0 64 2")):
            queries.block_info = lambda identity, coordinates, reach=reach: {
                "x": 0, "y": 64, "z": 3, "type": "minecraft:oak_log", "states": {}, **reach}
            block = service.execute(["Alice", "block", "0", "64", "3"])
            self.assertEqual(strip_colors(block.messages[0]), f"Endbot: Alice: block at 0 64 3: oak_log ({note})")
        queries.find_blocks = lambda *args, **kwargs: [{"x": 1, "y": 64, "z": 0, "distance": 1.2, "reachable": True},
                                                       {"x": 9, "y": 64, "z": 0, "distance": 9.0, "reachable": False}]
        found = service.execute(["Alice", "blocks", "oak_log"])
        self.assertEqual(strip_colors(found.messages[0]),
                         "Endbot: Alice: oak_log: 1 64 0 (1.2m, in reach), 9 64 0 (9.0m)")


if __name__ == "__main__":
    unittest.main()


class FeedbackTests(unittest.TestCase):
    def test_compact_relative_coordinates_split_like_vanilla(self):
        for arguments, expected in (
            (["block", "~~-1~"], [("relative", 0.0), ("relative", -1.0), ("relative", 0.0)]),
            (["block", "~1~", "~-2.5"], [("relative", 1.0), ("relative", 0.0), ("relative", -2.5)]),
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(parse_command(["Alice", *arguments]).parameters["coordinates"], expected)
        self.assertEqual(parse_command(["Alice", "tp", "~~1~"]).parameters["coordinates"],
                         [("relative", 0.0), ("relative", 1.0), ("relative", 0.0)])

    def test_item_summary_reports_durability_only_for_damageable_items(self):
        from endstone_endbot.inventory_sync import item_summary

        pickaxe = SimpleNamespace(type=SimpleNamespace(id="minecraft:iron_pickaxe", max_durability=250), amount=1,
                                  item_meta=SimpleNamespace(damage=40))
        self.assertEqual(item_summary(pickaxe)["durability"], {"remaining": 210, "max": 250})
        stone = SimpleNamespace(type=SimpleNamespace(id="minecraft:stone", max_durability=0), amount=3, item_meta=None)
        self.assertNotIn("durability", item_summary(stone))
        self.assertNotIn("efficiency", item_summary(pickaxe))  # a meta without enchantment reads stays plain

    def test_item_summary_reports_tool_choice_enchantments(self):
        from endstone_endbot.inventory_sync import item_summary

        def meta(levels):
            return SimpleNamespace(damage=0, get_enchant_level=lambda key: levels.get(key, 0))

        tool = SimpleNamespace(id="minecraft:diamond_pickaxe", max_durability=1561)
        enchanted = SimpleNamespace(type=tool, amount=1, item_meta=meta({"minecraft:efficiency": 3}))
        self.assertEqual(item_summary(enchanted)["efficiency"], 3)
        plain = SimpleNamespace(type=tool, amount=1, item_meta=meta({"minecraft:unbreaking": 2}))
        self.assertNotIn("efficiency", item_summary(plain))
        self.assertNotIn("silkTouch", item_summary(plain))
        self.assertNotIn("fortune", item_summary(plain))
        silky = SimpleNamespace(type=tool, amount=1, item_meta=meta({"minecraft:silk_touch": 1}))
        self.assertEqual(item_summary(silky)["silkTouch"], 1)
        lucky = SimpleNamespace(type=tool, amount=1, item_meta=meta({"minecraft:fortune": 3}))
        self.assertEqual(item_summary(lucky)["fortune"], 3)

        def broken(key):
            raise RuntimeError("unreadable enchantment")

        odd = SimpleNamespace(type=tool, amount=1, item_meta=SimpleNamespace(damage=0, get_enchant_level=broken))
        self.assertEqual(item_summary(odd)["durability"], {"remaining": 1561, "max": 1561})

    def test_entity_details_and_hotbar_items(self):
        class Control:
            def __init__(self):
                self.calls = []

            def request(self, method, **params):
                self.calls.append((method, params))
                if method == "entities":
                    return {**BOT, "entities": [{"runtimeId": "9", "type": "minecraft:cow", "distance": 2.0}]}
                if method == "hotbar":
                    return {**BOT, "selectedHotbarSlot": 2}
                return BOT

        class World:
            def describe_entities(self, identity, ids):
                return {"9": {"position": {"x": 1.0, "y": 64.0, "z": 2.5}, "health": 8.0, "maxHealth": 10.0,
                              "nameTag": "Bessie"}}

            def inventory(self, name, identity=None):
                return {"name": "Alice", "slots": [
                    {"slot": "2", "name": "minecraft:iron_pickaxe", "count": 1,
                     "durability": {"remaining": 210, "max": 250}},
                    {"slot": "12", "name": "minecraft:stone", "count": 3}]}

        control = Control()
        service = PlainCommandService(control, World())
        result = service.execute(["Alice", "entity", "@cow"])
        self.assertEqual(result.messages,
                         ("Endbot: Alice: cow @9 | 2.0m | 1.0 64.0 2.5 | health 8/10 | named Bessie",))
        self.assertEqual(control.calls[-1], ("entities", {"name": "Alice", "type": "minecraft:cow"}))
        self.assertEqual(result.data["entity"]["nameTag"], "Bessie")
        hotbar = service.execute(["Alice", "hotbar"])
        self.assertEqual(hotbar.messages, ("Endbot: Alice: hotbar slot 2: 2: iron_pickaxe x1 (210/250)",))
        inventory = service.execute(["Alice", "inventory"])
        self.assertIn("iron_pickaxe x1 (210/250)", inventory.messages[0])

    def test_recipe_reply_has_one_line_per_recipe_and_the_query_data(self):
        recipes = {
            "minecraft:iron_pickaxe": {
                "item": "minecraft:iron_pickaxe",
                "crafting": [{
                    "makes": 1,
                    "table": True,
                    "ingredients": [
                        {"item": "minecraft:iron_ingot", "count": 3},
                        {"item": "minecraft:stick", "count": 2},
                    ],
                }],
                "smelting": [],
            },
            "minecraft:iron_ingot": {
                "item": "minecraft:iron_ingot",
                "crafting": [],
                "smelting": [
                    {"block": "furnace", "input": {"item": "minecraft:raw_iron"}, "makes": 1},
                    {"block": "blast_furnace", "input": {"item": "minecraft:raw_iron"}, "makes": 1},
                ],
            },
            "minecraft:stick": {
                "item": "minecraft:stick",
                "crafting": [{
                    "makes": 4,
                    "table": False,
                    "ingredients": [{
                        "tag": "minecraft:planks", "count": 2, "items": ["minecraft:oak_planks"], "more": 0,
                    }],
                }],
                "smelting": [],
            },
        }

        class Control:
            def __init__(self):
                self.calls = []

            def request(self, method, **params):
                self.calls.append((method, params))
                if method == "recipe":
                    return {**BOT, "recipe": recipes.get(params["item"], {
                        "item": params["item"], "crafting": [], "smelting": []})}
                return BOT

        control = Control()
        service = PlainCommandService(control)
        pickaxe = service.execute(["Alice", "recipe", "Iron_Pickaxe"])
        self.assertEqual(control.calls[0], ("recipe", {"name": "Alice", "item": "minecraft:iron_pickaxe"}))
        self.assertEqual(pickaxe.data, recipes["minecraft:iron_pickaxe"])
        self.assertEqual(pickaxe.messages,
                         ("Endbot: Alice: iron_pickaxe: 3 iron_ingot + 2 stick (table) -> 1",))
        ingot = service.execute(["Alice", "recipe", "iron_ingot"])
        self.assertEqual(ingot.messages, (
            "Endbot: Alice: smelt raw_iron in furnace -> 1 iron_ingot",
            "Endbot: Alice: smelt raw_iron in blast_furnace -> 1 iron_ingot",
        ))
        self.assertEqual(service.execute(["Alice", "recipe", "stick"]).messages,
                         ("Endbot: Alice: stick: 2 any planks -> 4",))
        self.assertEqual(service.execute(["Alice", "recipe", "diamond"]).messages,
                         ("Endbot: Alice: diamond: no recipe",))

        class Japanese:
            language = "ja"

        japanese = service.execute(["Alice", "recipe", "iron_pickaxe"], Japanese()).messages[0]
        self.assertIn("2 stick (作業台) -> 1", japanese)


class SelectorTests(unittest.TestCase):
    def test_target_forms_parse_alike(self):
        cases = {
            ("interact",): {"crosshair": True},
            ("interact", "@cow"): {"entity": "type", "type": "minecraft:cow"},
            ("interact", "@9"): {"entity": "id", "runtimeId": "9"},
            ("interact", "@nearest"): {"entity": "nearest"},
            ("interact", "Chest"): {"blockType": "minecraft:chest"},
            ("attack", "@zombie"): {"entity": "type", "type": "minecraft:zombie"},
            ("destroy", "oak_log"): {"blockType": "minecraft:oak_log"},
            ("entity", "@cow"): {"entity": "type", "type": "minecraft:cow"},
        }
        for arguments, parameters in cases.items():
            with self.subTest(arguments=arguments):
                self.assertEqual(parse_command(["Alice", *arguments]).parameters, parameters)
        self.assertNotIn("face", parse_command(["Alice", "interact", "1", "64", "2"]).parameters)
        self.assertEqual(parse_command(["Alice", "attack"]).operation, "action")

    def test_mining_takes_a_block_beside_water_or_lava_last(self):
        log = Block("minecraft:oak_log")
        for liquid in ("water", "flowing_water", "lava"):
            for side in ((1, 65, 3), (0, 64, 3), (0, 66, 3), (0, 65, 4)):
                blocks = {(0, 65, 3): log, (-3, 65, 3): log, side: Block(f"minecraft:{liquid}")}
                with self.subTest(liquid=liquid, side=side):
                    there = world(blocks)
                    target = (BOT["identityId"], "minecraft:oak_log", 6.0)
                    self.assertEqual(there.reachable_block(*target), [0, 65, 3])
                    self.assertEqual(there.reachable_block(*target, dry=True), [-3, 65, 3])
                    self.assertEqual({(row["x"], row["besideLiquid"]) for row in there.find_blocks(
                        BOT["identityId"], "minecraft:oak_log", 64)}, {(0, True), (-3, False)})
        only = world({(0, 65, 3): log, (1, 65, 3): Block("minecraft:water")})
        self.assertEqual(only.reachable_block(BOT["identityId"], "minecraft:oak_log", 6.0, dry=True), [0, 65, 3])

    def test_mining_finds_a_dry_block_behind_a_full_list_of_wet_ones(self):
        # A pond one block deep with a dirt bed: more wet dirt than the nearest-first list holds.
        cells = [(x, z) for x in range(-6, 7) for z in range(-6, 7) if (x, z) != (0, 0)]
        blocks = {**{(x, 62, z): Block("minecraft:dirt") for x, z in cells},
                  **{(x, 63, z): Block("minecraft:water") for x, z in cells},
                  (0, 63, 0): Block("minecraft:stone")}
        target = (BOT["identityId"], "minecraft:dirt", 6.0)
        self.assertEqual(world(blocks).reachable_block(*target, dry=True)[1], 62)  # only wet ones: still mined
        blocks[(0, 65, 6)] = Block("minecraft:dirt")
        self.assertEqual(world(blocks).reachable_block(*target, dry=True), [0, 65, 6])
        self.assertEqual(world(blocks).reachable_block(*target)[1], 62)
        self.assertEqual(len(world(blocks).find_blocks(BOT["identityId"], "minecraft:dirt", 64)), 64)
        area = {"within": None, "except": [{"shape": "box", "from": [0, 65, 6], "to": [0, 65, 6]}]}
        self.assertEqual(world(blocks).reachable_block(*target, area=area, dry=True)[1], 62)

    def test_reachable_block_needs_line_of_sight_and_known_types(self):
        from endbot_core.i18n import LocalizedError

        log = Block("minecraft:oak_log")
        stone = Block("minecraft:stone")
        # A log 3 blocks ahead at eye level is visible; a second one behind it is not chosen first.
        blocks = {(0, 65, 3): log, (0, 65, 5): log}
        self.assertEqual(world(blocks).reachable_block(BOT["identityId"], "minecraft:oak_log", 5.0), [0, 65, 3])
        # Walled off by stone in between: no visible log.
        walled = {(0, 65, 3): log, (0, 65, 2): stone, (1, 65, 2): stone, (-1, 65, 2): stone,
                  (0, 66, 2): stone, (0, 64, 2): stone}
        with self.assertRaises(LocalizedError):
            world(walled).reachable_block(BOT["identityId"], "minecraft:oak_log", 5.0)
        with self.assertRaisesRegex(ValueError, "Unknown block type"):
            world(blocks).find_blocks(BOT["identityId"], "minecraft:start", 10)

    def test_reachable_furnace_types_include_their_lit_form_and_pick_the_nearest(self):
        for kind in ("furnace", "blast_furnace", "smoker"):
            with self.subTest(kind=kind):
                blocks = {(0, 65, 3): Block(f"minecraft:lit_{kind}")}
                self.assertEqual(world(blocks).reachable_block(BOT["identityId"], f"minecraft:{kind}", 5.0,
                                                               container=True), [0, 65, 3])
                blocks = {(0, 65, 3): Block(f"minecraft:{kind}")}
                self.assertEqual(world(blocks).reachable_block(BOT["identityId"], f"minecraft:lit_{kind}", 5.0,
                                                               container=True), [0, 65, 3])
        blocks = {(1, 65, 2): Block("minecraft:lit_furnace"), (0, 65, 5): Block("minecraft:furnace")}
        self.assertEqual(world(blocks).reachable_block(BOT["identityId"], "minecraft:furnace", 6.0, container=True),
                         [1, 65, 2])
        # Destroying names an exact block: an unlit furnace is never answered by a nearer burning one.
        self.assertEqual(world(blocks).reachable_block(BOT["identityId"], "minecraft:furnace", 6.0), [0, 65, 5])

    def test_sight_passes_grass_and_sees_a_partly_hidden_side(self):
        log = Block("minecraft:oak_log")
        # A log at foot level two blocks ahead; the line from the eyes crosses short grass.
        grassy = {(0, 64, 3): log, (0, 64, 2): Block("minecraft:short_grass")}
        self.assertEqual(world(grassy).reachable_block(BOT["identityId"], "minecraft:oak_log", 5.0), [0, 64, 3])
        target = world(grassy).resolve_mining(BOT["identityId"], {"coordinates": [0, 64, 3]}, None)
        self.assertEqual((target["blockPosition"], target["face"]), ([0, 64, 3], 2))
        # Leaves hide the centre of every facing side, but a corner of the north side shows.
        leafy = {(-2, 65, 4): log, (-1, 65, 3): Block("minecraft:oak_leaves")}
        self.assertEqual(world(leafy).reachable_block(BOT["identityId"], "minecraft:oak_log", 5.0), [-2, 65, 4])
        target = world(leafy).resolve_mining(BOT["identityId"], {"coordinates": [-2, 65, 4]}, None)
        self.assertEqual(target["face"], 2)
        # Leaves are not see-through: a log boxed in by them stays hidden.
        boxed = {(0, 65, 3): log, **{(dx, 65 + dy, 3 + dz): Block("minecraft:oak_leaves")
                                     for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, -1))}}
        with self.assertRaisesRegex(ValueError, "blocked"):
            world(boxed).resolve_mining(BOT["identityId"], {"coordinates": [0, 65, 3]}, None)

    def test_interaction_face_defaults_toward_the_bot(self):
        w = world({(0, 64, 3): Block("minecraft:chest")})
        interaction = w.resolve_interaction(BOT["identityId"], {"coordinates": [0, 64, 3]}, None)
        self.assertEqual(interaction["face"], 2)  # north faces the Bot at z=0.5


class SelectorCommandTests(unittest.TestCase):
    class Control:
        def __init__(self):
            self.calls = []

        def request(self, method, **params):
            self.calls.append((method, params))
            if method in {"interactEntity", "attackEntity"}:
                return {**BOT, "entity": {"runtimeId": "9", "type": "minecraft:zombie", "distance": 2.0}}
            return BOT

    class World:
        def __init__(self, seen):
            self.seen = seen

        def target(self, identity):
            return self.seen

        def entity_sight(self, identities):
            return {identity: ["9", "12"] for identity in identities}

        def reachable_block(self, identity, block_type, reach):
            self.reach = (block_type, reach)
            return [1, 64, 2]

        def resolve_interaction(self, identity, parameters, sender):
            self.interaction = parameters
            return {"blockPosition": [1, 64, 2], "blockRuntimeId": 3, "face": parameters.get("face", 2)}

        def resolve_mining(self, identity, parameters, sender):
            self.mining = parameters
            return {"blockPosition": [1, 64, 2], "blockRuntimeId": 3, "blockName": "minecraft:oak_log", "face": 2,
                    "yaw": 0.0, "pitch": 0.0, "dimension": "Overworld"}

    def test_attack_entity_and_crosshair_interact(self):
        control = self.Control()
        entity_view = {"kind": "entity", "entity": {"runtimeId": "9", "type": "minecraft:cow"}, "block": None,
                       "distance": 2.0}
        service = PlainCommandService(control, self.World(entity_view))
        self.assertEqual(service.execute(["Alice", "attack", "@zombie"]).messages,
                         ("Endbot: Alice: attack on zombie @9 requested",))
        # #306 B3: a chosen entity goes with what the Bot sees; the crosshair's own ray needs no second check.
        self.assertEqual(control.calls[-1], ("attackEntity", {"name": "Alice", "type": "minecraft:zombie",
                                                              "visible": ["9", "12"]}))
        service.execute(["Alice", "interact", "@9"])
        self.assertEqual(control.calls[-1], ("interactEntity", {"name": "Alice", "runtimeId": "9",
                                                                "visible": ["9", "12"]}))
        service.execute(["Alice", "interact"])
        self.assertEqual(control.calls[-1], ("interactEntity", {"name": "Alice", "runtimeId": "9"}))
        # Without a world nothing can be checked, and the action goes out as before.
        PlainCommandService(control).execute(["Alice", "attack", "@zombie"])
        self.assertEqual(control.calls[-1], ("attackEntity", {"name": "Alice", "type": "minecraft:zombie"}))

    def test_an_attack_without_a_target_goes_with_what_the_bot_sees(self):
        # #306 B3: it picks its entity in the runtime, so a single one takes the list too. No other action does.
        control = self.Control()
        service = PlainCommandService(control, self.World(None))
        for arguments, mode in ((["attack"], {"mode": "once"}), (["attack", "continuous"], {"mode": "continuous"}),
                                (["attack", "interval", "5"], {"mode": "interval", "intervalTicks": 5})):
            with self.subTest(arguments=arguments):
                self.assertTrue(service.execute(["Alice", *arguments]).accepted)
                self.assertEqual(control.calls[-1], ("action", {"name": "Alice", "action": "attack", **mode,
                                                                "visible": ["9", "12"]}))
        for arguments in (["attack", "stop"], ["jump"], ["jump", "continuous"], ["use"], ["use", "continuous"]):
            with self.subTest(arguments=arguments):
                service.execute(["Alice", *arguments])
                self.assertEqual(control.calls[-1][0], "action")
                self.assertNotIn("visible", control.calls[-1][1])
        # Without a world nothing can be checked, and the attack goes out as before.
        PlainCommandService(control).execute(["Alice", "attack"])
        self.assertEqual(control.calls[-1], ("action", {"name": "Alice", "action": "attack", "mode": "once"}))

    def test_an_entity_behind_a_block_is_refused_as_blocked(self):
        from endbot_core.control import RuntimeControlError

        class Hidden(self.Control):
            def request(self, method, **params):
                if method in {"interactEntity", "attackEntity"}:
                    self.calls.append((method, params))
                    raise RuntimeControlError("blocked", "Target is blocked by another block")
                return super().request(method, **params)

        for operation in ("attack", "interact"):
            for lang, text in (("en", "Target is blocked by another block"),
                               ("ja", "対象がほかのブロックにさえぎられています")):
                with self.subTest(operation=operation, lang=lang):
                    service = PlainCommandService(Hidden(), self.World(None))
                    sender = None if lang == "en" else SimpleNamespace(language="ja")
                    result = service.execute(["Alice", operation, "@zombie"], sender)
                    self.assertFalse(result.accepted)
                    self.assertEqual(result.code, "blocked")
                    self.assertIn(text, strip_colors(result.messages[0]))

    def test_a_bot_the_world_does_not_hold_cannot_start_an_entity_action(self):
        class Empty(self.World):
            def entity_sight(self, identities):
                return {}

        control = self.Control()
        for arguments in (["attack", "@zombie"], ["interact", "@9"], ["attack", "@zombie", "continuous"],
                          ["attack"], ["attack", "continuous"]):
            with self.subTest(arguments=arguments):
                result = PlainCommandService(control, Empty(None)).execute(["Alice", *arguments])
                self.assertFalse(result.accepted)
                self.assertIn("Bot is not present in the world", strip_colors(result.messages[0]))
        self.assertFalse([call for call in control.calls if call[0] in {"attackEntity", "interactEntity", "action"}])
        block_view = {"kind": "block", "entity": None, "distance": 2.0,
                      "block": {"x": 1, "y": 64, "z": 2, "face": "up", "type": "minecraft:chest"}}
        world_view = self.World(block_view)
        PlainCommandService(control, world_view).execute(["Alice", "interact"])
        self.assertEqual(world_view.interaction, {"coordinates": [1, 64, 2], "face": 1})

    def test_block_types_resolve_the_nearest_visible_block(self):
        control, world_view = self.Control(), self.World(None)
        service = PlainCommandService(control, world_view)
        service.execute(["Alice", "interact", "chest"])
        self.assertEqual(world_view.reach, ("minecraft:chest", 6.0))
        self.assertEqual(world_view.interaction, {"coordinates": [1, 64, 2]})
        service.execute(["Alice", "destroy", "oak_log"])
        self.assertEqual(world_view.reach, ("minecraft:oak_log", 6.0))
        self.assertEqual(world_view.mining, {"coordinates": [1, 64, 2]})


class RepetitionTests(unittest.TestCase):
    def test_targeted_repetition_and_strict_at(self):
        from endbot_core.commands import CommandSyntaxError

        attack = parse_command(["Alice", "attack", "@zombie", "interval", "20", "for", "200"])
        self.assertEqual(attack.operation, "action")
        self.assertEqual(attack.parameters, {"action": "attack", "mode": "interval", "intervalTicks": 20,
                                             "durationTicks": 200, "target": {"type": "minecraft:zombie"}})
        feed = parse_command(["Alice", "interact", "@cow", "count", "5"])
        self.assertEqual((feed.parameters["mode"], feed.parameters["count"], feed.parameters["target"]),
                         ("continuous", 5, {"type": "minecraft:cow"}))
        self.assertEqual(parse_command(["Alice", "interact", "@nearest", "interval", "10"]).parameters["target"], {})
        self.assertEqual(parse_command(["Alice", "interact", "stop"]).parameters,
                         {"action": "interact", "mode": "stop"})
        mining = parse_command(["Alice", "destroy", "oak_log", "count", "10"])
        self.assertEqual(mining.parameters, {"mode": "continuous", "blockCount": 10, "blockType": "minecraft:oak_log"})
        self.assertEqual(parse_command(["Alice", "destroy", "oak_log", "continuous"]).parameters,
                         {"mode": "continuous", "blockType": "minecraft:oak_log"})
        self.assertIn("coordinates", parse_command(["Alice", "destroy", "~", "~-1", "~"]).parameters)
        # once and stop match the Luau table: one click, or stop the repeated action.
        once = parse_command(["Alice", "attack", "@cow", "once"])
        self.assertEqual((once.operation, once.parameters), ("attack", {"entity": "type", "type": "minecraft:cow"}))
        self.assertEqual(parse_command(["Alice", "attack", "@cow", "stop"]).parameters,
                         {"action": "attack", "mode": "stop"})
        for arguments in (["interact", "9"], ["entity", "cow"], ["attack", "@cow", "once", "count", "2"],
                          ["interact", "@cow", "count", "0"]):
            with self.subTest(arguments=arguments), self.assertRaises(CommandSyntaxError):
                parse_command(["Alice", *arguments])

    def test_status_shows_a_targeted_repetition_and_its_remaining_count(self):
        summary = PlainCommandService._timed_inputs_summary({"actions": {
            "interact": {"mode": "continuous", "intervalTicks": None, "target": {"type": "minecraft:cow"},
                         "remainingCount": 2},
            "jump": {"mode": "continuous", "intervalTicks": None}}})
        self.assertEqual(summary, "inputs: interact @cow continuous 2 left, jump continuous")
        self.assertIn("残り 2 回", PlainCommandService._timed_inputs_summary({"actions": {
            "attack": {"mode": "continuous", "target": {"runtimeId": "42"}, "remainingCount": 2}}}, "ja"))

    def test_repetition_reply_names_target_and_count(self):
        class Control:
            def request(self, method, **params):
                self.params = params
                return {**BOT, "connectionState": "online"}

        control = Control()
        result = PlainCommandService(control).execute(["Alice", "interact", "@cow", "interval", "20", "count", "3"])
        self.assertIn("interact @cow started every 20 ticks", result.messages[0])
        self.assertIn("up to 3 times", result.messages[0])
        self.assertEqual((control.params["target"], control.params["count"]), ({"type": "minecraft:cow"}, 3))
