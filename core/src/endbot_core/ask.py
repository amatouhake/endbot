"""Pure interpretation of natural-language Bot commands for /botask."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from endbot_core.tool_table import BLOCKS

MAX_SENTENCE = 200
MAX_BOTS = 254
MAX_TARGET_CANDIDATES = 253
SKILLS = ("stop", "come", "tp", "hit", "mine", "give", "look", "jump", "walk", "hold", "drop", "eat", "wait")
TARGET_SKILLS = frozenset({"hit", "mine", "give", "hold", "drop"})
ITEM_SKILLS = frozenset({"give", "hold", "drop"})
BOT_DEPENDENT_TARGET_SKILLS = ITEM_SKILLS | {"hit"}
NO_ARGUMENT_SKILLS = frozenset({"stop", "come", "tp", "look", "eat"})
DURATION_SKILLS = frozenset({"walk", "wait"})
SECOND_ROUND_SKILLS = TARGET_SKILLS | DURATION_SKILLS
TYPE_NAME = re.compile(r"^[A-Za-z0-9_:]+$")
NUMERIC_TYPE = re.compile(r"(?:\d+(?:[eE][+-]?\d+)?|0[xX][0-9a-fA-F]+)")
LITERAL_WORD = re.compile(r"(?<![A-Za-z0-9_:])[A-Za-z][A-Za-z0-9_]*(?::[A-Za-z0-9_]+)?(?![A-Za-z0-9_:])")
LITERAL_TYPE = re.compile(r"[a-z][a-z0-9_]*(:[a-z0-9_]+)?")
NUMBER = re.compile(r"[0-9０-９]+")
# A decimal is refused as a whole, never read as integers: digit, point or comma, digit ("0.5", "0,5"), or a point
# with no digit before it (".5", "．5"). A comma after a non-digit ("Alice,3回") is punctuation, not a decimal.
DECIMAL_NUMBER = re.compile(r"[0-9０-９][.．,][0-9０-９]|(?<![0-9０-９])[.．][0-9０-９]")
FULL_WIDTH = str.maketrans("０１２３４５６７８９", "0123456789")
KANJI_NUMBER = re.compile(r"[〇零一二三四五六七八九十百千]+")
KANJI_DIGITS = {
    "〇": 0,
    "零": 0,
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
KANJI_MULTIPLIERS = {"十": 10, "百": 100, "千": 1000}
KANJI_EXCLUDED_PREFIXES = ("一緒", "一番", "一度", "一応", "一気", "一部", "一人")
ASCII_WORD = re.compile(r"[A-Za-z]+")
ENGLISH_ONES = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
ENGLISH_TENS = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
ENGLISH_COUNT_WORDS = {"once": 1, "twice": 2, "thrice": 3}
ENGLISH_NUMBER_WORDS = (frozenset(ENGLISH_ONES) | frozenset(ENGLISH_TENS) | frozenset(ENGLISH_COUNT_WORDS)
                        | frozenset({"hundred"}))
ENGLISH_MAGNITUDE_WORDS = frozenset({
    "hundred", "hundreds", "thousand", "thousands", "million", "millions", "billion", "billions",
})
ENGLISH_LARGE_PHRASE_WORDS = ENGLISH_NUMBER_WORDS | ENGLISH_MAGNITUDE_WORDS | frozenset({"a", "and"})
ENGLISH_ONE_BLOCKERS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "every", "for", "from", "he", "her",
    "him", "his", "in", "is", "it", "its", "me", "my", "of", "on", "or", "our", "please", "she", "than",
    "that", "the", "their", "them", "then", "these", "they", "this", "those", "to", "us", "was", "we", "were",
    "with", "you", "your",
})
LITERAL_STOP_WORDS = ENGLISH_ONE_BLOCKERS | frozenset({"any", "here", "now", "some", "there"})
NEGATIVE_SIGN_CHARACTERS = "-−－"
ENGLISH_NEGATIVE_WORDS = frozenset({"minus", "negative"})
JAPANESE_NEGATIVE_WORD = "マイナス"
ROMAJI_UNIT_NAMES = frozenset({
    "byou", "byo", "fun", "pun", "kai", "ko", "hon", "pon", "bon", "hiki", "piki", "biki", "tai", "mai",
})
ROMAJI_TIME_UNITS = frozenset({"byou", "byo", "fun", "pun"})
ROMAJI_SOUND_CHANGES = {
    "ikko": (1, "ko"),
    "ikkai": (1, "kai"),
    "ippon": (1, "pon"),
    "ippiki": (1, "piki"),
    "ippun": (1, "pun"),
    "sanpun": (3, "pun"),
    "yonpun": (4, "pun"),
    "rokko": (6, "ko"),
    "roppon": (6, "pon"),
    "roppiki": (6, "piki"),
    "roppun": (6, "pun"),
    "hakko": (8, "ko"),
    "hachiko": (8, "ko"),
    "happon": (8, "pon"),
    "happiki": (8, "piki"),
    "happun": (8, "pun"),
    "jukko": (10, "ko"),
    "jikko": (10, "ko"),
    "jukkai": (10, "kai"),
    "jikkai": (10, "kai"),
    "juppon": (10, "pon"),
    "jippon": (10, "pon"),
    "juppun": (10, "pun"),
    "jippun": (10, "pun"),
    "juppiki": (10, "piki"),
    "jippiki": (10, "piki"),
    "hyakko": (100, "ko"),
    "hyappon": (100, "pon"),
    "hyappiki": (100, "piki"),
    "hyakkai": (100, "kai"),
    "sanbon": (3, "bon"),
    "sanbiki": (3, "biki"),
    "nihon": (2, "hon"),
    "nihiki": (2, "hiki"),
    "yonhon": (4, "hon"),
    "gohon": (5, "hon"),
    "nanahon": (7, "hon"),
}
NOT_ITEMS = frozenset({"all", "stack", "offhand", "head", "chest", "legs", "feet"})
SKILL_WORDS = frozenset(SKILLS)
Role = Literal["count", "every"]

UNITS: tuple[tuple[str, Role, int], ...] = (
    ("ticks", "every", 1),
    ("tick", "every", 1),
    ("ティック", "every", 1),
    ("times", "count", 1),
    ("seconds", "every", 20),
    ("second", "every", 20),
    ("minutes", "every", 1200),
    ("minute", "every", 1200),
    ("mins", "every", 1200),
    ("min", "every", 1200),
    ("分", "every", 1200),
    ("secs", "every", 20),
    ("sec", "every", 20),
    ("byou", "every", 20),
    ("byo", "every", 20),
    ("fun", "every", 1200),
    ("pun", "every", 1200),
    ("kai", "count", 1),
    ("ko", "count", 1),
    ("hon", "count", 1),
    ("pon", "count", 1),
    ("bon", "count", 1),
    ("hiki", "count", 1),
    ("piki", "count", 1),
    ("biki", "count", 1),
    ("tai", "count", 1),
    ("mai", "count", 1),
    ("回", "count", 1),
    ("つ", "count", 1),
    ("個", "count", 1),
    ("本", "count", 1),
    ("匹", "count", 1),
    ("体", "count", 1),
    ("枚", "count", 1),
    ("秒", "every", 20),
    ("x", "count", 1),
    ("t", "every", 1),
    ("s", "every", 20),
)
UNITS_LONGEST_FIRST = tuple(sorted(UNITS, key=lambda entry: len(entry[0]), reverse=True))
UNIT_DETAILS = {unit: (role, multiplier) for unit, role, multiplier in UNITS}
INTERVAL_MARKERS = ("おきに", "ごとに", "every")


def _build_romaji_numbers() -> dict[str, int]:
    ones = {
        1: ("ichi",),
        2: ("ni",),
        3: ("san",),
        4: ("yon", "shi"),
        5: ("go",),
        6: ("roku",),
        7: ("nana", "shichi"),
        8: ("hachi",),
        9: ("kyuu", "kyu"),
    }
    ten_forms = ("juu", "ju")
    forms: dict[str, int] = {}

    def add(value: int, surface: str) -> None:
        forms.setdefault(surface, value)

    for value, one_forms in ones.items():
        for one in one_forms:
            add(value, one)
    for ten in ten_forms:
        add(10, ten)
        for digit in range(1, 10):
            for one in ones[digit]:
                add(10 + digit, ten + one)
    for tens_digit in range(2, 10):
        for tens_one in ones[tens_digit]:
            for ten in ten_forms:
                tens_form = tens_one + ten
                add(tens_digit * 10, tens_form)
                for digit in range(1, 10):
                    for one in ones[digit]:
                        add(tens_digit * 10 + digit, tens_form + one)
    add(100, "hyaku")
    for surface, value in tuple(forms.items()):
        if value < 100:
            add(100 + value, f"hyaku{surface}")
    return forms


ROMAJI_NUMBERS = _build_romaji_numbers()
ROMAJI_NUMBER_FORMS = tuple(sorted(ROMAJI_NUMBERS.items(), key=lambda item: len(item[0]), reverse=True))

MINE_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("oak_log", "Oak Log / オークの原木"),
    ("spruce_log", "Spruce Log / トウヒの原木"),
    ("birch_log", "Birch Log / シラカバの原木"),
    ("jungle_log", "Jungle Log / ジャングルの原木"),
    ("acacia_log", "Acacia Log / アカシアの原木"),
    ("dark_oak_log", "Dark Oak Log / ダークオークの原木"),
    ("mangrove_log", "Mangrove Log / マングローブの原木"),
    ("cherry_log", "Cherry Log / サクラの原木"),
    ("pale_oak_log", "Pale Oak Log / ペールオークの原木"),
    ("poplar_log", "Poplar Log / ポプラの原木"),
    ("bamboo_block", "Bamboo Block / 竹ブロック"),
    ("crimson_stem", "Crimson Stem / 真紅の幹"),
    ("warped_stem", "Warped Stem / 歪んだ幹"),
    ("stone", "Stone / 石"),
    ("cobblestone", "Cobblestone / 丸石"),
    ("deepslate", "Deepslate / 深層岩"),
    ("dirt", "Dirt / 土"),
    ("grass_block", "Grass Block / 草ブロック"),
    ("sand", "Sand / 砂"),
    ("gravel", "Gravel / 砂利"),
    ("clay", "Clay / 粘土"),
    ("coal_ore", "Coal Ore / 石炭鉱石"),
    ("iron_ore", "Iron Ore / 鉄鉱石"),
    ("copper_ore", "Copper Ore / 銅鉱石"),
    ("gold_ore", "Gold Ore / 金鉱石"),
    ("redstone_ore", "Redstone Ore / レッドストーン鉱石"),
    ("lapis_ore", "Lapis Lazuli Ore / ラピスラズリ鉱石"),
    ("diamond_ore", "Diamond Ore / ダイヤモンド鉱石"),
    ("emerald_ore", "Emerald Ore / エメラルド鉱石"),
    ("deepslate_coal_ore", "Deepslate Coal Ore / 深層石炭鉱石"),
    ("deepslate_iron_ore", "Deepslate Iron Ore / 深層鉄鉱石"),
    ("deepslate_copper_ore", "Deepslate Copper Ore / 深層銅鉱石"),
    ("deepslate_gold_ore", "Deepslate Gold Ore / 深層金鉱石"),
    ("deepslate_redstone_ore", "Deepslate Redstone Ore / 深層レッドストーン鉱石"),
    ("deepslate_lapis_ore", "Deepslate Lapis Lazuli Ore / 深層ラピスラズリ鉱石"),
    ("deepslate_diamond_ore", "Deepslate Diamond Ore / 深層ダイヤモンド鉱石"),
    ("deepslate_emerald_ore", "Deepslate Emerald Ore / 深層エメラルド鉱石"),
    ("netherrack", "Netherrack / ネザーラック"),
    ("obsidian", "Obsidian / 黒曜石"),
    ("andesite", "Andesite / 安山岩"),
    ("diorite", "Diorite / 閃緑岩"),
    ("granite", "Granite / 花崗岩"),
)

SKILL_DESCRIPTIONS = {
    "stop": "Stop what the Bot is doing. Japanese: 止まって.",
    "come": "Walk to the speaker, teleporting only when it cannot walk there. Japanese: 来て/こっち来て.",
    "tp": "Teleport to the speaker at once. Japanese: テレポートして/ワープして. Romaji: terepooto shite, waapu shite.",
    "hit": "Hit or attack an entity, possibly repeatedly. Japanese: 殴って/攻撃して/倒して.",
    "mine": "Mine, break, or collect blocks. Japanese: 掘って/壊して/集めて.",
    "give": "Give or hand items to the speaker, not drop or throw them away. Japanese: 渡して/ちょうだい/くれ.",
    "look": "Turn to face the speaker. Japanese: 見て. Romaji: mite.",
    "jump": "Jump in place, possibly several times. Japanese: ジャンプして. Romaji: janpu.",
    "walk": "Walk forward, back, left or right for a short time. Japanese: 歩いて/前に歩いて. "
            "Romaji: mae ni aruite.",
    "hold": "Hold or select an item the Bot carries. Japanese: 持って. Romaji: motte.",
    "drop": "Drop or throw away an item here, not give it to the speaker. Japanese: 捨てて. Romaji: sutete.",
    "eat": "Eat food. Japanese: 食べて. Romaji: tabete.",
    "wait": "Wait for a duration or until a time of day. Japanese: 待って/朝まで/昼まで/夕方まで/夜まで. "
            "Romaji: matte/asa made/yoru made.",
    "other": "None of the above.",
}


@dataclass(frozen=True)
class NumberMention:
    """One integer in the sentence; ``role`` is None when the model must assign it."""

    value: int
    position: int
    unit: str | None
    role: Role | None
    end: int
    multiplier: int = 1
    digits_end: int = -1
    half: bool = False

    @property
    def digit_span(self) -> tuple[int, int]:
        """The sign and digits only, without the unit, so a unit spelled like a Bot name never hides the number."""
        return self.position, self.digits_end if self.digits_end >= 0 else self.end

    @property
    def scaled_value(self) -> int:
        """The value in the unit chain uses: ticks for an interval, otherwise the count itself."""
        return self.value * self.multiplier


@dataclass(frozen=True)
class Extracted:
    """The deterministic facts extracted from a capped sentence."""

    sentence: str
    bots: tuple[str, ...]
    numbers: tuple[NumberMention, ...]
    mentioned_bots: tuple[str, ...]
    bot: str | None
    literal_words: tuple[str, ...]
    refusal: str | None
    literal_spans: tuple[tuple[int, int, str], ...] = ()


@dataclass(frozen=True)
class Questions:
    """A Decisions API ``questions`` body plus the synthetic-key mappings needed to read it."""

    input: str
    questions: dict[str, dict[str, Any]]
    bot_keys: dict[str, str] = field(default_factory=dict)
    target_keys: dict[str, str] = field(default_factory=dict)
    number_keys: dict[str, int] = field(default_factory=dict)
    purpose: str = "first"
    skill: str | None = None

    def read(self, response: Mapping[str, Any]) -> Answers:
        """Pair a response with these questions; synthetic keys cannot be read without them."""
        return Answers(self, response)


@dataclass(frozen=True)
class Answers:
    """A Decisions response together with the Questions object that produced its keys."""

    questions: Questions
    response: Mapping[str, Any]


AnswerInput = Answers | tuple[Questions, Mapping[str, Any]] | Mapping[str, Any]


@dataclass(frozen=True)
class Plan:
    bot: str
    skill: str
    target: str | None
    count: int | None
    every: int | None
    step: str
    confidence: float


@dataclass(frozen=True)
class Candidates:
    plans: tuple[Plan, ...]
    confidence: float


@dataclass(frozen=True)
class Refusal:
    reason: str
    bot: str | None = None


@dataclass(frozen=True)
class _ReadAnswer:
    key: str
    kind: str
    choice: str | None
    noul: float | None
    confidence: float
    probabilities: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class _Built:
    outcome: Plan | Refusal
    contributions: dict[str, float]
    answers: dict[str, _ReadAnswer]


class _BadAnswer(Exception):
    pass


def _ascii_word_character(character: str) -> bool:
    return character.isascii() and (character.isalnum() or character in "_:")


def _unit_at(text: str, position: int) -> tuple[str, Role, int, int] | None:
    for unit, role, multiplier in UNITS_LONGEST_FIRST:
        end = position + len(unit)
        if text[position:end].lower() != unit:
            continue
        if unit.isascii() and end < len(text) and _ascii_word_character(text[end]):
            half_end = end + 3
            glued_half = (unit in ROMAJI_TIME_UNITS and text[end:half_end].lower() == "han"
                          and (half_end == len(text) or not _ascii_word_character(text[half_end])))
            if not glued_half:
                continue
        return unit, role, multiplier, end
    return None


def _marker_at(text: str, position: int) -> int | None:
    for marker in INTERVAL_MARKERS:
        end = position + len(marker)
        if text[position:end].lower() != marker:
            continue
        if marker.isascii() and end < len(text) and _ascii_word_character(text[end]):
            continue
        return end
    return None


def _skip_spaces(text: str, position: int) -> int:
    while position < len(text) and text[position].isspace():
        position += 1
    return position


def _hard_boundary_text(text: str, cells: Sequence[tuple[int, int]]) -> str:
    if not cells:
        return text
    characters = list(text)
    for start, end in cells:
        for position in range(max(0, start), min(len(text), end)):
            characters[position] = "\0"
    return "".join(characters)


def _negative_sign_start(text: str, start: int, *, english_number: bool) -> int | None:
    if start == 0 or text[start - 1] not in NEGATIVE_SIGN_CHARACTERS:
        return None
    sign = start - 1
    if english_number and text[sign] == "-":
        word_end = sign
        word_start = word_end
        while word_start and text[word_start - 1].isascii() and text[word_start - 1].isalpha():
            word_start -= 1
        number_words = ENGLISH_NUMBER_WORDS | ENGLISH_MAGNITUDE_WORDS
        if word_start < word_end and text[word_start:word_end].lower() in number_words:
            return None
    return sign


def _negative_word_start(text: str, start: int) -> int | None:
    if text[:start].endswith(JAPANESE_NEGATIVE_WORD):
        return start - len(JAPANESE_NEGATIVE_WORD)
    position = start
    while position and text[position - 1].isspace():
        position -= 1
    end = position
    while position and text[position - 1].isascii() and text[position - 1].isalpha():
        position -= 1
    if position < end and text[position:end].lower() in ENGLISH_NEGATIVE_WORDS:
        return position
    return None


def _negative_start(text: str, start: int, *, english_number: bool) -> int | None:
    sign = _negative_sign_start(text, start, english_number=english_number)
    return sign if sign is not None else _negative_word_start(text, start)


def _spaced_unit_at(text: str, position: int) -> tuple[str, Role, int, int] | None:
    return _unit_at(text, _skip_spaces(text, position))


def _finished_number(text: str, position: int, value: int, digits_end: int,
                     found: tuple[str, Role, int, int] | None) -> NumberMention:
    unit: str | None = None
    role: Role | None = None
    multiplier = 1
    end = digits_end
    if found is not None:
        unit, role, multiplier, end = found
        marker_end = _marker_at(text, _skip_spaces(text, end))
        if marker_end is not None:
            end = marker_end
    return NumberMention(value, position, unit, role, end, multiplier, digits_end)


def _digit_numbers(text: str, mention_cells: Sequence[tuple[int, int]] = ()) -> list[NumberMention]:
    scan = _hard_boundary_text(text, mention_cells)
    numbers = []
    for match in NUMBER.finditer(scan):
        start, digits_end = match.span()
        if start and _ascii_word_character(scan[start - 1]):
            continue
        found = _spaced_unit_at(text, digits_end)
        if (found is None and digits_end < len(scan) and _ascii_word_character(scan[digits_end])
                and not scan[digits_end].isalpha()):
            continue
        value = int(match.group(0).translate(FULL_WIDTH))
        number_start = start
        if start and scan[start - 1] in "+-":
            number_start = start - 1
            if scan[start - 1] == "-":
                value = -value
        numbers.append(_finished_number(text, number_start, value, digits_end, found))
    return numbers


def _kanji_character(character: str) -> bool:
    return ("\u3400" <= character <= "\u4dbf" or "\u4e00" <= character <= "\u9fff"
            or "\uf900" <= character <= "\ufaff" or character == "々")


def _kanji_number_neighbor(character: str) -> bool:
    return (_kanji_character(character) or _ascii_word_character(character)
            or "０" <= character <= "９")


def _kanji_stands_alone(text: str, start: int, end: int) -> bool:
    before = start == 0 or not _kanji_number_neighbor(text[start - 1])
    after = end == len(text) or not _kanji_number_neighbor(text[end])
    return before and after


def _parse_kanji_number(surface: str) -> int | None:
    total = 0
    pending: int | None = None
    last_multiplier = 10000
    for character in surface:
        digit = KANJI_DIGITS.get(character)
        if digit is not None:
            if pending is not None:
                return None
            pending = digit
            continue
        multiplier = KANJI_MULTIPLIERS[character]
        if multiplier >= last_multiplier or pending == 0:
            return None
        total += (pending if pending is not None else 1) * multiplier
        pending = None
        last_multiplier = multiplier
    if pending is not None:
        if pending == 0 and total:
            return None
        total += pending
    return total if total <= 9999 else None


def _japanese_marker_at(text: str, position: int) -> int | None:
    for marker in ("おきに", "ごとに"):
        if text.startswith(marker, position):
            return position + len(marker)
    return None


def _kanji_numbers(text: str, mention_cells: Sequence[tuple[int, int]] = ()) -> list[NumberMention]:
    scan = _hard_boundary_text(text, mention_cells)
    numbers = []
    for match in KANJI_NUMBER.finditer(scan):
        start, digits_end = match.span()
        surface = match.group(0)
        parsed = _parse_kanji_number(surface)
        if (parsed is None or (start and scan[start - 1] in "万億兆")
                or any(scan.startswith(prefix, start) for prefix in KANJI_EXCLUDED_PREFIXES)):
            continue
        sign_start = _negative_start(scan, start, english_number=False)
        number_start = sign_start if sign_start is not None else start
        value = -parsed if sign_start is not None else parsed
        if surface == "十" and text[digits_end:digits_end + 1] == "分":
            unit_end = digits_end + 1
            if _japanese_marker_at(text, _skip_spaces(text, unit_end)) is not None:
                found = ("分", "every", 1200, unit_end)
                numbers.append(_finished_number(text, number_start, value, digits_end, found))
            continue
        unit_position = _skip_spaces(text, digits_end)
        found = _unit_at(text, unit_position)
        if found is None and not _kanji_stands_alone(scan, start, digits_end):
            continue
        numbers.append(_finished_number(text, number_start, value, digits_end, found))
    return numbers


def _english_boundary_character(character: str) -> bool:
    return character.isalnum() or character in "_:'’"


def _english_start_boundary(text: str, start: int) -> bool:
    return (start == 0 or not _english_boundary_character(text[start - 1])
            or text[:start].endswith(JAPANESE_NEGATIVE_WORD))


def _english_end_boundary(text: str, end: int) -> bool:
    return end == len(text) or not _english_boundary_character(text[end])


def _english_words_joined(text: str, left: tuple[str, int, int], right: tuple[str, int, int]) -> bool:
    separator = text[left[2]:right[1]]
    return separator == "-" or (bool(separator) and separator.isspace())


def _small_english_number(text: str, words: list[tuple[str, int, int]], index: int) -> tuple[int, int] | None:
    word = words[index][0]
    if word in ENGLISH_ONES:
        return ENGLISH_ONES[word], index + 1
    if word not in ENGLISH_TENS:
        return None
    value = ENGLISH_TENS[word]
    end_index = index + 1
    if end_index < len(words) and _english_words_joined(text, words[index], words[end_index]):
        continuation = ENGLISH_ONES.get(words[end_index][0])
        if continuation is not None and 1 <= continuation <= 9:
            value += continuation
            end_index += 1
    return value, end_index


def _english_hundred_start(word: str) -> int | None:
    if word == "a":
        return 1
    value = ENGLISH_ONES.get(word)
    return value if value is not None and 1 <= value <= 9 else None


def _english_number_at(text: str, words: list[tuple[str, int, int]], index: int) -> tuple[int, int] | None:
    base = _english_hundred_start(words[index][0])
    if (base is None or index + 1 >= len(words) or words[index + 1][0] != "hundred"
            or not _english_words_joined(text, words[index], words[index + 1])):
        return _small_english_number(text, words, index)
    value = base * 100
    end_index = index + 2
    if end_index < len(words) and _english_words_joined(text, words[end_index - 1], words[end_index]):
        continuation_index = end_index
        if words[continuation_index][0] == "and":
            if (continuation_index + 1 >= len(words)
                    or not _english_words_joined(text, words[continuation_index], words[continuation_index + 1])):
                return value, end_index
            continuation_index += 1
        continuation = _small_english_number(text, words, continuation_index)
        if continuation is not None:
            extra, end_index = continuation
            value += extra
    return value, end_index


def _terminal_punctuation_only(text: str, position: int) -> bool:
    return all(character.isspace() or character in ".!?,;。！？、…" for character in text[position:])


def _followed_by_english_magnitude(text: str, end: int) -> bool:
    match = ASCII_WORD.match(text, _skip_spaces(text, end))
    return match is not None and match.group(0).lower() in ENGLISH_MAGNITUDE_WORDS


def _english_large_phrase_end(text: str, words: list[tuple[str, int, int]], index: int) -> int:
    end_index = index
    while (end_index < len(words) and _english_words_joined(text, words[end_index - 1], words[end_index])
           and words[end_index][0] in ENGLISH_LARGE_PHRASE_WORDS):
        end_index += 1
    return end_index


def _one_is_supported(text: str, end: int) -> bool:
    position = _skip_spaces(text, end)
    if position == len(text) or _terminal_punctuation_only(text, position):
        return True
    if _unit_at(text, position) is not None or _kanji_character(text[position]):
        return True
    match = ASCII_WORD.match(text, position)
    if match is None:
        return False
    word = match.group(0).lower()
    return word not in ENGLISH_ONE_BLOCKERS and word not in ENGLISH_NUMBER_WORDS


def _english_numbers(text: str, mention_cells: Sequence[tuple[int, int]] = ()) -> list[NumberMention]:
    scan = _hard_boundary_text(text, mention_cells)
    words = [(match.group(0).lower(), match.start(), match.end()) for match in ASCII_WORD.finditer(scan)]
    numbers = []
    index = 0
    while index < len(words):
        word, start, word_end = words[index]
        next_index = index + 1
        if not _english_start_boundary(scan, start):
            index = next_index
            continue
        sign_start = _negative_start(scan, start, english_number=True)
        number_start = sign_start if sign_start is not None else start
        sign = -1 if sign_start is not None else 1
        if word in ENGLISH_COUNT_WORDS:
            if _english_end_boundary(scan, word_end):
                value = sign * ENGLISH_COUNT_WORDS[word]
                numbers.append(NumberMention(value, number_start, None, "count", word_end, 1, word_end))
            index = next_index
            continue
        parsed = _english_number_at(scan, words, index)
        if parsed is not None:
            value, end_index = parsed
            phrase_end = words[end_index - 1][2]
            large = _followed_by_english_magnitude(scan, phrase_end)
            if _english_end_boundary(scan, phrase_end) and not large:
                bare_one = end_index == index + 1 and word == "one"
                if not bare_one or _one_is_supported(text, phrase_end):
                    found = _spaced_unit_at(text, phrase_end)
                    numbers.append(_finished_number(text, number_start, sign * value, phrase_end, found))
            next_index = _english_large_phrase_end(scan, words, end_index) if large else end_index
        index = next_index
    return numbers


def _romaji_boundaries(text: str, start: int, end: int) -> bool:
    before = start == 0 or not _ascii_word_character(text[start - 1])
    after = end == len(text) or not _ascii_word_character(text[end])
    return before and after


def _embedded_romaji_sound_change(surface: str) -> tuple[int, str, int] | None:
    sound_forms = sorted(ROMAJI_SOUND_CHANGES, key=len, reverse=True)
    for sound_surface in sound_forms:
        small_value, counter = ROMAJI_SOUND_CHANGES[sound_surface]
        if len(sound_surface) >= len(surface) or not surface.endswith(sound_surface):
            continue
        prefix_value = ROMAJI_NUMBERS.get(surface[:-len(sound_surface)])
        if prefix_value is None:
            continue
        if small_value == 10:
            if 2 <= prefix_value <= 9:
                total = prefix_value * 10
                valid = True
            elif prefix_value == 100 or 102 <= prefix_value <= 109:
                total = 100 + max(1, prefix_value % 100) * 10
                valid = True
            else:
                total = 0
                valid = False
        elif small_value == 100:
            total = 0
            valid = False
        else:
            total = prefix_value + small_value
            valid = prefix_value % 10 == 0 and total <= 199
        if valid:
            return total, counter, len(surface) - len(counter)
    return None


def _glued_romaji_number(surface: str) -> tuple[int, str, int] | None:
    for number_surface, value in ROMAJI_NUMBER_FORMS:
        if len(number_surface) >= len(surface) or not surface.startswith(number_surface):
            continue
        counter = surface[len(number_surface):]
        if counter in ROMAJI_UNIT_NAMES:
            return value, counter, len(number_surface)
    if surface in ROMAJI_SOUND_CHANGES:
        value, counter = ROMAJI_SOUND_CHANGES[surface]
        return value, counter, len(surface) - len(counter)
    return _embedded_romaji_sound_change(surface)


def _romaji_numbers(text: str, mention_cells: Sequence[tuple[int, int]] = ()) -> list[NumberMention]:
    scan = _hard_boundary_text(text, mention_cells)
    matches = list(ASCII_WORD.finditer(scan))
    numbers = []
    index = 0
    while index < len(matches):
        match = matches[index]
        start, end = match.span()
        next_index = index + 1
        if _romaji_boundaries(scan, start, end):
            surface = match.group(0).lower()
            glued = _glued_romaji_number(surface)
            half_base = None
            if glued is None and surface.endswith("han"):
                half_base = surface[:-3]
                glued = _glued_romaji_number(half_base)
            if glued is not None:
                value, counter, number_length = glued
                if half_base is None or counter in ROMAJI_TIME_UNITS:
                    role, multiplier = UNIT_DETAILS[counter]
                    digits_end = start + number_length
                    counter_end = end if half_base is None else start + len(half_base)
                    found = (counter, role, multiplier, counter_end)
                    numbers.append(_finished_number(text, start, value, digits_end, found))
            elif surface in ROMAJI_NUMBERS and end + 1 < len(text) and text[end] == " ":
                following = ASCII_WORD.match(text, end + 1)
                counter = following.group(0).lower() if following is not None else ""
                if (following is not None and counter in ROMAJI_UNIT_NAMES
                        and _romaji_boundaries(text, following.start(), following.end())):
                    role, multiplier = UNIT_DETAILS[counter]
                    found = (counter, role, multiplier, following.end())
                    numbers.append(_finished_number(text, start, ROMAJI_NUMBERS[surface], end, found))
                    if not _overlaps(following.start(), following.end(), mention_cells):
                        next_index = index + 2
        index = next_index
    return numbers


def _numbers(text: str, mention_cells: Sequence[tuple[int, int]] = ()) -> tuple[NumberMention, ...]:
    numbers = [
        *_digit_numbers(text, mention_cells),
        *_kanji_numbers(text, mention_cells),
        *_english_numbers(text, mention_cells),
        *_romaji_numbers(text, mention_cells),
    ]
    return tuple(sorted(numbers, key=lambda number: (number.position, number.end)))


def _half_suffix_end(text: str, position: int) -> int | None:
    position = _skip_spaces(text, position)
    if text.startswith("半", position):
        return position + 1
    if text[position:position + 3].lower() == "han":
        end = position + 3
        if end == len(text) or not _ascii_word_character(text[end]):
            return end
    return None


def _half_time_numbers(text: str, numbers: Sequence[NumberMention],
                       mentions: Sequence[tuple[int, int, str]]) -> tuple[tuple[NumberMention, ...], bool]:
    converted = []
    invalid = False
    mention_cells = [(start, end) for start, end, _ in mentions]
    for number in numbers:
        if number.multiplier not in (20, 1200):
            converted.append(number)
            continue
        half_end = _half_suffix_end(text, number.end)
        if half_end is None or _overlaps(number.end, half_end, mention_cells):
            converted.append(number)
            continue
        if number.multiplier == 20:
            converted.append(replace(number, end=half_end, half=True))
            invalid = True
            continue
        sign = -1 if number.value < 0 else 1
        seconds = number.value * 60 + sign * 30
        converted.append(replace(number, value=seconds, multiplier=20, end=half_end, half=True))
    return tuple(converted), invalid


def _mention_spans(sentence: str, bots: Sequence[str]) -> tuple[tuple[int, int, str], ...]:
    spans = []
    for name in bots:
        if not name:
            continue
        if name.isascii():
            for match in re.finditer(re.escape(name), sentence, re.IGNORECASE | re.ASCII):
                start, end = match.span()
                before = start > 0 and (sentence[start - 1].isalnum() or sentence[start - 1] == "_")
                after = end < len(sentence) and (sentence[end].isalnum() or sentence[end] == "_")
                if not before and not after:
                    spans.append((start, end, name))
        else:
            start = sentence.find(name)
            while start >= 0:
                end = start + len(name)
                spans.append((start, end, name))
                start = sentence.find(name, end)
    return tuple(sorted(spans))


def _overlaps(start: int, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    return any(start < other_end and end > other_start for other_start, other_end in spans)


def _literal_spans(sentence: str, bots: Sequence[str], mentions: Sequence[tuple[int, int, str]],
                   numbers: Sequence[NumberMention]) -> tuple[tuple[int, int, str], ...]:
    covered = [(start, end) for start, end, _ in mentions]
    covered += [(number.position, number.end) for number in numbers]
    names = {name.casefold() for name in bots}
    words = []
    for match in LITERAL_WORD.finditer(sentence):
        word = match.group(0).lower()
        if (not 2 <= len(word) <= 64 or not LITERAL_TYPE.fullmatch(word) or word in SKILL_WORDS
                or word in LITERAL_STOP_WORDS or word.casefold() in names or _overlaps(*match.span(), covered)):
            continue
        words.append((match.start(), match.end(), word))
    return tuple(words)


def extract(sentence: str, bots: Sequence[str]) -> Extracted:
    """Extract numbers, Bot mentions, and literal type words from at most 200 characters."""
    capped = sentence[:MAX_SENTENCE]
    bot_tuple = tuple(bots)
    refusal = None
    if len(sentence) > MAX_SENTENCE:
        refusal = "too_long"
    elif not bot_tuple:
        refusal = "no_bots"
    elif len(bot_tuple) > MAX_BOTS:
        refusal = "too_many_bots"
    elif DECIMAL_NUMBER.search(capped):
        refusal = "decimal_number"
    mentions = _mention_spans(capped, bot_tuple)
    mention_cells = [(start, end) for start, end, _ in mentions]
    numbers = () if refusal == "decimal_number" else tuple(
        number for number in _numbers(capped, mention_cells) if not _overlaps(*number.digit_span, mention_cells))
    numbers, mentions = _settle_unit_mentions(numbers, mentions)
    numbers, invalid_half = _half_time_numbers(capped, numbers, mentions)
    if invalid_half and refusal is None:
        refusal = "invalid_number"
    mentioned = tuple(dict.fromkeys(name for _, _, name in mentions))
    fixed = mentioned[0] if len(mentioned) == 1 else None
    literal_spans = _literal_spans(capped, bot_tuple, mentions, numbers)
    literals = tuple(word for _, _, word in literal_spans)
    return Extracted(capped, bot_tuple, numbers, mentioned, fixed, literals, refusal, literal_spans)


def _settle_unit_mentions(numbers: tuple[NumberMention, ...], mentions: Sequence[tuple[int, int, str]]):
    """Decide each word that is both a unit and a Bot name; such a word never fixes the Bot by itself.

    When the sentence names a Bot somewhere else ("Kai zombie wo 3 kai nagutte", or "Alice ... 5 ko" with a Bot
    named Ko), the word is the unit. Otherwise ("mine dirt 5 Fun", "mine dirt 5 ko" with Ko online) it is truly
    ambiguous: the number keeps the unit's multiplier but loses its fixed role, and the word is not a mention, so
    the model both picks the Bot from the list and says whether the number is a count or an interval.
    """
    kept_numbers = []
    unit_cells = []
    for number in numbers:
        cell = (number.digit_span[1], number.end)
        overlapping = [mention for mention in mentions if _overlaps(mention[0], mention[1], [cell])]
        if any(mention[0] < cell[0] or mention[1] > cell[1] for mention in overlapping):
            # A longer Bot name only starts with the unit ("2 Byou Bot"): the name wins, the number is bare.
            kept_numbers.append(replace(number, unit=None, role=None, multiplier=1, end=cell[0]))
            continue
        if overlapping:
            unit_cells.append(cell)
            if not any(not _overlaps(other[0], other[1], [cell]) for other in mentions):
                number = replace(number, role=None)
        kept_numbers.append(number)
    kept_mentions = tuple(mention for mention in mentions if not _overlaps(mention[0], mention[1], unit_cells))
    return tuple(kept_numbers), kept_mentions


def _choice(instructions: str, criteria: Mapping[str, str]) -> dict[str, Any]:
    return {"type": "choice", "instructions": instructions, "criteria": dict(criteria)}


def _number_context(sentence: str, position: int) -> str:
    start = max(0, position - 12)
    end = min(len(sentence), position + 16)
    return sentence[start:end]


def first_questions(extracted: Extracted, bots: Sequence[str]) -> Questions:
    """Build the first Decisions request: scope, skill, Bot if needed, and unassigned numbers."""
    if extracted.refusal is not None:
        return Questions(extracted.sentence, {})
    bot_tuple = tuple(bots)
    questions: dict[str, dict[str, Any]] = {
        "scope": {
            "type": "noul",
            # Measured against gemini-decision-2 (2026-12-19): without the imperative hint, "Alice hit the cow" read as
            # a past-tense statement (P(yes) 0.03); without the count hint, "3 times" read as several actions;
            # without the romaji hint, "Alice kite" (come here) scored 0.08. Two targets or a sequence of the same
            # kind ("mine stone and then mine dirt") must stay out: 0.01 with the "one step" wording.
            "instructions": "The input was typed by a player as a command to a Minecraft Bot, usually starting with "
                            "the Bot's name, so read 'Alice hit the cow' as the command 'Alice, hit the cow', not as "
                            "a past-tense statement. Japanese may be written in romaji, such as 'Alice kite' "
                            "(come here) or 'tomatte' (stop). Does it ask the Bot to do exactly one step, using one "
                            "of these kinds of action: stop, come, teleport, hit/attack, mine/break/collect, "
                            "give/hand over, look, jump, walk, hold, drop, eat, or wait? "
                            "A count, a repetition or an interval on one target (3 times, every 2 seconds) is still "
                            "one step; two targets or a sequence (mine stone and then dirt) are separate steps.",
            "criteria": {
                "true_description": "One step of one kind from that list, with or without a count or interval, "
                                    "even if details are uncertain.",
                "false_description": "Conversation, a question, a different kind of action, or two or more steps, "
                                     "even of the same kind.",
            },
        },
        # Measured (2026-12-19): with the same imperative hint as scope, English "hit" commands rose from 0.78 to
        # 0.97-0.99, so they no longer fall into the confirmation form; the romaji hint lifts "Alice tuti wo goko
        # hotte" from 0.69 to 0.96.
        "skill": _choice(
            "The input is a player's command to a Minecraft Bot, so read 'Alice hit the cow' as the command "
            "'Alice, hit the cow', not as a past-tense statement. Japanese may be written in romaji, such as "
            "'tsuchi wo hotte' (mine dirt) or 'kite' (come here). Choose the single Bot skill it requests.",
            SKILL_DESCRIPTIONS,
        ),
    }
    bot_keys: dict[str, str] = {}
    if extracted.bot is None:
        width = max(2, len(str(len(bot_tuple))))
        bot_keys = {f"b{index:0{width}d}": name for index, name in enumerate(bot_tuple, 1)}
        criteria = {key: name for key, name in bot_keys.items()}
        # Measured (2026-12-19): "come here" / "来て" answer unnamed 0.95; "Goldie come here" with Goldie offline
        # answers other 0.98, so an unlisted name is never mistaken for an unnamed request.
        criteria["other"] = "A Bot, player or person not in this list is named or meant."
        criteria["unnamed"] = "No Bot is named or meant; the request could go to any Bot."
        questions["bot"] = _choice(
            "Choose which Bot the input addresses or means. Use unnamed when the input names or means no Bot at "
            "all; use other when it names a Bot, player or person that is not listed.",
            criteria,
        )
    number_keys: dict[str, int] = {}
    unassigned = [index for index, number in enumerate(extracted.numbers) if number.role is None]
    for question_index, number_index in enumerate(unassigned, 1):
        number = extracted.numbers[number_index]
        key = f"n{question_index}"
        number_keys[key] = number_index
        context = _number_context(extracted.sentence, number.position)
        questions[key] = _choice(
            f"The number {number.value} appears at zero-based character {number.position} in the input, "
            f"near \"{context}\". Choose what that number means for the action.",
            {
                "count": "How many times to hit or jump, how many blocks to mine, or how many items to give or drop.",
                "every": "An interval in ticks between repeated hits, or a walk or wait duration.",
                "other": "None of the above; the number is not an action amount, duration or interval.",
            },
        )
    return Questions(extracted.sentence, questions, bot_keys=bot_keys, number_keys=number_keys)


def _valid_type(type_id: object) -> bool:
    return (isinstance(type_id, str) and len(type_id) <= 64 and TYPE_NAME.fullmatch(type_id) is not None
            and NUMERIC_TYPE.fullmatch(type_id) is None)


def _bare(type_id: str) -> str:
    return type_id.lower().removeprefix("minecraft:")


def _same_type(left: str, right: str) -> bool:
    return _bare(left) == _bare(right)


def _usable_candidates(skill: str, candidates: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    supplied = tuple(candidates)[:MAX_TARGET_CANDIDATES]
    return tuple((type_id, description) for type_id, description in supplied
                 if _valid_type(type_id) and not (skill in ITEM_SKILLS and type_id.lower() in NOT_ITEMS))


@dataclass(frozen=True)
class _LiteralTarget:
    target: str
    identity: str


@dataclass(frozen=True)
class _LiteralMatches:
    targets: tuple[_LiteralTarget, ...]
    uncertain: bool = False


def _literal_groups(sentence: str, spans: Sequence[tuple[int, int, str]]) -> tuple[tuple[str, ...], ...]:
    """Maximal runs of whitespace-adjacent literal words, joined as possible type names."""
    groups = []
    current = []
    for start, end, word in spans:
        if current:
            separator = sentence[current[-1][1]:start]
            if separator and separator.isspace():
                current.append((start, end, word))
                continue
            groups.append(tuple(word for _, _, word in current))
            current = []
        current.append((start, end, word))
    if current:
        groups.append(tuple(word for _, _, word in current))
    return tuple(groups)


def _literal_targets(skill: str, candidates: Sequence[tuple[str, str]],
                     extracted: Extracted) -> _LiteralMatches:
    """Resolve distinct literal targets in sentence order for this skill."""
    resolved = []
    seen = set()

    def add(target: str, identity: str) -> None:
        key = identity.casefold()
        if key not in seen:
            seen.add(key)
            resolved.append(_LiteralTarget(target, identity))

    if skill == "mine":
        for word in extracted.literal_words:
            block = word if ":" in word else f"minecraft:{word}"
            if block in BLOCKS:
                add(word, block)
        return _LiteralMatches(tuple(resolved))
    if skill not in {"hit", "give", "hold", "drop"}:
        return _LiteralMatches(())
    usable = _usable_candidates(skill, candidates)
    uncertain = False
    for group in _literal_groups(extracted.sentence, extracted.literal_spans):
        phrase_words = group
        for size in range(1, len(group)):
            if len(group) % size == 0 and all(group[index:index + size] == group[:size]
                                              for index in range(0, len(group), size)):
                phrase_words = group[:size]
                break
        minimum = 2 if len(phrase_words) > 1 else 1
        found = []
        for length in range(len(phrase_words), minimum - 1, -1):
            for start in range(len(phrase_words) - length + 1):
                end = start + length
                phrase = "_".join(phrase_words[start:end])
                matches = [type_id for type_id, _ in usable if _same_type(phrase, type_id)]
                if not matches:
                    continue
                longer_overlap = any(
                    existing_end - existing_start > length and start < existing_end and end > existing_start
                    for existing_start, existing_end, _ in found
                )
                if not longer_overlap:
                    found.append((start, end, matches))
        covered = [False] * len(phrase_words)
        for start, end, matches in found:
            for index in range(start, end):
                covered[index] = True
            for type_id in matches:
                add(type_id, _bare(type_id))
        if len(phrase_words) > 1 and (not found or not all(covered)):
            uncertain = True
    return _LiteralMatches(tuple(resolved), uncertain)


def _target_literal(skill: str, candidates: Sequence[tuple[str, str]],
                    extracted: Extracted) -> str | None:
    """The single unambiguous literal target, or None when the model must resolve it."""
    resolved = _literal_targets(skill, candidates, extracted)
    if len(resolved.targets) == 1 and not resolved.uncertain:
        return resolved.targets[0].target
    return None


def target_questions(skill: str, candidates: Sequence[tuple[str, str]],
                     extracted: Extracted) -> Questions | None:
    """Build the second-round argument request, or None when no model answer is needed."""
    if skill == "walk":
        return Questions(
            extracted.sentence,
            {
                "direction": _choice(
                    "Choose which way the input asks the Bot to walk, relative to the direction the Bot is facing.",
                    {
                        "forward": "Forward, the way the Bot is facing. Japanese: 前に. Romaji: mae ni.",
                        "back": "Backward, opposite the way the Bot is facing. Japanese: 後ろに. Romaji: ushiro ni.",
                        "left": "To the Bot's left. Japanese: 左に. Romaji: hidari ni.",
                        "right": "To the Bot's right. Japanese: 右に. Romaji: migi ni.",
                        "unclear": "The direction is missing, contradictory, or unclear.",
                    },
                ),
            },
            purpose="target",
            skill=skill,
        )
    if skill == "wait":
        return Questions(
            extracted.sentence,
            {
                "time": _choice(
                    "Choose whether the input gives a duration to wait, or a time of day to wait until.",
                    {
                        "morning": "Wait until morning. Japanese: 朝まで. Romaji: asa made.",
                        "noon": "Wait until noon. Japanese: 昼まで. Romaji: hiru made.",
                        "evening": "Wait until evening. Japanese: 夕方まで. Romaji: yuugata made.",
                        "night": "Wait until night. Japanese: 夜まで. Romaji: yoru made.",
                        "duration": "a duration in seconds was given",
                        "unclear": "Neither a time of day nor a duration is clear.",
                    },
                ),
            },
            purpose="target",
            skill=skill,
        )
    if skill not in TARGET_SKILLS:
        return None
    literals = _literal_targets(skill, candidates, extracted)
    if len(literals.targets) == 1 and not literals.uncertain:
        return None
    valid = list(_usable_candidates(skill, candidates))
    if skill == "mine" and len(literals.targets) > 1:
        extra = []
        for literal in literals.targets:
            if not any(_same_type(literal.target, type_id) for type_id, _ in valid):
                extra.append((literal.target, f"Block literally named in the input: {literal.target}"))
        valid = (extra + valid)[:MAX_TARGET_CANDIDATES]
    if not valid and skill != "hit":
        return None
    keys = {f"t{index:03d}": type_id for index, (type_id, _) in enumerate(valid, 1)}
    criteria = {key: description for key, (type_id, description) in zip(keys, valid, strict=True)}
    if skill == "hit":
        criteria["any"] = "The nearest entity, any type."
    criteria["other"] = "None of the above."
    thing = {
        "hit": "entity type to hit",
        "mine": "block type to mine",
        "give": "item type to give",
        "hold": "item type to hold",
        "drop": "item type to drop",
    }[skill]
    questions = {
        "target": _choice(f"Choose the {thing} requested by the input.", criteria),
    }
    return Questions(extracted.sentence, questions, target_keys=keys, purpose="target", skill=skill)


def _probability(value: object) -> float:
    if type(value) not in {int, float} or not math.isfinite(value) or not 0 <= value <= 1:
        raise _BadAnswer
    return float(value)


def _read_answer(key: str, question: Mapping[str, Any], answer: object) -> _ReadAnswer:
    if not isinstance(answer, Mapping) or answer.get("type") != question.get("type"):
        raise _BadAnswer
    confidence = _probability(answer.get("confidence"))
    if question.get("type") == "noul":
        return _ReadAnswer(key, "noul", None, _probability(answer.get("noul")), confidence, ())
    if question.get("type") != "choice" or not isinstance(question.get("criteria"), Mapping):
        raise _BadAnswer
    options = {str(option) for option in question["criteria"]}
    choice = answer.get("choice")
    probabilities = answer.get("probabilities")
    if not isinstance(choice, str) or choice not in options or not isinstance(probabilities, Mapping):
        raise _BadAnswer
    if set(probabilities) != options:
        raise _BadAnswer
    values = tuple((str(option), _probability(probabilities[option])) for option in probabilities)
    return _ReadAnswer(key, "choice", choice, None, confidence, values)


def _read_answers(bound: Answers) -> dict[str, _ReadAnswer]:
    if not isinstance(bound.response, Mapping) or not isinstance(bound.response.get("answers"), Mapping):
        raise _BadAnswer
    offered = bound.response["answers"]
    read = {}
    for key, question in bound.questions.questions.items():
        if key not in offered:
            raise _BadAnswer
        read[key] = _read_answer(key, question, offered[key])
    return read


def _coerce_answers(value: object, fallback: Questions | None = None) -> Answers:
    if isinstance(value, Answers):
        return value
    if (isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], Questions)
            and isinstance(value[1], Mapping)):
        return Answers(value[0], value[1])
    if fallback is not None and isinstance(value, Mapping):
        return Answers(fallback, value)
    raise _BadAnswer


def _selected(answer: _ReadAnswer, overrides: Mapping[str, str]) -> str | None:
    return overrides.get(answer.key, answer.choice)


def _option_probability(answer: _ReadAnswer, option: str) -> float:
    return next((probability for key, probability in answer.probabilities if key == option), 0.0)


def _contribution(answer: _ReadAnswer, overrides: Mapping[str, str]) -> float:
    if answer.kind == "noul":
        return answer.noul if answer.noul is not None else 0.0
    selected = _selected(answer, overrides)
    if selected != answer.choice and selected is not None:
        return _option_probability(answer, selected)
    return answer.confidence


def _check_first(extracted: Extracted, bound: Answers) -> None:
    if bound.questions != first_questions(extracted, extracted.bots):
        raise _BadAnswer
    if "scope" not in bound.questions.questions or "skill" not in bound.questions.questions:
        raise _BadAnswer


def _check_second(extracted: Extracted, skill: str, bound: Answers) -> None:
    questions = bound.questions
    if questions.purpose != "target" or questions.input != extracted.sentence or questions.skill != skill:
        raise _BadAnswer
    if skill in TARGET_SKILLS:
        expected_keys = {"target"}
    elif skill == "walk":
        expected_keys = {"direction"}
    elif skill == "wait":
        expected_keys = {"time"}
    else:
        raise _BadAnswer
    if set(questions.questions) != expected_keys:
        raise _BadAnswer
    key = next(iter(expected_keys))
    criteria = questions.questions[key].get("criteria")
    if not isinstance(criteria, Mapping):
        raise _BadAnswer
    if skill in TARGET_SKILLS:
        expected = set(questions.target_keys) | {"other"} | ({"any"} if skill == "hit" else set())
    elif skill == "walk":
        expected = {"forward", "back", "left", "right", "unclear"}
    else:
        expected = {"morning", "noon", "evening", "night", "duration", "unclear"}
    if set(criteria) != expected or any(not _valid_type(type_id) for type_id in questions.target_keys.values()):
        raise _BadAnswer


def _number_roles(extracted: Extracted, first: Answers, read: Mapping[str, _ReadAnswer],
                  overrides: Mapping[str, str]) -> tuple[list[NumberMention], list[NumberMention]]:
    roles: dict[int, Role] = {}
    for index, number in enumerate(extracted.numbers):
        if number.role is not None:
            roles[index] = number.role
    for key, index in first.questions.number_keys.items():
        if index >= len(extracted.numbers) or key not in read:
            raise _BadAnswer
        role = _selected(read[key], overrides)
        if role == "count":
            roles[index] = "count"
        elif role == "every":
            roles[index] = "every"
    counts = [extracted.numbers[index] for index, role in sorted(roles.items()) if role == "count"]
    everys = [extracted.numbers[index] for index, role in sorted(roles.items()) if role == "every"]
    return counts, everys


BOT_TARGET_REFUSALS = frozenset({"no_items", "no_matching_item", "no_entities", "no_matching_entity"})


def _target_problem(skill: str, candidates: Sequence[tuple[str, str]] | None) -> str:
    if skill in ITEM_SKILLS:
        if candidates is not None and not _usable_candidates(skill, candidates):
            return "no_items"
        return "no_matching_item"
    if skill == "hit":
        if candidates is not None and not _usable_candidates(skill, candidates):
            return "no_entities"
        return "no_matching_entity"
    return "no_target"


def _target(extracted: Extracted, skill: str, candidates: Sequence[tuple[str, str]] | None,
            second: Answers | None, second_read: Mapping[str, _ReadAnswer],
            overrides: Mapping[str, str]) -> tuple[str | None, str | None]:
    direct_candidates = () if candidates is None else candidates
    problem = _target_problem(skill, candidates)
    if second is None:
        target = _target_literal(skill, direct_candidates, extracted)
        if target is None:
            return None, problem
    else:
        answer = second_read["target"]
        selected = _selected(answer, overrides)
        if selected == "other":
            return None, problem
        if skill == "hit" and selected == "any":
            if problem == "no_entities":
                return None, problem
            return None, None
        if selected not in second.questions.target_keys:
            raise _BadAnswer
        target = second.questions.target_keys[selected]
    if target is None:
        return None, problem if skill == "mine" or skill in ITEM_SKILLS else None
    if not _valid_type(target) or (skill in ITEM_SKILLS and target.lower() in NOT_ITEMS):
        return None, problem
    return target, None


def _contributions(first: Answers, read: Mapping[str, _ReadAnswer], second: Answers | None,
                   second_read: Mapping[str, _ReadAnswer], overrides: Mapping[str, str]) -> dict[str, float]:
    values = {}
    for key in first.questions.questions:
        values[key] = _contribution(read[key], overrides)
    if second is not None:
        for key in second.questions.questions:
            values[key] = _contribution(second_read[key], overrides)
    return values


def _duration_seconds(number: NumberMention) -> int | None:
    """A walk or wait duration in seconds; count-only counters and ticks are not durations here."""
    if number.unit is None or number.multiplier == 20:
        return number.value
    if number.multiplier == 1200:
        return number.value * 60
    return None


def _durations_seconds(counts: Sequence[NumberMention], everys: Sequence[NumberMention]) -> tuple[list[int], bool]:
    """Duration values in sentence order, plus whether an action number uses an unsupported unit."""
    values = []
    unsupported = False
    for number in sorted((*counts, *everys), key=lambda mention: mention.position):
        seconds = _duration_seconds(number)
        if seconds is None:
            unsupported = True
        else:
            values.append(seconds)
    return values, unsupported


def _build_plan(extracted: Extracted, first: Answers, first_read: Mapping[str, _ReadAnswer],
                second: Answers | None, second_read: Mapping[str, _ReadAnswer],
                overrides: Mapping[str, str], candidates: Sequence[tuple[str, str]] | None) -> _Built:
    def finish(outcome: Plan | Refusal) -> _Built:
        answers = dict(first_read)
        if second is not None:
            answers.update(second_read)
        return _Built(outcome, _contributions(first, first_read, second, second_read, overrides), answers)

    scope = first_read["scope"]
    if scope.noul is None:
        raise _BadAnswer
    if scope.noul < 0.5:
        return finish(Refusal("out_of_scope"))
    skill = _selected(first_read["skill"], overrides)
    if skill == "other":
        return finish(Refusal("no_skill"))
    if skill not in SKILLS:
        raise _BadAnswer
    if extracted.bot is not None:
        bot = extracted.bot
    else:
        chosen = _selected(first_read["bot"], overrides)
        if chosen == "other":
            return finish(Refusal("unknown_bot"))
        if chosen == "unnamed" and len(first.questions.bot_keys) == 1:
            chosen = next(iter(first.questions.bot_keys))  # the only Bot is the one meant
        if chosen == "unnamed":
            return finish(Refusal("no_bot"))
        if chosen not in first.questions.bot_keys:
            raise _BadAnswer
        bot = first.questions.bot_keys[chosen]

    if skill in NO_ARGUMENT_SKILLS:
        confidence = min(_contributions(first, first_read, None, {}, overrides).values())
        return finish(Plan(bot, skill, None, None, None, skill, confidence))

    counts, everys = _number_roles(extracted, first, first_read, overrides)
    if len(counts) > 1:
        return finish(Refusal("ambiguous_count"))
    if len(everys) > 1:
        return finish(Refusal("ambiguous_every"))

    # A count never scales: only an interval unit (seconds, minutes) has a multiplier, and a number the model
    # calls a count keeps its value even if its unit word was ambiguous ("5 Fun" with a Bot named Fun).
    count = counts[0].value if counts else None
    every = everys[0].scaled_value if everys else None
    target = None
    parts: list[str] | None = None

    if skill == "hit":
        if count is not None and not 1 <= count <= 1000:
            return finish(Refusal("invalid_number"))
        if every is not None:
            if count is None:
                return finish(Refusal("every_without_count"))
            if not 1 <= every <= 1200:
                return finish(Refusal("invalid_number"))
    elif skill == "jump":
        if every is not None:
            return finish(Refusal("unsupported_every"))
        if count is not None and not 1 <= count <= 64:
            return finish(Refusal("invalid_number"))
        parts = ["jump"]
        if count is not None:
            parts.append(str(count))
    elif skill == "walk":
        if second is None:
            return finish(Refusal("bad_answer"))
        direction = _selected(second_read["direction"], overrides)
        if direction == "unclear":
            return finish(Refusal("unclear_direction"))
        durations, unsupported = _durations_seconds(counts, everys)
        if unsupported or len(durations) > 1:
            return finish(Refusal("invalid_number" if unsupported else "ambiguous_every"))
        duration = durations[0] if durations else None
        if duration is not None and not 1 <= duration <= 10:
            return finish(Refusal("invalid_number"))
        parts = ["walk", direction or "unclear"]
        if duration is not None:
            parts.append(str(duration))
    elif skill == "wait":
        if second is None:
            return finish(Refusal("bad_answer"))
        when = _selected(second_read["time"], overrides)
        if when == "unclear":
            return finish(Refusal("unclear_wait_time"))
        if when == "duration":
            durations, unsupported = _durations_seconds(counts, everys)
            if unsupported or len(durations) > 1:
                return finish(Refusal("invalid_number" if unsupported else "ambiguous_every"))
            if not durations:
                return finish(Refusal("unclear_wait_time"))
            duration = durations[0]
            if not 1 <= duration <= 600:
                return finish(Refusal("invalid_number"))
            parts = ["wait", str(duration)]
        else:
            parts = ["wait", when or "unclear"]
    else:
        if every is not None:
            return finish(Refusal("unsupported_every"))
        if skill == "hold":
            if count is not None:
                return finish(Refusal("invalid_number"))
        else:
            maximum = 1000 if skill == "mine" else 10455
            if count is not None and not 1 <= count <= maximum:
                return finish(Refusal("invalid_number"))
            count = 1 if count is None else count

    if parts is None:
        target, problem = _target(extracted, skill, candidates, second, second_read, overrides)
        if problem is not None:
            refusal_bot = bot if problem in BOT_TARGET_REFUSALS else None
            return finish(Refusal(problem, refusal_bot))
        if skill == "hit":
            parts = ["hit"]
            if target is not None:
                parts.append(target)
            if count is not None:
                parts.append(str(count))
            if every is not None:
                parts.append(str(every))
        else:
            if target is None:
                return finish(Refusal("no_target"))
            parts = [skill, target]
            if skill != "hold" and count != 1:
                parts.append(str(count))
    contributions = _contributions(first, first_read, second, second_read, overrides)
    confidence = min(contributions.values())
    plan_count = count if skill in {"hit", "mine", "give", "drop", "jump"} else None
    plan_every = every if skill == "hit" else None
    return finish(Plan(bot, skill, target, plan_count, plan_every, " ".join(parts), confidence))


def _ranked_bot_keys(answer: _ReadAnswer, bot_keys: Mapping[str, str]) -> tuple[str, ...]:
    order = {key: index for index, key in enumerate(bot_keys)}
    return tuple(sorted(bot_keys, key=lambda key: (-_option_probability(answer, key), order[key])))


def _unnamed_bot_outcome(extracted: Extracted, first: Answers, first_read: Mapping[str, _ReadAnswer],
                         second: Answers | None, second_read: Mapping[str, _ReadAnswer],
                         candidates: Sequence[tuple[str, str]] | None, built: _Built) -> Candidates | Refusal:
    """Bot choices for an unnamed request, or the refusal that must precede them."""
    answer = first_read["bot"]
    if not isinstance(built.outcome, Refusal) or built.outcome.reason != "no_bot":
        return built.outcome
    if first_read["skill"].choice in BOT_DEPENDENT_TARGET_SKILLS:
        return Refusal("no_bot")
    first_key = next(iter(first.questions.bot_keys), None)
    if first_key is None:
        raise _BadAnswer
    probe = _build_plan(extracted, first, first_read, second, second_read, {"bot": first_key}, candidates)
    if isinstance(probe.outcome, Refusal):
        return probe.outcome
    if len(extracted.bots) > 3:
        return Refusal("no_bot")

    plans = []
    first_refusal = None
    for key in _ranked_bot_keys(answer, first.questions.bot_keys)[:3]:
        variant = _build_plan(extracted, first, first_read, second, second_read, {"bot": key}, candidates)
        if isinstance(variant.outcome, Plan):
            plans.append(variant.outcome)
        elif first_refusal is None:
            first_refusal = variant.outcome
    if not plans:
        return first_refusal or Refusal("no_bot")
    return Candidates(tuple(plans), answer.confidence)


def _second_if_valid(extracted: Extracted, skill: str, value: object) -> tuple[Answers, dict[str, _ReadAnswer]] | None:
    if value is None:
        return None
    bound = _coerce_answers(value)
    _check_second(extracted, skill, bound)
    return bound, _read_answers(bound)


def interpret(extracted: Extracted, first_answers: AnswerInput, second_answers: AnswerInput | None,
              *, threshold: float, candidates: Sequence[tuple[str, str]] | None = None,
              ) -> Plan | Candidates | Refusal:
    """Interpret bound Decisions responses as one validated chain step, alternatives, or a refusal.

    Synthetic target keys cannot be read from a bare response, so pass ``Questions.read(response)``
    (or a ``(questions, response)`` tuple). A bare first response dict is accepted because the first
    questions are deterministic from ``extracted``. When no target request was needed, pass the same
    target candidates supplied to ``target_questions`` so direct literal resolution agrees.
    """
    if extracted.refusal is not None:
        return Refusal(extracted.refusal)
    target_candidates = None if candidates is None else tuple(candidates)
    try:
        first = _coerce_answers(first_answers, first_questions(extracted, extracted.bots))
        _check_first(extracted, first)
        first_read = _read_answers(first)
        skill_answer = first_read.get("skill")
        if skill_answer is None or skill_answer.choice not in {*SKILLS, "other"}:
            raise _BadAnswer
        second_pair = None
        if skill_answer.choice in SECOND_ROUND_SKILLS:
            second_pair = _second_if_valid(extracted, skill_answer.choice, second_answers)
        second, second_read = second_pair if second_pair is not None else (None, {})
        built = _build_plan(extracted, first, first_read, second, second_read, {}, target_candidates)
        if extracted.bot is None and "bot" in first_read:
            bot_answer = first_read["bot"]
            if bot_answer.choice == "unnamed" and len(first.questions.bot_keys) > 1:
                return _unnamed_bot_outcome(
                    extracted, first, first_read, second, second_read, target_candidates, built
                )
    except (KeyError, TypeError, ValueError, _BadAnswer):
        return Refusal("bad_answer")
    if isinstance(built.outcome, Refusal):
        return built.outcome
    best = built.outcome
    if best.confidence >= threshold:
        return best

    least = min(built.contributions, key=lambda key: built.contributions[key])
    answer = built.answers[least]
    plans = [best]
    seen = {(best.bot, best.skill, best.target, best.count, best.every, best.step)}
    if answer.kind == "choice":
        ranked = sorted(answer.probabilities, key=lambda item: (-item[1], item[0]))
        # Drop the catch-alls and the chosen option before taking two, so they never use up a slot.
        alternatives = [option for option, _ in ranked if option not in {"other", "unnamed", "unclear", answer.choice}]
        for option in alternatives[:2]:
            if len(plans) >= 3:
                break
            if least == "skill" and option in TARGET_SKILLS and option != best.skill:
                continue
            # Bot-dependent candidates were read from the chosen Bot (its surroundings or inventory); another
            # Bot may not see that entity or hold that item, so a Bot alternative would offer a command that fails.
            if least == "bot" and best.skill in BOT_DEPENDENT_TARGET_SKILLS:
                continue
            try:
                variant = _build_plan(extracted, first, first_read, second, second_read,
                                      {least: option}, target_candidates)
            except (KeyError, TypeError, ValueError, _BadAnswer):
                continue
            if isinstance(variant.outcome, Refusal):
                continue
            key = (variant.outcome.bot, variant.outcome.skill, variant.outcome.target,
                   variant.outcome.count, variant.outcome.every, variant.outcome.step)
            if key not in seen:
                seen.add(key)
                plans.append(variant.outcome)
    return Candidates(tuple(plans), best.confidence)


def command(plan: Plan) -> str:
    """The one-chain-step `/botscript` command for a plan, quoted as shlex reads it."""
    bot = plan.bot
    if not bot or any(character.isspace() or character in "\"'\\" for character in bot):
        bot = '"' + bot.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f'/botscript run chain {bot} "{plan.step}"'
