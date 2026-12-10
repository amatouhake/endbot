"""The plugin's block.change, bot.died and world.time source (BOT-022 steps 3b, 6b, 6c): poll phases,
confirms, unloaded chunks, Bot attribution and the day-cycle phase poll."""

import json
import unittest
from types import SimpleNamespace

from endbot_core.link import MAX_EVENT_ITEMS, MAX_FRAME_BYTES

from endstone_endbot.block_source import (
    DEATH_KIND,
    KIND,
    MAX_REMEMBERED_STATES,
    MAX_STATES_BYTES,
    POLL_TICKS,
    TIME_KIND,
    TIME_POLL_TICKS,
    BlockChangeSource,
    block_states,
    phase_at,
)

TYPES = {"minecraft:air": 1, "minecraft:stone": 2, "minecraft:dirt": 3, "minecraft:wooden_door": 4,
         "minecraft:wooden_door[open]": 5, "minecraft:lever": 6, "minecraft:lever[open]": 7,
         "minecraft:huge[a]": 8, "minecraft:huge[b]": 9}
# States by permutation; a permutation not listed has none.
STATES = {"minecraft:wooden_door": {"open_bit": False, "direction": 1, "upper_block_bit": False},
          "minecraft:wooden_door[open]": {"open_bit": True, "direction": 1, "upper_block_bit": False},
          "minecraft:lever": {"open_bit": False, "lever_direction": "north"},
          "minecraft:lever[open]": {"open_bit": True, "lever_direction": "north"},
          "minecraft:huge[a]": {"text": "a" * MAX_STATES_BYTES},
          "minecraft:huge[b]": {"text": "b" * MAX_STATES_BYTES}}


class FakeData:
    """Block data whose states count their reads, so a test can prove the poll does not read them each time."""

    def __init__(self, dimension, name):
        self._dimension, self._name = dimension, name
        self.runtime_id = TYPES[name]

    @property
    def block_states(self):
        self._dimension.state_reads += 1
        return dict(STATES.get(self._name, {}))


class FakeDimension:
    def __init__(self, name):
        self.name = name
        self.blocks = {}
        self.chunks = {(0, 0)}
        self.reads = 0
        self.state_reads = 0

    @property
    def loaded_chunks(self):
        return [SimpleNamespace(x=x, z=z) for x, z in self.chunks]

    def get_block_at(self, x, y, z):
        self.reads += 1
        name = self.blocks.get((x, y, z), "minecraft:air")
        return SimpleNamespace(type=name.split("[")[0], data=FakeData(self, name), x=x, y=y, z=z, dimension=self)


class FakeLevel:
    """A level whose ``time`` counts reads, so a test can prove the poll only runs with interest."""

    def __init__(self, dimensions):
        self._dimensions = dimensions
        self._time = 0
        self.time_reads = 0

    @property
    def time(self):
        self.time_reads += 1
        return self._time

    @time.setter
    def time(self, value):
        self._time = value

    def get_dimension(self, name):
        return self._dimensions[name]


class FakeServer:
    def __init__(self):
        self.dimensions = {"Overworld": FakeDimension("Overworld"), "Nether": FakeDimension("Nether")}
        self.level = FakeLevel(self.dimensions)


def interest(*cells, dimension="overworld", kinds=(KIND,)):
    return {"revision": 1, "block": [{"dimension": dimension, "cells": [list(cell) for cell in cells]}],
            "kinds": list(kinds)}


class BlockChangeSourceTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.world = self.server.dimensions["Overworld"]
        self.reports = []
        self.source = BlockChangeSource(self.server, lambda tick, items, dropped: self.reports.append(
            (tick, items, dropped)))

    def items(self):
        return [item for _, items, _ in self.reports for item in items]

    def run_ticks(self, count):
        for _ in range(count):
            self.source.on_tick()

    def test_a_new_position_is_a_baseline_and_a_held_change_is_reported_within_the_poll_period(self):
        self.world.blocks[(1, 64, 1)] = "minecraft:stone"
        self.source.apply_interest(interest((1, 64, 1), (2, 64, 1)))
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.reports, [])
        self.world.blocks[(1, 64, 1)] = "minecraft:air"
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.items(), [{"kind": KIND, "x": 1, "y": 64, "z": 1, "dimension": "overworld",
                                         "from": "minecraft:stone", "to": "minecraft:air", "cause": "poll",
                                         "fromStates": {}, "toStates": {}}])

    def test_each_tick_reads_a_quarter_of_the_watched_positions(self):
        cells = [(x, 64, 0) for x in range(8)]
        self.source.apply_interest(interest(*cells))
        self.world.reads = 0
        self.run_ticks(1)
        self.assertEqual(self.world.reads, 8 // POLL_TICKS)
        self.run_ticks(POLL_TICKS - 1)
        self.assertEqual(self.world.reads, 8)

    def test_a_state_change_with_the_same_type_is_reported(self):
        self.world.blocks[(0, 64, 0)] = "minecraft:wooden_door"
        self.source.apply_interest(interest((0, 64, 0)))
        self.run_ticks(POLL_TICKS)  # the first read is the baseline
        self.world.blocks[(0, 64, 0)] = "minecraft:wooden_door[open]"
        self.run_ticks(POLL_TICKS)
        self.assertEqual([(item["from"], item["to"]) for item in self.items()],
                         [("minecraft:wooden_door", "minecraft:wooden_door")])
        # #306 Q-C7: the states before and after tell an opening door from a closing one.
        (item,) = self.items()
        self.assertEqual((item["fromStates"], item["toStates"]),
                         ({"open_bit": False, "direction": 1, "upper_block_bit": False},
                          {"open_bit": True, "direction": 1, "upper_block_bit": False}))

    def test_states_have_the_shape_bot_block_returns(self):
        odd = SimpleNamespace(data=SimpleNamespace(block_states={"open_bit": True, "age": 3, "growth": 0.5,
                                                                 "facing": "north", 7: ("a", 1), "none": None}))
        self.assertEqual(block_states(odd), {"open_bit": True, "age": 3, "growth": 0.5, "facing": "north",
                                             "7": "('a', 1)", "none": "None"})
        self.assertEqual(block_states(SimpleNamespace(data=SimpleNamespace())), {})
        self.assertEqual(block_states(SimpleNamespace(data=SimpleNamespace(block_states=None))), {})

    def test_states_are_read_once_per_permutation_not_on_every_poll(self):
        cells = [(x, 64, 0) for x in range(8)]
        for cell in cells:
            self.world.blocks[cell] = "minecraft:lever"
        self.source.apply_interest(interest(*cells))
        self.run_ticks(POLL_TICKS * 5)
        self.assertEqual(self.world.state_reads, 1)  # eight positions, twenty polls, one permutation
        self.world.blocks[(3, 64, 0)] = "minecraft:lever[open]"
        self.run_ticks(POLL_TICKS * 5)
        self.assertEqual(self.world.state_reads, 2)
        (item,) = self.items()
        self.assertEqual((item["x"], item["fromStates"]["open_bit"], item["toStates"]["open_bit"]), (3, False, True))
        # Each occurrence has states of its own: changing one does not change what the source remembers.
        item["toStates"]["open_bit"] = "changed"
        self.world.blocks[(4, 64, 0)] = "minecraft:lever[open]"
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.items()[-1]["toStates"], {"open_bit": True, "lever_direction": "north"})

    def test_the_remembered_states_are_bounded(self):
        self.source._states = {-index: {} for index in range(1, MAX_REMEMBERED_STATES + 1)}
        self.world.blocks[(0, 64, 0)] = "minecraft:lever"
        self.source.apply_interest(interest((0, 64, 0)))
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.source._states, {TYPES["minecraft:lever"]: STATES["minecraft:lever"]})
        self.world.blocks[(0, 64, 0)] = "minecraft:lever[open]"
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.items()[0]["fromStates"], STATES["minecraft:lever"])  # the baseline keeps its own

    def test_states_too_large_for_a_frame_are_left_out_and_a_full_frame_fits(self):
        self.world.blocks[(0, 64, 0)] = "minecraft:huge[a]"
        self.world.blocks[(1, 64, 0)] = "minecraft:lever"
        self.source.apply_interest(interest((0, 64, 0), (1, 64, 0)))
        self.run_ticks(POLL_TICKS)
        self.world.blocks[(0, 64, 0)] = "minecraft:huge[b]"
        self.world.blocks[(1, 64, 0)] = "minecraft:huge[a]"
        self.run_ticks(POLL_TICKS)
        first, second = sorted(self.items(), key=lambda item: item["x"])
        self.assertNotIn("fromStates", first)
        self.assertNotIn("toStates", first)
        self.assertEqual((first["from"], first["to"]), ("minecraft:huge", "minecraft:huge"))
        self.assertEqual(second["fromStates"], STATES["minecraft:lever"])
        self.assertNotIn("toStates", second)
        # The largest states that are reported, before and after, in every occurrence of a full frame.
        largest = {"s": "x" * (MAX_STATES_BYTES - len('{"s":""}'))}
        self.assertEqual(len(json.dumps(largest, separators=(",", ":"))), MAX_STATES_BYTES)
        item = {"kind": KIND, "x": -30_000_000, "y": -30_000_000, "z": -30_000_000, "dimension": "overworld",
                "from": "minecraft:" + "f" * 64, "to": "minecraft:" + "t" * 64, "cause": "player-place",
                "bot": "B" * 32, "fromStates": largest, "toStates": largest}
        frame = {"type": "events", "id": 2 ** 53, "body": {"revision": 2 ** 53, "epoch": "e" * 64, "tick": 2 ** 53,
                                                         "items": [item] * MAX_EVENT_ITEMS, "dropped": 2 ** 53}}
        self.assertLess(len(json.dumps(frame).encode("utf-8")), MAX_FRAME_BYTES * 2 // 3)

    def test_states_that_cannot_be_read_leave_the_occurrence_as_it_was(self):
        class Broken:
            runtime_id = TYPES["minecraft:dirt"]

            @property
            def block_states(self):
                raise RuntimeError("no states")

        real = self.world.get_block_at

        def get_block_at(x, y, z):
            block = real(x, y, z)
            if block.type == "minecraft:dirt":
                block.data = Broken()
            return block

        self.world.get_block_at = get_block_at
        self.world.blocks[(0, 64, 0)] = "minecraft:stone"
        self.source.apply_interest(interest((0, 64, 0)))
        self.run_ticks(POLL_TICKS)
        self.world.blocks[(0, 64, 0)] = "minecraft:dirt"
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.items(), [{"kind": KIND, "x": 0, "y": 64, "z": 0, "dimension": "overworld",
                                         "from": "minecraft:stone", "to": "minecraft:dirt", "cause": "poll",
                                         "fromStates": {}}])

    def test_player_actions_are_confirmed_on_the_next_tick_and_name_only_bots(self):
        self.source.apply_interest(interest((0, 64, 0), (1, 64, 0), (2, 64, 0)))
        self.run_ticks(POLL_TICKS)
        bot = SimpleNamespace(name="Miner", xuid="")
        human = SimpleNamespace(name="Alice", xuid="2535400000000000")
        self.world.blocks[(0, 64, 0)] = "minecraft:dirt"
        self.source.player_changed(self.world.get_block_at(0, 64, 0), bot, "player-place")
        self.world.blocks[(1, 64, 0)] = "minecraft:dirt"
        self.source.player_changed(self.world.get_block_at(1, 64, 0), human, "player-place")
        # A cancelled or rewritten action leaves the block as it was: nothing is reported.
        self.source.player_changed(self.world.get_block_at(2, 64, 0), bot, "player-break")
        self.source.player_changed(self.world.get_block_at(9, 64, 9), bot, "player-break")  # not watched
        self.run_ticks(1)
        self.assertEqual([(item["x"], item["cause"], item.get("bot")) for item in self.items()],
                         [(0, "player-place", "Miner"), (1, "player-place", None)])
        self.assertNotIn("Alice", repr(self.reports))
        self.run_ticks(POLL_TICKS)
        self.assertEqual(len(self.items()), 2)  # the poll does not report a confirmed change again

    def test_unloaded_chunks_are_skipped_and_a_difference_is_reported_late(self):
        self.world.blocks[(20, 64, 0)] = "minecraft:stone"
        self.source.apply_interest(interest((20, 64, 0)))  # chunk (1, 0) is not loaded: no baseline yet
        self.world.chunks.add((1, 0))
        self.run_ticks(POLL_TICKS)  # the first loaded read is the baseline
        self.world.chunks.discard((1, 0))
        self.world.blocks[(20, 64, 0)] = "minecraft:dirt"
        self.run_ticks(POLL_TICKS * 2)
        self.assertEqual(self.reports, [])
        self.world.chunks.add((1, 0))
        self.run_ticks(POLL_TICKS)
        self.assertEqual([(item["from"], item["to"]) for item in self.items()],
                         [("minecraft:stone", "minecraft:dirt")])

    def test_interest_is_replaced_whole_and_ignores_malformed_or_unknown_entries(self):
        self.source.apply_interest(interest((0, 64, 0), (1, 64, 0)))
        self.source.apply_interest({"revision": 2, "kinds": [KIND], "block": [
            {"dimension": "overworld", "cells": [[1, 64, 0], [1.5, 64, 0], "x", [1, 2]]},
            {"dimension": "nether", "cells": [[0, 64, 0]]},
            {"dimension": "mars", "cells": [[0, 0, 0]]},
        ]})
        self.assertEqual(self.source.watched, 2)
        self.source.apply_interest(interest((0, 64, 0), kinds=()))
        self.assertEqual(self.source.watched, 0)
        self.world.blocks[(0, 64, 0)] = "minecraft:stone"
        self.run_ticks(POLL_TICKS)
        self.assertEqual(self.reports, [])

    def test_a_large_new_set_is_read_a_quarter_per_tick_and_a_resent_set_changes_nothing(self):
        cells = [(x, 64, 0) for x in range(8)]
        self.source.apply_interest(interest(*cells))
        self.assertEqual(self.world.reads, 0)  # no read on the tick the set arrives
        self.run_ticks(1)
        self.assertEqual(self.world.reads, 2)
        self.run_ticks(POLL_TICKS - 1)
        self.world.blocks[(0, 64, 0)] = "minecraft:stone"
        self.source.apply_interest(interest(*cells))  # a relink resends the same set: baselines kept
        self.run_ticks(POLL_TICKS)
        self.assertEqual([(item["x"], item["to"]) for item in self.items()], [(0, "minecraft:stone")])

    def test_a_player_action_before_the_first_read_is_reported_from_what_the_event_saw(self):
        self.source.apply_interest(interest((5, 64, 0)))
        bot = SimpleNamespace(name="Miner", xuid="")
        self.world.blocks[(5, 64, 0)] = "minecraft:stone"
        block = self.world.get_block_at(5, 64, 0)  # the event's block, before the break
        self.world.blocks[(5, 64, 0)] = "minecraft:air"
        self.source.player_changed(block, bot, "player-break")
        self.run_ticks(1)
        self.assertEqual([(item["from"], item["to"], item["cause"]) for item in self.items()],
                         [("minecraft:stone", "minecraft:air", "player-break")])

    def test_a_player_action_before_the_first_read_carries_the_states_the_event_saw(self):
        self.source.apply_interest(interest((5, 64, 0)))
        bot = SimpleNamespace(name="Miner", xuid="")
        self.world.blocks[(5, 64, 0)] = "minecraft:lever"
        block = self.world.get_block_at(5, 64, 0)  # the event's block, before the break
        self.world.blocks[(5, 64, 0)] = "minecraft:air"
        self.source.player_changed(block, bot, "player-break")
        self.run_ticks(1)
        (item,) = self.items()
        self.assertEqual((item["from"], item["fromStates"], item["to"], item["toStates"]),
                         ("minecraft:lever", STATES["minecraft:lever"], "minecraft:air", {}))

    def test_ticks_without_reads_do_not_scan_chunks(self):
        scans = []
        world = self.world
        original = type(world).loaded_chunks
        type(world).loaded_chunks = property(lambda dimension: scans.append(1) or original.fget(dimension))
        try:
            self.source.apply_interest(interest((0, 64, 0)))  # one cell: three of four ticks read nothing
            self.run_ticks(POLL_TICKS)
        finally:
            type(world).loaded_chunks = original
        self.assertEqual(len(scans), 1)

    def test_the_nether_is_polled_with_its_own_dimension(self):
        nether = self.server.dimensions["Nether"]
        self.source.apply_interest(interest((0, 64, 0), dimension="nether"))
        self.run_ticks(POLL_TICKS)
        nether.blocks[(0, 64, 0)] = "minecraft:stone"
        self.run_ticks(POLL_TICKS)
        self.assertEqual([item["dimension"] for item in self.items()], ["nether"])

    def test_a_bots_death_is_reported_only_with_interest_and_only_without_an_xuid(self):
        self.source.apply_interest(interest(kinds=(KIND, DEATH_KIND)))
        bot = SimpleNamespace(name="Miner", xuid="")
        human = SimpleNamespace(name="Alice", xuid="2535400000000000")
        self.source.player_died(bot, "death.attack.generic")
        self.source.player_died(human, "death.attack.generic")
        self.run_ticks(1)
        self.assertEqual(self.items(), [{"kind": DEATH_KIND, "bot": "Miner", "message": "death.attack.generic"}])
        self.assertNotIn("Alice", repr(self.reports))

    def test_a_death_is_reported_without_block_interest_on_the_same_tick_report(self):
        self.source.apply_interest({"revision": 1, "block": [], "kinds": [DEATH_KIND]})
        self.source.player_died(SimpleNamespace(name="Miner", xuid=""), "death.attack.drown")
        self.run_ticks(1)
        self.assertEqual(self.reports, [(1, [{"kind": DEATH_KIND, "bot": "Miner",
                                              "message": "death.attack.drown"}], 0)])

    def test_a_death_is_dropped_when_interest_no_longer_names_it(self):
        self.source.apply_interest(interest(kinds=(KIND, DEATH_KIND)))
        self.source.player_died(SimpleNamespace(name="Miner", xuid=""), "death.attack.generic")
        self.source.apply_interest(interest(kinds=(KIND,)))
        self.run_ticks(1)
        self.assertEqual(self.reports, [])


class WorldTimeTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.reports = []
        self.source = BlockChangeSource(self.server, lambda tick, items, dropped: self.reports.append(
            (tick, items, dropped)))

    def items(self):
        return [item for _, items, _ in self.reports for item in items]

    def run_ticks(self, count):
        for _ in range(count):
            self.source.on_tick()

    def watch_time(self, revision=1, kinds=(TIME_KIND,)):
        self.source.apply_interest({"revision": revision, "block": [], "kinds": list(kinds)})

    def test_phases_cover_the_whole_day_cycle(self):
        for time_of_day, phase in ((0, "day"), (11999, "day"), (12000, "sunset"), (12999, "sunset"),
                                   (13000, "night"), (22999, "night"), (23000, "sunrise"),
                                   (23999, "sunrise")):
            with self.subTest(time_of_day=time_of_day):
                self.assertEqual(phase_at(time_of_day), phase)

    def test_only_phase_changes_after_the_first_read_are_reported(self):
        self.watch_time()
        self.server.level.time = 0
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.reports, [])  # the first read is the baseline
        self.server.level.time = 5000
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.reports, [])  # still day: nothing between changes
        self.server.level.time = 12000
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.items(), [{"kind": TIME_KIND, "phase": "sunset", "time": 12000}])
        self.run_ticks(TIME_POLL_TICKS * 3)
        self.assertEqual(len(self.items()), 1)
        self.server.level.time = 13000
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.items()[-1], {"kind": TIME_KIND, "phase": "night", "time": 13000})
        self.assertEqual(len(self.items()), 2)

    def test_the_time_of_day_is_the_level_time_modulo_24000(self):
        self.watch_time()
        self.server.level.time = 24000
        self.run_ticks(TIME_POLL_TICKS)  # baseline: day
        self.server.level.time = 48000 + 23000
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.items(), [{"kind": TIME_KIND, "phase": "sunrise", "time": 23000}])

    def test_the_level_is_read_every_twenty_ticks_and_only_with_interest(self):
        self.server.level.time = 13000
        self.run_ticks(TIME_POLL_TICKS * 2)
        self.assertEqual((self.server.level.time_reads, self.reports), (0, []))
        self.watch_time()
        self.run_ticks(TIME_POLL_TICKS - 1)
        self.assertEqual(self.server.level.time_reads, 0)
        self.run_ticks(1)
        self.assertEqual(self.server.level.time_reads, 1)  # the baseline
        self.assertEqual(self.reports, [])
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.server.level.time_reads, 2)
        self.watch_time(revision=2, kinds=())
        self.run_ticks(TIME_POLL_TICKS * 2)
        self.assertEqual((self.server.level.time_reads, self.reports), (2, []))

    def test_a_new_interest_is_a_new_baseline(self):
        self.watch_time()
        self.server.level.time = 0
        self.run_ticks(TIME_POLL_TICKS)
        self.watch_time(revision=2, kinds=(KIND,))  # world.time leaves the interest set
        self.server.level.time = 13000
        self.run_ticks(TIME_POLL_TICKS)
        self.watch_time(revision=3)  # and returns: the night read is the new baseline
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.reports, [])
        self.server.level.time = 12000
        self.run_ticks(TIME_POLL_TICKS)
        self.assertEqual(self.items(), [{"kind": TIME_KIND, "phase": "sunset", "time": 12000}])





class PresenceTests(unittest.TestCase):
    """Step 6a: human joins, leaves and public chat, only while endbotd asks for them."""

    def setUp(self):
        self.reports = []
        self.source = BlockChangeSource(FakeServer(), lambda tick, items, dropped: self.reports.append(items))
        self.alice = SimpleNamespace(name="Alice", xuid="2535400000000001")
        self.bot = SimpleNamespace(name="Miner", xuid="")

    def items(self):
        return [item for items in self.reports for item in items]

    def test_only_kinds_in_the_interest_set_and_only_humans_are_reported(self):
        self.source.player_presence("player.join", self.alice)
        self.source.on_tick()
        self.assertEqual(self.reports, [])
        self.source.apply_interest({"revision": 1, "block": [], "kinds": ["player.join", "player.chat"]})
        self.source.player_presence("player.join", self.alice)
        self.source.player_presence("player.join", self.bot)
        self.source.player_presence("player.leave", self.alice)  # not asked for
        self.source.player_presence("player.chat", self.alice, "hi\x1b[31m \u00a7cthere" + "x" * 400)
        self.source.on_tick()
        items = self.items()
        self.assertEqual(items[0], {"kind": "player.join", "player": "Alice"})
        self.assertEqual([item["kind"] for item in items], ["player.join", "player.chat"])
        self.assertEqual(len(items[1]["message"]), 256)
        self.assertNotIn("\x1b", items[1]["message"])
        self.assertNotIn("\u00a7", items[1]["message"])


if __name__ == "__main__":
    unittest.main()
