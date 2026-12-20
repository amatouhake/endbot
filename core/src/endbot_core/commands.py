"""Pure command grammar and service for the /bot surface."""

from __future__ import annotations

import logging
import math
import re
import shlex
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from endbot_core import areas, tools
from endbot_core.control import RuntimeControlError, bot_profiles
from endbot_core.goto_reasons import GOTO_REASONS
from endbot_core.i18n import LocalizedError, Text, localize_error, tr
from endbot_core.limits import BotLimits
from endbot_core.link import error_from_wire
from endbot_core.operations import ALIASES, INPUT_CHANNELS, OPERATIONS, RESERVED_BOT_NAMES, Operation
from endbot_core.ownership import (
    VISIBILITIES,
    OwnershipRefused,
    OwnershipStore,
    owner_for_gamertag,
    owner_key,
    ownership_label,
    ownership_text,
)
from endbot_core.principal import as_job, names_caller

LOGGER = logging.getLogger(__name__)


class CommandSyntaxError(LocalizedError):
    pass


class ControllerLimitReached(LocalizedError):
    """A per-controller Bot limit is reached: a conflict, not an authorization failure."""

    code = "conflict"


class BotNotObserved(LocalizedError):
    """The runtime has the Bot online but BDS has no player for it to observe."""

    code = "not_found"


class MissingItems(LocalizedError):
    """The container or the Bot does not have the items asked for."""

    code = "not_found"
    # What a Group's summary counts it as; `not_found` there is a Bot whose profile is gone.
    group_reason = "missing_items"


class LookNotObserved(LocalizedError):
    """BDS did not report the rotation `look` asked for in time (BOT-029)."""

    code = "timeout"


# Outcome codes, coarse by what the user should do next; refined only when a
# caller needs to tell two cases apart. "ok" is the only success code.
OUTCOME_CODES = frozenset({"ok", "unauthorized", "not_found", "invalid_argument", "unavailable", "conflict",
                           "timeout",
                           # Why a block cannot be targeted (BOT-028); `blocked` carries data.obstruction.
                           "not_a_target", "out_of_reach", "blocked", "unbreakable"})
# How long `look` waits for BDS to report the new rotation, and how close it must be (BOT-029). Each poll
# already waits for a server tick through the world link; the sleep keeps a fast adapter from spinning.
LOOK_TIMEOUT_TICKS = 10
LOOK_TOLERANCE = 1.0
LOOK_POLL_SECONDS = 0.025
# Input channels whose continuing work is a job a script can wait for (BOT-016); mining is a job of its own kind.
INPUT_JOBS = tuple(channel for channel in INPUT_CHANNELS if channel not in {"sprint", "sneak", "mine"})
# Inputs that are on or off, with no job: they have no end to wait for, but they still have a starter.
INPUT_FLAGS = tuple(channel for channel in INPUT_CHANNELS if channel in {"sprint", "sneak"})
# What a held flag is recorded with in place of a job id.
FLAG_HELD = 0
# Operations that name no Bot to act on, so ownership never refuses them (BOT-024 4b).
UNOWNED_OPERATIONS = frozenset({"ping", "help", "list"})
# On someone else's shared Bot these stay with its owner and the console (S12); visibility arrived in 4c.
OWNER_OPERATIONS = frozenset({"forget", "rename", "visibility"})
# Runtime and member error codes by outcome. The runtime's own "unauthorized"
# is a rejected plugin token, an installation problem rather than the user's.
ERROR_CODES = {
    "not_found": "not_found", "missing_profile": "not_found", "server_not_found": "not_found",
    "name_conflict": "conflict", "online": "conflict", "offline": "conflict", "not_online": "conflict",
    "identity_changed": "conflict",
    # A container visit that could not start or finish.
    "busy": "conflict", "canceled": "conflict", "invalid_argument": "invalid_argument",
    "blocked": "blocked", "out_of_reach": "out_of_reach", "timeout": "timeout",
    "invalid_name": "invalid_argument", "invalid_request": "invalid_argument", "unknown_method": "invalid_argument",
    "unauthorized": "unavailable", "unavailable": "unavailable", "protocol": "unavailable",
    "runtime_error": "unavailable", "disconnect_failed": "unavailable",
}


def _reach_text(data, lang) -> str:
    """`block`'s reach note (BOT-028): in reach, out of reach, not a target, or what blocks it."""
    if data["reachable"]:
        return tr(lang, "in reach")
    obstruction = data.get("obstruction")
    if data.get("reachCode") == "blocked" and obstruction:
        return tr(lang, "blocked by {block} at {position}", block=obstruction["type"].removeprefix("minecraft:"),
                  position=f"{obstruction['x']} {obstruction['y']} {obstruction['z']}")
    return tr(lang, {"out_of_reach": "out of reach", "not_a_target": "not a target"}.get(
        data.get("reachCode"), "blocked"))


def _mining_target(mining) -> dict | None:
    position = mining.get("blockPosition") or []
    if len(position) != 3:
        return None
    return {"x": position[0], "y": position[1], "z": position[2], "type": mining.get("blockName")}


REPEATS = frozenset({"continuous", "interval"})


def sighted_action(parameters: dict) -> bool:
    """An action whose controller reports the Bot's line of sight (#306 B3), with the start and, while it
    repeats, on every input poll: a repeating attack or interaction on a chosen entity, and every attack without
    a target, a single one too, because it picks its entity in the runtime. A supplied target is clicked by the
    controller itself."""
    target = parameters.get("target")
    if target is None:
        return parameters.get("action") == "attack" and parameters.get("mode") in {"once", *REPEATS}
    return isinstance(target, dict) and not target.get("supplied") and parameters.get("mode") in REPEATS


def blocked_target() -> LocalizedError:
    """The refusal of an entity in reach that a block hides, with the outcome code blocks use (BOT-028)."""
    error = LocalizedError("Target is blocked by another block")
    error.code = "blocked"
    return error


def error_code(error: BaseException) -> str:
    """The outcome code for an error that ended an operation."""
    if isinstance(error, OwnershipRefused):
        # Not the runtime's own "unauthorized" (a rejected token), which ERROR_CODES maps to unavailable.
        return "unauthorized"
    code = getattr(error, "code", None)
    if isinstance(error, RuntimeControlError) or code in ERROR_CODES:
        return ERROR_CODES.get(code, "unavailable")
    if code in OUTCOME_CODES:
        return code
    return "unavailable" if isinstance(error, RuntimeError) else "invalid_argument"


# Bedrock formatting codes, equal to endstone.ColorFormat values; spelled out
# so this module stays importable without Endstone. Only players see them:
# console and log delivery strip them (see strip_colors).
GOLD = "§6"
DARK_AQUA = "§3"
GRAY = "§7"
AQUA = "§b"
RED = "§c"
YELLOW = "§e"
RESET = "§r"

HEADING = GOLD  # help page titles and topic headings
SYNTAX = AQUA  # command syntax
DIM = GRAY  # <placeholders>, [optional] parts and separators
PREFIX = DARK_AQUA  # "Endbot: <Bot>:" reply prefix
ERROR = RED
WARNING = YELLOW

_COLOR_CODE = re.compile("§.?", re.DOTALL)


def strip_colors(text: str) -> str:
    """Return ``text`` without Bedrock formatting codes."""
    return _COLOR_CODE.sub("", text)


def reply(detail: str, name: str | None = None, color: str = "") -> str:
    """Format one reply as ``Endbot: <Bot>: <detail>`` with a colored prefix."""
    prefix = f"Endbot: {name}:" if name else "Endbot:"
    return f"{PREFIX}{prefix}{RESET} {color}{detail}{RESET if color else ''}"


def reserved(name: str) -> bool:
    """Whether ``name`` is a root command word no new Bot may take (interface guide D3)."""
    return name.casefold() in RESERVED_BOT_NAMES


def _assert_not_reserved(name: str) -> None:
    if reserved(name):
        raise LocalizedError("{name} is a reserved name; choose another name", name=name)


def _language(source) -> str:
    """The reply language a command source captured; console and tests default to English."""
    return getattr(source, "language", None) or "en"


def color_syntax(text: str) -> str:
    """Color command syntax, dimming ``<placeholder>`` and ``[optional]`` parts."""
    parts, depth = [SYNTAX], 0
    for character in text:
        if character in "<[":
            if depth == 0:
                parts.append(DIM)
            depth += 1
        parts.append(character)
        if character in ">]" and depth:
            depth -= 1
            if depth == 0:
                parts.append(SYNTAX)
    if parts[-1] == SYNTAX:
        parts.pop()
    parts.append(RESET)
    return "".join(parts)


@dataclass(frozen=True, slots=True)
class BotCommand:
    operation: str
    name: str | None = None
    parameters: dict[str, object] = field(default_factory=dict)


# States in which a Bot already holds (or is about to hold) a server slot.
ACTIVE_BOT_STATES = frozenset({"online", "connecting", "reconnecting"})


@dataclass(frozen=True, slots=True)
class CommandResult:
    handled: bool
    messages: tuple[str, ...] = ()
    # Set for results worth a server console log entry (e.g. destroy continuous/stop).
    log_level: str | None = None
    # A management screen (/botgroup, /botscript) for a player. Operations
    # never set it: a menu outcome is data, and menu_views builds its screen.
    view: object | None = None
    # English wording for the log when ``messages`` are in another language.
    log_messages: tuple[str, ...] | None = None
    accepted: bool = True
    data: object | None = None
    # One of OUTCOME_CODES; "ok" exactly when accepted.
    code: str = "ok"

    @property
    def message(self) -> str | None:
        return self.messages[0] if self.messages else None


@dataclass(frozen=True, slots=True)
class HelpTopic:
    """Structured help for one /bot operation.

    ``syntaxes`` must stay in lockstep with :func:`parse_command`; the paginated
    index shows ``syntaxes[0]`` while the detail page lists every form.
    """

    operation: str
    summary: str
    syntaxes: tuple[str, ...] = ()
    details: tuple[str, ...] = ()
    named: bool = True


HELP_TOPICS: dict[str, HelpTopic] = {
    "spawn": HelpTopic(
        "spawn",
        "create or connect a Bot",
        ("spawn", "spawn at <player>",
         "spawn at <x> <y> <z> [facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]"),
        (
            "First spawn creates a profile and places the arriving Bot at its caller.",
            "From the server console, spawn without coordinates uses the world spawn.",
            "Spawning an offline profile reuses its identity with the new placement.",
            "facing takes angles, a player or a point; in names the dimension.",
        ),
    ),
    "resume": HelpTopic(
        "resume",
        "reconnect a profile without moving it",
        ("resume",),
        ("Keeps the stored identity and lets world persistence win.",),
    ),
    "reconnect": HelpTopic(
        "reconnect",
        "restart the session in place",
        ("reconnect",),
        ("Tears down and reconnects without changing identity or location.",),
    ),
    "despawn": HelpTopic(
        "despawn",
        "take a Bot offline (stays registered)",
        ("despawn",),
        ("Cancels automatic reconnect; resume or spawn brings it back.",),
    ),
    "forget": HelpTopic(
        "forget",
        "remove an offline profile registration",
        ("forget",),
        ("Requires an offline Bot; BDS player data is left alone.",),
    ),
    "rename": HelpTopic(
        "rename",
        "rename a Bot, keeping its identity",
        ("rename <new-name>",),
        ("Reconnects automatically so the login name changes.",),
    ),
    "visibility": HelpTopic(
        "visibility",
        "make a Bot shared with every controller or private to its owner",
        ("visibility shared", "visibility private"),
        (
            "Only the owner or the console can change a Bot's visibility.",
            "An unowned Bot stays shared; the console assigns its owner first.",
        ),
    ),
    "owner": HelpTopic(
        "owner",
        "reassign a Bot's owner (console only)",
        ("owner <GamerTag>",),
        (
            "The GamerTag must be an online player or a controller.",
            "Visibility is kept, or the kind default for a Bot that had no owner.",
        ),
    ),
    "status": HelpTopic(
        "status",
        "show lifecycle state and position",
        ("status",),
        ("Combines runtime state with the live position when spawned.",
         "Lists every input that is running: movement, actions, sprint and sneak."),
    ),
    "teleport": HelpTopic(
        "teleport",
        "teleport a Bot",
        (
            "tp <player>",
            "tp <x> <y> <z> [facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]",
        ),
        (
            "Uses the server teleport; never dispatches vanilla /tp.",
            "~ coordinates are relative to the command source.",
            "facing takes angles, a player or a point; in names the dimension.",
        ),
    ),
    "move": HelpTopic(
        "move",
        "walk a Bot in a direction",
        ("move forward|backward|left|right|stop", "move forward|backward|left|right for <ticks>"),
        ("Movement acts as held input; stop halts it. for stops it after that many ticks.",),
    ),
    "goto": HelpTopic(
        "goto",
        "walk to a player or fixed coordinates",
        ("goto <player>", "goto <x> <y> <z>"),
        (
            "The destination is fixed when the command is accepted; goto does not follow a moving player.",
            "~ coordinates are relative to the command source.",
            "Walking is limited to 64 blocks horizontally and 24 vertically; stop or another movement cancels it.",
            "A riding, sneaking or container-using Bot must leave that state first.",
        ),
    ),
    "look": HelpTopic(
        "look",
        "turn a Bot's head",
        ("look <yaw> <pitch>", "look at <x> <y> <z>", "look at <player>", "look at @<type|id|nearest>"),
        ("look at turns toward world coordinates.",
         "look at <player> or @<entity> turns once toward where it is now; it does not follow."),
    ),
    "jump": HelpTopic(
        "jump",
        "make a Bot jump",
        ("jump [once|continuous|interval <ticks>|stop]",
         "jump [continuous|interval <ticks>] [for <ticks>] [count <n>]"),
        (
            "Omitting the mode means once, or continuous with for or count; ticks are 1-72000.",
            "for is how long the input keeps going; once cannot take it.",
            "count ends it after that many jumps.",
        ),
    ),
    "attack": HelpTopic(
        "attack",
        "make a Bot attack",
        ("attack [once|continuous|interval <ticks>|stop]",
         "attack [continuous|interval <ticks>] [for <ticks>] [count <n>]",
         "attack @<type|id|nearest> [continuous|interval <ticks>|stop] [for <ticks>] [count <n>]"),
        ("Continuous actions run every input tick; for stops them after that many ticks.",
         "count ends it after that many hits on an entity.",
         "@ turns to the nearest matching entity within 4.5 blocks and attacks it once; players are never targets.",
         "A repeated @ attack re-aims every time and waits while nothing matches."),
    ),
    "use": HelpTopic(
        "use",
        "use the held item in air",
        (
            "use [once|continuous|interval <ticks>|stop]",
            "use for <ticks>",
            "use hold <ticks> [interval <ticks>] [for <ticks>] [count <n>]",
        ),
        (
            "use for holds use that long, counted from the first press, then releases.",
            "hold charges each press (bow, trident) and releases; for limits the repeats.",
            "count ends it after that many presses; it needs hold or interval.",
            "With an empty hand it is a safe no-op; blocks need interact.",
        ),
    ),
    "sprint": HelpTopic(
        "sprint",
        "toggle sprinting",
        ("sprint on|off",),
        ("Emits Bedrock start/stop transitions plus held state.",),
    ),
    "sneak": HelpTopic(
        "sneak",
        "toggle sneaking",
        ("sneak on|off",),
        ("Emits Bedrock start/stop transitions plus held state.",),
    ),
    "hotbar": HelpTopic(
        "hotbar",
        "show or select the hotbar slot",
        ("hotbar [1-9]",),
        ("Slots use human-facing 1-9 numbering through Bedrock equipment.",),
    ),
    "swap": HelpTopic(
        "swap", "exchange two inventory stacks", ("swap <a> <b>",),
        ("Slots are 1-36. An empty side is a move; equipment is excluded. BDS validates the request.",),
    ),
    "hold": HelpTopic(
        "hold", "select an item by exact identifier",
        ("hold <item>", "hold best [for <block type>] [spare <uses>] [with silk_touch|fortune]"),
        ("Selects the lowest matching hotbar slot, or swaps the lowest main stack into the selected hotbar slot.",
         "Item IDs accept minecraft: or no prefix. Replies describe the request; BDS validates it.",
         "best holds the cheapest item that breaks the block in sight (or the block type) about as fast as any.",
         "spare never wears a tool below that many uses left. Blocks Endbot does not know keep the held item.",
         "with silk_touch or with fortune narrows best to that enchantment; fortune takes the highest level first.",),
    ),
    "inventory": HelpTopic(
        "inventory",
        "show non-empty inventory and equipment slots",
        ("inventory",),
        ("Slots are hotbar 1-9, main 10-36, offhand, head, chest, legs and feet.",),
    ),
    "recipe": HelpTopic(
        "recipe",
        "show how an item can be crafted or smelted",
        ("recipe <item>",),
        (
            "Lists the server's usable crafting recipes and its furnace, blast furnace and smoker recipes.",
            "(table) means the recipe does not fit the Bot's own 2x2 grid and needs a crafting table.",
            "Read-only: nothing is crafted, moved or smelted.",
        ),
    ),
    "container": HelpTopic(
        "container",
        "show what is in a container",
        ("container", "container <x> <y> <z>", "container <block type> [within <area>] [except <area>]"),
        (
            "Opens the container as a player does, lists it and closes it. No argument is what the Bot looks at.",
            (
                "Chests, ender chests, barrels, shulker boxes, hoppers, dispensers, droppers, furnaces, "
                "blast furnaces, smokers and brewing stands within 6 blocks."
            ),
            "Opening one stops movement, mining and repeated actions. A sneaking Bot cannot open one.",
        ),
    ),
    "take": HelpTopic(
        "take",
        "take items out of a container",
        ("take <item> [count] [from <container>]", "take <slot> [count] [from <container>]",
         "take all [from <container>]"),
        (
            "<container> is <x> <y> <z> or <block type> [within <area>]; without it, what the Bot looks at.",
            "Slots are numbered from 1, as container lists them. The reply says what really moved.",
            "It takes what is there and what fits; taking nothing is an error.",
            "In a furnace, blast furnace or smoker, all is only output; in a brewing stand, only the bottles.",
        ),
    ),
    "put": HelpTopic(
        "put",
        "put items into a container",
        ("put <item> [count] [into <container>]", "put <slot> [count] [into <container>]",
         "put all [into <container>]", "put <item> [count] [into <container>] fuel",
         "put <item> [count] [into <container>] input"),
        (
            "<container> is <x> <y> <z> or <block type> [within <area>]; without it, what the Bot looks at.",
            "Slots are 1-36, as for inventory. all includes the hotbar; armor and the offhand stay.",
            "The reply says what really moved; putting nothing is an error.",
            (
                "Furnaces, blast furnaces, smokers and brewing stands route items by slot; in a furnace, blast "
                "furnace or smoker, fuel or input is the last word and forces that slot."
            ),
        ),
    ),
    "craft": HelpTopic(
        "craft",
        "craft items from the Bot's inventory",
        ("craft <item> [count]", "craft <item> [count] at <x> <y> <z>",
         "craft <item> [count] at crafting_table [within <area>]", "craft ... with <item>"),
        (
            "Without at, the Bot crafts in its own 2x2 grid; 3x3 recipes need at and a crafting table within 6 blocks.",
            "count is how many items to make, rounded up to whole crafts; without it, one craft.",
            "Any planks or logs a recipe takes are chosen from the inventory. The reply says what was made.",
            "with names an ingredient to use: craft stick 4 with birch_planks takes no other planks.",
        ),
    ),
    "radius": HelpTopic(
        "radius",
        "show or set the Bot chunk radius",
        ("radius", "radius <2-32|default>"),
        (
            "Overrides this Bot only, persists across reconnect/restart, and applies live.",
            "default restores the shared runtime setting; BDS may clamp the requested range.",
        ),
    ),
    "interact": HelpTopic(
        "interact",
        "right-click a block or an entity",
        ("interact", "interact <x> <y> <z> [face]", "interact <block type> [within <area>] [except <area>]",
         "interact @<type|id|nearest>",
         "interact [target] [continuous|interval <ticks>] [for <ticks>] [count <n>]",
         "interact stop"),
        (
            "No argument right-clicks what the Bot looks at. A block type is the nearest visible one within 6 blocks.",
            "within and except narrow which blocks of the type count; see /bot help area.",
            "@ picks an entity within 6 blocks, turns to it and uses the held item: feed, breed, shear, name, ride.",
            "Without a face, the side facing the Bot. BDS decides reach and outcome; players are never targets.",
            "continuous and interval repeat the click with any target; for and count end it, and so does stop.",
            "A repeat picks its target again for every click and waits while there is none.",
            "A block or the crosshair is clicked at most once every 4 ticks.",
        ),
    ),
    "entities": HelpTopic(
        "entities",
        "list nearby entities",
        ("entities [@<type>] [limit <1-64>]",),
        ("Lists non-player entities within 16 blocks, nearest first, with their id and distance.",
         "@<type> lists that type alone; limit sets how many, 10 without it.",
         "Chat names the first 10 and counts the rest; a script gets them all."),
    ),
    "entity": HelpTopic(
        "entity",
        "show one nearby entity in detail",
        ("entity @<type|id|nearest>",),
        ("Position, distance, health and name tag of the nearest match within 16 blocks; players are excluded.",),
    ),
    "target": HelpTopic(
        "target",
        "show the block or entity the Bot is looking at",
        ("target",),
        ("Within 6 blocks of the Bot's eyes; the nearer of a block and a non-player entity.",),
    ),
    "block": HelpTopic(
        "block",
        "show one block's type and states",
        ("block <x> <y> <z>",),
        ("~ is relative to the Bot. Any loaded position can be read.",),
    ),
    "blocks": HelpTopic(
        "blocks",
        "find the nearest exposed blocks of a type",
        ("blocks <type> [limit <1-64>] [within <area>] [except <area>]",),
        (
            ("Only blocks with a face open to air, liquid, plants, leaves, glass, ice or a partial shape such as a "
             "slab or fence count, as a player could see them."),
            "Without within, a sphere of 8 around the Bot; limit defaults to 10; results are nearest the Bot first.",
            "An area never reaches past 16 blocks from the Bot; see /bot help area.",
        ),
    ),
    "dismount": HelpTopic(
        "dismount",
        "get off a minecart, boat or animal",
        ("dismount",),
        ("Riding Bots follow their vehicle; status shows what the Bot is riding.",),
    ),
    "destroy": HelpTopic(
        "destroy",
        "break reachable blocks with the held tool (hold left-click)",
        (
            "destroy [once|continuous|stop]",
            "destroy [continuous] for <ticks> [count <blocks>]",
            "destroy [continuous] count <blocks>",
            "destroy <x> <y> <z> [down|up|north|south|west|east]",
            "destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>]",
            "destroy ... [within <area>] [except <area>]",
            "destroy ... tool best [spare <uses>] [with silk_touch|fortune]",
            "destroy ... tool <item> [spare <uses>]",
        ),
        (
            "once (default) breaks one block in sight; x y z breaks that block. ~ is relative to the Bot.",
            "A block type breaks the nearest one the Bot can see within 6 blocks.",
            "within and except narrow a block type or a continuous loop; see /bot help area.",
            "continuous holds left-click along the Bot's sight, also after you log off; waits when empty.",
            "Other commands do not cancel it; only destroy stop, stop, death or disconnect end it.",
            "tool best holds the best item for each block first, as hold best does; tool <item> holds that item.",
            "spare keeps worn tools, with either. Only tool best takes with silk_touch or with fortune.",
            "for ends continuous mining after that many ticks, aborting a block in progress.",
            "count ends it after that many broken blocks; waiting costs nothing, and both limits combine.",
            "No interval mode. No automatic walking; BDS controls speed, drops and durability.",
        ),
    ),
    "drop": HelpTopic(
        "drop",
        "request drops from inventory and equipment",
        ("drop [stack|all|<slot>|<item> [count]]",),
        (
            "drop drops one selected item; stack drops the selected stack; a slot drops its whole stack.",
            "Slots: 1-36, offhand, head, chest, legs, feet. Item IDs accept minecraft: or no prefix.",
            "An item without count drops every matching stack; count takes up to that many, lowest slots first.",
            "drop all immediately requests every inventory and equipment stack. BDS validates every request.",
        ),
    ),
    "stop": HelpTopic(
        "stop",
        "halt movement and actions",
        ("stop",),
        ("Clears movement, actions, sprint and sneak; stays connected.",),
    ),
    "ping": HelpTopic(
        "ping",
        "check the command path",
        ("ping",),
        ("Answers pong without touching the runtime.",),
        named=False,
    ),
    "list": HelpTopic(
        "list",
        "list every Bot profile",
        ("list",),
        ("Shows each profile name with its lifecycle state.",),
        named=False,
    ),
    "menu": HelpTopic(
        "menu",
        "open the Bot control forms (players only)",
        ("menu", "<name>", "<name> menu"),
        (
            "/bot or /bot menu lists every Bot; /bot <name> (or <name> menu) opens that Bot's actions directly.",
            "Forms run the same /bot commands, so replies and permissions match typed commands.",
            "Bot and Group operation menus share the same controls; Group management uses /botgroup.",
        ),
        named=False,
    ),
    "area": HelpTopic(
        "area",
        "narrow blocks, destroy and interact to an area",
        (),
        (
            "within <area> keeps only blocks inside it; except <area> leaves out blocks inside it.",
            "<x> <y> <z>: one block.",
            "<x1> <y1> <z1> <x2> <y2> <z2>: a box, corners included, as for /fill.",
            "<r>: a sphere of radius r around the Bot.",
            "<r> of <x> <y> <z>: a sphere of radius r around a point.",
            "~ is relative to the Bot when the command is accepted; a continuous loop keeps its area as it moves.",
            "An area only narrows: reach and sight stay the same. It holds at most a radius-16 sphere.",
            "Used by blocks, destroy <type>, destroy continuous and interact <type>; one except per command.",
            "Example: destroy acacia_log within 6 except ~ ~-1 ~ count 20",
        ),
        named=False,
    ),
    "help": HelpTopic(
        "help",
        "show this help",
        ("help [page|command]",),
        ("Pages summarize commands; a command name shows detail.",),
        named=False,
    ),
}

HELP_TOPIC_ALIASES = {"tp": "teleport"}

INTERACT_USAGE = ("Use interact, interact <x> <y> <z> [face], interact <block type> or interact @<entity>, "
                  "then [continuous|interval <ticks>] [for <ticks>] [count <n>] or stop")
TARGET_REPEAT_USAGE = "Repeat {action} @<entity> with continuous, interval <ticks>, for <ticks> or count <n>"
INTERACT_REPEAT_USAGE = "Repeat interact with continuous, interval <ticks>, for <ticks> or count <n>"
COUNT_USAGE = "{action} count <n> needs continuous or interval"
USE_COUNT_USAGE = "use count <n> needs hold or interval"
# The words that end an interact target and start how it repeats.
REPEAT_WORDS = frozenset({"once", "continuous", "interval", "for", "count", "stop"})

BLOCKS_USAGE = "Use blocks <type> [limit <1-64>] [within <area>] [except <area>]"
BLOCKS_REMOVED = "blocks radius and at were replaced by areas: use blocks <type> within <r> [of <x> <y> <z>]"
BLOCKS_RADIUS = 8  # the scan without an area: a sphere of this radius around the Bot
AREA_TARGETS = ("An area applies to a block type (blocks, destroy and interact <type>) "
                "or to destroy continuous")

# A typed operation (Luau area:minus) may chain several except clauses; chat takes one.
_TYPED_AREAS: ContextVar[bool] = ContextVar("typed_areas", default=False)


@contextmanager
def typed_areas():
    """Parse commands as a typed operation spells them: ``except`` may repeat."""
    token = _TYPED_AREAS.set(True)
    try:
        yield
    finally:
        _TYPED_AREAS.reset(token)


def _take_area(tokens: list[str]) -> tuple[dict | None, list[str]]:
    try:
        return areas.take_area(tokens, chain=_TYPED_AREAS.get())
    except areas.AreaError as error:
        raise CommandSyntaxError(error.template, **error.params) from error


def _with_area(command: BotCommand, area: dict) -> BotCommand:
    parameters = command.parameters
    typed = "blockType" in parameters
    loop = command.operation == "destroy" and parameters.get("mode") == "continuous"
    if command.operation not in {"destroy", "interact"} or not (typed or loop):
        raise CommandSyntaxError(AREA_TARGETS)
    return BotCommand(command.operation, command.name, {**parameters, "area": area})

HELP_PAGES: tuple[tuple[str, ...], ...] = (
    ("spawn", "resume", "reconnect", "despawn", "status", "teleport"),
    ("move", "goto", "look", "jump", "attack", "use", "sprint", "sneak", "stop"),
    ("inventory", "recipe", "hotbar", "swap", "hold", "interact", "destroy", "drop", "container", "take", "put",
     "craft", "radius", "rename", "forget", "visibility", "owner"),
    ("entities", "entity", "target", "block", "blocks", "dismount"),
)

HELP_PAGE_TITLES = (
    "lifecycle, status and teleport",
    "movement and actions",
    "inventory, blocks and Bot settings",
    "looking around, entities and vehicles",
)


def _help_prefix(topic: HelpTopic) -> str:
    return "/bot <name>" if topic.named else "/bot"


def help_page(page: int, lang: str = "en") -> tuple[str, ...]:
    """Render one paginated help index, modeled on vanilla Bedrock /help."""
    total = len(HELP_PAGES)
    title = Text(HELP_PAGE_TITLES[page - 1])
    heading = tr(lang, "--- Endbot help page {page} of {total}: {title} ---", page=page, total=total, title=title)
    lines = [f"{HEADING}{heading}{RESET}"]
    separator = f"{DIM} - {RESET}"
    if page == 1:
        commands = f"{DIM} | {RESET}".join(color_syntax(f"/bot {key}") for key in ("ping", "list", "help"))
        lines.append(f"{commands}{separator}{tr(lang, 'connectivity, profiles, this help')}")
        lines.append(f"{color_syntax('/bot menu')}{separator}{tr(lang, 'open the Bot control forms (players only)')}")
    for key in HELP_PAGES[page - 1]:
        topic = HELP_TOPICS[key]
        syntax = color_syntax(f"{_help_prefix(topic)} {topic.syntaxes[0]}")
        lines.append(f"{syntax}{separator}{tr(lang, topic.summary)}")
    if page < total:
        lines.append(
            f"{DIM}{tr(lang, 'Next page:')}{RESET} {color_syntax(f'/bot help {page + 1}')}"
            f"{DIM}{tr(lang, ' - detail:')}{RESET} {color_syntax('/bot help <command>')}"
        )
    else:
        lines.append(
            f"{DIM}{tr(lang, 'Detail:')}{RESET} {color_syntax('/bot help <command>')}"
            f" {DIM}{tr(lang, '(for example')}{RESET} {color_syntax('/bot help move')}{DIM}){RESET}"
        )
    return tuple(lines)


def help_detail(key: str, lang: str = "en") -> tuple[str, ...]:
    """Render detailed help for one operation, listing every supported syntax."""
    topic = HELP_TOPICS[key]
    lines = [
        f"{HEADING}{tr(lang, 'Endbot help: {operation}', operation=topic.operation)}{RESET}",
        *(color_syntax(f"{_help_prefix(topic)} {syntax}") for syntax in topic.syntaxes),
        *(tr(lang, detail) for detail in topic.details),
    ]
    return tuple(lines)


def _for_suffix(parameters: dict[str, object], lang: str = "en") -> str:
    if "durationTicks" not in parameters:
        return ""
    return tr(lang, " for {ticks} ticks", ticks=parameters["durationTicks"])


def _count_suffix(parameters: dict[str, object], lang: str = "en") -> str:
    if "blockCount" not in parameters:
        return ""
    return tr(lang, " until {blocks} blocks", blocks=parameters["blockCount"])


BLOCK_FACES = {"down": 0, "up": 1, "north": 2, "south": 3, "west": 4, "east": 5}

# Polls (every 4 ticks) a loop may fail to reach the runtime before it ends:
# about one 200-tick runtime lease.
UNREACHABLE_POLL_LIMIT = 50
# Polls a loop may wait for a target before it tells the operator once (about 2 seconds);
# the short gap after each broken block never reaches it.
WAITING_NOTICE_POLLS = 10
# The poll worker looks at an @entity repeat on every this many polls (about once a second).
ENTITY_WATCH_POLLS = 5
# A malformed batch result is an internal protocol fault; the loop ends with this unlocalized reason.
MINING_BATCH_RESULT_ERROR = "resolve_mining_batch returned an unexpected result"

# Mining ends caused by a command; their reply already told the operator.
COMMANDED_MINING_STOPS = {"stopped", "continuous mining restarted", "target changed"}
# A single destroy that broke its block: no notice, but the job.finished event kind hears of it.
BLOCK_BROKEN = object()

# Runtime mining reasons are protocol-level; status shows player-facing wording.
MINING_REASONS = {
    "BDS changed target block": "block broken or changed",
    "stopped": "stopped",
    "target changed": "replaced by a new target",
    "continuous mining restarted": "replaced by destroy continuous",
    "teleported": "canceled by teleport",
    "dimension changed": "canceled by dimension change",
    "respawning": "canceled by death",
    "disconnected": "Bot disconnected",
    "connection closed": "Bot disconnected",
    "target moved out of reach": "target out of reach",
    "mining controller timed out": "lost contact with the Endbot plugin",
    "timed out waiting for BDS to change target": "block did not break within 10 minutes; protected or unbreakable?",
    "duration elapsed": "duration elapsed",
}

# Mining ends that are the requested outcome: notify at info level, not warning.
EXPECTED_MINING_ENDS = {"duration elapsed", "block count reached"}


COMPACT_RELATIVE = re.compile(r"(?:~[-+]?(?:\d+(?:\.\d*)?|\.\d+)?){2,3}")
RELATIVE_PART = re.compile(r"~[-+]?(?:\d+(?:\.\d*)?|\.\d+)?")


def _tokens(arguments: list[str]) -> list[str]:
    tokens: list[str] = []
    for argument in arguments:
        tokens.extend(shlex.split(argument) if any(character.isspace() for character in argument) else [argument])
    # Like vanilla commands, `~~-1~` is three relative coordinates.
    return [part for token in tokens
            for part in (RELATIVE_PART.findall(token) if COMPACT_RELATIVE.fullmatch(token) else [token])]


def _number(value: str, label: str) -> float:
    try:
        result = float(value)
    except ValueError as error:
        raise CommandSyntaxError("{label} must be a number", label=label) from error
    if not math.isfinite(result):
        raise CommandSyntaxError("{label} must be finite", label=label)
    return result


def _coordinate(value: str) -> float | tuple[str, float]:
    if value.startswith("~"):
        return ("relative", _number(value[1:] or "0", Text("relative coordinate")))
    return _number(value, Text("coordinate"))


def _block_type(raw: str) -> str:
    block_type = raw.lower() if ":" in raw else f"minecraft:{raw.lower()}"
    if not re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", block_type):
        raise CommandSyntaxError("Invalid block type")
    return block_type


def _target_token(raw: str) -> dict[str, object]:
    """`@<type|id|nearest>` is an entity; anything else is a block type."""
    if raw.startswith("@"):
        return _entity_selector(raw[1:])
    if raw.isascii() and raw.isdecimal():
        raise CommandSyntaxError("Entities take @: use @{id}", id=raw)
    return {"blockType": _block_type(raw)}


def _selector_text(parameters: dict[str, object]) -> str:
    """The `@` form a selector was typed as, for replies."""
    if "runtimeId" in parameters:
        return f"@{parameters['runtimeId']}"
    if "type" in parameters:
        return "@" + str(parameters["type"]).removeprefix("minecraft:")
    return "@nearest"


# What the runtime calls a supplied target that is the crosshair; it is shown as no target at all.
CROSSHAIR_LABEL = "crosshair"


def _target_text(target: dict[str, object] | None) -> str:
    """The words a repeating action's target was typed as: an `@` selector, a block, or nothing (the crosshair)."""
    if target is None:
        return ""
    if target.get("supplied"):
        label = str(target.get("label") or "")
        return "" if label == CROSSHAIR_LABEL else label
    if target.get("crosshair"):
        return ""
    if "blockType" in target:
        return str(target["blockType"]).removeprefix("minecraft:")
    if "coordinates" in target:
        face = next((name for name, value in BLOCK_FACES.items() if value == target.get("face")), None)
        # Whole numbers in full: `:g` would round a coordinate past six digits.
        coordinates = (str(int(value)) if float(value).is_integer() else str(value) for value in target["coordinates"])
        return " ".join([*coordinates, *([face] if face else [])])
    return _selector_text(target)


def _runtime_selector(parameters: dict[str, object]) -> dict[str, object]:
    return {key: parameters[key] for key in ("runtimeId", "type") if key in parameters}


def _entity_view(entity: dict) -> dict:
    """An entity entry with the `@` selector a command or script passes back."""
    return {**entity, "selector": f"@{entity['runtimeId']}"}


def _take_count(tokens: list[str], usage: CommandSyntaxError) -> tuple[int | None, list[str]]:
    """Split one ``count <n>`` clause, wherever it stands, from the other repeat tokens."""
    lowered = [token.lower() for token in tokens]
    if "count" not in lowered:
        return None, list(tokens)
    index = lowered.index("count")
    if index + 1 >= len(tokens) or "count" in lowered[index + 1:]:
        raise usage
    value = tokens[index + 1]
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 72000:
        raise CommandSyntaxError("Count must be an integer from 1 to 72000")
    return int(value), tokens[:index] + tokens[index + 2:]


def _repeat(name: str, action: str, tokens: list[str], usage: CommandSyntaxError) -> dict[str, object]:
    """The parameters of ``[continuous|interval <ticks>] [for <ticks>] [count <n>]``; count implies continuous."""
    count, tokens = _take_count(tokens, usage)
    if count is not None and not tokens:
        tokens = ["continuous"]
    parameters = dict(_action(name, action, tokens).parameters)
    if parameters["mode"] in {"once", "stop"}:
        raise usage
    return {**parameters, **({} if count is None else {"count": count})}


def _counted_action(name: str, action: str, remaining: list[str]) -> BotCommand:
    """`jump|attack [once|continuous|interval <ticks>|stop] [for <ticks>] [count <n>]` at the crosshair."""
    usage = CommandSyntaxError(COUNT_USAGE, action=action)
    count, _ = _take_count(remaining, usage)
    if count is None:
        return _action(name, action, remaining)
    return BotCommand("action", name, _repeat(name, action, list(remaining), usage))


def _use(name: str, remaining: list[str]) -> BotCommand:
    """`use` with `count <n>`: presses, so it needs `interval` or `hold`; a plain held use is one press."""
    usage = CommandSyntaxError(USE_COUNT_USAGE)
    count, tokens = _take_count(remaining, usage)
    if count is None:
        return _action(name, "use", remaining)
    if not {"once", "continuous", "stop", "interval"} & {token.lower() for token in tokens}:
        tokens = ["continuous", *tokens]  # count repeats, as for the other actions
    parameters = dict(_action(name, "use", tokens).parameters)
    if parameters["mode"] in {"once", "stop"} or (parameters["mode"] != "interval" and "holdTicks" not in parameters):
        raise usage
    return BotCommand("action", name, {**parameters, "count": count})


def _targeted_action(name: str, operation: str, remaining: list[str]) -> BotCommand:
    """`attack|interact @<sel> [once|continuous|interval <ticks>] [for <ticks>] [count <n>]`."""
    selector = _entity_selector(remaining[0][1:])
    tokens = list(remaining[1:])
    modes = [token.lower() for token in tokens]
    if not tokens or modes == ["once"]:
        return BotCommand(operation, name, selector)
    if modes == ["stop"]:
        return BotCommand("action", name, {"action": operation, "mode": "stop"})
    parameters = _repeat(name, operation, tokens, CommandSyntaxError(TARGET_REPEAT_USAGE, action=operation))
    return BotCommand("action", name, {**parameters, "target": _runtime_selector(selector)})


CONTAINER_USAGE = "Use container [<x> <y> <z>|<block type> [within <area>] [except <area>]]"
CONTAINER_MOVE_USAGES = {
    "take": "Use take <item>|<slot>|all [count] [from <x> <y> <z>|<block type> [within <area>]]",
    "put": "Use put <item>|<slot>|all [count] [into <x> <y> <z>|<block type> [within <area>]] [fuel|input]",
}
CONTAINER_WORDS = {"take": "from", "put": "into"}
# The last slot of each side: a double chest, or the main inventory. The same limit as the runtime's.
CONTAINER_SLOTS = {"take": 54, "put": 36}
CONTAINER_COUNT_MAX = 3456


def _container_target(tokens: list[str], area: dict | None, usage: str) -> dict[str, object]:
    """Nothing is the crosshair, three tokens a block and one a block type, which an area may narrow."""
    if area is not None and len(tokens) != 1:
        raise CommandSyntaxError("An area needs a container's block type")
    if not tokens:
        return {"crosshair": True}
    if len(tokens) == 3:
        return _position(tokens)[0]
    if len(tokens) != 1 or tokens[0].startswith("@"):
        raise CommandSyntaxError(usage)
    return {**_target_token(tokens[0]), **({} if area is None else {"area": area})}


def _container_command(name: str, operation: str, remaining: list[str]) -> BotCommand:
    """`container [target]`, `take <what> [count] [from target]` and `put <what> [count] [into target]`."""
    route = operation == "put" and bool(remaining) and remaining[-1].lower() in {"fuel", "input"}
    forced = remaining[-1].lower() if route else None
    area, tokens = _take_area(remaining[:-1] if route else remaining)
    if operation == "container":
        return BotCommand(operation, name, _container_target(tokens, area, CONTAINER_USAGE))
    usage, word = CONTAINER_MOVE_USAGES[operation], CONTAINER_WORDS[operation]
    words = [token.lower() for token in tokens]
    if "fuel" in words or "input" in words:
        raise CommandSyntaxError(usage)
    split = words.index(word) if word in words else len(words)
    what, where = words[:split], tokens[split + 1:]
    if not 1 <= len(what) <= 2 or (split < len(words) and not where):
        raise CommandSyntaxError(usage)
    selector = what[0]
    last = CONTAINER_SLOTS[operation]
    if selector.isascii() and selector.isdecimal():
        if not re.fullmatch(r"[1-9][0-9]?", selector) or int(selector) > last:
            raise CommandSyntaxError("{operation} slots are 1 to {last}", operation=operation, last=last)
    elif selector != "all":
        selector = selector if ":" in selector else f"minecraft:{selector}"
        if not re.fullmatch(r"minecraft:[a-z0-9_./-]+", selector):
            raise CommandSyntaxError("Invalid item identifier")
    parameters = {**_container_target(where, area, usage), "selector": selector,
                  **({forced: True} if forced else {})}
    if len(what) == 2:
        if selector == "all":
            raise CommandSyntaxError("all does not accept a count")
        if not re.fullmatch(r"[0-9]{1,4}", what[1]) or not 1 <= int(what[1]) <= CONTAINER_COUNT_MAX:
            raise CommandSyntaxError("{clause} must be an integer from {low} to {high}",
                                     clause="count", low=1, high=CONTAINER_COUNT_MAX)
        parameters["count"] = int(what[1])
    return BotCommand(operation, name, parameters)


RECIPE_USAGE = "Use recipe <item>"
CRAFT_USAGE = "Use craft <item> [count] [with <item>] [at <x> <y> <z>|crafting_table [within <area>]]"
# As many as the main inventory holds; the same limit as the runtime's.
CRAFT_COUNT_MAX = 2304


def _item(raw: str) -> str:
    item = raw.lower() if ":" in raw else f"minecraft:{raw.lower()}"
    if not re.fullmatch(r"minecraft:[a-z0-9_./-]+", item):
        raise CommandSyntaxError("Invalid item identifier")
    return item


def _craft_command(name: str, remaining: list[str]) -> BotCommand:
    """`craft <item> [count] [with <item>] [at <x> <y> <z>|<block type> [within <area>]]`.

    No `at` is the Bot's own 2x2 grid. `with` names one ingredient the craft must use.
    """
    area, tokens = _take_area(remaining)
    words = [token.lower() for token in tokens]
    ingredient = None
    if "with" in words:
        index = words.index("with")
        if words.count("with") > 1 or index + 1 >= len(words) or words[index + 1] == "at":
            raise CommandSyntaxError(CRAFT_USAGE)
        ingredient = _item(words[index + 1])
        del tokens[index:index + 2], words[index:index + 2]
    split = words.index("at") if "at" in words else len(words)
    what, where = words[:split], tokens[split + 1:]
    if not 1 <= len(what) <= 2 or (split < len(words) and not where):
        raise CommandSyntaxError(CRAFT_USAGE)
    if area is not None and split == len(words):
        raise CommandSyntaxError("An area needs a crafting table's block type")
    parameters: dict[str, object] = {"item": _item(what[0])}
    if len(what) == 2:
        if not re.fullmatch(r"[0-9]{1,4}", what[1]) or not 1 <= int(what[1]) <= CRAFT_COUNT_MAX:
            raise CommandSyntaxError("{clause} must be an integer from {low} to {high}",
                                     clause="count", low=1, high=CRAFT_COUNT_MAX)
        parameters["count"] = int(what[1])
    if ingredient is not None:
        parameters["with"] = ingredient
    if where:
        parameters.update(_container_target(where, area, CRAFT_USAGE))
    return BotCommand("craft", name, parameters)


def _block_interaction(name: str, remaining: list[str]) -> BotCommand:
    """`interact [<x> <y> <z> [face]|<block type>] [once|continuous|interval <ticks>|stop] [for <ticks>] [count <n>]`.

    The target is every token before the first repeat word. Without one it is
    the crosshair, which may be a block or an entity each time it is clicked.
    """
    split = next((index for index, token in enumerate(remaining) if token.lower() in REPEAT_WORDS), len(remaining))
    where, repeat = remaining[:split], remaining[split:]
    if not where:
        target: dict[str, object] = {"crosshair": True}
    elif len(where) == 1:
        target = _target_token(where[0])
    elif len(where) in {3, 4} and (len(where) == 3 or where[3].lower() in BLOCK_FACES):
        target, unused = _position(where[:3])
        assert not unused
        if len(where) == 4:
            target = {**target, "face": BLOCK_FACES[where[3].lower()], "faceName": where[3].lower()}
    else:
        raise CommandSyntaxError(INTERACT_USAGE)
    modes = [token.lower() for token in repeat]
    if not repeat or modes == ["once"]:
        return BotCommand("interact", name, target)
    if modes == ["stop"]:
        return BotCommand("action", name, {"action": "interact", "mode": "stop"})
    parameters = _repeat(name, "interact", repeat, CommandSyntaxError(INTERACT_REPEAT_USAGE))
    del parameters["action"]
    return BotCommand("interact", name, {**target, **parameters})


def _entity_selector(raw: str) -> dict[str, object]:
    selector = raw.lower()
    if selector == "nearest":
        return {"entity": "nearest"}
    if selector.isascii() and selector.isdecimal() and len(selector) <= 19:
        return {"entity": "id", "runtimeId": str(int(selector))}
    entity_type = selector if ":" in selector else f"minecraft:{selector}"
    if not re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", entity_type):
        raise CommandSyntaxError("Invalid entity type")
    return {"entity": "type", "type": entity_type}


# How many entities `entities` lists and a chat reply names; `limit` raises the first, up to ENTITY_LIST_MAX.
ENTITY_REPLY_LIMIT, ENTITY_LIST_MAX = 10, 64


def _entity_listing(tokens: list[str]) -> dict[str, object]:
    """``entities [@<type>] [limit <1-64>]``: a type to list alone, and how many."""
    found: dict[str, object] = {}
    remaining = list(tokens)
    if remaining and remaining[0].startswith("@"):
        selector = _entity_selector(remaining.pop(0)[1:])
        if selector["entity"] != "type":
            raise CommandSyntaxError("entities lists a type: @<type>; entity @<id|nearest> shows one entity")
        found["type"] = selector["type"]
    if remaining:
        if len(remaining) != 2 or remaining[0].lower() != "limit" or not remaining[1].isascii() \
                or not remaining[1].isdecimal() or not 1 <= int(remaining[1]) <= ENTITY_LIST_MAX:
            raise CommandSyntaxError("Use entities [@<type>] [limit <1-64>]")
        found["limit"] = int(remaining[1])
    return found


def _item_text(item: dict) -> str:
    if "name" not in item:
        return item.get("label", "")
    text = f"{item['name'].removeprefix('minecraft:')} x{item['count']}"
    durability = item.get("durability")
    text += f" ({durability['remaining']}/{durability['max']})" if durability else ""
    return f"{item['label']}: {text}" if item.get("label") else text


def _ingredient_text(ingredient: dict, lang: str) -> str:
    """One recipe ingredient in the short chat form: ``3 iron_ingot`` or ``2 any planks``."""
    count = ingredient.get("count")
    if "item" in ingredient:
        name = ingredient["item"].removeprefix("minecraft:")
    else:
        name = tr(lang, "any {item}", item=ingredient["tag"].removeprefix("minecraft:"))
    return f"{count} {name}" if count is not None else str(name)


def _recipe_lines(recipe: dict, lang: str) -> tuple[str, ...]:
    """One readable line per crafting or smelting recipe in a ``recipe`` answer."""
    item = recipe["item"].removeprefix("minecraft:")
    lines = []
    for craft in recipe["crafting"]:
        ingredients = " + ".join(_ingredient_text(ingredient, lang) for ingredient in craft["ingredients"])
        lines.append(tr(lang, "{item}: {ingredients}{table} -> {makes}", item=item, ingredients=ingredients,
                          table=tr(lang, " (table)") if craft["table"] else "", makes=craft["makes"]))
    for smelt in recipe["smelting"]:
        lines.append(tr(lang, "smelt {input} in {block} -> {makes} {item}",
                        input=_ingredient_text(smelt["input"], lang), block=smelt["block"],
                        makes=smelt["makes"], item=item))
    return tuple(lines) or (tr(lang, "{item}: no recipe", item=item),)


def _is_coordinate(value: str) -> bool:
    return bool(re.fullmatch(r"~?[-+]?(?:\d+(?:\.\d*)?|\.\d+)?", value)) and value not in {"", "+", "-"}


def _position(tokens: list[str]) -> tuple[dict[str, object], list[str]]:
    if len(tokens) < 3:
        raise CommandSyntaxError("Expected x y z coordinates")
    return {"coordinates": [_coordinate(value) for value in tokens[:3]]}, tokens[3:]


PLACEMENT_CLAUSES = {"facing", "in"}
# What `facing` sets; the three ways to say where a placed Bot looks exclude each other.
FACING_KEYS = ("rotation", "facingTarget", "facingCoordinates")
SPAWN_USAGE = "Spawn syntax: at <x> <y> <z> [facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]"


def _placement_clauses(tokens: list[str], usage: str, once: bool = False) -> dict[str, object]:
    """`[facing <yaw> <pitch>|<player>|<x> <y> <z>] [in <dimension>]` after a place, for spawn and tp alike.

    The token after `facing` always belongs to it, so a player may be called `in` or `facing`; what it
    aims at then runs to the next clause word. One token is a player, two are angles and three a point.
    Clauses come in any order. A repeated clause replaces the earlier one, as spawn has always read it,
    unless ``once`` refuses it.
    """
    found: dict[str, object] = {}
    remaining, seen = list(tokens), set()
    while remaining:
        clause = remaining.pop(0).lower()
        if clause not in PLACEMENT_CLAUSES or not remaining or (once and clause in seen):
            raise CommandSyntaxError(usage)
        seen.add(clause)
        if clause == "in":
            found["dimension"] = remaining.pop(0)
            continue
        end = next((index for index in range(1, len(remaining)) if remaining[index].lower() in PLACEMENT_CLAUSES),
                   len(remaining))
        aim, remaining = remaining[:end], remaining[end:]
        for key in FACING_KEYS:
            found.pop(key, None)
        if len(aim) == 1:
            found["facingTarget"] = aim[0]
        elif len(aim) == 2:
            found["rotation"] = [_number(aim[0], "yaw"), _number(aim[1], "pitch")]
        elif len(aim) == 3:
            found["facingCoordinates"] = [_coordinate(value) for value in aim]
        else:
            raise CommandSyntaxError("facing takes <yaw> <pitch>, a player or <x> <y> <z>")
    return found


def _placement(tokens: list[str]) -> dict[str, object]:
    position, remaining = _position(tokens)
    return {**position, **_placement_clauses(remaining, SPAWN_USAGE)}


def _ticks(value: str, label: str) -> int:
    try:
        ticks = int(value)
    except ValueError as error:
        raise CommandSyntaxError("{label} must be an integer number of ticks", label=label) from error
    if not 1 <= ticks <= 72_000:
        raise CommandSyntaxError("{label} must be between 1 and 72000 ticks", label=label)
    return ticks


def _blocks(value: str, label: str) -> int:
    try:
        blocks = int(value)
    except ValueError as error:
        raise CommandSyntaxError("{label} must be an integer number of blocks", label=label) from error
    if not 1 <= blocks <= 72_000:
        raise CommandSyntaxError("{label} must be between 1 and 72000 blocks", label=label)
    return blocks


TICK_CLAUSES = {
    "interval": ("intervalTicks", Text("Action interval")),
    "hold": ("holdTicks", Text("Hold")),
    "for": ("durationTicks", Text("Duration")),
}

# destroy takes limits instead of a target block when it is continuous: `for`
# counts input ticks from the command, `count` counts completed blocks. Order
# is free, each at most once, and both imply continuous when no mode is given.
DESTROY_CLAUSES = {
    "for": ("durationTicks", Text("Duration"), _ticks),
    "count": ("blockCount", Text("Block count"), _blocks),
}

DESTROY_USAGE = "destroy accepts once, continuous, stop, [continuous] for <ticks> [count <blocks>], or x y z [face]"
TOOL_USAGE = "Use destroy ... tool best|<item> [spare <uses>]"
HOLD_BEST_USAGE = "Use hold best [for <block type>] [spare <uses>] [with silk_touch|fortune]"
ENCHANTMENT_USAGE = "with silk_touch|fortune is allowed only with hold best or destroy ... tool best"
ENCHANTMENTS = frozenset({"silk_touch", "fortune"})
# The most durability any tool has (netherite, 2031) stays well inside; past it, spare would keep every tool.
SPARE_MAX = 10_000


def _spare(raw: str) -> int:
    if not raw.isascii() or not raw.isdecimal() or not 1 <= int(raw) <= SPARE_MAX:
        raise CommandSyntaxError("{clause} must be an integer from {low} to {high}", clause="spare", low=1,
                                 high=SPARE_MAX)
    return int(raw)


def _enchantment(raw: str) -> str:
    enchantment = raw.lower()
    if enchantment not in ENCHANTMENTS:
        raise CommandSyntaxError(ENCHANTMENT_USAGE)
    return enchantment


def _take_tool(tokens: list[str]) -> tuple[dict, list[str]]:
    """Pull destroy's ``tool best|<item>``, ``spare <uses>`` and ``with <enchantment>`` out of the command."""
    found, rest = {}, []
    index = 0
    while index < len(tokens):
        word = tokens[index].lower()
        if word not in {"tool", "spare", "with"}:
            rest.append(tokens[index])
            index += 1
            continue
        key = {"tool": "toolChoice", "spare": "spare", "with": "enchantment"}[word]
        if key in found or index + 1 >= len(tokens):
            raise CommandSyntaxError(ENCHANTMENT_USAGE if word == "with" else TOOL_USAGE)
        value = tokens[index + 1]
        if word == "tool":
            found[key] = "best" if value.lower() == "best" else _item(value)
        elif word == "spare":
            found[key] = _spare(value)
        else:
            found[key] = _enchantment(value)
        index += 2
    if "enchantment" in found and found.get("toolChoice") != "best":
        raise CommandSyntaxError(ENCHANTMENT_USAGE)
    if "spare" in found and "toolChoice" not in found:
        raise CommandSyntaxError("spare keeps worn tools only with tool; use destroy ... tool best spare <uses>")
    return found, rest
DESTROY_SINGLE_BLOCK = "destroy for <ticks> and count <blocks> run continuous mining; one block has no duration"


def _action(name: str, action: str, remaining: list[str]) -> BotCommand:
    """Parse ``[once|continuous|stop]`` plus ``interval``/``hold``/``for`` clauses.

    ``for`` is how long the input keeps going, so it implies continuous when no
    mode is given and is rejected with once. ``hold`` (use only) presses use for
    that many ticks per trigger, then releases. Clauses may appear in any order.
    """
    hold = " [hold <ticks>] [count <n>]" if action == "use" else " [count <n>]"
    usage = "{action} accepts [once|continuous|interval <ticks>|stop]{hold} [for <ticks>]"
    tokens = [value.lower() for value in remaining]
    mode = tokens.pop(0) if tokens and tokens[0] in {"once", "continuous", "stop"} else None
    parameters: dict[str, object] = {}
    while tokens:
        clause = tokens.pop(0)
        if clause not in TICK_CLAUSES or (clause == "hold" and action != "use"):
            raise CommandSyntaxError(usage, action=action, hold=hold)
        key, label = TICK_CLAUSES[clause]
        if key in parameters or not tokens:
            raise CommandSyntaxError(usage, action=action, hold=hold)
        parameters[key] = _ticks(tokens.pop(0), label)
    if mode == "stop" and parameters:
        raise CommandSyntaxError("{action} stop takes no ticks", action=action)
    if "intervalTicks" in parameters:
        if mode is not None:
            raise CommandSyntaxError("{action} interval replaces once/continuous", action=action)
        mode = "interval"
    elif mode is None:
        mode = "continuous" if "durationTicks" in parameters else "once"
    if mode == "once" and "durationTicks" in parameters:
        raise CommandSyntaxError(
            "{action} once runs one time; use continuous or interval with for <ticks>", action=action
        )
    if parameters.get("intervalTicks", math.inf) <= parameters.get("holdTicks", 0):
        raise CommandSyntaxError("Use interval must be longer than hold")
    return BotCommand("action", name, {"action": action, "mode": mode, **parameters})


def _teleport(name: str, tokens: list[str]) -> BotCommand:
    if not tokens:
        raise CommandSyntaxError("Teleport requires a player or destination")
    dimension = None
    if tokens[0].lower() == "in":
        if len(tokens) < 5:
            raise CommandSyntaxError("Teleport dimension syntax: in <dimension> <x> <y> <z>")
        dimension, tokens = tokens[1], tokens[2:]
    if len(tokens) == 1:
        return BotCommand("teleport", name, {"target": tokens[0]})
    destination, remaining = _position(tokens)
    bare = bool(remaining) and remaining[0].lower() not in PLACEMENT_CLAUSES
    if bare:
        # The angles tp has always taken without a word; `facing <yaw> <pitch>` says the same, as in spawn.
        if len(remaining) < 2:
            raise CommandSyntaxError("Invalid teleport suffix")
        destination["rotation"] = [_number(remaining[0], "yaw"), _number(remaining[1], "pitch")]
        remaining = remaining[2:]
    # The same clauses as spawn, so the dimension may also follow the destination.
    clauses = _placement_clauses(remaining, "Invalid teleport suffix", once=True)
    if bare and any(key in clauses for key in FACING_KEYS):
        raise CommandSyntaxError("Invalid teleport suffix")
    if dimension and "dimension" in clauses:
        raise CommandSyntaxError("Give the dimension once: in <dimension>")
    if dimension:
        destination["dimension"] = dimension
    return BotCommand("teleport", name, {**destination, **clauses})


def _help_topic(raw: str) -> BotCommand:
    token = raw.lower()
    if token == "advanced":
        # Unadvertised compatibility alias for the retired dense help mode.
        return BotCommand("help", parameters={"page": len(HELP_PAGES)})
    if token.isdigit():
        page = int(token)
        if 1 <= page <= len(HELP_PAGES):
            return BotCommand("help", parameters={"page": page})
        raise CommandSyntaxError("Help page must be from 1 to {total}", total=len(HELP_PAGES))
    key = HELP_TOPIC_ALIASES.get(token, token)
    if key in HELP_TOPICS:
        return BotCommand("help", parameters={"topic": key})
    raise CommandSyntaxError("Unknown help topic '{topic}'. Use /bot help <page> or /bot help <command>", topic=raw)


def parse_command(arguments: list[str]) -> BotCommand:
    tokens = _tokens(arguments)
    if not tokens:
        return BotCommand("menu", parameters={"default": True})
    first = tokens[0].lower()
    if first == "ping" and len(tokens) == 1:
        return BotCommand("ping")
    if first == "help":
        if len(tokens) == 1:
            return BotCommand("help", parameters={"page": 1})
        if len(tokens) == 2:
            return _help_topic(tokens[1])
        raise CommandSyntaxError("Use /bot help <page> or /bot help <command>")
    if first == "list" and len(tokens) == 1:
        return BotCommand("list")
    if first == "menu" and len(tokens) == 1:
        return BotCommand("menu")
    if len(tokens) == 1:
        # A bare target opens its menu, matching `/bot` and `/bot menu` for the
        # list. Group targets reach this parser too (`/bot #miners`).
        return BotCommand("menu", tokens[0])
    if len(tokens) < 2:
        raise CommandSyntaxError("Expected /bot <name> <action>")
    name, operation, remaining = tokens[0], tokens[1].lower(), tokens[2:]
    operation = ALIASES.get(operation, operation)
    if operation not in OPERATIONS:
        raise CommandSyntaxError("Unknown or invalid Bot action: {operation}", operation=operation)
    if operation in {
        "status", "inventory", "entities", "entity", "target", "resume", "reconnect", "despawn", "forget", "stop",
        "menu", "dismount",
    } and not remaining:
        return BotCommand(operation, name)
    if operation == "entities":
        return BotCommand(operation, name, _entity_listing(remaining))
    if operation == "spawn":
        if not remaining:
            return BotCommand(operation, name)
        if remaining[0].lower() == "at":
            if len(remaining) == 2:
                # One word after `at` is a player, as in `tp <player>`.
                return BotCommand(operation, name, {"target": remaining[1]})
            return BotCommand(operation, name, _placement(remaining[1:]))
        if remaining[0].lower() == "in" and len(remaining) > 2 and remaining[2].lower() == "at":
            # The dimension may also lead, as in tp.
            placement = _placement(remaining[3:])
            if "dimension" in placement:
                raise CommandSyntaxError("Give the dimension once: in <dimension>")
            return BotCommand(operation, name, {**placement, "dimension": remaining[1]})
        raise CommandSyntaxError("Spawn accepts no arguments or: at <player>, at <x> <y> <z> ...")
    if operation == "rename" and len(remaining) == 1:
        return BotCommand(operation, name, {"newName": remaining[0]})
    if operation == "owner" and len(remaining) == 1:
        return BotCommand(operation, name, {"gamertag": remaining[0]})
    if operation == "visibility":
        if len(remaining) != 1 or remaining[0].lower() not in VISIBILITIES:
            raise CommandSyntaxError("Use visibility shared or visibility private")
        return BotCommand(operation, name, {"visibility": remaining[0].lower()})
    if operation == "tp":
        return _teleport(name, remaining)
    if operation == "goto":
        if len(remaining) == 1:
            return BotCommand("goto", name, {"target": remaining[0]})
        if len(remaining) == 3:
            coordinates, unused = _position(remaining)
            assert not unused
            return BotCommand("goto", name, coordinates)
        raise CommandSyntaxError("Use goto <player> or goto <x> <y> <z>")
    if operation == "move" and remaining and remaining[0].lower() in {"forward", "backward", "left", "right", "stop"}:
        direction = remaining[0].lower()
        if len(remaining) == 1:
            return BotCommand(operation, name, {"direction": direction})
        if len(remaining) == 3 and remaining[1].lower() == "for" and direction != "stop":
            duration = _ticks(remaining[2], Text("Duration"))
            return BotCommand(operation, name, {"direction": direction, "durationTicks": duration})
        raise CommandSyntaxError("move accepts forward|backward|left|right [for <ticks>], or stop")
    if operation == "look" and len(remaining) == 2 and remaining[0].lower() == "at":
        # One word after `at` is who to look at: `@<type|id|nearest>` an entity, anything else a player.
        if remaining[1].startswith("@"):
            return BotCommand(operation, name, _entity_selector(remaining[1][1:]))
        return BotCommand(operation, name, {"targetPlayer": remaining[1]})
    if operation == "look" and len(remaining) == 2:
        return BotCommand(
            operation,
            name,
            {"yaw": _number(remaining[0], "yaw"), "pitch": _number(remaining[1], "pitch")},
        )
    if operation == "look" and len(remaining) == 4 and remaining[0].lower() == "at":
        return BotCommand(operation, name, {"targetCoordinates": [_coordinate(value) for value in remaining[1:]]})
    if operation == "swap":
        if len(remaining) != 2:
            raise CommandSyntaxError("Use swap <a> <b>")
        if any(not re.fullmatch(r"[1-9]|[12][0-9]|3[0-6]", value) for value in remaining):
            raise CommandSyntaxError("Inventory slots must be from 1 to 36")
        a, b = map(int, remaining)
        if a == b:
            raise CommandSyntaxError("Swap requires two different slots")
        return BotCommand(operation, name, {"a": a, "b": b})
    if operation in {"container", "take", "put"}:
        return _container_command(name, operation, remaining)
    if operation == "recipe":
        if len(remaining) != 1:
            raise CommandSyntaxError(RECIPE_USAGE)
        return BotCommand(operation, name, {"item": _item(remaining[0])})
    if operation == "craft":
        return _craft_command(name, remaining)
    if operation == "hold" and remaining and remaining[0].lower() == "best":
        parameters = {"best": True}
        tokens = remaining[1:]
        while tokens:
            clause = tokens.pop(0).lower()
            key = {"for": "blockType", "spare": "spare", "with": "enchantment"}.get(clause)
            if key is None or key in parameters or not tokens:
                raise CommandSyntaxError(HOLD_BEST_USAGE)
            value = tokens.pop(0)
            if key == "blockType":
                parameters[key] = _block_type(value)
            elif key == "spare":
                parameters[key] = _spare(value)
            else:
                parameters[key] = _enchantment(value)
        return BotCommand(operation, name, parameters)
    if operation == "hold":
        if any(token.lower() == "with" for token in remaining):
            raise CommandSyntaxError(ENCHANTMENT_USAGE)
        if len(remaining) != 1:
            raise CommandSyntaxError("Use hold <item>")
        item = remaining[0].lower()  # identifiers fold case, as block and entity types do
        if not re.fullmatch(r"(?:minecraft:)?[a-z0-9_./-]+", item):
            raise CommandSyntaxError("Invalid hold item identifier")
        return BotCommand(operation, name, {"item": item})
    if operation == "hotbar" and not remaining:
        return BotCommand(operation, name)
    if operation == "hotbar" and len(remaining) == 1:
        try:
            slot = int(remaining[0])
        except ValueError as error:
            raise CommandSyntaxError("Hotbar slot must be an integer from 1 to 9") from error
        if not 1 <= slot <= 9:
            raise CommandSyntaxError("Hotbar slot must be from 1 to 9")
        return BotCommand(operation, name, {"slot": slot})
    if operation == "radius":
        if not remaining:
            return BotCommand(operation, name)
        if len(remaining) != 1:
            raise CommandSyntaxError("radius accepts an integer from 2 to 32, or default")
        if remaining[0].lower() == "default":
            return BotCommand(operation, name, {"value": "default"})
        try:
            radius = int(remaining[0])
        except ValueError as error:
            raise CommandSyntaxError("radius accepts an integer from 2 to 32, or default") from error
        if not 2 <= radius <= 32:
            raise CommandSyntaxError("Chunk radius must be from 2 to 32")
        return BotCommand(operation, name, {"value": radius})
    if operation == "block":
        if len(remaining) != 3:
            raise CommandSyntaxError("Use block <x> <y> <z>")
        position, unused = _position(remaining)
        assert not unused
        return BotCommand(operation, name, position)
    if operation == "blocks":
        if any(token.lower() in {"radius", "at"} for token in remaining[1:]):
            raise CommandSyntaxError(BLOCKS_REMOVED)
        area, tokens = _take_area(remaining)
        if not tokens:
            raise CommandSyntaxError(BLOCKS_USAGE)
        block_type = tokens.pop(0).lower()
        block_type = block_type if ":" in block_type else f"minecraft:{block_type}"
        if not re.fullmatch(r"[a-z0-9_.-]+:[a-z0-9_./-]+", block_type):
            raise CommandSyntaxError("Invalid block type")
        parameters = {"type": block_type, "limit": 10}
        if tokens:
            if len(tokens) != 2 or tokens[0].lower() != "limit":
                raise CommandSyntaxError(BLOCKS_USAGE)
            value = tokens[1]
            if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 64:
                raise CommandSyntaxError("{clause} must be an integer from {low} to {high}",
                                         clause="limit", low=1, high=64)
            parameters["limit"] = int(value)
        if area is not None:
            parameters["area"] = area
        return BotCommand(operation, name, parameters)
    if operation == "destroy":
        # tool picks the item per block; it rides on every form that breaks something.
        choice, rest = _take_tool(remaining)
        if choice:
            command = parse_command([name, operation, *rest])
            if command.parameters.get("mode") == "stop":
                raise CommandSyntaxError("destroy stop ends mining; tool goes with a destroy that breaks blocks")
            return BotCommand(operation, command.name, {**command.parameters, **choice})
    if operation in {"destroy", "interact"}:
        # within/except narrow the blocks a typed target or a continuous loop may pick (BOT-027).
        area, rest = _take_area(remaining)
        if area is not None:
            return _with_area(parse_command([name, operation, *rest]), area)
    # Like tp, the argument shape picks the target: one token is an entity,
    # coordinates and a face are a block.
    # attack, destroy and interact share target forms: nothing is the crosshair,
    # `<x> <y> <z> [face]` a block, a bare type the nearest visible block and
    # `@<type|id|nearest>` an entity.
    if operation == "entity" and len(remaining) == 1:
        if not remaining[0].startswith("@"):
            raise CommandSyntaxError("Use entity @<type|id|nearest>")
        return BotCommand(operation, name, _entity_selector(remaining[0][1:]))
    if operation in {"attack", "interact"} and remaining and remaining[0].startswith("@"):
        return _targeted_action(name, operation, remaining)
    if operation == "interact":
        return _block_interaction(name, remaining)
    if operation == "destroy":
        modes = [value.lower() for value in remaining]
        if not remaining or modes == ["once"]:
            return BotCommand(operation, name)
        if len(remaining) == 1 and remaining[0].startswith("@"):
            raise CommandSyntaxError("destroy breaks blocks; use attack @<entity>")
        if modes[0] not in {"once", "continuous", "stop", "interval", *DESTROY_CLAUSES} and not (
                len(remaining) in {3, 4} and _is_coordinate(remaining[0])):
            block_type = _block_type(remaining[0])
            if len(remaining) == 1:
                return BotCommand(operation, name, {"blockType": block_type})
            if modes[1:] == ["once"]:
                return BotCommand(operation, name, {"blockType": block_type})
            if modes[1:] == ["stop"]:
                # Like attack @<entity> stop: the target only says which command is ending.
                return BotCommand(operation, name, {"mode": "stop"})
            loop = parse_command([name, "destroy", *remaining[1:]])
            if loop.parameters.get("mode") != "continuous":
                raise CommandSyntaxError(
                    "Use destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>]")
            return BotCommand(operation, name, {**loop.parameters, "blockType": block_type})
        if modes in (["continuous"], ["stop"]):
            return BotCommand(operation, name, {"mode": modes[0]})
        if modes and modes[0] == "interval":
            raise CommandSyntaxError(
                "destroy has no interval mode; destroy continuous waits for the next block automatically"
            )
        # for and count limit continuous mining; both imply it without a mode.
        tokens = list(remaining)
        mode = tokens.pop(0).lower() if tokens[0].lower() in {"once", "continuous", "stop"} else None
        parameters: dict[str, object] = {}
        while tokens and tokens[0].lower() in DESTROY_CLAUSES:
            key, label, measure = DESTROY_CLAUSES[tokens.pop(0).lower()]
            if key in parameters or not tokens or tokens[0].lower() in DESTROY_CLAUSES:
                raise CommandSyntaxError(DESTROY_USAGE)
            parameters[key] = measure(tokens.pop(0), label)
        if parameters:
            if mode not in (None, "continuous"):
                raise CommandSyntaxError(DESTROY_SINGLE_BLOCK)
            if tokens:
                raise CommandSyntaxError(DESTROY_USAGE)
            return BotCommand(operation, name, {"mode": "continuous", **parameters})
        # Coordinates are their own command shape: a leading mode word must not
        # turn `stop 1 64 2` into a single-block break.
        if mode is None and len(tokens) in {3, 4} and not any(value.lower() in DESTROY_CLAUSES for value in tokens):
            target, unused = _position(tokens[:3])
            assert not unused
            if len(tokens) == 4:
                if tokens[3].lower() not in BLOCK_FACES:
                    raise CommandSyntaxError("Invalid block face")
                target["face"] = BLOCK_FACES[tokens[3].lower()]
            return BotCommand(operation, name, target)
        if any(value.lower() in DESTROY_CLAUSES for value in tokens):
            raise CommandSyntaxError(DESTROY_SINGLE_BLOCK)
        raise CommandSyntaxError(DESTROY_USAGE)
    if operation == "drop":
        # stack, all, slot names and item identifiers fold case, as block and entity types do.
        selector = remaining[0].lower() if remaining else ""
        if not remaining or (selector == "stack" and len(remaining) == 1):
            return BotCommand(operation, name, {"stack": bool(remaining)})
        if len(remaining) > 2:
            raise CommandSyntaxError("Use drop [stack|all|<slot>|<item> [count]]")
        slots = {str(slot) for slot in range(1, 37)} | {"offhand", "head", "chest", "legs", "feet"}
        if selector in slots or selector == "all":
            if len(remaining) != 1:
                raise CommandSyntaxError("A slot or all does not accept a count")
            return BotCommand(operation, name, {"selector": selector})
        if selector == "stack":
            raise CommandSyntaxError("A slot or all does not accept a count")
        if selector.isascii() and selector.isdecimal():
            # `drop 0` or `drop 37` is a slot typo, never an item called "0".
            raise CommandSyntaxError("Drop slots are 1 to 36, offhand, head, chest, legs or feet")
        item = selector if ":" in selector else f"minecraft:{selector}"
        if not re.fullmatch(r"minecraft:[a-z0-9_./-]+", item):
            raise CommandSyntaxError("Invalid drop item identifier")
        parameters = {"selector": item}
        if len(remaining) == 2:
            token = remaining[1]
            if not token.isascii() or not token.isdecimal() or len(token) > 5 or not 1 <= int(token) <= 10455:
                raise CommandSyntaxError("Drop count must be an integer from 1 to 10455")
            parameters["count"] = int(token)
        return BotCommand(operation, name, parameters)
    if operation in {"jump", "attack"}:
        return _counted_action(name, operation, remaining)
    if operation == "use":
        return _use(name, remaining)
    if operation in {"sprint", "sneak"} and len(remaining) == 1 and remaining[0].lower() in {"on", "off"}:
        return BotCommand("flag", name, {"flag": operation, "value": remaining[0].lower() == "on"})
    raise CommandSyntaxError("Unknown or invalid Bot action: {operation}", operation=operation)


class BotCommandService:
    """Execute parsed commands against transport and world adapters."""

    def __init__(self, control=None, world=None, limits=None, capacity=None, ownership=None,
                 resolve_owner=None) -> None:
        self.control = control
        self.world = world
        # Bot and Group owners (BOT-024 4a); None disables recording.
        self.ownership: OwnershipStore | None = ownership
        # The adapter's 4c GamerTag -> (owner key, display name) lookup for the console's owner command.
        self.resolve_owner = resolve_owner
        # Slot budget: `capacity(bot_ids)` returns (max_players, humans_online).
        # Without it (tests, unusual embeddings) no seat check is applied.
        self.limits = limits if limits is not None else BotLimits()
        self.capacity = capacity
        # Shared by the command worker and the mining poll worker. Entries are
        # (name, identity, loopId, source, position): a continuous loop has a
        # loopId; a single-block job has loopId None and is watched only to
        # report an abnormal end. Entries are replaced, never mutated, so
        # identity checks detect a newer loop or job.
        self._mining_loops = {}
        self._mining_lock = threading.Lock()
        # Consecutive polls that could not reach the runtime, per loop entry.
        self._mining_unreachable = {}
        # Consecutive polls a loop found nothing to break, per loop entry.
        self._mining_waiting = {}
        # `destroy continuous ... tool`: (loop entry, spare, item or None for the best, enchantment) by loop key;
        # each new block gets its tool.
        self._mining_tools = {}
        # Repeating targeted inputs the poll worker follows, by (Bot name, channel). Entries are
        # (name, identity, channel, job, source, target, area, label). A `target` is what an interact job
        # clicks each time (crosshair, coordinates or a block type): the worker resolves it in the
        # world and supplies the click, and renews the job's runtime lease. None marks an
        # @entity repeat, which the runtime aims by itself and is followed only to say once that
        # it is waiting. `label` is the target as typed. Entries are replaced, never mutated, like
        # the mining loops.
        self._input_watches = {}
        # (identityId, channel) -> (Bot name, job id, starter): who keeps each input running, so it ends with
        # their permission. A channel is move, an action, or the sprint or sneak flag (which has no job id).
        self._input_owners = {}
        # endbotd's record of running jobs, for the job.finished event kind: started(), superseding(),
        # finished() and finish() (endbotd.runtime_kinds). None where nothing raises occurrences.
        self.jobs = None
        # Per watch entry: consecutive polls without a click, then whether its notice was sent.
        self._input_waiting = {}
        self._input_polls = 0

    def check_seat(self, name: str) -> None:
        """Refuse a new Bot session that would take a slot kept for players.

        Counts online/connecting Bots (excluding the addressed one) plus online
        humans, so a Group or script spawn fails per member instead of filling
        the server. Existing Bots are never despawned here; the budget applies
        to new sessions only.
        """
        limits, capacity, control = self.limits, self.capacity, self.control
        if capacity is None or control is None or not limits.enabled:
            return
        profiles = bot_profiles(control)
        addressed = name.casefold()
        identity = ""
        for profile in profiles:
            if str(profile.get("name", "")).casefold() == addressed:
                identity = str(profile.get("identityId", ""))
                break
        active = sum(
            1
            for profile in profiles
            if str(profile.get("identityId", "")) != identity
            and profile.get("connectionState") in ACTIVE_BOT_STATES
        )
        if limits.max_bots > 0 and active + 1 > limits.max_bots:
            raise LocalizedError(
                "Bot limit reached: {bots} online or connecting, max-bots is {limit}",
                bots=active,
                limit=limits.max_bots,
            )
        bot_ids = frozenset(str(profile["identityId"]) for profile in profiles if profile.get("identityId"))
        max_players, humans = capacity(bot_ids)
        room = max_players - limits.reserved_player_slots
        if room <= 0:
            raise LocalizedError(
                "No Bot can join: all {players} slots are kept for players (reserved-player-slots = {reserved})",
                players=max_players,
                reserved=limits.reserved_player_slots,
            )
        used = active + humans
        if used + 1 > room:
            raise LocalizedError(
                "No free slot for another Bot: {used} of {players} slots in use, {reserved} kept for players",
                used=used,
                players=max_players,
                reserved=limits.reserved_player_slots,
            )

    def _settle_pending_spawn(self, control, name: str, spawn_error: BaseException) -> None:
        """Resolve what a failed spawn answer proves; leave transport uncertainty for start-up reconciliation."""
        # A structured runtime error means the spawn dispatch completed. A connection or protocol failure does not:
        # the runtime may still be about to create the profile, so only start-up can resolve that uncertainty safely.
        definitive = (isinstance(spawn_error, RuntimeControlError)
                      and spawn_error.code not in {"unavailable", "protocol"})
        try:
            profile = control.request("status", name=name)
        except RuntimeControlError as error:
            if definitive and error.code == "not_found":
                self.ownership.drop_pending_bot(name)
            return
        except (RuntimeError, ValueError, OSError):
            return
        try:
            self.ownership.finalize_pending_bot(name, profile["identityId"])
        except (RuntimeError, ValueError, OSError):
            pass  # The still-pending intent is retried by the next spawn or at endbotd start.

    def _undo_spawn(self, control, created: dict, sender) -> bool:
        """Remove a Bot this spawn has just created; one that cannot be removed stays its creator's."""
        name, identity = created["name"], created["identityId"]
        self.ownership.hold("bots", identity, sender)
        try:
            control.request("despawn", name=name)
            control.request("forget", name=name)
        except (RuntimeError, ValueError, OSError) as error:
            LOGGER.error("Endbot could not remove the new Bot %s, whose owner is not saved: %s", name, error)
            return False
        self.ownership.forget("bots", identity)
        return True

    def check_controller_limit(self, sender) -> None:
        """Refuse a new Bot when its owner already owns the per-controller limit.

        Only new profiles are checked; reconnecting an existing Bot is never
        limited. Unowned Bots and the console never count.
        """
        limit, ownership = self.limits.max_bots_per_controller, self.ownership
        if limit <= 0 or ownership is None:
            return
        owner = owner_key(sender)
        if owner is None:
            return
        count = ownership.count("bots", owner)
        if count >= limit:
            raise ControllerLimitReached(
                "You own {count} Bots, the most a controller may own on this server ({limit}); forget one first",
                count=count,
                limit=limit,
            )

    def poll_mining(self, authorize) -> list:
        """Renew/retarget loops; return job Events for their principals.

        Events cover abnormal ends and a loop that has started waiting for a
        target. Commanded stops already replied, and each successfully broken
        block would be far too chatty. One world call retargets every loop that
        needs one this poll.
        """
        notices = []
        with self._mining_lock:
            loops = tuple(self._mining_loops.items())
        # Phase one checks every loop and collects the retargets, so the server
        # thread runs all of their raycasts in one task instead of one per loop.
        requests = []
        pending = []
        for key, entry in loops:
            name, identity, loop_id, source, position, area = entry
            try:
                if not authorize(source):
                    if self._end_mining_loop(key, entry):
                        notices.append(self._mining_notice(entry, "warning", "control permission revoked"))
                    continue
                if (self.ownership is not None and owner_key(source) is not None
                        and not self.ownership.visible_to("bots", identity, source)):
                    # The owner made the Bot private while this loop ran: it is no longer this player's to drive.
                    if self._end_mining_loop(key, entry):
                        notices.append(self._mining_notice(entry, "warning", "the Bot became private"))
                    continue
                status = self.control.request("status", name=name)
                self._mining_unreachable.pop(key, None)  # reached the runtime again
                mining = status.get("mining") or {}
                if status["identityId"] != identity:
                    if self._take_mining_loop(key, entry):
                        notices.append(self._mining_notice(entry, "warning", "Bot was renamed or removed"))
                    continue
                if loop_id is None:
                    reason = self._single_mining_end(status, mining, position)
                elif mining.get("loopId") != loop_id:
                    reason = self._mining_end_reason(status, mining)
                else:
                    request = None
                    if mining.get("state") != "active":
                        request = len(requests)
                        requests.append({"identityId": identity, "blockType": position or None,
                                         **({"area": area} if area is not None else {})})
                    pending.append((key, entry, mining, request, status.get("selectedHotbarSlot")))
                    continue
                if reason is False:
                    continue  # still breaking
                if self._take_mining_loop(key, entry) and reason:
                    if reason is BLOCK_BROKEN:
                        # The command's reply said what it would break, so chat has no more to hear.
                        if self.jobs is not None:
                            self.jobs.finish(name, "mining", "completed")
                        continue
                    level = "info" if reason in EXPECTED_MINING_ENDS else "warning"
                    notices.append(self._mining_notice(entry, level, reason))
            except RuntimeControlError as error:
                # Windows loopback can refuse a fresh connection (WinError 10048)
                # under rapid reconnects. Retry for about one runtime lease
                # (200 ticks = 50 polls) before giving up on the runtime.
                if error.code == "unavailable" and self._unreachable(key, entry) < UNREACHABLE_POLL_LIMIT:
                    continue
                if self._end_mining_loop(key, entry):
                    notices.append(self._mining_notice(entry, "warning", error))
            except (RuntimeError, ValueError) as error:
                if self._end_mining_loop(key, entry):
                    notices.append(self._mining_notice(entry, "warning", error))
        # Phase two: one call for every loop that needs a target. A failure of
        # the call itself is repeated for each of them below, as their own call.
        results, failure = None, None
        if requests:
            try:
                results = self.world.resolve_mining_batch(requests)
            except Exception as error:  # noqa: BLE001 - repeated per loop in phase three
                failure = error
            else:
                if not isinstance(results, list) or len(results) != len(requests):
                    results, failure = None, RuntimeError(MINING_BATCH_RESULT_ERROR)
        # Phase three finishes in the original loop order, with the same
        # per-loop try/except as a single retarget had.
        for key, entry, mining, request, held in pending:
            name, identity, loop_id, source, _, _ = entry
            try:
                if request is None:
                    target = None
                elif failure is not None:
                    raise failure
                else:
                    item = results[request]
                    if not isinstance(item, dict):
                        raise RuntimeError(MINING_BATCH_RESULT_ERROR)
                    if "error" in item:
                        raise error_from_wire(item["error"])
                    target = item.get("target")
                with self._mining_lock:
                    tool = self._mining_tools.get(key)
                if target and tool is not None and tool[0] is entry:
                    # tool: the item for this block is held before the runtime starts breaking it.
                    self._hold_best(self.control, name, identity, held, target["blockName"], tool[1], tool[2],
                                    enchantment=tool[3])
                waiting = self._continue_mining_loop(name, identity, loop_id, source, mining, target)
                if self._waited(key, entry, waiting) == WAITING_NOTICE_POLLS:
                    notices.append(self._waiting_notice(entry))
            except RuntimeControlError as error:
                # Windows loopback can refuse a fresh connection (WinError 10048)
                # under rapid reconnects. Retry for about one runtime lease
                # (200 ticks = 50 polls) before giving up on the runtime.
                if error.code == "unavailable" and self._unreachable(key, entry) < UNREACHABLE_POLL_LIMIT:
                    continue
                if self._end_mining_loop(key, entry):
                    notices.append(self._mining_notice(entry, "warning", error))
            except (RuntimeError, ValueError) as error:
                if self._end_mining_loop(key, entry):
                    notices.append(self._mining_notice(entry, "warning", error))
        return notices

    def poll_inputs(self, authorize) -> list:
        """Supply the clicks of repeating block interactions; return Events for their principals.

        One world call resolves every click that is due this poll. A job that ended in the
        runtime is forgotten without a notice: it replied when it was stopped, and its end is
        kept in the status. Notices are a job that waits with nothing to click, once per job,
        and a job this worker had to end.
        """
        notices = []
        with self._mining_lock:
            watches = tuple(self._input_watches.items())
        # An entity repeat, or a repeating attack without a target, needs no click. With a world its controller
        # reports the Bot's line of sight on every poll (#306 B3), in one world call for all of them; without one
        # a look a second is enough to see an entity repeat wait.
        self._input_polls += 1
        look = self._input_polls % ENTITY_WATCH_POLLS == 0
        sights = self._entity_sights([entry[1] for _, entry in watches if entry[5] is None])
        requests, pending = [], []
        for key, entry in watches:
            name, identity, channel, job, source, target, area, _ = entry
            visible = sights.get(identity) if target is None else None
            if target is None and visible is None and not look:
                continue
            try:
                if target is not None and not authorize(source):
                    # Each click is resolved for this player, so it ends with their permission.
                    if self._end_input_watch(key, entry, "control permission revoked"):
                        notices.append(self._input_notice(entry, "control permission revoked"))
                    continue
                if (target is not None and self.ownership is not None and owner_key(source) is not None
                        and not self.ownership.visible_to("bots", identity, source)):
                    if self._end_input_watch(key, entry, "the Bot became private"):
                        notices.append(self._input_notice(entry, "the Bot became private"))
                    continue
                if visible is not None:
                    # Renews the job's sight in the runtime; a job without one answers the same way.
                    status = self.control.request("sight", name=name, action=channel, job=job, visible=visible)
                    current = status.get("current") is True
                elif target is None:
                    status = self.control.request("status", name=name)
                    current = self.input_job(status, channel) == job
                else:
                    # Renews the job's lease in the runtime, whether or not a click is due.
                    status = self.control.request("supply", name=name, job=job)
                    current = status.get("current") is True
                self._mining_unreachable.pop(key, None)
                if status["identityId"] != identity or not current:
                    self._take_input_watch(key, entry)
                    continue
                state = ((status.get("inputs") or {}).get("actions") or {}).get(channel) or {}
                if target is None and self.world is not None:
                    # Said once; the watch stays, because the job needs its sight for as long as it runs.
                    if state.get("waiting") and self._input_waiting.get(key, (None,))[0] is not entry:
                        self._input_waiting[key] = (entry, WAITING_NOTICE_POLLS, True)
                        notices.append(self._input_waiting_notice(entry))
                elif target is None:
                    # Said once, then the runtime keeps the job by itself.
                    if state.get("waiting") and self._take_input_watch(key, entry):
                        notices.append(self._input_waiting_notice(entry))
                elif state.get("due"):
                    pending.append((key, entry, len(requests)))
                    requests.append({"identityId": identity, **target, **({"area": area} if area is not None else {})})
            except RuntimeControlError as error:
                if error.code == "unavailable" and self._unreachable(key, entry) < UNREACHABLE_POLL_LIMIT:
                    continue
                # The runtime ends the job itself when its lease runs out.
                if self._take_input_watch(key, entry) and target is not None:
                    self._job_finished(entry, error)
                    notices.append(self._input_notice(entry, error))
            except (RuntimeError, ValueError) as error:
                if self._end_input_watch(key, entry, error if target is not None else None) and target is not None:
                    notices.append(self._input_notice(entry, error))
        results, failure = None, None
        if requests:
            try:
                results = self.world.resolve_interaction_batch(requests)
            except Exception as error:  # noqa: BLE001 - repeated per job below
                failure = error
            else:
                if not isinstance(results, list) or len(results) != len(requests):
                    results, failure = None, RuntimeError("resolve_interaction_batch returned an unexpected result")
        for key, entry, request in pending:
            name, job = entry[0], entry[3]
            try:
                if failure is not None:
                    raise failure
                item = results[request]
                if not isinstance(item, dict):
                    # RuntimeError is what the job's own error handling below expects.
                    raise RuntimeError("resolve_interaction_batch returned an unexpected result")  # noqa: TRY004
                if "error" in item:
                    raise error_from_wire(item["error"])
                click = {kind: item[kind] for kind in ("block", "entity") if item.get(kind) is not None}
                if click:
                    try:
                        self.control.request("supply", name=name, job=job, **click)
                    except RuntimeControlError as error:
                        if error.code in {"unavailable", "protocol", "unauthorized"}:
                            raise
                        # The runtime rechecks reach from its own position and holds one click at a
                        # time. A refused click is tried again on the next poll.
                        click = {}
                if self._input_waited(key, entry, not click) == WAITING_NOTICE_POLLS:
                    notices.append(self._input_waiting_notice(entry))
            except RuntimeControlError as error:
                if error.code == "unavailable" and self._unreachable(key, entry) < UNREACHABLE_POLL_LIMIT:
                    continue
                if self._take_input_watch(key, entry):
                    self._job_finished(entry, error)
                    notices.append(self._input_notice(entry, error))
            except (RuntimeError, ValueError) as error:
                if self._end_input_watch(key, entry, error):
                    notices.append(self._input_notice(entry, error))
        if look:
            # Once a second is soon enough for an input to follow its starter's permission.
            notices.extend(self._end_unpermitted_inputs(authorize))
        return notices

    def _own_input(self, identity, channel, name, job, sender) -> None:
        """Record who started what now runs on a channel; ``job`` is None when nothing does.

        The console's inputs are not recorded: its permission is never revoked and every Bot is visible to it.
        """
        if not isinstance(identity, str):
            return
        source = as_job(sender)
        with self._mining_lock:
            if job is None or owner_key(source) is None:
                self._input_owners.pop((identity, channel), None)
            else:
                self._input_owners[(identity, channel)] = (name, job, source)

    def _end_unpermitted_inputs(self, authorize) -> list:
        """Stop the inputs whose starter lost control permission, or lost sight of the Bot (it became private
        to someone else); return their notices. An input that already ended, or that a later command replaced,
        is only forgotten."""
        from endbot_core.events import Event, reason

        with self._mining_lock:
            owners = tuple(self._input_owners.items())
        notices, allowed = [], {}
        for key, entry in owners:
            (identity, channel), (name, job, source) = key, entry
            try:
                # One question per person and grant: an input from before a revoke and regrant is not the
                # same as one started since.
                who = (owner_key(source), getattr(source, "grant_revision", None))
                if who not in allowed:
                    allowed[who] = bool(authorize(source))
                if not allowed[who]:
                    cause = "control permission revoked"
                elif self.ownership is not None and not self.ownership.visible_to("bots", identity, source):
                    cause = "the Bot became private"
                else:
                    continue
                # A rename keeps the identity, so the Bot is found by it.
                name = next((str(bot["name"]) for bot in bot_profiles(self.control)
                             if bot.get("identityId") == identity), None)
                status = None if name is None else self.control.request("status", name=name)
                inputs = (status or {}).get("inputs") or {}
                running = (status is not None and status.get("identityId") == identity
                           and (bool(inputs.get(channel)) if channel in INPUT_FLAGS
                                else self.input_job(status, channel) == job))
                if running:
                    if channel in INPUT_FLAGS:
                        self.control.request("flag", name=name, flag=channel, value=False)
                    else:
                        if self.jobs is not None:
                            # Before the stop below, which the job's record would read as a command's.
                            self.jobs.finished(identity, channel, job, cause)
                        if channel == "move":
                            self.control.request("move", name=name, direction="stop")
                        elif channel == "goto":
                            self.control.request(
                                "navigate", name=name, expectedIdentityId=identity, mode="stop", job=job,
                            )
                        else:
                            self.control.request("action", name=name, action=channel, mode="stop")
                    notices.append(Event(source, "job.ended", {"bot": name, "job": channel, "reason": reason(cause),
                                                               "occurrence": False}, "warning"))
                with self._mining_lock:
                    if self._input_owners.get(key) is entry:
                        del self._input_owners[key]
            except RuntimeControlError as error:
                if error.code == "not_found":
                    with self._mining_lock:
                        if self._input_owners.get(key) is entry:
                            del self._input_owners[key]
                # Otherwise the record stays: the next look tries again.
            except (RuntimeError, ValueError):
                pass
        return notices

    def _entity_sights(self, identities) -> dict:
        """What each of these Bots can strike now, as ``{identity: [runtime ID, ...]}`` (#306 B3).

        Empty without a world, and when the world cannot answer: the runtime stops trusting a sight list after
        a second, so a repeat then waits, and ends when no report reaches it for its lease.
        """
        identities = list(dict.fromkeys(identities))
        if self.world is None or not identities:
            return {}
        try:
            sights = self.world.entity_sight(identities)
        except Exception:  # noqa: BLE001 - the next poll asks again; the runtime's own lease covers a long gap
            return {}
        if not isinstance(sights, dict):
            return {}
        return {identity: [str(value) for value in visible] for identity, visible in sights.items()
                if isinstance(visible, list)}

    def _entity_sight(self, identity: str) -> list[str]:
        """The runtime IDs this Bot can strike now, for an entity action that starts (#306 B3)."""
        sights = self.world.entity_sight([identity])
        if not isinstance(sights, dict) or not isinstance(sights.get(identity), list):
            raise ValueError("Bot is not present in the world")  # noqa: TRY004 - a refusal, answered as one
        return [str(value) for value in sights[identity]]

    def _watch_input(self, name, identity, channel, job, source, label, target=None, area=None) -> None:
        with self._mining_lock:
            self._input_watches[(name.casefold(), channel)] = (name, identity, channel, job, source, target, area,
                                                               label)

    def _take_input_watch(self, key, entry):
        with self._mining_lock:
            if self._input_watches.get(key) is not entry:
                return None
            self._input_waiting.pop(key, None)
            return self._input_watches.pop(key)

    def _end_input_watch(self, key, entry, cause=None):
        """Forget a watch and stop its job in the runtime, unless a newer job took the channel.

        ``cause`` is why this worker ends it; without one (a clean shutdown) the job ends as stopped.
        """
        entry = self._take_input_watch(key, entry)
        if entry and cause is not None:
            # Before the stop below, which the job's record would read as a command's.
            self._job_finished(entry, cause)
        if entry and entry[5] is not None:
            name, channel, job = entry[0], entry[2], entry[3]
            try:
                if self.input_job(self.control.request("status", name=name), channel) == job:
                    self.control.request("action", name=name, action=channel, mode="stop")
            except (RuntimeError, ValueError):
                pass  # The runtime lease ends a job whose controller is gone.
        return entry

    def _input_waited(self, key, entry, waiting) -> int:
        """Consecutive waiting polls of this watch, counted until its one notice; a click resets them."""
        previous, count, noticed = self._input_waiting.get(key, (None, 0, False))
        if previous is not entry:
            count, noticed = 0, False
        if noticed:
            return 0
        count = count + 1 if waiting else 0
        self._input_waiting[key] = (entry, count, count >= WAITING_NOTICE_POLLS)
        return count

    @staticmethod
    def _input_command(entry) -> str:
        """The command text of a watched job, as its notices name it."""
        return " ".join(part for part in (entry[2], entry[7]) if part)

    def _job_finished(self, entry, cause) -> None:
        """Tell the job record that this worker ended a watched job, with the reason its notice gives."""
        if self.jobs is not None:
            from endbot_core.events import reason, reason_text

            self.jobs.finished(entry[1], entry[2], entry[3], reason_text(reason(cause)))

    @classmethod
    def _input_notice(cls, entry, cause):
        """A warning that the poll worker ended a job, for chat and the log. Its job.finished occurrence is
        raised by the job record (``_job_finished``), which knows the job's kind."""
        from endbot_core.events import Event, reason

        return Event(entry[4], "job.ended", {"bot": entry[0], "job": cls._input_command(entry),
                                             "reason": reason(cause), "occurrence": False}, "warning")

    @classmethod
    def _input_waiting_notice(cls, entry):
        """A one-time job.waiting Event: a repeat that has found nothing to act on."""
        from endbot_core.events import Event

        return Event(entry[4], "job.waiting", {"bot": entry[0], "blockType": None,
                                               "job": cls._input_command(entry)})

    def _interact_loop(self, command: BotCommand, control):
        """A repeating block interaction as its runtime action, plus ``(identity, target, area)`` for the worker.

        ``~`` in coordinates and in an area is fixed against the Bot now, so the job keeps its
        block or its area while the Bot moves.
        """
        if self.world is None:
            raise ValueError("Bot is not present in the world")
        parameters = command.parameters
        identity = control.request("status", name=command.name)["identityId"]
        area = None
        if parameters.get("crosshair"):
            target: dict[str, object] = {"crosshair": True}
        elif "blockType" in parameters:
            target = {"blockType": parameters["blockType"]}
            if "area" in parameters:
                area = self._resolve_area(identity, parameters["area"])
        else:
            block = self.world.block_info(identity, parameters["coordinates"])
            target = {"coordinates": [block["x"], block["y"], block["z"]],
                      **({"face": parameters["face"]} if "face" in parameters else {})}
        repeat = {key: parameters[key] for key in ("mode", "intervalTicks", "durationTicks", "count")
                  if key in parameters}
        supplied = {"supplied": True, "label": _target_text(target) or CROSSHAIR_LABEL}
        return BotCommand("action", command.name, {"action": "interact", **repeat, "target": supplied}), (
            identity, target, area)

    def _resolve_area(self, identity: str, area: dict) -> dict:
        """``area`` with ``~`` fixed against the Bot's BDS position now (BOT-027)."""
        if areas.has_relative(area):
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            return self.world.resolve_area(identity, area)
        try:
            return areas.resolve_area(area, (0.0, 0.0, 0.0))
        except areas.AreaError as error:
            raise CommandSyntaxError(error.template, **error.params) from error

    def _hold_best_reply(self, control, command: BotCommand, lang: str) -> CommandResult:
        status = control.request("status", name=command.name)
        name, identity, held = status["name"], status["identityId"], status.get("selectedHotbarSlot")
        block = command.parameters.get("blockType")
        if block is None:
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            seen = self.world.target(identity)
            if seen.get("kind") != "block":
                raise LocalizedError("No block in sight; use hold best for <block type>")
            block = seen["block"]["type"]
        enchantment = command.parameters.get("enchantment")
        choice = self._hold_best(control, name, identity, held, block, command.parameters.get("spare"),
                                 enchantment=enchantment)
        shown = block.removeprefix("minecraft:") + (
            tr(lang, " with {enchantment}", enchantment=enchantment) if enchantment else "")
        data = {"name": name, "blockType": block, "known": choice is not None}
        if enchantment is not None:
            data["enchantment"] = enchantment
        if choice is None:
            text = tr(lang, "hold best: no break data for {block}; kept the held item", block=shown)
            return CommandResult(True, (reply(text, name),), data=data)
        data.update(slot=choice.slot, item=choice.item, ticks=choice.ticks, drops=choice.drops,
                    changed=not choice.held, selectedHotbarSlot=choice.slot if choice.slot <= 9 else held)
        item = choice.item.removeprefix("minecraft:") if choice.item else Text("empty hand")
        if enchantment is not None and choice.item:
            level = choice.fortune if enchantment == "fortune" else choice.silk_touch
            item = tr(lang, "{item} ({enchantment} {level})", item=item, enchantment=enchantment, level=level)
        text = tr(
            lang,
            "hold best for {block}: {item} in hotbar {slot} is already held (about {ticks} ticks)" if choice.held
            else "hold best for {block}: selected {item} in hotbar {slot} (about {ticks} ticks)" if choice.slot <= 9
            else "hold best for {block}: moved {item} from slot {source} to hotbar {slot} (about {ticks} ticks)",
            block=shown, item=item, slot=data["selectedHotbarSlot"], source=choice.slot, ticks=choice.ticks,
        )
        if not choice.drops:
            text += tr(lang, "; nothing in the inventory makes it drop")
        return CommandResult(True, (reply(text, name),), data=data)

    def _hold_best(self, control, name: str, identity: str, held, block_type: str,
                   spare: int | None = None, only: str | None = None,
                   enchantment: str | None = None) -> tools.Choice | None:
        """Hold what ``tools.choose`` picks for ``block_type`` through the ordinary hotbar select or swap.

        ``only`` narrows the choice to one item. None means Endbot has no break data for the block, and the
        held item stays.
        """
        if self.world is None:
            raise ValueError("Bot is not present in the world")
        if not isinstance(held, int) or not 1 <= held <= 9:
            raise LocalizedError("Bot is not online")
        slots = self.world.inventory(name, identity)["slots"]
        try:
            choice = tools.choose(block_type, slots, held, spare, only, enchantment)
        except LookupError:
            if enchantment is not None:
                raise LocalizedError("nothing with {enchantment} to hold", enchantment=enchantment) from None
            if only is not None:
                item = only.removeprefix("minecraft:")
                if spare is not None and any(entry["name"] == only for entry in slots):
                    raise LocalizedError("Every {item} would drop below {spare} uses left", item=item,
                                         spare=spare) from None
                raise LocalizedError("No {item} in the inventory", item=item) from None
            raise LocalizedError(
                "No item to hold for {block}: every tool would drop below {spare} uses left and the hotbar is full",
                block=block_type.removeprefix("minecraft:"), spare=spare,
            ) from None
        if choice is None or choice.held:
            return choice
        if choice.slot <= 9:
            control.request("hotbar", name=name, slot=choice.slot)
        else:
            # As `hold <item>` does: the main stack trades places with the selected hotbar slot.
            control.request("swap", name=name, a=choice.slot, b=held)
        return choice

    def _use_container(self, command: BotCommand, sender, lang: str, control) -> CommandResult:
        """Open one container, move items for ``take`` and ``put``, and report what is or was there."""
        if self.world is None:
            raise ValueError("Bot is not present in the world")
        parameters = command.parameters
        identity = control.request("status", name=command.name)["identityId"]
        if "blockType" in parameters:
            where = {"coordinates": self._reachable_block(identity, parameters["blockType"], parameters.get("area"),
                                                          container=True)}
        elif "coordinates" in parameters:
            where = {"coordinates": parameters["coordinates"]}
        else:
            seen = self.world.target(identity)
            if seen["kind"] != "block":
                raise LocalizedError("The Bot is not looking at a container")
            where = {"coordinates": [seen["block"][axis] for axis in "xyz"],
                     "face": BLOCK_FACES[seen["block"]["face"]]}
        clicked = self.world.resolve_interaction(identity, where, sender)
        position = clicked["blockPosition"]
        block = str(self.world.block_info(identity, position)["type"])
        move = {}
        if command.operation != "container":
            move = {"move": {"direction": command.operation, "selector": parameters["selector"],
                             **({"count": parameters["count"]} if "count" in parameters else {}),
                             **({"fuel": True} if parameters.get("fuel") else {}),
                             **({"input": True} if parameters.get("input") else {})}}
        result = control.request("container", name=command.name, **clicked, blockName=block, **move)
        found, name, short = result["container"], result["name"], block.removeprefix("minecraft:")
        data = {"name": name, "slots": found["slots"],
                "container": {"type": block, "x": position[0], "y": position[1], "z": position[2],
                              "size": found["size"]}}
        if not move:
            where = " ".join(str(value) for value in position)
            listed = ", ".join(f"{slot['slot']}: {_item_text(slot)}" for slot in found["slots"])
            text = (tr(lang, "{block} at {position}: {items}", block=short, position=where, items=listed) if listed
                    else tr(lang, "{block} at {position} is empty", block=short, position=where))
            return CommandResult(True, (reply(text, name),), data=data)
        taking, asked = command.operation == "take", parameters.get("count")
        moved, reason = found["movedCount"], found.get("reason")
        if not found["available"] or reason is None and asked is not None and moved < asked:
            reason = "missing"
        # What stopped the rest: the side the items come from, the side they go to, the server or the time.
        why = {"missing": "there are no more", "time": "it took too long", "refused": "the server refused the rest",
               "interrupted": "the visit ended early", "slot": "its slot is full or holds another item",
               "full": "the inventory is full" if taking else "the container is full"}.get(reason)
        if not moved:
            if reason == "missing":
                raise MissingItems("Nothing moved: {reason}", reason=Text("there are no such items"))
            error = LocalizedError("Nothing moved: {reason}",
                                   reason=Text("the server refused the items" if reason == "refused" else why))
            error.code = "timeout" if reason == "time" else "conflict"
            raise error
        data.update(moved=found["moved"], count=moved, asked=asked, reason=reason)
        items = ", ".join(f"{entry['item'].removeprefix('minecraft:')} x{entry['count']}" for entry in found["moved"])
        text = tr(lang, "took {items} from {block}" if taking else "put {items} into {block}", items=items, block=short)
        if reason is not None:
            text += " " + (tr(lang, "({reason})", reason=Text(why)) if asked is None else
                           tr(lang, "(asked for {asked}; {reason})", asked=asked, reason=Text(why)))
        return CommandResult(True, (reply(text, name),), data=data)

    def _craft(self, command: BotCommand, sender, lang: str, control) -> CommandResult:
        """Craft in the Bot's own grid, or at the crafting table ``at`` names, and say what was made."""
        parameters = command.parameters
        item, asked = parameters["item"], parameters.get("count")
        ingredient = parameters.get("with")
        request: dict[str, object] = {"item": item, **({"count": asked} if asked is not None else {}),
                                      **({"with": ingredient} if ingredient else {})}
        table = None
        if "blockType" in parameters or "coordinates" in parameters:
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            identity = control.request("status", name=command.name)["identityId"]
            where = {"coordinates": self._reachable_block(identity, parameters["blockType"], parameters.get("area"))
                     if "blockType" in parameters else parameters["coordinates"]}
            clicked = self.world.resolve_interaction(identity, where, sender)
            position = clicked["blockPosition"]
            block = str(self.world.block_info(identity, position)["type"])
            if block != "minecraft:crafting_table":
                error = LocalizedError("{block} is not a crafting table", block=block.removeprefix("minecraft:"))
                error.code = "invalid_argument"
                raise error
            request.update(clicked, blockName=block)
            table = {"type": block, "x": position[0], "y": position[1], "z": position[2]}
        result = control.request("craft", name=command.name, **request)
        found, name, short = result["craft"], result["name"], item.removeprefix("minecraft:")
        made, reason = found["made"], found.get("reason")
        returned = found.get("returned") is not False
        data = {"name": name, "item": item, "made": made, "crafts": found["crafts"], "asked": asked,
                "reason": reason, "returned": returned, **({"craftingTable": table} if table else {})}
        why = {"missing": "the ingredients ran out", "time": "it took too long",
               "refused": "the server refused the rest", "interrupted": "the visit ended early",
               "full": "the inventory is full"}.get(reason)
        if not made:
            if reason == "no_recipe":
                error = LocalizedError("No crafting recipe makes {item}", item=short)
                error.code = "invalid_argument"
            elif reason == "not_an_ingredient":
                error = LocalizedError("No crafting recipe makes {item} with {ingredient}", item=short,
                                       ingredient=ingredient.removeprefix("minecraft:"))
                error.code = "invalid_argument"
            elif reason == "needs_crafting_table":
                error = LocalizedError("{item} needs a crafting table: add at crafting_table", item=short)
                error.code = "invalid_argument"
                # Scripts decide on the untranslated reason, since the message is in the caller's language.
                error.data = {"reason": reason}
            elif reason == "missing":
                takes = ", ".join(
                    (tr(lang, "any {item}", item=entry["item"].removeprefix("any ")) if entry["item"].startswith("any ")
                     else entry["item"]) + f" x{entry['count']}" for entry in found.get("needs", []))
                error = MissingItems("Not enough ingredients for {item}: one craft takes {needs}", item=short,
                                     needs=takes)
            else:
                error = LocalizedError("Nothing was crafted: {reason}",
                                       reason=Text(why or "the server refused the items"))
                error.code = "timeout" if reason == "time" else "conflict"
            raise error
        text = tr(lang, "crafted {item} x{count}", item=short, count=made)
        if reason is not None:
            text += " " + (tr(lang, "({reason})", reason=Text(why)) if asked is None else
                           tr(lang, "(asked for {asked}; {reason})", asked=asked, reason=Text(why)))
        if not returned:
            text += " " + tr(lang, "Some ingredients could not go back into the inventory")
        return CommandResult(True, (reply(text, name),), data=data)

    def _reachable_block(self, identity: str, block_type: str, area: dict | None, *,
                         container: bool = False) -> list[int]:
        """The nearest reachable block of a type, narrowed by an area when one is given.

        ``container`` lets a lit furnace stand for its type; other uses (crafting tables) keep exact ids.
        """
        extra = {"container": True} if container else {}
        if area is None:
            return self.world.reachable_block(identity, block_type, 6.0, **extra)
        return self.world.reachable_block(identity, block_type, 6.0, area=self._resolve_area(identity, area), **extra)

    @staticmethod
    def _mining_notice(entry, level: str, cause):
        """A job.ended Event; ``cause`` is an English reason or an error."""
        from endbot_core.events import Event, reason

        name, _, loop_id, source, _, _ = entry
        return Event(source, "job.ended", {"bot": name, "job": "destroy continuous" if loop_id else "destroy",
                                           "reason": reason(cause)}, level)

    @staticmethod
    def _waiting_notice(entry):
        """A one-time job.waiting Event: nothing in sight, or the runtime refused what was."""
        from endbot_core.events import Event

        name, _, _, source, block_type, _ = entry
        return Event(source, "job.waiting", {"bot": name, "blockType": block_type})

    def _waited(self, key, entry, waiting) -> int:
        """Consecutive waiting polls of this loop entry; any target resets it."""
        previous, count = self._mining_waiting.get(key, (None, 0))
        count = count + 1 if waiting and previous is entry else int(bool(waiting))
        self._mining_waiting[key] = (entry, count)
        return count

    def _unreachable(self, key, entry) -> int:
        previous, count = self._mining_unreachable.get(key, (None, 0))
        count = count + 1 if previous is entry else 1
        self._mining_unreachable[key] = (entry, count)
        return count

    def _continue_mining_loop(self, name, identity, loop_id, source, mining, target=None) -> bool:
        """Renew the loop's lease with a pre-resolved target; True when it has nothing to break."""
        try:
            self.control.request("mine", name=name, mode="continue", loopId=loop_id, **(target or {}))
        except RuntimeControlError as error:
            if not target or error.code in {"unavailable", "protocol", "unauthorized"}:
                raise
            # The runtime rechecks reach/dimension from its own predicted
            # position. A rejected target means nothing is mineable yet:
            # keep the lease and retarget on the next poll.
            self.control.request("mine", name=name, mode="continue", loopId=loop_id)
            return True
        return mining.get("state") != "active" and target is None

    @staticmethod
    def _mining_end_reason(status, mining) -> str | None:
        """Player-facing reason a job ended, or None for a commanded stop."""
        reason = str(mining.get("reason") or "")
        if reason in COMMANDED_MINING_STOPS:
            return None
        if not mining and status.get("connectionState") != "online":
            return "Bot disconnected"
        return str(MINING_REASONS.get(reason, reason or "ended"))

    @classmethod
    def _single_mining_end(cls, status, mining, position):
        """False while the watched block is still breaking; else an end reason."""
        if mining.get("loopId") or list(mining.get("blockPosition") or []) != position:
            return None  # replaced by another mining command
        if mining.get("state") == "active":
            return False
        if mining.get("state") == "completed":
            return BLOCK_BROKEN
        return cls._mining_end_reason(status, mining)

    def _take_mining_loop(self, key, entry=None):
        with self._mining_lock:
            if entry is not None and self._mining_loops.get(key) is not entry:
                return None
            taken = self._mining_loops.pop(key, None)
            if taken is not None and self._mining_tools.get(key, (None,))[0] is taken:
                self._mining_tools.pop(key)
            return taken

    def _end_mining_loop(self, key, entry=None):
        entry = self._take_mining_loop(key, entry)
        if entry and entry[2]:
            name, _, loop_id, _, _, _ = entry
            try:
                self.control.request("mine", name=name, mode="stop", loopId=loop_id)
            except (RuntimeError, ValueError):
                pass  # Runtime lease expiry covers an unreachable control port.
        return entry

    def close(self) -> None:
        with self._mining_lock:
            keys = tuple(self._mining_loops)
            watches = tuple(self._input_watches.items())
        for key in keys:
            self._end_mining_loop(key)
        for key, entry in watches:
            self._end_input_watch(key, entry)

    def execute_operation(self, operation: Operation, sender=None) -> CommandResult:
        """The typed entry: run ``operation`` for the principal ``sender``.

        A malformed operation raises ValueError (or CommandSyntaxError) before
        anything runs; once it is well formed, failures come back as a result,
        exactly as for typed commands. The command grammar stays the semantic
        validator, so both entries accept the same combinations.
        """
        arguments = operation.argv()
        with typed_areas():
            if parse_command(arguments).operation == "help" and operation.op != "help":
                # A Bot called help can never be addressed as text; say so instead of answering with help.
                _assert_not_reserved(operation.target)
            return self.execute(arguments, sender)

    def execute(self, arguments: list[str], sender=None) -> CommandResult:
        """The command-text entry: parse ``arguments``, then run them for ``sender``."""
        command = None
        lang = _language(sender)
        try:
            command = parse_command(arguments)
            return self._execute(command, sender, lang)
        except (CommandSyntaxError, RuntimeError, ValueError) as error:
            detail = localize_error(error, lang)
            if command is not None and command.name:
                operation = command.operation
                if operation in {"action", "flag"}:
                    operation = str(command.parameters[operation])
                name = command.name
                detail = tr(lang, "{operation} failed: {error}", operation=operation, error=detail)
            else:
                name = None
                try:
                    tokens = _tokens(arguments)
                except ValueError:
                    tokens = []
                if len(tokens) >= 2 and tokens[0].lower() != "help":
                    # Syntax errors still name the Bot the operator addressed.
                    name = tokens[0]
            data = getattr(error, "data", None)
            return CommandResult(True, (reply(detail, name, ERROR),), accepted=False, code=error_code(error),
                                 data=data if isinstance(data, dict) else None)

    def owner_check(self, command: BotCommand, sender, identity: str | None = None) -> None:
        """Refuse someone else's private Bot, or an owner-only action on someone else's Bot (4b, S4, S12).

        Every surface reaches a named Bot through here (typed, forms, scripts, Group members), so they all fail
        the same way. ``identity`` is the Bot's profile UUID when the caller has pinned it; otherwise the name is
        looked up. Nothing is refused while nobody owns a Bot, and the console is never refused.
        """
        store = self.ownership
        if (store is None or command.name is None or command.operation in UNOWNED_OPERATIONS
                or command.operation == "owner"  # the console-only check names its own refusal
                or owner_key(sender) is None or not store.has_entries("bots")):
            return
        if identity is None:
            identity = next((str(bot["identityId"]) for bot in bot_profiles(self.control)
                             if bot.get("identityId") and bot["name"].casefold() == command.name.casefold()), None)
            if identity is None:
                return  # No such Bot yet (a new spawn) or the runtime answers not found itself.
        entry = store.get("bots", identity)
        if entry is None:
            return
        owner = entry.owner_name or "?"
        if not store.visible_to("bots", identity, sender):
            raise OwnershipRefused("Bot {name} is private to {owner}", name=command.name, owner=owner)
        if command.operation in OWNER_OPERATIONS and not store.is_owner("bots", identity, sender):
            if command.operation == "visibility":
                raise OwnershipRefused("Only {owner} or the console can change the visibility of Bot {name}",
                                       owner=owner, name=command.name)
            raise OwnershipRefused("Only {owner} or the console can {operation} Bot {name}", owner=owner,
                                   operation=command.operation, name=command.name)

    def _execute(self, command: BotCommand, sender, lang: str = "en", *, control=None,
                 owner_checked: bool = False) -> CommandResult:
        control = self.control if control is None else control
        if not owner_checked:
            self.owner_check(command, sender, getattr(control, "identity", None)
                             or command.parameters.get("identityId"))

        started = {}  # The job a continuing operation left running, for its result's data.

        def say(template: str, bot: str | None = None, /, **params) -> CommandResult:
            return CommandResult(True, (reply(tr(lang, template, **params), bot),), data=started or None)

        def logged(name: str, render) -> CommandResult:
            """A reply also written to the console log, which stays English."""
            return CommandResult(
                True, (reply(render(lang), name),), log_level="info", log_messages=(reply(render("en"), name),),
                data=started or None,
            )

        if command.operation == "ping":
            # Keep the server-side safety probe independent of runtime health.
            return CommandResult(True, (reply("pong"),))
        if command.operation == "help":
            if "topic" in command.parameters:
                return CommandResult(True, help_detail(command.parameters["topic"], lang))
            return CommandResult(True, help_page(int(command.parameters.get("page", 1)), lang))
        if command.operation == "menu" and getattr(sender, "player_id", None) is None:
            if command.parameters.get("default"):
                return CommandResult(True, help_page(1, lang))
            return say("menu is available only to players; use /bot help")
        if command.operation == "inventory":
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            identity = command.parameters.get("identityId")
            if identity is None and control is not None:
                # Pin the Bot profile's UUID, as other commands do, rather than any player with that name.
                identity = control.request("status", name=command.name)["identityId"]
            snapshot = self.world.inventory(command.name, identity)
            data = {"name": snapshot["name"], "slots": snapshot["slots"]}
            entries = [
                f"{tr(lang, slot['slot'])}: {_item_text(slot)}"
                for slot in snapshot["slots"]
            ]
            text = (tr(lang, "inventory: {items}", items=", ".join(entries)) if entries
                    else tr(lang, "inventory is empty"))
            return CommandResult(True, (reply(text, snapshot["name"]),), data=data)
        if self.control is None:
            raise RuntimeError("runtime control is not configured")
        if command.operation == "recipe":
            result = control.request("recipe", name=command.name, **command.parameters)
            data = result["recipe"]
            messages = tuple(reply(line, result["name"]) for line in _recipe_lines(data, lang))
            return CommandResult(True, messages, data=data)
        if command.operation == "visibility":
            status = control.request("status", name=command.name)
            identity, name = status["identityId"], status["name"]
            entry = self.ownership.get("bots", identity) if self.ownership is not None else None
            if entry is None:
                # Unowned Bots stay fully shared (4a); a player could otherwise claim one by making it private.
                raise OwnershipRefused(
                    "Bot {name} has no owner; the console can assign one with /bot {name} owner <GamerTag>",
                    name=name,
                )
            if not self.ownership.is_owner("bots", identity, sender):
                raise OwnershipRefused(
                    "Only {owner} or the console can change the visibility of Bot {name}",
                    owner=entry.owner_name or "?",
                    name=name,
                )
            visibility = command.parameters["visibility"]
            self.ownership.set_visibility("bots", identity, visibility)
            return say("Bot {name} is now {visibility}", name, name=name, visibility=Text(visibility))
        if command.operation == "owner":
            if getattr(sender, "player_id", None) is not None:
                raise OwnershipRefused("Only the console can change owners")
            if self.ownership is None:
                raise LocalizedError("Ownership is unavailable; see the server log")
            status = control.request("status", name=command.name)
            owner, owner_name = owner_for_gamertag(self.resolve_owner, command.parameters["gamertag"])
            self.ownership.set_owner("bots", status["identityId"], owner, owner_name)
            return say("Bot {name} now belongs to {owner}", status["name"], name=status["name"], owner=owner_name)
        if command.operation == "menu":
            if command.name is None:
                return CommandResult(True, data={"menu": "bots", "bots": list(bot_profiles(control))})
            status = control.request("status", name=command.name)
            observed = self.world.observe(status["identityId"]) if self.world else None
            owned = self._owned(status["identityId"], sender)
            summary = self._status_reply(status, observed, lang, owned, goto_reason=self._goto_end_reason(status))
            if reserved(status["name"]):
                summary += "\n" + tr(lang, "{name} is a reserved name; rename this Bot", name=status["name"])
            return CommandResult(True, data={"menu": "bot", "name": status["name"], "status": status,
                                             "observed": observed, "summary": summary, "owned": owned})
        if command.operation == "list":
            bots = bot_profiles(control)
            # Whose each Bot is, and who sees it: a private Bot is listed for everyone and refused when operated.
            owned = [self._owned(bot.get("identityId"), sender) for bot in bots]
            data = {"bots": [{"name": bot["name"], "identityId": bot.get("identityId"),
                              "connectionState": bot["connectionState"],
                              **({} if entry is None else {"owner": entry["owner"], "visibility": entry["visibility"]})}
                             for bot, entry in zip(bots, owned)]}
            if not bots:
                return CommandResult(True, (reply(tr(lang, "no Bot profiles")),), data=data)
            summary = ", ".join(
                f"{bot['name']} {DIM}[{tr(lang, bot['connectionState'])}]"
                f"{'' if entry is None else ' (' + ownership_label(entry, lang) + ')'}"
                f"{' ' + tr(lang, '(reserved name; rename it)') if reserved(bot['name']) else ''}{RESET}"
                for bot, entry in zip(bots, owned)
            )
            return CommandResult(True, (reply(summary),), data=data)
        if command.operation == "status":
            status = control.request("status", name=command.name)
            observed = self.world.observe(status["identityId"]) if self.world else None
            owned = self._owned(status["identityId"], sender)
            goto_reason = self._goto_end_reason(status)
            data = self.script_status(status, observed, goto_reason=goto_reason)
            if owned is not None:
                data.update(owner=owned["owner"], visibility=owned["visibility"])
            return CommandResult(
                True, (self._status_reply(status, observed, lang, owned, goto_reason=goto_reason),), data=data,
            )
        if command.operation == "spawn":
            existing = None
            try:
                existing = control.request("status", name=command.name)
            except RuntimeControlError as error:
                if error.code != "not_found":
                    raise
            # A retry may be the first moment a previously lost spawn answer can be resolved.
            if (existing is not None and self.ownership is not None
                    and self.ownership.finalize_pending_bot(command.name, existing["identityId"])):
                self.owner_check(command, sender, existing["identityId"])
            if existing is None:
                _assert_not_reserved(command.name)  # Existing profiles keep their name.
                self.check_controller_limit(sender)
            # An already active Bot keeps its seat; only a new session is budgeted.
            if existing is None or existing.get("connectionState") not in ACTIVE_BOT_STATES:
                self.check_seat(command.name)
            placement = command.parameters or self.world.default_spawn(sender)
            if placement is not None:
                placement = self.world.resolve_spawn_placement(placement, sender)
            self.world.assert_name_available(command.name, existing.get("identityId") if existing else None)
            pending = False
            if existing is None and self.ownership is not None:
                # The runtime has not chosen the identity yet, so the first write is an intent keyed
                # by the new Bot's name. A crash before finalization is resolved at endbotd start.
                pending = self.ownership.record_pending_bot(command.name, sender)
            try:
                result = control.request("spawn", name=command.name)
            except BaseException as error:
                if pending:
                    self._settle_pending_spawn(control, command.name, error)
                raise
            if result.get("created") and self.ownership is not None:
                try:
                    if pending:
                        self.ownership.finalize_pending_bot(command.name, result["identityId"])
                except (OSError, ValueError):
                    # Without its owner the new Bot would be shared, whatever the default says. If it
                    # cannot be removed either, its still-pending intent attaches it again at start-up.
                    if self._undo_spawn(control, result, sender) and pending:
                        self.ownership.drop_pending_bot(command.name)
                    raise
            elif pending:
                self.ownership.drop_pending_bot(command.name)
            if result.get("created") and not pending and self.ownership is not None:
                # A console create supersedes a stale intent for the name: it must not claim this Bot later.
                self.ownership.drop_pending_bot(command.name)
            if result.get("alreadyOnline"):
                state = result.get("connectionState")
                if state == "connecting":
                    return say("already connecting", result["name"])
                if state == "reconnecting":
                    return say("already reconnecting", result["name"])
                if state == "online":
                    return say("already online", result["name"])
                # Missing or unknown states stay neutral rather than claiming online.
                return say("already active", result["name"])
            verb = Text("created and connecting" if result.get("created") else "connecting")
            if placement is None:
                # Console spawn without coordinates: BDS places the Bot.
                self.world.clear_pending_placement(result["identityId"])
                where = Text("at the world spawn" if result.get("created") else "where it last was")
                return say("{verb} ({where})", result["name"], verb=verb, where=where)
            self.world.queue_spawn_placement(result["identityId"], placement)
            return say(verb, result["name"])
        if command.operation == "teleport":
            status = control.request("status", name=command.name)
            if self.jobs is not None:
                self.jobs.superseding(status["name"], "tp", lambda: status)
            location = self.world.teleport(status["identityId"], command.parameters, sender)
            arrived = (status.get("inputs") or {}).get("teleports")
            if isinstance(arrived, int):
                # The job ends when the Bot has acknowledged one more server teleport.
                started.update(name=status["name"], identityId=status["identityId"],
                               job={"kind": "tp", "id": arrived + 1})
                if self.jobs is not None:
                    self.jobs.started(status["name"], status["identityId"], "tp", arrived + 1)
            return say("teleported to {location}", status["name"], location=location)
        if command.operation == "goto":
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            manager = getattr(self, "goto", None)
            if manager is None:
                raise LocalizedError("goto is unavailable because endbotd navigation orchestration is not running")
            status = control.request("status", name=command.name)
            if self.jobs is not None:
                self.jobs.superseding(status["name"], "goto", lambda: status)
            capabilities = control.request("capabilities")
            if capabilities.get("navigation") is not True:
                raise LocalizedError("goto requires the matching updated Endbot runtime")
            resolved = self.world.resolve_goto(status["identityId"], command.parameters, sender)
            result = control.request(
                "navigate", name=command.name, expectedIdentityId=status["identityId"],
                mode="prepare", timeoutTicks=3600,
            )
            job = self.input_job(result, "goto")
            if result.get("current") is not True or type(job) is not int:
                raise RuntimeError("navigation preparation was not acknowledged")
            started.update(name=result["name"], identityId=result["identityId"],
                           job={"kind": "goto", "id": job})
            if self.jobs is not None:
                self.jobs.started(result["name"], result["identityId"], "goto", job)
            self._own_input(result["identityId"], "goto", result["name"], job, sender)
            manager.start(name=result["name"], identity=result["identityId"], job=job,
                          resolved=resolved, source=as_job(sender), parameters=command.parameters, sender=sender)
            return say("walking; see status for the result", result["name"])
        if command.operation == "radius":
            result = control.request("radius", name=command.name, **command.parameters)
            data = {"name": result["name"], "chunkRadius": result["chunkRadius"],
                    "source": "bot" if result.get("chunkRadiusSource") == "bot" else "default",
                    "serverChunkRadius": result.get("serverChunkRadius")}
            return CommandResult(True, (reply(self._radius_summary(result, lang), result["name"]),), data=data)
        if command.operation == "destroy":
            mode = command.parameters.get("mode")
            area = None
            if mode == "continuous":
                target = {"mode": "start"}  # Runtime IPC name for a continuous loop.
                for limit in ("durationTicks", "blockCount"):
                    if limit in command.parameters:
                        target[limit] = command.parameters[limit]
                if "area" in command.parameters:
                    # ~ resolves now: the loop keeps this area while the Bot moves.
                    status = control.request("status", name=command.name)
                    area = self._resolve_area(status["identityId"], command.parameters["area"])
            elif mode == "stop":
                target = {"mode": "stop"}
            else:
                status = control.request("status", name=command.name)
                parameters = command.parameters
                if "blockType" in parameters:
                    cell = self._reachable_block(status["identityId"], parameters["blockType"],
                                                 parameters.get("area"))
                    parameters = {"coordinates": cell}
                target = self.world.resolve_mining(status["identityId"], parameters, sender)
                choice = command.parameters.get("toolChoice")
                if choice and target:
                    self._hold_best(control, command.name, status["identityId"], status.get("selectedHotbarSlot"),
                                    target["blockName"], command.parameters.get("spare"),
                                    None if choice == "best" else choice,
                                    enchantment=command.parameters.get("enchantment"))
            result = control.request("mine", name=command.name, **target)
            key = command.name.casefold()
            with self._mining_lock:
                self._mining_loops.pop(key, None)
                self._mining_tools.pop(key, None)
                if mode == "continuous":
                    # The block type a typed loop retargets to (None: sight), then its resolved area.
                    self._mining_loops[key] = (
                        result["name"],
                        result["identityId"],
                        result["mining"]["loopId"],
                        as_job(sender),
                        command.parameters.get("blockType"),
                        area,
                    )
                    if "toolChoice" in command.parameters:
                        choice = command.parameters["toolChoice"]
                        self._mining_tools[key] = (self._mining_loops[key], command.parameters.get("spare"),
                                                   None if choice == "best" else choice,
                                                   command.parameters.get("enchantment"))
                elif mode != "stop":
                    self._mining_loops[key] = (
                        result["name"],
                        result["identityId"],
                        None,
                        as_job(sender),
                        list(target["blockPosition"]),
                        None,
                    )
            mining_job = (result.get("mining") or {}).get("job")
            if mode != "stop" and mining_job is not None:
                started.update(name=result["name"], identityId=result["identityId"],
                               job={"kind": "mining", "id": mining_job})
            if mode == "continuous":
                return logged(
                    result["name"],
                    lambda lang: tr(
                        lang,
                        "destroy continuous started{duration}{count}; destroy stop to cancel",
                        duration=(f" {command.parameters['blockType'].removeprefix('minecraft:')}"
                                  if "blockType" in command.parameters else "") + _for_suffix(command.parameters, lang),
                        count=_count_suffix(command.parameters, lang),
                    ),
                )
            if mode == "stop":
                return logged(result["name"], lambda lang: tr(lang, "destroy stopped"))
            position = " ".join(str(value) for value in target["blockPosition"])
            return say(
                "destroying {block} at {position}; see status for the result",
                result["name"],
                block=target["blockName"],
                position=position,
            )
        if command.operation == "entities":
            result = control.request("entities", name=command.name, **command.parameters)
            entities = result["entities"]
            if entities and self.world is not None:
                ids = [entity["runtimeId"] for entity in entities]
                details = self.world.describe_entities(result["identityId"], ids)
                entities = [{**entity, **details.get(entity["runtimeId"], {})} for entity in entities]
            entities = [_entity_view(entity) for entity in entities]
            data = {"name": result["name"], "identityId": result["identityId"], "entities": entities}
            if not entities:
                return CommandResult(True, (reply(tr(lang, "no entities nearby"), result["name"]),), data=data)
            listed = ", ".join(
                f"{entity['type'].removeprefix('minecraft:')} @{entity['runtimeId']} "
                f"{DIM}({entity['distance']}m){RESET}"
                for entity in entities[:ENTITY_REPLY_LIMIT]
            )
            if len(entities) > ENTITY_REPLY_LIMIT:
                # A longer list is for scripts; chat names the nearest and counts the rest.
                listed += f" {DIM}(+{len(entities) - ENTITY_REPLY_LIMIT}){RESET}"
            return CommandResult(True, (reply(tr(lang, "nearby: {entities}", entities=listed), result["name"]),),
                                 data=data)
        if command.operation == "entity":
            selector = {key: command.parameters[key] for key in ("runtimeId", "type") if key in command.parameters}
            result = control.request("entities", name=command.name, **selector)
            entities = result["entities"]
            if not entities:
                raise LocalizedError("No matching entity within 16 blocks")
            entity = _entity_view(entities[0])
            if self.world is not None:
                entity = {**entity, **self.world.describe_entities(result["identityId"], [entity["runtimeId"]]).get(
                    entity["runtimeId"], {})}
            fields = [f"{entity['type'].removeprefix('minecraft:')} @{entity['runtimeId']}",
                      f"{entity['distance']}m"]
            position = entity.get("position")
            if position:
                fields.append(f"{position['x']:.1f} {position['y']:.1f} {position['z']:.1f}")
            if entity.get("health") is not None:
                fields.append(tr(lang, "health {health}/{max}", health=f"{entity['health']:g}",
                                 max=f"{entity['maxHealth']:g}"))
            if entity.get("nameTag"):
                fields.append(tr(lang, "named {name}", name=entity["nameTag"]))
            return CommandResult(True, (reply(f"{DIM} | {RESET}".join(fields), result["name"]),),
                                 data={"name": result["name"], "entity": entity})
        loop, in_crosshair = None, False
        if command.operation == "interact" and command.parameters.get("mode") in {"continuous", "interval"}:
            # A repeating block interaction runs as an interact job in the runtime; poll_inputs clicks for it.
            command, loop = self._interact_loop(command, control)
        if command.operation == "interact" and command.parameters.get("crosshair"):
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            status = control.request("status", name=command.name)
            seen = self.world.target(status["identityId"])
            if seen["kind"] == "entity":
                # The crosshair's own ray found it, so it is not checked again below.
                in_crosshair = True
                command = BotCommand("interact", command.name, {"entity": "id",
                                                                "runtimeId": seen["entity"]["runtimeId"]})
            elif seen["kind"] == "block":
                block = seen["block"]
                command = BotCommand("interact", command.name, {"coordinates": [block["x"], block["y"], block["z"]],
                                                                "face": BLOCK_FACES[block["face"]]})
            else:
                raise LocalizedError("looking at nothing within 6 blocks")
        if command.operation in {"interact", "attack"} and "entity" in command.parameters:
            selector = {key: command.parameters[key] for key in ("runtimeId", "type") if key in command.parameters}
            method = "attackEntity" if command.operation == "attack" else "interactEntity"
            sight = {}
            if self.world is not None and not in_crosshair:
                # A chosen entity needs a line that no filling block stops (#306 B3); the runtime applies the
                # reach and picks the nearest one in sight.
                sight = {"visible": self._entity_sight(control.request("status", name=command.name)["identityId"])}
            try:
                result = control.request(method, name=command.name, **selector, **sight)
            except RuntimeControlError as error:
                if error.code == "blocked":
                    raise blocked_target() from error
                raise
            entity = result["entity"]
            template = ("attack on {entity} @{id} requested" if command.operation == "attack"
                        else "interaction with {entity} @{id} requested")
            return say(template, result["name"], entity=entity["type"].removeprefix("minecraft:"),
                       id=entity["runtimeId"])
        if command.operation == "interact" and "blockType" in command.parameters:
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            status = control.request("status", name=command.name)
            cell = self._reachable_block(status["identityId"], command.parameters["blockType"],
                                         command.parameters.get("area"))
            command = BotCommand("interact", command.name, {"coordinates": cell})
        if command.operation in {"target", "block", "blocks"}:
            if self.world is None:
                raise ValueError("Bot is not present in the world")
            status = control.request("status", name=command.name)
            identity, name = status["identityId"], status["name"]
            if command.operation == "target":
                data = self.world.target(identity)
                if data["kind"] == "block":
                    block = data["block"]
                    text = tr(lang, "looking at {block} at {position} face {face} ({distance}m)",
                              block=block["type"].removeprefix("minecraft:"), face=block["face"],
                              position=f"{block['x']} {block['y']} {block['z']}", distance=data["distance"])
                elif data["kind"] == "entity":
                    entity = data["entity"]
                    data["entity"] = _entity_view(entity)
                    text = tr(lang, "looking at {entity} @{id} ({distance}m)", id=entity["runtimeId"],
                              entity=entity["type"].removeprefix("minecraft:"), distance=data["distance"])
                else:
                    text = tr(lang, "looking at nothing within 6 blocks")
            elif command.operation == "block":
                data = self.world.block_info(identity, command.parameters["coordinates"])
                states = " ".join(f"{key}={value}" for key, value in data["states"].items())
                text = tr(lang, "block at {position}: {block}", position=f"{data['x']} {data['y']} {data['z']}",
                          block=data["type"].removeprefix("minecraft:"))
                if states:
                    text += f" {DIM}[{states}]{RESET}"
                text += f" {DIM}({_reach_text(data, lang)}){RESET}" if "reachable" in data else ""
            else:
                parameters = command.parameters
                area = parameters.get("area")
                found = self.world.find_blocks(identity, parameters["type"], parameters["limit"],
                                               None if area is None else self._resolve_area(identity, area))
                data = {"type": parameters["type"], "blocks": found,
                        **({"area": areas.area_text(area)} if area is not None else {"radius": BLOCKS_RADIUS})}
                block_name = parameters["type"].removeprefix("minecraft:")
                if found:
                    in_reach = tr(lang, "in reach")
                    listed = ", ".join(
                        f"{entry['x']} {entry['y']} {entry['z']} {DIM}({entry['distance']}m"
                        f"{', ' + in_reach if entry.get('reachable') else ''}){RESET}" for entry in found[:10])
                    more = "" if len(found) <= 10 else f" (+{len(found) - 10})"
                    text = tr(lang, "{block}: {positions}", block=block_name, positions=listed) + more
                elif area is not None:
                    text = tr(lang, "no exposed {block} in the area", block=block_name)
                else:
                    text = tr(lang, "no exposed {block} within {radius} blocks", block=block_name,
                              radius=BLOCKS_RADIUS)
            return CommandResult(True, (reply(text, name),), data={"name": name, **data})
        if command.operation in {"container", "take", "put"}:
            return self._use_container(command, sender, lang, control)
        if command.operation == "craft":
            return self._craft(command, sender, lang, control)
        if command.operation == "dismount":
            status = control.request("status", name=command.name)
            vehicle = status.get("vehicle") or {}
            exit_position = (self.world.resolve_dismount(status["identityId"], vehicle.get("runtimeId"))
                             if self.world is not None and vehicle else None)
            result = control.request("dismount", name=command.name,
                                     **({"exit": exit_position} if exit_position else {}))
            return say("dismount from {vehicle} requested", result["name"],
                       vehicle=result["vehicle"]["type"].removeprefix("minecraft:"))
        if command.operation == "interact":
            status = control.request("status", name=command.name)
            interaction = self.world.resolve_interaction(status["identityId"], command.parameters, sender)
            result = control.request("interact", name=command.name, **interaction)
        elif command.operation == "hotbar":
            result = control.request("hotbar", name=command.name, **command.parameters)
            text = tr(lang, "hotbar slot {slot} selected" if command.parameters else "hotbar slot {slot}",
                      slot=result["selectedHotbarSlot"])
            data = {"name": result["name"], "selectedSlot": result["selectedHotbarSlot"]}
            if not command.parameters and self.world is not None:
                try:
                    slots = self.world.inventory(result["name"], result.get("identityId"))["slots"]
                except ValueError:
                    slots = None
                if slots is not None:
                    data["slots"] = [slot for slot in slots if slot["slot"].isdecimal() and int(slot["slot"]) <= 9]
                    items = ", ".join(f"{slot['slot']}: {_item_text(slot)}" for slot in data["slots"])
                    text += ": " + (items or tr(lang, "empty"))
            return CommandResult(True, (reply(text, result["name"]),), data=data)
        elif command.operation == "swap":
            result = control.request("swap", name=command.name, **command.parameters)
            return say("swap {a} {b} requested", result["name"], **command.parameters)
        elif command.operation == "hold" and command.parameters.get("best"):
            return self._hold_best_reply(control, command, lang)
        elif command.operation == "hold":
            result = control.request("hold", name=command.name, **command.parameters)
            item = command.parameters["item"]
            if not result["found"]:
                raise LocalizedError("Item {item} was not found", item=item)
            if result["sourceSlot"] <= 9:
                return say("hold {item}: selected hotbar {slot} requested", result["name"],
                           item=item, slot=result["selectedHotbarSlot"])
            return say("hold {item}: moved slot {source} to hotbar {slot} requested", result["name"],
                       item=item, source=result["sourceSlot"], slot=result["selectedHotbarSlot"])
        elif command.operation == "drop":
            result = control.request("drop", name=command.name, **command.parameters)
            selector = command.parameters.get("selector", "selected")
            if selector == "all":
                return say("drop all requested for {slots} slots", result["name"], slots=result["droppedSlots"])
            if selector.startswith("minecraft:"):
                if not result["droppedCount"]:
                    raise LocalizedError("No {item} in the inventory", item=selector.removeprefix("minecraft:"))
                if "count" in command.parameters:
                    return say("drop {item} x{count} requested (asked for {asked})", result["name"],
                               item=selector.removeprefix("minecraft:"), count=result["droppedCount"],
                               asked=command.parameters["count"])
                return say("drop {item} x{count} requested from {slots} slots", result["name"],
                           item=selector.removeprefix("minecraft:"), count=result["droppedCount"],
                           slots=result["droppedSlots"])
            if selector != "selected":
                drops = result.get("drops", [])
                if not drops:
                    return say("drop slot {slot} requested; slot is empty", result["name"], slot=Text(selector))
                drop = drops[0]
                return say("drop slot {slot} {item} x{count} requested", result["name"], slot=Text(selector),
                           item=drop["item"].removeprefix("minecraft:"), count=drop["count"])
            return say(
                "drop stack requested" if command.parameters["stack"] else "drop one item requested", result["name"]
            )
        elif command.operation == "look":
            if "yaw" in command.parameters:
                yaw, pitch = command.parameters["yaw"], command.parameters["pitch"]
            else:
                status = control.request("status", name=command.name)
                yaw, pitch = self._look_angles(control, status["identityId"], command.name, command.parameters,
                                               sender)
            result = control.request("look", name=command.name, yaw=yaw, pitch=pitch)
            observed = self._await_look(result, yaw, pitch)
            if observed is not None:
                started.update(look={"yaw": observed[0], "pitch": observed[1]})
        elif command.operation == "rename":
            _assert_not_reserved(command.parameters["newName"])
            status = control.request("status", name=command.name)
            self.world.assert_name_available(command.parameters["newName"], status["identityId"])
            self.world.clear_pending_placement(status["identityId"])
            result = control.request("rename", name=command.name, **command.parameters)
        elif command.operation in {"resume", "reconnect", "despawn", "forget"}:
            status = control.request("status", name=command.name)
            self.world.clear_pending_placement(status["identityId"])
            if (
                command.operation in {"resume", "reconnect"}
                and status.get("connectionState") not in ACTIVE_BOT_STATES
            ):
                self.check_seat(command.name)
            result = control.request(command.operation, name=command.name, **command.parameters)
            if command.operation == "forget" and self.ownership is not None:
                self.ownership.forget("bots", status["identityId"])
        else:
            if self.jobs is not None and command.operation in {"move", "action"}:
                # Through the service's own control: a Group member's ``control`` only replays its batch reply.
                # Its batch has already run, which reads the same: the runtime keeps the older job's end.
                self.jobs.superseding(
                    command.name, "move" if command.operation == "move" else command.parameters.get("action"),
                    lambda: self.control.request("status", name=command.name))
            sight = {}
            if (command.operation == "action" and self.world is not None and sighted_action(command.parameters)
                    and not getattr(control, "replay", False)):
                # The first sight list goes with the start, so the first swing does not wait for a poll.
                sight = {"visible": self._entity_sight(control.request("status", name=command.name)["identityId"])}
            result = control.request(command.operation, name=command.name, **command.parameters, **sight)
        name = result.get("name", command.name)
        state = Text(result.get("connectionState", command.operation))
        parameters = command.parameters
        channel = "move" if command.operation == "move" else parameters.get("action")
        job = self.input_job(result, channel) if command.operation in {"move", "action"} else None
        if job is not None:
            started.update(name=name, identityId=result.get("identityId"), job={"kind": channel, "id": job})
            if self.jobs is not None:
                self.jobs.started(name, result.get("identityId"), channel, job)
        if command.operation in {"move", "action"}:
            # A command that leaves nothing running (stop, once) also ends the earlier starter's claim.
            self._own_input(result.get("identityId"), channel, name, job, sender)
        elif command.operation == "flag":
            self._own_input(result.get("identityId"), parameters["flag"], name,
                            FLAG_HELD if parameters["value"] else None, sender)
        elif command.operation == "stop":
            for held in (*INPUT_JOBS, *INPUT_FLAGS):
                self._own_input(result.get("identityId"), held, name, None, sender)
        # A repeat on a target is followed by the input worker; so is, with a world, a repeating attack without
        # one, which needs its sight for as long as it runs (#306 B3).
        if (job is not None and command.operation == "action" and parameters["mode"] in REPEATS
                and ("target" in parameters or (self.world is not None and sighted_action(parameters)))):
            label = _target_text(parameters.get("target"))
            if loop is not None:
                self._watch_input(name, loop[0], channel, job, as_job(sender), label, loop[1], loop[2])
            elif isinstance(result.get("identityId"), str):
                self._watch_input(name, result["identityId"], channel, job, as_job(sender), label)
        duration = _for_suffix(parameters, lang)
        if command.operation == "move":
            if parameters["direction"] == "stop":
                return say("movement stopped", name)
            direction = parameters["direction"]
            return say("movement set to {direction}{duration}", name, direction=direction, duration=duration)
        if command.operation == "look":
            return say("look set to yaw={yaw} pitch={pitch}", name, yaw=f"{yaw:.1f}", pitch=f"{pitch:.1f}")
        if command.operation == "action":
            action, mode = parameters["action"], parameters["mode"]
            if "target" in parameters:
                action = " ".join(part for part in (action, _target_text(parameters["target"])) if part)
            if "count" in parameters:
                duration += tr(lang, " up to {count} times", count=parameters["count"])
            hold = (
                tr(lang, ": hold {ticks} ticks, then release", ticks=parameters["holdTicks"])
                if "holdTicks" in parameters
                else ""
            )
            if mode == "stop":
                return say("{action} stopped", name, action=action)
            if mode == "interval":
                return say(
                    "{action} started every {interval} ticks{hold}{duration}",
                    name,
                    action=action,
                    interval=parameters["intervalTicks"],
                    hold=hold,
                    duration=duration,
                )
            if mode == "continuous" and hold:
                return say("{action} repeating{hold}{duration}", name, action=action, hold=hold, duration=duration)
            if mode == "continuous" and action == "use" and "durationTicks" in parameters:
                return say(
                    "{action} started for {ticks} ticks, then releases",
                    name,
                    action=action,
                    ticks=parameters["durationTicks"],
                )
            if mode == "continuous":
                return say("{action} continuous started{duration}", name, action=action, duration=duration)
            return say("{action} once requested{hold}", name, action=action, hold=hold)
        if command.operation == "flag":
            return say("{flag} on" if parameters["value"] else "{flag} off", name, flag=parameters["flag"])
        if command.operation == "stop":
            return say("movement and actions stopped (sprint/sneak off)", name)
        if command.operation == "interact":
            position = " ".join(str(value) for value in interaction["blockPosition"])
            face = next(key for key, value in BLOCK_FACES.items() if value == interaction["face"])
            return say("block interaction requested at {position} face={face}", name, position=position, face=face)
        if command.operation == "rename":
            return say("renamed to {name} ({state})", command.name, name=name, state=state)
        if command.operation == "forget":
            return say("profile registration removed", name)
        return say("{operation} requested ({state})", name, operation=command.operation, state=state)

    def _owned(self, identity, sender) -> dict | None:
        """A Bot's owner name, visibility and whether it is ``sender``'s; None while ownership is not kept."""
        return None if self.ownership is None else self.ownership.shown("bots", identity, sender)

    def _goto_end_reason(self, status) -> object:
        """The last goto end reason, refined by endbotd's detailed outcome record when it has one."""
        end = ((status.get("inputs") or {}).get("ended") or {}).get("goto")
        if not isinstance(end, dict):
            return None
        detailed = end.get("reason")
        job = end.get("job")
        outcome = getattr(self.jobs, "outcome", None)
        if type(job) is int and outcome is not None:
            detailed = outcome(status.get("identityId"), "goto", job) or detailed
        return detailed

    @classmethod
    def _status_reply(cls, status: dict[str, object], observed: dict[str, object] | None, lang: str = "en",
                      owned: dict | None = None, goto_reason: object = None) -> str:
        """The status reply line; the Bot menu form shows the same text."""
        fields = [
            tr(lang, str(status["connectionState"])),
            tr(lang, "desired={state}", state=Text(status["desiredState"])),
        ]
        if observed:
            yaw = round(float(observed["yaw"]) % 360, 1) % 360
            fields.append(
                f"{observed['dimension']} {observed['x']:.2f} {observed['y']:.2f} {observed['z']:.2f} "
                f"yaw={yaw:.1f} pitch={observed['pitch']:.1f}"
            )
        if status.get("lastError"):
            fields.append(f"{ERROR}{tr(lang, 'error={error}', error=status['lastError'])}{RESET}")
        if "chunkRadius" in status:
            fields.append(cls._radius_summary(status, lang))
        timed = cls._timed_inputs_summary(status.get("inputs") or {}, lang, goto_reason=goto_reason)
        if timed:
            fields.append(timed)
        if status.get("mining"):
            fields.append(cls._mining_summary(status["mining"], lang))
        if status.get("vehicle"):
            vehicle = str(status["vehicle"].get("type") or "?").removeprefix("minecraft:")
            fields.append(tr(lang, "riding {vehicle}", vehicle=vehicle))
        if observed and observed.get("health") is not None:
            hunger = (status.get("vitals") or {}).get("hunger")
            fields.append(tr(lang, "health {health}/{max}", health=f"{observed['health']:g}",
                             max=f"{observed['maxHealth']:g}")
                          + ("" if hunger is None else " " + tr(lang, "food {food}", food=f"{hunger:g}")))
        if owned is not None:
            fields.append(ownership_text(owned, lang))
        return reply(f"{DIM} | {RESET}".join(fields), status["name"])

    @staticmethod
    def _radius_summary(status: dict[str, object], lang: str = "en") -> str:
        source = Text("Bot override" if status.get("chunkRadiusSource") == "bot" else "shared default")
        confirmed = status.get("serverChunkRadius")
        if confirmed is not None:
            server = tr(lang, "server confirmed {radius}", radius=confirmed)
        elif status.get("connectionState") == "online":
            server = tr(lang, "server confirmation pending")
        else:
            server = tr(lang, "applies when online")
        return tr(
            lang,
            "chunk radius {radius} ({source}); {server}",
            radius=status["chunkRadius"],
            source=source,
            server=server,
        )

    @staticmethod
    def _timed_inputs_summary(inputs: dict[str, object], lang: str = "en", goto_reason: object = None) -> str | None:
        """Every input that is running: movement, navigation, each action, sprint and sneak."""
        parts = []
        if inputs.get("movementRemainingTicks") is not None:
            parts.append(
                tr(
                    lang,
                    "move {direction} {ticks} ticks left",
                    direction=inputs.get("movement"),
                    ticks=inputs["movementRemainingTicks"],
                )
            )
        elif inputs.get("movement"):
            parts.append(f"move {inputs['movement']}")
        navigation = inputs.get("navigation") or {}
        if navigation:
            phase = str(navigation.get("phase") or "")
            if navigation.get("waypoints") and navigation.get("waypoint") is not None:
                parts.append(tr(
                    lang,
                    "goto {phase} (waypoint {waypoint} of {waypoints})",
                    phase=phase,
                    waypoint=navigation["waypoint"],
                    waypoints=navigation["waypoints"],
                ))
            else:
                parts.append(tr(lang, "goto {phase}", phase=phase))
        for action, state in (inputs.get("actions") or {}).items():
            target = state.get("target")
            words = [action]
            if target is not None and _target_text(target):
                words.append(_target_text(target))
            words.append(str(state.get("mode")))
            if state.get("mode") == "interval":
                words.append(str(state.get("intervalTicks")))
            if state.get("remainingCount") is not None:
                words.append(tr(lang, "{count} left", count=state["remainingCount"]))
            if state.get("holdTicks") is not None:
                words.append(f"hold {state['holdTicks']}")
            if state.get("remainingTicks") is not None:
                words.append(tr(lang, "{ticks} ticks left", ticks=state["remainingTicks"]))
            parts.append(" ".join(words))
        parts.extend(flag for flag in ("sprint", "sneak") if inputs.get(flag))
        ended_goto = ((inputs.get("ended") or {}).get("goto") or {})
        end_reason = goto_reason if goto_reason is not None else ended_goto.get("reason")
        if end_reason:
            template = GOTO_REASONS.get(str(end_reason), str(end_reason))
            shown = str(end_reason)
            localized = tr(lang, template)
            if localized != shown:
                shown = f"{shown} ({localized})"
            parts.append(tr(lang, "last goto: {reason}", reason=shown))
        return tr(lang, "inputs: {inputs}", inputs=", ".join(parts)) if parts else None

    def _look_angles(self, control, identity_id: str, name: str, parameters: dict,
                     sender=None) -> tuple[float, float]:
        """The yaw and pitch a `look at ...` form means, from where the Bot and what it names are now."""
        if "targetCoordinates" in parameters:
            return self.world.look_at(identity_id, parameters["targetCoordinates"])
        if "targetPlayer" in parameters:
            # In place of coordinates, a name is that player's eyes, as `tp ... facing <player>` turns.
            target = {"player": parameters["targetPlayer"]}
            if names_caller(parameters["targetPlayer"]):
                # `look at me`: only this look needs to know who asked, as `tp me` does.
                return self.world.look_at(identity_id, target, sender)
            return self.world.look_at(identity_id, target)
        # An entity: the runtime picks it as `entity @...` does, and BDS knows where it is.
        selector = {key: parameters[key] for key in ("runtimeId", "type") if key in parameters}
        entities = control.request("entities", name=name, **selector)["entities"]
        runtime_id = entities[0]["runtimeId"] if entities else None
        position = self.world.describe_entities(identity_id, [runtime_id]).get(runtime_id, {}).get("position")
        if not position:
            raise LocalizedError("No matching entity within 16 blocks")
        # Half a block above its feet, where `attack @...` and `interact @...` aim.
        return self.world.look_at(identity_id, [position["x"], position["y"] + 0.5, position["z"]])

    def _await_look(self, status, yaw, pitch):
        """Wait until BDS reports the rotation ``look`` asked for (BOT-029); return the observed ``(yaw, pitch)``.

        The runtime carries a new look on its next input tick, so a crosshair operation issued right after an
        unconfirmed look would resolve against the old view. This polls the Bot's BDS rotation (one server tick
        per poll through the world link) until yaw and pitch are within LOOK_TOLERANCE degrees, for at most
        LOOK_TIMEOUT_TICKS ticks. Yaw is returned in [0, 360), 0 facing +Z (south), 90 facing -X (west); pitch
        is -90 (up) to 90 (down). Without a world adapter there is nothing to observe and None is returned.
        """
        if self.world is None:
            return None
        deadline = time.monotonic() + LOOK_TIMEOUT_TICKS / 20
        while True:
            observed = self.world.observe(status["identityId"])
            if observed is None:
                raise BotNotObserved("Bot is not present in the world")
            seen_yaw, seen_pitch = float(observed["yaw"]) % 360, float(observed["pitch"])
            if (abs((seen_yaw - yaw + 180) % 360 - 180) <= LOOK_TOLERANCE
                    and abs(seen_pitch - pitch) <= LOOK_TOLERANCE):
                return round(seen_yaw, 3) % 360, round(seen_pitch, 3)
            if time.monotonic() >= deadline:
                raise LookNotObserved("look was not observed within {ticks} ticks", ticks=LOOK_TIMEOUT_TICKS)
            time.sleep(LOOK_POLL_SECONDS)

    @staticmethod
    def input_job(status, channel):
        """The id of the job ``channel`` (goto, move or an action) is running in a runtime status, or None."""
        inputs = status.get("inputs") or {}
        if channel == "move":
            return inputs.get("movementJob")
        if channel == "goto":
            return (inputs.get("navigation") or {}).get("job")
        return ((inputs.get("actions") or {}).get(channel) or {}).get("job")

    @staticmethod
    def script_status(status, observed=None, goto_reason=None):
        """Stable script fields: runtime state and jobs, plus BDS observation when the Bot is in the world."""
        observed = observed or {}
        vitals = status.get("vitals") or {}
        position = ({axis: observed[axis] for axis in ("x", "y", "z")} if "x" in observed else None)
        mining = status.get("mining") or {}
        active = mining.get("state") == "active" or bool(mining.get("loopId"))
        continuous = bool(mining.get("continuous")) or "blocksBroken" in mining
        inputs = status.get("inputs") or {}
        running = {channel: BotCommandService.input_job(status, channel) for channel in INPUT_JOBS}
        if active and mining.get("job") is not None:
            running["mining"] = mining["job"]
        ended = dict(inputs.get("ended") or {})
        if goto_reason is not None and isinstance(ended.get("goto"), dict):
            ended["goto"] = {**ended["goto"], "reason": goto_reason}
        return {
            "name": status["name"], "identityId": status["identityId"],
            "connectionState": status["connectionState"],
            "vehicle": status.get("vehicle"),
            "position": position,
            "dimension": observed.get("dimension"),
            # One yaw convention for status, look input and look's result (BOT-029): [0, 360).
            "look": {"yaw": float(observed["yaw"]) % 360, "pitch": observed["pitch"]} if "yaw" in observed else None,
            "health": observed.get("health"),
            "maxHealth": observed.get("maxHealth"),
            "hunger": vitals.get("hunger"),
            "saturation": vitals.get("saturation"),
            "onGround": observed.get("onGround"),
            "inWater": observed.get("inWater"),
            "selectedSlot": observed.get("selectedSlot"),
            "held": observed.get("held"),
            # Running jobs by kind and the last end of each, for job:wait().
            "running": running,
            "teleports": inputs.get("teleports"),
            "ended": ended,
            "mining": {
                "active": active,
                "mode": ("continuous" if continuous else "once") if mining else None,
                "state": mining.get("state"),
                "blocksBroken": mining.get("blocksBroken", 1 if mining.get("state") == "completed" else 0),
                "blockCount": mining.get("blockCount"),
                "reason": None if active else mining.get("reason"),
                # The block being broken now (BOT-028); nil while a loop waits for one.
                "target": _mining_target(mining) if mining.get("state") == "active" else None,
            },
        }

    @staticmethod
    def _mining_summary(mining: dict[str, object], lang: str = "en") -> str | None:
        position = " ".join(str(value) for value in mining.get("blockPosition") or [])
        block = mining.get("blockName")
        if block and block != "unknown" and position:
            target = tr(lang, "{block} at {position}", block=block, position=position)
        else:
            target = position
        state = mining.get("state")
        left = (
            tr(lang, "{ticks} ticks left", ticks=mining["remainingTicks"])
            if mining.get("remainingTicks") is not None
            else ""
        )
        blocks = BotCommandService._blocks_summary(mining, lang)
        if state == "active":
            if mining.get("continuous"):
                notes = ", ".join(note for note in (blocks, left) if note)
                mode = f" (continuous{', ' + notes if notes else ''})"
            else:
                mode = ""
            return tr(lang, "destroying {target}{mode}", target=target, mode=mode).rstrip()
        if mining.get("continuous"):
            last = tr(lang, "last: {target}", target=target) if target else ""
            notes = ", ".join(note for note in (last, blocks, left) if note)
            return tr(
                lang, "destroy continuous waiting for a block in sight{notes}", notes=f" ({notes})" if notes else ""
            )
        # A finished job stays visible until the next one, labelled as past.
        reason = str(MINING_REASONS.get(str(mining.get("reason", "")), mining.get("reason") or ""))
        if state == "completed":
            outcome = tr(lang, reason or "completed")
        elif state == "failed":
            outcome = tr(lang, "failed: {reason}", reason=Text(reason)) if reason else tr(lang, "failed")
        elif reason.startswith(("canceled", "replaced", "stopped")):
            outcome = tr(lang, reason)
        else:
            outcome = tr(lang, "canceled: {reason}", reason=Text(reason)) if reason else tr(lang, "canceled")
        details = ", ".join(note for note in (blocks, target) if note)
        return tr(lang, "last destroy: {outcome}{target}", outcome=outcome, target=f" ({details})" if details else "")

    @staticmethod
    def _blocks_summary(mining: dict[str, object], lang: str = "en") -> str:
        """Broken blocks of a continuous run, against its count limit when set."""
        done = mining.get("blocksBroken")
        if done is None:
            return ""
        total = mining.get("blockCount")
        if total is None:
            return tr(lang, "{done} blocks", done=done)
        return tr(lang, "{done}/{total} blocks", done=done, total=total)
