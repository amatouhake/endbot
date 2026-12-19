"""Pure A* path search for walking Bots over a static block grid."""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass
from itertools import count

OPEN = 0
SOLID = 1
HAZARD = 2
LIQUID = 3
UNKNOWN = 4
TALL_SOLID = 5

WALK_COST = 5
STEP_UP_COST = 10
DROP_COST = 2

_HORIZONTAL = ((1, 0), (0, 1), (-1, 0), (0, -1))

# Authoritative positions can land one or a few floating-point ulps below an exact block top. Treat only
# that noise as the top; genuinely lower fractional positions (slabs, farmland or a fall) keep their lower cell.
BLOCK_TOP_EPSILON = 1e-6


def standing_cell(feet) -> list[int]:
    """The integer lower-body cell for an authoritative feet position.

    Horizontal coordinates use ordinary cell containment (``floor``). The vertical coordinate uses
    ``floor(y + BLOCK_TOP_EPSILON)`` so a position infinitesimally below an exact block top still names
    the cell above that block, while a real fractional feet height names the cell the feet are in.
    """
    if not isinstance(feet, (list, tuple)) or len(feet) != 3:
        raise ValueError("feet must be three coordinates")
    if any(isinstance(value, bool) for value in feet):
        raise ValueError("feet must be numeric coordinates")
    try:
        x, y, z = (float(value) for value in feet)
    except (TypeError, ValueError):
        raise ValueError("feet must be numeric coordinates") from None
    if not all(math.isfinite(value) for value in (x, y, z)):
        raise ValueError("feet must be finite coordinates")
    return [math.floor(x), math.floor(y + BLOCK_TOP_EPSILON), math.floor(z)]


@dataclass(frozen=True)
class Terrain:
    """A box of block classes in world coordinates.

    ``cells`` is indexed in local coordinates as ``(y * dz + z) * dx + x``.
    """

    origin: tuple[int, int, int]
    size: tuple[int, int, int]
    cells: bytes

    def __post_init__(self) -> None:
        if len(self.origin) != 3:
            raise ValueError("origin must be an (x, y, z) tuple")
        if len(self.size) != 3:
            raise ValueError("size must be a (dx, dy, dz) tuple")
        if any(not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 129
               for value in self.size):
            raise ValueError("terrain dimensions must be integers from 1 through 129")
        expected = self.size[0] * self.size[1] * self.size[2]
        if len(self.cells) != expected:
            raise ValueError(f"cells must contain exactly {expected} entries")

    def at(self, x: int, y: int, z: int) -> int:
        """The cell class at a world position, or UNKNOWN outside the box."""
        local_x = x - self.origin[0]
        local_y = y - self.origin[1]
        local_z = z - self.origin[2]
        if not (0 <= local_x < self.size[0] and 0 <= local_y < self.size[1] and 0 <= local_z < self.size[2]):
            return UNKNOWN
        return self.cells[(local_y * self.size[2] + local_z) * self.size[0] + local_x]


@dataclass(frozen=True)
class PathResult:
    status: str
    path: tuple[tuple[int, int, int], ...]
    cost: int
    expanded: int


def _inside(terrain: Terrain, x: int, y: int, z: int) -> bool:
    return (terrain.origin[0] <= x < terrain.origin[0] + terrain.size[0]
            and terrain.origin[1] <= y < terrain.origin[1] + terrain.size[1]
            and terrain.origin[2] <= z < terrain.origin[2] + terrain.size[2])


def _standable_checker(terrain: Terrain):
    """A memoized standing-cell predicate for one search."""
    at = terrain.at
    check_hazards = HAZARD in terrain.cells
    cache: dict[tuple[int, int, int], bool] = {}

    def standable(x: int, y: int, z: int) -> bool:
        key = (x, y, z)
        try:
            return cache[key]
        except KeyError:
            pass
        result = at(x, y - 1, z) == SOLID and at(x, y, z) == OPEN and at(x, y + 1, z) == OPEN
        if result and check_hazards:
            for level in (y - 1, y, y + 1):
                if any(at(x + dx, level, z + dz) == HAZARD for dx, dz in _HORIZONTAL):
                    result = False
                    break
        cache[key] = result
        return result

    return standable


def _heuristic(x: int, z: int, goal_x: int, goal_z: int, goal_radius: int) -> int:
    horizontal = max(0, abs(x - goal_x) - goal_radius) + max(0, abs(z - goal_z) - goal_radius)
    return horizontal * WALK_COST


def find_path(terrain: Terrain, start: tuple[int, int, int], goal: tuple[int, int, int], *,
              max_nodes: int = 20000, goal_radius: int = 0, exclude_goal: bool = False) -> PathResult:
    """Find a minimum-cost walking path, or report why none was produced.

    Positions are standing cells: the lower body cell. If ``start`` is not
    standable, one cell below it is tried once for a feet position rounded up
    from a fractional position. ``exclude_goal`` keeps the goal column itself
    out of the route while ``goal_radius`` still accepts its neighbours.
    """
    start_x, start_y, start_z = start
    goal_x, goal_y, goal_z = goal
    standable = _standable_checker(terrain)
    at = terrain.at

    if not standable(start_x, start_y, start_z):
        if standable(start_x, start_y - 1, start_z):
            start_y -= 1
        else:
            return PathResult("start_not_standable", (), 0, 0)

    if not _inside(terrain, goal_x, goal_y, goal_z):
        return PathResult("goal_outside", (), 0, 0)
    if goal_radius == 0 and not standable(goal_x, goal_y, goal_z):
        return PathResult("no_path", (), 0, 0)

    start_position = (start_x, start_y, start_z)

    def excluded_goal_cell(position: tuple[int, int, int]) -> bool:
        x, y, z = position
        return exclude_goal and x == goal_x and z == goal_z and abs(y - goal_y) <= 1

    def is_goal(position: tuple[int, int, int]) -> bool:
        x, y, z = position
        return (max(abs(x - goal_x), abs(z - goal_z)) <= goal_radius
                and abs(y - goal_y) <= 1 and not excluded_goal_cell(position))

    def neighbors(position: tuple[int, int, int]):
        x, y, z = position
        for dx, dz in _HORIZONTAL:
            next_x = x + dx
            next_z = z + dz
            if standable(next_x, y, next_z):
                yield (next_x, y, next_z), WALK_COST
            if at(x, y + 2, z) == OPEN and standable(next_x, y + 1, next_z):
                yield (next_x, y + 1, next_z), STEP_UP_COST
            for distance in (1, 2, 3):
                landing_y = y - distance
                if not standable(next_x, landing_y, next_z):
                    continue
                clear = True
                for fall_y in range(landing_y + 2, y + 2):
                    if at(next_x, fall_y, next_z) != OPEN:
                        clear = False
                        break
                if clear:
                    yield (next_x, landing_y, next_z), WALK_COST + DROP_COST * distance

    sequence = count()
    start_heuristic = _heuristic(start_x, start_z, goal_x, goal_z, goal_radius)
    heap = [(start_heuristic, start_heuristic, next(sequence), 0, start_position)]
    costs = {start_position: 0}
    parents: dict[tuple[int, int, int], tuple[int, int, int]] = {}
    expanded = 0

    while heap:
        entry = heapq.heappop(heap)
        position = entry[4]
        position_cost = costs.get(position)
        if position_cost is None or position_cost != entry[3]:
            continue
        if expanded >= max_nodes:
            return PathResult("node_limit", (), 0, expanded)
        expanded += 1
        if is_goal(position):
            cells = [position]
            while position in parents:
                position = parents[position]
                cells.append(position)
            cells.reverse()
            return PathResult("found", tuple(cells), position_cost, expanded)

        for neighbor, move_cost in neighbors(position):
            if excluded_goal_cell(neighbor):
                continue
            new_cost = position_cost + move_cost
            if new_cost >= costs.get(neighbor, 1 << 62):
                continue
            costs[neighbor] = new_cost
            parents[neighbor] = position
            heuristic = _heuristic(neighbor[0], neighbor[2], goal_x, goal_z, goal_radius)
            heapq.heappush(heap, (new_cost + heuristic, heuristic, next(sequence), new_cost, neighbor))

    return PathResult("no_path", (), 0, expanded)


def simplify(path: tuple[tuple[int, int, int], ...]) -> tuple[tuple[int, int, int], ...]:
    """Keep the endpoints and the cells where the movement direction changes."""
    if len(path) <= 2:
        return tuple(path)
    waypoints = [path[0]]
    for index in range(1, len(path) - 1):
        before = path[index - 1]
        current = path[index]
        after = path[index + 1]
        incoming = (current[0] - before[0], current[1] - before[1], current[2] - before[2])
        outgoing = (after[0] - current[0], after[1] - current[1], after[2] - current[2])
        if incoming != outgoing:
            waypoints.append(current)
    waypoints.append(path[-1])
    return tuple(waypoints)


__all__ = [
    "BLOCK_TOP_EPSILON",
    "HAZARD",
    "LIQUID",
    "OPEN",
    "SOLID",
    "TALL_SOLID",
    "UNKNOWN",
    "PathResult",
    "Terrain",
    "find_path",
    "simplify",
    "standing_cell",
]
