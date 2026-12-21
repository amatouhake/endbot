"""Nearest-first, tick-sliced visible-block scans."""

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

from endstone_endbot.visible_scans import VisibleScanService
from endstone_endbot.world import EndstoneWorld

IDENTITY = "00000000-0000-4000-8000-000000000001"


class FakeLocation:
    def __init__(self, dimension, x=0.5, y=64.0, z=0.5):
        self.dimension = dimension
        self.x, self.y, self.z = x, y, z
        self.pitch = self.yaw = 0.0


class FakePlayer:
    def __init__(self, location):
        self.unique_id = UUID(IDENTITY)
        self.location = location


class CountingDimension:
    def __init__(self, blocks=None, *, flat=False):
        self.name = "Overworld"
        self.blocks = dict(blocks or {})
        self.flat = flat
        self.reads = []

    def get_block_at(self, x, y, z):
        self.reads.append((x, y, z))
        block_type = self.blocks.get((x, y, z))
        if block_type is None:
            block_type = "minecraft:stone" if self.flat and y < 64 else "minecraft:air"
        return SimpleNamespace(type=block_type, data=SimpleNamespace(runtime_id=1))


class FakeServer:
    def __init__(self, player):
        self.player = player

    def get_player(self, key):
        return self.player if str(key) == str(self.player.unique_id) else None


class VisibleScanCase(unittest.TestCase):
    def make_world(self, dimension, *, budget=97, clock=None, expire_seconds=None):
        player = FakePlayer(FakeLocation(dimension))
        server = FakeServer(player)
        kwargs = {"budget": budget}
        if clock is not None:
            kwargs["clock"] = clock
        if expire_seconds is not None:
            kwargs["expire_seconds"] = expire_seconds
        service = VisibleScanService(**kwargs)
        world = EndstoneWorld(server, visible_scans=service)
        return player, server, service, world

    def finish(self, service, world, scan_id, ticks=400):
        for _ in range(ticks):
            service.tick()
            report = world.visible_scan_status(scan_id)
            if report["state"] == "complete":
                return report
        self.fail("visible scan did not finish")

    def birch_world(self, *, budget=97):
        # Trunks a few blocks away and uphill from the feet cell at (0, 64, 0).
        blocks = {(3, 67, 0): "minecraft:birch_log", (5, 69, 0): "minecraft:birch_log"}
        dimension = CountingDimension(blocks, flat=True)
        return (dimension, *self.make_world(dimension, budget=budget))

    def test_a_finished_scan_finds_uphill_birch_trunks_and_never_exceeds_the_tick_budget(self):
        budget = 97
        dimension, _player, _server, service, world = self.birch_world(budget=budget)
        begun = world.visible_scan_begin(IDENTITY, 64)
        per_tick = []
        for _ in range(400):
            before = len(dimension.reads)
            service.tick()
            per_tick.append(len(dimension.reads) - before)
            report = world.visible_scan_status(begun["scanId"])
            if report["state"] == "complete":
                break
        else:
            self.fail("visible scan did not finish")

        self.assertIn("minecraft:birch_log", report["blocks"])
        self.assertTrue(per_tick)
        self.assertLessEqual(max(per_tick), budget)
        self.assertGreater(len(dimension.reads), 10_000)  # the scan was not truncated at the old total budget

    def test_partial_results_are_nearest_first(self):
        blocks = {
            (0, 63, 0): "minecraft:dirt",
            (0, 65, 1): "minecraft:oak_log",
            (0, 65, 4): "minecraft:birch_log",
        }
        dimension = CountingDimension(blocks)
        _player, _server, service, world = self.make_world(dimension, budget=100)
        begun = world.visible_scan_begin(IDENTITY, 64)
        partial = []
        for _ in range(400):
            service.tick()
            report = world.visible_scan_status(begun["scanId"])
            partial = report["blocks"]
            if "minecraft:oak_log" in partial and "minecraft:birch_log" in partial:
                break
        else:
            self.fail("scan finished before a useful partial result")

        self.assertNotEqual(report["state"], "complete")
        self.assertEqual(partial[0], "minecraft:dirt")
        self.assertLess(partial.index("minecraft:oak_log"), partial.index("minecraft:birch_log"))

        finished = self.finish(service, world, begun["scanId"], ticks=500)
        ordered = [block for block in finished["blocks"]
                   if block in {"minecraft:dirt", "minecraft:oak_log", "minecraft:birch_log"}]
        self.assertEqual(ordered, ["minecraft:dirt", "minecraft:oak_log", "minecraft:birch_log"])

    def test_an_unpolled_job_expires_without_more_reads(self):
        class Clock:
            now = 0.0

            def __call__(self):
                return self.now

        clock = Clock()
        dimension = CountingDimension()
        _player, _server, service, world = self.make_world(dimension, budget=10, clock=clock, expire_seconds=10.0)
        begun = world.visible_scan_begin(IDENTITY, 64)
        service.tick()
        reads_after_one_tick = len(dimension.reads)
        self.assertGreater(reads_after_one_tick, 0)
        self.assertEqual(world.visible_scan_status(begun["scanId"])["state"], "reading")

        clock.now = 10.0
        service.tick()

        self.assertEqual(world.visible_scan_status(begun["scanId"])["state"], "not_found")
        self.assertEqual(len(dimension.reads), reads_after_one_tick)

    def test_a_completed_unclaimed_job_expires(self):
        class Clock:
            now = 0.0

            def __call__(self):
                return self.now

        clock = Clock()
        dimension = CountingDimension({(0, 63, 0): "minecraft:dirt"})
        _player, _server, service, world = self.make_world(dimension, budget=10, clock=clock, expire_seconds=10.0)
        begun = world.visible_scan_begin(IDENTITY, 1)
        for _ in range(10000):
            service.tick()
            if world.visible_scan_status(begun["scanId"])["state"] == "complete":
                break
        self.assertEqual(world.visible_scan_status(begun["scanId"])["state"], "complete")

        clock.now = 10.0
        service.tick()

        self.assertEqual(world.visible_scan_status(begun["scanId"])["state"], "not_found")

    def test_logout_mid_scan_does_not_break_the_captured_scan(self):
        dimension, player, server, service, world = self.birch_world(budget=211)
        begun = world.visible_scan_begin(IDENTITY, 64)
        service.tick()
        server.player = None
        del player

        report = self.finish(service, world, begun["scanId"])

        self.assertIn("minecraft:birch_log", report["blocks"])
        self.assertGreater(len(dimension.reads), 10_000)

    def test_cancel_drops_an_active_job(self):
        dimension = CountingDimension()
        _player, _server, service, world = self.make_world(dimension, budget=10)
        begun = world.visible_scan_begin(IDENTITY, 64)
        service.tick()

        self.assertEqual(world.visible_scan_cancel(begun["scanId"]), {"canceled": True})
        self.assertEqual(world.visible_scan_status(begun["scanId"])["state"], "not_found")
        self.assertEqual(world.visible_scan_cancel(begun["scanId"]), {"canceled": False})


if __name__ == "__main__":
    unittest.main()
