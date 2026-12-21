"""The endbotd side of ``/botask``: validated chain plans from a natural-language sentence.

The link's ordered thread only checks, queues and answers the submission. Every API call and
world read runs on this service's small executor, and every player-facing answer goes back
through endbotd's ordered delivery callback. The sentence, model text and steps are logged only by the
operator's explicit ``[ask] debug-log`` opt-in.
"""

from __future__ import annotations

import json
import re
import shlex
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

from endbot_core import ask, ask_llm
from endbot_core.commands import strip_colors
from endbot_core.forms import ActionScreen, Button, Run
from endbot_core.i18n import tr
from endbot_core.planner import PlanProblem, World, expand
from endbotd.decisions import DecisionsClient, DecisionsError
from endbotd.llm import LlmClient, LlmError

MAX_ASK_WORKERS = 4
RATE_WINDOW_SECONDS = 60.0
ENTITY_CANDIDATE_LIMIT = 64
# A full 16-block visible scan normally finishes in well under a second. Three seconds bounds the
# polling total; at the deadline the nearest-first partial result is planning context, never a failure.
VISIBLE_SCAN_SECONDS = 3.0
VISIBLE_SCAN_POLL_SECONDS = 0.05

TARGET_SKILLS = {"hit", "mine", "give", "hold", "drop"}
QUOTED_LINE = '"{sentence}": {reason}'
QUOTED_SENTENCE = '"{sentence}"'
MAX_QUOTED_SENTENCE = 60
MAX_DEBUG_LINE = 2000
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
LLM_FALLBACK_CODES = {"rate_limited", "unavailable", "bad_response"}

# These blocks are the ones chain's crafting, smelting and container steps target. A lit furnace
# is the same container block in another state.
STATION_BLOCKS = {
    "crafting_table": "crafting_table",
    "furnace": "furnace",
    "lit_furnace": "furnace",
    "blast_furnace": "blast_furnace",
    "lit_blast_furnace": "blast_furnace",
    "smoker": "smoker",
    "lit_smoker": "smoker",
    "chest": "chest",
    "barrel": "barrel",
}

# An unknown Bot can only be inferred locally when it is written as a capitalized vocative before
# a request word ("Goldie, come here"). Ordinary capitalized requests must never become Bot names.
REQUEST_WORDS = {
    "attack", "break", "bring", "can", "collect", "come", "could", "craft", "dig", "drop", "eat", "follow",
    "gather", "get", "give", "hello", "hey", "hi", "hit", "hold", "jump", "look", "make", "mine", "please",
    "put", "smelt", "stop", "take", "teleport", "tp", "wait", "walk", "would",
}

PRECHECK_LINES = {
    "not_player": "/botask is available only to players",
    "disabled": "natural-language commands are not enabled on this server",
    "scripting_disabled": "scripting is not enabled on this server",
    "empty": "give /botask a sentence",
    "over_rate_limit": "too many /botask requests; try again in a minute",
    "in_flight": "wait for your previous /botask request",
    "no_online_bot": "no online Bot is yours to control",
    "bot_list_unavailable": "the Bot list could not be read; try again later",
    # Neutral on purpose: the shadowing script may be someone else's private script. The log line says why.
    "chain_shadowed": "/botask is unavailable on this server; ask the operator",
    "scripts_unavailable": "Scripts are unavailable; see the server log",
}

REFUSAL_LINES = {
    "too_long": "the sentence is too long; use at most 200 characters",
    "no_bots": "no online Bot is yours to control",
    "too_many_bots": "too many Bots are yours to control",
    "out_of_scope": "I can turn one sentence into one Bot action; use /botscript run chain or plain /bot commands",
    "no_skill": "I could not find a supported Bot action; use /botscript run chain or plain /bot commands",
    "no_bot": "which Bot? Name one: {bots}",
    "unknown_bot": "no online Bot you may control has that name; online: {bots}",
    "no_items": "{bot} has no items",
    "no_matching_item": "{bot} has no item like that",
    "no_entities": "nothing {bot} can hit is nearby",
    "no_matching_entity": "nothing like that is near {bot}",
    "no_target": "I could not tell which block to mine",
    "ambiguous_count": "the sentence has more than one count",
    "ambiguous_every": "the sentence has more than one interval",
    "every_without_count": "an interval needs a hit count",
    "invalid_number": "that number is outside the supported range",
    "unsupported_every": "only hit can use an interval",
    "unclear_direction": "I could not tell which way to walk: forward, back, left or right",
    "unclear_wait_time": "I could not tell how long or until when to wait",
    "bad_answer": "the answer could not be read",
    "decimal_number": "decimals are not supported; use whole numbers",
}

DECISION_LINES = {
    "no_key": "natural-language commands are not set up; ask the operator to save an API key",
    "unauthorized": "the API key was rejected; ask the operator to replace it",
    "rate_limited": "the language service is busy; try again later",
    "bad_request": "the language service refused the request",
    "unavailable": "the language service is unavailable; try again later",
    "bad_response": "the language service answer could not be read",
}


def _safe_name(name) -> str:
    """A GamerTag made single-line for a log field; the sentence is never part of it."""
    text = str(name or "?")[:64]
    return "".join(character if ord(character) >= 0x20 else " " for character in text)


def _quoted_sentence(sentence: str) -> str:
    text = CONTROL_CHARACTERS.sub("", strip_colors(sentence))
    if len(text) > MAX_QUOTED_SENTENCE:
        return text[:MAX_QUOTED_SENTENCE - 3] + "..."
    return text


def _capped_debug_text(value: object, width: int) -> str:
    """Single-line debug content of at most ``width`` characters, with controls replaced."""
    text = CONTROL_CHARACTERS.sub("?", str(value))
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[:width - 3] + "..."


def _choice(response, key: str) -> str | None:
    """A choice inside a response, or None when its shape is already wrong (``interpret`` says so)."""
    try:
        value = response["answers"][key]["choice"]
    except (KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


def _command_argv(text: str) -> list[str]:
    """Argv whose typed-equivalent text shlex-splits to the same bot and steps as its command."""
    prefix = "/botscript run chain "
    tokens = shlex.split(text)
    if not text.startswith(prefix) or len(tokens) != 5 or tokens[:3] != ["/botscript", "run", "chain"]:
        raise ValueError("not a chain command")
    return ["run", "chain", text[len(prefix):]]


def _chain_command(bot: str, steps: list[str]) -> str:
    """The `/botscript` command for validated steps, quoted as shlex reads it."""
    bot_text = str(bot)
    if not bot_text or any(character.isspace() or character in "\"'\\" for character in bot_text):
        bot_text = '"' + bot_text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    chain = "; ".join(steps).replace("\\", "\\\\").replace('"', '\\"')
    return f'/botscript run chain {bot_text} "{chain}"'


def _unknown_vocative(extracted: ask.Extracted) -> str | None:
    """A capitalized leading Bot name explicitly punctuated as a vocative, when it is not a visible Bot."""
    if extracted.mentioned_bots:
        return None
    match = re.match(r"\s*([A-Z][A-Za-z0-9_]{1,15})\s*[,:]\s*([A-Za-z]+)", extracted.sentence)
    if match is None:
        return None
    name, following = match.group(1), match.group(2).lower()
    if name.lower() in REQUEST_WORDS or following not in REQUEST_WORDS:
        return None
    return name


def _leading_bot_name(sentence: str, names: Sequence[str]) -> str | None:
    """The visible Bot named as the sentence's leading vocative, if one is."""
    text = sentence.lstrip()
    for name in sorted((name for name in names if name), key=len, reverse=True):
        if name.isascii():
            if text[:len(name)].casefold() != name.casefold():
                continue
        elif not text.startswith(name):
            continue
        rest = text[len(name):]
        if name.isascii() and rest and rest[0].isascii() and (rest[0].isalnum() or rest[0] == "_"):
            continue
        if not rest or rest[0].isspace() or rest[0] in ",:、，：" or rest.startswith(("に", "は", "が")):
            return name
    return None


class WorldReadError(RuntimeError):
    """A Bot surroundings or inventory read failed before a plan could be checked."""


class AskService:
    """Rate-limit, interpret and complete ``/botask`` requests away from the link thread.

    ``bots`` returns the online Bot profiles the principal may control (already ownership-filtered
    by its caller). ``run`` is ``AsyncCommandRunner.submit``; ``deliver`` queues chat and optional
    form views on endbotd's delivery thread.
    """

    def __init__(
        self,
        config,
        *,
        bots: Callable[[object], list[dict]],
        control,
        world,
        scripting_enabled: Callable[[], bool],
        chain_problem: Callable[[], str | None] = lambda: None,
        run: Callable[[list[str], object], bool],
        deliver: Callable[..., None],
        log: Callable[[str, str], None],
        decisions=None,
        llm=None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self._bots = bots
        self._control = control
        self._world = world
        self._scripting_enabled = scripting_enabled
        self._chain_problem = chain_problem
        self._run = run
        self._deliver = deliver
        self._log = log
        self._decisions = (decisions if decisions is not None else
                           DecisionsClient(config.ask_key_path, config.ask_model, config.ask_timeout))
        self._llm = (llm if llm is not None else
                     LlmClient(config.ask_key_path, getattr(config, "ask_llm_model", "gemini-3.5-flash-lite"),
                               config.ask_timeout))
        self._clock = clock
        self._sleep = sleep
        self._executor = ThreadPoolExecutor(max_workers=MAX_ASK_WORKERS, thread_name_prefix="endbotd-ask")
        self._lock = threading.Lock()
        self._requests = defaultdict(deque)
        self._in_flight = set()
        self._next_debug_id = 0

    def close(self) -> None:
        """Stop accepting queued interpretation work; an API call already running finishes by itself."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _debug_enabled(self) -> bool:
        return bool(getattr(self.config, "ask_debug_log", False))

    def _start_debug(self, sentence: str) -> str | None:
        """Allocate the request's correlation id and log its sentence when local debugging is on."""
        if not self._debug_enabled():
            return None
        with self._lock:
            self._next_debug_id += 1
            number = self._next_debug_id
        request_id = f"{number:06d}"
        self._debug(request_id, "sentence", sentence)
        return request_id

    def _debug(self, request_id: str | None, label: str, value: object) -> None:
        """One capped INFO line through the ordinary endbotd log callback."""
        if request_id is None or not self._debug_enabled():
            return
        prefix = f"/botask debug {request_id}: {label}: "
        width = max(0, MAX_DEBUG_LINE - len(prefix))
        self._log("info", prefix + _capped_debug_text(value, width))

    def _debug_steps(self, request_id: str | None, steps: Sequence[str]) -> None:
        encoded = json.dumps(list(steps), ensure_ascii=False, separators=(",", ":"))
        self._debug(request_id, "expanded steps", encoded)

    def submit(self, sentence: str, principal) -> bool:
        """Run the synchronous refusals, then queue interpretation; True means accepted."""
        started = self._clock()
        debug_id = self._start_debug(sentence)
        if principal.kind != "player" or principal.player_id is None:
            self._precheck_refusal(principal, started, "not_player")
            return False
        if not self.config.ask_enabled:
            self._precheck_refusal(principal, started, "disabled")
            return False
        if not self._scripting_enabled():
            self._precheck_refusal(principal, started, "scripting_disabled")
            return False
        if not sentence.strip():
            self._precheck_refusal(principal, started, "empty")
            return False
        # /botask runs `/botscript run chain`, and a stored script that predates the built-in wins that name:
        # running it would hand the validated step to someone else's script (or be refused as theirs).
        problem = self._chain_problem()
        if problem is not None:
            self._precheck_refusal(principal, started, problem)
            return False

        key = str(principal.player_id)
        now = self._clock()
        with self._lock:
            requests = self._requests[key]
            while requests and now - requests[0] >= RATE_WINDOW_SECONDS:
                requests.popleft()
            if len(requests) >= self.config.ask_per_minute:
                code = "over_rate_limit"
            elif key in self._in_flight:
                code = "in_flight"
            else:
                code = None
                requests.append(now)
                self._in_flight.add(key)
        if code is not None:
            self._precheck_refusal(principal, started, code)
            return False

        self._chat(principal, "Thinking...")
        try:
            self._executor.submit(self._work, sentence, principal, started, debug_id)
        except RuntimeError:
            with self._lock:
                self._in_flight.discard(key)
                if self._requests[key]:
                    self._requests[key].pop()
            self._precheck_refusal(principal, started, "bot_list_unavailable")
            return False
        return True

    def _mode(self) -> str:
        return getattr(self.config, "ask_mode", "decision")

    def _precheck_refusal(self, principal, started: float, code: str) -> None:
        self._chat(principal, PRECHECK_LINES[code])
        self._record(principal, started, "refusal", code=code)

    def _worker_refusal(self, principal, started: float, sentence: str, code: str) -> None:
        self._quoted_chat(principal, sentence, PRECHECK_LINES[code])
        self._record(principal, started, "refusal", code=code)

    def _player_line(self, principal, template: str, **params) -> str:
        return f"Endbot: {tr(principal.language, template, **params)}"

    def _chat(self, principal, template: str, **params) -> None:
        self._deliver(principal.player_id or "console", [self._player_line(principal, template, **params)])

    def _quoted_chat(self, principal, sentence: str, template: str, **params) -> None:
        reason = tr(principal.language, template, **params)
        self._chat(principal, QUOTED_LINE, sentence=_quoted_sentence(sentence), reason=reason)

    def _work(self, sentence: str, principal, started: float, debug_id: str | None = None) -> None:
        key = str(principal.player_id)
        try:
            try:
                bots = list(self._bots(principal))
            except Exception:  # noqa: BLE001 - any control failure is the same player-facing refusal
                self._worker_refusal(principal, started, sentence, "bot_list_unavailable")
                return
            if not bots:
                self._worker_refusal(principal, started, sentence, "no_online_bot")
                return
            self._complete(sentence, principal, bots, started, debug_id)
        except Exception as error:  # noqa: BLE001 - no worker exception may escape without a player answer
            self._quoted_chat(principal, sentence, "the request could not be completed; try again later")
            self._record(principal, started, "error", code="internal", level="error", detail=type(error).__name__)
        finally:
            with self._lock:
                self._in_flight.discard(key)

    def _complete(self, sentence: str, principal, bots: list[dict], started: float,
                  debug_id: str | None = None) -> None:
        if self._mode() == "llm":
            self._complete_llm(sentence, principal, bots, started, debug_id)
            return
        try:
            outcome = self._interpret(sentence, bots, principal)
        except DecisionsError as error:
            self._quoted_chat(principal, sentence, DECISION_LINES.get(error.code, DECISION_LINES["unavailable"]))
            self._record(principal, started, "error", code=error.code)
            return
        except WorldReadError:
            self._quoted_chat(principal, sentence, "could not read the Bot's surroundings")
            self._record(principal, started, "refusal", code="surroundings")
            return
        self._decision_outcome(outcome, sentence, principal, bots, started)

    def _complete_llm(self, sentence: str, principal, bots: list[dict], started: float,
                      debug_id: str | None = None) -> None:
        try:
            selected = self._llm_context(sentence, principal, bots)
        except WorldReadError:
            self._quoted_chat(principal, sentence, "could not read the Bot's surroundings")
            self._record(principal, started, "refusal", code="surroundings")
            return
        if isinstance(selected, ask.Refusal):
            self._bot_refusal(selected, sentence, principal, bots, started)
            return
        bot, context = selected
        self._debug(debug_id, "context", json.dumps(context, ensure_ascii=False, separators=(",", ":")))
        contents = [{"role": "user", "parts": [{"text": ask_llm.prompt_text(context, sentence)}]}]
        try:
            text = self._llm.generate(contents)
            self._debug(debug_id, "model answer turn 1", text)
            answer = ask_llm.parse_answer(text)
        except LlmError as error:
            self._llm_error(error, sentence, principal, bots, started)
            return
        except ask_llm.BadAnswer:
            self._fallback_decisions(sentence, principal, bots, started)
            return

        if answer.refuse is not None or answer.ask is not None:
            raw_text = answer.refuse if answer.refuse is not None else answer.ask
            model_text = ask_llm.sanitize_model_text(raw_text)
            if not model_text:
                self._fallback_decisions(sentence, principal, bots, started)
                return
            self._quoted_chat(principal, sentence, "{text}", text=model_text)
            self._record(
                principal, started, "refusal" if answer.refuse is not None else "question",
                code="model_refuse" if answer.refuse is not None else "model_ask",
            )
            return

        expanded, note, repaired = self._expand_repairing(
            answer, text, contents, bot, context, sentence, principal, bots, started, debug_id
        )
        if expanded is None:
            return
        self._run_plan(expanded, note, bot, sentence, principal, started, repaired=repaired)

    def _llm_error(self, error: LlmError, sentence: str, principal, bots: list[dict], started: float,
                   *, repaired: bool = False) -> None:
        if error.code in LLM_FALLBACK_CODES:
            self._fallback_decisions(sentence, principal, bots, started, repaired=repaired)
            return
        self._quoted_chat(principal, sentence, DECISION_LINES.get(error.code, DECISION_LINES["unavailable"]))
        self._record(principal, started, "error", code=error.code, repaired=repaired)

    def _fallback_decisions(self, sentence: str, principal, bots: list[dict], started: float,
                            *, repaired: bool = False) -> None:
        try:
            outcome = self._interpret(sentence, bots, principal)
        except DecisionsError as error:
            self._quoted_chat(principal, sentence, DECISION_LINES.get(error.code, DECISION_LINES["unavailable"]))
            self._record(principal, started, "error", code=error.code, fallback=True, repaired=repaired)
            return
        except WorldReadError:
            self._quoted_chat(principal, sentence, "could not read the Bot's surroundings")
            self._record(principal, started, "refusal", code="surroundings", fallback=True, repaired=repaired)
            return
        self._decision_outcome(outcome, sentence, principal, bots, started, fallback=True, repaired=repaired)

    def _expand_repairing(
        self,
        answer: ask_llm.Answer,
        text: str,
        contents: list[dict],
        bot: str,
        context: dict,
        sentence: str,
        principal,
        bots: list[dict],
        started: float,
        debug_id: str | None = None,
    ) -> tuple[list[str] | None, str, bool]:
        """Expand steps, with exactly one model repair turn after a ``PlanProblem``."""
        world = World(
            inventory=dict(context["inventory"]),
            visible_blocks=frozenset(context["visible_blocks_nearby"]),
            reachable=frozenset(context["stations_nearby"]),
            entities=frozenset(context["entities_nearby"]),
        )
        recipes = self._recipes(bot)

        def expand_debug(steps: list[str]) -> list[str]:
            expanded = expand(steps, world, recipes)
            self._debug_steps(debug_id, expanded)
            return expanded

        try:
            return expand_debug(list(answer.steps)), answer.note, False
        except WorldReadError:
            self._quoted_chat(principal, sentence, "could not read the Bot's surroundings")
            self._record(principal, started, "refusal", code="surroundings")
            return None, "", False
        except PlanProblem as first_problem:
            self._debug(debug_id, "planner problem", str(first_problem))
            problem = ask_llm.sanitize_model_text(str(first_problem))

        repair_contents = [
            *contents,
            {"role": "model", "parts": [{"text": text}]},
            {"role": "user", "parts": [{"text": f"That plan cannot run: {problem}. Reply with corrected JSON only."}]},
        ]
        try:
            repaired_text = self._llm.generate(repair_contents)
            self._debug(debug_id, "model answer turn 2", repaired_text)
            repaired_answer = ask_llm.parse_answer(repaired_text)
        except LlmError as error:
            self._llm_error(error, sentence, principal, bots, started, repaired=True)
            return None, "", True
        except ask_llm.BadAnswer:
            self._fallback_decisions(sentence, principal, bots, started, repaired=True)
            return None, "", True

        if repaired_answer.steps:
            try:
                return expand_debug(list(repaired_answer.steps)), repaired_answer.note, True
            except WorldReadError:
                self._quoted_chat(principal, sentence, "could not read the Bot's surroundings")
                self._record(principal, started, "refusal", code="surroundings", repaired=True)
                return None, "", True
            except PlanProblem as error:
                self._debug(debug_id, "planner problem", str(error))
                problem_text = ask_llm.sanitize_model_text(str(error))
                self._quoted_chat(
                    principal, sentence, "I could not make a plan that works: {problem}", problem=problem_text
                )
                self._record(principal, started, "refusal", code="bad_plan", repaired=True)
                return None, "", True
        raw_text = repaired_answer.refuse if repaired_answer.refuse is not None else repaired_answer.ask
        model_text = ask_llm.sanitize_model_text(raw_text or "")
        if model_text:
            self._quoted_chat(principal, sentence, "{text}", text=model_text)
            self._record(
                principal, started, "refusal" if repaired_answer.refuse is not None else "question",
                code="model_refuse" if repaired_answer.refuse is not None else "model_ask", repaired=True,
            )
        else:
            self._fallback_decisions(sentence, principal, bots, started, repaired=True)
        return None, "", True

    def _recipes(self, bot: str):
        """A per-request caching ``recipes(item)`` for ``planner.expand``."""
        cache = {}

        def recipes(item: str) -> dict:
            key = item.lower().removeprefix("minecraft:")
            if key in cache:
                return cache[key]
            qualified = item if ":" in item else f"minecraft:{item}"
            try:
                result = self._control.request("recipe", name=bot, item=qualified)
                recipe = result.get("recipe") if isinstance(result, dict) else None
                if not isinstance(recipe, dict):
                    raise TypeError("recipe result is malformed")
            except Exception as error:
                raise WorldReadError() from error
            cache[key] = recipe
            return recipe

        return recipes

    def _run_plan(
        self,
        steps: list[str],
        note: str,
        bot: str,
        sentence: str,
        principal,
        started: float,
        *,
        repaired: bool = False,
    ) -> None:
        if not steps:
            text = ask_llm.sanitize_model_text(note) or tr(principal.language, "Already done.")
            self._chat(principal, "{text}", text=text)
            self._record(principal, started, "done", code="ok", repaired=repaired)
            return
        command = _chain_command(bot, steps)
        try:
            argv = _command_argv(command)
        except (ValueError, TypeError):
            self._quoted_chat(principal, sentence, "the answer could not be read")
            self._record(principal, started, "refusal", code="bad_answer", steps=len(steps), repaired=repaired)
            return
        if len(steps) == 1:
            self._chat(principal, "Running {command}", command=command)
            if not self._run(argv, principal):
                self._quoted_chat(principal, sentence, "command service is unavailable")
                self._record(principal, started, "error", code="command_unavailable", steps=1, repaired=repaired)
                return
            self._record(principal, started, "plan", code="ok", steps=1, repaired=repaired)
            return

        quoted = tr(principal.language, QUOTED_SENTENCE, sentence=_quoted_sentence(sentence))
        lines = [quoted]
        clean_note = ask_llm.sanitize_model_text(note)
        if clean_note:
            lines.extend(("", clean_note))
        lines.extend(f"{index}. {step}" for index, step in enumerate(steps, 1))
        buttons = (
            Button(tr(principal.language, "Run"), Run((tuple(argv),), command="botscript")),
            Button(tr(principal.language, "Cancel"), Run((), command="botscript")),
        )
        screen = ActionScreen(tr(principal.language, "Run this plan?"), "\n".join(lines), buttons)
        self._deliver(principal.player_id, [], screen)
        self._record(principal, started, "plan", code="ok", steps=len(steps), repaired=repaired)

    def _bot_refusal(
        self,
        refusal: ask.Refusal,
        sentence: str,
        principal,
        bots: list[dict],
        started: float,
        *,
        fallback: bool = False,
        repaired: bool = False,
    ) -> None:
        template = REFUSAL_LINES.get(refusal.reason, REFUSAL_LINES["bad_answer"])
        names = [str(bot["name"]) for bot in bots]
        self._quoted_chat(principal, sentence, template, bot=refusal.bot or "?", bots=", ".join(names[:3]))
        self._record(principal, started, "refusal", code=refusal.reason, fallback=fallback, repaired=repaired)

    def _decision_outcome(
        self,
        outcome,
        sentence: str,
        principal,
        bots: list[dict],
        started: float,
        *,
        fallback: bool = False,
        repaired: bool = False,
    ) -> None:
        if isinstance(outcome, ask.Plan):
            text = ask.command(outcome)
            try:
                argv = _command_argv(text)
            except (ValueError, TypeError):
                self._quoted_chat(principal, sentence, "the answer could not be read")
                self._record(principal, started, "refusal", skill=outcome.skill,
                             confidence=outcome.confidence, code="bad_answer", fallback=fallback, repaired=repaired)
                return
            self._chat(principal, "Running {command}", command=text)
            if not self._run(argv, principal):
                self._quoted_chat(principal, sentence, "command service is unavailable")
                self._record(principal, started, "error", skill=outcome.skill, confidence=outcome.confidence,
                             code="command_unavailable", fallback=fallback, repaired=repaired)
                return
            self._record(principal, started, "plan", skill=outcome.skill, confidence=outcome.confidence,
                         code="ok", steps=1, fallback=fallback, repaired=repaired)
            return

        if isinstance(outcome, ask.Candidates):
            buttons = []
            for plan in outcome.plans:
                text = ask.command(plan)
                argv = tuple(_command_argv(text))
                buttons.append(Button(text, Run((argv,), command="botscript")))
            buttons.append(Button(tr(principal.language, "Cancel"), Run((), command="botscript")))
            content = tr(principal.language, QUOTED_SENTENCE, sentence=_quoted_sentence(sentence))
            screen = ActionScreen(tr(principal.language, "Which did you mean?"), content, tuple(buttons))
            self._deliver(principal.player_id, [], screen)
            first = outcome.plans[0]
            self._record(principal, started, "candidates", skill=first.skill, confidence=outcome.confidence,
                         code="ok", steps=1, fallback=fallback, repaired=repaired)
            return

        self._bot_refusal(outcome, sentence, principal, bots, started, fallback=fallback, repaired=repaired)

    def _visible_scan_blocks(self, identity_id: str, limit: int) -> list[str]:
        """Collect the scan job's types, using its nearest-first partial result at the time limit.

        A slow or interrupted scan never fails the request: once ``begin`` has accepted the job,
        status or cancellation failures simply leave the newest partial list already received.
        """
        begun = self._world.visible_scan_begin(identity_id, limit)
        scan_id = begun.get("scanId") if isinstance(begun, dict) else None
        if not isinstance(scan_id, str) or not scan_id:
            raise TypeError("visible scan begin result is malformed")
        blocks: list[str] = []
        finished = False
        deadline = self._clock() + VISIBLE_SCAN_SECONDS
        try:
            while True:
                try:
                    report = self._world.visible_scan_status(scan_id)
                except Exception:  # noqa: BLE001 - a scan read failure leaves the newest partial context
                    break
                if not isinstance(report, dict):
                    raise TypeError("visible scan status result is malformed")
                found = report.get("blocks")
                if not isinstance(found, list) or not all(isinstance(block, str) for block in found):
                    raise TypeError("visible scan blocks result is malformed")
                blocks = list(found)
                state = report.get("state")
                if state in {"complete", "not_found"}:
                    finished = True
                    break
                if state not in {"queued", "reading"}:
                    raise TypeError("visible scan state is malformed")
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                self._sleep(min(VISIBLE_SCAN_POLL_SECONDS, remaining))
            return blocks
        finally:
            if not finished:
                try:
                    self._world.visible_scan_cancel(scan_id)
                except Exception:  # noqa: BLE001, S110 - expiry cleans a job cancellation cannot reach
                    pass

    def _llm_context(self, sentence: str, principal, bots: list[dict]) -> tuple[str, dict] | ask.Refusal:
        """Choose the Bot and read only the bounded planning context."""
        names = [str(bot["name"]) for bot in bots]
        extracted = ask.extract(sentence, names)
        if extracted.refusal is not None:
            return ask.Refusal(extracted.refusal)
        chosen = extracted.bot
        if chosen is None and _unknown_vocative(extracted) is not None:
            return ask.Refusal("unknown_bot")
        if len(names) == 1:
            if chosen is None:
                chosen = names[0]
        else:
            chosen = _leading_bot_name(extracted.sentence, names)
            if chosen is None:
                return ask.Refusal("no_bot")

        folded = chosen.casefold()
        try:
            # Read the visible Bots again right before reading one's surroundings: ownership or visibility
            # may have changed while the request waited for its worker.
            visible = list(self._bots(principal))
        except Exception as error:
            raise WorldReadError() from error
        profile = next((bot for bot in visible if str(bot.get("name", "")).casefold() == folded), None)
        if profile is None:
            return ask.Refusal("unknown_bot")
        bot_name = str(profile["name"])
        try:
            inventory_result = self._world.inventory(bot_name, profile["identityId"])
            slots = inventory_result.get("slots") if isinstance(inventory_result, dict) else None
            if not isinstance(slots, list):
                raise TypeError("inventory result is malformed")
            inventory = {}
            for slot in slots:
                if not isinstance(slot, dict) or not str(slot.get("slot", "")).isdecimal():
                    continue
                item = slot.get("name")
                if not isinstance(item, str):
                    continue
                try:
                    count = int(slot.get("count", 0))
                except (TypeError, ValueError):
                    continue
                if count > 0:
                    inventory[item] = inventory.get(item, 0) + count

            visible_names = self._visible_scan_blocks(profile["identityId"], ENTITY_CANDIDATE_LIMIT)
            stations = sorted({
                STATION_BLOCKS[block.removeprefix("minecraft:")]
                for block in visible_names
                if block.removeprefix("minecraft:") in STATION_BLOCKS
            })

            result = self._control.request("entities", name=bot_name, limit=ENTITY_CANDIDATE_LIMIT)
            entities_result = result.get("entities") if isinstance(result, dict) else None
            if not isinstance(entities_result, list):
                raise TypeError("entities result is malformed")
            entities = []
            for entity in entities_result:
                if not isinstance(entity, dict) or not isinstance(entity.get("type"), str):
                    continue
                if entity["type"].casefold() != "minecraft:player":
                    entities.append(entity["type"])

            found_time = self._world.world_time()
            phase = found_time.get("phase") if isinstance(found_time, dict) else None
            if phase not in {"day", "sunset", "night", "sunrise"}:
                raise TypeError("world time result is malformed")
        except Exception as error:
            raise WorldReadError() from error

        context = ask_llm.build_context(
            bot=bot_name,
            time_of_day=phase,
            inventory=inventory,
            visible_blocks=visible_names,
            stations_nearby=stations,
            entities=entities,
        )
        return bot_name, context

    def _interpret(self, sentence: str, bots: list[dict], principal):
        """The extract/questions/decide/interpret pipeline; DecisionsError and WorldReadError escape."""
        names = [str(bot["name"]) for bot in bots]
        extracted = ask.extract(sentence, names)
        if extracted.refusal is not None:
            return ask.interpret(extracted, {}, {}, threshold=self.config.ask_confirm_below, candidates=())

        first_questions = ask.first_questions(extracted, names)
        first = {"answers": self._decisions.decide(extracted.sentence, first_questions.questions)}
        skill = _choice(first, "skill")
        second = None
        candidates = ()

        if skill in TARGET_SKILLS:
            bot_name = extracted.bot
            if bot_name is None:
                chosen = _choice(first, "bot")
                if chosen == "unnamed" and len(first_questions.bot_keys) == 1:
                    chosen = next(iter(first_questions.bot_keys))  # same rule as ask.interpret
                bot_name = first_questions.bot_keys.get(chosen)
            if skill == "mine" or bot_name is not None:
                candidates = self._candidates(skill, bot_name or "", principal)
                argument_questions = ask.target_questions(skill, candidates, extracted)
                if argument_questions is not None and (skill != "hit" or candidates):
                    response = {"answers": self._decisions.decide(extracted.sentence, argument_questions.questions)}
                    second = (argument_questions, response)
        elif skill in {"walk", "wait"}:
            argument_questions = ask.target_questions(skill, candidates, extracted)
            if argument_questions is not None:
                response = {"answers": self._decisions.decide(extracted.sentence, argument_questions.questions)}
                second = (argument_questions, response)
        return ask.interpret(
            extracted, first, second, threshold=self.config.ask_confirm_below, candidates=candidates
        )

    def _candidates(self, skill: str, bot_name: str, principal) -> tuple[tuple[str, str], ...]:
        if skill == "mine":
            return ask.MINE_CANDIDATES
        folded = bot_name.casefold()
        try:
            # Read the visible Bots again right before reading one's surroundings or inventory: its owner may
            # have made it private during the first decision, and then nothing of it may reach the API or form.
            bots = list(self._bots(principal))
        except Exception as error:  # same refusal as any other read failure
            raise WorldReadError() from error
        profile = next((bot for bot in bots if str(bot.get("name", "")).casefold() == folded), None)
        if profile is None:
            raise WorldReadError()
        try:
            if skill == "hit":
                return self._hit_candidates(profile)
            if skill in {"give", "hold", "drop"}:
                return self._inventory_candidates(profile)
            raise ValueError(f"unsupported target skill: {skill}")
        except Exception as error:
            raise WorldReadError() from error

    def _hit_candidates(self, profile: dict) -> tuple[tuple[str, str], ...]:
        result = self._control.request("entities", name=profile["name"], limit=ENTITY_CANDIDATE_LIMIT)
        entities = result.get("entities")
        if not isinstance(entities, list):
            raise TypeError("entities result is malformed")
        candidates = []
        seen = set()
        for entity in entities:
            if not isinstance(entity, dict):
                continue
            entity_type = entity.get("type")
            if not isinstance(entity_type, str):
                continue
            key = entity_type.casefold()
            if key in seen or key == "minecraft:player" or not ask._valid_type(entity_type):
                continue
            seen.add(key)
            candidates.append((entity_type, entity_type))
        return tuple(candidates)

    def _inventory_candidates(self, profile: dict) -> tuple[tuple[str, str], ...]:
        inventory = self._world.inventory(profile["name"], profile["identityId"])
        slots = inventory.get("slots") if isinstance(inventory, dict) else None
        if not isinstance(slots, list):
            raise TypeError("inventory result is malformed")
        candidates = []
        seen = set()
        for slot in slots:
            if not isinstance(slot, dict):
                continue
            item = slot.get("name")
            if isinstance(item, str) and item not in seen:
                seen.add(item)
                candidates.append((item, item))
        return tuple(candidates)

    def _record(
        self,
        principal,
        started: float,
        outcome: str,
        *,
        skill: str = "-",
        confidence: float = 0.0,
        code: str = "-",
        level: str = "info",
        detail: str = "",
        steps: int = 0,
        fallback: bool = False,
        repaired: bool = False,
    ) -> None:
        elapsed = max(0, int((self._clock() - started) * 1000))
        extra = f" error={detail}" if detail else ""
        self._log(
            level,
            f"/botask {_safe_name(principal.name)}: outcome={outcome} skill={skill} "
            f"confidence={confidence:.2f} code={code} elapsed={elapsed}ms mode={self._mode()} steps={steps} "
            f"fallback={'yes' if fallback else 'no'} repair={'yes' if repaired else 'no'}{extra}",
        )
