"""Terrain snapshot classification, layout, chunk/height clipping, resumable reads and type caching."""

import sys
import types
import unittest
from types import SimpleNamespace

if "endstone.level" not in sys.modules:
    endstone = types.ModuleType("endstone")
    level = types.ModuleType("endstone.level")
    level.Location = type("Location", (), {})
    sys.modules["endstone"] = endstone
    sys.modules["endstone.level"] = level

from endstone_endbot.terrain import (
    HAZARD,
    LIQUID,
    MAX_READ_BLOCKS,
    OPEN,
    SOLID,
    UNKNOWN,
    TerrainReader,
    classify,
    measure_read_cost,
)


class FakeBlock:
    def __init__(self, dimension, block_type):
        self._dimension = dimension
        self._type = block_type

    @property
    def type(self):
        self._dimension.type_lookups += 1
        return self._type


class FakeDimension:
    def __init__(self, blocks=None, chunks=((0, 0),), name="Overworld"):
        self.blocks = dict(blocks or {})
        self.chunks = set(chunks)
        self.name = name
        self.reads = []
        self.type_lookups = 0

    @property
    def loaded_chunks(self):
        return [SimpleNamespace(x=x, z=z) for x, z in self.chunks]

    def get_block_at(self, x, y, z):
        self.reads.append((x, y, z))
        return FakeBlock(self, self.blocks.get((x, y, z), "minecraft:air"))


def chunks_covering(origin, size):
    ox, _, oz = origin
    dx, _, dz = size
    return {(x, z) for x in range(ox // 16, (ox + dx - 1) // 16 + 1)
            for z in range(oz // 16, (oz + dz - 1) // 16 + 1)}


def read_one_shot(dimension, origin, size):
    reader = TerrainReader(dimension, origin, size)
    report = reader.read(reader.total)
    if not report["complete"]:
        raise AssertionError("a budget of the total cell count did not finish a loaded snapshot")
    return report["snapshot"]


class TerrainClassificationTests(unittest.TestCase):
    def test_the_classification_table(self):
        cases = {
            "minecraft:air": OPEN,
            "minecraft:short_grass": OPEN,
            "minecraft:torch": OPEN,
            "minecraft:poppy": OPEN,
            "minecraft:snow_layer": OPEN,
            "minecraft:water": LIQUID,
            "minecraft:flowing_water": LIQUID,
            "minecraft:lava": HAZARD,
            "minecraft:flowing_lava": HAZARD,
            "minecraft:fire": HAZARD,
            "minecraft:soul_fire": HAZARD,
            "minecraft:magma": HAZARD,
            "minecraft:cactus": HAZARD,
            "minecraft:sweet_berry_bush": HAZARD,
            "minecraft:campfire": HAZARD,
            "minecraft:soul_campfire": HAZARD,
            "minecraft:wither_rose": HAZARD,
            "minecraft:powder_snow": HAZARD,
            "minecraft:stone": SOLID,
            "minecraft:endbot_unknown_block": SOLID,
            "minecraft:oak_slab": SOLID,
            "minecraft:oak_stairs": SOLID,
            "minecraft:oak_fence": SOLID,
            "minecraft:cobblestone_wall": SOLID,
            "minecraft:oak_door": SOLID,
            "minecraft:trapdoor": SOLID,
            "minecraft:oak_trapdoor": SOLID,
            "minecraft:fence_gate": SOLID,
            "minecraft:oak_fence_gate": SOLID,
        }
        for block_type, expected in cases.items():
            with self.subTest(block_type=block_type):
                self.assertEqual(classify(block_type), expected)


class TerrainReaderTests(unittest.TestCase):
    def test_the_index_layout_matches_the_snapshot_contract(self):
        layers = [
            [
                ["minecraft:air", "minecraft:stone", "minecraft:water"],
                ["minecraft:lava", "minecraft:air", "minecraft:stone"],
                ["minecraft:dirt", "minecraft:torch", "minecraft:cactus"],
            ],
            [
                ["minecraft:stone", "minecraft:stone", "minecraft:stone"],
                ["minecraft:air", "minecraft:air", "minecraft:air"],
                ["minecraft:water", "minecraft:lava", "minecraft:stone"],
            ],
            [
                ["minecraft:torch", "minecraft:torch", "minecraft:torch"],
                ["minecraft:cactus", "minecraft:water", "minecraft:stone"],
                ["minecraft:air", "minecraft:lava", "minecraft:stone"],
            ],
        ]
        blocks = {}
        for y, layer in enumerate(layers):
            for z, row in enumerate(layer):
                for x, block_type in enumerate(row):
                    if block_type != "minecraft:air":
                        blocks[(x, y, z)] = block_type
        snapshot = read_one_shot(FakeDimension(blocks), (0, 0, 0), (3, 3, 3))
        self.assertEqual(snapshot["origin"], (0, 0, 0))
        self.assertEqual(snapshot["size"], (3, 3, 3))
        self.assertEqual(snapshot["cells"], bytes([
            0, 1, 3, 2, 0, 1, 1, 0, 2,
            1, 1, 1, 0, 0, 0, 3, 2, 1,
            0, 0, 0, 2, 3, 1, 0, 2, 1,
        ]))

    def test_unloaded_chunks_stay_unknown_and_are_not_read(self):
        dimension = FakeDimension(chunks={(0, 0)})
        snapshot = read_one_shot(dimension, (14, 64, 0), (4, 1, 1))
        self.assertEqual(snapshot["cells"], bytes([OPEN, OPEN, UNKNOWN, UNKNOWN]))
        self.assertEqual(dimension.reads, [(14, 64, 0), (15, 64, 0)])

    def test_y_outside_the_dimension_height_stays_unknown_and_is_not_read(self):
        dimension = FakeDimension()
        low = read_one_shot(dimension, (0, -66, 0), (1, 4, 1))
        self.assertEqual(low["cells"], bytes([UNKNOWN, UNKNOWN, OPEN, OPEN]))
        self.assertEqual(dimension.reads, [(0, -64, 0), (0, -63, 0)])

        dimension = FakeDimension()
        high = read_one_shot(dimension, (0, 318, 0), (1, 4, 1))
        self.assertEqual(high["cells"], bytes([OPEN, OPEN, UNKNOWN, UNKNOWN]))
        self.assertEqual(dimension.reads, [(0, 318, 0), (0, 319, 0)])

    def test_the_box_is_clipped_to_the_dimension_and_volume_caps(self):
        reader = TerrainReader(FakeDimension(), (0, 0, 0), (200, 100, 200))
        self.assertEqual(reader.size, (129, 36, 129))
        self.assertEqual(reader.total, 129 * 36 * 129)
        self.assertLessEqual(reader.total, MAX_READ_BLOCKS)
        reader = TerrainReader(FakeDimension(), (0, 0, 0), (129, 32, 129))
        self.assertEqual(reader.size, (129, 32, 129))
        self.assertLessEqual(reader.total, MAX_READ_BLOCKS)

    def test_resumable_reading_equals_a_one_shot_read(self):
        origin, size = (-3, 62, -2), (5, 4, 5)
        blocks = {}
        for y in range(origin[1], origin[1] + size[1]):
            for z in range(origin[2], origin[2] + size[2]):
                for x in range(origin[0], origin[0] + size[0]):
                    value = (x * 3 + y * 5 + z * 7) % 17
                    if value in (0, 1):
                        blocks[(x, y, z)] = "minecraft:stone"
                    elif value == 2:
                        blocks[(x, y, z)] = "minecraft:water"
                    elif value == 3:
                        blocks[(x, y, z)] = "minecraft:cactus"
        chunks = chunks_covering(origin, size)
        one_shot = read_one_shot(FakeDimension(blocks, chunks), origin, size)

        dimension = FakeDimension(blocks, chunks)
        reader = TerrainReader(dimension, origin, size)
        reports = []
        while True:
            report = reader.read(7)
            reports.append(report)
            if report["complete"]:
                break
        self.assertEqual(report["snapshot"], one_shot)
        self.assertEqual((report["done"], report["total"]), (reader.total, reader.total))
        self.assertTrue(all(item["reads"] <= 7 for item in reports))
        self.assertTrue(all(type(item["elapsed_ns"]) is int and item["elapsed_ns"] >= 0 for item in reports))
        self.assertEqual([item["done"] for item in reports], sorted(item["done"] for item in reports))
        self.assertEqual(len(dimension.reads), reader.total)
        self.assertEqual(dimension.type_lookups, reader.total)

    def test_classification_is_cached_by_type_string(self):
        classify.cache_clear()
        size = (4, 2, 4)
        blocks = {(x, 64, z): "minecraft:stone" for x in range(4) for z in range(4) if (x + z) % 2 == 0}
        dimension = FakeDimension(blocks, chunks_covering((0, 64, 0), size))
        read_one_shot(dimension, (0, 64, 0), size)
        self.assertEqual(len(dimension.reads), 32)
        self.assertEqual(dimension.type_lookups, 32)  # every block's type is read once
        info = classify.cache_info()
        self.assertEqual((info.misses, info.hits), (2, 30))  # only air and stone are classified

    def test_measure_read_cost_reads_the_requested_number_of_blocks(self):
        dimension = FakeDimension()
        cost = measure_read_cost(dimension, (0, 64, 0), 17)
        self.assertEqual(len(dimension.reads), 17)
        self.assertEqual(dimension.type_lookups, 17)
        self.assertGreaterEqual(cost, 0.0)


if __name__ == "__main__":
    unittest.main()
