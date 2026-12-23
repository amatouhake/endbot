"""Endstone-facing world observation and teleport adapter."""

from __future__ import annotations

import math
from collections.abc import Callable
from itertools import islice
from time import perf_counter_ns
from uuid import UUID

from endbot_core import areas
from endbot_core.i18n import LocalizedError
from endbot_core.pathfinding import standing_cell
from endbot_core.principal import names_caller
from endbot_core.script_books import book_pages, fill_book
from endstone.level import Location

from endstone_endbot.block_properties import NO_COLLISION, PARTIAL_SHAPE, SEE_THROUGH, UNBREAKABLE
from endstone_endbot.block_source import block_states, phase_at
from endstone_endbot.inventory_sync import inventory_snapshot, item_summary

DIMENSIONS = {
    "overworld": "Overworld",
    "minecraft:overworld": "Overworld",
    "nether": "Nether",
    "minecraft:nether": "Nether",
    "end": "TheEnd",
    "the_end": "TheEnd",
    "minecraft:the_end": "TheEnd",
}

NON_MINING_TARGETS = {
    "minecraft:air",
    "minecraft:cave_air",
    "minecraft:void_air",
    "minecraft:water",
    "minecraft:flowing_water",
    "minecraft:lava",
    "minecraft:flowing_lava",
}


# Dismount exits. The SDK exposes no collision shapes, so passability is a
# conservative name-based list: unknown blocks count as solid (not an exit).
PASSABLE_BLOCKS = {
    "minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:light_block",
    "minecraft:water", "minecraft:flowing_water", "minecraft:short_grass", "minecraft:tall_grass",
    "minecraft:grass", "minecraft:fern", "minecraft:large_fern", "minecraft:deadbush", "minecraft:seagrass",
    "minecraft:kelp", "minecraft:vine", "minecraft:glow_lichen", "minecraft:snow_layer", "minecraft:reeds",
    "minecraft:sweet_berry_bush", "minecraft:wheat", "minecraft:carrots", "minecraft:potatoes",
    "minecraft:beetroot", "minecraft:redstone_wire", "minecraft:tripwire", "minecraft:pink_petals",
    "minecraft:red_mushroom", "minecraft:brown_mushroom",
}
PASSABLE_PARTS = ("rail", "torch", "button", "lever", "pressure_plate", "sapling", "_sign", "banner", "carpet",
                  "flower", "tulip", "dandelion", "poppy", "orchid", "allium", "bluet", "daisy", "lily_of_the_valley",
                  "rose", "lilac", "peony")  # Not "mushroom": mushroom_stem is a solid block.
NON_FLOOR_BLOCKS = {"minecraft:water", "minecraft:flowing_water", "minecraft:lava", "minecraft:flowing_lava"}
HAZARD_BLOCKS = {"minecraft:lava", "minecraft:flowing_lava", "minecraft:fire", "minecraft:soul_fire"}


def _passable(block_type: str) -> bool:
    if block_type in PASSABLE_BLOCKS:
        return True
    name = block_type.removeprefix("minecraft:")
    return not name.endswith("_block") and any(part in name for part in PASSABLE_PARTS)


def _exit_cells(forward: tuple[int, int], vehicle_type: str) -> list[tuple[int, int]]:
    """Neighbour cells in vanilla priority relative to a cardinal forward direction.

    Minecart (Minecraft Wiki, Minecart#Dismounting): right, left, rear right,
    rear left, front right, front left, rear, front, relative to travel. Boats
    place the rider in its look direction, so front comes first there. Other
    rideables use Bedrock's default "valid ground position around the entity".
    """
    fx, fz = forward
    rx, rz = -fz, fx  # yaw 0 faces +Z (south); the right hand is then -X
    right, left, rear, front = (rx, rz), (-rx, -rz), (-fx, -fz), (fx, fz)
    order = [right, left, (rear[0] + rx, rear[1] + rz), (rear[0] - rx, rear[1] - rz),
             (front[0] + rx, front[1] + rz), (front[0] - rx, front[1] - rz), rear, front]
    if vehicle_type.endswith("boat"):
        order = [front, (front[0] + rx, front[1] + rz), (front[0] - rx, front[1] - rz), right, left,
                 (rear[0] + rx, rear[1] + rz), (rear[0] - rx, rear[1] - rz), rear]
    return order


# Read-only queries (BOT-014). One reach for every block and entity a Bot targets: destroy, interact, `target`,
# `block`'s and `blocks`' `reachable` (BOT-028); the runtime holds a mining job to the same distance.
# A standing player's view starts this far above the feet.
EYE_HEIGHT = 1.62
REACH = 6.0
SEARCH_LIMIT_MAX = 64
# blocks scans a sphere of this radius around the Bot without an area, and never past BLOCKS_RANGE with one.
BLOCKS_RADIUS = 8
BLOCKS_RANGE = areas.MAX_RADIUS
DIMENSION_HEIGHTS = {"Overworld": (-64, 319), "Nether": (0, 127), "TheEnd": (0, 255)}
WIRE_DIMENSIONS = {"Overworld": "overworld", "Nether": "nether", "TheEnd": "the_end"}

# Burning changes the block id, not the container: a nearest-furnace search sees either form.
FURNACE_TYPE_FORMS = {
    "minecraft:furnace": ("minecraft:furnace", "minecraft:lit_furnace"),
    "minecraft:lit_furnace": ("minecraft:furnace", "minecraft:lit_furnace"),
    "minecraft:blast_furnace": ("minecraft:blast_furnace", "minecraft:lit_blast_furnace"),
    "minecraft:lit_blast_furnace": ("minecraft:blast_furnace", "minecraft:lit_blast_furnace"),
    "minecraft:smoker": ("minecraft:smoker", "minecraft:lit_smoker"),
    "minecraft:lit_smoker": ("minecraft:smoker", "minecraft:lit_smoker"),
}
FACE_NAMES = ("down", "up", "north", "south", "west", "east")
NEIGHBOURS = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
# Per face (down, up, north, south, west, east): the axis it is normal to and the cell beyond it.
FACE_AXES = (1, 1, 2, 2, 0, 0)
NEIGHBOURS_BY_FACE = ((0, -1, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1), (-1, 0, 0), (1, 0, 0))
# Where a side is sampled for sight: its centre, then near its four corners.
FACE_SAMPLES = ((0.0, 0.0), (-0.4, -0.4), (-0.4, 0.4), (0.4, -0.4), (0.4, 0.4))


def _mineable_type(block_type: str) -> bool:
    return block_type not in NON_MINING_TARGETS and block_type not in UNBREAKABLE


def _sight_through(block_type: str) -> bool:
    """A player sees past it (BOT-030): air, liquids, plants, leaves, glass, ice and partial shapes such as slabs,
    stairs, fences, panes and doors. Used for what `blocks` lists; never for aiming."""
    return block_type in NON_MINING_TARGETS or block_type in SEE_THROUGH or _passable(block_type)


def _aim_through(block_type: str) -> bool:
    """A line to an explicitly named block passes it (BOT-028): blocks without a collision box, such as air,
    liquids, grass, flowers, torches, rails and snow layers. Leaves, glass and partial shapes stop it.
    The crosshair is different: like a player's it stops at the first block that is not air or liquid."""
    return block_type in NON_MINING_TARGETS or block_type in NO_COLLISION or _passable(block_type)


def _strike_through(block_type: str) -> bool:
    """A hit or a click on an entity passes it (#306 B3): air, liquids, blocks without a collision box, and
    partial shapes such as slabs, stairs, fences, walls, doors and panes, so a Bot outside a pen reaches the
    animals in it. Blocks that fill their cell stop it: stone, and also glass, leaves and ice.

    Only the generated table decides, not ``_passable``'s name parts: those would let flowering leaves through.
    A block the table does not name therefore stops it."""
    return block_type in NON_MINING_TARGETS or block_type in NO_COLLISION or block_type in PARTIAL_SHAPE


# How far past the runtime's own entity reach an entity is still checked: the two sides do not see an entity at
# exactly the same place, and the runtime applies the reach itself.
STRIKE_MARGIN = 1.0
# An entity is in sight when a line reaches either height above its feet: where the runtime aims, and the
# upper body of a taller one that stands behind a low wall.
STRIKE_HEIGHTS = (0.5, 1.0)
# At most this many entities are reported for one Bot, nearest first.
STRIKE_LIMIT = 256
# What `@nearest` skips (the runtime's NON_TARGETS): ranked after every other entity for the limit, so drops and
# orbs piled at a Bot's feet cannot crowd a mob out of its sight, while `@fireball` or an ID can still name one.
NON_TARGETS = frozenset({
    "minecraft:item", "minecraft:xp_orb", "minecraft:arrow", "minecraft:thrown_trident", "minecraft:snowball",
    "minecraft:egg", "minecraft:ender_pearl", "minecraft:fireball", "minecraft:small_fireball",
    "minecraft:wither_skull", "minecraft:dragon_fireball", "minecraft:shulker_bullet", "minecraft:llama_spit",
    "minecraft:splash_potion", "minecraft:lingering_potion", "minecraft:xp_bottle", "minecraft:fishing_hook",
    "minecraft:falling_block", "minecraft:lightning_bolt", "minecraft:area_effect_cloud",
    "minecraft:evocation_fang", "minecraft:wind_charge_projectile", "minecraft:breeze_wind_charge_projectile",
    "minecraft:tnt"})


class TargetRefused(LocalizedError):
    """A block a Bot cannot target now (BOT-028): ``code`` says why and ``data`` names the obstruction."""

    def __init__(self, code: str, template: str, obstruction: dict | None = None, **params: object) -> None:
        super().__init__(template, **params)
        self.code = code
        self.data = {"obstruction": obstruction} if obstruction is not None else None


REFUSALS = {
    "not_a_target": "Target is air or liquid",
    "out_of_reach": "Target block is out of reach (maximum {reach} blocks)",
    "blocked": "Target is blocked by another block",
}


# Vanilla's world border; larger coordinates are typos, and floats near 1e308 break block math.
WORLD_LIMIT = 30_000_000
# A cell's distance from the Bot's feet differs from its offset length by at most half a cell diagonal.
CELL_SLACK = math.sqrt(3) / 2
_OFFSETS = {}


def _search_offsets(radius: int) -> list[tuple[float, int, int, int]]:
    """Cell offsets within ``radius`` (plus slack), nearest first; cached per radius."""
    if radius not in _OFFSETS:
        span = range(-radius - 1, radius + 2)
        _OFFSETS[radius] = sorted(
            (math.sqrt(dx * dx + dy * dy + dz * dz), dx, dy, dz)
            for dx in span for dy in span for dz in span
            if math.sqrt(dx * dx + dy * dy + dz * dz) <= radius + CELL_SLACK
        )
    return _OFFSETS[radius]


class _VisibleScanBudget(Exception):
    pass


# Kept in a scan result even past its type limit: planning needs them whatever else is nearby.
VISIBLE_SCAN_STATIONS = frozenset({
    "crafting_table", "furnace", "lit_furnace", "blast_furnace", "lit_blast_furnace", "smoker", "lit_smoker",
    "chest", "barrel",
})


def _bare_type(name: str) -> str:
    return name.split(":", 1)[1] if name.startswith("minecraft:") else name


class VisibleScanReader:
    """A resumable nearest-first visible-block type scan; use it only on the server thread.

    ``read(budget)`` performs at most ``budget`` Endstone block reads, counting first-time
    neighbour reads against the same budget. It reports scan-order progress, this call's reads and
    elapsed time, whether the scan is complete, and the nearest-first types found so far. The scan
    captures its dimension, origin and feet position; nothing in it dereferences a player entity.
    """

    def __init__(self, dimension, origin: list[int], feet: list[float], low: int, high: int, limit: int) -> None:
        if type(limit) is not int or not 1 <= limit <= SEARCH_LIMIT_MAX:
            raise ValueError(f"limit must be 1-{SEARCH_LIMIT_MAX}")
        self.dimension = dimension
        self.origin = tuple(int(value) for value in origin)
        self.feet = tuple(float(value) for value in feet)
        self.low = low
        self.high = high
        self.limit = limit
        self._offsets = _search_offsets(BLOCKS_RANGE)
        self.total = len(self._offsets)
        self._index = 0
        self._cache = {}
        self._found = []
        self._distances = {}
        self._seen = set()
        self._complete = False
        self._slice_budget = 0
        self._slice_reads = 0

    @property
    def complete(self) -> bool:
        return self._complete

    def blocks(self) -> list[str]:
        """The types found so far, nearest first, at most ``limit``; station types are never cut by the limit."""
        ordered = sorted(self._found, key=self._distances.__getitem__)
        stations = [name for name in ordered if _bare_type(name) in VISIBLE_SCAN_STATIONS]
        others = [name for name in ordered if _bare_type(name) not in VISIBLE_SCAN_STATIONS]
        kept = set(stations[:self.limit] + others[:max(0, self.limit - len(stations))])
        return [name for name in ordered if name in kept]

    def read(self, budget: int) -> dict[str, object]:
        """Read at most ``budget`` blocks and report this call's progress and elapsed time."""
        if type(budget) is not int or budget < 1:
            raise ValueError("budget must be a positive integer")
        started = perf_counter_ns()
        self._slice_budget = budget
        self._slice_reads = 0
        ox, oy, oz = self.origin
        fx, fy, fz = (self.feet[index] - self.origin[index] for index in range(3))
        radius_squared = BLOCKS_RANGE * BLOCKS_RANGE
        while not self._complete and self._index < self.total and self._slice_reads < budget:
            _offset_distance, dx, dy, dz = self._offsets[self._index]
            x, y, z = ox + dx, oy + dy, oz + dz
            if not self.low <= y <= self.high:
                self._index += 1
                continue
            sx, sy, sz = (dx + 0.5) - fx, (dy + 0.5) - fy, (dz + 0.5) - fz
            squared = sx * sx + sy * sy + sz * sz
            if squared > radius_squared:
                self._index += 1
                continue
            try:
                block_type = self._type_at(x, y, z)
                exposed = False
                if _mineable_type(block_type) and block_type not in self._seen:
                    exposed = any(
                        _sight_through(self._type_at(x + nx, y + ny, z + nz)) for nx, ny, nz in NEIGHBOURS
                    )
            except _VisibleScanBudget:
                break
            if exposed:
                self._seen.add(block_type)
                self._distances[block_type] = math.sqrt(squared)
                self._found.append(block_type)
            self._index += 1
        if self._index >= self.total:
            self._complete = True
        return {
            "done": self._index,
            "total": self.total,
            "reads": self._slice_reads,
            "complete": self._complete,
            "elapsed_ns": perf_counter_ns() - started,
            "blocks": self.blocks(),
        }

    def _type_at(self, x: int, y: int, z: int) -> str:
        cell = (x, y, z)
        if cell not in self._cache:
            if self._slice_reads >= self._slice_budget:
                raise _VisibleScanBudget
            self._cache[cell] = str(self.dimension.get_block_at(x, y, z).type)
            self._slice_reads += 1
        return self._cache[cell]


def _ray_entry(eye, direction, cell) -> float:
    """Distance along the ray where it enters the unit cell (slab method)."""
    entry = 0.0
    for axis in range(3):
        if abs(direction[axis]) < 1e-12:
            continue
        near = (cell[axis] - eye[axis]) / direction[axis]
        far = (cell[axis] + 1 - eye[axis]) / direction[axis]
        entry = max(entry, min(near, far))
    return entry


def _exposed(dimension, x, y, z) -> bool:
    """A block a player could see: at least one face touches a block light passes (BOT-030)."""
    return any(_sight_through(str(dimension.get_block_at(x + dx, y + dy, z + dz).type))
               for dx, dy, dz in NEIGHBOURS)


# Half the collision width of common rideables (Bedrock entity definitions); a
# rider placed inside this box stands on the vehicle instead of the block.
VEHICLE_HALF_WIDTHS = {"minecraft:minecart": 0.49, "minecraft:boat": 0.7, "minecraft:chest_boat": 0.7,
                       "minecraft:pig": 0.45, "minecraft:strider": 0.45, "minecraft:llama": 0.45,
                       "minecraft:trader_llama": 0.45, "minecraft:camel": 0.85}
DEFAULT_VEHICLE_HALF_WIDTH = 0.7
PLAYER_HALF_WIDTH = 0.3
# Keep a margin from both the vehicle and the cell edges: a box that merely
# touches another counts as resting on it, so the Bot would not fall.
CLEARANCE = 0.05


def _clear_of_vehicle(cell: tuple[int, int], vehicle: tuple[float, float], half: float) -> tuple[float, float] | None:
    """A point whose player box lies inside the cell and clear of the vehicle box, nearest the cell centre."""
    gap = half + PLAYER_HALF_WIDTH + CLEARANCE
    point = [cell[0] + 0.5, cell[1] + 0.5]
    if all(abs(point[axis] - vehicle[axis]) >= gap for axis in (0, 1)):
        return tuple(point)
    for axis in (0, 1):
        if abs(point[axis] - vehicle[axis]) >= gap:
            return tuple(point)
        low = cell[axis] + PLAYER_HALF_WIDTH + CLEARANCE
        high = cell[axis] + 1 - PLAYER_HALF_WIDTH - CLEARANCE
        target = vehicle[axis] + (gap if point[axis] >= vehicle[axis] else -gap)
        if low <= target <= high:
            point[axis] = target
            return tuple(point)
    return None


# Entities a player can stand on; a Bot resting on one is supported by it.
STANDABLE_HALF_WIDTHS = {"minecraft:boat": 0.7, "minecraft:chest_boat": 0.7, "minecraft:shulker": 0.5}


def _standable_half_width(actor_type: str) -> float | None:
    """Every boat and raft variant (oak_boat, bamboo_raft, *_chest_boat) is standable like a boat."""
    if actor_type in STANDABLE_HALF_WIDTHS:
        return STANDABLE_HALF_WIDTHS[actor_type]
    return 0.7 if actor_type.endswith(("_boat", "_raft")) else None


def unsupported(player) -> bool:
    """True when a Bot standing exactly on a block top has no solid block under its feet box.

    Conservative: fractional feet heights (slabs, carpets, farmland), water,
    flight and standing on a boat or shulker are never reported.
    """
    location = player.location
    x, y, z = float(location.x), float(location.y), float(location.z)
    if abs(y - round(y)) > 0.001 or player.is_in_water or getattr(player, "is_flying", False):
        return False
    dimension = location.dimension
    floor_y = round(y) - 1
    edge = PLAYER_HALF_WIDTH - 0.001
    cells = {(math.floor(x + dx), math.floor(z + dz)) for dx in (-edge, edge) for dz in (-edge, edge)}
    for cell_x, cell_z in cells:
        floor = str(dimension.get_block_at(cell_x, floor_y, cell_z).type)
        if not _passable(floor) and floor not in NON_FLOOR_BLOCKS:
            return False
    for actor in dimension.actors:
        half = _standable_half_width(actor.type)
        if half is None:
            continue
        actor_location = actor.location
        if (abs(float(actor_location.x) - x) < half + PLAYER_HALF_WIDTH
                and abs(float(actor_location.z) - z) < half + PLAYER_HALF_WIDTH
                and -0.1 <= y - float(actor_location.y) <= 1.1):
            return False
    return True


def _cardinal(yaw: float) -> tuple[int, int]:
    radians = math.radians(round(yaw / 90) * 90)
    return round(-math.sin(radians)), round(math.cos(radians))


class EndstoneWorld:
    def __init__(self, server, terrain_reads=None, visible_scans=None) -> None:
        self.server = server
        self.terrain_reads = terrain_reads
        self.visible_scans = visible_scans
        self._pending_placements: dict[UUID, dict[str, object]] = {}

    @staticmethod
    def _is_player(sender) -> bool:
        return hasattr(sender, "unique_id") and hasattr(sender, "location")

    @staticmethod
    def _snapshot(location) -> dict[str, object]:
        return {
            "coordinates": [float(location.x), float(location.y), float(location.z)],
            "rotation": [float(location.yaw), float(location.pitch)],
            "dimension": location.dimension.name,
        }

    def default_spawn(self, sender) -> dict[str, object] | None:
        """Place a player-issued spawn at its caller.

        The console has no position; None leaves placement to BDS, which puts a
        new identity at the world spawn point and returns a known one to where it
        last was. Endstone 0.11 exposes no world spawn location to teleport to.
        """
        if not self._is_player(sender):
            return None
        return self._snapshot(sender.location)

    def resolve_spawn_placement(self, placement: dict[str, object], sender) -> dict[str, object]:
        if placement.get("target"):
            # `spawn at <player>`: where that player stands and looks, as `tp <player>` goes there.
            return self._snapshot(self._target_player(
                placement["target"], sender, "spawn at me requires a player command source").location)
        reference = self._snapshot(sender.location) if self._is_player(sender) else None
        resolved = self._resolve_destination(placement, reference)
        self._aim(resolved, placement, reference, sender)
        self._location(resolved)
        return resolved

    def _target_player(self, name, sender, refusal: str):
        """The player a command names in `tp`, `spawn at`, `facing` and `look at`; `me` is whoever sent it."""
        if names_caller(name):
            if not self._is_player(sender):
                raise ValueError(refusal)
            return sender
        target = self.server.get_player(str(name))
        if target is None:
            raise LocalizedError("Player {name} is not online", name=name)
        return target

    @staticmethod
    def _same_dimension(player, dimension) -> None:
        """A player in another dimension gives no direction to face."""
        if str(player.location.dimension.name) != str(dimension):
            raise LocalizedError("Player {name} is in another dimension", name=player.name)

    def queue_spawn_placement(self, identity_id: str, placement: dict[str, object]) -> bool:
        """Queue placement, or apply it if the Bot won the join race already.

        This method and ``apply_pending_placement`` are only called on the BDS
        server thread.  Looking up the player after publishing the placement
        therefore closes both possible event orders without a name-based
        fallback: either the join handler consumes the queued UUID entry, or
        this call observes the already-joined UUID and consumes it itself.
        """
        identity = UUID(identity_id)
        self._pending_placements[identity] = placement
        player = self.server.get_player(identity)
        if player is None:
            return False
        return self.apply_pending_placement(player)

    def clear_pending_placement(self, identity_id: str) -> None:
        self._pending_placements.pop(UUID(identity_id), None)

    def capacity(self, bot_ids) -> tuple[int, int]:
        """``(max-players, humans online)``; Bots are known by their profile UUID."""
        bot_ids = frozenset(bot_ids)
        humans = sum(1 for player in self.server.online_players if str(player.unique_id) not in bot_ids)
        return int(self.server.max_players), humans

    def world_time(self) -> dict:
        """The level's time of day, 0-23999, and its phase, as a ``world.time`` occurrence carries them."""
        time_of_day = int(self.server.level.time) % 24000
        return {"time": time_of_day, "phase": phase_at(time_of_day)}

    def online_players(self) -> list[str]:
        """The names of the human players online, sorted without regard to case.

        A player without an XUID is a Bot and is left out, as ``player.join`` and ``player.leave`` leave Bots
        to the ``bot.*`` kinds. Names only: where a player is, or what they carry, is never given.
        """
        names = [str(player.name) for player in self.server.online_players
                 if str(getattr(player, "xuid", "") or "")]
        return sorted(names, key=lambda name: (name.casefold(), name))

    def apply_pending_placement(self, player) -> bool:
        placement = self._pending_placements.get(player.unique_id)
        if not placement:
            return False
        if not player.teleport(self._location(placement)):
            return False
        # A teleport event may synchronously publish a newer request. Consume
        # only the placement that was actually applied.
        if self._pending_placements.get(player.unique_id) is placement:
            self._pending_placements.pop(player.unique_id, None)
        return True

    def observe(self, identity_id: str) -> dict[str, object] | None:
        player = self.server.get_player(UUID(identity_id))
        if player is None:
            return None
        location = player.location
        held = player.inventory.item_in_main_hand
        return {
            "dimension": location.dimension.name,
            "x": float(location.x),
            "y": float(location.y),
            "z": float(location.z),
            "yaw": float(location.yaw),
            "pitch": float(location.pitch),
            "health": float(player.health),
            "maxHealth": float(player.max_health),
            "onGround": bool(player.is_on_ground),
            "inWater": bool(player.is_in_water),
            "selectedSlot": int(player.inventory.held_item_slot) + 1,
            "held": None if held is None or held.amount <= 0 or held.type.id == "minecraft:air"
            else item_summary(held),
        }

    def describe_entities(self, identity_id: str, runtime_ids: list[str]) -> dict[str, dict]:
        """BDS details for entities the Bot sees: position, health and name tag where they exist."""
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            return {}
        wanted = {str(value) for value in runtime_ids}
        details = {}
        for actor in bot.location.dimension.actors:
            key = str(actor.runtime_id)
            if key not in wanted:
                continue
            location = actor.location
            health = getattr(actor, "health", None)
            details[key] = {
                "position": {"x": float(location.x), "y": float(location.y), "z": float(location.z)},
                "health": None if health is None else float(health),
                "maxHealth": None if health is None else float(actor.max_health),
                "nameTag": str(actor.name_tag) or None,
            }
        return details

    def entity_sight(self, identity_ids: list[str]) -> dict[str, list[str]]:
        """For each of these Bots that is in the world, the runtime IDs of the entities it can strike now
        (#306 B3), nearest first: within the entity reach plus STRIKE_MARGIN of its eyes, and with an open line
        (``_strike_through``) from the eyes to one of STRIKE_HEIGHTS above its feet.

        Other players are among them: an attack without a target can pick one, and a chosen entity target never
        is one, whatever the list holds. The runtime chooses and applies the reach itself. A Bot that is not in
        the world has no entry. One pass over each dimension's entities serves every Bot in it: this runs on
        each input poll.
        """
        bots = {}
        for identity in dict.fromkeys(identity_ids):
            bot = self.server.get_player(UUID(identity))
            if bot is not None:
                bots.setdefault(str(bot.location.dimension.name), []).append(
                    (identity, bot.location, str(bot.runtime_id)))
        sights = {}
        for members in bots.values():
            dimension = members[0][1].dimension
            # Players come from the server's own list, whether or not the dimension's entities hold them too.
            name = str(dimension.name)
            actors = list({str(actor.runtime_id): ((float(actor.location.x), float(actor.location.y),
                                                    float(actor.location.z)), lesser)
                           for actor, lesser in (*((actor, actor.type in NON_TARGETS) for actor in dimension.actors
                                                   if actor.type != "minecraft:player"),
                                                 *((player, False) for player in self.server.online_players
                                                   if str(player.location.dimension.name) == name))}.items())
            low, high = DIMENSION_HEIGHTS.get(str(dimension.name), (-64, 319))
            open_cells = {}

            def passes(cell, dimension=dimension, low=low, high=high, open_cells=open_cells) -> bool:
                key = tuple(cell)
                if key not in open_cells:
                    # Nothing stands outside the world's height.
                    open_cells[key] = not low <= key[1] <= high or _strike_through(
                        str(dimension.get_block_at(*key).type))
                return open_cells[key]

            for identity, location, own in members:
                eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
                near = sorted((lesser, distance, runtime_id, feet) for runtime_id, (feet, lesser) in actors
                              if runtime_id != own and (
                    distance := math.dist(eye, (feet[0], feet[1] + STRIKE_HEIGHTS[0], feet[2]))
                ) <= REACH + STRIKE_MARGIN)
                sights[identity] = [
                    runtime_id for _, _, runtime_id, (x, y, z) in near[:STRIKE_LIMIT]
                    if any(self._open_line(eye, (x, y + height, z), passes) for height in STRIKE_HEIGHTS)]
        return sights

    @staticmethod
    def _open_line(origin, point, passes) -> bool:
        """True when ``passes`` holds for every cell the segment from ``origin`` to ``point`` crosses, the cells
        of both ends included: an entity inside a block that fills its cell cannot be struck either."""
        vector = [point[i] - origin[i] for i in range(3)]
        distance = math.sqrt(sum(value * value for value in vector))
        cell = [math.floor(value) for value in origin]
        if distance < 0.001:
            return passes(cell)
        direction = [value / distance for value in vector]
        steps = [1 if value > 0 else -1 for value in direction]
        delta = [abs(1 / value) if value else math.inf for value in direction]
        crossings = [
            ((cell[i] + (1 if steps[i] > 0 else 0) - origin[i]) / direction[i]) if direction[i] else math.inf
            for i in range(3)
        ]
        while passes(cell):
            axis = min(range(3), key=lambda index: crossings[index])
            # A point on a cell's face belongs to the cell the line came through.
            if crossings[axis] >= distance - 1e-9:
                return True
            cell[axis] += steps[axis]
            crossings[axis] += delta[axis]
        return False

    def inventory(self, name: str, identity_id: str | None = None) -> dict:
        """Read a live local-auth Bot without contacting the runtime."""
        player = self.server.get_player(UUID(identity_id) if identity_id else name)
        # With online-mode=true ordinary players have Xbox identities, as in
        # the hotbar publisher. Do not expose a human inventory via /bot.
        if player is None or str(player.xuid) or player.name.casefold() != name.casefold():
            raise ValueError("Bot is not present in the world")
        return {"name": player.name, "slots": inventory_snapshot(player)}

    def teleport(self, identity_id: str, parameters: dict[str, object], sender) -> str:
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            raise ValueError("Bot is not present in the world")
        target_name = parameters.get("target")
        if target_name:
            target = self._target_player(target_name, sender, "tp me requires a player command source")
            if not bot.teleport(target):
                raise RuntimeError("Endstone rejected the teleport")
            location = target.location
        else:
            reference = self._snapshot(sender.location) if self._is_player(sender) else None
            destination = self._resolve_destination(
                parameters,
                reference,
                default_dimension=bot.location.dimension.name,
            )
            self._aim(destination, parameters, reference, sender)
            location = self._location(destination)
            if not bot.teleport(location):
                raise RuntimeError("Endstone rejected the teleport")
        return f"{location.dimension.name} {location.x:.2f} {location.y:.2f} {location.z:.2f}"

    def resolve_goto(self, identityId, parameters, sender) -> dict[str, object]:
        """Resolve a fixed walking destination at command acceptance, without moving the Bot."""
        bot = self._bot(identityId)
        self._refuse_goto_state(bot)
        if not isinstance(parameters, dict):
            raise TypeError("goto parameters must be an object")
        has_target, has_coordinates = "target" in parameters, "coordinates" in parameters
        if has_target == has_coordinates:
            raise ValueError("goto needs exactly one target or coordinates")
        if has_target:
            target = self._target_player(parameters["target"], sender, "goto me requires a player command source")
            self._same_dimension(target, bot.location.dimension.name)
            goal = standing_cell(self._coordinates(target.location))
            goal_radius, target_kind = 1, "player"
        else:
            coordinates = parameters["coordinates"]
            if not isinstance(coordinates, (list, tuple)) or len(coordinates) != 3:
                raise ValueError("coordinates must be three coordinates")
            reference = self._snapshot(sender.location) if self._is_player(sender) else None
            goal = standing_cell(self._resolve_coordinates(coordinates, reference))
            goal_radius, target_kind = 0, "coordinates"
        dimension_name = str(bot.location.dimension.name)
        return {
            "dimension": WIRE_DIMENSIONS.get(dimension_name, dimension_name.lower()),
            "start": standing_cell(self._coordinates(bot.location)),
            "goal": goal,
            "goalRadius": goal_radius,
            "targetKind": target_kind,
        }

    @staticmethod
    def _refuse_goto_state(bot) -> None:
        """Reject states stage-1 walking cannot safely start from.

        Endstone 0.11 exposes ``is_sneaking`` but no vehicle or open-inventory relation. Those two
        probes are therefore duck-typed for API builds that carry them; the runtime remains responsible
        for the same refusals from its authoritative session state.
        """
        refusal = None
        vehicle = getattr(bot, "vehicle", None)
        if bool(getattr(bot, "is_riding", False)) or (vehicle is not None and vehicle is not False):
            refusal = "riding", "Bot is riding; dismount before walking"
        elif bool(getattr(bot, "is_sneaking", False)):
            refusal = "sneaking", "Bot is sneaking; sneak off before walking"
        else:
            open_container = getattr(bot, "open_container", None)
            if (bool(getattr(bot, "is_using_container", False))
                    or (open_container is not None and open_container is not False)):
                refusal = "container_open", "Bot is using a container"
        if refusal is not None:
            code, template = refusal
            error = LocalizedError(template)
            error.code = code
            raise error

    def terrain_begin(self, dimension, origin, size) -> dict:
        service = self._terrain_reads()
        return service.begin(self._dimension_named(dimension), origin, size)

    def terrain_status(self, readId, snapshot=False) -> dict:
        return self._terrain_reads().status(readId, snapshot)

    def terrain_cancel(self, readId) -> dict:
        return {"canceled": self._terrain_reads().cancel(readId)}

    def _terrain_reads(self):
        if self.terrain_reads is None:
            raise RuntimeError("terrain reads are unavailable")
        return self.terrain_reads

    def _dimension_named(self, name) -> object:
        text = str(name)
        dimension_name = DIMENSIONS.get(text.lower())
        if dimension_name is None:
            dimension_name = next((known for known in DIMENSION_HEIGHTS if known.lower() == text.lower()), text)
        try:
            dimension = self.server.level.get_dimension(dimension_name)
        except (KeyError, ValueError) as error:
            raise LocalizedError("Unknown dimension: {dimension}", dimension=text) from error
        if dimension is None:
            raise LocalizedError("Unknown dimension: {dimension}", dimension=text)
        return dimension

    def _aim(self, destination: dict[str, object], parameters: dict[str, object], reference, sender) -> None:
        """Turn a place toward `facing <player>` or `facing <x> <y> <z>`; tp and spawn aim the same way."""
        if "facingTarget" in parameters:
            target = self._target_player(
                parameters["facingTarget"], sender, "facing me requires a player command source")
            self._same_dimension(target, destination["dimension"])
            # Feet to feet is eyes to eyes: both stand 1.62 above.
            destination["rotation"] = self._facing(destination["coordinates"], self._coordinates(target.location))
        elif "facingCoordinates" in parameters:
            facing = self._resolve_coordinates(parameters["facingCoordinates"], reference)
            destination["rotation"] = self._facing(self._eye(destination["coordinates"]), facing)

    def look_at(self, identity_id: str, coordinates: list[object] | dict[str, object],
                sender=None) -> tuple[float, float]:
        """Yaw and pitch from the Bot's eyes to a point, or to the eyes of ``{"player": name}``.

        ``sender`` is who `look at me` means; no other look needs one.
        """
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            raise ValueError("Bot is not present in the world")
        eyes = self._eye(self._coordinates(bot.location))
        if isinstance(coordinates, dict):
            player = self._target_player(
                coordinates["player"], sender, "look at me requires a player command source")
            self._same_dimension(player, bot.location.dimension.name)
            return self._facing(eyes, self._eye(self._coordinates(player.location)))
        return self._facing(eyes, self._resolve_coordinates(coordinates, bot.location))

    def resolve_interaction(self, identity_id: str, parameters: dict[str, object], sender) -> dict[str, object]:
        """Resolve a client block click without changing the world in the plugin.

        Without a face, the face toward the Bot's eyes is clicked, as for destroy.
        """
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            raise ValueError("Bot is not present in the world")
        # `~` is relative to the Bot, as for destroy and block.
        coordinates = self._resolve_coordinates(parameters["coordinates"], bot.location)
        block_position = [math.floor(value) for value in coordinates]
        location = bot.location
        block = location.dimension.get_block_at(*block_position)
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        face = parameters.get("face")
        reach = self._reach(location.dimension, eye, block_position, None if face is None else (int(face),))
        if not reach["reachable"]:
            self._refuse(reach)
        if face is None:
            face = reach["face"]
        return {
            "blockPosition": block_position,
            "blockRuntimeId": int(block.data.runtime_id),
            "face": int(face),
        }

    @staticmethod
    def _face_toward(location, cell) -> int:
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        offsets = [eye[index] - (cell[index] + 0.5) for index in range(3)]
        axis = max(range(3), key=lambda index: abs(offsets[index]))
        # Face numbering uses Y, Z, X order; parity is down/north/west versus up/south/east.
        return ((5, 4), (1, 0), (3, 2))[axis][0 if offsets[axis] > 0 else 1]

    def reachable_block(self, identity_id: str, block_type: str, reach: float, area: dict | None = None,
                        container: bool = False, dry: bool = False) -> list[int]:
        """The nearest block of a type the Bot can see and reach (any part of a facing side); x-ray never.

        ``area`` (BOT-027) only narrows the candidates; reach and sight stay the same. ``container`` treats a lit
        furnace, blast furnace or smoker as its unlit type (it is the same container); destroying keeps exact ids.
        ``dry`` takes one beside water or lava, where its drop would be lost, only when there is no other.
        """
        bot = self._bot(identity_id)
        self._known_block(block_type)
        location = bot.location
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        area = self._area(area, location)
        candidates = self._find(location, block_type, math.ceil(reach) + 1, SEARCH_LIMIT_MAX, area,
                                FURNACE_TYPE_FORMS.get(block_type) if container else None)
        candidates.sort(key=lambda entry: math.dist(eye, (entry["x"] + 0.5, entry["y"] + 0.5, entry["z"] + 0.5)))
        beside_liquid = None
        for entry in candidates:
            # find_blocks already applied the one targeting rule (REACH); a shorter reach narrows it.
            cell = [entry["x"], entry["y"], entry["z"]]
            if entry["reachable"] and (reach >= REACH or self._visible_point(
                    location.dimension, eye, cell, reach) is not None):
                if not dry or not self._beside_liquid(location.dimension, cell):
                    return cell
                beside_liquid = beside_liquid or cell
        if beside_liquid is not None:
            if len(candidates) == SEARCH_LIMIT_MAX:
                return self._dry_beyond(location, eye, block_type, reach, area, candidates) or beside_liquid
            return beside_liquid
        raise LocalizedError("No {block} in sight within {reach} blocks",
                             block=block_type.removeprefix("minecraft:"), reach=f"{reach:g}")

    def _dry_beyond(self, location, eye, block_type: str, reach: float, area: dict | None,
                    checked: list[dict]) -> list[int] | None:
        """The nearest reachable cell no liquid touches, past the ``checked`` ones a full candidate list held.

        Tries at most SEARCH_LIMIT_MAX lines of sight, as the list before it did.
        """
        seen = {(entry["x"], entry["y"], entry["z"]) for entry in checked}
        rest = [[entry["x"], entry["y"], entry["z"]] for entry in self._scan_candidates(
            location, math.ceil(reach) + 1, None, area, block_type.__eq__)]
        rest = sorted((cell for cell in rest if tuple(cell) not in seen),
                      key=lambda cell: math.dist(eye, [value + 0.5 for value in cell]))
        dry = (cell for cell in rest if not self._beside_liquid(location.dimension, cell))
        return next((cell for cell in islice(dry, SEARCH_LIMIT_MAX)
                     if self._visible_point(location.dimension, eye, cell, min(reach, REACH)) is not None), None)

    @staticmethod
    def _beside_liquid(dimension, cell) -> bool:
        """Whether water or lava touches the cell: what drops there floats away or burns."""
        return any(str(dimension.get_block_at(*(cell[index] + side[index] for index in range(3))).type)
                   in NON_FLOOR_BLOCKS for side in NEIGHBOURS_BY_FACE)

    @classmethod
    def _reach(cls, dimension, eye, cell, faces=None) -> dict:
        """Whether the Bot can target ``cell`` from ``eye`` now (BOT-028), by the one rule destroy and interact use.

        ``{"reachable": True, "face": f, "point": p}`` when a clear line reaches a facing side within REACH;
        otherwise ``{"reachable": False, "reachCode": code}`` with ``obstruction`` ``{x, y, z, type}`` for
        ``blocked``. Codes: ``not_a_target`` (air or liquid), ``out_of_reach``, ``blocked``.
        """
        block_type = str(dimension.get_block_at(*cell).type)
        if block_type in NON_MINING_TARGETS:
            return {"reachable": False, "reachCode": "not_a_target"}
        nearest = [max(cell[i], min(eye[i], cell[i] + 1)) for i in range(3)]
        if math.dist(eye, nearest) > REACH:
            return {"reachable": False, "reachCode": "out_of_reach"}
        if nearest == eye:
            # The eye is inside the block: no side faces it, so there is nothing to aim at.
            return {"reachable": False, "reachCode": "blocked", "overlaps": True}
        visible = cls._visible_point(dimension, eye, cell, REACH, faces)
        if visible is not None:
            return {"reachable": True, "face": visible[0], "point": visible[1]}
        # The nearest point is in reach but every aimed point on a side is just past it (a block touching the
        # limit): a clear line that only misses on distance is out of reach, not blocked.
        if cls._visible_point(dimension, eye, cell, math.inf, faces) is not None:
            return {"reachable": False, "reachCode": "out_of_reach"}
        obstruction = cls._obstruction(dimension, eye, cell, faces)
        return {"reachable": False, "reachCode": "blocked", **({"obstruction": obstruction} if obstruction else {})}

    @classmethod
    def _obstruction(cls, dimension, eye, cell, faces=None) -> dict | None:
        """The first block that stops the line from the eye to ``cell``'s centre, else the block covering its
        nearest facing side; None when neither is found (the eye is inside the block)."""
        centre = [value + 0.5 for value in cell]
        stop = cls._first_stop(dimension, eye, centre, cell)
        if stop is None:
            for face in faces if faces is not None else range(6):
                axis = FACE_AXES[face]
                plane = cell[axis] + (1 if face % 2 else 0)
                if (eye[axis] - plane if face % 2 else plane - eye[axis]) <= 0:
                    continue
                neighbour = [cell[index] + NEIGHBOURS_BY_FACE[face][index] for index in range(3)]
                if not _aim_through(str(dimension.get_block_at(*neighbour).type)):
                    stop = neighbour
                    break
        if stop is None:
            return None
        return {"x": stop[0], "y": stop[1], "z": stop[2], "type": str(dimension.get_block_at(*stop).type)}

    @staticmethod
    def _first_stop(dimension, origin, point, target) -> list[int] | None:
        """The first cell on the segment that an aimed line cannot pass, before ``target``; None if it is clear."""
        vector = [point[i] - origin[i] for i in range(3)]
        distance = math.sqrt(sum(value * value for value in vector))
        if distance < 0.001:
            return None
        direction = [value / distance for value in vector]
        cell = [math.floor(value) for value in origin]
        steps = [1 if value > 0 else -1 for value in direction]
        delta = [abs(1 / value) if value else math.inf for value in direction]
        crossings = [
            ((cell[i] + (1 if steps[i] > 0 else 0) - origin[i]) / direction[i]) if direction[i] else math.inf
            for i in range(3)
        ]
        while True:
            if cell == list(target):
                return None
            if not _aim_through(str(dimension.get_block_at(*cell).type)):
                return list(cell)
            axis = min(range(3), key=lambda index: crossings[index])
            if crossings[axis] > distance + 0.01:
                return None
            cell[axis] += steps[axis]
            crossings[axis] += delta[axis]

    @staticmethod
    def _refuse(reach: dict):
        code = reach["reachCode"]
        template = REFUSALS[code]
        obstruction = reach.get("obstruction")
        if code == "blocked" and reach.get("overlaps"):
            raise TargetRefused(code, "Target block overlaps the Bot's eye position", obstruction)
        if code == "blocked" and obstruction is not None:
            raise TargetRefused(code, "Target is blocked by {block} at {x} {y} {z}", obstruction,
                                block=obstruction["type"].removeprefix("minecraft:"), x=obstruction["x"],
                                y=obstruction["y"], z=obstruction["z"])
        raise TargetRefused(code, template, obstruction, **({"reach": f"{REACH:g}"} if code == "out_of_reach" else {}))

    @staticmethod
    def _public_reach(reach: dict) -> dict:
        return {key: value for key, value in reach.items() if key in {"reachable", "reachCode", "obstruction"}}

    @classmethod
    def _visible_point(cls, dimension, eye, cell, reach, faces=None):
        """A (face, point) on a side facing the eye that a clear line reaches within ``reach``, or None.

        Each side is sampled at its centre and near its corners, so a block
        partly hidden by a neighbour still counts, as it would for a player.
        """
        facing = []
        for face in faces if faces is not None else range(6):
            axis = FACE_AXES[face]
            plane = cell[axis] + (1 if face % 2 else 0)
            beyond = eye[axis] - plane if face % 2 else plane - eye[axis]
            if beyond <= 0:
                continue  # the eye is behind or level with this side
            neighbour = [cell[index] + NEIGHBOURS_BY_FACE[face][index] for index in range(3)]
            if not _aim_through(str(dimension.get_block_at(*neighbour).type)):
                continue  # covered by another block
            facing.append((beyond, face, axis, plane))
        for _, face, axis, plane in sorted(facing, reverse=True):
            tangents = [index for index in range(3) if index != axis]
            for offsets in FACE_SAMPLES:
                point = [0.0, 0.0, 0.0]
                point[axis] = plane
                for tangent, offset in zip(tangents, offsets):
                    point[tangent] = cell[tangent] + 0.5 + offset
                if math.dist(eye, point) <= reach and cls._clear_line(dimension, eye, point, cell):
                    return face, point
        return None

    @staticmethod
    def _clear_line(dimension, origin, point, target) -> bool:
        """True when the segment from ``origin`` enters ``target`` through see-through cells only."""
        vector = [point[i] - origin[i] for i in range(3)]
        distance = math.sqrt(sum(value * value for value in vector))
        if distance < 0.001:
            return False
        direction = [value / distance for value in vector]
        cell = [math.floor(value) for value in origin]
        steps = [1 if value > 0 else -1 for value in direction]
        delta = [abs(1 / value) if value else math.inf for value in direction]
        crossings = [
            ((cell[i] + (1 if steps[i] > 0 else 0) - origin[i]) / direction[i]) if direction[i] else math.inf
            for i in range(3)
        ]
        travelled = 0.0
        while travelled <= distance + 0.01:
            if cell == target:
                return True
            if not _aim_through(str(dimension.get_block_at(*cell).type)):
                return False
            axis = min(range(3), key=lambda index: crossings[index])
            travelled = crossings[axis]
            cell[axis] += steps[axis]
            crossings[axis] += delta[axis]
        return False

    def _controller(self, player_id: str):
        player = self.server.get_player(UUID(player_id))
        if player is None:
            raise ValueError("Command player is no longer online")
        return player

    def held_book_pages(self, player_id: str, writable: bool = False) -> list[str]:
        """Page texts of the book the controller holds in the main hand; the item is not changed."""
        return book_pages(self._controller(player_id).inventory.item_in_main_hand, writable)

    def fill_held_book(self, player_id: str, pages: list[str], expected: list[str] | None = None) -> None:
        """Write pages into the book and quill the controller holds (see ``fill_book``); no item is created."""
        inventory = self._controller(player_id).inventory
        inventory.item_in_main_hand = fill_book(inventory.item_in_main_hand, pages, expected)

    def _bot(self, identity_id: str):
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            raise ValueError("Bot is not present in the world")
        return bot

    def target(self, identity_id: str) -> dict:
        """What the Bot's crosshair hits within reach: the nearer of a block and a non-player entity."""
        bot = self._bot(identity_id)
        location = bot.location
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        yaw, pitch = math.radians(float(location.yaw)), math.radians(float(location.pitch))
        direction = [-math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch)]
        dimension = location.dimension
        found = self._ray_block(dimension, eye, direction, REACH)
        result = {"kind": None, "block": None, "entity": None, "distance": None}
        nearest = None
        if found is not None:
            cell, block, face = found
            # Where the ray enters the block, so an entity behind it never wins.
            nearest = _ray_entry(eye, direction, cell)
            distance = math.dist(eye, [value + 0.5 for value in cell])
            result = {"kind": "block", "entity": None, "distance": round(distance, 1),
                      "block": {"x": cell[0], "y": cell[1], "z": cell[2], "face": FACE_NAMES[face],
                                "type": str(block.type)}}
        for actor in dimension.actors:
            if actor.type == "minecraft:player":
                continue
            center = [float(actor.location.x), float(actor.location.y) + 0.6, float(actor.location.z)]
            offset = [center[index] - eye[index] for index in range(3)]
            along = sum(offset[index] * direction[index] for index in range(3))
            if along <= 0 or along > REACH:
                continue
            miss = math.dist(offset, [direction[index] * along for index in range(3)])
            if miss <= 0.6 and (nearest is None or along < nearest):
                nearest = along
                result = {"kind": "entity", "block": None, "distance": round(along, 1),
                          "entity": {"runtimeId": str(actor.runtime_id), "type": actor.type}}
        return result

    def block_info(self, identity_id: str, coordinates: list[object]) -> dict:
        """One block's type and states; `~` is relative to the Bot. Any position is allowed."""
        bot = self._bot(identity_id)
        position = [math.floor(value) for value in self._resolve_coordinates(coordinates, bot.location)]
        location = bot.location
        block = location.dimension.get_block_at(*position)
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        # The same shape a block.change occurrence gives in fromStates and toStates.
        return {"x": position[0], "y": position[1], "z": position[2], "type": str(block.type),
                "states": block_states(block),
                **self._public_reach(self._reach(location.dimension, eye, position))}

    def _known_block(self, block_type: str) -> None:
        try:
            self.server.create_block_data(block_type)
        except (RuntimeError, ValueError) as error:
            raise LocalizedError("Unknown block type: {block}", block=block_type.removeprefix("minecraft:")) from error

    def resolve_area(self, identity_id: str, area: dict) -> dict:
        """``area`` with ``~`` and the Bot-centred sphere fixed at the Bot's position now (BOT-027)."""
        return self._area(area, self._bot(identity_id).location)

    def _area(self, area: dict | None, location) -> dict | None:
        # Resolving a resolved area returns it unchanged; it also validates what crossed the link.
        return None if area is None else areas.resolve_area(area, self._coordinates(location))

    def find_blocks(self, identity_id: str, block_type: str, limit: int, area: dict | None = None) -> list[dict]:
        """Nearest exposed blocks of one type, nearest the Bot first; hidden blocks are never reported.

        Without an area (or with only ``except``), a sphere of BLOCKS_RADIUS around the Bot; an area's
        ``within`` replaces it but never reaches past BLOCKS_RANGE from the Bot (BOT-027).
        """
        bot = self._bot(identity_id)
        self._known_block(block_type)
        location = bot.location
        area = self._area(area, location)
        radius = BLOCKS_RADIUS
        within = None if area is None else area.get("within")
        if within is not None:
            feet = self._coordinates(location)
            if within["shape"] == "sphere":
                # Every cell of a sphere lies within its radius of the centre, so its bounding box would
                # overstate the scan (a corner is sqrt(3) radii away).
                radius = min(BLOCKS_RANGE, math.ceil(math.dist(feet, within["at"]) + within["radius"]))
            else:
                bounds = areas.bounds(area)
                corners = [[(bounds[0] if corner >> axis & 1 else bounds[1])[axis] + 0.5 for axis in range(3)]
                           for corner in range(8)]
                radius = min(BLOCKS_RANGE, math.ceil(max(math.dist(feet, corner) for corner in corners) + 1))
        return [{**entry, "besideLiquid": self._beside_liquid(location.dimension, [entry[axis] for axis in "xyz"])}
                for entry in self._find(location, block_type, radius, limit, area)]

    def _scan_candidates(self, location, radius: int, limit: int | None, area: dict | None,
                         wanted: Callable[[str], bool]) -> list[dict]:
        """Exposed cells accepted by ``wanted`` under the shared feet-to-centre candidate filter."""
        dimension = location.dimension
        low, high = DIMENSION_HEIGHTS.get(dimension.name, (-64, 319))
        feet = self._coordinates(location)
        origin = [math.floor(value) for value in feet]
        found = []
        # Nearest cells first; stop once no farther cell can beat the limit-th match.
        for cell_distance, dx, dy, dz in _search_offsets(radius):
            if limit is not None and len(found) >= limit and cell_distance - CELL_SLACK > found[limit - 1]["exact"]:
                break
            x, y, z = origin[0] + dx, origin[1] + dy, origin[2] + dz
            if not low <= y <= high or not areas.contains(area, (x, y, z)):
                continue
            distance = math.dist(feet, (x + 0.5, y + 0.5, z + 0.5))
            if distance > radius or not wanted(str(dimension.get_block_at(x, y, z).type)):
                continue
            if _exposed(dimension, x, y, z):
                found.append({"x": x, "y": y, "z": z, "distance": round(distance, 1), "exact": distance})
                found.sort(key=lambda entry: entry["exact"])
        return found

    def _find(self, location, block_type: str, radius: int, limit: int, area: dict | None,
              block_types: tuple[str, ...] | None = None) -> list[dict]:
        wanted = block_types or (block_type,)
        found = self._scan_candidates(location, radius, limit, area, wanted.__contains__)
        dimension = location.dimension
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        return [{**{key: value for key, value in entry.items() if key != "exact"},
                 "reachable": self._reach(dimension, eye, [entry["x"], entry["y"], entry["z"]])["reachable"]}
                for entry in found[:limit]]

    def visible_scan_begin(self, identity_id: str, limit: int = SEARCH_LIMIT_MAX) -> dict:
        """Begin a nearest-first scan of mineable block types visible within BLOCKS_RANGE.

        Visibility is the ``find_blocks`` rule: an exposed face a player could see, not x-ray and not
        limited to the destroy reach. Air, liquids and unbreakable blocks are out. The scan is
        type-oriented: every cell is read at most once, exposure is checked only for a type not already
        found, and the type limit ends it early. The reader captures the dimension and position here;
        it never looks the Bot up again, so logout mid-scan is safe.
        """
        bot = self._bot(identity_id)
        location = bot.location
        dimension = location.dimension
        low, high = DIMENSION_HEIGHTS.get(dimension.name, (-64, 319))
        feet = self._coordinates(location)
        origin = [math.floor(value) for value in feet]
        reader = VisibleScanReader(dimension, origin, feet, low, high, limit)
        return self._visible_scans().begin(reader)

    def visible_scan_status(self, scanId) -> dict:
        return self._visible_scans().status(scanId)

    def visible_scan_cancel(self, scanId) -> dict:
        return {"canceled": self._visible_scans().cancel(scanId)}

    def _visible_scans(self):
        if self.visible_scans is None:
            raise RuntimeError("visible-block scans are unavailable")
        return self.visible_scans

    def resolve_dismount(self, identity_id: str, vehicle_runtime_id: str | None) -> dict[str, float] | None:
        """Pick a vanilla-style exit next to the vehicle, as a feet position.

        Returns None when the Bot or vehicle is not observable or no exit is
        free; the Bot then stays where the vehicle was, as before.
        """
        bot = self.server.get_player(UUID(identity_id))
        if bot is None or vehicle_runtime_id is None:
            return None
        dimension = bot.location.dimension
        vehicle = next((actor for actor in dimension.actors if str(actor.runtime_id) == str(vehicle_runtime_id)), None)
        if vehicle is None:
            return None
        location = vehicle.location
        if vehicle.type.endswith("boat"):
            yaw = float(bot.location.yaw)
        else:
            velocity = vehicle.velocity
            moving = math.hypot(float(velocity.x), float(velocity.z)) > 0.01
            yaw = math.degrees(math.atan2(-float(velocity.x), float(velocity.z))) if moving else float(location.yaw)
        base = (math.floor(location.x), math.floor(location.y), math.floor(location.z))

        def block(x, y, z):
            return str(dimension.get_block_at(x, y, z).type)

        for dy in (0, 1, -1):
            for dx, dz in _exit_cells(_cardinal(yaw), vehicle.type):
                x, y, z = base[0] + dx, base[1] + dy, base[2] + dz
                floor, feet, head = block(x, y - 1, z), block(x, y, z), block(x, y + 1, z)
                if (_passable(floor) or floor in NON_FLOOR_BLOCKS or floor in HAZARD_BLOCKS
                        or not _passable(feet) or not _passable(head)):
                    continue
                point = _clear_of_vehicle((x, z), (float(location.x), float(location.z)),
                                          VEHICLE_HALF_WIDTHS.get(vehicle.type, DEFAULT_VEHICLE_HALF_WIDTH))
                if point is None:
                    continue
                return {"x": point[0], "y": float(y), "z": point[1]}
        return None

    def assert_name_available(self, name: str, identity_id: str | None = None) -> None:
        player = self.server.get_player(name)
        if player is not None and (identity_id is None or str(player.unique_id) != str(identity_id)):
            raise LocalizedError("An online player named {name} already exists", name=name)

    @staticmethod
    def _ray_block(dimension, origin, direction, distance):
        """Voxel ray cast; returns the first non-air/liquid cell and entry face."""
        cell = [math.floor(value) for value in origin]
        steps = [1 if value > 0 else -1 for value in direction]
        delta = [abs(1 / value) if value else math.inf for value in direction]
        crossings = [
            ((cell[i] + (1 if steps[i] > 0 else 0) - origin[i]) / direction[i]) if direction[i] else math.inf
            for i in range(3)
        ]
        travelled, face = 0.0, 1
        while travelled <= distance:
            block = dimension.get_block_at(*cell)
            # Light blocks are invisible in Survival; the crosshair passes them like air.
            if block.type not in NON_MINING_TARGETS and not str(block.type).startswith("minecraft:light_block"):
                return list(cell), block, face
            axis = min(range(3), key=lambda index: crossings[index])
            travelled = crossings[axis]
            cell[axis] += steps[axis]
            face = ((4, 5), (0, 1), (2, 3))[axis][0 if steps[axis] > 0 else 1]
            crossings[axis] += delta[axis]
        return None

    def resolve_mining(self, identity_id: str, parameters: dict[str, object], sender) -> dict[str, object] | None:
        """Observe a reachable target; all destruction stays in BDS gameplay."""
        bot = self.server.get_player(UUID(identity_id))
        if bot is None:
            raise ValueError("Bot is not present in the world")
        location = bot.location
        eye = [float(location.x), float(location.y) + EYE_HEIGHT, float(location.z)]
        dimension = location.dimension
        if "coordinates" in parameters:
            target = [math.floor(value) for value in self._resolve_coordinates(parameters["coordinates"], location)]
            faces = (int(parameters["face"]),) if "face" in parameters else None
            # Aim at a visible part of a side toward the Bot; grass, flowers and torches do not hide it.
            reach = self._reach(dimension, eye, target, faces)
            if not reach["reachable"]:
                self._refuse(reach)
            block = dimension.get_block_at(*target)
            face, hit = reach["face"], reach["point"]
        else:
            # The crosshair stops at the first block that is not air or liquid, as a player's does.
            yaw, pitch = math.radians(location.yaw), math.radians(location.pitch)
            direction = [-math.sin(yaw) * math.cos(pitch), -math.sin(pitch), math.cos(yaw) * math.cos(pitch)]
            found = self._ray_block(dimension, eye, direction, REACH)
            if found is None:
                if parameters.get("continuous"):
                    return None
                raise TargetRefused("not_a_target", "No block in the Bot's line of sight within {reach} blocks",
                                    reach=f"{REACH:g}")
            target, block, face = found
            hit = [value + 0.5 for value in target]
        if str(block.type) in UNBREAKABLE:
            if parameters.get("continuous"):
                return None
            raise TargetRefused("unbreakable", "{block} cannot be destroyed in Survival",
                                block=str(block.type).removeprefix("minecraft:"))
        yaw, pitch = self._facing(eye, hit)
        if parameters.get("continuous"):
            yaw, pitch = float(location.yaw), float(location.pitch)
        return {
            "blockPosition": target,
            "blockRuntimeId": int(block.data.runtime_id),
            "blockName": block.type,
            "face": face,
            "yaw": yaw,
            "pitch": pitch,
            "dimension": dimension.name,
        }

    def _resolve_destination(self, parameters, reference=None, default_dimension=None):
        coordinates = self._resolve_coordinates(parameters["coordinates"], reference)
        reference_dimension = reference.get("dimension", "") if isinstance(reference, dict) else ""
        dimension = str(parameters.get("dimension") or default_dimension or reference_dimension)
        if not dimension:
            raise ValueError("A dimension is required for this command source")
        result = {"coordinates": coordinates, "dimension": DIMENSIONS.get(dimension.lower(), dimension)}
        if "rotation" in parameters:
            result["rotation"] = list(parameters["rotation"])
        elif reference is not None:
            result["rotation"] = list(reference["rotation"])
        else:
            result["rotation"] = [0.0, 0.0]
        return result

    def _resolve_coordinates(self, values, reference):
        resolved = []
        if isinstance(reference, dict):
            current = reference["coordinates"]
        else:
            current = self._coordinates(reference) if reference is not None else None
        for index, value in enumerate(values):
            if isinstance(value, (list, tuple)) and value[0] == "relative":
                if current is None:
                    raise ValueError("Relative coordinates require a player command source")
                resolved.append(current[index] + float(value[1]))
            else:
                resolved.append(float(value))
        if not all(math.isfinite(value) and abs(value) <= WORLD_LIMIT for value in resolved):
            raise LocalizedError("Coordinates must be within the world (at most 30000000 from 0)")
        return resolved

    @staticmethod
    def _coordinates(location):
        return [float(location.x), float(location.y), float(location.z)]

    @staticmethod
    def _eye(feet):
        """Where a player standing at ``feet`` looks from. The view starts there, so angles do too."""
        return [feet[0], feet[1] + EYE_HEIGHT, feet[2]]

    @staticmethod
    def _facing(origin, target):
        dx, dy, dz = (target[index] - origin[index] for index in range(3))
        horizontal = math.hypot(dx, dz)
        return math.degrees(math.atan2(-dx, dz)) % 360, -math.degrees(math.atan2(dy, horizontal))

    def _location(self, placement):
        try:
            dimension = self.server.level.get_dimension(placement["dimension"])
        except (KeyError, ValueError) as error:
            raise LocalizedError("Unknown dimension: {dimension}", dimension=placement["dimension"]) from error
        if dimension is None:
            raise LocalizedError("Unknown dimension: {dimension}", dimension=placement["dimension"])
        x, y, z = placement["coordinates"]
        yaw, pitch = placement["rotation"]
        return Location(dimension, x, y, z, pitch, yaw)
