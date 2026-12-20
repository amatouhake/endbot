"""Endstone-free screen models for the /bot menu forms.

Forms never execute anything themselves: every button or modal submission
resolves to the same argument lists a typed /bot command would carry, and the
plugin feeds them through the normal command path. Authorization, revocation,
validation and reply wording therefore stay identical to typed commands.
Screens take the viewer's language; command words stay English.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass, field

from endbot_core.i18n import LocalizedError, Text, tr

Argv = tuple[str, ...]

DIRECTIONS = ("forward", "backward", "left", "right", "stop")
FACES = ("down", "up", "north", "south", "west", "east")
FLAG_CHOICES = ("no change", "on", "off")
TELEPORT_COORDINATES = "coordinates below"
# The dimension choices of the spawn and teleport forms, with the word `in <dimension>` takes.
PLACE_DIMENSIONS = (("Not specified", None), ("Overworld", "overworld"),
                    ("Nether", "nether"), ("The End", "the_end"))
# Formatting codes that render as nothing, put before the label of a TextInput that wants several lines.
# The optional Endbot UI resource pack (ui-pack/) shows such inputs as a tall field that keeps line breaks;
# without the pack the client shows its usual field, which drops them.
MULTILINE_MARKER = "§e§b§o§t§r"


class FormResponseError(LocalizedError):
    pass


@dataclass(frozen=True, slots=True)
class GroupTarget:
    name: str
    count: int
    guard: object


@dataclass(frozen=True, slots=True)
class BotListView:
    """Runtime data for the Bot list; produced off the server thread."""

    bots: tuple[dict, ...]
    groups: tuple[GroupTarget, ...] = ()
    scripting: bool = False


@dataclass(frozen=True, slots=True)
class ScriptMenuView:
    """Runtime data for a /botscript menu screen; produced off the server thread.

    Script screens carry form builders (``ModalScreen.build``), which are functions and cannot
    cross the endbotd link, so the outcome crosses as data and the plugin builds the screen
    (docs/ENDBOTD.md P3: the plugin keeps the form builders that turn outcome data into screens).
    """

    data: dict


@dataclass(frozen=True, slots=True)
class BotView:
    """Runtime data for one Bot's action screen; produced off the server thread."""

    name: str
    summary: str
    status: dict
    observed: dict | None = None
    guard: object | None = None
    back: Run | None = None
    back_label: str = "Back to Bot list"
    management: Run | None = None
    # The Bot's owner name, visibility and whether it is the viewer's; None while ownership is not kept.
    owned: dict | None = None


# Controls. Field order mirrors the endstone.form constructors.
@dataclass(frozen=True, slots=True)
class Dropdown:
    label: str
    options: tuple[str, ...]
    default_index: int = 0


@dataclass(frozen=True, slots=True)
class Slider:
    label: str
    min: float
    max: float
    step: float
    default_value: float


@dataclass(frozen=True, slots=True)
class StepSlider:
    label: str
    options: tuple[str, ...]
    default_index: int = 0


@dataclass(frozen=True, slots=True)
class TextInput:
    label: str
    placeholder: str = ""
    default_value: str = ""
    # Not an endstone.form argument: the label carries MULTILINE_MARKER instead (see below).
    multiline: bool = False


@dataclass(frozen=True, slots=True)
class Toggle:
    label: str
    default_value: bool = False


@dataclass(frozen=True, slots=True)
class Label:
    """Read-only text in a modal form; its response value is ignored."""

    text: str


Control = Dropdown | Slider | StepSlider | TextInput | Toggle | Label


# Button actions.
@dataclass(frozen=True, slots=True)
class Run:
    """Submit each argument list through the /bot command path, in order."""

    commands: tuple[Argv, ...]
    command: str = "bot"
    guard: object | None = None


@dataclass(frozen=True, slots=True)
class Show:
    screen: ActionScreen | ModalScreen | ConfirmScreen


@dataclass(frozen=True, slots=True)
class Button:
    text: str
    action: Run | Show


@dataclass(frozen=True, slots=True)
class Header:
    text: str


@dataclass(frozen=True, slots=True)
class ActionScreen:
    title: str
    content: str
    items: tuple[Button | Header, ...]
    guard: object | None = None


@dataclass(frozen=True, slots=True)
class ConfirmScreen:
    title: str
    content: str
    confirm: str
    cancel: str
    action: Run


@dataclass(frozen=True, slots=True)
class ModalScreen:
    title: str
    controls: tuple[Control, ...]
    # Maps the submitted values (one per control) to commands to run.
    build: Callable[[list], tuple[Argv, ...]] = field(compare=False)
    submit: str = "Run"
    command: str = "bot"
    guard: object | None = None


def run(*commands: Argv) -> Run:
    return Run(tuple(commands))


def menu_argv(name: str | None = None) -> Argv:
    return ("menu",) if name is None else (name, "menu")


TRANSITIONAL_STATES = {
    # Dark colors: the button background is light gray, so §7 would vanish.
    "connecting": ("§6", "JOIN"),
    "reconnecting": ("§6", "RETRY"),
    "failed": ("§4", "FAIL"),
}


def bot_list_screen(view: BotListView, lang: str = "en") -> ActionScreen:
    """Targets first: online Bots, offline Bots, groups, a new Bot.

    Two links follow the creation entry: group management (`/botgroup`) and,
    when enabled, scripts (`/botscript`). `/bot` itself only lists targets its
    own grammar accepts; the links open the sibling command menus.
    """
    bots = sorted(view.bots, key=lambda bot: (bot["connectionState"] != "online", str(bot["name"]).lower()))
    offline = [bot for bot in bots if bot["connectionState"] == "offline"]
    items: list[Button | Header] = []
    for bot in bots:
        state = bot["connectionState"]
        if state == "offline":
            continue
        color, badge = TRANSITIONAL_STATES.get(state, ("§8", "?"))
        text = bot["name"] if state == "online" else f"{color}{tr(lang, badge)}§r · {bot['name']}"
        items.append(Button(text, run(menu_argv(bot["name"]))))
    if offline:
        offline_items = [Button(bot["name"], run(menu_argv(bot["name"]))) for bot in offline]
        offline_items.append(Button(tr(lang, "Back to Bot list"), run(menu_argv())))
        offline_screen = ActionScreen(tr(lang, "Endbot: offline Bots"), tr(lang, "Pick a Bot."), tuple(offline_items))
        items.append(Button(tr(lang, "Offline ({count})...", count=len(offline)), Show(offline_screen)))
    if view.groups:
        items.extend(Button(f"#{group.name} ({group.count})",
                            Run((menu_argv(f"#{group.name}"),), guard=group.guard)) for group in view.groups)
    items.append(Button(tr(lang, "+ New Bot here"), Show(spawn_modal(lang))))
    items.append(Button(tr(lang, "Manage groups..."), Run((("menu",),), command="botgroup")))
    if view.scripting:
        items.append(Button(tr(lang, "Scripts..."), Run((("menu",),), command="botscript")))
    content = tr(lang, "Pick a Bot or group. (/bot help lists commands)" if view.groups else
                 "Pick a Bot. (/bot help lists commands)" if bots else "No Bot profiles yet. Spawn one to start.")
    return ActionScreen("Endbot", content, tuple(items))


def _offline_content(status: dict, lang: str = "en") -> str:
    state = str(status.get("connectionState", "offline"))
    color = {"failed": "§c", "connecting": "§e", "reconnecting": "§e"}.get(state, "§8")
    content = color + tr(lang, state if color != "§8" else "offline")
    radius = status.get("chunkRadius")
    if isinstance(radius, int | float):
        source = Text("" if status.get("chunkRadiusSource") == "bot" else " (shared)")
        content += "§r · " + tr(lang, "chunk radius {radius}{source}", radius=f"{radius:g}", source=source)
    return content + "§r"


def bot_screen(
    view: BotView, caller: str | None = None, players: tuple[str, ...] = (), lang: str = "en"
) -> ActionScreen:
    """Action screen for one Bot, grouped by what the player is doing.

    ``caller`` is the viewing player's name and ``players`` the online player
    names, both read on the server thread when the form is shown.
    """
    name = view.name
    group = name.startswith("#")
    state = str(view.status.get("connectionState", ""))
    back = Button(tr(lang, "Back to group operations" if group else "Back to Bot"), run(menu_argv(name)))

    def label(text):
        return tr(lang, text)

    def category(title, *buttons, content=""):
        return Show(ActionScreen(tr(lang, "{name}: {title}", name=name, title=Text(title)), content, (*buttons, back)))

    items: list[Button | Header]
    lifecycle = [
        Button(label("Resume (where it was)"), run((name, "resume"))),
        Button(label("Spawn here"), run((name, "spawn"))),
        Button(label("Spawn at..."),
               Show(spawn_at_modal(name, lang, tuple(p for p in players if p != name)))),
        Button(label("Reconnect"), run((name, "reconnect"))),
        Button(label("Despawn..."), Show(despawn_confirm(name, lang))),
        Button(label("Chunk radius..."), Show(radius_modal(name, view.status, lang))),
        Button(label("Status"), run((name, "status"))),
    ]
    if not group:
        # Only its owner switches a Bot's visibility (the console does it by command), so only they are offered it.
        owned = view.owned if view.owned is not None and view.owned["own"] else None
        change = None if owned is None else "private" if owned["visibility"] == "shared" else "shared"
        lifecycle.append(Button(label("Profile..."), category(
            "profile", Button(label("Rename..."), Show(rename_modal(name, lang))),
            *(() if change is None else (
                Button(label("Make private" if change == "private" else "Share with controllers"),
                       run((name, "visibility", change))),)),
            Button(label("Forget..."), Show(forget_confirm(name, lang))),
        )))
    if state == "online" or group:
        teleport = []
        if caller:
            teleport.append(Button(label("Teleport to me"), run((name, "tp", shlex.quote(caller)))))
        teleport.append(
            Button(label("Teleport..."), Show(teleport_modal(name, tuple(p for p in players if p != name), lang)))
        )
        items = [
            Button(label("Stop everything"), run((name, "stop"))),
            Button(
                label("Movement..."),
                category(
                    "movement",
                    Button(label("Move..."), Show(move_modal(name, lang))),
                    Button(label("Go to..."), Show(goto_modal(name, tuple(p for p in players if p != name), lang))),
                    Button(label("Jump..."), Show(action_screen(name, "jump", lang))),
                    Button(label("Sprint / sneak..."), Show(flags_modal(name, lang))),
                ),
            ),
            Button(label("Look..."), Show(look_modal(name, view.observed, lang))),
            Button(label("Teleport..."), category("teleport", *teleport)),
            Button(
                label("Gameplay..."),
                category(
                    "gameplay",
                    Button(label("Attack..."), Show(action_screen(name, "attack", lang))),
                    Button(label("Use item..."), Show(action_screen(name, "use", lang))),
                    Button(label("Destroy blocks..."), Show(destroy_screen(name, lang))),
                    Button(label("Interact..."), Show(action_screen(name, "interact", lang))),
                    Button(label("Interact with entity..."), Show(entity_modal(name, lang))),
                    Button(label("Dismount"), run((name, "dismount"))),
                    Button(label("Look around..."), category(
                        "look around",
                        Button(label("Looking at"), run((name, "target"))),
                        # One tap lists them all; a type or another limit is the second button's form to ask.
                        Button(label("List nearby entities"), run((name, "entities"))),
                        Button(label("List entities by type..."), Show(entities_modal(name, lang))),
                        Button(label("Entity details..."), Show(entity_details_modal(name, lang))),
                        Button(label("Block info..."), Show(block_modal(name, lang))),
                        Button(label("Find blocks..."), Show(find_blocks_modal(name, lang))),
                    )),
                ),
            ),
            Button(
                label("Inventory..."),
                category(
                    "inventory",
                    Button(label("List inventory"), run((name, "inventory"))),
                    Button(label("Hotbar slot..."), Show(hotbar_modal(name, view.status, lang))),
                    Button(label("Hold item..."), Show(hold_modal(name, lang))),
                    Button(label("Swap slots..."), Show(swap_modal(name, lang))),
                    Button(label("Drop item..."), Show(drop_screen(name, lang))),
                    Button(label("Containers..."), Show(container_screen(name, lang))),
                    Button(label("Recipe..."), Show(recipe_modal(name, lang))),
                    Button(label("Craft..."), Show(craft_modal(name, lang))),
                ),
            ),
            Button(
                label("Bot..."),
                category("bot", *lifecycle, content=view.summary),
            ),
        ]
    else:
        items = [
            Button(label("Resume (where it was)"), run((name, "resume"))),
            Button(label("Spawn here"), run((name, "spawn"))),
        ]
        if state in {"connecting", "reconnecting"}:
            items.append(Button(label("Despawn..."), Show(despawn_confirm(name, lang))))
        items.append(Button(label("Chunk radius..."), Show(radius_modal(name, view.status, lang))))
        items.append(Button(label("Bot..."), category("bot", *lifecycle, content=view.summary)))
    if group:
        items.append(Button(label("Recent operation result..."), Run((("menu", name, "result"),), command="botgroup")))
        if view.management is not None:
            items.append(Button(label("Group management..."), view.management))
    items.append(Button(label(view.back_label), view.back or run(menu_argv())))
    if group:
        content = view.summary + "\n" + label("Operations apply to every current member. Limits apply per Bot.")
    elif state == "online":
        content = f"§2{label('online')}§r"
        if view.observed:
            observed = view.observed
            content += f" · {observed['dimension']} {observed['x']:.1f} {observed['y']:.1f} {observed['z']:.1f}"
        mining = view.status.get("mining") or {}
        if mining.get("continuous") or mining.get("state") == "active":
            content += " · " + label("mining continuous" if mining.get("continuous") else "mining active")
        vehicle = view.status.get("vehicle")
        if vehicle:
            content += " · " + tr(lang, "riding {vehicle}",
                                  vehicle=str(vehicle.get("type") or "?").removeprefix("minecraft:"))
    else:
        content = _offline_content(view.status, lang)
    return ActionScreen(f"Endbot: {name}", content, tuple(items))


def spawn_modal(lang: str = "en") -> ModalScreen:
    def build(values):
        (name,) = values
        name = _text(name)
        if not name:
            raise FormResponseError("enter a Bot name")
        return ((name, "spawn"),)

    return ModalScreen(
        tr(lang, "Spawn a new Bot"),
        (TextInput(tr(lang, "Bot name (letters, digits, underscore; up to 16)"), "Alice"),),
        build,
        tr(lang, "Spawn"),
    )


def _dimension_control(lang: str) -> Dropdown:
    """Which dimension coordinates are in; the first choice leaves the clause out, as the bare command does."""
    return Dropdown(tr(lang, "Dimension (for coordinates)"),
                    tuple(tr(lang, label) for label, _ in PLACE_DIMENSIONS))


def _dimension(value) -> Argv:
    """The ``in <dimension>`` clause a dimension choice means; nothing for the first choice."""
    word = dict(PLACE_DIMENSIONS)[_option(tuple(label for label, _ in PLACE_DIMENSIONS), value)]
    return ("in", word) if word else ()


def spawn_at_modal(name: str, lang: str = "en", players: tuple[str, ...] = ()) -> ModalScreen:
    """``/bot <name> spawn at <x> <y> <z> [in <dimension>]``, or ``at <player>`` when there are players."""
    place = TextInput(tr(lang, "x y z (coordinates only; ~ is relative to you)"), "~ ~ ~")
    options = (*players, TELEPORT_COORDINATES)

    def build(values):
        if players and _option(options, values[0]) != TELEPORT_COORDINATES:
            return ((name, "spawn", "at", shlex.quote(_option(options, values[0]))),)
        return ((name, "spawn", "at", *_coordinates(_text(values[-2])), *_dimension(values[-1])),)

    if not players:
        return ModalScreen(f"{name}: spawn at", (place, _dimension_control(lang)), build, tr(lang, "Spawn"))
    # The same picker as Teleport, opening on the coordinates this form has always asked for.
    return ModalScreen(f"{name}: spawn at", (
        Dropdown(tr(lang, "Destination"), (*players, tr(lang, TELEPORT_COORDINATES)), len(players)), place,
        _dimension_control(lang),
    ), build, tr(lang, "Spawn"))


def rename_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        return ((name, "rename", _text(values[0])),)

    return ModalScreen(f"{name}: rename", (
        TextInput(tr(lang, "New Bot name"), name),
    ), build, tr(lang, "Rename"))


def forget_confirm(name: str, lang: str = "en") -> ConfirmScreen:
    return ConfirmScreen(f"{name}: forget", tr(lang,
        "Forget {name}? Requires an offline Bot. Its world player data stays intact.", name=name),
        tr(lang, "Forget"), tr(lang, "Cancel"), run((name, "forget")))


def interact_modal(name: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> interact <x> <y> <z> [face] [once|continuous|interval <ticks>] [for] [count]``"""

    def build(values):
        return ((name, "interact", *_block_target(*values[:2]), *_repeat(values[2:])),)

    return ModalScreen(f"{name}: interact x y z", (*_block_controls(lang), *_repeat_controls(name, lang)),
                       build, tr(lang, "Interact"))


def entity_modal(name: str, lang: str = "en") -> ModalScreen:
    """The one-field quick form: interact once with an entity. ``target_modal`` adds how it repeats."""

    def build(values):
        return ((name, "interact", _selector(values[0])),)

    return ModalScreen(f"{name}: interact", (
        TextInput(tr(lang, "Entity type, nearest or id (from the list)"), "cow", "nearest"),
    ), build, tr(lang, "Interact"))


def target_modal(name: str, action: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> attack|interact @<type|id|nearest> [once|continuous|interval <ticks>] [for] [count]``"""

    def build(values):
        return ((name, action, _selector(values[0]), *_repeat(values[1:])),)

    return ModalScreen(f"{name}: {action} @<entity>", (
        TextInput(tr(lang, "Entity type, nearest or id (from the list)"), "cow", "nearest"),
        *_repeat_controls(name, lang, hits=action == "attack"),
    ), build, tr(lang, "Run"))


def block_type_modal(name: str, action: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> interact|destroy <block type> [mode and limits] [within <area>] [except <area>]``

    The nearest block of the type the Bot can see. destroy has no interval mode.
    """
    interval = action != "destroy"

    def build(values):
        block_type = _text(values[0]).lower()
        if not re.fullmatch(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+", block_type):
            raise FormResponseError("Enter one block type")
        # This field always names a block. A bare command word must never become a mode or a clause.
        if block_type in BLOCK_TYPE_RESERVED:
            block_type = f"minecraft:{block_type}"
        areas = (word for value, clause in zip(values[-2:], AREA_CLAUSES, strict=True)
                 for word in _optional(value, clause))
        return ((name, action, block_type, *_repeat(values[1:-2], interval), *areas),)

    return ModalScreen(f"{name}: {action} <block type>", (
        TextInput(tr(lang, "Block type"), "oak_log"),
        *_repeat_controls(name, lang, interval),
        *(TextInput(tr(lang, label), "", "") for label in (WITHIN_FIELD, EXCEPT_FIELD)),
    ), build, tr(lang, "Run"))


def entities_modal(name: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> entities [@<type>] [limit <n>]``; left blank, it is the plain list."""

    def build(values):
        kind, limit = _text(values[0]), _text(values[1])
        selector = _selector(kind) if kind else ""
        if re.fullmatch(r"@(?:nearest|[0-9]+)", selector):
            raise FormResponseError("Enter one entity type")
        if limit and not re.fullmatch(r"[1-9]|[1-5][0-9]|6[0-4]", limit):
            raise FormResponseError("Enter how many to list, from 1 to 64")
        return ((name, "entities", *((selector,) if selector else ()), *(("limit", limit) if limit else ())),)

    return ModalScreen(f"{name}: entities", (
        TextInput(tr(lang, "Entity type (blank lists every type)"), "zombie"),
        TextInput(tr(lang, "How many to list, 1-64 (blank is 10)"), "10"),
    ), build, tr(lang, "Run"))


def entity_details_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        return ((name, "entity", _selector(values[0])),)

    return ModalScreen(f"{name}: entity", (
        TextInput(tr(lang, "Entity type, nearest or id (from the list)"), "cow", "nearest"),
    ), build, tr(lang, "Run"))


def block_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        return ((name, "block", *_coordinates(_text(values[0]))),)

    return ModalScreen(f"{name}: block", (
        TextInput(tr(lang, "x y z (~ is relative to the Bot)"), "~ ~-1 ~", "~ ~-1 ~"),
    ), build, tr(lang, "Run"))


def find_blocks_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        block_type = _text(values[0]).lower()
        if not re.fullmatch(r"(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+", block_type):
            raise FormResponseError("Enter one block type")
        command = (name, "blocks", block_type, "within", str(int(values[1])))
        centre = _text(values[2]) if len(values) > 2 else ""
        if centre:
            return (command + ("of", *_coordinates(centre)),)
        return (command,)

    return ModalScreen(f"{name}: blocks", (
        TextInput(tr(lang, "Block type"), "oak_log"),
        Slider(tr(lang, "Scan radius"), 1, 16, 1, 8),
        TextInput(tr(lang, "x y z (optional scan centre; ~ is relative to the Bot)"), ""),
    ), build, tr(lang, "Run"))


def look_modal(name: str, observed: dict | None, lang: str = "en") -> ModalScreen:
    yaw = round(float(observed["yaw"])) if observed else 0
    pitch = round(float(observed["pitch"])) if observed else 0

    def build(values):
        yaw_value, pitch_value, target = values
        target = _text(target)
        words = target.split()
        if target.startswith("@"):
            return ((name, "look", "at", _selector(target)),)
        if words and not all(re.fullmatch(r"[-+~.0-9]+", word) for word in words):
            # Not coordinates: a player's name, which may hold spaces.
            return ((name, "look", "at", shlex.quote(target)),)
        if target:
            return ((name, "look", "at", *_coordinates(target)),)
        return ((name, "look", _number(yaw_value), _number(pitch_value)),)

    return ModalScreen(
        f"{name}: look",
        (
            Slider("Yaw", -180, 180, 5, max(-180, min(180, yaw))),
            Slider("Pitch", -90, 90, 5, max(-90, min(90, pitch))),
            TextInput(tr(lang, "Or look at x y z, a player or @entity (overrides the sliders; ~ is relative to "
                               "the Bot)"), "~ ~-1 ~2"),
        ),
        build,
        tr(lang, "Look"),
    )


def flags_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        commands = []
        for flag, value in zip(("sprint", "sneak"), values, strict=True):
            choice = _option(FLAG_CHOICES, value)
            if choice != "no change":
                commands.append((name, flag, choice))
        return tuple(commands)

    choices = tuple(tr(lang, choice) for choice in FLAG_CHOICES)
    return ModalScreen(
        f"{name}: sprint / sneak",
        (Dropdown(tr(lang, "Sprint"), choices), Dropdown(tr(lang, "Sneak"), choices)),
        build,
        tr(lang, "Apply"),
    )


# Action forms mirror the command grammar: the first screen offers the
# command's modes, a mode without parameters runs at once, and a mode with
# parameters opens a form holding exactly its clauses, named and measured
# (ticks) as typed. A blank optional clause is omitted; the parser validates.
# Mode buttons and clause names stay English in every language: they are the
# command words the form teaches.
TICKS = Text("20 = 1 second")
FOR_FIELD = Text("for <ticks> (optional; {ticks}; blank = until stopped)")
COUNT_FIELD = Text("count <blocks> (optional; stop after that many blocks)")
TIMES_FIELD = Text("count <n> (optional; stop after that many times)")
# An attack counts hits, not swings: one left swinging at nothing never reaches its count.
HITS_FIELD = Text("count <n> (optional; stop after that many hits on an entity; a swing at nothing is not counted)")
GROUP_HITS_FIELD = Text("count <n> (optional; hits on an entity, per Bot; a swing at nothing is not counted)")
PRESSES_FIELD = Text("count <n> (optional; stop after that many presses)")
HELD_PRESSES_FIELD = Text("count <n> (optional; needs hold; stop after that many presses)")
HOLD_FIELD = Text("hold <ticks> (optional; charge each press, then release)")
INTERVAL_FIELD = Text("interval <ticks> ({ticks})")
FOR_REQUIRED_FIELD = Text("for <ticks> ({ticks})")
MODE_INTERVAL_FIELD = Text("interval <ticks> (only with mode interval; {ticks})")
WITHIN_FIELD = Text("within <area> (optional; r, r of x y z, x y z or x1 y1 z1 x2 y2 z2; see /bot help area)")
EXCEPT_FIELD = Text("except <area> (optional; same forms; leaves those blocks out)")
# At the crosshair an area narrows destroy continuous only; once with one is the parser's to refuse.
CROSSHAIR_WITHIN_FIELD = Text("within <area> (only with mode continuous; r, r of x y z, x y z or x1 y1 z1 x2 y2 z2)")
CROSSHAIR_EXCEPT_FIELD = Text("except <area> (only with mode continuous; same forms; leaves those blocks out)")
MODE_CONTENT = Text("Pick a mode, as in the typed command. Ticks: {ticks}.")
TARGET_CONTENT = Text("Pick what to aim at. Its form then asks how it repeats. Ticks: {ticks}.")
CROSSHAIR_BUTTON = Text("Crosshair...")
MODES = ("once", "continuous", "interval")
AREA_CLAUSES = ("within", "except")
BLOCK_TYPE_RESERVED = frozenset({*MODES, "stop", "for", "count", *AREA_CLAUSES})
FACE_OPTIONS = ("automatic", *FACES)


def _required(value, clause: str) -> Argv:
    ticks = _text(value)
    if not ticks:
        raise FormResponseError("enter {clause} <ticks>", clause=clause)
    return (clause, ticks)


def _optional(value, clause: str) -> Argv:
    """A blank clause is omitted. An area is several words, so the text is split as typed."""
    words = _text(value).split()
    return (clause, *words) if words else ()


def _count(name: str, blocks: bool = False, hits: bool = False) -> tuple[str, str, bool]:
    """The optional ``count`` clause field. A group's count applies to each Bot; an attack's counts hits."""
    if hits:
        label = GROUP_HITS_FIELD if name.startswith("#") else HITS_FIELD
    elif name.startswith("#"):
        label = Text("count <blocks> (optional; per Bot)" if blocks else "count <n> (optional; per Bot)")
    else:
        label = COUNT_FIELD if blocks else TIMES_FIELD
    return ("count", label, False)


# A form with a target names how it repeats in one block: the mode, then its clauses.
# stop is the button on the screen that opened the form.
def _repeat_controls(name: str, lang: str, interval: bool = True, hits: bool = False) -> tuple[Control, ...]:
    ticks = (TextInput(tr(lang, MODE_INTERVAL_FIELD, ticks=TICKS), "20", ""),) if interval else ()
    return (
        Dropdown("mode", MODES if interval else MODES[:2]),
        *ticks,
        TextInput(tr(lang, FOR_FIELD, ticks=TICKS), "", ""),
        TextInput(tr(lang, _count(name, not interval, hits)[1]), "", ""),
    )


def _repeat(values, interval: bool = True) -> Argv:
    """The words for the values of ``_repeat_controls``.

    once and continuous stay in the command, so the parser rejects once with a limit
    and a stray interval instead of the form guessing which one was meant.
    """
    mode_value, *clauses = values
    mode = _option(MODES if interval else MODES[:2], mode_value)
    words: Argv = (mode,)
    if interval:
        ticks = clauses.pop(0)
        words = _required(ticks, "interval") if mode == "interval" else (mode, *_optional(ticks, "interval"))
    duration, count = clauses
    return (*words, *_optional(duration, "for"), *_optional(count, "count"))


def _block_controls(lang: str) -> tuple[Control, ...]:
    return (
        TextInput(tr(lang, "x y z (~ is relative to the Bot)"), "~ ~-1 ~"),
        Dropdown("face", (tr(lang, "automatic"), *FACES)),
    )


def _block_target(target, face_value) -> Argv:
    """``<x> <y> <z> [face]``; automatic leaves the face out, which clicks the side facing the Bot."""
    face = _option(FACE_OPTIONS, face_value)
    return (*_coordinates(_text(target)), *(() if face == "automatic" else (face,)))


def _clause_form(name: str, words: Argv, fields: tuple[tuple[str, str, bool], ...], lang: str = "en") -> ModalScreen:
    """A form for ``/bot <name> <words...>`` plus ``(clause, label, required)`` fields."""

    def build(values):
        clauses = []
        for (clause, _, required), value in zip(fields, values, strict=True):
            clauses.extend(_required(value, clause) if required else _optional(value, clause))
        return ((name, *words, *clauses),)

    # Required clauses start with a typical value; optional ones start blank.
    controls = tuple(
        TextInput(tr(lang, label, ticks=TICKS), "20" if required else "", "20" if required else "")
        for _, label, required in fields
    )
    return ModalScreen(f"{name}: {' '.join(words)}", controls, build, tr(lang, "Run"))


def action_screen(name: str, action: str, lang: str = "en") -> ActionScreen:
    """``/bot <name> jump|attack|use|interact [once|continuous|interval|stop] ...``

    jump and use have no target: the screen offers their modes. attack and interact first ask what to aim at
    (``target_screen``); each target's form then asks how it repeats, in the same fields for every target.
    """
    if action in {"attack", "interact"}:
        return target_screen(name, action, lang)
    use = action == "use"
    hold = (("hold", HOLD_FIELD, False),) if use else ()
    duration = (("for", FOR_FIELD, False), *(() if use else (_count(name),)))
    # use counts presses, and a plain held use is one press: continuous needs hold with it.
    held, pressed = (), ()
    if use and name.startswith("#"):
        held = pressed = (_count(name),)
    elif use:
        held, pressed = (("count", HELD_PRESSES_FIELD, False),), (("count", PRESSES_FIELD, False),)
    once = Show(_clause_form(name, (action, "once"), hold, lang)) if use else run((name, action, "once"))
    items = [
        Button("once..." if use else "once", once),
        Button("continuous...", Show(_clause_form(name, (action, "continuous"), (*hold, *duration, *held), lang))),
        Button(
            "interval...",
            Show(_clause_form(name, (action,), (("interval", INTERVAL_FIELD, True), *hold, *duration, *pressed), lang)),
        ),
    ]
    if use:
        items.append(Button("for...", Show(_clause_form(name, (action,), (("for", FOR_REQUIRED_FIELD, True),), lang))))
    items += [Button("stop", run((name, action, "stop"))),
              Button(tr(lang, "Back to group" if name.startswith("#") else "Back to Bot"), run(menu_argv(name)))]
    return ActionScreen(f"{name}: {action}", tr(lang, MODE_CONTENT, ticks=TICKS), tuple(items))


def target_screen(name: str, action: str, lang: str = "en") -> ActionScreen:
    """``/bot <name> attack|interact|destroy [<target>] [mode and limits]``: the target first, then one form.

    What to aim at and how often are two separate choices, so the screen offers only the targets, and every
    target's form holds the same mode, ``for`` and ``count`` fields.
    """
    items = [Button(tr(lang, CROSSHAIR_BUTTON), Show(crosshair_modal(name, action, lang)))]
    if action in {"interact", "destroy"}:
        coordinates = interact_modal(name, lang) if action == "interact" else destroy_coordinates_modal(name, lang)
        items += [Button("x y z...", Show(coordinates)),
                  Button("<block type>...", Show(block_type_modal(name, action, lang)))]
    if action in {"attack", "interact"}:
        items.append(Button("@<entity>...", Show(target_modal(name, action, lang))))
    items += [Button("stop", run((name, action, "stop"))),
              Button(tr(lang, "Back to group" if name.startswith("#") else "Back to Bot"), run(menu_argv(name)))]
    return ActionScreen(f"{name}: {action}", tr(lang, TARGET_CONTENT, ticks=TICKS), tuple(items))


def crosshair_modal(name: str, action: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> attack|interact|destroy [once|continuous|interval <ticks>] [for] [count]`` at the crosshair.

    destroy has no interval mode and takes the area clauses, as its block type form does.
    """
    destroy = action == "destroy"

    def build(values):
        if not destroy:
            return ((name, action, *_repeat(values)),)
        areas = (word for value, clause in zip(values[-2:], AREA_CLAUSES, strict=True)
                 for word in _optional(value, clause))
        return ((name, action, *_repeat(values[:-2], False), *areas),)

    return ModalScreen(f"{name}: {action}", (
        *_repeat_controls(name, lang, not destroy, hits=action == "attack"),
        *((TextInput(tr(lang, label), "", "") for label in (CROSSHAIR_WITHIN_FIELD, CROSSHAIR_EXCEPT_FIELD))
          if destroy else ()),
    ), build, tr(lang, "Run"))


def move_modal(name: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> move forward|backward|left|right|stop [for <ticks>]``"""

    def build(values):
        direction, duration = values
        return ((name, "move", _option(DIRECTIONS, direction), *_optional(duration, "for")),)

    return ModalScreen(
        f"{name}: move",
        (Dropdown(tr(lang, "direction"), DIRECTIONS), TextInput(tr(lang, FOR_FIELD, ticks=TICKS), "", "")),
        build,
        tr(lang, "Run"),
    )


def goto_modal(name: str, players: tuple[str, ...], lang: str = "en") -> ModalScreen:
    """``/bot <name> goto <player>`` or ``goto <x> <y> <z>``; the destination is fixed at acceptance."""
    options = (*players, TELEPORT_COORDINATES)

    def build(values):
        destination_value, target = values
        if isinstance(destination_value, bool) or not isinstance(destination_value, int | float) \
                or destination_value != int(destination_value) or not 0 <= int(destination_value) < len(options):
            raise FormResponseError("the form response was not understood")
        index = int(destination_value)
        if index == len(players):
            return ((name, "goto", *_coordinates(_text(target))),)
        return ((name, "goto", shlex.quote(players[index])),)

    return ModalScreen(
        f"{name}: goto",
        (
            Dropdown(tr(lang, "Destination"), (*players, tr(lang, TELEPORT_COORDINATES))),
            TextInput(tr(lang, "x y z (coordinates only; ~ is relative to you)"), "~ ~ ~"),
        ),
        build,
        tr(lang, "Go"),
    )


def destroy_screen(name: str, lang: str = "en") -> ActionScreen:
    """``/bot <name> destroy [once|continuous [for|count] [within|except]|stop]``, ``<x> <y> <z> [face]`` or a type"""
    return target_screen(name, "destroy", lang)


def destroy_coordinates_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        return ((name, "destroy", *_block_target(*values)),)

    return ModalScreen(f"{name}: destroy x y z", _block_controls(lang), build, tr(lang, "Run"))


def teleport_modal(name: str, players: tuple[str, ...], lang: str = "en") -> ModalScreen:
    options = (*players, TELEPORT_COORDINATES)

    def build(values):
        destination_value, target, dimension = values
        destination = _option(options, destination_value)
        if destination == TELEPORT_COORDINATES:
            return ((name, "tp", *_coordinates(_text(target)), *_dimension(dimension)),)
        return ((name, "tp", shlex.quote(destination)),)

    return ModalScreen(
        f"{name}: teleport",
        (
            Dropdown(tr(lang, "Destination"), (*players, tr(lang, TELEPORT_COORDINATES))),
            TextInput(tr(lang, "x y z (coordinates only; ~ is relative to you)"), "~ ~ ~"),
            _dimension_control(lang),
        ),
        build,
        tr(lang, "Teleport"),
    )


def hotbar_modal(name: str, status: dict | None = None, lang: str = "en") -> ModalScreen:
    slots = tuple(str(slot) for slot in range(1, 10))

    def build(values):
        (slot,) = values
        return ((name, "hotbar", _option(slots, slot)),)

    selected = (status or {}).get("selectedHotbarSlot", 1)
    default = selected - 1 if isinstance(selected, int) and 1 <= selected <= 9 else 0
    return ModalScreen(
        f"{name}: hotbar", (StepSlider(tr(lang, "Hotbar slot"), slots, default),), build, tr(lang, "Select")
    )


def hold_modal(name: str, lang: str = "en") -> ModalScreen:
    def build(values):
        item = _text(values[0]).lower()  # identifiers fold case, as in the typed command
        if not re.fullmatch(r"(?:minecraft:)?[a-z0-9_./-]+", item):
            raise FormResponseError("Enter one item identifier")
        return ((name, "hold", item),)

    return ModalScreen(f"{name}: hold", (TextInput(tr(lang, "Item identifier"), "diamond_pickaxe"),),
                       build, tr(lang, "Run"))


def swap_modal(name: str, lang: str = "en") -> ModalScreen:
    slots = tuple(str(slot) for slot in range(1, 37))

    def build(values):
        return ((name, "swap", _option(slots, values[0]), _option(slots, values[1])),)

    return ModalScreen(f"{name}: swap", (Dropdown(tr(lang, "First slot (1-36)"), slots),
                                        Dropdown(tr(lang, "Second slot (1-36)"), slots, 1)),
                       build, tr(lang, "Run"))


def container_screen(name: str, lang: str = "en") -> ActionScreen:
    """``/bot <name> container [target]``, ``take <what> [count] [from ...]`` and ``put <what> [count] [into ...]``"""
    where = TextInput(tr(lang, "Container (block type or x y z; blank = what the Bot looks at)"), "chest", "")

    def look(values):
        return ((name, "container", *_text(values[0]).split()),)

    def mover(operation, word):
        def build(values):
            item, count = _text(values[0]), _text(values[1])
            if len(item.split()) != 1:
                raise FormResponseError("Enter one item identifier")
            fuel = operation == "put" and bool(values[3])
            return ((name, operation, item.lower(), *((count,) if count else ()), *_optional(values[2], word),
                     *(("fuel",) if fuel else ())),)

        inputs = [
            TextInput(tr(lang, "Item identifier, slot or all"), "iron_ingot"),
            TextInput(tr(lang, "Count (optional)"), "32", ""), where,
        ]
        if operation == "put":
            inputs.append(Toggle(tr(lang, "Put into the fuel slot")))
        return ModalScreen(f"{name}: {operation}", tuple(inputs), build, tr(lang, "Run"))

    return ActionScreen(
        f"{name}: container", tr(lang, "BDS opens the container as for a player, and the reply says what moved."), (
            Button(tr(lang, "Look inside..."), Show(ModalScreen(f"{name}: container", (where,), look,
                                                                  tr(lang, "Run")))),
            Button(tr(lang, "Take items..."), Show(mover("take", "from"))),
            Button(tr(lang, "Put items in..."), Show(mover("put", "into"))),
        ))


def recipe_modal(name: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> recipe <item>``: a read-only lookup, so it needs no crafting-table place."""
    def build(values):
        item = _text(values[0]).lower()
        if not re.fullmatch(r"(?:minecraft:)?[a-z0-9_./-]+", item):
            raise FormResponseError("Enter one item identifier")
        return ((name, "recipe", item),)

    return ModalScreen(f"{name}: recipe", (TextInput(tr(lang, "Item identifier"), "iron_pickaxe"),),
                       build, tr(lang, "Run"))


def craft_modal(name: str, lang: str = "en") -> ModalScreen:
    """``/bot <name> craft <item> [count] [with <item>] [at ...]``: a blank place is the Bot's own 2x2 grid."""
    def build(values):
        item, count, ingredient = _text(values[0]).lower(), _text(values[1]), _text(values[2]).lower()
        for given in (item, *((ingredient,) if ingredient else ())):
            if not re.fullmatch(r"(?:minecraft:)?[a-z0-9_./-]+", given):
                raise FormResponseError("Enter one item identifier")
        return ((name, "craft", item, *((count,) if count else ()), *(("with", ingredient) if ingredient else ()),
                 *_optional(values[3], "at")),)

    return ModalScreen(f"{name}: craft", (
        TextInput(tr(lang, "Item identifier"), "stick"),
        TextInput(tr(lang, "Count (optional)"), "4", ""),
        TextInput(tr(lang, "Ingredient to use (optional)"), "oak_planks", ""),
        TextInput(tr(lang, "Crafting table (crafting_table or x y z; blank = the Bot's own 2x2 grid)"),
                  "crafting_table", "")), build, tr(lang, "Run"))


def drop_screen(name: str, lang: str = "en") -> ActionScreen:
    slots = tuple(str(slot) for slot in range(1, 37)) + ("offhand", "head", "chest", "legs", "feet")

    def slot_command(values):
        return ((name, "drop", _option(slots, values[0])),)

    def item_command(values):
        item, count = (_text(value) for value in values)
        item = item.lower()  # before the reserved-word check below: `ALL` is `all` to the parser
        if not re.fullmatch(r"(?:minecraft:)?[a-z0-9_./-]+", item):
            raise FormResponseError("Enter one item identifier")
        # This form always selects an item. Bare reserved tokens must never
        # turn an item search into an unconfirmed drop-all or a slot drop.
        if item in slots or item in {"all", "stack"}:
            item = f"minecraft:{item}"
        return ((name, "drop", item, *((count,) if count else ())),)

    return ActionScreen(f"{name}: drop", tr(lang, "BDS validates each drop request."), (
        Button(tr(lang, "Selected one / stack..."), Show(drop_modal(name, lang))),
        Button(tr(lang, "A slot..."), Show(ModalScreen(f"{name}: drop slot", (
            Dropdown(tr(lang, "Inventory slot (whole stack)"), tuple(tr(lang, slot) for slot in slots)),
        ), slot_command, tr(lang, "Drop")))),
        Button(tr(lang, "An item..."), Show(ModalScreen(f"{name}: drop item", (
            TextInput(tr(lang, "Item identifier"), "stone"),
            TextInput(tr(lang, "Count (blank = every matching stack)"), "5"),
        ), item_command, tr(lang, "Drop")))),
        Button(tr(lang, "Drop all..."), Show(ConfirmScreen(
            f"{name}: drop all", tr(lang, "Request every inventory and equipment stack to be dropped?"),
            tr(lang, "Drop all"), tr(lang, "Cancel"), run((name, "drop", "all")),
        ))),
    ))


def drop_modal(name: str, lang: str = "en") -> ModalScreen:
    options = ("one item", "whole stack")

    def build(values):
        choice = _option(options, values[0])
        return ((name, "drop", "stack") if choice == "whole stack" else (name, "drop"),)

    return ModalScreen(
        f"{name}: drop",
        (Dropdown(tr(lang, "Amount from the selected hotbar slot"), tuple(tr(lang, option) for option in options)),),
        build,
        tr(lang, "Drop"),
    )


def radius_modal(name: str, status: dict, lang: str = "en") -> ModalScreen:
    current = status.get("chunkRadius")
    default = int(current) if isinstance(current, int | float) and 2 <= current <= 32 else 8

    def build(values):
        use_default, radius = values
        if _bool(use_default):
            return ((name, "radius", "default"),)
        return ((name, "radius", str(round(_float(radius)))),)

    return ModalScreen(
        tr(lang, "{name}: chunk radius", name=name),
        (
            Toggle(tr(lang, "Use the shared default"), status.get("chunkRadiusSource") != "bot"),
            Slider(tr(lang, "Chunk radius (per Bot)" if name.startswith("#") else "Chunk radius (this Bot only)"),
                   2, 32, 1, default),
        ),
        build,
        tr(lang, "Apply"),
    )


def despawn_confirm(name: str, lang: str = "en") -> ConfirmScreen:
    return ConfirmScreen(
        f"{name}: despawn",
        tr(lang, "Take {name} offline? It stays registered; resume or spawn brings it back.", name=name),
        tr(lang, "Despawn"),
        tr(lang, "Cancel"),
        run((name, "despawn")),
    )


def modal_commands(screen: ModalScreen, response: str | None) -> tuple[Argv, ...]:
    """Decode an endstone ModalForm response (a JSON array) into commands."""
    try:
        values = json.loads(response) if response else None
    except (TypeError, ValueError) as error:
        raise FormResponseError("the form response was not understood") from error
    if values is None and not screen.controls:
        # A form with no controls may submit nothing at all.
        values = []
    labels = [index for index, control in enumerate(screen.controls) if isinstance(control, Label)]
    if isinstance(values, list) and labels and len(values) == len(screen.controls) - len(labels):
        # A client may leave labels out of the response; keep one value per control.
        for index in labels:
            values.insert(index, None)
    if not isinstance(values, list) or len(values) != len(screen.controls):
        raise FormResponseError("the form response was not understood")
    try:
        return tuple(tuple(command) for command in screen.build(values))
    except (TypeError, ValueError) as error:
        if isinstance(error, FormResponseError):
            raise
        raise FormResponseError("the form response was not understood") from error


def _option(options: tuple[str, ...], value) -> str:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != int(value):
        raise FormResponseError("the form response was not understood")
    index = int(value)
    if not 0 <= index < len(options):
        raise FormResponseError("the form response was not understood")
    return options[index]


def _float(value) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise FormResponseError("the form response was not understood")
    return float(value)


def _number(value) -> str:
    return f"{_float(value):g}"


def _bool(value) -> bool:
    if not isinstance(value, bool):
        raise FormResponseError("the form response was not understood")
    return value


def _text(value) -> str:
    if not isinstance(value, str):
        raise FormResponseError("the form response was not understood")
    return value.strip()


def _selector(value) -> str:
    selector = _text(value).lower().removeprefix("@")
    if not re.fullmatch(r"nearest|[0-9]{1,19}|(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+", selector):
        raise FormResponseError("Enter one entity type, nearest or id")
    return "@" + selector


def _coordinates(text: str) -> tuple[str, ...]:
    tokens = tuple(text.split())
    if len(tokens) != 3:
        raise FormResponseError("enter exactly three coordinates: x y z")
    return tokens
