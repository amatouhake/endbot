"""Endbotd orchestration of public goto jobs."""

import threading
import time
import unittest
from unittest.mock import patch

from endbot_core.control import RuntimeControlError
from endbot_core.events import reason_text
from endbot_core.pathfinding import OPEN, SOLID, UNKNOWN, PathResult, Terrain
from endbot_core.principal import Principal
from endbot_core.terrain_wire import encode_snapshot
from endbotd.goto import (
    HARD_TIMEOUT_TICKS,
    MAX_RETARGETS,
    GotoManager,
    _terrain_box,
    _too_far,
    _valid_route,
    standing_cell,
)

IDENTITY = "11111111-1111-4111-8111-111111111111"


def flat_snapshot(origin, size, extra_solid=()):
    """A flat floor at y=63 inside the requested box, with selected extra solid cells."""
    cells = bytearray([OPEN]) * (size[0] * size[1] * size[2])

    def put(x, y, z, value):
        local = (x - origin[0], y - origin[1], z - origin[2])
        if all(0 <= local[axis] < size[axis] for axis in range(3)):
            cells[(local[1] * size[2] + local[2]) * size[0] + local[0]] = value

    for x in range(origin[0], origin[0] + size[0]):
        for z in range(origin[2], origin[2] + size[2]):
            put(x, 63, z, SOLID)
    for cell in extra_solid:
        put(*cell, SOLID)
    return encode_snapshot(Terrain(tuple(origin), tuple(size), bytes(cells)))


class TerrainWorld:
    def __init__(self, *, state="complete", extra_solid=(), observed=None):
        self.state = state
        self.extra_solid = set(extra_solid)
        self.observed = observed or {"dimension": "overworld", "x": 0.5, "y": 64.0, "z": 0.5, "onGround": True}
        self.begins = []
        self.cancels = []

    def terrain_begin(self, dimension, origin, size):
        self.begins.append((dimension, tuple(origin), tuple(size)))
        return {"readId": f"read-{len(self.begins)}", "total": size[0] * size[1] * size[2]}

    def terrain_status(self, read_id, snapshot=False):
        if self.state != "complete":
            return {"readId": read_id, "state": self.state, "done": 0, "total": 1}
        _, origin, size = self.begins[int(read_id.removeprefix("read-")) - 1]
        return {"readId": read_id, "state": "complete", "done": 1, "total": 1,
                "snapshot": flat_snapshot(origin, size, self.extra_solid) if snapshot else None}

    def terrain_cancel(self, read_id):
        self.cancels.append(read_id)
        return {"canceled": True}

    def observe(self, identity_id):
        return dict(self.observed)


class UnknownReadsWorld(TerrainWorld):
    """Terrain reads whose first ``unknown_reads`` snapshots are entirely UNKNOWN."""

    def __init__(self, unknown_reads):
        super().__init__()
        self.unknown_reads = unknown_reads

    def terrain_status(self, read_id, snapshot=False):
        report = super().terrain_status(read_id, snapshot)
        index = int(read_id.removeprefix("read-"))
        if index <= self.unknown_reads and snapshot:
            _, origin, size = self.begins[index - 1]
            report["snapshot"] = encode_snapshot(Terrain(
                tuple(origin), tuple(size), bytes([UNKNOWN]) * (size[0] * size[1] * size[2]),
            ))
        return report


class PlayerTargetWorld(TerrainWorld):
    """A terrain world whose named player destination can change whenever it is resolved again."""

    def __init__(self, goals, *, error=None):
        super().__init__()
        self.goals = [tuple(goal) for goal in goals]
        self.error = error
        self.resolutions = []

    def resolve_goto(self, identity_id, parameters, sender):
        index = len(self.resolutions)
        self.resolutions.append((identity_id, dict(parameters), sender))
        if self.error is not None:
            raise self.error
        goal = self.goals[min(index, len(self.goals) - 1)]
        return {
            "dimension": "overworld",
            "start": list(standing_cell(self.observed)),
            "goal": list(goal),
            "goalRadius": 1,
            "targetKind": "player",
        }


class NavigationControl:
    def __init__(self, *, job=7):
        self.job = job
        self.phase = "preparing"
        self.ended = None
        self.calls = []
        self.routes = []
        self.holds = []
        self.finishes = []
        self.waypoint = 0

    def request(self, method, **params):
        self.calls.append((method, params))
        if method == "status":
            inputs = {}
            if self.ended is not None:
                inputs["ended"] = {"goto": dict(self.ended)}
            elif self.job is not None:
                inputs["navigation"] = {"job": self.job, "phase": self.phase, "waypoint": self.waypoint,
                                        "waypoints": len(self.routes[-1]) if self.routes else 0}
            return {"name": "Alice", "identityId": IDENTITY, "connectionState": "online", "inputs": inputs}
        if method != "navigate":
            raise AssertionError(method)
        mode = params["mode"]
        current = params["job"] == self.job
        if mode == "route" and current:
            self.routes.append([tuple(cell) for cell in params["waypoints"]])
            self.waypoint = 1 if len(self.routes[-1]) > 1 else 0
            self.phase = "walking"
        elif mode == "hold" and current:
            self.holds.append(params["job"])
        elif mode == "finish" and current:
            self.finishes.append((params["job"], params["reason"]))
            self.ended = {"job": params["job"], "reason": params["reason"]}
            self.job = None
        elif mode not in {"route", "hold", "finish"}:
            raise AssertionError(mode)
        return {"name": "Alice", "identityId": IDENTITY, "current": current}


class LostFinishControl(NavigationControl):
    """A finish whose answer is lost after the runtime applied it."""

    def __init__(self):
        super().__init__()
        self.lost = False

    def request(self, method, **params):
        if method == "navigate" and params.get("mode") == "finish" and not self.lost:
            self.lost = True
            if params["job"] == self.job:
                self.finishes.append((params["job"], params["reason"]))
                self.ended = {"job": params["job"], "reason": params["reason"]}
                self.job = None
            raise RuntimeControlError("unavailable", "the answer was lost")
        return super().request(method, **params)


class Jobs:
    def __init__(self):
        self.records = []

    def finished(self, identity, kind, job, reason):
        self.records.append((identity, kind, job, reason))


class GotoHarness:
    def __init__(self, *, start=(0, 64, 0), goal=(4, 64, 0), radius=0, target_kind="coordinates",
                 parameters=None, sender=None, world=None, control=None):
        self.clock = [0.0]
        self.events = []
        self.jobs = Jobs()
        self.world = world or TerrainWorld()
        self.control = control or NavigationControl()
        self.manager = GotoManager(
            self.control, self.world, jobs=self.jobs, publish=self.events.append,
            clock=lambda: self.clock[0], autostart=False,
        )
        self.manager.start(
            name="Alice", identity=IDENTITY, job=7,
            resolved={"dimension": "overworld", "start": list(start), "goal": list(goal), "goalRadius": radius,
                      "targetKind": target_kind},
            source=None, parameters=parameters, sender=sender,
        )

    def close(self):
        self.manager.close()

    def pump(self, count=1, step=0.2):
        for _ in range(count):
            self.clock[0] += step
            self.manager.poll()
            time.sleep(0.004)

    def until(self, predicate, what):
        for _ in range(120):
            self.pump()
            if predicate():
                return
        raise AssertionError(f"timed out waiting for {what}")

    def finish_cycle(self):
        self.until(lambda: not self.manager.active(), "the finish control call")


class GotoManagerTests(unittest.TestCase):
    def make(self, **kwargs):
        harness = GotoHarness(**kwargs)
        self.addCleanup(harness.close)
        return harness

    @staticmethod
    def confirm_current_route(harness):
        """Put the Bot exactly on the final cell of its newest route and let the runtime confirm it."""
        final = harness.control.routes[-1][-1]
        harness.world.observed.update(x=final[0] + 0.5, y=float(final[1]), z=final[2] + 0.5, onGround=True)
        harness.control.phase = "confirming"

    def test_the_terrain_box_uses_the_distance_margins_and_dimension_clip(self):
        self.assertEqual(
            _terrain_box((0, 64, 0), (30, 70, -10), "overworld"),
            ((-8, 58, -18), (47, 22, 27)),
        )
        self.assertEqual(
            _terrain_box((0, 2, 0), (0, 26, 0), "nether"),
            ((-8, 0, -8), (17, 36, 17)),
        )
        # The highest standing cell is one above the highest block coordinate.
        self.assertEqual(
            _terrain_box((0, 319, 0), (0, 319, 0), "overworld"), ((-8, 313, -8), (17, 9, 17)),
        )
        self.assertFalse(_too_far((0, 64, 0), (32, 88, 32)))
        self.assertTrue(_too_far((0, 64, 0), (32, 64, 33)))
        self.assertTrue(_too_far((0, 64, 0), (0, 89, 0)))

    def test_a_flat_route_is_read_planned_and_sent_with_the_runtime_contract(self):
        harness = self.make()
        harness.until(lambda: bool(harness.control.routes), "the route")
        self.assertEqual(harness.control.routes, [[(0, 64, 0), (4, 64, 0)]])
        self.assertEqual(harness.world.begins, [("overworld", (-8, 58, -8), (21, 16, 17))])
        route = next(params for method, params in harness.control.calls
                     if method == "navigate" and params["mode"] == "route")
        self.assertEqual((route["job"], route["waypointTolerance"], route["stallTicks"]), (7, 0.35, 30))
        operation = next(iter(harness.manager._operations.values()))
        # Five cells including the start anchor: 200 + 8 × 5 ticks from the accepted route, not from planning.
        self.assertAlmostEqual(operation.walk_deadline - harness.clock[0], 12.0)

        harness.control.phase = "confirming"
        harness.world.observed.update(x=4.5, y=64.0, z=0.5, onGround=True)
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "arrived")])
        self.assertEqual([(event.level, reason_text(event.data["reason"])) for event in harness.events],
                         [("info", "arrived")])

    def test_a_player_destination_routes_beside_the_player_not_into_their_cell(self):
        harness = self.make(radius=1)
        harness.until(lambda: bool(harness.control.routes), "the player-radius route")
        route = harness.control.routes[0]
        final = route[-1]
        self.assertNotEqual(final, (4, 64, 0))
        self.assertLessEqual(max(abs(final[0] - 4), abs(final[2] - 0)), 1)
        self.assertEqual(final[1], 64)
        self.assertTrue(all(not (x == 4 and z == 0 and abs(y - 64) <= 1) for x, y, z in route))

    def test_a_bot_starting_in_the_players_cell_takes_one_step_to_a_neighbour(self):
        harness = self.make(start=(4, 64, 0), goal=(4, 64, 0), radius=1)
        harness.until(lambda: bool(harness.control.routes), "the player-radius route")
        route = harness.control.routes[0]
        self.assertEqual(len(route), 2)
        self.assertEqual(route[0], (4, 64, 0))
        final = route[-1]
        self.assertNotEqual((final[0], final[2]), (4, 0))
        self.assertLessEqual(max(abs(final[0] - 4), abs(final[2] - 0)), 1)
        self.assertEqual(final[1], 64)

    def test_a_player_destination_that_stayed_is_confirmed_once_before_arrival(self):
        world = PlayerTargetWorld([(4, 64, 0)])
        sender = object()
        harness = self.make(radius=1, target_kind="player", parameters={"target": "me"}, sender=sender, world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "arrived")])
        self.assertEqual(len(world.resolutions), 1)
        self.assertEqual(world.resolutions[0][1], {"target": "me"})
        self.assertIs(world.resolutions[0][2], sender)
        self.assertEqual(harness.control.holds, [])
        self.assertEqual(len(harness.control.routes), 1)

    def test_a_player_destination_inside_the_arrival_tolerance_is_not_retargeted(self):
        for moved_goal in ((6, 64, 0), (4, 65, 0)):
            with self.subTest(moved_goal=moved_goal):
                world = PlayerTargetWorld([moved_goal])
                harness = self.make(radius=1, target_kind="player", parameters={"target": "me"},
                                    sender=object(), world=world)
                harness.until(lambda harness=harness: len(harness.control.routes) == 1, "the first route")
                self.confirm_current_route(harness)
                harness.finish_cycle()
                self.assertEqual(harness.control.finishes, [(7, "arrived")])
                self.assertEqual(len(world.resolutions), 1)
                self.assertEqual(harness.control.holds, [])
                self.assertEqual(len(harness.control.routes), 1)

    def test_a_player_destination_without_re_resolution_input_keeps_the_old_arrival_behavior(self):
        world = PlayerTargetWorld([(99, 64, 0)])
        harness = self.make(radius=1, target_kind="player", world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(world.resolutions, [])

    def test_a_player_destination_five_blocks_away_is_replanned_then_rechecked(self):
        world = PlayerTargetWorld([(9, 64, 0), (9, 64, 0)])
        harness = self.make(radius=1, target_kind="player", parameters={"target": "me"}, sender=object(), world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.until(lambda: len(harness.control.routes) == 2, "the retargeted route")
        self.assertEqual(harness.control.holds, [7])
        self.assertEqual(len(harness.world.begins), 2)
        operation = next(iter(harness.manager._operations.values()))
        self.assertEqual((operation.retargets, operation.replans), (1, 0))
        final = harness.control.routes[1][-1]
        self.assertLessEqual(max(abs(final[0] - 9), abs(final[2] - 0)), 1)
        self.assertNotEqual((final[0], final[2]), (9, 0))

        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertEqual(len(world.resolutions), 2)
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "arrived")])

    def test_a_player_who_keeps_moving_ends_as_target_moved_after_the_retarget_cap(self):
        world = PlayerTargetWorld([(9 + 5 * index, 64, 0) for index in range(MAX_RETARGETS + 1)])
        harness = self.make(radius=1, target_kind="player", parameters={"target": "me"}, sender=object(), world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        for route_count in range(2, MAX_RETARGETS + 2):
            harness.until(lambda route_count=route_count: len(harness.control.routes) == route_count,
                          f"retargeted route {route_count}")
            self.confirm_current_route(harness)

        harness.finish_cycle()
        self.assertEqual(len(world.resolutions), MAX_RETARGETS + 1)
        self.assertEqual(len(harness.control.routes), MAX_RETARGETS + 1)
        self.assertEqual(len(harness.control.holds), MAX_RETARGETS)
        self.assertEqual(harness.control.finishes, [(7, "stuck")])  # the runtime's smaller vocabulary
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "target moved")])
        self.assertEqual(reason_text(harness.events[0].data["reason"]), "the player kept moving away")

    def test_a_player_destination_that_cannot_be_resolved_again_is_target_lost(self):
        world = PlayerTargetWorld([], error=ValueError("player is offline"))
        harness = self.make(radius=1, target_kind="player", parameters={"target": "me"}, sender=object(), world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        # The runtime's smaller vocabulary; never no_path, which chain treats as "teleport instead".
        self.assertEqual(harness.control.finishes, [(7, "stuck")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "target lost")])
        self.assertEqual(reason_text(harness.events[0].data["reason"]), "the player left or changed dimension")

    def test_a_named_player_destination_is_resolved_again_without_the_command_sender(self):
        world = PlayerTargetWorld([(4, 64, 0)])
        sender = object()
        harness = self.make(radius=1, target_kind="player", parameters={"target": "Steve"}, sender=sender, world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(len(world.resolutions), 1)
        self.assertIsNot(world.resolutions[0][2], sender)
        self.assertIsInstance(world.resolutions[0][2], Principal)

    def test_me_is_resolved_again_with_the_command_sender(self):
        world = PlayerTargetWorld([(4, 64, 0)])
        sender = object()
        harness = self.make(radius=1, target_kind="player", parameters={"target": "me"}, sender=sender, world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertIs(world.resolutions[0][2], sender)

    def test_a_coordinate_destination_is_not_resolved_again_on_arrival(self):
        world = PlayerTargetWorld([(99, 64, 0)])
        harness = self.make(parameters={"coordinates": [4, 64, 0]}, sender=object(), world=world)
        harness.until(lambda: len(harness.control.routes) == 1, "the coordinate route")
        self.confirm_current_route(harness)
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "arrived")])
        self.assertEqual(world.resolutions, [])

    def test_too_far_is_finished_without_a_terrain_read_and_reported_exactly(self):
        harness = self.make(goal=(65, 64, 0))
        harness.finish_cycle()
        self.assertEqual(harness.world.begins, [])
        self.assertEqual(harness.control.finishes, [(7, "too_far")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "too_far")])
        self.assertEqual(reason_text(harness.events[0].data["reason"]),
                         "the destination is too far to walk (at most 64 blocks horizontally and 24 vertically)")

    def test_a_finish_answer_lost_after_apply_is_still_recorded_from_the_runtime_witness(self):
        harness = self.make(goal=(65, 64, 0), control=LostFinishControl())
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "too_far")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "too_far")])
        self.assertEqual(reason_text(harness.events[0].data["reason"]),
                         "the destination is too far to walk (at most 64 blocks horizontally and 24 vertically)")

    def test_no_path_and_node_limit_are_distinguished_for_the_script_record(self):
        blocked = {(x, y, z) for x, z in ((1, 0), (-1, 0), (0, 1), (0, -1)) for y in (64, 65)}
        harness = self.make(world=TerrainWorld(extra_solid=blocked))
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "no_path")])
        self.assertEqual(harness.jobs.records[0][3], "no_path")

        limited = self.make()
        with patch("endbotd.goto.find_path", return_value=PathResult("node_limit", (), 0, 20000)):
            limited.finish_cycle()
        self.assertEqual(limited.control.finishes, [(7, "no_path")])  # the runtime's smaller vocabulary
        self.assertEqual(limited.jobs.records, [(IDENTITY, "goto", 7, "node_limit")])
        self.assertEqual(reason_text(limited.events[0].data["reason"]), "the walking path search grew too large")

    def test_unknown_terrain_is_reread_before_no_path_is_declared(self):
        harness = self.make(world=UnknownReadsWorld(1))
        harness.until(lambda: len(harness.control.routes) == 1, "the route after the fresh read")
        self.assertEqual(len(harness.world.begins), 2)
        self.assertEqual(len(harness.control.holds), 1)

        impossible = self.make(world=UnknownReadsWorld(3))
        impossible.finish_cycle()
        self.assertEqual(len(impossible.world.begins), 3)
        self.assertEqual(impossible.control.finishes, [(7, "no_path")])
        self.assertEqual(impossible.jobs.records, [(IDENTITY, "goto", 7, "no_path")])

    def test_a_read_that_never_completes_times_out_and_cancels_the_read(self):
        harness = self.make(world=TerrainWorld(state="reading"))
        harness.pump(2)  # begin the read
        self.assertEqual(len(harness.world.begins), 1)
        harness.clock[0] += 15.1
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "no_path")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "read timeout")])
        self.assertEqual(harness.world.cancels, ["read-1"])
        self.assertEqual(reason_text(harness.events[0].data["reason"]), "the terrain could not be read in time")

    def test_a_stall_rereads_terrain_and_replans_the_same_job_at_most_twice(self):
        harness = self.make()
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        for count in (2, 3):
            harness.control.phase = "stalled"
            harness.until(lambda count=count: len(harness.control.routes) == count, f"route {count}")
            self.assertEqual(len(harness.control.holds), count - 1)
            self.assertEqual(len(harness.world.begins), count)
            self.assertEqual(harness.control.routes[-1], [(0, 64, 0), (4, 64, 0)])

        harness.control.phase = "stalled"
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "stuck")])
        self.assertEqual(harness.jobs.records, [(IDENTITY, "goto", 7, "stuck")])
        self.assertEqual(len(harness.world.begins), 3)  # the first attempt plus two replans

    def test_the_route_walk_timeout_finishes_stuck_without_using_a_replan(self):
        harness = self.make()
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        harness.clock[0] += 12.1  # five cells: 200 + 8 × 5 ticks
        harness.finish_cycle()
        self.assertEqual(harness.control.finishes, [(7, "stuck")])
        self.assertEqual(len(harness.world.begins), 1)
        self.assertEqual(harness.control.holds, [])

    def test_an_authoritative_position_far_beside_the_active_segment_replans(self):
        harness = self.make()
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        harness.world.observed.update(z=3.0)
        harness.until(lambda: len(harness.control.holds) == 1, "the corridor replan")
        self.assertFalse(harness.control.finishes)
        harness.until(lambda: len(harness.control.routes) == 2, "the corridor replacement route")
        self.assertEqual(len(harness.world.begins), 2)

    def test_failed_confirmation_replans_instead_of_trusting_prediction(self):
        harness = self.make()
        harness.until(lambda: len(harness.control.routes) == 1, "the first route")
        harness.control.phase = "confirming"
        harness.world.observed.update(x=0.5, y=64.0, z=0.5, onGround=True)
        harness.until(lambda: len(harness.control.holds) == 1, "the confirmation replan")
        self.assertFalse(harness.control.finishes)
        harness.until(lambda: len(harness.control.routes) == 2, "the replacement route")
        self.assertEqual(len(harness.world.begins), 2)

    def test_a_stale_route_cannot_affect_a_replacement_job(self):
        harness = self.make()
        harness.until(lambda: bool(harness.world.begins), "planning")
        harness.control.job = 8  # a newer prepare replaced job 7 before the route reached the runtime
        harness.until(lambda: not harness.manager.active(), "the stale orchestration to drop")
        self.assertEqual(harness.control.routes, [])
        self.assertEqual(harness.control.finishes, [])
        self.assertEqual(harness.events, [])

    def test_a_stale_finish_neither_terminates_nor_reports_over_a_replacement_job(self):
        harness = self.make(goal=(65, 64, 0))
        harness.pump()  # too_far is known, but its finish has not reached the runtime yet
        harness.control.job = 8
        harness.until(lambda: not harness.manager.active(), "the stale finish orchestration to drop")
        self.assertEqual(harness.control.finishes, [])
        self.assertEqual(harness.jobs.records, [])
        self.assertEqual(harness.events, [])

    def test_the_planner_executor_is_single_worker_and_serial(self):
        manager = GotoManager(NavigationControl(), TerrainWorld(), autostart=False)
        self.addCleanup(manager.close)
        active = [0]
        most_active = [0]
        lock = threading.Lock()

        def work():
            with lock:
                active[0] += 1
                most_active[0] = max(most_active[0], active[0])
            time.sleep(0.01)
            with lock:
                active[0] -= 1

        futures = [manager._planner.submit(work) for _ in range(4)]
        for future in futures:
            future.result(1)
        self.assertEqual(most_active[0], 1)

    def test_runtime_reported_ends_drop_the_orchestration_without_a_finish_call(self):
        harness = self.make()
        harness.pump()
        harness.control.ended = {"job": 7, "reason": "stopped"}
        harness.control.job = None
        harness.pump(2)
        self.assertEqual(harness.manager.active(), 0)
        self.assertEqual(harness.control.finishes, [])
        self.assertEqual(harness.events, [])  # stopped is a commanded end

    def test_a_reset_runtime_without_an_end_witness_is_reported_as_disconnected(self):
        harness = self.make()
        harness.pump()
        harness.control.job = None  # input state reset: neither the job nor its ended witness survives
        harness.finish_cycle()
        self.assertEqual([(event.level, reason_text(event.data["reason"])) for event in harness.events],
                         [("warning", "canceled because the Bot disconnected")])

    def test_a_newer_end_witness_still_means_this_job_was_replaced_not_disconnected(self):
        harness = self.make()
        harness.pump()
        harness.control.job = None
        harness.control.ended = {"job": 8, "reason": "arrived"}
        harness.finish_cycle()
        self.assertEqual(harness.events, [])

    def test_a_missing_or_identity_changed_bot_does_not_retry_until_the_hard_timeout(self):
        class MissingControl(NavigationControl):
            def request(self, method, **params):
                if method == "status":
                    raise RuntimeControlError("not_found", "missing")
                return super().request(method, **params)

        harness = self.make(control=MissingControl())
        harness.pump()
        self.assertEqual(harness.manager.active(), 0)
        self.assertEqual(reason_text(harness.events[0].data["reason"]), "canceled because the Bot disconnected")

    def test_interaction_matrix_ends_are_player_visible_localized_failures(self):
        for runtime_reason, template in (
            ("mining started", "canceled by mining"),
            ("container opened", "canceled because a container opened"),
            ("dimension changed", "canceled by dimension change"),
            ("died", "canceled by death"),
            ("disconnected", "canceled because the Bot disconnected"),
        ):
            with self.subTest(runtime_reason=runtime_reason):
                harness = self.make()
                harness.pump()
                harness.control.ended = {"job": 7, "reason": runtime_reason}
                harness.control.job = None
                harness.pump(2)
                self.assertEqual(len(harness.events), 1)
                self.assertEqual(harness.events[0].level, "warning")
                self.assertEqual(reason_text(harness.events[0].data["reason"]), template)

    def test_prepare_uses_the_hard_timeout_contract(self):
        self.assertEqual(HARD_TIMEOUT_TICKS, 3600)
        self.assertTrue(_valid_route(((0, 320, 0),), "overworld"))  # feet on a y=319 block
        self.assertFalse(_valid_route(((0, 321, 0),), "overworld"))
        self.assertTrue(_valid_route(((0, 128, 0),), "nether"))
        self.assertFalse(_valid_route(((0, -1, 0),), "nether"))
        self.assertFalse(_valid_route(((0, 64, 0), (1, 64, 1)), "overworld"))


if __name__ == "__main__":
    unittest.main()
