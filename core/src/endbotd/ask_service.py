"""The endbotd side of ``/botask``: one natural-language sentence to one validated chain step.

The link's ordered thread only checks, queues and answers the submission. Every Decisions API
call and world read runs on this service's small executor, and every player-facing answer goes
back through endbotd's ordered delivery callback. The sentence itself is never logged.
"""

from __future__ import annotations

import re
import shlex
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from endbot_core import ask
from endbot_core.commands import strip_colors
from endbot_core.forms import ActionScreen, Button, Run
from endbot_core.i18n import tr
from endbotd.decisions import DecisionsClient, DecisionsError

MAX_ASK_WORKERS = 4
RATE_WINDOW_SECONDS = 60.0
ENTITY_CANDIDATE_LIMIT = 64

TARGET_SKILLS = {"hit", "mine", "give", "hold", "drop"}
QUOTED_LINE = '"{sentence}": {reason}'
QUOTED_SENTENCE = '"{sentence}"'
MAX_QUOTED_SENTENCE = 60
CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f-\x9f]")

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


def _choice(response, key: str) -> str | None:
    """A choice inside a response, or None when its shape is already wrong (``interpret`` says so)."""
    try:
        value = response["answers"][key]["choice"]
    except (KeyError, TypeError):
        return None
    return value if isinstance(value, str) else None


def _command_argv(text: str) -> list[str]:
    """Argv whose typed-equivalent text shlex-splits to the same bot and step as ``ask.command``."""
    prefix = "/botscript run chain "
    tokens = shlex.split(text)
    if not text.startswith(prefix) or len(tokens) != 5 or tokens[:3] != ["/botscript", "run", "chain"]:
        raise ValueError("not a one-step chain command")
    return ["run", "chain", text[len(prefix):]]


class WorldReadError(RuntimeError):
    """A Bot surroundings or inventory read failed before the second decision could be made."""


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
        clock: Callable[[], float] = time.monotonic,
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
        self._clock = clock
        self._executor = ThreadPoolExecutor(max_workers=MAX_ASK_WORKERS, thread_name_prefix="endbotd-ask")
        self._lock = threading.Lock()
        self._requests = defaultdict(deque)
        self._in_flight = set()

    def close(self) -> None:
        """Stop accepting queued interpretation work; an API call already running finishes by itself."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def submit(self, sentence: str, principal) -> bool:
        """Run the synchronous refusals, then queue interpretation; True means accepted."""
        started = self._clock()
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
            self._executor.submit(self._work, sentence, principal, started)
        except RuntimeError:
            with self._lock:
                self._in_flight.discard(key)
                if self._requests[key]:
                    self._requests[key].pop()
            self._precheck_refusal(principal, started, "bot_list_unavailable")
            return False
        return True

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

    def _work(self, sentence: str, principal, started: float) -> None:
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
            self._complete(sentence, principal, bots, started)
        except Exception as error:  # noqa: BLE001 - no worker exception may escape without a player answer
            self._quoted_chat(principal, sentence, "the request could not be completed; try again later")
            self._record(principal, started, "error", code="internal", level="error", detail=type(error).__name__)
        finally:
            with self._lock:
                self._in_flight.discard(key)

    def _complete(self, sentence: str, principal, bots: list[dict], started: float) -> None:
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

        if isinstance(outcome, ask.Plan):
            text = ask.command(outcome)
            try:
                argv = _command_argv(text)
            except (ValueError, TypeError):
                self._quoted_chat(principal, sentence, "the answer could not be read")
                self._record(principal, started, "refusal", skill=outcome.skill,
                             confidence=outcome.confidence, code="bad_answer")
                return
            self._chat(principal, "Running {command}", command=text)
            if not self._run(argv, principal):
                self._quoted_chat(principal, sentence, "command service is unavailable")
                self._record(principal, started, "error", skill=outcome.skill,
                             confidence=outcome.confidence, code="command_unavailable")
                return
            self._record(principal, started, "plan", skill=outcome.skill, confidence=outcome.confidence, code="ok")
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
                         code="ok")
            return

        template = REFUSAL_LINES.get(outcome.reason, REFUSAL_LINES["bad_answer"])
        names = [str(bot["name"]) for bot in bots]
        self._quoted_chat(
            principal,
            sentence,
            template,
            bot=outcome.bot or "?",
            bots=", ".join(names[:3]),
        )
        self._record(principal, started, "refusal", code=outcome.reason)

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
    ) -> None:
        elapsed = max(0, int((self._clock() - started) * 1000))
        extra = f" error={detail}" if detail else ""
        self._log(
            level,
            f"/botask {_safe_name(principal.name)}: outcome={outcome} skill={skill} "
            f"confidence={confidence:.2f} code={code} elapsed={elapsed}ms{extra}",
        )
