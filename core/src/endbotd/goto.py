"""Endbotd's asynchronous orchestration of one public ``goto`` job per navigation job."""

from __future__ import annotations

import copy
import math
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import pairwise

from endbot_core.control import RuntimeControlError
from endbot_core.events import Event, reason
from endbot_core.goto_reasons import GOTO_REASONS
from endbot_core.pathfinding import UNKNOWN, find_path, simplify
from endbot_core.pathfinding import standing_cell as feet_cell
from endbot_core.principal import Principal, names_caller
from endbot_core.terrain_wire import decode_snapshot

HORIZONTAL_RANGE = 64
VERTICAL_RANGE = 24
HORIZONTAL_MARGIN = 8
BELOW_MARGIN = 6
ABOVE_MARGIN = 9
MAX_NODES = 20_000
MAX_REPLANS = 2
MAX_RETARGETS = 4
MAX_WAYPOINTS = 256
MAX_COORDINATE = 30_000_000
READ_TIMEOUT_SECONDS = 15.0
CONFIRM_TIMEOUT_TICKS = 20
HARD_TIMEOUT_TICKS = 3_600
WALK_BASE_TICKS = 200
WALK_TICKS_PER_CELL = 8
WALK_MAX_TICKS = 2_400
TICK_SECONDS = 1 / 20
POLL_SECONDS = 0.20
RETRY_SECONDS = 0.25
CORRIDOR_SECONDS = 1.0
CORRIDOR_LATERAL_BLOCKS = 0.8
HARD_TIMEOUT_GRACE_SECONDS = 5.0
WAYPOINT_TOLERANCE = 0.35
VERTICAL_TOLERANCE = 0.25
RETARGET_HORIZONTAL_TOLERANCE = 2
RETARGET_VERTICAL_TOLERANCE = 1
DIMENSION_HEIGHTS = {"overworld": (-64, 319), "nether": (0, 127), "the_end": (0, 255)}
DIMENSION_NAMES = {"overworld": "overworld", "nether": "nether", "theend": "the_end", "the_end": "the_end"}

# The runtime accepts only its own terminal vocabulary. Detailed endbotd failures are still reported to the
# starter and to job.finished with their exact reason; the runtime job ends as the nearest class.
RUNTIME_FINISH_REASONS = {
    "arrived": "arrived",
    "too_far": "too_far",
    "no_path": "no_path",
    "node_limit": "no_path",
    "read timeout": "no_path",
    "target moved": "stuck",
    # Never a chain teleport-fallback class: a wait that reads the runtime end before the detailed reason is
    # recorded must not teleport after a player who left the dimension.
    "target lost": "stuck",
    "stuck": "stuck",
}

# Only an explicit stop/replacement is already answered by the command that caused it. Mining and containers
# end navigation as their own interaction causes, and the starter still receives the localized job end notice.
SILENT_ENDS = frozenset({"stopped", "replaced"})


def canonical_dimension(value: object) -> str:
    return DIMENSION_NAMES.get(str(value or "").lower(), str(value or "").lower())


def standing_cell(position) -> tuple[int, int, int]:
    feet = [position[axis] for axis in ("x", "y", "z")] if isinstance(position, dict) else position
    return tuple(feet_cell(feet))


def _cell(value) -> tuple[int, int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(type(item) is not int for item in value):
        raise ValueError("goto cells must be integer triples")
    return tuple(value)


def _too_far(start, goal) -> bool:
    return (abs(start[0] - goal[0]) + abs(start[2] - goal[2]) > HORIZONTAL_RANGE
            or abs(start[1] - goal[1]) > VERTICAL_RANGE)


def _terrain_box(start, goal, dimension):
    low, high = DIMENSION_HEIGHTS.get(dimension, DIMENSION_HEIGHTS["overworld"])
    min_x = min(start[0], goal[0]) - HORIZONTAL_MARGIN
    min_z = min(start[2], goal[2]) - HORIZONTAL_MARGIN
    max_x = max(start[0], goal[0]) + HORIZONTAL_MARGIN
    max_z = max(start[2], goal[2]) + HORIZONTAL_MARGIN
    min_y = max(min(start[1], goal[1]) - BELOW_MARGIN, low)
    # Feet can stand one above the highest block coordinate; the snapshot must also contain their head cell.
    max_y = min(max(start[1], goal[1]) + ABOVE_MARGIN, high + 2)
    return (min_x, min_y, min_z), (max_x - min_x + 1, max_y - min_y + 1, max_z - min_z + 1)


def _valid_route(waypoints, dimension) -> bool:
    if not 1 <= len(waypoints) <= MAX_WAYPOINTS:
        return False
    low, high = DIMENSION_HEIGHTS.get(dimension, DIMENSION_HEIGHTS["overworld"])
    for waypoint in waypoints:
        x, y, z = waypoint
        if abs(x) > MAX_COORDINATE or abs(z) > MAX_COORDINATE or not low <= y <= high + 1:
            return False
    for before, after in pairwise(waypoints):
        dx, dz = after[0] - before[0], after[2] - before[2]
        if (dx == 0 and dz == 0) or (dx != 0 and dz != 0):
            return False
    return True


@dataclass
class _GotoOperation:
    name: str
    identity: str
    job: int
    resolved: dict
    source: object
    started: float
    state: str = "reading"
    start: tuple[int, int, int] = (0, 0, 0)
    replans: int = 0
    read_id: str | None = None
    read_since: float = 0.0
    next_action: float = 0.0
    planner: object | None = None
    terrain_unknown: bool = False
    route: tuple[tuple[int, int, int], ...] = ()
    final: tuple[int, int, int] = (0, 0, 0)
    walk_deadline: float = math.inf
    walk_ticks: int = 0
    confirm_since: float | None = None
    next_corridor: float = math.inf
    finish_reason: str | None = None
    occurrence_sent: bool = False
    notice_sent: bool = False
    errors: int = 0
    dimension: str = "overworld"
    goal: tuple[int, int, int] = (0, 0, 0)
    goal_radius: int = 0
    target_parameters: dict | None = None
    target_sender: object | None = None
    retargets: int = 0
    deadline: float = field(default=math.inf)


class GotoManager:
    """One serialized planner, plus a small orchestration worker that never shares the command worker.

    ``start`` only queues validated immutable resolution data. Terrain reads, world observations, runtime
    polls and route control calls all happen on the manager thread; only the pure A* search is delegated to
    the single planner worker, which serializes searches without blocking either endbotd loop.
    """

    def __init__(self, control, world, *, jobs=None, publish: Callable[[Event], None] | None = None,
                 clock: Callable[[], float] = time.monotonic, autostart: bool = True,
                 log: Callable[[str, str], None] | None = None) -> None:
        self.control = control
        self.world = world
        self.jobs = jobs
        self.publish = publish
        self.clock = clock
        self._log = log or (lambda level, message: None)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._pending = []
        self._operations: dict[tuple[str, int], _GotoOperation] = {}
        self._planner = ThreadPoolExecutor(max_workers=1, thread_name_prefix="endbotd-goto-planner")
        self._thread = threading.Thread(target=self._loop, name="endbotd-goto", daemon=True)
        if autostart:
            self._thread.start()

    def start(self, *, name: str, identity: str, job: int, resolved: dict, source=None,
              parameters=None, sender=None) -> None:
        """Begin orchestrating an already prepared runtime navigation job."""
        start, goal = _cell(resolved.get("start")), _cell(resolved.get("goal"))
        goal_radius = resolved.get("goalRadius", 0)
        if type(goal_radius) is not int or goal_radius not in {0, 1}:
            raise ValueError("invalid goto resolution")
        player_target = resolved.get("targetKind") == "player" and isinstance(parameters, dict)
        now = self.clock()
        operation = _GotoOperation(
            name=name, identity=identity, job=job, resolved=dict(resolved),
            source=Principal() if source is None else source, started=now,
            start=start, goal=goal, goal_radius=goal_radius,
            dimension=canonical_dimension(resolved.get("dimension")),
            target_parameters=copy.deepcopy(parameters) if player_target else None,
            # Only `me` needs the command sender again; a named player is looked up by name, so the job keeps
            # working after the sender logs out, like any other job.
            target_sender=(
                (sender if names_caller(parameters.get("target")) else Principal()) if player_target else None
            ),
            deadline=now + HARD_TIMEOUT_TICKS * TICK_SECONDS + HARD_TIMEOUT_GRACE_SECONDS,
        )
        with self._lock:
            self._pending.append(operation)

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join(2)
        with self._lock:
            operations = tuple(self._operations.values())
            self._operations.clear()
            self._pending.clear()
        for operation in operations:
            self._cancel_read(operation)
        self._planner.shutdown(wait=False, cancel_futures=True)

    def active(self) -> int:
        """How many orchestrations are currently tracked; used by tests and diagnostics."""
        with self._lock:
            return len(self._operations) + len(self._pending)

    def poll(self) -> None:
        """Advance every operation once. The worker calls this; tests may call it with a fake clock."""
        now = self.clock()
        with self._lock:
            while self._pending:
                operation = self._pending.pop(0)
                operation.next_action = now
                operation.read_since = now
                self._operations[(operation.identity, operation.job)] = operation
            operations = tuple(self._operations.values())
        for operation in operations:
            try:
                self._step(operation, now)
            except Exception as error:  # noqa: BLE001 - one bad adapter answer must not kill every goto
                operation.errors += 1
                operation.next_action = now + min(RETRY_SECONDS * operation.errors, 2.0)
                if operation.errors in {1, 5, 20}:
                    self._log("warning", f"goto orchestration for {operation.name} retrying after "
                                         f"{type(error).__name__}: {error}")
            if now >= operation.deadline and operation.state != "done":
                self._drop(operation)

    def _loop(self) -> None:
        while not self._closed.wait(POLL_SECONDS):
            self.poll()

    def _remove(self, operation) -> None:
        with self._lock:
            if self._operations.get((operation.identity, operation.job)) is operation:
                del self._operations[(operation.identity, operation.job)]

    def _drop(self, operation, ended_reason: str | None = None) -> None:
        self._cancel_read(operation)
        if ended_reason is not None:
            self._notice(operation, ended_reason)
        operation.state = "done"
        self._remove(operation)

    def _cancel_read(self, operation) -> None:
        read_id, operation.read_id = operation.read_id, None
        if read_id and self.world is not None:
            try:
                self.world.terrain_cancel(read_id)
            except Exception:  # noqa: BLE001, S110 - cancellation is best effort during replacement/shutdown
                pass

    def _status(self, operation):
        return self.control.request("status", name=operation.name, expectedIdentityId=operation.identity)

    def _runtime_end(self, status, operation) -> str | None:
        """The runtime's terminal reason when this job is no longer its current navigation job."""
        if not isinstance(status, dict) or status.get("identityId") != operation.identity:
            return "disconnected"
        inputs = status.get("inputs") or {}
        navigation = inputs.get("navigation") or {}
        if navigation.get("job") == operation.job:
            return None
        ended = (inputs.get("ended") or {}).get("goto") or {}
        if ended.get("job") == operation.job and isinstance(ended.get("reason"), str):
            return ended["reason"]
        if type(navigation.get("job")) is int or (type(ended.get("job")) is int and ended["job"] > operation.job):
            # Another navigation owns or owned the channel. If a still newer end overwrote this job's witness,
            # the cause remains its replacement even when that replacement has itself already ended.
            return "replaced"
        # The runtime keeps the last end indefinitely. No current job and no witness means its input state
        # was reset (normally by a disconnect or restart), not an ordinary successful finish.
        return "disconnected"

    def _step(self, operation, now: float) -> None:
        if operation.state == "done":
            return
        if now < operation.next_action:
            return
        try:
            status = self._status(operation)
        except RuntimeControlError as error:
            if error.code in {"not_found", "not_online", "offline", "identity_changed"}:
                self._drop(operation, "disconnected")
                return
            raise
        navigation = ((status.get("inputs") or {}).get("navigation") or {}) if isinstance(status, dict) else {}
        ended = self._runtime_end(status, operation)
        if ended is not None:
            if (operation.state == "finishing"
                    and ended == RUNTIME_FINISH_REASONS.get(operation.finish_reason or "no_path", "no_path")):
                # A lost finish answer can still have been applied; the runtime end is the witness.
                self._record_finish(operation)
            self._drop(operation, ended)
            return
        if operation.state == "reading":
            self._step_read(operation, now)
        elif operation.state == "planning":
            self._step_planning(operation, now)
        elif operation.state == "routing":
            self._step_routing(operation, now)
        elif operation.state == "walking":
            self._step_walking(operation, navigation, now)
        elif operation.state == "holding":
            self._step_holding(operation, now)
        elif operation.state == "finishing":
            self._step_finishing(operation, now)

    def _step_read(self, operation, now: float) -> None:
        if self.world is None:
            self._finish(operation, "no_path")
            return
        if now - operation.read_since >= READ_TIMEOUT_SECONDS:
            self._finish(operation, "read timeout")
            return
        if _too_far(operation.start, operation.goal):
            self._finish(operation, "too_far")
            return
        if operation.read_id is None:
            origin, size = _terrain_box(operation.start, operation.goal, operation.dimension)
            try:
                answer = self.world.terrain_begin(operation.dimension, list(origin), list(size))
            except Exception:  # noqa: BLE001 - a missing plugin/link is retried within the read budget
                operation.next_action = now + RETRY_SECONDS
                return
            read_id = answer.get("readId") if isinstance(answer, dict) else None
            if not isinstance(read_id, str) or not read_id:
                operation.next_action = now + RETRY_SECONDS
                return
            operation.read_id = read_id
            operation.terrain_unknown = False
            operation.next_action = now + POLL_SECONDS
            return
        try:
            report = self.world.terrain_status(operation.read_id, snapshot=True)
        except Exception:  # noqa: BLE001 - a missing plugin/link is retried within the read budget
            operation.next_action = now + RETRY_SECONDS
            return
        state = report.get("state") if isinstance(report, dict) else None
        if state in {"queued", "reading"}:
            operation.next_action = now + POLL_SECONDS
            return
        if state != "complete":
            # A plugin-side read timeout or restart invalidates this id. Start another read while the
            # endbotd-side budget remains; stale reads are never treated as pathable terrain.
            operation.read_id = None
            operation.next_action = now + RETRY_SECONDS
            return
        try:
            terrain = decode_snapshot(report.get("snapshot"))
        except (TypeError, ValueError):
            # A malformed completed snapshot will not improve by asking for the same id again.
            self._cancel_read(operation)
            operation.next_action = now + RETRY_SECONDS
            return
        operation.read_id = None
        operation.terrain_unknown = UNKNOWN in terrain.cells
        operation.planner = self._planner.submit(
            find_path, terrain, operation.start, operation.goal, max_nodes=MAX_NODES,
            goal_radius=operation.goal_radius, exclude_goal=operation.goal_radius == 1,
        )
        operation.state = "planning"

    def _step_planning(self, operation, now: float) -> None:
        future = operation.planner
        if future is None:
            operation.state = "reading"
            return
        if not future.done():
            return
        operation.planner = None
        try:
            result = future.result()
        except Exception:  # noqa: BLE001 - planner failures are not pathable terrain
            self._finish(operation, "no_path")
            return
        if result.status != "found":
            if result.status != "node_limit" and operation.terrain_unknown:
                # Unloaded chunks are UNKNOWN rather than solid. A later chunk load can make the same public job
                # pathable, so use the bounded replans before declaring that there is no path.
                self._replan_or_finish(operation, now, exhausted="no_path")
                return
            self._finish(operation, "node_limit" if result.status == "node_limit" else "no_path")
            return
        cells = list(simplify(result.path))
        if len(cells) > 1 and cells[0][0] == cells[1][0] and cells[0][2] == cells[1][2]:
            # A* may lower the first cell once for a fractionally rounded start. That adjustment is an anchor,
            # not a walkable horizontal segment, and neither runtime accepts a vertical-only route segment.
            cells.pop(0)
        waypoints = tuple(tuple(cell) for cell in cells)
        if not _valid_route(waypoints, operation.dimension):
            self._finish(operation, "no_path")
            return
        operation.route = waypoints
        operation.final = waypoints[-1]
        path_length = max(1, len(result.path))
        operation.walk_ticks = min(WALK_MAX_TICKS, WALK_BASE_TICKS + WALK_TICKS_PER_CELL * path_length)
        operation.walk_deadline = math.inf
        operation.state = "routing"

    def _step_routing(self, operation, now: float) -> None:
        try:
            result = self.control.request(
                "navigate", name=operation.name, expectedIdentityId=operation.identity, mode="route",
                job=operation.job, waypoints=[list(cell) for cell in operation.route],
                waypointTolerance=WAYPOINT_TOLERANCE, stallTicks=30,
            )
        except RuntimeControlError as error:
            if error.code in {"not_found", "not_online", "offline", "identity_changed"}:
                self._drop(operation)
                return
            operation.next_action = now + RETRY_SECONDS
            return
        if not isinstance(result, dict) or result.get("current") is not True:
            self._drop(operation)
            return
        operation.confirm_since = None
        operation.walk_deadline = now + operation.walk_ticks * TICK_SECONDS
        operation.next_corridor = now + CORRIDOR_SECONDS
        operation.state = "walking"

    def _step_walking(self, operation, navigation, now: float) -> None:
        phase = navigation.get("phase")
        if phase == "stalled":
            self._replan_or_finish(operation, now)
            return
        if phase == "walking" and now >= operation.walk_deadline:
            self._finish(operation, "stuck")
            return
        if phase == "walking" and now >= operation.next_corridor:
            operation.next_corridor = now + CORRIDOR_SECONDS
            if self._off_corridor(operation, navigation):
                self._replan_or_finish(operation, now)
                return
        if phase != "confirming":
            return
        if operation.confirm_since is None:
            operation.confirm_since = now
        arrived = False
        if self.world is not None:
            try:
                observed = self.world.observe(operation.identity)
            except Exception:  # noqa: BLE001 - an observation gap uses the confirmation timeout
                observed = None
            arrived = self._arrived(observed, operation)
        if arrived:
            self._arrive_or_retarget(operation, now)
        elif now - operation.confirm_since >= CONFIRM_TIMEOUT_TICKS * TICK_SECONDS:
            self._replan_or_finish(operation, now)

    def _arrive_or_retarget(self, operation, now: float) -> None:
        """Finish at a fixed destination, or first make sure a player destination is still there."""
        if self.world is None or operation.target_parameters is None:
            self._finish(operation, "arrived")
            return
        try:
            resolved = self.world.resolve_goto(
                operation.identity, copy.deepcopy(operation.target_parameters), operation.target_sender)
            start, goal = _cell(resolved.get("start")), _cell(resolved.get("goal"))
            dimension = canonical_dimension(resolved.get("dimension", operation.dimension))
            goal_radius = resolved.get("goalRadius", 1)
            if (resolved.get("targetKind", "player") != "player" or goal_radius != 1
                    or dimension != operation.dimension):
                raise ValueError("invalid player goto resolution")
        except Exception:  # noqa: BLE001 - the target is gone whenever its destination cannot be resolved again
            self._finish(operation, "target lost")
            return
        old = operation.goal
        if (max(abs(goal[0] - old[0]), abs(goal[2] - old[2])) <= RETARGET_HORIZONTAL_TOLERANCE
                and abs(goal[1] - old[1]) <= RETARGET_VERTICAL_TOLERANCE):
            self._finish(operation, "arrived")
            return
        if operation.retargets >= MAX_RETARGETS:
            self._finish(operation, "target moved")
            return
        operation.retargets += 1
        operation.start = start
        operation.goal = goal
        operation.goal_radius = goal_radius
        operation.dimension = dimension
        self._hold_for_replan(operation, now)

    def _off_corridor(self, operation, navigation) -> bool:
        """Whether BDS puts the Bot implausibly beside the active cardinal segment.

        The runtime's own stall detector is deliberately conservative. A large sideways correction can otherwise
        consume the whole walking budget while steering back through a wall. Only lateral distance is checked:
        vertical position is nonlinear during steps and drops, and longitudinal overshoot is a normal part of both.
        """
        if self.world is None or not operation.route:
            return False
        try:
            observed = self.world.observe(operation.identity)
        except Exception:  # noqa: BLE001 - an observation gap retries at the next corridor poll
            return False
        if not isinstance(observed, dict) or canonical_dimension(observed.get("dimension")) != operation.dimension:
            return False
        waypoint = navigation.get("waypoint")
        if type(waypoint) is not int:
            return False
        index = min(max(waypoint, 0), len(operation.route) - 1)
        before = operation.start if index == 0 else operation.route[index - 1]
        after = operation.route[index]
        try:
            x, z = float(observed["x"]), float(observed["z"])
        except (KeyError, TypeError, ValueError):
            return False
        if after[0] != before[0]:
            lateral = abs(z - (before[2] + 0.5))
        elif after[2] != before[2]:
            lateral = abs(x - (before[0] + 0.5))
        else:
            return False
        return lateral > CORRIDOR_LATERAL_BLOCKS

    @staticmethod
    def _arrived(observed, operation) -> bool:
        if not isinstance(observed, dict) or canonical_dimension(observed.get("dimension")) != operation.dimension:
            return False
        if observed.get("onGround") is not True:
            return False
        final = operation.final
        try:
            horizontal = math.hypot(float(observed["x"]) - (final[0] + 0.5),
                                    float(observed["z"]) - (final[2] + 0.5))
            vertical = abs(float(observed["y"]) - final[1])
        except (KeyError, TypeError, ValueError):
            return False
        return horizontal <= WAYPOINT_TOLERANCE and vertical <= VERTICAL_TOLERANCE

    @staticmethod
    def _hold_for_replan(operation, now: float) -> None:
        operation.state = "holding"
        operation.next_action = now

    def _replan_or_finish(self, operation, now: float, *, exhausted: str = "stuck") -> None:
        if operation.replans >= MAX_REPLANS:
            self._finish(operation, exhausted)
            return
        operation.replans += 1
        self._hold_for_replan(operation, now)

    def _step_holding(self, operation, now: float) -> None:
        try:
            result = self.control.request(
                "navigate", name=operation.name, expectedIdentityId=operation.identity,
                mode="hold", job=operation.job,
            )
        except RuntimeControlError as error:
            if error.code in {"not_found", "not_online", "offline", "identity_changed"}:
                self._drop(operation)
                return
            operation.next_action = now + RETRY_SECONDS
            return
        if not isinstance(result, dict) or result.get("current") is not True:
            self._drop(operation)
            return
        try:
            observed = self.world.observe(operation.identity) if self.world is not None else None
        except Exception:  # noqa: BLE001 - an observation gap retries the hold
            observed = None
        if not isinstance(observed, dict) or canonical_dimension(observed.get("dimension")) != operation.dimension:
            operation.next_action = now + RETRY_SECONDS
            return
        try:
            operation.start = standing_cell(observed)
        except (KeyError, TypeError, ValueError):
            operation.next_action = now + RETRY_SECONDS
            return
        operation.read_id = None
        operation.read_since = now
        operation.confirm_since = None
        operation.walk_deadline = math.inf
        operation.state = "reading"

    def _finish(self, operation, internal_reason: str) -> None:
        if operation.state in {"done", "finishing"}:
            return
        self._cancel_read(operation)
        operation.state = "finishing"
        operation.finish_reason = internal_reason
        operation.next_action = self.clock()

    def _record_finish(self, operation) -> None:
        """Record and publish endbotd's detailed reason only after the runtime accepted it for this job."""
        internal = operation.finish_reason or "no_path"
        if self.jobs is not None and not operation.occurrence_sent:
            operation.occurrence_sent = True
            self.jobs.finished(operation.identity, "goto", operation.job, internal)
        self._notice(operation, internal)

    def _step_finishing(self, operation, now: float) -> None:
        internal = operation.finish_reason or "no_path"
        runtime_reason = RUNTIME_FINISH_REASONS.get(internal, "no_path")
        try:
            result = self.control.request(
                "navigate", name=operation.name, expectedIdentityId=operation.identity,
                mode="finish", job=operation.job, reason=runtime_reason,
            )
        except RuntimeControlError as error:
            if error.code in {"not_found", "not_online", "offline", "identity_changed"}:
                self._drop(operation)
                return
            operation.next_action = now + RETRY_SECONDS
            return
        if not isinstance(result, dict) or result.get("current") is not True:
            self._drop(operation)
            return
        self._record_finish(operation)
        operation.state = "done"
        self._remove(operation)

    def _notice(self, operation, terminal: str) -> None:
        if self.publish is None or operation.notice_sent or terminal in SILENT_ENDS or terminal == "ended":
            return
        operation.notice_sent = True
        if terminal == "arrived":
            template, level = "arrived", "info"
        else:
            template, level = GOTO_REASONS.get(terminal, terminal), "warning"
        try:
            self.publish(Event(operation.source, "job.ended", {
                "bot": operation.name, "job": "goto", "reason": reason(template), "occurrence": False,
            }, level))
        except Exception as error:  # noqa: BLE001 - a notice must never strand a navigation job
            self._log("warning", f"goto completion notice failed for {operation.name}: {error}")


__all__ = [
    "ABOVE_MARGIN",
    "BELOW_MARGIN",
    "CONFIRM_TIMEOUT_TICKS",
    "HARD_TIMEOUT_TICKS",
    "HORIZONTAL_MARGIN",
    "HORIZONTAL_RANGE",
    "MAX_NODES",
    "MAX_REPLANS",
    "MAX_RETARGETS",
    "READ_TIMEOUT_SECONDS",
    "VERTICAL_RANGE",
    "WALK_BASE_TICKS",
    "WALK_MAX_TICKS",
    "WALK_TICKS_PER_CELL",
    "GotoManager",
    "canonical_dimension",
    "standing_cell",
]
