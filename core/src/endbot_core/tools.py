"""Which item in a Bot's inventory breaks a block best (`hold best`, `destroy ... tool best`).

A pure choice over the generated table (``tool_table``) and an inventory as the plugin reads it
(``{"slot": "3", "name": ..., "count": ..., "durability": {"remaining", "max"}, "efficiency": n,
"silkTouch": n, "fortune": n}``). Holding the choice stays an ordinary hotbar select or inventory swap,
as `hold <item>` does.

The break time follows the vanilla rule a player's client predicts with: a tool's speed for the block's
material (plus efficiency squared plus one), divided by the hardness, over 30 ticks when the item makes the block
drop and 100 when it does not; a block whose progress passes one in a tick breaks at once. Haste, mining fatigue,
water and standing in the air are left out: they slow every item alike, so the choice stays the same.

Like Karakuri's thriftyTool, the choice spends the cheapest tool that is fast enough: among the items that make the
block drop (every item, when none does), those no more than one tick slower than the fastest; of them, the one with
the least durability when new (a hand, an empty slot or any item that takes no damage is zero), then the least
durability left. A diamond pickaxe is not worn on stone a stone pickaxe breaks as fast. Ties keep the held slot,
then prefer the hotbar, so a choice moves nothing it does not have to.

The table only says which tool tier a block needs. Some blocks drop something only to Silk Touch, only to shears, or
only to either, which the data does not record; they are listed here, so an item with Silk Touch (the plugin reports
``"silkTouch"``) or shears counts as the only item that makes them drop. The lists follow what BDS 1.26.71.1 dropped
when asked block by block (`scripts/raknet_spike.py --tools`, which compares them again). Leaves are not listed: a hand
gets saplings from them by chance.

``spare`` counts uses a break would spend: none on a block that breaks at once, two for a sword (as a player's
sword wears on blocks), one for any other damageable item; shears spend one on every block.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from endbot_core.tool_table import BLOCKS, HARVEST, MATERIALS

# A choice may be this many ticks slower than the fastest item and still be taken for being cheaper.
SLOWER_TICKS = 1
HOTBAR = range(1, 10)
INVENTORY = range(1, 37)
SHEARS = "minecraft:shears"
# Blocks that drop nothing unless broken with Silk Touch. Tinted glass and the chemistry set's hard glass drop
# themselves to any item, and coral blocks need a pickaxe instead.
SILK_TOUCH_ONLY = frozenset(
    {f"minecraft:{name}" for name in (
        "ice", "packed_ice", "blue_ice", "brittle_ice", "bee_nest", "turtle_egg", "chiseled_bookshelf", "mushroom_stem",
        "small_amethyst_bud", "medium_amethyst_bud", "large_amethyst_bud",
        "sculk", "sculk_catalyst", "sculk_sensor", "sculk_shrieker", "calibrated_sculk_sensor",
    )}
    | {name for name in BLOCKS if name.endswith(("glass", "glass_pane"))
       and name != "minecraft:tinted_glass" and not name.startswith("minecraft:hard_")}
    | {name for name in BLOCKS if name.endswith(("_coral", "_coral_fan", "_coral_wall_fan"))}
    | {name for name in BLOCKS if name.startswith("minecraft:infested_")}
)
# Blocks that drop nothing unless broken with shears.
SHEARS_ONLY = frozenset(
    f"minecraft:{name}" for name in ("glow_lichen", "vine", "seagrass", "nether_sprouts", "small_dripleaf_block")
)
# Blocks that drop nothing unless broken with shears or Silk Touch.
SHEARS_OR_SILK_TOUCH = frozenset(
    f"minecraft:{name}" for name in ("hanging_roots", "pale_hanging_moss", "bush", "short_dry_grass", "tall_dry_grass")
)


@dataclass(frozen=True)
class Choice:
    """The slot to hold (1-9 hotbar, 10-36 inventory) and what holding it gives."""

    slot: int
    item: str | None  # None: an empty hotbar slot, a bare hand
    ticks: int  # predicted break time; 0 breaks at once
    drops: bool  # the block drops something when broken with it
    held: bool  # the slot is already held: nothing to change
    silk_touch: int = 0
    fortune: int = 0


def known(block_type: str) -> bool:
    return _block_type(block_type) in BLOCKS


def _block_type(block_type: str) -> str:
    return block_type if ":" in block_type else f"minecraft:{block_type}"


def break_ticks(
    block_type: str, item: str | None, efficiency: int = 0, silk_touch: bool = False
) -> tuple[int, bool]:
    """(ticks, drops) for breaking ``block_type`` with ``item`` (None: a hand); the block must be in the table."""
    block_type = _block_type(block_type)
    hardness, material, harvest = BLOCKS[block_type]
    harvests = harvest is None or item in HARVEST[harvest]
    drops = harvests
    if block_type in SILK_TOUCH_ONLY:
        drops = silk_touch
    elif block_type in SHEARS_ONLY:
        drops = item == SHEARS
    elif block_type in SHEARS_OR_SILK_TOUCH:
        drops = silk_touch or item == SHEARS
    if hardness == 0:
        return 0, drops
    speed = MATERIALS.get(material, {}).get(item) if material is not None else None
    speed = 1.0 if speed is None else speed + (efficiency * efficiency + 1 if efficiency > 0 else 0)
    progress = speed / hardness / (30 if harvests else 100)
    return (0 if progress > 1 else math.ceil(round(1 / progress, 9))), drops


def wear(block_type: str, item: str | None) -> int:
    """Uses one break of ``block_type`` spends from a damageable ``item``."""
    if item is None:
        return 0
    if item == SHEARS:
        return 1  # shears wear on every block, also one that breaks at once
    if BLOCKS[_block_type(block_type)][0] == 0:
        return 0
    return 2 if item.endswith("_sword") else 1


def _slot(entry) -> int | None:
    label = str(entry.get("slot", ""))
    return int(label) if label.isascii() and label.isdecimal() and int(label) in INVENTORY else None


def choose(
    block_type: str, slots: list[dict], held: int, spare: int | None = None, only: str | None = None,
    enchantment: str | None = None,
) -> Choice | None:
    """The best slot for ``block_type``, or None when the block is not in the table (keep what is held).

    ``slots`` is the plugin's inventory list; ``held`` the selected hotbar slot (1-9). With ``spare``, a tool with
    fewer than that many uses left after this break is not taken, so it is not broken; an empty hotbar slot is taken
    in its place, and LookupError says there is none.

    ``only`` names the one item to choose among, never a bare hand. LookupError then says that no such item is left,
    and a block missing from the table takes the first one. ``enchantment`` is ``silk_touch`` or ``fortune`` and
    narrows the choice to items with it; Fortune's highest level comes first, then the usual ranking. An enchanted
    choice never falls back to a bare hand.
    """
    if enchantment not in {None, "silk_touch", "fortune"}:
        raise ValueError("unknown tool enchantment choice")
    block_type = _block_type(block_type)
    if block_type not in BLOCKS and only is None:
        return None
    candidates = []  # (sort key, Choice)
    occupied = set()
    for entry in slots:
        slot = _slot(entry)
        if slot is None or int(entry.get("count") or 0) <= 0:
            continue
        occupied.add(slot)
        if only is not None and entry["name"] != only:
            continue
        silk_touch = int(entry.get("silkTouch") or 0)
        fortune = int(entry.get("fortune") or 0)
        if ((enchantment == "silk_touch" and silk_touch <= 0)
                or (enchantment == "fortune" and fortune <= 0)):
            continue
        durability = entry.get("durability") or {}
        maximum, remaining = int(durability.get("max") or 0), int(durability.get("remaining") or 0)
        uses = wear(block_type, entry["name"]) if block_type in BLOCKS else 1
        if maximum and spare is not None and remaining - uses < spare:
            continue
        efficiency = int(entry.get("efficiency") or 0)
        ticks, drops = (break_ticks(block_type, entry["name"], efficiency, silk_touch > 0)
                        if block_type in BLOCKS else (0, True))
        choice = Choice(slot, entry["name"], ticks, drops, slot == held, silk_touch, fortune)
        candidates.append(((maximum, remaining if maximum else 0), choice))
    if only is None and enchantment is None:
        ticks, drops = break_ticks(block_type, None)
        for slot in HOTBAR:
            if slot not in occupied:
                candidates.append(((0, 0), Choice(slot, None, ticks, drops, slot == held)))
                break  # one empty slot stands for a bare hand; the held one first, below, when it is empty
        if held in HOTBAR and held not in occupied:
            candidates.append(((0, 0), Choice(held, None, ticks, drops, True)))
    if not candidates:
        raise LookupError("no item is left to hold")
    if any(choice.drops for _, choice in candidates):
        candidates = [(key, choice) for key, choice in candidates if choice.drops]
    # Fortune only matters among items that make the block drop at all.
    if enchantment == "fortune":
        highest = max(choice.fortune for _, choice in candidates)
        candidates = [(key, choice) for key, choice in candidates if choice.fortune == highest]
    fastest = min(choice.ticks for _, choice in candidates)
    eligible = [(key, choice) for key, choice in candidates if choice.ticks <= fastest + SLOWER_TICKS]
    return min(eligible, key=lambda pair: (*pair[0], not pair[1].held, pair[1].slot > 9, pair[1].slot))[1]
