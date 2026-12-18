"""Luau source rendering for typed operations."""

import math
import re
import unicodedata
from decimal import Decimal

from endbot_core import areas
from endbot_core.operations import operation_shape, scalar

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RELATIVE = re.compile(r"~-?\d*\.?\d*")
RESERVED = frozenset({
    "and", "break", "continue", "do", "else", "elseif", "end", "false", "for", "function", "if", "in",
    "local", "nil", "not", "or", "repeat", "return", "then", "true", "until", "while",
})
ESCAPES = {
    "\a": "\\a",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
    "\v": "\\v",
    "\\": "\\\\",
    '"': '\\"',
}


def _string(value: str) -> str | None:
    """A double-quoted Luau string literal, or None when the value is not valid UTF-8 text."""
    parts = ['"']
    for char in value:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            return None
        if char in ESCAPES:
            parts.append(ESCAPES[char])
        elif unicodedata.category(char).startswith("C"):
            parts.append(f"\\x{code:02x}" if code < 0x80 else f"\\u{{{code:x}}}")
        else:
            parts.append(char)
    parts.append('"')
    return "".join(parts)


def _key(key: str) -> str | None:
    if IDENTIFIER.fullmatch(key) and key not in RESERVED:
        return key
    rendered = _string(key)
    return None if rendered is None else f"[{rendered}]"


def _number(value) -> str | None:
    if type(value) is int:
        text = str(value)
    else:
        text = repr(float(value)).removesuffix(".0")
    try:
        roundtrip = float(text)
    except (OverflowError, ValueError):
        return None
    return text if math.isfinite(roundtrip) and roundtrip == value else None


def _luau_area_number(value) -> str:
    """The text runner/api.luau emits for a numeric area value."""
    number = float(value)
    if number % 1 == 0:
        return str(int(number))
    return re.sub(r"\.?0+$", "", f"{number:.6f}")


def _area_number(value) -> str | None:
    """A numeric area literal, unless api.luau would round it to a different value."""
    number = float(value)
    emitted = _luau_area_number(number)
    try:
        roundtrip = float(emitted)
    except ValueError:
        return None
    if roundtrip != number:
        return None
    return _number(number)


def _relative_number(value) -> str | None:
    if len(value) != 2 or value[0] != "relative":
        return None
    offset = float(value[1])
    if not math.isfinite(offset):
        return None
    offset_text = _number(offset)
    if offset_text is None:
        return None
    if "e" in offset_text.lower():
        offset_text = format(Decimal(offset_text), "f")
    text = "~" if offset == 0 else "~" + offset_text
    # api.luau passes only this decimal relative form through unchanged.
    return _string(text) if RELATIVE.fullmatch(text) and float(offset_text) == offset else None


def _area_coordinate(value) -> str | None:
    if isinstance(value, (list, tuple)):
        return _relative_number(value)
    return _area_number(value)


def _coordinates(values) -> list[str] | None:
    rendered = [_area_coordinate(value) for value in values]
    return None if any(value is None for value in rendered) else rendered


def _shape_expression(shape: dict) -> str | None:
    kind = shape.get("shape")
    if kind == "cell":
        arguments = _coordinates(shape["at"])
    elif kind == "box":
        arguments = _coordinates((*shape["from"], *shape["to"]))
    elif kind == "sphere":
        radius = _area_number(shape["radius"])
        if radius is None:
            return None
        arguments = [radius]
        if "at" in shape:
            centre = _coordinates(shape["at"])
            if centre is None:
                return None
            arguments += centre
    else:
        return None
    if arguments is None:
        return None
    return f"area.{kind}({', '.join(arguments)})"


def _area_expression(value) -> str | None:
    try:
        area = areas.parse_area(value)
    except areas.AreaError as error:
        raise ValueError(str(error)) from error
    within = area.get("within")
    if within is None:
        return None
    expression = _shape_expression(within)
    if expression is None:
        return None
    for shape in area.get("except") or ():
        removed = _shape_expression(shape)
        if removed is None:
            return None
        expression += f":minus({removed})"
    return expression


def _expression(value, spec) -> str | None:
    if spec["type"] == "area":
        return _area_expression(value)
    scalar(value, spec)
    if type(value) is bool:
        return "true" if value else "false"
    if isinstance(value, str):
        return _string(value)
    return _number(value)


def operation_luau(target, operation, parameters) -> str | None:
    """The Luau line equivalent to a typed operation, or None when no exact line exists."""
    operation, shape = operation_shape(target, operation, parameters)
    positional = []
    for key, spec in shape["positional"]:
        expression = _expression(parameters[key], spec)
        if expression is None:
            return None
        positional.append(expression)
    options = []
    for key, spec in shape["options"].items():
        if key not in parameters:
            continue
        expression = _expression(parameters[key], spec)
        key_text = _key(key)
        if expression is None or key_text is None:
            return None
        options.append(f"{key_text} = {expression}")
    if target is None or "[" in target:
        return None
    name = _string(target)
    if name is None:
        return None
    receiver = f"group({name})" if target.startswith("#") else f"bot({name})"
    arguments = list(positional)
    if options:
        arguments.append("{" + ", ".join(options) + "}")
    return f"{receiver}:{operation}({', '.join(arguments)})"
