"""Shared command vocabulary, the typed Operation and its command grammar.

An ``Operation`` is one typed request, spelled as the registry and Luau spell it
(``{op = "destroy", target = "Alice", params = {type = "oak_log", count = 5}}``).
Variants describe positional fields, named options and their literal argv clauses;
``operations.schema.json`` defines that structure for every reader (Python, Luau, docs, later the web).
The ordinary parser remains the final semantic validator (including combinations).
No script-supplied token can become another command or an untyped suffix.
"""

import json
import math
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path

from endbot_core import areas

REGISTRY = json.loads(Path(__file__).with_name("operations.json").read_text(encoding="utf-8"))
OPERATIONS = REGISTRY["operations"]
CAPABILITIES = REGISTRY["capabilities"]
HOST_REQUESTS = REGISTRY["hostRequests"]
# Event kinds keyed by category.action; delivery, watches and triggers are BOT-022 steps 3 to 5.
EVENTS = REGISTRY["events"]
# Every continuing-input channel, in the runtime's stop order.
INPUT_CHANNELS = tuple(REGISTRY["inputChannels"])
# Root command words that would shadow a Bot of the same name (interface guide D3).
RESERVED_BOT_NAMES = frozenset(REGISTRY["reservedBotNames"])
ALIASES = {"teleport": "tp"}
ROOT_OPERATIONS = {"list", "ping", "help"}
# Options that only mean something together; a reading never holds part of one.
GROUPS = (("yaw", "pitch"), ("facingX", "facingY", "facingZ"),
          ("fromX", "fromY", "fromZ"), ("intoX", "intoY", "intoZ"), ("atX", "atY", "atZ"))
# Words separated by single spaces, with nothing the command parser would read as quoting or as a relative coordinate.
PLAYER_NAME = re.compile(r"""[^\s"'\\~]+(?: [^\s"'\\~]+)*""")
# A Bot's name as the runtime allows it, or a Group, whose name may not start with a digit.
TARGET = re.compile(r"[A-Za-z0-9_]{1,16}|#[A-Za-z_][A-Za-z0-9_]{0,15}(?:\[[1-9][0-9]*\])?")


def _and_list(items) -> str:
    """An English list: ``a``, ``a and b``, ``a, b and c``."""
    if len(items) < 2:
        return items[0] if items else ""
    return ", ".join(items[:-1]) + " and " + items[-1]


def guarantee_text(spec) -> str:
    """The one sentence stating an event kind's delivery guarantee (EVENTS E2), from the registry alone.

    ``spec`` is an event-kind entry or its ``guarantee`` object. Every kind opens with the part it shares;
    a persist kind then states the measured tick count and the causes delivered individually.
    """
    guarantee = spec.get("guarantee", spec)
    if guarantee["class"] == "each":
        return ("At most once, after the fact, in source order. "
                "Every occurrence is delivered while the source is connected.")
    text = f"A change that lasts at least {guarantee['ticks']} ticks is delivered"
    if guarantee["each"]:
        text += (f"; {_and_list(guarantee['each'])} "
                 f"{'is' if len(guarantee['each']) == 1 else 'are'} delivered individually")
    return f"At most once, after the fact, in source order. {text}."


def area_argument(value) -> list[str]:
    """The canonical ``within``/``except`` tokens of a typed area value (its clause text, as Luau builds it)."""
    try:
        return areas.area_tokens(areas.parse_area(value))
    except areas.AreaError as error:
        raise ValueError(str(error)) from error


def scalar(value, spec):
    kind = spec["type"]
    number = type(value) in (int, float) and math.isfinite(value)
    valid = {
        "string": isinstance(value, str),
        "number": number,
        "integer": number and int(value) == value,
        "boolean": type(value) is bool and ("clause" not in spec or value is True),
        "coordinate": number or (isinstance(value, str) and bool(re.fullmatch(r"~(?:-?\d+(?:\.\d+)?)?", value))),
        "stringOrInteger": isinstance(value, str) or (number and int(value) == value),
        "player": isinstance(value, str) and PLAYER_NAME.fullmatch(value) is not None,
        "integerOrDefault": value == "default" or (number and int(value) == value),
        "area": False,  # never one token: operation_argv writes its clauses through area_argument
    }.get(kind, False)
    if not valid or ("choices" in spec and value not in spec["choices"]):
        raise ValueError("Invalid typed operation argument")
    if kind == "player":
        # A GamerTag may hold spaces: quoted as the in-game forms do it, and the parser reads one token back.
        return shlex.quote(value) if " " in value else value
    if isinstance(value, str) and (not value or any(c.isspace() or c in "\"'\\" for c in value)):
        raise ValueError("Operation arguments must be single tokens")
    if type(value) is bool:
        return "on" if value else "off"
    return str(int(value)) if number and int(value) == value else str(value)


def operation_shape(target, operation, parameters):
    """The canonical operation name and the first registry shape exactly matching ``parameters``."""
    operation = ALIASES.get(operation, operation)
    if operation not in OPERATIONS or not isinstance(parameters, dict):
        raise ValueError("Unknown typed operation")
    # Root operations (list, ping, help) take no target.
    if not (operation in ROOT_OPERATIONS and target is None) and (
        not isinstance(target, str) or not TARGET.fullmatch(target)
    ):
        raise ValueError("Invalid Bot or Group name")
    if any(0 < sum(key in parameters for key in group) < len(group) for group in GROUPS):
        # Half a group would be written as another form: a lone `yaw` after `facing` reads as a player's name.
        raise ValueError("Invalid typed operation fields")
    if operation == "put" and parameters.get("fuel") is True and parameters.get("input") is True:
        raise ValueError("Give only one of fuel and input")
    for shape in OPERATIONS[operation]:
        required = dict(shape["positional"])
        allowed = {**required, **shape["options"]}
        if not required.keys() <= parameters.keys() or not parameters.keys() <= allowed.keys():
            continue
        clauses = [spec["clause"] for key, spec in shape["options"].items() if key in parameters and "clause" in spec]
        for clause in clauses:
            # A name and a position are two ways to say one thing: `from chest from 1 2 3` is no command.
            if clauses.count(clause) > 1:
                raise ValueError(f"Give only one {clause}")
        return operation, shape
    raise ValueError("Invalid typed operation fields")


def operation_argv(target, operation, parameters):
    """Derive argv exclusively from the shared table; reject surplus fields."""
    operation, shape = operation_shape(target, operation, parameters)
    required = dict(shape["positional"])
    allowed = {**required, **shape["options"]}
    tokens = list(shape["prefix"])
    delayed = []
    # Teleport's dimension is a leading clause, unlike spawn's suffix.
    if operation == "tp" and "dimension" in parameters:
        tokens = ["in", scalar(parameters["dimension"], allowed["dimension"]), *tokens]
    for key, spec in (*shape["positional"], *shape["options"].items()):
        if key not in parameters or (operation == "tp" and key == "dimension"):
            continue
        if spec["type"] == "area":
            tokens.extend(area_argument(parameters[key]))
            continue
        if spec["type"] == "boolean" and "clause" in spec:
            scalar(parameters[key], spec)
            delayed.append(spec["clause"])
            continue
        if "clause" in spec:
            tokens.append(spec["clause"])
        tokens.append(scalar(parameters[key], spec))
    # A presence-only flag trails the whole target, including area clauses.
    tokens.extend(delayed)
    return [operation, *tokens] if operation in ROOT_OPERATIONS else [target, operation, *tokens]


@dataclass(frozen=True, slots=True)
class Operation:
    """One typed request: ``op`` on ``target`` (a Bot, ``#group`` or ``#group[n]``) with registry ``params``."""

    op: str
    target: str | None
    params: dict = field(default_factory=dict)

    def argv(self) -> list[str]:
        """The equivalent command arguments; raises ValueError for anything the registry does not allow."""
        return operation_argv(self.target, self.op, self.params)

    def text(self) -> str:
        """The equivalent typed command, as forms echo it and the web will show it."""
        return "/bot " + " ".join(self.argv())

    def luau(self) -> str | None:
        """The equivalent Luau line, or None when Luau has no exact spelling for it."""
        from endbot_core.luau_text import operation_luau
        return operation_luau(self.target, self.op, self.params)


def _value(token: str, spec):
    """The typed value of one canonical argv token; ValueError when it is not one."""
    kind = spec["type"]
    if kind == "player":
        parts = shlex.split(token)
        if len(parts) != 1:
            raise ValueError("Expected one player name")
        value = parts[0]
    elif kind == "boolean" and token in {"on", "off"}:
        value = token == "on"
    elif (kind == "string" or (kind == "coordinate" and token.startswith("~"))
          or (kind in {"stringOrInteger", "integerOrDefault"} and not re.fullmatch(r"-?\d+", token))):
        value = token
    elif kind in {"integer", "stringOrInteger", "integerOrDefault"}:
        if not re.fullmatch(r"-?\d+", token):
            raise ValueError("Expected an integer")
        value = int(token)
    elif kind in {"number", "coordinate"} and re.fullmatch(r"-?\d+(?:\.\d+)?", token):
        value = float(token) if "." in token else int(token)
    else:
        raise ValueError("Unexpected token")
    scalar(value, spec)
    return value


def _options(options: list, tokens: list[str]):
    """Every way to read ``tokens`` as the given options, in order; each reading consumes all tokens."""
    if not options:
        if not tokens:
            yield {}
        return
    (key, spec), rest = options[0], options[1:]
    if spec["type"] == "boolean" and "clause" in spec:
        if tokens[:1] == [spec["clause"]]:
            for params in _options(rest, tokens[1:]):
                yield {key: True, **params}
        yield from _options(rest, tokens)
        return
    if spec["type"] == "area":
        # An area is the last option and holds every remaining token as its clauses.
        if tokens and tokens[0] in areas.CLAUSES and not rest:
            try:
                value = " ".join(area_argument(" ".join(tokens)))
            except ValueError:
                pass
            else:
                yield {key: value}
        yield from _options(rest, tokens)
        return
    clause = [spec["clause"]] if "clause" in spec else []
    if tokens[:len(clause)] == clause and len(tokens) > len(clause):
        try:
            value = _value(tokens[len(clause)], spec)
        except ValueError:
            pass
        else:
            for params in _options(rest, tokens[len(clause) + 1:]):
                yield {key: value, **params}
    yield from _options(rest, tokens)


def _match(operation: str, shape, tokens: list[str]):
    """Every reading of ``tokens`` as ``shape``, in the order ``operation_argv`` writes fields."""
    tokens, params = list(tokens), {}
    options = dict(shape["options"])
    if operation == "tp" and "dimension" in options:
        # Teleport's dimension is a leading clause.
        dimension = options.pop("dimension")
        if tokens[:1] == ["in"]:
            params["dimension"] = _value(tokens[1] if len(tokens) > 1 else "", dimension)
            tokens = tokens[2:]
    for word in shape["prefix"]:
        if not tokens or tokens.pop(0) != word:
            raise ValueError("Missing literal")
    for key, spec in shape["positional"]:
        if "clause" in spec and (not tokens or tokens.pop(0) != spec["clause"]):
            raise ValueError("Missing clause")
        if not tokens:
            raise ValueError("Missing field")
        params[key] = _value(tokens.pop(0), spec)
    flags = {spec["clause"] for spec in options.values() if spec["type"] == "boolean" and "clause" in spec}
    # Canonical typed text puts a presence-only flag after the area; parse it in registry order.
    if flags and tokens and tokens[-1] in flags:
        trailing = []
        while tokens and tokens[-1] in flags:
            trailing.insert(0, tokens.pop())
        area_at = next((index for index, token in enumerate(tokens) if token in areas.CLAUSES), len(tokens))
        if area_at < len(tokens):
            tokens[area_at:area_at] = trailing
        else:
            tokens.extend(trailing)
    for found in _options(list(options.items()), tokens):
        yield {**params, **found}


def parse_operation(arguments) -> Operation:
    """The Operation whose ``argv()`` is ``arguments``; ValueError for any other text.

    This reads only the canonical text ``Operation.argv`` writes; the command
    parser accepts many more spellings (any clause order, compact ``~~~``).
    """
    tokens = list(arguments)
    if tokens and tokens[0] in ROOT_OPERATIONS:
        target, operation, rest = None, tokens[0], tokens[1:]
    elif len(tokens) >= 2 and TARGET.fullmatch(tokens[0]):
        target, operation, rest = tokens[0], ALIASES.get(tokens[1], tokens[1]), tokens[2:]
    else:
        raise ValueError("Not an operation")
    for shape in OPERATIONS.get(operation, ()):
        try:
            readings = list(_match(operation, shape, rest))
        except ValueError:
            continue
        for params in readings:
            if any(0 < sum(key in params for key in group) < len(group) for group in GROUPS):
                continue
            result = Operation(operation, target, params)
            if result.argv() == tokens:
                return result
    raise ValueError("Not a canonical operation")


def command_text(root: str, arguments) -> str:
    """The typed command a form action equals; a /bot operation is rendered from its Operation."""
    if root == "bot":
        try:
            return parse_operation(arguments).text()
        except ValueError:
            pass  # Free text a form passes on for the parser to judge, such as a quoted player name.
    return f"/{root} {' '.join(arguments)}"
