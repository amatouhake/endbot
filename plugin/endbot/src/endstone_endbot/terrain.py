"""Terrain snapshots for stage-1 walking pathfinding.

A snapshot is ``{"origin": (x, y, z), "size": (dx, dy, dz), "cells": bytes}``. Cell values are
``OPEN``, ``SOLID``, ``HAZARD``, ``LIQUID``, ``UNKNOWN`` or ``TALL_SOLID``, and the local index is
``(y * dz + z) * dx + x``. ``UNKNOWN`` is reserved for cells the plugin did not read: outside the
dimension's height or in a chunk that was not loaded when the reader passed it.

Endstone 0.11.18 has no bulk block-read API. ``Chunk`` exposes its coordinates but no block accessor,
and ``get_highest_block_at``/``get_highest_block_y_at`` read only one column, so this module uses
``Dimension.get_block_at(x, y, z)`` and ``Dimension.loaded_chunks``. The loaded-chunk list is scanned
once per ``TerrainReader.read`` call; cells in other chunks are never read because an unloaded read is
indistinguishable from air.

Measured on 2026-12-19 (BDS through Endstone 0.11.18, Windows, a test world): about 1.5 microseconds per block, so a
full 129x32x129 box (532,512 blocks) takes about 0.78 s on the server thread. A snapshot must therefore be spread
over ticks (a few thousand blocks per tick) and sized to the trip, not read at the cap in one go.

Live measurement, through a temporary local hook on the server thread (not committed)::

    from endstone_endbot.terrain import measure_read_cost

    x, y, z = 100, 64, 100  # choose a loaded, height-valid area
    ns_per_block = measure_read_cost(bot.location.dimension, (x, y, z), 10_000)

The scan is x-fastest over a 32x32 footprint and rises by one y every 1024 reads, so choose ``y`` such
that those layers are inside the dimension. It times the hot path ``dimension.get_block_at(...)``,
``str(block.type)`` and cached ``classify`` and returns nanoseconds per block as a float.
``TerrainReader.read`` separately reports the full snapshot cost per call, including chunk membership
checks and cell writes, as ``elapsed_ns``.
"""

from __future__ import annotations

from functools import cache
from time import perf_counter_ns

from endstone_endbot.world import DIMENSION_HEIGHTS, HAZARD_BLOCKS, NON_FLOOR_BLOCKS, PASSABLE_BLOCKS, PASSABLE_PARTS

OPEN = 0
SOLID = 1
HAZARD = 2
LIQUID = 3
UNKNOWN = 4
TALL_SOLID = 5

MAX_WIDTH = 129
MAX_HEIGHT = 48
MAX_DEPTH = 129
MAX_READ_BLOCKS = 600_000

_WATER_BLOCKS = frozenset(block for block in NON_FLOOR_BLOCKS if "water" in block)
_EXTRA_HAZARD_BLOCKS = frozenset({
    "minecraft:magma",
    "minecraft:cactus",
    "minecraft:sweet_berry_bush",
    "minecraft:campfire",
    "minecraft:soul_campfire",
    "minecraft:wither_rose",
    "minecraft:powder_snow",
})
_SOLID_SUFFIXES = ("_slab", "_stairs", "_door", "_trapdoor")
_TALL_SOLID_SUFFIXES = ("_fence", "_wall")
_MEASURE_WIDTH = 32
_MEASURE_DEPTH = 32


def _passable(block_type: str) -> bool:
    if block_type in PASSABLE_BLOCKS:
        return True
    name = block_type.removeprefix("minecraft:")
    return not name.endswith("_block") and any(part in name for part in PASSABLE_PARTS)


@cache
def classify(block_type: str) -> int:
    """Classify an Endstone block type for a stage-1 walking snapshot."""
    if block_type in HAZARD_BLOCKS or block_type in _EXTRA_HAZARD_BLOCKS:
        return HAZARD
    if block_type in _WATER_BLOCKS:
        return LIQUID
    name = block_type.removeprefix("minecraft:")
    # Stage 1 does not model partial-height movement. Fences, walls and fence gates are taller than one
    # block and are not a floor even for a one-block step; doors and trapdoors may be open, so both are obstacles.
    if name in {"fence", "wall"} or name.endswith("fence_gate") or name.endswith(_TALL_SOLID_SUFFIXES):
        return TALL_SOLID
    if name == "trapdoor" or name.endswith(_SOLID_SUFFIXES):
        return SOLID
    if _passable(block_type):
        return OPEN
    return SOLID


def _triple(values: tuple[int, int, int], name: str) -> tuple[int, int, int]:
    try:
        first, second, third = values
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be three integer coordinates") from error
    if not all(type(value) is int for value in (first, second, third)):
        raise ValueError(f"{name} must be three integer coordinates")
    return first, second, third


def _clip_size(size: tuple[int, int, int]) -> tuple[int, int, int]:
    dx, dy, dz = _triple(size, "size")
    if dx < 1 or dy < 1 or dz < 1:
        raise ValueError("size dimensions must be positive")
    dx, dy, dz = min(dx, MAX_WIDTH), min(dy, MAX_HEIGHT), min(dz, MAX_DEPTH)
    if dx * dy * dz > MAX_READ_BLOCKS:
        # A walking route needs horizontal reach more than height. Reduce height first when the hard
        # volume cap bites; the ordinary 129x32x129 snapshot is already below it and is not changed.
        dy = max(1, MAX_READ_BLOCKS // (dx * dz))
    return dx, dy, dz


class TerrainReader:
    """A resumable terrain-box reader; use it only on the server thread.

    ``read(budget)`` performs at most ``budget`` Endstone block reads. It returns a progress report::
        ``done`` cells finalized so far (read or skipped), ``total`` cells in the clipped box,
        ``reads`` Endstone reads in this call, ``complete``, ``elapsed_ns`` for this call, and
        ``snapshot`` (``None`` until completion). The completed snapshot is the plain dict described
        in the module docstring. Chunks are checked once per call, so a chunk that loads after its
        cells were skipped remains ``UNKNOWN`` in this snapshot.
    """

    def __init__(self, dimension, origin: tuple[int, int, int], size: tuple[int, int, int]) -> None:
        self.dimension = dimension
        self.origin = _triple(origin, "origin")
        self.size = _clip_size(size)
        self.total = self.size[0] * self.size[1] * self.size[2]
        self._cells = bytearray([UNKNOWN]) * self.total
        self._index = 0
        self._snapshot: dict[str, object] | None = None

    @property
    def complete(self) -> bool:
        return self._index >= self.total

    def read(self, budget: int) -> dict[str, object]:
        """Read at most ``budget`` blocks and report this call's progress and elapsed time."""
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive integer")
        started = perf_counter_ns()
        reads = 0
        if not self.complete:
            loaded = {(chunk.x, chunk.z) for chunk in self.dimension.loaded_chunks}
            reads = self._read_some(budget, loaded)
        complete = self.complete
        if complete and self._snapshot is None:
            self._snapshot = {"origin": self.origin, "size": self.size, "cells": bytes(self._cells)}
        elapsed = perf_counter_ns() - started
        return {
            "done": self._index,
            "total": self.total,
            "reads": reads,
            "complete": complete,
            "elapsed_ns": elapsed,
            "snapshot": self._snapshot if complete else None,
        }

    def _read_some(self, budget: int, loaded: set[tuple[int, int]]) -> int:
        dx, _, dz = self.size
        plane_cells = dx * dz
        low, high = DIMENSION_HEIGHTS.get(str(getattr(self.dimension, "name", "")), (-64, 319))
        reads = 0
        while reads < budget and self._index < self.total:
            index = self._index
            y_index = index // plane_cells
            in_plane = index - y_index * plane_cells
            z_index = in_plane // dx
            x_index = in_plane - z_index * dx
            world_y = self.origin[1] + y_index
            if world_y < low:
                self._index = (y_index + 1) * plane_cells
                continue
            if world_y > high:
                self._index = self.total  # y increases monotonically: every remaining plane is outside
                break
            world_x = self.origin[0] + x_index
            world_z = self.origin[2] + z_index
            chunk_x = world_x // 16
            row_left = dx - x_index
            chunk_left = (chunk_x + 1) * 16 - world_x
            segment = min(row_left, chunk_left)
            if (chunk_x, world_z // 16) not in loaded:
                self._index += segment
                continue
            count = min(segment, budget - reads)
            for offset in range(count):
                cell = index + offset
                block = self.dimension.get_block_at(world_x + offset, world_y, world_z)
                self._cells[cell] = classify(str(block.type))
            self._index += count
            reads += count
        return reads


def measure_read_cost(dimension, origin: tuple[int, int, int], count: int) -> float:
    """Read ``count`` blocks through the snapshot hot path and return nanoseconds per block.

    The caller chooses ``origin``; the scan is x-fastest in a 32x32 horizontal footprint and rises one
    y layer per 1024 blocks. Choose a loaded, height-valid area when measuring Endstone's normal path.
    """
    if type(count) is not int or count < 1:
        raise ValueError("count must be a positive integer")
    origin_x, origin_y, origin_z = _triple(origin, "origin")
    started = perf_counter_ns()
    layer = _MEASURE_WIDTH * _MEASURE_DEPTH
    for index in range(count):
        x = origin_x + index % _MEASURE_WIDTH
        z = origin_z + (index // _MEASURE_WIDTH) % _MEASURE_DEPTH
        y = origin_y + index // layer
        classify(str(dimension.get_block_at(x, y, z).type))
    return (perf_counter_ns() - started) / count
