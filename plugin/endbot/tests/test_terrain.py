"""Terrain snapshots, their tick-sliced read service and their compressed wire codec."""

import base64
import random
import sys
import types
import unittest
import zlib
from types import SimpleNamespace

if "endstone.level" not in sys.modules:
    endstone = types.ModuleType("endstone")
    level = types.ModuleType("endstone.level")
    level.Location = type("Location", (), {})
    sys.modules["endstone"] = endstone
    sys.modules["endstone.level"] = level

from endbot_core.link import MAX_FRAME_BYTES, LinkError, encode
from endbot_core.terrain_wire import (
    MAX_CELLS,
    MAX_ENCODED_CHARS,
    decode_cells,
    decode_snapshot,
    encode_snapshot,
)

from endstone_endbot.terrain import (
    HAZARD,
    LIQUID,
    MAX_READ_BLOCKS,
    OPEN,
    SOLID,
    TALL_SOLID,
    UNKNOWN,
    TerrainReader,
    classify,
    measure_read_cost,
)
from endstone_endbot.terrain_reads import TerrainReadService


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


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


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
            "minecraft:oak_fence": TALL_SOLID,
            "minecraft:cobblestone_wall": TALL_SOLID,
            "minecraft:oak_door": SOLID,
            "minecraft:trapdoor": SOLID,
            "minecraft:oak_trapdoor": SOLID,
            "minecraft:fence_gate": TALL_SOLID,
            "minecraft:oak_fence_gate": TALL_SOLID,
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


class TerrainReadServiceTests(unittest.TestCase):
    def test_budgeted_reads_advance_deterministically(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=2)
        read = service.begin(dimension, (0, 64, 0), (5, 1, 1))

        self.assertEqual(service.status(read["readId"])["done"], 0)
        service.tick()
        self.assertEqual(service.status(read["readId"])["done"], 2)
        service.tick()
        self.assertEqual(service.status(read["readId"])["done"], 4)
        service.tick()

        status = service.status(read["readId"], snapshot=True)
        self.assertEqual(status["state"], "complete")
        self.assertEqual((status["done"], status["total"]), (5, 5))
        self.assertEqual(decode_snapshot(status["snapshot"]).cells, bytes([OPEN] * 5))
        self.assertEqual(dimension.reads, [(x, 64, 0) for x in range(5)])

    def test_reads_wait_fifo_and_the_waiting_queue_is_bounded(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1)
        active = service.begin(dimension, (0, 64, 0), (2, 1, 1))
        queued = [service.begin(dimension, (10, 64, 0), (1, 1, 1))["readId"] for _ in range(8)]
        with self.assertRaises(LinkError) as raised:
            service.begin(dimension, (11, 64, 0), (1, 1, 1))
        self.assertEqual(raised.exception.code, "busy")

        service.tick()
        self.assertEqual(service.status(active["readId"])["done"], 1)
        self.assertEqual(service.status(queued[0])["state"], "queued")
        self.assertTrue(service.cancel(active["readId"]))
        service.tick()

        self.assertEqual(service.status(queued[0])["state"], "complete")
        self.assertEqual(service.status(queued[1])["state"], "queued")

    def test_a_new_read_never_overtakes_one_already_waiting(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1)
        first = service.begin(dimension, (0, 64, 0), (1, 1, 1))["readId"]
        waiting = service.begin(dimension, (10, 64, 0), (1, 1, 1))["readId"]
        service.tick()  # the first read finishes and leaves the active slot empty
        self.assertEqual(service.status(first)["state"], "complete")
        late = service.begin(dimension, (12, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        self.assertEqual(service.status(waiting)["state"], "complete")
        self.assertEqual(service.status(late)["state"], "queued")

        canceled = service.begin(dimension, (0, 64, 0), (4, 1, 1))["readId"]
        behind = service.begin(dimension, (13, 64, 0), (1, 1, 1))["readId"]
        service.tick()  # late finishes; canceled becomes active
        self.assertTrue(service.cancel(canceled))
        newest = service.begin(dimension, (14, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        self.assertEqual(service.status(behind)["state"], "complete")
        self.assertEqual(service.status(newest)["state"], "queued")

    def test_cancellation_drops_queued_active_and_completed_reads(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1)
        active = service.begin(dimension, (0, 64, 0), (4, 1, 1))["readId"]
        queued = service.begin(dimension, (10, 64, 0), (1, 1, 1))["readId"]
        self.assertTrue(service.cancel(queued))
        self.assertFalse(service.cancel(queued))
        self.assertTrue(service.cancel(active))
        self.assertEqual(service.status(active)["state"], "not_found")

        finished = service.begin(dimension, (12, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        self.assertEqual(service.status(finished)["state"], "complete")
        self.assertTrue(service.cancel(finished))
        self.assertEqual(service.status(finished)["state"], "not_found")

    def test_cancel_all_clears_every_state(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1)
        finished = service.begin(dimension, (0, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        active = service.begin(dimension, (0, 64, 0), (3, 1, 1))["readId"]
        queued = service.begin(dimension, (10, 64, 0), (1, 1, 1))["readId"]

        self.assertEqual(service.cancel_all(), 3)
        for read_id in (finished, active, queued):
            self.assertEqual(service.status(read_id)["state"], "not_found")

    def test_a_completed_snapshot_is_collected_once_and_uncollected_snapshots_expire(self):
        clock = FakeClock()
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1, snapshot_seconds=30.0, clock=clock)
        collected = service.begin(dimension, (0, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        status = service.status(collected, snapshot=True)
        self.assertEqual(status["snapshot"]["encoding"], "zlib+base64")
        self.assertEqual(service.status(collected)["state"], "not_found")

        expiring = service.begin(dimension, (1, 64, 0), (1, 1, 1))["readId"]
        service.tick()
        self.assertEqual(service.status(expiring)["state"], "complete")
        clock.now = 29.9
        service.tick()
        self.assertEqual(service.status(expiring)["state"], "complete")
        clock.now = 30.0
        service.tick()
        self.assertEqual(service.status(expiring)["state"], "not_found")

    def test_an_active_read_times_out_after_its_reading_tick_limit(self):
        dimension = FakeDimension(chunks={(0, 0)})
        service = TerrainReadService(budget=1, timeout_ticks=2)
        read = service.begin(dimension, (0, 64, 0), (4, 1, 1))
        service.tick()
        service.tick()

        self.assertEqual(service.status(read["readId"])["state"], "not_found")
        self.assertEqual(len(dimension.reads), 2)
        service.tick()
        self.assertEqual(len(dimension.reads), 2)


class TerrainWireTests(unittest.TestCase):
    def test_a_snapshot_round_trips_through_zlib_base64(self):
        snapshot = {"origin": (-5, -64, 9), "size": (5, 1, 1),
                    "cells": bytes([OPEN, SOLID, HAZARD, UNKNOWN, TALL_SOLID])}
        wire = encode_snapshot(snapshot)

        self.assertEqual(wire["origin"], [-5, -64, 9])
        self.assertEqual(wire["size"], [5, 1, 1])
        self.assertEqual(wire["encoding"], "zlib+base64")
        decoded = decode_snapshot(wire)
        self.assertEqual((decoded.origin, decoded.size, decoded.cells),
                         (snapshot["origin"], snapshot["size"], snapshot["cells"]))

    def test_dimension_and_cell_length_validation(self):
        valid = {"origin": (0, 0, 0), "size": (1, 1, 1), "cells": b"\0"}
        for size in ((0, 1, 1), (130, 1, 1), (1, 49, 1), (1, 1, 130), (129, 37, 129)):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "terrain"):
                encode_snapshot({**valid, "size": size, "cells": b"\0" * (size[0] * size[1] * size[2])})
        for field, value in (("origin", (0, 0)), ("size", (1, 1, True)), ("cells", b"\0\0")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                encode_snapshot({**valid, field: value})
        wire = encode_snapshot(valid)
        for size in ((1, 49, 1), (129, 37, 129)):
            with self.subTest(decode_size=size), self.assertRaises(ValueError):
                decode_snapshot({**wire, "size": list(size)})

    def test_malformed_base64_zlib_length_and_trailing_data_are_rejected(self):
        valid_size = (1, 1, 1)
        for encoded in ("!!!!", "eJxj", base64.b64encode(b"not zlib").decode("ascii")):
            with self.subTest(encoded=encoded), self.assertRaises(ValueError):
                decode_cells(encoded, valid_size)
        with self.assertRaisesRegex(ValueError, "too large"):
            decode_cells("A" * (MAX_ENCODED_CHARS + 1), valid_size)

        too_short = base64.b64encode(zlib.compress(b"")).decode("ascii")
        with self.assertRaisesRegex(ValueError, "exactly 1"):
            decode_cells(too_short, valid_size)
        too_long = base64.b64encode(zlib.compress(b"\0\0")).decode("ascii")
        with self.assertRaisesRegex(ValueError, "exactly 1"):
            decode_cells(too_long, valid_size)
        bomb = base64.b64encode(zlib.compress(b"\0" * 1_000_000)).decode("ascii")
        with self.assertRaisesRegex(ValueError, "exactly 1"):
            decode_cells(bomb, valid_size)
        trailing = base64.b64encode(zlib.compress(b"\0") + b"x").decode("ascii")
        with self.assertRaisesRegex(ValueError, "end"):
            decode_cells(trailing, valid_size)

    def test_the_worst_encoded_snapshot_fits_the_link_frame_cap(self):
        cells = random.Random(0).randbytes(MAX_CELLS)
        wire = encode_snapshot({"origin": (0, -64, 0), "size": (100, 48, 125), "cells": cells})
        self.assertLessEqual(len(wire["cells"]), MAX_ENCODED_CHARS)
        frame = encode({"id": 1, "ok": True, "result": {
            "readId": "worst", "state": "complete", "done": MAX_CELLS, "total": MAX_CELLS, "snapshot": wire,
        }})
        self.assertLessEqual(len(frame), MAX_FRAME_BYTES)


if __name__ == "__main__":
    unittest.main()
