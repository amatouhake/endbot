"""Expand and check language-model-written ``chain`` plans.

The module is pure: it reads the world and recipe data it is given, never asks Endbot or the filesystem.
``make`` is understood here but not by ``chain`` itself. The ``everything`` moves are real ``chain`` steps;
the planner only simulates their effect on later steps. The ``recipes`` callback is asked with a bare lowercase
item name and answers in the shape of the runtime's ``recipe`` operation.

Known limits:
- Tag members and fuel are not chosen across the whole plan, and a smelting recipe that makes several items per input
  is batched with a conservative fuel estimate. Such plans are refused, never accepted incorrectly.
- Inventory space is not modelled. A full inventory can still stop a plan at run time (mining, ``take`` or a
  ``collect`` before the next batch), and ``chain`` then names the step.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any

from endbot_core.tool_table import BLOCKS, HARVEST
from endbot_core.tools import SHEARS_ONLY, SHEARS_OR_SILK_TOUCH, SILK_TOUCH_ONLY

MAX_STEPS = 16
MAX_COUNT = 1000
MAX_INTERVAL = 1200
MAX_JUMP_COUNT = 64
MAX_WAIT_SECONDS = 600
MAX_MAKE_DEPTH = 8
MAX_MAIN_ITEMS = 36 * 64

TYPE_NAME = re.compile(r"^[A-Za-z0-9_:]+$")
NUMERIC_TYPE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|0[xX][0-9a-fA-F]+)")
TIMES = frozenset({"morning", "noon", "evening", "night"})
DIRECTIONS = {"forward": "forward", "back": "back", "left": "left", "right": "right",
              "前": "forward", "後ろ": "back", "左": "left", "右": "right"}
FURNACE_KINDS = frozenset({"furnace", "blast_furnace", "smoker"})
CONTAINER_KINDS = frozenset({"chest", "barrel"})
PLACEABLE = frozenset({"crafting_table", "furnace", "chest", "barrel"})
# Blocks `make` may mine although a recipe also gives them, because they generate in the ground. Any other
# craftable block in sight (a furnace, a chest, planks) was placed by someone: `make` never breaks it.
NATURAL_CRAFTABLE = frozenset({
    "amethyst_block", "andesite", "blue_ice", "bone_block", "coarse_dirt", "diorite", "dripstone_block", "granite",
    "magma", "mossy_cobblestone", "nether_wart_block", "packed_ice", "red_sandstone", "sandstone", "smooth_basalt",
    # Badlands layers; `hardened_clay` is plain terracotta.
    "brown_terracotta", "hardened_clay", "light_gray_terracotta", "orange_terracotta", "red_terracotta",
    "white_terracotta", "yellow_terracotta",
})
NOT_ITEMS = frozenset({"all", "stack", "offhand", "head", "chest", "legs", "feet", "everything"})

# The first-word spellings chain accepts. The planner's output always uses the English one.
ALIASES = {
    "stop": "stop", "止まって": "stop", "止まれ": "stop", "止めて": "stop",
    "come": "come", "来て": "come", "こっち来て": "come",
    "tp": "tp", "teleport": "tp", "テレポートして": "tp", "テレポート": "tp", "ワープして": "tp", "ワープ": "tp",
    "hit": "hit", "殴って": "hit", "攻撃して": "hit",
    "mine": "mine", "掘って": "mine",
    "give": "give", "渡して": "give", "ちょうだい": "give",
    "look": "look", "見て": "look", "こっち見て": "look",
    "jump": "jump", "ジャンプ": "jump", "跳んで": "jump",
    "walk": "walk", "歩いて": "walk",
    "hold": "hold", "持って": "hold",
    "drop": "drop", "捨てて": "drop",
    "eat": "eat", "食べて": "eat",
    "wait": "wait", "待って": "wait",
    "smelt": "smelt", "焼いて": "smelt",
    "collect": "collect", "取り出して": "collect",
    "craft": "craft", "作って": "craft", "クラフト": "craft",
    "put": "put", "入れて": "put", "しまって": "put",
    "take": "take", "取って": "take",
    "place": "place", "置いて": "place", "設置して": "place",
}

FOODS = frozenset({
    "bread", "cooked_beef", "cooked_porkchop", "cooked_chicken", "cooked_mutton", "cooked_rabbit", "cooked_cod",
    "cooked_salmon", "apple", "golden_apple", "enchanted_golden_apple", "carrot", "golden_carrot", "baked_potato",
    "cookie", "melon_slice", "pumpkin_pie", "sweet_berries", "glow_berries", "beetroot", "beetroot_soup",
    "mushroom_stew", "rabbit_stew", "suspicious_stew", "dried_kelp",
})

# Conservative block drops used only when mining is the way to obtain an item. Ores without a number drop one.
DROPS = {
    "stone": ("cobblestone", 1),
    "deepslate": ("cobbled_deepslate", 1),
    "grass_block": ("dirt", 1),
    "coal_ore": ("coal", 1),
    "deepslate_coal_ore": ("coal", 1),
    "iron_ore": ("raw_iron", 1),
    "deepslate_iron_ore": ("raw_iron", 1),
    "copper_ore": ("raw_copper", 1),
    "deepslate_copper_ore": ("raw_copper", 1),
    "gold_ore": ("raw_gold", 1),
    "deepslate_gold_ore": ("raw_gold", 1),
    "diamond_ore": ("diamond", 1),
    "deepslate_diamond_ore": ("diamond", 1),
    "lapis_ore": ("lapis_lazuli", 4),
    "deepslate_lapis_ore": ("lapis_lazuli", 4),
    "redstone_ore": ("redstone", 4),
    "deepslate_redstone_ore": ("redstone", 4),
    "emerald_ore": ("emerald", 1),
    "deepslate_emerald_ore": ("emerald", 1),
    "clay": ("clay_ball", 4),
}

# Common names worth asking recipes() about when a model-written smelt step has to be tied to its output.
# Every guess is verified against real recipe data before it is believed.
SMELT_OUTPUT_GUESSES = {
    "sand": ("glass",),
    "red_sand": ("glass",),
    "cobblestone": ("stone",),
    "cobbled_deepslate": ("deepslate",),
    "stone": ("smooth_stone",),
    "basalt": ("smooth_basalt",),
    "sandstone": ("smooth_sandstone",),
    "red_sandstone": ("smooth_red_sandstone",),
    "quartz_block": ("smooth_quartz",),
    "stone_bricks": ("cracked_stone_bricks",),
    "deepslate_bricks": ("cracked_deepslate_bricks",),
    "deepslate_tiles": ("cracked_deepslate_tiles",),
    "nether_bricks": ("cracked_nether_bricks",),
    "polished_blackstone_bricks": ("cracked_polished_blackstone_bricks",),
    "clay": ("terracotta",),
    "clay_ball": ("brick",),
    "netherrack": ("nether_brick",),
    "wet_sponge": ("sponge",),
    "ancient_debris": ("netherite_scrap",),
    "cactus": ("green_dye",),
    "sea_pickle": ("lime_dye",),
    "chorus_fruit": ("popped_chorus_fruit",),
    "beef": ("cooked_beef",),
    "raw_beef": ("cooked_beef",),
    "porkchop": ("cooked_porkchop",),
    "raw_porkchop": ("cooked_porkchop",),
    "chicken": ("cooked_chicken",),
    "raw_chicken": ("cooked_chicken",),
    "mutton": ("cooked_mutton",),
    "raw_mutton": ("cooked_mutton",),
    "rabbit": ("cooked_rabbit",),
    "raw_rabbit": ("cooked_rabbit",),
    "cod": ("cooked_cod",),
    "raw_cod": ("cooked_cod",),
    "salmon": ("cooked_salmon",),
    "raw_salmon": ("cooked_salmon",),
    "potato": ("baked_potato",),
    "kelp": ("dried_kelp",),
}

FUEL_WOODS = frozenset({
    "acacia", "birch", "cherry", "dark_oak", "jungle", "mangrove", "oak", "pale_oak", "poplar", "spruce",
})
FUEL_ORDER = {"coal": 1, "charcoal": 2, "coal_block": 3, "blaze_rod": 4}
TOOL_COST = {"wooden": 0, "stone": 1, "copper": 2, "iron": 3, "golden": 4, "diamond": 5, "netherite": 6}


@dataclass(frozen=True)
class World:
    inventory: Mapping[str, int]  # item -> count the Bot carries (main inventory)
    visible_blocks: frozenset[str]  # block types the Bot can see nearby (it can mine these)
    reachable: frozenset[str]  # visible stations: tables, furnaces, chests and barrels
    entities: frozenset[str]  # non-player entity types nearby


class PlanProblem(ValueError):
    """One short English sentence naming the step and what is wrong."""


Recipes = Callable[[str], Mapping]


def _canon(name: str) -> str:
    return str(name).lower().removeprefix("minecraft:")


def _qualified(name: str) -> str:
    return name if ":" in name else f"minecraft:{name}"


def _chain_item_name(skill: str, name: str) -> str:
    reserved = name in NOT_ITEMS and (name != "chest" or skill in {"give", "drop", "smelt"})
    return _qualified(name) if reserved else name


def _whole(word: str, low: int, high: int) -> int | None:
    if not NUMERIC_TYPE.fullmatch(word):
        return None
    try:
        value = int(word, 0) if re.fullmatch(r"[+-]?0[xX][0-9a-fA-F]+", word) else float(word)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or int(value) != value:
        return None
    return int(value) if low <= value <= high else None


def _type_name(word: str | None) -> bool:
    return bool(word and len(word) <= 64 and TYPE_NAME.fullmatch(word) and not NUMERIC_TYPE.fullmatch(word))


def _forever(word: str | None) -> bool:
    return (word or "").lower() in {"forever", "ずっと"}


@dataclass(frozen=True)
class _Ingredient:
    count: int
    item: str | None = None
    tag: str | None = None
    items: tuple[str, ...] = ()


@dataclass(frozen=True)
class _CraftRecipe:
    makes: int
    table: bool
    ingredients: tuple[_Ingredient, ...]
    index: int


@dataclass(frozen=True)
class _SmeltRecipe:
    block: str
    input: _Ingredient
    makes: int
    index: int


@dataclass(frozen=True)
class _RecipeData:
    crafting: tuple[_CraftRecipe, ...]
    smelting: tuple[_SmeltRecipe, ...]


@dataclass(frozen=True)
class _CraftChoice:
    makes: int
    table: bool
    index: int


@dataclass(frozen=True)
class _SmeltChoice:
    output: str
    makes: int


@dataclass(frozen=True)
class _Step:
    skill: str
    text: str
    name: str | None = None
    count: int | None = None
    all: bool = False
    entity: str | None = None
    explicit_entity: bool = False
    interval: int | None = None
    direction: str | None = None
    seconds: int | None = None
    time: str | None = None
    forever: bool = False
    condition: str | None = None
    kind: str | None = None
    explicit_count: bool = False
    explicit_kind: bool = False
    craft_choice: _CraftChoice | None = None
    smelt_choice: _SmeltChoice | None = None
    everything: bool = False

    def canonical(self) -> str:
        if self.everything:
            parts = [self.skill, "everything"]
            if self.skill == "put" and self.explicit_kind:
                parts.extend(("into", self.kind or "chest"))
            return " ".join(parts)
        parts = [self.skill]
        if self.skill in {"stop", "come", "tp", "look", "eat"}:
            return self.skill
        if self.skill == "hit":
            if self.explicit_entity:
                parts.append(self.entity or "nearest")
            if self.forever:
                parts.append("forever")
            elif self.count is not None:
                parts.append(str(self.count))
                if self.interval is not None:
                    parts.append(str(self.interval))
            return " ".join(parts)
        if self.skill == "jump":
            if self.explicit_count:
                parts.append(str(self.count))
            return " ".join(parts)
        if self.skill == "walk":
            parts.append(self.direction or "forward")
            if self.forever:
                parts.append("forever")
            elif self.explicit_count:
                parts.append(str(self.seconds))
            return " ".join(parts)
        if self.skill == "wait":
            parts.append(str(self.seconds) if self.seconds is not None else str(self.time))
            return " ".join(parts)
        if self.skill == "collect":
            if self.explicit_kind:
                parts.extend(("from", self.kind or "furnace"))
            return " ".join(parts)
        if self.skill in {"hold", "place"}:
            parts.append(self.name or "")
            return " ".join(parts)
        if self.skill in {"mine", "give", "drop", "craft", "smelt", "put", "take"}:
            parts.append(_chain_item_name(self.skill, self.name or ""))
        if self.skill == "mine":
            if self.condition is not None:
                parts.extend(("until", self.condition))
            elif self.count is not None:
                parts.append(str(self.count))
            return " ".join(parts)
        if self.skill in {"give", "drop"}:
            if self.all:
                parts.append("all")
            elif self.explicit_count:
                parts.append(str(self.count))
            return " ".join(parts)
        if self.skill == "craft":
            if self.explicit_count:
                parts.append(str(self.count))
            return " ".join(parts)
        if self.skill == "smelt":
            if self.explicit_count:
                parts.append(str(self.count))
            if self.explicit_kind:
                parts.extend(("in", self.kind or "furnace"))
            return " ".join(parts)
        if self.skill in {"put", "take"}:
            parts.append("all" if self.all else str(self.count))
            preposition = "into" if self.skill == "put" else "from"
            if self.explicit_kind:
                parts.extend((preposition, self.kind or "chest"))
            return " ".join(parts)
        return " ".join(parts)


@dataclass(frozen=True)
class _Hearth:
    input_count: int = 0
    makes: int = 1
    smelt_output: str | None = None
    output: str | None = None
    output_count: int = 0
    progress: int = 0


@dataclass
class _State:
    inventory: dict[str, int]
    reserved: dict[str, int] = field(default_factory=dict)
    hearths: dict[str, _Hearth] = field(default_factory=dict)
    claimed: set[str] = field(default_factory=set)
    upper: dict[str, int] = field(default_factory=dict)
    components: dict[str, frozenset[str]] = field(default_factory=dict)
    component_mass: dict[frozenset[str], int] = field(default_factory=dict)
    consumption: dict[str, int] = field(default_factory=dict)
    # Per-item and total upper bounds on what may be in the main inventory. They are used only
    # to tell whether an everything move certainly has nothing; planner choices still use upper.
    everything_upper: dict[str, int] = field(default_factory=dict)
    upper_total: int = 0
    placed: dict[str, int] = field(default_factory=dict)  # stations the plan has put down and not mined again
    # The most each item can be in the containers of a kind, for kinds of which the plan placed every one.
    stored: dict[str, dict[str, int]] = field(default_factory=dict)

    def copy(self) -> _State:
        return _State(
            inventory=dict(self.inventory), reserved=dict(self.reserved), hearths=dict(self.hearths),
            claimed=set(self.claimed), upper=dict(self.upper),
            components=dict(self.components), component_mass=dict(self.component_mass),
            consumption=dict(self.consumption), everything_upper=dict(self.everything_upper),
            upper_total=self.upper_total, placed=dict(self.placed),
            stored={kind: dict(items) for kind, items in self.stored.items()},
        )

    def available(self, item: str) -> int:
        return max(0, self.inventory.get(item, 0) - self.reserved.get(item, 0))


@dataclass
class _Outcome:
    steps: list[_Step]
    state: _State
    way: int
    preference: int = 0


class _NoWay(Exception):
    def __init__(self, item: str, reason: str | None = None):
        super().__init__(reason or f"no way to get {item}")
        self.item = item
        self.reason = reason or f"no way to get {item}"


class _SimulationProblem(Exception):
    pass


def _problem(index: int, text: str, reason: str) -> PlanProblem:
    return PlanProblem(f'step {index} "{text}": {reason}')


def _parse_problem(index: int, text: str, reason: str) -> PlanProblem:
    return _problem(index, text, reason)


def _split_steps(steps: Sequence[str]) -> list[str]:
    pieces = []
    for text in steps:
        for piece in re.split(r"[;\n]", str(text)):
            piece = piece.strip()
            if piece:
                pieces.append(piece)
    return pieces


def _container_kind(word: str) -> str | None:
    """``chest`` or ``barrel`` after ``into``/``from``, with or without its namespace."""
    kind = word.lower().removeprefix("minecraft:")
    return kind if kind in CONTAINER_KINDS else None


def _parse_step(text: str, index: int) -> _Step:
    words = text.split()
    first = words[0].lower()
    if first == "make":
        if len(words) not in {2, 3} or not _type_name(words[1] if len(words) > 1 else None):
            raise _parse_problem(index, text, "make needs an item type and an optional count")
        count = 1
        if len(words) == 3:
            count = _whole(words[2], 1, MAX_COUNT)
            if count is None:
                raise _parse_problem(index, text, f"make: count must be 1-{MAX_COUNT}")
        return _Step("make", text, name=_canon(words[1]), count=count, explicit_count=len(words) == 3)

    skill = ALIASES.get(first)
    if skill is None:
        raise _parse_problem(index, text, f"unknown skill {words[0]}")
    rest = words[1:]
    if skill in {"stop", "come", "tp", "look", "eat"}:
        if rest:
            raise _parse_problem(index, text, f"{skill} takes nothing")
        return _Step(skill, text)
    if skill == "hit":
        entity, explicit, position = "nearest", False, 0
        if position < len(rest) and not NUMERIC_TYPE.fullmatch(rest[position]) and not _forever(rest[position]):
            entity = rest[position].removeprefix("@")
            if not _type_name(entity):
                raise _parse_problem(index, text, f"hit: invalid entity type {rest[position]}")
            explicit = True
            position += 1
        count, interval, endless = None, None, False
        if position < len(rest) and _forever(rest[position]):
            endless = True
            position += 1
        elif position < len(rest):
            count = _whole(rest[position], 1, MAX_COUNT)
            if count is None:
                raise _parse_problem(index, text, f"hit: count must be 1-{MAX_COUNT}")
            position += 1
        if count is not None and position < len(rest):
            interval = _whole(rest[position], 1, MAX_INTERVAL)
            if interval is None:
                raise _parse_problem(index, text, f"hit: every must be 1-{MAX_INTERVAL} ticks")
            position += 1
        if position != len(rest):
            raise _parse_problem(index, text, "hit [entity] [count [every]|forever]")
        return _Step("hit", text, entity=_canon(entity), explicit_entity=explicit, count=count,
                     interval=interval, forever=endless)
    if skill == "jump":
        count = _whole(rest[0] if rest else "1", 1, MAX_JUMP_COUNT)
        if count is None:
            raise _parse_problem(index, text, f"jump: count must be 1-{MAX_JUMP_COUNT}")
        if len(rest) > 1:
            raise _parse_problem(index, text, "jump [count]")
        return _Step("jump", text, count=count, explicit_count=bool(rest))
    if skill == "walk":
        if not rest:
            raise _parse_problem(index, text, "walk needs a direction")
        direction = DIRECTIONS.get(rest[0].lower())
        if direction is None:
            raise _parse_problem(index, text, "walk: direction must be forward, back, left or right")
        seconds, endless = 1, False
        if len(rest) > 1 and _forever(rest[1]):
            endless = True
        elif len(rest) > 1:
            seconds = _whole(rest[1], 1, MAX_WAIT_SECONDS)
            if seconds is None:
                raise _parse_problem(index, text, f"walk: seconds must be 1-{MAX_WAIT_SECONDS} or forever")
        if len(rest) > 2:
            raise _parse_problem(index, text, "walk <forward|back|left|right> [seconds|forever]")
        return _Step("walk", text, direction=direction, seconds=seconds, forever=endless,
                     explicit_count=len(rest) > 1 and not endless)
    if skill == "hold":
        if len(rest) != 1 or not _type_name(rest[0] if rest else None):
            raise _parse_problem(index, text, "hold <item>")
        return _Step("hold", text, name=_canon(rest[0]))
    if skill == "wait":
        if len(rest) != 1:
            raise _parse_problem(index, text, "wait <seconds|morning|noon|evening|night>")
        word = rest[0].lower()
        seconds = _whole(word, 1, MAX_WAIT_SECONDS)
        if seconds is None and word not in TIMES:
            raise _parse_problem(index, text,
                                 f"wait: seconds must be 1-{MAX_WAIT_SECONDS}, or morning, noon, evening or night")
        return _Step("wait", text, seconds=seconds, time=None if seconds is not None else word)
    if skill == "smelt":
        if not rest or not _type_name(rest[0]):
            raise _parse_problem(index, text, "smelt needs an item type")
        if rest[0].lower() in NOT_ITEMS:
            raise _parse_problem(index, text, f"smelt needs one item type, not {rest[0]}")
        count, kind, explicit_count, explicit_kind = 1, "furnace", False, False
        position = 1
        if position < len(rest) and rest[position].lower() != "in":
            count = _whole(rest[position], 1, 64)
            if count is None:
                raise _parse_problem(index, text, f"smelt: invalid count {rest[position]}")
            explicit_count = True
            position += 1
        if position < len(rest):
            if rest[position].lower() != "in" or position + 1 >= len(rest):
                raise _parse_problem(index, text, "smelt <item> [count] [in furnace|blast_furnace|smoker]")
            kind = rest[position + 1].lower()
            if kind not in FURNACE_KINDS:
                raise _parse_problem(index, text, f"smelt: unknown furnace kind {rest[position + 1]}")
            explicit_kind = True
            position += 2
            if position != len(rest):
                raise _parse_problem(index, text, "smelt <item> [count] [in furnace|blast_furnace|smoker]")
        return _Step("smelt", text, name=_canon(rest[0]), count=count, kind=kind,
                     explicit_count=explicit_count, explicit_kind=explicit_kind)
    if skill == "collect":
        kind, explicit = "furnace", False
        if rest:
            if len(rest) != 2 or rest[0].lower() != "from":
                raise _parse_problem(index, text, "collect [from furnace|blast_furnace|smoker]")
            kind = rest[1].lower()
            if kind not in FURNACE_KINDS:
                raise _parse_problem(index, text, f"collect: unknown furnace kind {rest[1]}")
            explicit = True
        return _Step("collect", text, kind=kind, explicit_kind=explicit)

    if skill == "place":
        if len(rest) != 1 or _canon(rest[0]) not in PLACEABLE:
            raise _parse_problem(index, text, "place <crafting_table|furnace|chest|barrel>")
        return _Step("place", text, name=_canon(rest[0]))

    if skill not in {"mine", "give", "drop", "craft", "put", "take"}:
        raise _parse_problem(index, text, f"unknown skill {words[0]}")
    if rest and rest[0].lower() == "everything":
        if skill in {"give", "drop"}:
            if len(rest) == 1:
                return _Step(skill, text, everything=True)
            raise _parse_problem(index, text, f"{skill} everything")
        if skill == "put":
            if len(rest) == 1:
                return _Step("put", text, kind="chest", everything=True)
            if len(rest) == 3 and rest[1].lower() == "into" and _container_kind(rest[2]):
                return _Step("put", text, kind=_container_kind(rest[2]), explicit_kind=True, everything=True)
            raise _parse_problem(index, text, "put everything [into chest|barrel]")
        raise _parse_problem(index, text, f"{skill} needs one item type, not {rest[0]}")
    if not rest or not _type_name(rest[0]):
        raise _parse_problem(index, text, f"{skill} needs a type")
    keyword = rest[0].lower()
    if keyword in NOT_ITEMS and (keyword != "chest" or skill in {"give", "drop"}):
        raise _parse_problem(index, text, f"{skill} needs one item type, not {rest[0]}")
    name = _canon(rest[0])
    if skill == "mine":
        if len(rest) > 1 and rest[1].lower() == "until":
            if len(rest) != 3 or rest[2].lower() not in {"night", "morning", "full"}:
                raise _parse_problem(index, text, "mine <block> [count|until night|morning|full]")
            return _Step("mine", text, name=name, condition=rest[2].lower())
        count = None
        if len(rest) > 1:
            count = _whole(rest[1], 1, MAX_COUNT)
            if count is None:
                raise _parse_problem(index, text, f"mine: invalid count {rest[1]}")
        if len(rest) > 2:
            raise _parse_problem(index, text, "mine <block> [count|until night|morning|full]")
        return _Step("mine", text, name=name, count=count)
    if skill in {"put", "take"}:
        if len(rest) < 2:
            raise _parse_problem(index, text, f"{skill} <item> <count|all>")
        all_items = rest[1].lower() == "all"
        count = None
        if not all_items:
            count = _whole(rest[1], 1, 3456)
            if count is None:
                raise _parse_problem(index, text, f"{skill}: count must be 1-3456 or all")
        kind, explicit = "chest", False
        preposition = "into" if skill == "put" else "from"
        if len(rest) > 2:
            if len(rest) != 4 or rest[2].lower() != preposition or not _container_kind(rest[3]):
                raise _parse_problem(index, text,
                                     f"{skill} <item> <count|all> [{preposition} chest|barrel]")
            kind, explicit = _container_kind(rest[3]), True
        return _Step(skill, text, name=name, count=count, all=all_items, kind=kind, explicit_kind=explicit)

    all_items = len(rest) > 1 and rest[1].lower() == "all" and skill in {"give", "drop"}
    count = None
    if (len(rest) > 1 and not all_items) or skill == "craft":
        limit = 64 if skill == "craft" else MAX_COUNT if skill == "mine" else 10455
        count = _whole(rest[1] if len(rest) > 1 else "1", 1, limit)
        if count is None:
            if skill == "craft":
                raise _parse_problem(index, text, "craft: count must be 1-64")
            raise _parse_problem(index, text, f"{skill}: invalid count {rest[1] if len(rest) > 1 else ''}")
    if len(rest) > 2:
        usage = "craft <item> [count]" if skill == "craft" else f"{skill} <item> [count|all]"
        raise _parse_problem(index, text, usage)
    return _Step(skill, text, name=name, count=count, all=all_items, explicit_count=len(rest) > 1 and not all_items)


def _render(step: _Step) -> str:
    return step.canonical()


def _drop(block: str) -> tuple[str, int]:
    return DROPS.get(block, (block, 1))


def _mined_drop(block: str, inventory: Mapping[str, int]) -> tuple[str, int] | None:
    qualified = _qualified(block)
    if qualified in SILK_TOUCH_ONLY:
        return None
    if (qualified in SHEARS_ONLY or qualified in SHEARS_OR_SILK_TOUCH) and inventory.get("shears", 0) <= 0:
        return None
    return _drop(block)


def _burnable_wood(name: str) -> bool:
    base = name.removeprefix("stripped_")
    for suffix in ("_log", "_wood"):
        if base.endswith(suffix) and base[:-len(suffix)] in FUEL_WOODS:
            return True
    if name.endswith("_planks"):
        wood = name[:-len("_planks")]
        return wood == "bamboo" or wood in FUEL_WOODS
    return False


def _fuel_info(name: str) -> tuple[Fraction, int] | None:
    if name in {"coal", "charcoal"}:
        return Fraction(8), FUEL_ORDER[name]
    if name == "coal_block":
        return Fraction(80), 3
    if name == "blaze_rod":
        return Fraction(12), 4
    if _burnable_wood(name):
        return Fraction(3, 2), 5 if name.endswith("_planks") else 6
    if name == "stick":
        return Fraction(1, 2), 7
    if name == "bamboo":
        return Fraction(1, 4), 8
    return None


def _smelt_seconds(kind: str) -> int:
    return 10 if kind == "furnace" else 5


def _fuel_pieces(count: int, rate: Fraction) -> int:
    """Whole pieces one fuel type needs when ``count`` inputs are smelted in steps of at most 64."""
    pieces = 0
    left = count
    while left:
        batch = min(64, left)
        pieces += math.ceil(Fraction(batch) / rate)
        left -= batch
    return pieces


def _tool_cost(item: str) -> int:
    first = item.split("_", 1)[0]
    return TOOL_COST.get(first, 99)


def _ingredient(raw: Mapping[str, Any], *, smelting: bool = False) -> _Ingredient | None:
    try:
        count = 1 if smelting else int(raw.get("count", 1))
    except (TypeError, ValueError):
        return None
    if count < 1:
        return None
    if isinstance(raw.get("item"), str):
        return _Ingredient(count, item=_canon(raw["item"]))
    if isinstance(raw.get("tag"), str):
        items = tuple(_canon(item) for item in raw.get("items") or () if isinstance(item, str))
        return _Ingredient(count, tag=_canon(raw["tag"]), items=items)
    return None


def _recipe_data(raw: Mapping[str, Any]) -> _RecipeData:
    crafting = []
    for index, entry in enumerate(raw.get("crafting") or ()):
        if not isinstance(entry, Mapping):
            continue
        try:
            makes = int(entry.get("makes", 1))
        except (TypeError, ValueError):
            continue
        ingredients = tuple(
            parsed for parsed in (_ingredient(cell) for cell in entry.get("ingredients") or ()) if parsed is not None
        )
        if 1 <= makes <= 64 and ingredients:
            crafting.append(_CraftRecipe(makes, bool(entry.get("table")), ingredients, index))
    smelting = []
    for index, entry in enumerate(raw.get("smelting") or ()):
        if not isinstance(entry, Mapping) or not isinstance(entry.get("input"), Mapping):
            continue
        try:
            makes = int(entry.get("makes", 1))
        except (TypeError, ValueError):
            continue
        source = _ingredient(entry["input"], smelting=True)
        block = _canon(entry.get("block", ""))
        if source is not None and 1 <= makes <= 64 and block in FURNACE_KINDS:
            smelting.append(_SmeltRecipe(block, source, makes, index))
    return _RecipeData(tuple(crafting), tuple(smelting))


class _RecipeBook:
    def __init__(self, recipes: Recipes):
        self.recipes = recipes
        self.cache: dict[str, _RecipeData] = {}
        self.reverse: dict[tuple[str, str], list[tuple[str, int]]] = {}

    def __call__(self, item: str) -> _RecipeData:
        item = _canon(item)
        if item not in self.cache:
            raw = self.recipes(item) or {}
            data = _recipe_data(raw)
            self.cache[item] = data
            for recipe in data.smelting:
                inputs = (recipe.input.item,) if recipe.input.item else recipe.input.items
                for source in inputs:
                    if source:
                        self.reverse.setdefault((source, recipe.block), []).append((item, recipe.makes))
        return self.cache[item]


class _Planner:
    def __init__(self, world: World, recipes: Recipes):
        inventory: dict[str, int] = {}
        for item, count in world.inventory.items():
            item = _canon(item)
            inventory[item] = inventory.get(item, 0) + max(0, int(count))
        initial_inventory = {item: count for item, count in inventory.items() if count > 0}
        self.initial = _State(
            initial_inventory, upper=dict(initial_inventory), everything_upper=dict(initial_inventory),
            upper_total=sum(initial_inventory.values()),
        )
        self.visible = frozenset(_canon(block) for block in world.visible_blocks)
        self.reachable = frozenset(_canon(block) for block in world.reachable)
        self.entities = frozenset(_canon(entity.removeprefix("@")) for entity in world.entities)
        self.book = _RecipeBook(recipes)
        self.boost: dict[str, int] = {}

    def expand(self, steps: Sequence[str]) -> list[str]:
        pieces = _split_steps(steps)
        if not pieces:
            raise PlanProblem("the plan has no steps")
        parsed = [_parse_step(text, index) for index, text in enumerate(pieces, 1)]
        for index, step in enumerate(parsed, 1):
            if step.skill == "stop" and len(parsed) != 1:
                raise _problem(index, step.text, "stop must be the only step of a plan")
        plan = _merge_adjacent(self._expand_parsed(parsed))
        self._check_structure(plan)
        if len(plan) > MAX_STEPS:
            raise PlanProblem(f"the expanded plan has {len(plan)} steps, more than the chain limit of {MAX_STEPS}")
        check = self.initial.copy()
        for index, step in enumerate(plan, 1):
            check = self._apply_checked(step, check, index)
        return [_render(step) for step in plan]

    def _expand_parsed(self, parsed: list[_Step]) -> list[_Step]:
        plan: list[_Step] = []
        state = self.initial.copy()
        position = 0
        while position < len(parsed):
            step = parsed[position]
            index = position + 1
            if step.skill != "make":
                step = self._with_craft_choice(step, state)
                plan.append(step)
                state = self._apply_checked(step, state, index)
                position += 1
                continue
            end = position
            while end < len(parsed) and parsed[end].skill == "make":
                end += 1
            expanded, state = self._expand_make_group(parsed[position:end], index, state)
            plan.extend(expanded)
            position = end
        return plan

    def _has(self, state: _State, station: str) -> bool:
        """Whether a station is there to use: in sight, or put down by an earlier step."""
        return station in self.reachable or state.placed.get(station, 0) > 0

    def _expand_make_group(self, group: list[_Step], first_index: int,
                           state: _State) -> tuple[list[_Step], _State]:
        """Expand neighbouring ``make`` steps; when that cannot work, with a table or furnace placed first."""
        try:
            return self._expand_makes(group, first_index, state)
        except PlanProblem as error:
            problem = error
        for stations in (("crafting_table",), ("furnace",), ("crafting_table", "furnace")):
            if any(self._has(state, station) for station in stations):
                continue
            steps: list[_Step] = []
            current = state
            try:
                for station in stations:
                    text = f"place {station}"
                    made, current = self._expand_makes([_Step("make", text, name=station, count=1)],
                                                       first_index, current)
                    place = _Step("place", text, name=station)
                    steps.extend((*made, place))
                    current = self._apply_checked(place, current, first_index)
                made, current = self._expand_makes(group, first_index, current)
            except PlanProblem:
                continue
            return [*steps, *made], current
        raise problem

    def _expand_makes(self, group: list[_Step], first_index: int,
                      state: _State) -> tuple[list[_Step], _State]:
        best, best_state = self._run_make_group(group, first_index, state, {})
        best_needs = self._consumption_needs(best, state)
        boost = best_needs
        for _round in range(3):
            if not boost:
                break
            try:
                candidate, candidate_state = self._run_make_group(group, first_index, state, boost)
            except PlanProblem:
                break
            candidate_needs = self._consumption_needs(candidate, state)
            best_score = (len(_merge_adjacent(best)), sum(best_needs.values()))
            candidate_score = (len(_merge_adjacent(candidate)), sum(candidate_needs.values()))
            if candidate_score <= best_score:
                best, best_state, best_needs = candidate, candidate_state, candidate_needs
            if candidate_needs == boost:
                break
            boost = candidate_needs
        return best, best_state

    def _run_make_group(self, group: list[_Step], first_index: int, state: _State,
                        boost: dict[str, int]) -> tuple[list[_Step], _State]:
        old_boost = self.boost
        self.boost = boost
        try:
            steps: list[_Step] = []
            current = state.copy()
            for offset, step in enumerate(group):
                index = first_index + offset
                try:
                    outcome = self._obtain(step.name or "", step.count or 1, current, (), 0)
                except _NoWay as error:
                    wanted = step.name or ""
                    if error.item == wanted:
                        reason = error.reason
                    else:
                        reason = f"cannot make {wanted}: {error.reason}"
                    raise _problem(index, step.text, reason) from error
                steps.extend(outcome.steps)
                current = outcome.state
            return steps, current
        finally:
            self.boost = old_boost

    def _with_craft_choice(self, step: _Step, state: _State) -> _Step:
        if step.skill != "craft" or step.craft_choice is not None:
            return step
        choice = self._choose_craft(step.name or "", step.count or 1, state)
        return replace(step, craft_choice=choice) if choice is not None else step

    def _consumption_needs(self, plan: list[_Step], start: _State) -> dict[str, int]:
        needs: dict[str, int] = {}
        state = start
        for step in plan:
            before = state.consumption
            state = self._apply(step, state)
            for item, count in state.consumption.items():
                used = count - before.get(item, 0)
                if used > 0:
                    needs[item] = needs.get(item, 0) + used
        return needs

    def _check_structure(self, plan: list[_Step]) -> None:
        for position, step in enumerate(plan, 1):
            if step.skill == "stop" and len(plan) != 1:
                raise _problem(position, step.text, "stop must be the only step of a plan")
            endless_hit = step.skill == "hit" and step.count is None
            endless_walk = step.skill == "walk" and step.forever
            if (endless_hit or endless_walk) and position < len(plan):
                if endless_hit:
                    raise _problem(position, step.text, "hit without a count never ends, so it must be the last step")
                raise _problem(position, step.text, "walk forever never ends, so it must be the last step")

    def _apply_checked(self, step: _Step, state: _State, index: int) -> _State:
        try:
            return self._apply(step, state)
        except _SimulationProblem as error:
            raise _problem(index, step.text, str(error)) from error

    def _add(self, state: _State, item: str, count: int, upper_count: int | None = None) -> None:
        if count <= 0:
            return
        state.inventory[item] = state.inventory.get(item, 0) + count
        state.upper[item] = state.upper.get(item, 0) + count
        possible = count if upper_count is None else max(count, upper_count)
        state.everything_upper[item] = state.everything_upper.get(item, 0) + possible
        state.upper_total += possible
        key = state.components.get(item)
        if key is not None:
            state.component_mass[key] = state.component_mass.get(key, 0) + count

    def _consume(self, state: _State, item: str, count: int) -> None:
        if state.inventory.get(item, 0) < count:
            raise _SimulationProblem(f"the Bot would have {state.inventory.get(item, 0)} {item} at that point")
        state.upper_total = max(0, state.upper_total - count)
        state.consumption[item] = state.consumption.get(item, 0) + count
        left = state.inventory[item] - count
        if left:
            state.inventory[item] = left
        else:
            state.inventory.pop(item, None)
        upper_left = max(0, state.upper.get(item, 0) - count)
        if upper_left:
            state.upper[item] = upper_left
        else:
            state.upper.pop(item, None)
        possible_left = max(0, state.everything_upper.get(item, 0) - count)
        if possible_left:
            state.everything_upper[item] = possible_left
        else:
            state.everything_upper.pop(item, None)
        key = state.components.get(item)
        if key is not None:
            state.component_mass[key] = max(0, state.component_mass.get(key, 0) - count)

    def _release_reserved(self, state: _State, item: str, count: int) -> None:
        if item in state.reserved:
            remaining = state.reserved[item] - count
            if remaining > 0:
                state.reserved[item] = remaining
            else:
                state.reserved.pop(item, None)

    def _unreserved_upper(self, state: _State, item: str) -> int:
        return max(0, state.upper.get(item, 0) - state.reserved.get(item, 0))

    def _reserve(self, state: _State, item: str, count: int) -> None:
        if self._unreserved_upper(state, item) < count:
            raise _SimulationProblem(f"the Bot would have {state.available(item)} {item} at that point")
        state.reserved[item] = state.reserved.get(item, 0) + count

    def _guaranteed_available(self, state: _State, items: Sequence[str]) -> int:
        reserved = sum(state.reserved.get(item, 0) for item in set(items))
        return max(0, self._guaranteed_items(state, items) - reserved)

    def _allocate_tag(self, state: _State, items: Sequence[str], count: int) -> tuple[tuple[str, int], ...] | None:
        allocation = []
        remaining = count
        candidates = sorted(
            enumerate(items), key=lambda pair: (-self._unreserved_upper(state, pair[1]), pair[0])
        )
        for _position, item in candidates:
            use = min(self._unreserved_upper(state, item), remaining)
            if use:
                allocation.append((item, use))
                remaining -= use
            if remaining == 0:
                return tuple(allocation)
        return None

    def _guaranteed_items(self, state: _State, items: Sequence[str]) -> int:
        names = set(items)
        total = 0
        covered = set()
        for key in set(state.components.values()):
            intersection = key & names
            if not intersection:
                continue
            lower = sum(state.inventory.get(item, 0) for item in intersection)
            outside = key - names
            outside_upper = sum(state.upper.get(item, 0) for item in outside)
            total += max(lower, state.component_mass.get(key, 0) - outside_upper)
            covered.update(intersection)
        for item in names - covered:
            total += state.inventory.get(item, 0)
        return total

    def _join_components(self, state: _State, items: Sequence[str], consumed: int) -> None:
        keys = {key for item in items if (key := state.components.get(item)) is not None}
        union = set(items)
        for key in keys:
            union.update(key)
        mass = 0
        covered = set()
        for key in keys:
            mass += state.component_mass.pop(key, 0)
            covered.update(key)
        for item in union - covered:
            mass += state.inventory.get(item, 0)
        joined = frozenset(union)
        for item in union:
            state.components[item] = joined
        mass = max(0, mass - consumed)
        state.component_mass[joined] = mass

    def _consume_ambiguous(self, state: _State, items: Sequence[str], count: int) -> None:
        possible = tuple(dict.fromkeys(item for item in items if state.upper.get(item, 0) > 0))
        if not possible or self._guaranteed_items(state, possible) < count:
            raise _SimulationProblem("the Bot does not have enough interchangeable ingredients")
        state.upper_total = max(0, state.upper_total - count)
        self._join_components(state, possible, count)
        target = min(possible, key=lambda item: (-state.inventory.get(item, 0), -state.upper.get(item, 0), item))
        state.consumption[target] = state.consumption.get(target, 0) + count
        for item in possible:
            held = state.inventory.get(item, 0)
            if not held:
                continue
            left = max(0, held - count)
            if left:
                state.inventory[item] = left
            else:
                state.inventory.pop(item, None)

    def _move_all(self, state: _State, item: str) -> None:
        moved = state.inventory.get(item, 0)
        key = state.components.get(item)
        if key is None:
            self._consume(state, item, moved)
        else:
            state.upper_total = max(0, state.upper_total - moved)
            state.consumption[item] = state.consumption.get(item, 0) + moved
            possible = state.upper.get(item, 0)
            state.inventory.pop(item, None)
            state.upper.pop(item, None)
            state.components.pop(item, None)
            mass = state.component_mass.pop(key, 0)
            remaining = frozenset(key - {item})
            for member in remaining:
                state.components[member] = remaining
            if remaining:
                state.component_mass[remaining] = max(0, mass - min(possible, mass))
        # An all move also takes any uncertain amount of that type. The remaining per-item
        # upper bounds can lower the total bound further than the guaranteed count did.
        state.everything_upper.pop(item, None)
        state.upper_total = min(state.upper_total, sum(state.everything_upper.values()))

    def _empty_main_inventory(self, state: _State) -> None:
        """The effect of an ``everything`` move; furnace and container contents are outside the main inventory."""
        state.inventory.clear()
        state.reserved.clear()
        state.upper.clear()
        state.everything_upper.clear()
        state.components.clear()
        state.component_mass.clear()
        state.upper_total = 0

    def _advance_hearth(self, hearth: _Hearth, seconds: int, kind: str) -> _Hearth:
        input_count = hearth.input_count
        makes, smelt_output = hearth.makes, hearth.smelt_output
        output, output_count, progress = hearth.output, hearth.output_count, hearth.progress
        per_item = _smelt_seconds(kind)
        while seconds and input_count:
            if output is not None and output != smelt_output:
                break
            if output_count + makes > 64:
                break
            needed = per_item - progress
            if seconds < needed:
                progress += seconds
                seconds = 0
                break
            seconds -= needed
            input_count -= 1
            output = smelt_output
            output_count += makes
            progress = 0
            if input_count == 0:
                makes, smelt_output = 1, None
        return replace(
            hearth, input_count=input_count, makes=makes, smelt_output=smelt_output,
            output=output, output_count=output_count, progress=progress,
        )

    def _apply(self, step: _Step, before: _State) -> _State:
        state = before.copy()
        skill = step.skill
        if skill in {"stop", "come", "tp", "look", "jump"}:
            return state
        if skill == "walk":
            return state
        if skill == "wait":
            if step.seconds is not None:
                for kind, hearth in list(state.hearths.items()):
                    state.hearths[kind] = self._advance_hearth(hearth, step.seconds, kind)
            return state
        if skill == "hit":
            entity = step.entity or "nearest"
            if entity != "nearest" and entity not in self.entities:
                raise _SimulationProblem(f"no {entity} is nearby")
            if entity == "nearest" and not self.entities:
                raise _SimulationProblem("no entity is nearby")
            return state
        if skill == "hold":
            if state.inventory.get(step.name or "", 0) <= 0:
                raise _SimulationProblem(f"the Bot would have 0 {step.name} at that point")
            return state
        if skill == "place":
            self._consume(state, step.name or "", 1)
            state.placed[step.name or ""] = state.placed.get(step.name or "", 0) + 1
            return state
        if skill == "eat":
            foods = tuple(item for item in sorted(state.upper) if item in FOODS and state.upper[item] > 0)
            if not foods or self._guaranteed_items(state, foods) < 1:
                raise _SimulationProblem("the Bot has no food to eat")
            self._consume_ambiguous(state, foods, 1)
            return state
        if skill == "mine":
            return self._apply_mine(step, state)
        if skill == "craft":
            return self._apply_craft(step, state)
        if skill == "smelt":
            return self._apply_smelt(step, state)
        if skill == "collect":
            return self._apply_collect(step, state)
        if skill in {"give", "drop", "put"}:
            if step.everything:
                if state.upper_total <= 0:
                    raise _SimulationProblem(f"the Bot has nothing to {skill}")
                if skill == "put" and not self._has(state, step.kind or "chest"):
                    raise _SimulationProblem(f"no {step.kind or 'chest'} is visible nearby")
                if skill == "put":
                    for item, possible in state.everything_upper.items():
                        self._store(state, step.kind or "chest", item, possible)
                self._empty_main_inventory(state)
                return state
            item = step.name or ""
            count = state.inventory.get(item, 0) if step.all else step.count or 1
            if count <= 0 or state.inventory.get(item, 0) < count:
                raise _SimulationProblem(f"the Bot would have {state.inventory.get(item, 0)} {item} at that point")
            if skill == "put" and not self._has(state, step.kind or "chest"):
                raise _SimulationProblem(f"no {step.kind or 'chest'} is visible nearby")
            if skill == "put":
                possible = state.everything_upper.get(item, 0) if step.all else count
                self._store(state, step.kind or "chest", item, possible)
            if step.all:
                self._move_all(state, item)
            else:
                self._consume(state, item, count)
            return state
        if skill == "take":
            if not self._has(state, step.kind or "chest"):
                raise _SimulationProblem(f"no {step.kind or 'chest'} is visible nearby")
            count = 1 if step.all else step.count or 1
            possible = MAX_MAIN_ITEMS
            if (step.kind or "chest") not in self.reachable:
                inside = state.stored.get(step.kind or "chest", {})
                possible = inside.get(step.name or "", 0)
                if possible < count:
                    raise _SimulationProblem(
                        f"the placed {step.kind or 'chest'} would hold {possible} {step.name} at that point")
                inside[step.name or ""] = possible - count
            self._add(state, step.name or "", count, upper_count=possible if step.all else count)
            return state
        raise _SimulationProblem(f"unknown skill {skill}")

    def _store(self, state: _State, kind: str, item: str, possible: int) -> None:
        """Note what went into a container the plan placed; what is in one that was there is not known."""
        if kind not in self.reachable:
            inside = state.stored.setdefault(kind, {})
            inside[item] = inside.get(item, 0) + possible

    def _apply_mine(self, step: _Step, state: _State) -> _State:
        block = step.name or ""
        placed = 0 if block in self.visible else state.placed.get(block, 0)
        if block not in self.visible and not placed:
            raise _SimulationProblem(f"{block} is not visible nearby")
        if placed and (step.count or 1) > placed:
            raise _SimulationProblem(f"only {placed} {block} would be there at that point")
        if placed and step.condition:
            # `until night` at night mines nothing, so whether the block comes back is not known.
            raise _SimulationProblem(f"mining a placed {block} needs a count, not a condition")
        if placed and block in state.hearths:
            # A burning furnace is another block (lit_furnace), and it burns on after the last item.
            raise _SimulationProblem(f"the placed {block} may still be burning at that point")
        entry = BLOCKS.get(_qualified(block))
        if entry is not None and entry[2] is not None:
            tools = HARVEST[entry[2]]
            if not any(state.inventory.get(_canon(tool), 0) > 0 for tool in tools):
                raise _SimulationProblem(f"mining {block} needs one of its harvest tools")
        count = step.count or 1
        drop = _mined_drop(block, state.inventory)
        if drop is not None:
            item, each = drop
            gained = count * each
            self._add(state, item, gained, upper_count=MAX_MAIN_ITEMS if step.condition else gained)
        if placed:
            state.placed[block] = placed - count
            # Which of several was mined is not known, so neither is what the ones left hold.
            state.stored.pop(block, None)
        return state

    def _apply_craft(self, step: _Step, state: _State) -> _State:
        item = step.name or ""
        count = step.count or 1
        choice = step.craft_choice or self._choose_craft(item, count, state)
        if choice is None:
            data = self.book(item)
            if not data.crafting:
                raise _SimulationProblem(f"no crafting recipe makes {item}")
            if all(recipe.table for recipe in data.crafting) and not self._has(state, "crafting_table"):
                raise _SimulationProblem(f"{item} needs a crafting table")
            raise _SimulationProblem(f"the Bot does not have the ingredients for {item}")
        if choice.table and not self._has(state, "crafting_table"):
            raise _SimulationProblem(f"{item} needs a crafting table")
        batches = math.ceil(count / choice.makes)
        recipes = self.book(item).crafting
        if not 0 <= choice.index < len(recipes):
            raise _SimulationProblem(f"no crafting recipe makes {item}")
        recipe = recipes[choice.index]
        for ingredient in recipe.ingredients:
            needed = ingredient.count * batches
            if ingredient.item:
                held = state.inventory.get(ingredient.item, 0)
                if held < needed:
                    raise _SimulationProblem(f"the Bot would have {held} {ingredient.item} at that point")
                self._consume(state, ingredient.item, needed)
                continue
            if self._guaranteed_items(state, ingredient.items) < needed:
                raise _SimulationProblem(f"the Bot does not have the ingredients for {item}")
            self._consume_ambiguous(state, ingredient.items, needed)
        self._add(state, item, batches * choice.makes)
        return state

    def _apply_smelt(self, step: _Step, state: _State) -> _State:
        kind = step.kind or "furnace"
        if not self._has(state, kind):
            raise _SimulationProblem(f"no {kind} is visible nearby")
        source = step.name or ""
        count = step.count or 1
        choice = step.smelt_choice or self._smelt_output(source, kind)
        if choice is None:
            raise _SimulationProblem(f"{source} is not a smelting input for a {kind}")
        if state.inventory.get(source, 0) < count:
            raise _SimulationProblem(f"the Bot would have {state.inventory.get(source, 0)} {source} at that point")
        hearth = state.hearths.get(kind, _Hearth())
        if hearth.input_count:
            raise _SimulationProblem(f"wait for the {kind} input to finish and collect first")
        self._consume(state, source, count)
        fuel, pieces = self._choose_fuel(state, count, source)
        if fuel is None:
            raise _SimulationProblem(f"the Bot has no fuel for {count} {source}")
        self._consume(state, fuel, pieces)
        hearth = replace(
            hearth, input_count=count, makes=choice.makes,
            smelt_output=choice.output, progress=0,
        )
        state.hearths[kind] = hearth
        return state

    def _apply_collect(self, step: _Step, state: _State) -> _State:
        kind = step.kind or "furnace"
        if not self._has(state, kind):
            raise _SimulationProblem(f"no {kind} is visible nearby")
        hearth = state.hearths.get(kind, _Hearth())
        if hearth.output_count <= 0 or hearth.output is None:
            raise _SimulationProblem(f"nothing in the {kind} is finished yet")
        self._add(state, hearth.output, hearth.output_count)
        state.hearths[kind] = replace(hearth, output=None, output_count=0)
        return state

    def _choose_craft(self, item: str, count: int, state: _State) -> _CraftChoice | None:
        for recipe in self.book(item).crafting:
            if recipe.table and not self._has(state, "crafting_table"):
                continue
            batches = math.ceil(count / recipe.makes)
            if self._can_use_recipe(recipe, batches, state):
                return _CraftChoice(recipe.makes, recipe.table, recipe.index)
        return None

    def _can_use_recipe(self, recipe: _CraftRecipe, batches: int, state: _State) -> bool:
        for ingredient in recipe.ingredients:
            needed = ingredient.count * batches
            if ingredient.item:
                if state.inventory.get(ingredient.item, 0) < needed:
                    return False
            elif self._guaranteed_items(state, ingredient.items) < needed:
                return False
        return True

    def _choose_fuel(self, state: _State, count: int, source: str) -> tuple[str | None, int]:
        best: tuple[int, str, int] | None = None
        for item, held in sorted(state.inventory.items()):
            if item == source or held <= 0:
                continue
            info = _fuel_info(item)
            if info is None:
                continue
            rate, rank = info
            pieces = _fuel_pieces(count, rate)
            if held >= pieces and (best is None or rank < best[0]):
                best = (rank, item, pieces)
        if best is None:
            return None, 0
        return best[1], best[2]

    def _smelt_output(self, source: str, kind: str) -> _SmeltChoice | None:
        found = self._reverse_smelt(source, kind)
        if found is not None:
            return found
        for output in self._smelt_guesses(source):
            self.book(output)
            found = self._reverse_smelt(source, kind)
            if found is not None:
                return found
        return None

    def _reverse_smelt(self, source: str, kind: str) -> _SmeltChoice | None:
        matches = self.book.reverse.get((source, kind))
        if matches:
            output, makes = matches[0]
            return _SmeltChoice(output, makes)
        return None

    def _smelt_guesses(self, source: str) -> tuple[str, ...]:
        guesses = list(SMELT_OUTPUT_GUESSES.get(source, ()))
        if source.startswith("raw_"):
            base = source[4:]
            guesses.extend((f"cooked_{base}", f"{base}_ingot"))
        if source.endswith("_ore"):
            base = source[:-4]
            guesses.extend((f"{base}_ingot", base))
        if source.endswith(("_log", "_wood")) or "_log_" in source:
            guesses.append("charcoal")
        guesses.append(f"cooked_{source}")
        return tuple(dict.fromkeys(guesses))

    def _obtain(self, item: str, count: int, state: _State, path: tuple[str, ...], depth: int) -> _Outcome:
        item = _canon(item)
        if item not in state.claimed:
            state = state.copy()
            state.claimed.add(item)
            count = max(count, self.boost.get(item, 0))
        if state.available(item) >= count:
            return _Outcome([], state, 0)
        if depth > MAX_MAKE_DEPTH:
            raise _NoWay(item, f"the recipe chain for {item} is too deep")
        if item in path:
            raise _NoWay(item, f"{item} depends on itself")
        missing = count - state.available(item)
        candidates: list[tuple[tuple[int, int, int, int], _Outcome]] = []
        failures: list[_NoWay] = []
        data = self.book(item)
        for recipe in data.crafting:
            if recipe.table and not self._has(state, "crafting_table"):
                continue
            try:
                outcome = self._plan_craft(item, recipe, missing, state, (*path, item), depth)
            except (_NoWay, _SimulationProblem) as error:
                if isinstance(error, _NoWay):
                    failures.append(error)
            else:
                key = (len(outcome.steps), 0, outcome.preference, recipe.index)
                candidates.append((key, outcome))
        for recipe in data.smelting:
            if not self._has(state, recipe.block):
                continue
            try:
                outcome = self._plan_smelt(item, recipe, missing, state, (*path, item), depth)
            except (_NoWay, _SimulationProblem) as error:
                if isinstance(error, _NoWay):
                    failures.append(error)
            else:
                key = (len(outcome.steps), 1, outcome.preference, recipe.index)
                candidates.append((key, outcome))
        try:
            outcome = self._plan_mine(item, missing, state, (*path, item), depth,
                                      made=bool(data.crafting or data.smelting))
        except (_NoWay, _SimulationProblem) as error:
            if isinstance(error, _NoWay):
                failures.append(error)
        else:
            if outcome is not None:
                key = (len(outcome.steps), 2, 0, outcome.preference)
                candidates.append((key, outcome))
        if candidates:
            return min(candidates, key=lambda entry: entry[0])[1]
        if data.crafting and all(recipe.table for recipe in data.crafting) and not self._has(state, "crafting_table"):
            raise _NoWay(item, f"{item} needs a crafting table")
        smelt_blocks = sorted({recipe.block for recipe in data.smelting})
        if smelt_blocks and not any(self._has(state, block) for block in smelt_blocks):
            raise _NoWay(item, f"{item} needs a visible {' or '.join(smelt_blocks)}")
        if failures:
            raise failures[0]
        raise _NoWay(item)

    def _plan_craft(self, item: str, recipe: _CraftRecipe, missing: int, state: _State,
                    path: tuple[str, ...], depth: int) -> _Outcome:
        batches = math.ceil(missing / recipe.makes)
        branch = state
        steps: list[_Step] = []
        requirements = []
        preference = 1 if recipe.table else 0
        for ingredient in recipe.ingredients:
            needed = ingredient.count * batches
            allocation, outcome = self._plan_craft_ingredient(ingredient, needed, branch, path, depth + 1)
            branch = outcome.state.copy()
            for chosen, part in allocation:
                self._reserve(branch, chosen, part)
            requirements.append((ingredient.count, allocation))
            steps.extend(outcome.steps)
        for _repair_round in range(4):
            repaired = False
            for ingredient in recipe.ingredients:
                needed = ingredient.count * batches
                if ingredient.item:
                    deficit = needed - branch.inventory.get(ingredient.item, 0)
                    if deficit <= 0:
                        continue
                    target = deficit + branch.available(ingredient.item)
                    outcome = self._obtain(ingredient.item, target, branch, path, depth + 1)
                else:
                    deficit = needed - self._guaranteed_items(branch, ingredient.items)
                    if deficit <= 0:
                        continue
                    _chosen, outcome = self._plan_ingredient(
                        ingredient, deficit, branch, path, depth + 1, additional=True
                    )
                branch = outcome.state
                steps.extend(outcome.steps)
                repaired = True
            if not repaired:
                break
        ledgers = []
        for _per_craft, allocation in requirements:
            ledger: dict[str, int] = {}
            for chosen, part in allocation:
                ledger[chosen] = ledger.get(chosen, 0) + part
            ledgers.append(ledger)
        left = batches
        per_step = max(1, 64 // recipe.makes)
        while left:
            use = min(left, per_step)
            made = use * recipe.makes
            step_assignments = []
            for ledger, (per_craft, _allocation) in zip(ledgers, requirements, strict=True):
                units = per_craft * use
                for chosen in tuple(ledger):
                    take = min(ledger[chosen], units)
                    if take:
                        step_assignments.append((chosen, take))
                        ledger[chosen] -= take
                        units -= take
                        if ledger[chosen] == 0:
                            ledger.pop(chosen)
                    if units == 0:
                        break
                if units:
                    raise _SimulationProblem("the craft reservation was too small")
            choice = _CraftChoice(recipe.makes, recipe.table, recipe.index)
            text = f"craft {item} {made}"
            step = _Step("craft", text, name=item, count=made, explicit_count=True, craft_choice=choice)
            steps.append(step)
            branch = self._apply(step, branch)
            for chosen, take in step_assignments:
                self._release_reserved(branch, chosen, take)
            left -= use
        return _Outcome(steps, branch, 0, preference)

    def _plan_craft_ingredient(self, ingredient: _Ingredient, needed: int, state: _State,
                               path: tuple[str, ...], depth: int) -> tuple[tuple[tuple[str, int], ...], _Outcome]:
        if ingredient.item:
            chosen, outcome = self._plan_ingredient(ingredient, needed, state, path, depth)
            return ((chosen, needed),), outcome
        available = self._guaranteed_available(state, ingredient.items)
        if available >= needed:
            allocation = self._allocate_tag(state, ingredient.items, needed)
            if allocation is not None:
                return allocation, _Outcome([], state, 0)
        deficit = needed - available
        chosen, outcome = self._plan_ingredient(ingredient, deficit, state, path, depth, additional=True)
        allocation = self._allocate_tag(outcome.state, ingredient.items, needed)
        if allocation is None:
            allocation = ((chosen, needed),)
        return allocation, outcome

    def _plan_ingredient(self, ingredient: _Ingredient, needed: int, state: _State,
                         path: tuple[str, ...], depth: int, additional: bool = False) -> tuple[str, _Outcome]:
        if ingredient.item:
            count = needed + state.available(ingredient.item) if additional else needed
            return ingredient.item, self._obtain(ingredient.item, count, state, path, depth)
        if not ingredient.items:
            raise _NoWay(ingredient.tag or "ingredient", f"no known item satisfies {ingredient.tag}")
        choices = []
        failures = []
        for index, item in enumerate(ingredient.items):
            held = state.available(item)
            try:
                count = needed + state.available(item) if additional else needed
                outcome = self._obtain(item, count, state, path, depth)
            except _NoWay as error:
                failures.append(error)
                continue
            category = 0 if held else 1 if self._locally_supported(item, state) else 2
            choices.append(((category, len(outcome.steps), -held, index), item, outcome))
        if choices:
            _key, item, outcome = min(choices, key=lambda entry: entry[0])
            return item, outcome
        if failures:
            raise failures[0]
        raise _NoWay(ingredient.tag or "ingredient", f"no way to satisfy {ingredient.tag}")

    def _visible_drop(self, item: str, state: _State) -> bool:
        for block in self.visible:
            drop = _mined_drop(block, state.inventory)
            if drop is not None and drop[0] == item:
                return True
        return False

    def _locally_supported(self, item: str, state: _State) -> bool:
        if state.available(item) > 0 or self._visible_drop(item, state):
            return True
        for recipe in self.book(item).crafting:
            if recipe.table and not self._has(state, "crafting_table"):
                continue
            if all(self._ingredient_supported(ingredient, state) for ingredient in recipe.ingredients):
                return True
        return False

    def _ingredient_supported(self, ingredient: _Ingredient, state: _State) -> bool:
        names = (ingredient.item,) if ingredient.item else ingredient.items
        return any(
            name and (state.available(name) > 0 or self._visible_drop(name, state))
            for name in names
        )

    def _run_waits(self, seconds: int, branch: _State, steps: list[_Step]) -> _State:
        while seconds:
            part = min(MAX_WAIT_SECONDS, seconds)
            step = _Step("wait", f"wait {part}", seconds=part)
            steps.append(step)
            branch = self._apply(step, branch)
            seconds -= part
        return branch

    def _empty_hearth(self, kind: str, branch: _State, steps: list[_Step]) -> _State:
        per_item = _smelt_seconds(kind)
        while True:
            hearth = branch.hearths.get(kind, _Hearth())
            if hearth.output_count:
                step = _Step("collect", f"collect from {kind}", kind=kind, explicit_kind=True)
                steps.append(step)
                branch = self._apply(step, branch)
                continue
            if not hearth.input_count:
                return branch
            remaining = hearth.input_count * per_item - hearth.progress
            branch = self._run_waits(remaining, branch, steps)

    def _plan_smelt(self, item: str, recipe: _SmeltRecipe, missing: int, state: _State,
                    path: tuple[str, ...], depth: int) -> _Outcome:
        inputs = math.ceil(missing / recipe.makes)
        chosen, outcome = self._plan_ingredient(recipe.input, inputs, state, path, depth + 1)
        branch = outcome.state.copy()
        self._reserve(branch, chosen, inputs)
        steps = list(outcome.steps)
        fuel_outcome = self._plan_fuel(chosen, inputs, branch, path, depth + 1)
        branch = fuel_outcome.state
        steps.extend(fuel_outcome.steps)
        branch = self._empty_hearth(recipe.block, branch, steps)
        produced_before = branch.inventory.get(item, 0)
        choice = _SmeltChoice(item, recipe.makes)
        left = inputs
        batch_size = 64 // recipe.makes
        while left:
            count = min(batch_size, left)
            text = f"smelt {chosen} {count} in {recipe.block}"
            step = _Step("smelt", text, name=chosen, count=count, kind=recipe.block,
                         explicit_count=True, explicit_kind=True, smelt_choice=choice)
            steps.append(step)
            branch = self._apply(step, branch)
            self._release_reserved(branch, chosen, count)
            branch = self._run_waits(count * _smelt_seconds(recipe.block), branch, steps)
            text = f"collect from {recipe.block}"
            step = _Step("collect", text, kind=recipe.block, explicit_kind=True)
            steps.append(step)
            branch = self._apply(step, branch)
            left -= count
        if branch.inventory.get(item, 0) < produced_before + missing:
            raise _NoWay(item, f"smelting did not produce {missing} {item}")
        return _Outcome(steps, branch, 1, inputs * _smelt_seconds(recipe.block))

    def _plan_fuel(self, source: str, count: int, state: _State,
                   path: tuple[str, ...], depth: int) -> _Outcome:
        names = self._fuel_candidates(state)
        choices = []
        for index, fuel in enumerate(dict.fromkeys(names)):
            if fuel == source:
                continue
            info = _fuel_info(fuel)
            if info is None:
                continue
            rate, rank = info
            pieces = _fuel_pieces(count, rate)
            try:
                outcome = self._obtain(fuel, pieces, state, path, depth)
            except _NoWay:
                continue
            held = 1 if state.available(fuel) else 0
            choices.append(((-held, len(outcome.steps), rank, index), outcome))
        if choices:
            return min(choices, key=lambda entry: entry[0])[1]
        raise _NoWay("fuel", f"no way to get fuel for {count} {source}")

    def _fuel_candidates(self, state: _State) -> list[str]:
        names = ["coal", "charcoal", "coal_block", "blaze_rod", "stick", "bamboo"]
        for item in state.inventory:
            if _fuel_info(item):
                names.append(item)
        for block in sorted(self.visible):
            if _fuel_info(block):
                names.append(block)
            base = block.removeprefix("stripped_")
            for suffix in ("_log", "_wood"):
                if base.endswith(suffix) and base[:-len(suffix)] in FUEL_WOODS:
                    names.append(f"{base[:-len(suffix)]}_planks")
        return names

    def _plan_mine(self, item: str, missing: int, state: _State,
                   path: tuple[str, ...], depth: int, *, made: bool) -> _Outcome | None:
        choices = []
        failures = []
        for block in sorted(self.visible):
            mined = _mined_drop(block, state.inventory)
            if mined is None:
                continue
            drop, each = mined
            if drop != item or (block == item and made and item not in NATURAL_CRAFTABLE):
                continue
            branch_steps: list[_Step] = []
            branch = state
            entry = BLOCKS.get(_qualified(block))
            if entry is not None and entry[2] is not None:
                tools = HARVEST[entry[2]]
                if not any(branch.inventory.get(_canon(tool), 0) > 0 for tool in tools):
                    tool_choices = []
                    for tool in sorted(tools, key=lambda name: (_tool_cost(_canon(name)), _canon(name))):
                        bare = _canon(tool)
                        try:
                            outcome = self._obtain(bare, 1, branch, path, depth + 1)
                        except _NoWay as error:
                            failures.append(error)
                            continue
                        tool_choices.append(((len(outcome.steps), _tool_cost(bare), bare), outcome))
                    if not tool_choices:
                        continue
                    outcome = min(tool_choices, key=lambda entry_: entry_[0])[1]
                    branch_steps.extend(outcome.steps)
                    branch = outcome.state
            blocks = math.ceil(missing / each)
            text = f"mine {block} {blocks}"
            step = _Step("mine", text, name=block, count=blocks)
            branch_steps.append(step)
            branch = self._apply(step, branch)
            choices.append(((len(branch_steps), block), _Outcome(branch_steps, branch, 2)))
        if choices:
            return min(choices, key=lambda entry: entry[0])[1]
        if failures:
            raise failures[0]
        return None


def _merge_adjacent(plan: list[_Step]) -> list[_Step]:
    merged: list[_Step] = []
    for step in plan:
        if merged:
            combined = _merge_pair(merged[-1], step)
            if combined is not None:
                merged[-1] = combined
                continue
        merged.append(step)
    return merged


def _merge_pair(first: _Step, second: _Step) -> _Step | None:
    if first.skill != second.skill or first.name != second.name:
        return None
    if first.skill == "mine" and first.condition is None and second.condition is None:
        count = (first.count or 1) + (second.count or 1)
        if count <= MAX_COUNT:
            text = f"mine {first.name} {count}"
            return _Step("mine", text, name=first.name, count=count)
        return None
    if first.skill == "wait" and first.seconds is not None and second.seconds is not None:
        seconds = first.seconds + second.seconds
        if seconds <= MAX_WAIT_SECONDS:
            return _Step("wait", f"wait {seconds}", seconds=seconds)
        return None
    if first.skill != "craft":
        return None
    left, right = first.craft_choice, second.craft_choice
    if left is None or right is None:
        return None
    if (left.index, left.makes, left.table) != (right.index, right.makes, right.table):
        return None
    first_count = first.count or 1
    second_count = second.count or 1
    count = first_count + second_count
    if count > 64 or first_count % left.makes or second_count % left.makes:
        return None
    choice = _CraftChoice(left.makes, left.table, left.index)
    text = f"craft {first.name} {count}"
    return _Step("craft", text, name=first.name, count=count, explicit_count=True, craft_choice=choice)


def expand(steps: Sequence[str], world: World, recipes: Recipes) -> list[str]:
    """Expand ``make`` steps and check the whole plan against ``chain``'s grammar and inventory."""
    return _Planner(world, recipes).expand(steps)
