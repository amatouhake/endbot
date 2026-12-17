"""Which item in a Bot's inventory breaks a block best (`hold best`, `destroy ... tool auto`).

A pure choice over the generated table (``tool_table``) and an inventory as the plugin reads it
(``{"slot": "3", "name": ..., "count": ..., "durability": {"remaining", "max"}, "efficiency": n}``).
Holding the choice stays an ordinary hotbar select or inventory swap, as `hold <item>` does.

The break time follows the vanilla rule a player's client predicts with: a tool's speed for the block's
material (plus efficiency squared plus one), divided by the hardness, over 30 ticks when the item makes the block
drop and 100 when it does not; a block whose progress passes one in a tick breaks at once. Haste, mining fatigue,
water and standing in the air are left out: they slow every item alike, so the choice stays the same.

Like Karakuri's thriftyTool, the choice spends the cheapest tool that is fast enough: among the items that make the
block drop (every item, when none does), those no more than one tick slower than the fastest; of them, the one with
the least durability when new (a hand, an empty slot or any item that takes no damage is zero), then the least
durability left. A diamond pickaxe is not worn on stone a stone pickaxe breaks as fast. Ties keep the held slot,
then prefer the hotbar, so a choice moves nothing it does not have to.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from endbot_core.tool_table import BLOCKS, HARVEST, MATERIALS

# A choice may be this many ticks slower than the fastest item and still be taken for being cheaper.
SLOWER_TICKS = 1
HOTBAR = range(1, 10)
INVENTORY = range(1, 37)


@dataclass(frozen=True)
class Choice:
    """The slot to hold (1-9 hotbar, 10-36 inventory) and what holding it gives."""

    slot: int
    item: str | None  # None: an empty hotbar slot, a bare hand
    ticks: int  # predicted break time; 0 breaks at once
    drops: bool  # the block drops something when broken with it
    held: bool  # the slot is already held: nothing to change


def known(block_type: str) -> bool:
    return _block_type(block_type) in BLOCKS


def _block_type(block_type: str) -> str:
    return block_type if ":" in block_type else f"minecraft:{block_type}"


def break_ticks(block_type: str, item: str | None, efficiency: int = 0) -> tuple[int, bool]:
    """(ticks, drops) for breaking ``block_type`` with ``item`` (None: a hand); the block must be in the table."""
    hardness, material, harvest = BLOCKS[_block_type(block_type)]
    drops = harvest is None or item in HARVEST[harvest]
    if hardness == 0:
        return 0, drops
    speed = MATERIALS.get(material, {}).get(item) if material is not None else None
    speed = 1.0 if speed is None else speed + (efficiency * efficiency + 1 if efficiency > 0 else 0)
    progress = speed / hardness / (30 if drops else 100)
    return (0 if progress > 1 else math.ceil(round(1 / progress, 9))), drops


def _slot(entry) -> int | None:
    label = str(entry.get("slot", ""))
    return int(label) if label.isascii() and label.isdecimal() and int(label) in INVENTORY else None


def choose(block_type: str, slots: list[dict], held: int, spare: int | None = None) -> Choice | None:
    """The best slot for ``block_type``, or None when the block is not in the table (keep what is held).

    ``slots`` is the plugin's inventory list; ``held`` the selected hotbar slot (1-9). With ``spare``, a tool with
    that many uses left or fewer is not taken, so it is not broken; an empty hotbar slot is taken in its place, and
    LookupError says there is none.
    """
    block_type = _block_type(block_type)
    if block_type not in BLOCKS:
        return None
    candidates = []  # (sort key, Choice)
    occupied = set()
    for entry in slots:
        slot = _slot(entry)
        if slot is None or int(entry.get("count") or 0) <= 0:
            continue
        occupied.add(slot)
        durability = entry.get("durability") or {}
        maximum, remaining = int(durability.get("max") or 0), int(durability.get("remaining") or 0)
        if maximum and spare is not None and remaining <= spare:
            continue
        efficiency = int(entry.get("efficiency") or 0)
        ticks, drops = break_ticks(block_type, entry["name"], efficiency)
        choice = Choice(slot, entry["name"], ticks, drops, slot == held)
        candidates.append(((maximum, remaining if maximum else 0), choice))
    ticks, drops = break_ticks(block_type, None)
    for slot in HOTBAR:
        if slot not in occupied:
            candidates.append(((0, 0), Choice(slot, None, ticks, drops, slot == held)))
            break  # one empty slot stands for a bare hand; the held one first, below, when it is empty
    if held in HOTBAR and held not in occupied:
        candidates.append(((0, 0), Choice(held, None, ticks, drops, True)))
    if not candidates:
        raise LookupError("every item is a tool spare keeps, and no hotbar slot is empty")
    if any(choice.drops for _, choice in candidates):
        candidates = [(key, choice) for key, choice in candidates if choice.drops]
    fastest = min(choice.ticks for _, choice in candidates)
    eligible = [(key, choice) for key, choice in candidates if choice.ticks <= fastest + SLOWER_TICKS]
    return min(eligible, key=lambda pair: (*pair[0], not pair[1].held, pair[1].slot > 9, pair[1].slot))[1]
