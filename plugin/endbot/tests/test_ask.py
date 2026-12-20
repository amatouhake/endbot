"""Pure /botask interpretation: extraction, request shapes, answers, and validation."""

import shlex
import unittest

from endbot_core import ask
from endbot_core.tool_table import BLOCKS


def noul(yes: float) -> dict:
    return {"type": "noul", "noul": yes, "confidence": yes}


def choice(question: dict, selected: str, confidence: float = 0.9) -> dict:
    probabilities = {option: 0.01 for option in question["criteria"]}
    probabilities[selected] = confidence
    return {"type": "choice", "choice": selected, "probabilities": probabilities, "confidence": confidence}


def response(answers: dict) -> dict:
    return {"answers": answers, "usage": {"input_tokens": 1}}


def first_response(questions: ask.Questions, skill: str, *, scope: float = 0.95, bot: str | None = None,
                   numbers: dict[str, str] | None = None) -> dict:
    answers = {
        "scope": noul(scope),
        "skill": choice(questions.questions["skill"], skill, 0.94),
    }
    if "bot" in questions.questions:
        answers["bot"] = choice(questions.questions["bot"], bot or next(iter(questions.bot_keys)), 0.93)
    for key, meaning in (numbers or {}).items():
        answers[key] = choice(questions.questions[key], meaning, 0.92)
    return response(answers)


def target_response(questions: ask.Questions, selected: str) -> ask.Answers:
    return questions.read(response({"target": choice(questions.questions["target"], selected, 0.91)}))


def second_response(questions: ask.Questions, key: str, selected: str, confidence: float = 0.91) -> ask.Answers:
    return questions.read(response({key: choice(questions.questions[key], selected, confidence)}))


def interpret_with_second(sentence: str, skill: str, *, candidates=(), selected: str | None = None,
                          numbers: dict[str, str] | None = None, threshold: float = 0.5):
    extracted = ask.extract(sentence, ["Alice"])
    questions = ask.first_questions(extracted, ["Alice"])
    first = first_response(questions, skill, numbers=numbers)
    second_questions = ask.target_questions(skill, candidates, extracted)
    second = None
    if second_questions is not None:
        key = next(iter(second_questions.questions))
        if selected is None:
            if key == "target":
                selected = "any" if skill == "hit" else "t001"
            elif key == "direction":
                selected = "forward"
            else:
                selected = "duration"
        second = second_response(second_questions, key, selected)
    return ask.interpret(extracted, first, second, threshold=threshold, candidates=candidates)


def interpret_with_target(sentence: str, bots: list[str], skill: str, candidates, target_type: str | None = None):
    extracted = ask.extract(sentence, bots)
    questions = ask.first_questions(extracted, bots)
    first = first_response(questions, skill)
    target_questions = ask.target_questions(skill, candidates, extracted)
    second = None
    if target_questions is not None:
        if target_type is None:
            selected = "any" if skill == "hit" else "t001"
        else:
            selected = next(key for key, type_id in target_questions.target_keys.items() if type_id == target_type)
        second = target_response(target_questions, selected)
    result = ask.interpret(extracted, first, second, threshold=0.5, candidates=candidates)
    return extracted, result


class ExtractionTests(unittest.TestCase):
    def test_units_positions_and_full_width_digits(self):
        sentence = "Alice ２０秒おきに １００回殴って"
        extracted = ask.extract(sentence, ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role, number.multiplier)
                          for number in extracted.numbers],
                         [(20, "秒", "every", 20), (100, "回", "count", 1)])
        self.assertEqual(extracted.numbers[0].scaled_value, 400)
        self.assertEqual(extracted.bot, "Alice")
        self.assertEqual(extracted.literal_words, ())

    def test_a_japanese_bot_name_is_an_exact_substring_mention(self):
        extracted = ask.extract("アリス 来て", ["アリス", "Bob"])
        self.assertEqual(extracted.bot, "アリス")
        self.assertNotIn("bot", ask.first_questions(extracted, ["アリス", "Bob"]).questions)

    def test_an_ascii_bot_name_needs_word_boundaries_but_may_contain_spaces(self):
        self.assertIsNone(ask.extract("Aliceable come", ["Alice"]).bot)
        extracted = ask.extract("Alice Smith come", ["Alice Smith"])
        self.assertEqual(extracted.bot, "Alice Smith")

    def test_a_201_character_sentence_is_capped_and_refused_without_raising(self):
        sentence = "あ" * 201
        extracted = ask.extract(sentence, ["Alice"])
        self.assertEqual(extracted.refusal, "too_long")
        self.assertEqual(len(extracted.sentence), 200)
        self.assertEqual(ask.first_questions(extracted, ["Alice"]).questions, {})
        self.assertEqual(ask.interpret(extracted, {}, {}, threshold=0.5).reason, "too_long")

    def test_no_bots_and_too_many_bots_are_extraction_refusals(self):
        self.assertEqual(ask.extract("come", []).refusal, "no_bots")
        self.assertEqual(ask.extract("come", [f"Bot{index}" for index in range(255)]).refusal, "too_many_bots")

    def test_digits_in_bot_names_and_decimals_are_not_integer_mentions(self):
        extracted = ask.extract("2B come in 1.5 seconds", ["2B"])
        self.assertEqual(extracted.bot, "2B")
        self.assertEqual(extracted.numbers, ())
        self.assertEqual(extracted.refusal, "decimal_number")
        numeric = ask.extract("123 come", ["123"])
        self.assertEqual(numeric.bot, "123")
        self.assertEqual(numeric.numbers, ())

    def test_decimal_numbers_are_extraction_refusals(self):
        for decimal in ("0.5", "０．５", "0,5", "０,５", ".5", "．5", "．５"):
            sentence = f"Alice hit zombie every {decimal} seconds"
            with self.subTest(decimal=decimal):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual(extracted.refusal, "decimal_number")
                self.assertEqual(extracted.numbers, ())
                self.assertEqual(ask.first_questions(extracted, ["Alice"]).questions, {})
                result = ask.interpret(extracted, {}, {}, threshold=0.5)
                self.assertEqual(result, ask.Refusal("decimal_number"))

    def test_a_comma_or_point_after_a_word_does_not_drop_the_number(self):
        for sentence in ("Alice,3回 zombieを殴って", "Alice、3回 zombieを殴って", "Alice. 3回 zombieを殴って"):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertIsNone(extracted.refusal)
                self.assertEqual([(number.value, number.role) for number in extracted.numbers], [(3, "count")])

    def test_every_digit_run_is_either_read_or_refused(self):
        # A digit that silently disappears can turn a counted attack into an endless one.
        for sentence in ("Alice,3回殴って", "Alice zombieを．5秒おきに殴って", "Alice hit zombie every .5 seconds",
                         "Alice hit 3,5 times", "Alice 20 tick おきに 100 回殴って", "Alice mine 1.0 stone",
                         "Alice tsuchi wo 5ko hotte", "Alice ushi wo 3kai naguttte",
                         "Alice 2byou oki ni 3kai nagutte", "Alice mine 10blocks of stone"):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                digits = sum(character.isdigit() for character in sentence)
                read = sum(len(str(abs(number.value))) for number in extracted.numbers)
                self.assertTrue(extracted.refusal == "decimal_number" or read == digits, extracted)

    def test_written_counts_never_disappear_without_a_refusal(self):
        sentences = (
            "Alice hit cow 3 times",
            "Alice 牛を三回殴って",
            "Alice 牛を二十五回殴って",
            "Alice hit cow five times",
            "Alice hit cow twenty-five times",
            "Alice hit cow two hundred times",
            "Alice ushi wo sankai nagutte",
            "Alice ushi wo san kai nagutte",
            "Alice ushi wo ikkai nagutte",
            "Alice ushi wo ippon nagutte",
            "Alice ushi wo nijukkai nagutte",
            "Alice ushi wo sanjuppon nagutte",
            "Alice ushi wo hyakkai nagutte",
            "Alice ushi wo hyakunijuugoko nagutte",
            "Alice hit cow minus five times",
        )
        candidates = (("minecraft:cow", "Cow"),)
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                if extracted.numbers:
                    continue
                _, result = interpret_with_target(sentence, ["Alice"], "hit", candidates, "minecraft:cow")
                self.assertIsInstance(result, ask.Refusal)

    def test_spelled_out_counts_are_read_like_digits(self):
        cases = (
            ("Alice tuti wo goko hotte", ((5, "ko", "count", 1),), ("goko",)),
            ("Alice 土を五個掘って", ((5, "個", "count", 1),), ("五",)),
            ("Alice 牛を二十五回殴って", ((25, "回", "count", 1),), ("二十五",)),
            ("Alice mine five dirt", ((5, None, None, 1),), ("five",)),
            ("Alice hit the cow twice", ((2, None, "count", 1),), ("twice",)),
            ("Alice hit cow three times every two seconds",
             ((3, "times", "count", 1), (2, "seconds", "every", 20)), ("three", "two")),
            ("Alice nibyou oki ni sankai nagutte",
             ((2, "byou", "every", 20), (3, "kai", "count", 1)), ("nibyou", "sankai")),
            ("Alice 十秒ごとに三回殴って",
             ((10, "秒", "every", 20), (3, "回", "count", 1)), ("十", "三")),
        )
        for sentence, expected, surfaces in cases:
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                actual = [(number.value, number.unit, number.role, number.multiplier)
                          for number in extracted.numbers]
                self.assertEqual(actual, list(expected))
                for number, surface in zip(extracted.numbers, surfaces, strict=True):
                    self.assertEqual(number.position, sentence.index(surface))
                    self.assertLessEqual(number.end, len(sentence))

    def test_spelled_out_number_lookalikes_are_not_read(self):
        for sentence in ("Alice 一緒に来て", "Alice one of the cows", "Alice ni kite", "Alice go", "Alice san",
                         "Alice 十分掘って", "Alice 一度来て", "Alice 千年", "Alice 百科", "Alice 一万回",
                         "Alice 二万五千回", "Alice one thousand cows", "Alice one thousand two hundred cows",
                         "Alice two hundred thousand cows", "Alice eleven hundred cows",
                         "Alice twenty five hundred cows", "Alice ni  byou hotte", "Alice nihyakko hotte"):
            with self.subTest(sentence=sentence):
                self.assertEqual(ask.extract(sentence, ["Alice"]).numbers, ())

    def test_kanji_numerals_use_the_positional_reading(self):
        cases = (
            ("〇", 0), ("零", 0), ("十", 10), ("十五", 15), ("二十", 20), ("二十五", 25), ("百", 100),
            ("三百五", 305), ("千二百", 1200), ("九千九百九十九", 9999),
        )
        for surface, value in cases:
            sentence = f"Alice {surface}回殴って"
            with self.subTest(surface=surface):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(value, "回", "count")])

    def test_kanji_tsu_counters_and_the_juubun_exception(self):
        for surface, value in (("一つ", 1), ("二つ", 2), ("九つ", 9)):
            with self.subTest(surface=surface):
                extracted = ask.extract(f"Alice {surface}拾って", ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(value, "つ", "count")])
        digit_equivalent = ask.extract("Alice 3つ拾って", ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role) for number in digit_equivalent.numbers],
                         [(3, "つ", "count")])
        sentence = "Alice 十分おきに三回殴って"
        extracted = ask.extract(sentence, ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role, number.multiplier)
                          for number in extracted.numbers],
                         [(10, "分", "every", 1200), (3, "回", "count", 1)])
        self.assertEqual(extracted.numbers[0].end, sentence.index("おきに") + len("おきに"))

    def test_english_number_words_include_compounds_and_hundreds(self):
        cases = (
            ("twenty-five", 25), ("twenty five", 25), ("Twenty Five", 25), ("a hundred", 100),
            ("one hundred", 100), ("two hundred fifty", 250), ("two hundred and fifty", 250),
            ("nine hundred ninety-nine", 999), ("zero", 0),
        )
        for phrase, value in cases:
            sentence = f"Alice hit cow {phrase} times"
            with self.subTest(phrase=phrase):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(value, "times", "count")])
                number = extracted.numbers[0]
                self.assertEqual(sentence[number.position:number.digit_span[1]], phrase)

    def test_spelled_negative_numbers_keep_their_sign(self):
        english = ("-five times", "−five times", "－five times", "minus five times", "negative five times",
                   "マイナスfive times")
        for phrase in english:
            sentence = f"Alice hit cow {phrase}"
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(-5, "times", "count")])
        japanese = ("-五回", "−五回", "－五回", "マイナス五回", "minus 五回")
        for phrase in japanese:
            sentence = f"Alice 牛を{phrase}殴って"
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(-5, "回", "count")])
        compound = ask.extract("Alice hit cow twenty-five times", ["Alice"])
        self.assertEqual(compound.numbers[0].value, 25)

    def test_bare_one_is_conservative_but_not_always_skipped(self):
        for sentence in ("Alice mine one dirt", "Alice hit one cow", "Alice mine one"):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                                 [(1, None, None)])

    def test_romaji_numbers_include_compounds_sound_changes_and_one_space(self):
        cases = (
            ("nijuugoko", 25, "ko", "count", 1), ("hyakuko", 100, "ko", "count", 1),
            ("hyakunijuugoko", 125, "ko", "count", 1), ("ippon", 1, "pon", "count", 1),
            ("roppiki", 6, "piki", "count", 1), ("happiki", 8, "piki", "count", 1),
            ("jippiki", 10, "piki", "count", 1), ("shichikai", 7, "kai", "count", 1),
            ("juurokko", 16, "ko", "count", 1), ("hyakujukkai", 110, "kai", "count", 1),
            ("ippun", 1, "pun", "every", 1200), ("sanpun", 3, "pun", "every", 1200),
            ("yonpun", 4, "pun", "every", 1200), ("roppun", 6, "pun", "every", 1200),
            ("happun", 8, "pun", "every", 1200), ("juppun", 10, "pun", "every", 1200),
            ("jippun", 10, "pun", "every", 1200), ("hyakko", 100, "ko", "count", 1),
            ("hyappon", 100, "pon", "count", 1), ("hyappiki", 100, "piki", "count", 1),
            ("hyakkai", 100, "kai", "count", 1), ("nijukkai", 20, "kai", "count", 1),
            ("sanjuppon", 30, "pon", "count", 1), ("kyuujukko", 90, "ko", "count", 1),
            ("hyakunijukkai", 120, "kai", "count", 1), ("nijuppun", 20, "pun", "every", 1200),
            ("ni byou", 2, "byou", "every", 20),
        )
        for surface, value, unit, role, multiplier in cases:
            sentence = f"Alice {surface} hotte"
            with self.subTest(surface=surface):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role, number.multiplier)
                                  for number in extracted.numbers], [(value, unit, role, multiplier)])

    def test_spelled_numbers_use_the_bot_overlap_and_unit_ambiguity_pipeline(self):
        mentioned = ask.extract("Five come", ["Five"])
        self.assertEqual(mentioned.bot, "Five")
        self.assertEqual(mentioned.numbers, ())
        extracted = ask.extract("mine dirt go ko", ["Ko", "Alice"])
        self.assertEqual(extracted.mentioned_bots, ())
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(5, "ko", None)])

    def test_a_bot_mention_splits_a_kanji_number_run(self):
        extracted = ask.extract("五三回殴って", ["五"])
        self.assertEqual(extracted.bot, "五")
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(3, "回", "count")])

    def test_casefolded_unicode_does_not_shift_ascii_bot_positions(self):
        sentence = "Grüße, es ist groß, heiß und süß, Bob"
        extracted = ask.extract(sentence, ["Bob"])
        self.assertEqual(extracted.bot, "Bob")
        self.assertEqual(extracted.mentioned_bots, ("Bob",))

    def test_extract_never_raises_for_unicode_casefold_expansions(self):
        sentences = (
            "ß ß ß Bob",
            "İ İ İ Alice",
            "ﬁ ﬁ ﬁ Bob",
            "ß İ ﬁ, süß groß heiß, Alice",
            "ﬁne İnput groß １２３ Bob",
        )
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Bob", "Alice"])
                self.assertIsInstance(extracted, ask.Extracted)

    def test_english_second_and_minute_units_are_extracted_as_intervals(self):
        cases = (
            ("seconds", 40),
            ("second", 40),
            ("minutes", 2400),
            ("minute", 2400),
            ("mins", 2400),
            ("min", 2400),
            ("分", 2400),
        )
        for unit, ticks in cases:
            sentence = f"Alice hit zombie 3 times every 2 {unit}"
            with self.subTest(unit=unit):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual([(number.role, number.scaled_value) for number in extracted.numbers],
                                 [("count", 3), ("every", ticks)])

    def test_half_minutes_are_extracted_as_whole_seconds_covering_the_half_suffix(self):
        cases = (
            ("Alice 1分半待って", "1分半", 90, "分"),
            ("Alice ippun han matte", "ippun han", 90, "pun"),
            ("Alice ippunhan matte", "ippunhan", 90, "pun"),
        )
        for sentence, surface, value, unit in cases:
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertIsNone(extracted.refusal)
                self.assertEqual(len(extracted.numbers), 1)
                number = extracted.numbers[0]
                self.assertEqual((number.value, number.unit, number.role, number.multiplier, number.half),
                                 (value, unit, "every", 20, True))
                self.assertEqual(sentence[number.position:number.end], surface)

    def test_half_seconds_are_an_extraction_invalid_number_without_truncation(self):
        for sentence, surface in (("Alice 5秒半待って", "5秒半"), ("Alice gobyou han matte", "gobyou han")):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertEqual(extracted.refusal, "invalid_number")
                self.assertEqual(len(extracted.numbers), 1)
                number = extracted.numbers[0]
                self.assertEqual((number.value, number.multiplier, number.half), (5, 20, True))
                self.assertEqual(sentence[number.position:number.end], surface)
                self.assertEqual(ask.interpret(extracted, {}, {}, threshold=0.5), ask.Refusal("invalid_number"))

    def test_romaji_units_are_extracted_and_a_longer_unit_wins(self):
        cases = (
            ("kai", "count", 1), ("ko", "count", 1), ("hon", "count", 1), ("pon", "count", 1),
            ("bon", "count", 1), ("hiki", "count", 1), ("piki", "count", 1), ("biki", "count", 1),
            ("tai", "count", 1), ("mai", "count", 1), ("byou", "every", 20), ("byo", "every", 20),
            ("fun", "every", 1200), ("pun", "every", 1200),
        )
        for unit, role, multiplier in cases:
            with self.subTest(unit=unit):
                extracted = ask.extract(f"Alice 2{unit} hotte", ["Alice"])
                self.assertEqual([(number.value, number.unit, number.role, number.multiplier)
                                  for number in extracted.numbers], [(2, unit, role, multiplier)])
        extracted = ask.extract("Alice tsuchi wo 5ko hotte", ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(5, "ko", "count")])
        extracted = ask.extract("Alice 2byou oki ni hotte", ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role, number.multiplier)
                          for number in extracted.numbers], [(2, "byou", "every", 20)])

    def test_a_digit_run_starting_a_word_is_a_bare_number_before_ascii_letters(self):
        extracted = ask.extract("Alice mine 10blocks of stone", ["Alice"])
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(10, None, None)])
        for sentence in ("Bot2 come", "a1b come"):
            with self.subTest(sentence=sentence):
                self.assertEqual(ask.extract(sentence, ["Alice", "Bot2"]).numbers, ())

    def test_a_romaji_unit_spelled_like_the_named_bot_does_not_hide_the_count(self):
        extracted = ask.extract("Kai zombie wo 3 kai nagutte", ["Kai"])
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(3, "kai", "count")])
        self.assertEqual(extracted.mentioned_bots, ("Kai",))
        self.assertEqual(extracted.bot, "Kai")

    def test_a_unit_word_that_is_the_only_bot_name_leaves_bot_and_role_to_the_model(self):
        for sentence, bots, unit, multiplier in (("mine dirt 5 Fun", ["Fun", "Alice"], "fun", 1200),
                                                 ("mine dirt 5 ko", ["Ko", "Alice"], "ko", 1),
                                                 ("2 byou おきに 3kai hit cow", ["Byou"], "byou", 20)):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, bots)
                self.assertIsNone(extracted.bot)
                self.assertEqual(extracted.mentioned_bots, ())
                first = extracted.numbers[0]
                self.assertEqual((first.value, first.unit, first.role, first.multiplier), (int(sentence.split()[0])
                                 if sentence[0].isdigit() else 5, unit, None, multiplier))
                self.assertIn("bot", ask.first_questions(extracted, bots).questions)
        attached = ask.extract("Alice mine dirt 5fun", ["Fun", "Alice"])
        self.assertEqual(attached.bot, "Alice")
        self.assertEqual([(n.value, n.unit, n.role) for n in attached.numbers], [(5, "fun", "every")])

    def test_a_longer_bot_name_that_starts_with_a_unit_keeps_the_name_and_drops_the_unit(self):
        extracted = ask.extract("hit cow 3 times every 2 Byou Bot", ["Byou Bot", "Alice"])
        self.assertEqual(extracted.bot, "Byou Bot")
        self.assertEqual([(n.value, n.unit, n.role, n.multiplier) for n in extracted.numbers],
                         [(3, "times", "count", 1), (2, None, None, 1)])

    def test_an_ambiguous_interval_unit_scales_only_as_an_interval(self):
        extracted = ask.extract("2 byou おきに 3kai hit cow", ["Byou"])
        questions = ask.first_questions(extracted, ["Byou"])
        key = next(key for key, index in questions.number_keys.items() if extracted.numbers[index].value == 2)
        first = first_response(questions, "hit", bot="unnamed", numbers={key: "every"})
        candidates = (("minecraft:cow", "minecraft:cow"),)
        target = ask.target_questions("hit", candidates, extracted)
        second = None if target is None else target_response(target, "t001")
        result = ask.interpret(extracted, first, second, threshold=0.5, candidates=candidates)
        self.assertIsInstance(result, ask.Plan)
        self.assertEqual((result.bot, result.count, result.every), ("Byou", 3, 40))

    def test_a_romaji_unit_spelled_like_another_bot_is_not_a_mention(self):
        extracted = ask.extract("Alice tsuchi wo 5 ko hotte", ["Ko", "Alice"])
        self.assertEqual([(number.value, number.unit, number.role) for number in extracted.numbers],
                         [(5, "ko", "count")])
        self.assertEqual(extracted.mentioned_bots, ("Alice",))
        self.assertEqual(extracted.bot, "Alice")


class QuestionShapeTests(unittest.TestCase):
    def test_the_first_request_has_catch_alls_key_maps_and_only_the_sentence_as_input(self):
        sentence = "come here 3"
        bots = ["Alice", "Bob"]
        extracted = ask.extract(sentence, bots)
        questions = ask.first_questions(extracted, bots)
        self.assertEqual(questions.input, sentence)
        self.assertEqual(questions.questions["scope"]["type"], "noul")
        self.assertEqual(set(questions.questions["skill"]["criteria"]), {*ask.SKILLS, "other"})
        for skill, japanese in (
                ("stop", "止まって"), ("come", "来て/こっち来て"), ("tp", "テレポートして/ワープして"),
                ("hit", "殴って/攻撃して/倒して"), ("mine", "掘って/壊して/集めて"), ("give", "渡して/ちょうだい/くれ"),
                ("look", "見て"), ("jump", "ジャンプして"), ("walk", "前に歩いて"), ("hold", "持って"),
                ("drop", "捨てて"), ("eat", "食べて"), ("wait", "待って")):
            with self.subTest(skill=skill):
                self.assertIn(japanese, questions.questions["skill"]["criteria"][skill])
        self.assertIn("Walk to the speaker", questions.questions["skill"]["criteria"]["come"])
        self.assertIn("Teleport to the speaker at once", questions.questions["skill"]["criteria"]["tp"])
        self.assertEqual(questions.bot_keys, {"b01": "Alice", "b02": "Bob"})
        self.assertEqual(set(questions.questions["bot"]["criteria"]), {"b01", "b02", "other", "unnamed"})
        self.assertEqual(questions.questions["bot"]["criteria"]["other"],
                         "A Bot, player or person not in this list is named or meant.")
        self.assertEqual(questions.questions["bot"]["criteria"]["unnamed"],
                         "No Bot is named or meant; the request could go to any Bot.")
        self.assertEqual(set(questions.questions["n1"]["criteria"]), {"count", "every", "other"})
        instructions = questions.questions["n1"]["instructions"]
        self.assertIn("number 3", instructions)
        self.assertIn("near \"come here 3\"", instructions)

    def test_numbered_bot_keys_are_zero_padded_past_99(self):
        bots = [f"Bot{index}" for index in range(1, 101)]
        questions = ask.first_questions(ask.extract("come", bots), bots)
        self.assertIn("b001", questions.bot_keys)
        self.assertIn("b100", questions.bot_keys)
        self.assertNotIn("b01", questions.bot_keys)

    def test_walk_and_wait_have_fixed_second_round_choice_questions(self):
        extracted = ask.extract("Alice walk forward", ["Alice"])
        walk = ask.target_questions("walk", (), extracted)
        self.assertIsNotNone(walk)
        self.assertEqual(set(walk.questions), {"direction"})
        self.assertEqual(set(walk.questions["direction"]["criteria"]),
                         {"forward", "back", "left", "right", "unclear"})
        self.assertEqual(walk.target_keys, {})

        wait = ask.target_questions("wait", (), extracted)
        self.assertIsNotNone(wait)
        self.assertEqual(set(wait.questions), {"time"})
        self.assertEqual(set(wait.questions["time"]["criteria"]),
                         {"morning", "noon", "evening", "night", "duration", "unclear"})
        self.assertEqual(wait.questions["time"]["criteria"]["duration"], "a duration in seconds was given")
        for skill in ("tp", "look", "jump", "eat"):
            with self.subTest(skill=skill):
                self.assertIsNone(ask.target_questions(skill, (), extracted))


class SuccessfulInterpretationTests(unittest.TestCase):
    def test_japanese_hit_units_need_no_bot_or_number_questions(self):
        sentence = "Alice 20 tick おきに 100 回殴って"
        bots = ["Alice", "Bob"]
        extracted = ask.extract(sentence, bots)
        questions = ask.first_questions(extracted, bots)
        self.assertEqual(set(questions.questions), {"scope", "skill"})
        self.assertEqual(questions.input, sentence)
        first = first_response(questions, "hit")
        target_questions = ask.target_questions("hit", [("zombie", "Zombie / ゾンビ")], extracted)
        self.assertIsNotNone(target_questions)
        second = target_response(target_questions, "any")
        plan = ask.interpret(extracted, first, second, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.bot, plan.target, plan.count, plan.every, plan.step),
                         ("Alice", None, 100, 20, "hit 100 20"))
        self.assertEqual(plan.confidence, 0.91)
        self.assertEqual(ask.command(plan), '/botscript run chain Alice "hit 100 20"')

    def test_romaji_tens_and_sound_changes_reach_the_validated_plan(self):
        candidates = (("minecraft:cow", "Cow"),)
        hit_cases = (
            ("Alice ushi wo nijukkai nagutte", 20, None),
            ("Alice ippun oki ni sankai nagutte", 3, 1200),
        )
        for sentence, count, every in hit_cases:
            with self.subTest(sentence=sentence):
                _, plan = interpret_with_target(sentence, ["Alice"], "hit", candidates, "minecraft:cow")
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.count, plan.every), (count, every))
        _, mined = interpret_with_target("Alice tsuchi wo hyakko hotte", ["Alice"], "mine", ask.MINE_CANDIDATES, "dirt")
        self.assertIsInstance(mined, ask.Plan)
        self.assertEqual((mined.count, mined.every), (100, None))

    def test_a_number_word_that_is_a_bot_name_is_a_hard_boundary(self):
        candidates = (("minecraft:cow", "Cow"),)
        cases = (
            ("Twenty five times hit cow", ["Twenty", "Alice"], "Twenty", 5),
            ("Five hit cow three times", ["Five", "Alice"], "Five", 3),
        )
        for sentence, bots, bot, count in cases:
            with self.subTest(sentence=sentence):
                _, plan = interpret_with_target(sentence, bots, "hit", candidates, "minecraft:cow")
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.bot, plan.count, plan.every), (bot, count, None))

    def test_scope_contributes_yes_probability_not_its_separate_confidence_field(self):
        extracted = ask.extract("Alice come", ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = response({
            "scope": {"type": "noul", "noul": 0.99, "confidence": 0.01},
            "skill": choice(questions.questions["skill"], "come", 0.94),
        })
        plan = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.confidence, 0.94)

    def test_english_mine_with_a_literal_block_needs_no_second_request(self):
        for sentence in ("Alice mine 10 oak_log", "Alice mine oak_log 10 please"):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                questions = ask.first_questions(extracted, ["Alice"])
                self.assertEqual(set(questions.questions), {"scope", "skill", "n1"})
                self.assertIsNone(ask.target_questions("mine", ask.MINE_CANDIDATES, extracted))
                first = first_response(questions, "mine", numbers={"n1": "count"})
                plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=ask.MINE_CANDIDATES)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.target, plan.count, plan.step), ("oak_log", 10, "mine oak_log 10"))

    def test_unknown_literal_words_do_not_resolve_a_mining_target(self):
        sentence = "Alice mine 10 please"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        target_questions = ask.target_questions("mine", ask.MINE_CANDIDATES, extracted)
        self.assertIsNotNone(target_questions)
        first = first_response(questions, "mine", numbers={"n1": "count"})
        second = target_response(target_questions, "t001")
        plan = ask.interpret(extracted, first, second, threshold=0.5, candidates=ask.MINE_CANDIDATES)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.step, "mine oak_log 10")

    def test_japanese_mine_uses_the_fake_second_answer_that_picks_oak_log(self):
        sentence = "原木を10個掘って"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "mine", bot="b01")
        target_questions = ask.target_questions(
            "mine", [("oak_log", "Oak Log / オークの原木"), ("stone", "Stone / 石")], extracted)
        self.assertIsNotNone(target_questions)
        second = target_response(target_questions, "t001")
        plan = ask.interpret(extracted, first, second, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.bot, plan.target, plan.count, plan.step), ("Alice", "oak_log", 10, "mine oak_log 10"))

    def test_a_namespaced_literal_item_is_reused_exactly_for_give(self):
        sentence = "Alice give 3 minecraft:bread"
        candidates = [("minecraft:bread", "Bread / パン")]
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        self.assertIsNone(ask.target_questions("give", candidates, extracted))
        first = first_response(questions, "give", numbers={"n1": "count"})
        plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=candidates)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.step, "give minecraft:bread 3")

    def test_a_bare_literal_item_resolves_to_the_supplied_candidate_id(self):
        sentence = "Alice give 3 bread please"
        candidates = [("minecraft:bread", "Bread / パン")]
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        self.assertIsNone(ask.target_questions("give", candidates, extracted))
        first = first_response(questions, "give", numbers={"n1": "count"})
        plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=candidates)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.target, plan.step), ("minecraft:bread", "give minecraft:bread 3"))

    def test_english_seconds_need_no_number_questions(self):
        sentence = "Alice hit zombie 3 times every 2 seconds"
        candidates = (("zombie", "Zombie"),)
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        self.assertEqual(set(questions.questions), {"scope", "skill"})
        self.assertIsNone(ask.target_questions("hit", candidates, extracted))
        first = first_response(questions, "hit")
        plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=candidates)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.step, "hit zombie 3 40")

    def test_simple_successes_are_table_driven(self):
        cases = (
            ("Alice 止まって", "stop", {}, "stop"),
            ("アリス 来て", "come", {}, "come"),
            ("Alice テレポートして", "tp", {}, "tp"),
        )
        for sentence, skill, numbers, step in cases:
            bots = ["アリス", "Alice"]
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, bots)
                questions = ask.first_questions(extracted, bots)
                first = first_response(questions, skill, numbers=numbers)
                plan = ask.interpret(extracted, first, None, threshold=0.5)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.bot, plan.step), (extracted.bot, step))

    def test_come_ignores_numbers_even_when_the_model_assigns_one(self):
        sentence = "Alice come 5000"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "come", numbers={"n1": "count"})
        plan = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.count, plan.every, plan.step), (None, None, "come"))

    def test_full_width_seconds_become_ticks_in_the_step(self):
        sentence = "Alice ２０秒おきに １００回殴って"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "hit")
        target_questions = ask.target_questions("hit", [], extracted)
        self.assertIsNotNone(target_questions)
        second = target_response(target_questions, "any")
        plan = ask.interpret(extracted, first, second, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.step, "hit 100 400")

    def test_tp_look_jump_and_eat_render_their_steps(self):
        cases = (
            ("Alice テレポートして", "tp", "tp"),
            ("Alice 見て", "look", "look"),
            ("Alice ジャンプして", "jump", "jump"),
            ("Alice 食べて", "eat", "eat"),
        )
        for sentence, skill, step in cases:
            with self.subTest(skill=skill):
                plan = interpret_with_second(sentence, skill)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.bot, plan.step), ("Alice", step))

    def test_tp_look_and_eat_ignore_stray_numbers_like_come(self):
        for skill in ("tp", "look", "eat"):
            with self.subTest(skill=skill):
                plan = interpret_with_second(f"Alice {skill} 5000", skill, numbers={"n1": "count"})
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.count, plan.every, plan.step), (None, None, skill))

    def test_jump_counts_are_optional_capped_at_64_and_never_scaled(self):
        cases = (
            ("Alice 3回ジャンプして", "jump 3"),
            ("Alice jump 64 times", "jump 64"),
        )
        for sentence, step in cases:
            with self.subTest(sentence=sentence):
                plan = interpret_with_second(sentence, "jump")
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, step)
        for sentence in ("Alice 100回ジャンプして", "Alice jump 65 times", "Alice jump 0 times"):
            with self.subTest(sentence=sentence):
                result = interpret_with_second(sentence, "jump")
                self.assertEqual(result, ask.Refusal("invalid_number"))

    def test_walk_renders_direction_and_seconds_without_tick_scaling(self):
        cases = (
            ("Alice 前に5秒歩いて", "forward", None, "walk forward 5"),
            ("Alice mae ni 5byou aruite", "forward", None, "walk forward 5"),
            ("Alice walk back 2 seconds", "back", None, "walk back 2"),
            ("Alice walk forward 3 secs", "forward", None, "walk forward 3"),
            ("Alice walk left", "left", None, "walk left"),
            ("Alice walk right 10s", "right", None, "walk right 10"),
            ("Alice walk forward 5", "forward", {"n1": "every"}, "walk forward 5"),
            ("Alice walk forward 5", "forward", {"n1": "count"}, "walk forward 5"),
        )
        for sentence, direction, numbers, step in cases:
            with self.subTest(sentence=sentence, numbers=numbers):
                plan = interpret_with_second(sentence, "walk", selected=direction, numbers=numbers)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, step)

    def test_walk_durations_outside_one_to_ten_seconds_are_refused(self):
        for sentence in ("Alice 前に20秒歩いて", "Alice walk forward 1 minute", "Alice walk forward 0 seconds",
                         "Alice walk forward 20 ticks"):
            with self.subTest(sentence=sentence):
                result = interpret_with_second(sentence, "walk", selected="forward")
                self.assertEqual(result, ask.Refusal("invalid_number"))

    def test_an_unclear_walk_direction_is_a_specific_refusal(self):
        result = interpret_with_second("Alice walk somewhere", "walk", selected="unclear")
        self.assertEqual(result, ask.Refusal("unclear_direction"))

    def test_a_low_confidence_walk_direction_opens_direction_candidates(self):
        sentence = "Alice walk forward 5 seconds"
        extracted = ask.extract(sentence, ["Alice"])
        first_questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(first_questions, "walk")
        direction_questions = ask.target_questions("walk", (), extracted)
        self.assertIsNotNone(direction_questions)
        answer = choice(direction_questions.questions["direction"], "forward", 0.4)
        answer["probabilities"] = {"forward": 0.4, "back": 0.2, "left": 0.1, "right": 0.0, "unclear": 0.3}
        second = direction_questions.read(response({"direction": answer}))
        result = ask.interpret(extracted, first, second, threshold=0.8)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual([plan.step for plan in result.plans],
                         ["walk forward 5", "walk back 5", "walk left 5"])
        self.assertEqual(result.confidence, 0.4)

    def test_wait_renders_seconds_and_minutes_as_seconds(self):
        cases = (
            ("Alice 30秒待って", "wait 30"),
            ("Alice 2分待って", "wait 120"),
            ("Alice 1分半待って", "wait 90"),
            ("Alice ippun han matte", "wait 90"),
            ("Alice 2fun matte", "wait 120"),
            ("Alice wait 5 seconds", "wait 5"),
            ("Alice wait 5 mins", "wait 300"),
            ("Alice wait 10 minutes", "wait 600"),
        )
        for sentence, step in cases:
            with self.subTest(sentence=sentence):
                plan = interpret_with_second(sentence, "wait", selected="duration")
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, step)
        bare = interpret_with_second("Alice wait 5", "wait", selected="duration", numbers={"n1": "every"})
        self.assertIsInstance(bare, ask.Plan)
        self.assertEqual(bare.step, "wait 5")

    def test_wait_renders_each_time_of_day(self):
        cases = (
            ("Alice 朝まで待って", "morning", "wait morning"),
            ("Alice 昼まで待って", "noon", "wait noon"),
            ("Alice 夕方まで待って", "evening", "wait evening"),
            ("Alice 夜まで待って", "night", "wait night"),
        )
        for sentence, selected, step in cases:
            with self.subTest(sentence=sentence):
                plan = interpret_with_second(sentence, "wait", selected=selected)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, step)

    def test_wait_durations_outside_one_to_600_seconds_are_refused(self):
        for sentence in ("Alice 601秒待って", "Alice wait 11 minutes", "Alice wait 0 seconds"):
            with self.subTest(sentence=sentence):
                result = interpret_with_second(sentence, "wait", selected="duration")
                self.assertEqual(result, ask.Refusal("invalid_number"))

    def test_wait_refuses_an_unclear_or_missing_duration(self):
        unclear = interpret_with_second("Alice wait a while", "wait", selected="unclear")
        self.assertEqual(unclear, ask.Refusal("unclear_wait_time"))
        missing = interpret_with_second("Alice wait", "wait", selected="duration")
        self.assertEqual(missing, ask.Refusal("unclear_wait_time"))

    def test_hold_and_drop_choose_inventory_items_like_give(self):
        candidates = (("minecraft:bread", "Bread / パン"),)
        for skill in ("hold", "drop"):
            with self.subTest(skill=skill):
                plan = interpret_with_second(f"Alice {skill} something", skill, candidates=candidates)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, f"{skill} minecraft:bread")

    def test_a_literal_hold_or_drop_item_resolves_directly_and_drop_takes_a_count(self):
        candidates = (("minecraft:bread", "Bread / パン"),)
        held = interpret_with_second("Alice hold bread", "hold", candidates=candidates)
        self.assertIsInstance(held, ask.Plan)
        self.assertEqual(held.step, "hold minecraft:bread")
        dropped = interpret_with_second("Alice drop 3 bread", "drop", candidates=candidates,
                                        numbers={"n1": "count"})
        self.assertIsInstance(dropped, ask.Plan)
        self.assertEqual(dropped.step, "drop minecraft:bread 3")

    def test_hold_refuses_a_count_because_its_step_has_no_count_argument(self):
        candidates = (("minecraft:bread", "Bread / パン"),)
        result = interpret_with_second("Alice hold 3 bread", "hold", candidates=candidates,
                                       numbers={"n1": "count"})
        self.assertEqual(result, ask.Refusal("invalid_number"))


class RangeTests(unittest.TestCase):
    def interpret_unit_sentence(self, sentence: str, skill: str):
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        candidates = {
            "hit": (("zombie", "Zombie"),),
            "mine": ask.MINE_CANDIDATES,
            "give": (("minecraft:bread", "Bread"),),
            "drop": (("minecraft:bread", "Bread"),),
        }.get(skill, ())
        return ask.interpret(extracted, first_response(questions, skill), None,
                             threshold=0.5, candidates=candidates)

    def test_chain_count_and_interval_boundaries(self):
        valid = (
            ("Alice hit zombie 1000 times", "hit", "hit zombie 1000"),
            ("Alice hit zombie 1 times 1200 tick", "hit", "hit zombie 1 1200"),
            ("Alice mine oak_log 1000 times", "mine", "mine oak_log 1000"),
            ("Alice give minecraft:bread 10455 times", "give", "give minecraft:bread 10455"),
            ("Alice drop minecraft:bread 10455 times", "drop", "drop minecraft:bread 10455"),
        )
        for sentence, skill, step in valid:
            with self.subTest(sentence=sentence):
                plan = self.interpret_unit_sentence(sentence, skill)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual(plan.step, step)
        invalid = (
            ("Alice hit zombie 1001 times", "hit"),
            ("Alice hit zombie 1 times 1201 tick", "hit"),
            ("Alice mine oak_log 1001 times", "mine"),
            ("Alice give minecraft:bread 10456 times", "give"),
            ("Alice drop minecraft:bread 10456 times", "drop"),
        )
        for sentence, skill in invalid:
            with self.subTest(sentence=sentence):
                result = self.interpret_unit_sentence(sentence, skill)
                self.assertIsInstance(result, ask.Refusal)
                self.assertEqual(result.reason, "invalid_number")

    def test_minutes_are_scaled_to_ticks_then_range_checked(self):
        result = self.interpret_unit_sentence("Alice hit zombie 3 times every 2 minutes", "hit")
        self.assertIsInstance(result, ask.Refusal)
        self.assertEqual(result.reason, "invalid_number")


class RefusalTests(unittest.TestCase):
    def interpreted(self, sentence: str, bots: list[str], skill: str, *, scope: float = 0.95,
                    bot: str | None = None, numbers: dict[str, str] | None = None,
                    target: tuple[list[tuple[str, str]], str] | None = None):
        extracted = ask.extract(sentence, bots)
        questions = ask.first_questions(extracted, bots)
        first = first_response(questions, skill, scope=scope, bot=bot, numbers=numbers)
        second = None
        if target is not None:
            target_questions = ask.target_questions(skill, target[0], extracted)
            self.assertIsNotNone(target_questions)
            second = target_response(target_questions, target[1])
        return ask.interpret(extracted, first, second, threshold=0.5,
                             candidates=target[0] if target is not None else ())

    def test_scope_skill_bot_and_target_refusals_are_stable_keys(self):
        cases = (
            ("what time is it", ["Alice"], "stop", {"scope": 0.2}, "out_of_scope"),
            ("Alice please dance", ["Alice"], "other", {}, "no_skill"),
            ("come here", ["Alice", "Bob", "Cara", "Dan"], "come", {"bot": "unnamed"}, "no_bot"),
        )
        for sentence, bots, skill, kwargs, reason in cases:
            with self.subTest(reason=reason):
                result = self.interpreted(sentence, bots, skill, **kwargs)
                self.assertIsInstance(result, ask.Refusal)
                self.assertEqual(result.reason, reason)

    def test_hit_every_without_a_count_is_refused(self):
        for target in (([], "any"), None):
            with self.subTest(target=target):
                result = self.interpreted("Alice 20 tick おきに殴って", ["Alice"], "hit", target=target)
                self.assertIsInstance(result, ask.Refusal)
                self.assertEqual(result.reason, "every_without_count")

    def test_two_numbers_assigned_to_count_are_refused(self):
        sentence = "Alice hit zombie 2 3"
        result = self.interpreted(sentence, ["Alice"], "hit", numbers={"n1": "count", "n2": "count"})
        self.assertIsInstance(result, ask.Refusal)
        self.assertEqual(result.reason, "ambiguous_count")

    def test_empty_hit_and_inventory_candidate_sets_say_what_is_missing(self):
        cases = (
            ("Alice 何かを殴って", "hit", "no_entities"),
            ("Alice りんごちょうだい", "give", "no_items"),
            ("Alice 何か持って", "hold", "no_items"),
            ("Alice 何か捨てて", "drop", "no_items"),
        )
        for sentence, skill, reason in cases:
            with self.subTest(skill=skill):
                result = self.interpreted(sentence, ["Alice"], skill)
                self.assertEqual(result, ask.Refusal(reason, bot="Alice"))

    def test_unmatched_targets_split_the_reason_by_skill(self):
        cases = (
            ("hit", (("minecraft:zombie", "Zombie"),), "no_matching_entity", "Alice"),
            ("give", (("minecraft:bread", "Bread"),), "no_matching_item", "Alice"),
            ("hold", (("minecraft:bread", "Bread"),), "no_matching_item", "Alice"),
            ("drop", (("minecraft:bread", "Bread"),), "no_matching_item", "Alice"),
            ("mine", (("stone", "Stone"),), "no_target", None),
        )
        for skill, candidates, reason, bot in cases:
            with self.subTest(skill=skill):
                result = self.interpreted(f"Alice {skill} something", ["Alice"], skill,
                                          target=(list(candidates), "other"))
                self.assertEqual(result, ask.Refusal(reason, bot=bot))

    def test_a_negative_count_is_not_reinterpreted_as_positive(self):
        result = self.interpreted("Alice hit zombie -5 times", ["Alice"], "hit")
        self.assertIsInstance(result, ask.Refusal)
        self.assertEqual(result.reason, "invalid_number")

    def test_spelled_negative_counts_are_refused_instead_of_becoming_positive(self):
        sentences = (
            "Alice hit cow -five times",
            "Alice hit cow minus five times",
            "Alice 牛を-五回殴って",
            "Alice 牛をマイナス五回殴って",
        )
        for sentence in sentences:
            with self.subTest(sentence=sentence):
                result = self.interpreted(sentence, ["Alice"], "hit")
                self.assertIsInstance(result, ask.Refusal)
                self.assertEqual(result.reason, "invalid_number")

    def test_a_zero_kanji_count_is_refused_instead_of_an_endless_hit(self):
        result = self.interpreted("Alice 牛を零回殴って", ["Alice"], "hit")
        self.assertIsInstance(result, ask.Refusal)
        self.assertEqual(result.reason, "invalid_number")

    def test_malformed_answers_become_bad_answer_never_an_exception(self):
        sentence = "Alice come"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        valid_skill = choice(questions.questions["skill"], "come")
        unknown_probability = choice(questions.questions["skill"], "come")
        unknown_probability["probabilities"] = {"bogus": 1.0}
        cases = (
            {},
            {"answers": {"skill": valid_skill}},
            response({"scope": noul(0.9), "skill": {}}),
            response({"scope": noul(0.9), "skill": {**valid_skill, "choice": "bogus"}}),
            response({"scope": noul(0.9), "skill": unknown_probability}),
            response({"scope": {"type": "noul", "noul": "0.9", "confidence": 0.9}, "skill": valid_skill}),
        )
        for first in cases:
            with self.subTest(first=first):
                self.assertEqual(ask.interpret(extracted, first, None, threshold=0.5).reason, "bad_answer")

    def test_a_malformed_second_answer_is_also_bad_answer(self):
        sentence = "Alice 何かを殴って"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "hit")
        target_questions = ask.target_questions("hit", [], extracted)
        bad = target_questions.read(response({"target": {"type": "choice", "choice": "t999",
                                                         "probabilities": {"any": 0.5, "other": 0.5},
                                                         "confidence": 0.5}}))
        self.assertEqual(ask.interpret(extracted, first, bad, threshold=0.5).reason, "bad_answer")


class CandidateAndSafetyTests(unittest.TestCase):
    def test_an_unnamed_no_target_skill_offers_each_bot(self):
        for sentence, skill in (("come", "come"), ("tp", "tp"), ("stop", "stop")):
            with self.subTest(skill=skill):
                bots = ["Alice", "Bob"]
                extracted = ask.extract(sentence, bots)
                questions = ask.first_questions(extracted, bots)
                first = first_response(questions, skill, bot="unnamed")
                result = ask.interpret(extracted, first, None, threshold=0.5)
                self.assertIsInstance(result, ask.Candidates)
                self.assertEqual([plan.bot for plan in result.plans], bots)
                self.assertEqual([plan.skill for plan in result.plans], [skill, skill])
                self.assertEqual(result.confidence, 0.93)

    def test_unnamed_bot_candidates_follow_probabilities_then_bot_order(self):
        bots = ["Alice", "Bob", "Cara"]
        extracted = ask.extract("come", bots)
        questions = ask.first_questions(extracted, bots)
        first = first_response(questions, "come", bot="unnamed")
        first["answers"]["bot"]["probabilities"] = {
            "b01": 0.4,
            "b02": 0.5,
            "b03": 0.4,
            "other": 0.01,
            "unnamed": 0.93,
        }
        result = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual([plan.bot for plan in result.plans], ["Bob", "Alice", "Cara"])

    def test_unnamed_hit_and_inventory_skills_still_need_a_named_bot(self):
        for skill in ("hit", "give", "hold", "drop"):
            with self.subTest(skill=skill):
                bots = ["Alice", "Bob"]
                extracted = ask.extract(f"{skill} something", bots)
                questions = ask.first_questions(extracted, bots)
                first = first_response(questions, skill, bot="unnamed")
                result = ask.interpret(extracted, first, None, threshold=0.5, candidates=())
                self.assertEqual(result, ask.Refusal("no_bot"))

    def test_an_unnamed_choice_with_more_than_three_bots_is_refused(self):
        bots = ["Alice", "Bob", "Cara", "Dan"]
        extracted = ask.extract("come", bots)
        questions = ask.first_questions(extracted, bots)
        first = first_response(questions, "come", bot="unnamed")
        result = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertEqual(result, ask.Refusal("no_bot"))

    def test_other_means_an_unlisted_bot_was_named(self):
        bots = ["Alice", "Bob"]
        extracted = ask.extract("Goldie come here", bots)
        questions = ask.first_questions(extracted, bots)
        first = first_response(questions, "come", bot="other")
        result = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertEqual(result, ask.Refusal("unknown_bot"))

    def test_unnamed_with_exactly_one_bot_resolves_to_that_bot(self):
        extracted = ask.extract("come", ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "come", bot="unnamed")
        result = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(result, ask.Plan)
        self.assertEqual((result.bot, result.step), ("Alice", "come"))

    def test_low_confidence_returns_the_best_and_two_bot_alternatives(self):
        extracted = ask.extract("come here", ["A", "B", "C"])
        questions = ask.first_questions(extracted, ["A", "B", "C"])
        first = response({
            "scope": noul(0.99),
            "skill": choice(questions.questions["skill"], "come", 0.98),
            "bot": {
                "type": "choice",
                "choice": "b01",
                "probabilities": {"b01": 0.4, "b02": 0.35, "b03": 0.2, "other": 0.05, "unnamed": 0.0},
                "confidence": 0.4,
            },
        })
        result = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual(len(result.plans), 3)
        self.assertEqual([plan.bot for plan in result.plans], ["A", "B", "C"])
        self.assertEqual([plan.step for plan in result.plans], ["come", "come", "come"])
        self.assertEqual(result.confidence, 0.4)

    def test_catch_alls_do_not_use_up_bot_alternative_slots(self):
        extracted = ask.extract("come here", ["Alice", "Bob", "Cara"])
        questions = ask.first_questions(extracted, ["Alice", "Bob", "Cara"])
        first = response({
            "scope": noul(0.99),
            "skill": choice(questions.questions["skill"], "come", 0.98),
            "bot": {
                "type": "choice",
                "choice": "b01",
                "probabilities": {"b01": 0.41, "unnamed": 0.29, "b02": 0.17, "b03": 0.12, "other": 0.01},
                "confidence": 0.41,
            },
        })
        result = ask.interpret(extracted, first, None, threshold=0.8)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual([plan.bot for plan in result.plans], ["Alice", "Bob", "Cara"])

    def test_a_low_confidence_listed_bot_does_not_hide_better_skill_alternatives(self):
        bots = ["Alice", "Bob"]
        extracted = ask.extract("come", bots)
        questions = ask.first_questions(extracted, bots)
        skill_answer = choice(questions.questions["skill"], "come", 0.5)
        skill_answer["probabilities"] = dict.fromkeys(questions.questions["skill"]["criteria"], 0.0)
        skill_answer["probabilities"].update({"stop": 0.38, "come": 0.5, "other": 0.01})
        bot_answer = choice(questions.questions["bot"], "b01", 0.72)
        bot_answer["probabilities"] = {"b01": 0.72, "b02": 0.2, "other": 0.05, "unnamed": 0.03}
        first = response({"scope": noul(0.99), "skill": skill_answer, "bot": bot_answer})
        result = ask.interpret(extracted, first, None, threshold=0.8)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual([(plan.bot, plan.step) for plan in result.plans],
                         [("Alice", "come"), ("Alice", "stop")])
        self.assertEqual(result.confidence, 0.5)

    def test_bot_dependent_target_skills_never_offer_another_bot_with_the_first_bots_target(self):
        # Candidates came from the chosen Bot's inventory or surroundings; Bob may hold no apple.
        candidates = (("minecraft:apple", "minecraft:apple"),)
        for skill in ("give", "hit", "hold", "drop"):
            with self.subTest(skill=skill):
                extracted = ask.extract(f"{skill} food", ["Alice", "Bob"])
                questions = ask.first_questions(extracted, ["Alice", "Bob"])
                first = response({
                    "scope": noul(0.99),
                    "skill": choice(questions.questions["skill"], skill, 0.98),
                    "bot": {"type": "choice", "choice": "b01",
                            "probabilities": {"b01": 0.5, "b02": 0.45, "other": 0.05, "unnamed": 0.0},
                            "confidence": 0.5},
                })
                target = ask.target_questions(skill, candidates, extracted)
                second = target_response(target, "t001")
                result = ask.interpret(extracted, first, second, threshold=0.8, candidates=candidates)
                self.assertIsInstance(result, ask.Candidates)
                self.assertEqual([plan.bot for plan in result.plans], ["Alice"])

    def test_target_skill_alternatives_do_not_reuse_another_skills_target_answer(self):
        extracted = ask.extract("Alice mine 10", ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        target_questions = ask.target_questions("mine", ask.MINE_CANDIDATES, extracted)
        self.assertIsNotNone(target_questions)
        skill_answer = choice(questions.questions["skill"], "mine", 0.5)
        skill_answer["probabilities"] = dict.fromkeys(questions.questions["skill"]["criteria"], 0.0)
        skill_answer["probabilities"].update({"come": 0.2, "mine": 0.5, "give": 0.3})
        first = response({
            "scope": noul(0.99),
            "skill": skill_answer,
            "n1": choice(questions.questions["n1"], "count", 0.92),
        })
        second = target_response(target_questions, "t001")
        result = ask.interpret(extracted, first, second, threshold=0.75, candidates=ask.MINE_CANDIDATES)
        self.assertIsInstance(result, ask.Candidates)
        self.assertEqual([plan.skill for plan in result.plans], ["mine", "come"])
        self.assertEqual([plan.step for plan in result.plans], ["mine oak_log 10", "come"])

    def test_semicolons_and_newlines_never_reach_the_step(self):
        sentence = "Alice come; stop\nAlice hit"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "come")
        plan = ask.interpret(extracted, first, None, threshold=0.5)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual(plan.step, "come")
        self.assertNotIn(";", plan.step)
        self.assertNotIn("\n", plan.step)

    def test_mine_candidates_exist_in_the_tool_table_after_minecraft_qualification(self):
        self.assertGreaterEqual(len(ask.MINE_CANDIDATES), 35)
        self.assertLessEqual(len(ask.MINE_CANDIDATES), 45)
        for type_id, description in ask.MINE_CANDIDATES:
            with self.subTest(type_id=type_id):
                qualified = type_id if ":" in type_id else f"minecraft:{type_id}"
                self.assertIn(qualified, BLOCKS)
                self.assertIn(" / ", description)

    def test_several_distinct_literal_blocks_need_the_target_question(self):
        sentence = "Alice, instead of stone, mine dirt"
        extracted = ask.extract(sentence, ["Alice"])
        questions = ask.first_questions(extracted, ["Alice"])
        target_questions = ask.target_questions("mine", ask.MINE_CANDIDATES, extracted)
        self.assertIsNotNone(target_questions)
        self.assertIn("stone", target_questions.target_keys.values())
        self.assertIn("dirt", target_questions.target_keys.values())
        selected = next(key for key, type_id in target_questions.target_keys.items() if type_id == "dirt")
        first = first_response(questions, "mine")
        second = target_response(target_questions, selected)
        plan = ask.interpret(extracted, first, second, threshold=0.5, candidates=ask.MINE_CANDIDATES)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.target, plan.step), ("dirt", "mine dirt"))

    def test_literal_blocks_missing_from_mine_candidates_are_prepended(self):
        extracted = ask.extract("Alice mine oak_leaves dirt", ["Alice"])
        target_questions = ask.target_questions("mine", ask.MINE_CANDIDATES, extracted)
        self.assertIsNotNone(target_questions)
        self.assertEqual(target_questions.target_keys["t001"], "oak_leaves")
        self.assertIn("dirt", target_questions.target_keys.values())

    def test_one_distinct_literal_target_still_resolves_directly_when_repeated(self):
        for sentence in ("Alice mine stone stone", "Alice mine stone minecraft:stone"):
            with self.subTest(sentence=sentence):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertIsNone(ask.target_questions("mine", ask.MINE_CANDIDATES, extracted))

    def test_several_hit_or_give_literal_candidates_need_the_target_question(self):
        cases = (
            ("hit", "Alice hit zombie skeleton",
             (("zombie", "Zombie"), ("skeleton", "Skeleton"))),
            ("give", "Alice give bread apple",
             (("minecraft:bread", "Bread"), ("minecraft:apple", "Apple"))),
        )
        for skill, sentence, candidates in cases:
            with self.subTest(skill=skill):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertIsNotNone(ask.target_questions(skill, candidates, extracted))
        repeated = ask.extract("Alice hit zombie zombie", ["Alice"])
        self.assertIsNone(ask.target_questions("hit", (("zombie", "Zombie"),), repeated))

    def test_multi_word_inventory_literals_resolve_the_longest_item_name(self):
        apples = (("minecraft:apple", "Apple"), ("minecraft:golden_apple", "Golden Apple"))
        for skill in ("drop", "hold", "give"):
            sentence = f"Alice {skill} a golden apple"
            with self.subTest(skill=skill):
                extracted = ask.extract(sentence, ["Alice"])
                self.assertIsNone(ask.target_questions(skill, apples, extracted))
                questions = ask.first_questions(extracted, ["Alice"])
                first = first_response(questions, skill)
                plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=apples)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.target, plan.step),
                                 ("minecraft:golden_apple", f"{skill} minecraft:golden_apple"))

    def test_a_single_word_inventory_literal_still_matches_the_short_item_name(self):
        apples = (("minecraft:apple", "Apple"), ("minecraft:golden_apple", "Golden Apple"))
        extracted = ask.extract("Alice drop an apple", ["Alice"])
        self.assertIsNone(ask.target_questions("drop", apples, extracted))
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "drop")
        plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=apples)
        self.assertIsInstance(plan, ask.Plan)
        self.assertEqual((plan.target, plan.step), ("minecraft:apple", "drop minecraft:apple"))

    def test_multi_word_inventory_literals_are_joined(self):
        cases = (
            ("oak log", "minecraft:oak_log", "Oak Log"),
            ("raw iron", "minecraft:raw_iron", "Raw Iron"),
        )
        for spoken, type_id, description in cases:
            with self.subTest(type_id=type_id):
                candidates = ((type_id, description),)
                extracted = ask.extract(f"Alice drop the {spoken}", ["Alice"])
                self.assertIsNone(ask.target_questions("drop", candidates, extracted))
                questions = ask.first_questions(extracted, ["Alice"])
                first = first_response(questions, "drop")
                plan = ask.interpret(extracted, first, None, threshold=0.5, candidates=candidates)
                self.assertIsInstance(plan, ask.Plan)
                self.assertEqual((plan.target, plan.step), (type_id, f"drop {type_id}"))

    def test_a_longer_unavailable_item_name_does_not_fall_back_to_its_shortened_form(self):
        candidates = (("minecraft:apple", "Apple"),)
        extracted = ask.extract("Alice drop a golden apple", ["Alice"])
        target_questions = ask.target_questions("drop", candidates, extracted)
        self.assertIsNotNone(target_questions)
        questions = ask.first_questions(extracted, ["Alice"])
        first = first_response(questions, "drop")
        second = target_response(target_questions, "other")
        refusal = ask.interpret(extracted, first, second, threshold=0.5, candidates=candidates)
        self.assertIsInstance(refusal, ask.Refusal)
        self.assertEqual(refusal.reason, "no_matching_item")

    def test_a_partial_longer_item_phrase_does_not_resolve_directly(self):
        candidates = (("minecraft:golden_apple", "Golden Apple"),)
        extracted = ask.extract("Alice drop golden apple pie", ["Alice"])
        self.assertIsNotNone(ask.target_questions("drop", candidates, extracted))

    def test_overlapping_multi_word_literal_matches_do_not_skip_the_target_question(self):
        candidates = (("minecraft:golden_apple", "Golden Apple"), ("minecraft:apple_pie", "Apple Pie"))
        extracted = ask.extract("Alice drop golden apple pie", ["Alice"])
        target_questions = ask.target_questions("drop", candidates, extracted)
        self.assertIsNotNone(target_questions)
        self.assertIn("minecraft:golden_apple", target_questions.target_keys.values())
        self.assertIn("minecraft:apple_pie", target_questions.target_keys.values())

    def test_literal_candidate_matches_ignore_only_the_minecraft_namespace(self):
        for word, candidate in (("zombie", "minecraft:zombie"), ("minecraft:zombie", "zombie")):
            with self.subTest(word=word, candidate=candidate):
                extracted = ask.extract(f"Alice hit {word}", ["Alice"])
                self.assertIsNone(ask.target_questions("hit", [(candidate, "Zombie")], extracted))
        extracted = ask.extract("Alice hit zombie", ["Alice"])
        other = ask.target_questions("hit", [("example:zombie", "Zombie")], extracted)
        self.assertIsNotNone(other)

    def test_hit_candidates_are_truncated_to_253_in_order(self):
        sentence = "Alice hit something"
        extracted = ask.extract(sentence, ["Alice"])
        candidates = [(f"type{index:03d}", f"Type {index}") for index in range(300)]
        questions = ask.target_questions("hit", candidates, extracted)
        self.assertIsNotNone(questions)
        self.assertEqual(len(questions.target_keys), 253)
        self.assertEqual(questions.target_keys["t001"], "type000")
        self.assertEqual(questions.target_keys["t253"], "type252")
        self.assertNotIn("t254", questions.target_keys)
        self.assertIn("any", questions.questions["target"]["criteria"])

    def test_a_bot_name_with_spaces_or_quotes_is_quoted_in_command(self):
        plan = ask.Plan("Alice Smith", "come", None, None, None, "come", 0.9)
        self.assertEqual(ask.command(plan), '/botscript run chain "Alice Smith" "come"')
        quoted = ask.Plan('A "B"', "stop", None, None, None, "stop", 0.9)
        self.assertEqual(ask.command(quoted), '/botscript run chain "A \\"B\\"" "stop"')
        self.assertEqual(shlex.split(ask.command(plan))[3], "Alice Smith")
        self.assertEqual(shlex.split(ask.command(quoted))[3], 'A "B"')


if __name__ == "__main__":
    unittest.main()
