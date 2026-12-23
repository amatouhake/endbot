"""Pure pieces of the LLM planning mode of ``/botask``.

The network client lives in ``endbotd.llm``; this module only builds the bounded context,
holds the validated planning prompt, reads the model's JSON, and makes model text safe for chat.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from endbot_core.commands import strip_colors

MAX_CONTEXT_TYPES = 64
MAX_MODEL_TEXT = 200
MAX_STEPS = 16
TYPE_NAME = re.compile(r"^[A-Za-z0-9_:]+$")
NOTE_STEP = re.compile(r"[\"']?note[\"']?\s*:(.*)", re.IGNORECASE | re.DOTALL)
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")

PROMPT = """You plan actions for a Minecraft Bedrock Bot. A player typed one request in chat (English,
Japanese, or Japanese written in romaji). Turn it into a short program in the step language below, or refuse,
or ask one question.
## Step language   (one step per string, at most 16, run in order; ids without "minecraft:")
- come / tp / look / stop (stop only as the single step) / jump [count]
- walk <forward|back|left|right> [seconds|forever]
- hit [entity] [count [interval]|forever] (never players; interval is a number of ticks: hit zombie 3 20)
- mine <block> [count] / mine <block> until <night|morning|full>
- make <item> [count]: obtain items by crafting or smelting; the Bot works out every material, sub-recipe, fuel,
  mining and waiting by itself. Use it for anything that has to be crafted or smelted. Never spell out a recipe.
- give <item> [count|all] / drop <item> [count|all] / put <item> <count|all> [into chest|barrel]
  / take <item> <count|all> [from chest|barrel]
- give everything / drop everything / put everything [into chest|barrel]: every carried item type at that point
- place <crafting_table|furnace|chest|barrel>: puts down one the Bot carries, beside the Bot (no other blocks)
- hold <item> / eat / wait <seconds|morning|noon|evening|night>
forever steps and hit without a count never end, so they must be last. 1分 / 1 minute / ippun = 60 seconds.
ずっと / forever = forever. walk takes at most 600 seconds; wait takes at most 600 seconds.
## Rules
- Write only the steps the request asks for, in its order. Never add steps nobody asked for. Fewer is better.
- "Bring / 渡して / get me X" ends with give X. "Come back / 来て / 戻って" ends with come.
- No count for gathering: pick a sensible small number (8).
- "until night / morning / full" after mine, and wait for a time of day, are steps you have, not future events:
  never refuse them, and steps may follow them.
- Cannot: place other blocks, choose where to place, build, go to coordinates or named places,
  react to future events ("when you are hungry"), affect the server or other players, or create items from nothing.
  Refuse those briefly. Unclear: ask one question.
- If the player wants something the Bot already carries, give it; do not make it again.
- A make/craft request ends with make only; add give only when the player asks to be given or brought the item.
  「作って」 alone does not mean bring it.
- When the item itself is a chest or barrel in give/drop/hold/put/take, write it as minecraft:chest /
  minecraft:barrel. After into/from write plain chest or barrel: put dirt all into chest.
## Examples (context differs)
砂を8個掘って持ってきて → {"steps": ["mine sand 8", "give sand 8"], "note": "砂を8個掘って渡します。"}
30秒右に歩いてからこっち来て → {"steps": ["walk right 30", "come"], "note": "30秒右に歩いてから行きます。"}
dig sand until morning, then drop it → {"steps": ["mine sand until morning", "drop sand all"], "note": "OK."}
make me 4 glass → {"steps": ["make glass 4", "give glass 4"], "note": "I'll smelt 4 glass and bring it."}
チェスト作って置いて全部入れて → {"steps": ["make chest", "place chest", "put everything into chest"], "note": "OK."}
持ち物全部渡して → {"steps": ["give everything"], "note": "持ち物を全部渡します。"}
夜になったら寝て → {"refuse": "「〜になったら」のように後で起きることに反応することはできません。"}
## Output: JSON only, one of {"steps": [...], "note": "..."} | {"refuse": "..."} | {"ask": "..."}
(note/refuse/ask in the player's language)"""


class BadAnswer(ValueError):
    """The model text is not exactly one valid answer object."""


@dataclass(frozen=True)
class Answer:
    """One validated model answer; exactly one of ``steps``, ``refuse`` and ``ask`` is set."""

    steps: tuple[str, ...] = ()
    note: str = ""
    refuse: str | None = None
    ask: str | None = None


def _bare_type(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.lower().removeprefix("minecraft:")
    if not text or len(text) > 64 or not TYPE_NAME.fullmatch(text):
        return None
    return text


def _type_list(values: object, *, players: bool = True) -> list[str]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return []
    types = {_bare_type(value) for value in values}
    if not players:
        types.discard("player")
    return sorted(text for text in types if text is not None)[:MAX_CONTEXT_TYPES]


def build_context(
    *,
    bot: str,
    time_of_day: str,
    inventory: Mapping[str, int],
    visible_blocks: Sequence[str],
    stations_nearby: Sequence[str],
    entities: Sequence[str],
) -> dict:
    """The only facts the planning request may contain, canonical and bounded.

    Item, block and entity identifiers are bare lower-case ids. Inventory entries with non-positive
    or non-integer counts are dropped, as are malformed type names; every list is de-duplicated,
    sorted and capped at 64 types.
    """
    items = {}
    for item, count in inventory.items():
        bare = _bare_type(item)
        try:
            amount = int(count)
        except (TypeError, ValueError):
            continue
        if bare is not None and amount > 0:
            items[bare] = items.get(bare, 0) + amount
    if len(items) > MAX_CONTEXT_TYPES:
        items = {item: items[item] for item in sorted(items)[:MAX_CONTEXT_TYPES]}
    return {
        "bot": str(bot),
        "time_of_day": str(time_of_day),
        "inventory": dict(sorted(items.items())),
        "visible_blocks_nearby": _type_list(visible_blocks),
        "stations_nearby": _type_list(stations_nearby),
        "entities_nearby": _type_list(entities, players=False),
    }


def prompt_text(context: Mapping, sentence: str) -> str:
    """The one user-turn text: rules, then the bounded JSON context and the player's sentence."""
    context_json = json.dumps(dict(context), ensure_ascii=False, separators=(",", ":"))
    return f"{PROMPT}\n\n## Context\n{context_json}\n\n## Request\n{sentence}"


def _object_without_duplicates(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _value in pairs]
    if len(keys) != len(set(keys)):
        raise BadAnswer("the answer has a duplicate key")
    return dict(pairs)


def parse_answer(text: str) -> Answer:
    """Read the model's JSON object, rejecting every shape but steps/note, refuse or ask."""
    try:
        document = json.loads(text, object_pairs_hook=_object_without_duplicates)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError, RecursionError, BadAnswer):
        raise BadAnswer("the answer is not one JSON object") from None
    if not isinstance(document, dict):
        raise BadAnswer("the answer is not one JSON object")
    keys = set(document)
    if "steps" in document:
        if not keys <= {"steps", "note"}:
            raise BadAnswer("steps cannot be combined with refuse or ask")
        steps = document["steps"]
        if (not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS
                or any(not isinstance(step, str) or not step.strip() for step in steps)):
            raise BadAnswer("steps must be 1-16 non-empty strings")
        note = document.get("note", "")
        if not isinstance(note, str):
            raise BadAnswer("note must be a string")
        # A small model sometimes writes the note as the last step. No skill is called note, so it is unambiguous.
        misplaced = NOTE_STEP.fullmatch(steps[-1].strip()) if len(steps) > 1 else None
        if misplaced:
            steps = steps[:-1]
            note = note or misplaced[1].strip().strip("\"'").strip()
        return Answer(tuple(steps), note)
    if keys == {"refuse"} and isinstance(document["refuse"], str) and document["refuse"].strip():
        return Answer(refuse=document["refuse"])
    if keys == {"ask"} and isinstance(document["ask"], str) and document["ask"].strip():
        return Answer(ask=document["ask"])
    raise BadAnswer("the answer must have steps, refuse or ask")


def sanitize_model_text(text: str) -> str:
    """One bounded single-line piece of model text safe to show in chat or a form."""
    cleaned = CONTROL_CHARACTERS.sub("", strip_colors(str(text))).strip()
    if len(cleaned) > MAX_MODEL_TEXT:
        return cleaned[:MAX_MODEL_TEXT - 3] + "..."
    return cleaned
