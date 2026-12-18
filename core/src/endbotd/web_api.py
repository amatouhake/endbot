"""What a signed-in browser can ask over its WebSocket (docs/WEB.md P11; docs/WEB_PROTOCOL.md).

Every message builds the ``web`` principal again, so a revoke or a role change holds
at once. Visibility is the in-game rule: only what this principal may see. A log is
this player's own run and job events, kept in memory only, and rendered in the
language the page asks for.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace

from endbot_core import areas
from endbot_core.commands import error_code, strip_colors
from endbot_core.control import RuntimeControlError, bot_profiles
from endbot_core.events import Event, render
from endbot_core.group_forms import GroupGuard
from endbot_core.group_results import HISTORY_SIZE
from endbot_core.i18n import localize_error, tr
from endbot_core.operations import EVENTS, OPERATIONS, RESERVED_BOT_NAMES, Operation
from endbot_core.ownership import VISIBILITIES, owner_key
from endbot_core.principal import Principal
from endbot_core.script_forms import TEMPLATES, ScriptGuard, policy_text, unknown_bot_text

LOG_LINES = 200
POLL_SECONDS = 2.0
# Script commands worth a history line. The others answer with what a script holds, which belongs on its own screen.
SCRIPT_HISTORY = frozenset({"copy", "delete", "private", "reload", "rename", "restore", "run", "save", "share", "stop",
                            "visibility"})
GROUP_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,15}")
BOT_NAME = re.compile(r"[A-Za-z0-9_]{1,16}")
# The store's rule (script_store.script_name), so a name the page could never save is refused before anything runs.
SCRIPT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,15}")
# `script.stop` names a run by its id, which is not a script name.
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
TRIGGER_NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")
TRIGGER_KIND = re.compile(r"[a-z]+\.[a-z][a-z_]*|schedule")
OWNER_KEY = re.compile(r"(?:console|xuid:[0-9]{1,20}|player:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
                       r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})")
FILTER_FIELD = re.compile(r"[a-z][a-z0-9_]{0,31}")
MAX_TRIGGER_ARGUMENTS = 32
MAX_TRIGGER_ARGUMENT = 256
MAX_FILTER_TEXT = 1024  # endbot_core.watches.MAX_AREA_TEXT: the longest area clause the game accepts
MAX_TOPIC = 200
# Not for the web: an in-game screen, chat help, and what stays with the console.
WEB_REFUSED_OPERATIONS = frozenset({"menu", "help", "owner"})
# What the commands say about a name the patterns above refuse, so the page has words for it too.
BAD_TARGET = "Invalid Bot or Group name"
BAD_GROUP_NAME = "Group names must start with a letter/underscore and contain 1-16 letters, digits or underscores"
BAD_SCRIPT_NAME = "Script names must start with a letter/underscore and contain 1-16 letters, digits or underscores"
MAX_NAME = 32
MAX_MEMBER_INDEX = 999
_LINE = re.compile(r"(?:^|\s)script:(\d+):")
LANGUAGES = {"en", "ja"}


def _plain(line: str) -> str:
    """A reply as the page shows it: no chat colours, and no "Endbot:" in Endbot's own page."""
    return strip_colors(line).removeprefix("Endbot: ")


@dataclass
class _Subscriber:
    xuid: str
    topics: set[str]
    push: Callable[[object], None]
    language: str
    token: str
    # The status it last heard, so that it hears only of changes.
    last: str = ""


class WebApi:
    def __init__(self, auth, *, commands, scripts, control, bds_up: Callable[[], bool],
                 display_name: Callable[[], str], clock: Callable[[], float] = time.time, runner=None,
                 triggers=None, log: Callable[[str, str], None] | None = None) -> None:
        self._auth = auth
        self._runner = runner
        self._commands = commands
        self._scripts = scripts
        self._control = control
        self._bds_up = bds_up
        self._display_name = display_name
        self._clock = clock
        self._triggers = triggers
        # The server log. Commands reach it through the runner; a trigger is changed here, so it is written here.
        self._server_log = log
        self._lock = threading.Lock()
        self._logs: dict[str, deque] = {}
        # conn -> what a push needs: dropped when the connection closes, or when its session has ended.
        self._subscribers: dict[str, _Subscriber] = {}
        self._stopped = threading.Event()
        self._poller: threading.Thread | None = None

    # -- requests --------------------------------------------------------------

    def handle(self, token: str, conn: str, message: object, push: Callable[[object], None]) -> dict | None:
        language = message.get("lang") if isinstance(message, dict) else None
        language = language if language in LANGUAGES else "en"
        # A page reads the Bot on show by itself, for as long as it stays open: that is no sign of anyone there.
        by_itself = isinstance(message, dict) and message.get("type") == "query" and message.get("what") == "bot"
        principal = self._auth.principal(token, language, active=not by_itself)
        if principal is None:
            return {"type": "result", "code": "signed_out"}
        if not isinstance(message, dict):
            return {"type": "result", "code": "invalid_request"}
        kind = message.get("type")
        if kind == "event.kinds":
            return {"type": "result", "code": "ok", "data": {"kinds": EVENTS}}
        if kind == "query":
            return self._query(principal, message.get("what"), message)
        topic = message.get("topic")
        if kind == "subscribe" and isinstance(topic, str) and topic in {"status", "log", "triggers"}:
            return self._subscribe(principal, token, conn, topic, push)
        if kind == "subscribe" and isinstance(topic, str) and topic.startswith("trigger:"):
            return self._subscribe_trigger(principal, token, conn, topic, push)
        if kind == "unsubscribe" and isinstance(topic, str) and topic in {"status", "log", "triggers"}:
            with self._lock:
                entry = self._subscribers.get(conn)
                if entry is not None:
                    entry.topics.discard(topic)
            return {"type": "result", "code": "ok"}
        if kind == "unsubscribe" and isinstance(topic, str) and topic.startswith("trigger:"):
            return self._unsubscribe_trigger(conn, topic)
        if kind == "op":
            return self._operation(principal, message.get("operation"))
        if isinstance(kind, str) and kind.startswith("script."):
            return self._script(principal, kind[len("script."):], message)
        if isinstance(kind, str) and kind.startswith("group."):
            return self._group(principal, kind[len("group."):], message)
        if isinstance(kind, str) and kind.startswith("trigger."):
            return self._trigger(principal, kind[len("trigger."):], message)
        return {"type": "result", "code": "unsupported"}

    # -- operations (docs/WEB.md P11) -------------------------------------------

    def _operation(self, principal: Principal, operation: object) -> dict:
        """One registry operation, through the same command path as chat: same checks, same wording."""
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str):
            return {"type": "result", "code": "invalid_argument"}
        name, target, params = operation["op"], operation.get("target"), operation.get("params", {})
        if not isinstance(params, dict):
            return {"type": "result", "code": "invalid_argument"}
        if name in WEB_REFUSED_OPERATIONS or name not in OPERATIONS:
            return self._invalid(principal, "Unknown or invalid Bot action: {operation}", operation=name[:MAX_NAME])
        # A reserved word as the target would be read as that root command instead ("help status").
        if isinstance(target, str) and target.casefold() in RESERVED_BOT_NAMES:
            return self._invalid(principal, BAD_TARGET)
        try:
            typed = Operation(name, target if isinstance(target, str) else None, params)
            argv = typed.argv()
        except (ValueError, TypeError) as error:
            return self._refused(error, principal, "invalid_argument")
        try:
            equivalent = {"command": typed.text(), "luau": typed.luau()}
        except Exception:  # noqa: BLE001
            equivalent = None
        answer = self._command(principal, argv, "bot")
        if equivalent is not None:
            answer["equivalent"] = equivalent
        return answer

    def _command(self, principal: Principal, argv: list[str], root: str, record: bool = True) -> dict:
        try:
            result = self._runner.call(argv, principal, command=root, record=record)
        except TimeoutError:
            return {"type": "result", "code": "timeout"}
        answer = {"type": "result", "code": result.code, "messages": [_plain(line) for line in result.messages]}
        try:
            json.dumps(result.data)
        except (TypeError, ValueError):
            return answer  # A menu's data is for a form; the messages say what happened.
        if result.data is not None:
            answer["data"] = result.data
        return answer

    @staticmethod
    def _invalid(principal: Principal, template: str, **params: object) -> dict:
        """A name refused before it reaches a command, in the words the command would have used."""
        return {"type": "result", "code": "invalid_argument",
                "messages": [tr(principal.language, template, **params)]}

    @staticmethod
    def _refused(error: BaseException, principal: Principal, code: str | None = None) -> dict:
        message = localize_error(error, principal.language)
        answer = {"type": "result", "code": code or error_code(error), "messages": [message]}
        # A declaration or compile error names its line, for the editor's margin.
        line = _LINE.search(message)
        if line:
            answer["line"] = int(line[1])
        return answer

    # -- scripts ---------------------------------------------------------------------

    def _script(self, principal: Principal, action: str, message: dict) -> dict:
        name = message.get("name")
        if action != "list" and action != "templates" and action != "stop" and (
                not isinstance(name, str) or not SCRIPT_NAME.fullmatch(name)):
            return self._invalid(principal, BAD_SCRIPT_NAME)
        try:
            return self._script_action(principal, action, name, message)
        except (ValueError, RuntimeError, OSError) as error:
            return self._refused(error, principal)

    def _script_action(self, principal: Principal, action: str, name: str | None, message: dict) -> dict:
        scripts = self._scripts
        if action == "list":
            return {"type": "result", "code": "ok", "data": {"scripts": scripts.listing(principal),
                                                             "canAuthor": principal.can_author}}
        if action == "templates":
            return {"type": "result", "code": "ok", "data": dict(TEMPLATES)}
        if action == "get":
            return {"type": "result", "code": "ok", "data": scripts.detail(name, principal)}
        if action == "declaration":
            return {"type": "result", "code": "ok", "data": scripts.declaration(name, principal)}
        if action == "compile":
            return {"type": "result", "code": "ok", "data": scripts.compile(name, message.get("source"), principal)}
        if action == "save":
            return self._script_save(principal, name, message)
        if action == "run":
            return self._script_run(principal, name, message)
        if action == "stop":
            run = message.get("run")
            if not isinstance(run, str) or not RUN_ID.fullmatch(run):
                return {"type": "result", "code": "invalid_argument"}
            return self._command(principal, ["stop", shlex.quote(run)], "botscript")
        words = self._script_words(action, name, message)
        if words is None:
            return {"type": "result", "code": "unsupported"}
        revision = message.get("revision")
        guard = ScriptGuard(revision if isinstance(revision, str) else None, name)
        return self._command(replace(principal, group_guard=guard), words, "botscript")

    @staticmethod
    def _script_words(action: str, name: str, message: dict) -> list[str] | None:
        """A guard without an edit is tokenized again, so everything here is one checked word."""
        if action == "delete":
            return ["delete", name]
        if action in {"copy", "rename"}:
            new = message.get("new")
            return [action, name, new] if isinstance(new, str) and SCRIPT_NAME.fullmatch(new) else None
        if action == "visibility":
            value = message.get("visibility")
            return ["visibility", name, value] if isinstance(value, str) and value in {"shared", "private"} else None
        if action == "restore":
            index = message.get("index")
            return ["restore", name, str(index)] if type(index) is int and 1 <= index <= 999 else None
        return None

    def _script_save(self, principal: Principal, name: str, message: dict) -> dict:
        source, revision = message.get("source"), message.get("revision")
        if not isinstance(source, str) or (revision is not None and not isinstance(revision, str)):
            return {"type": "result", "code": "invalid_argument"}
        if revision is not None:
            # Someone saved first: show them what is there now, rather than only refuse. The store checks this
            # again under its own lock, so a save racing past here is still refused, just without the source.
            current = self._scripts.detail(name, principal)
            if current["revision"] != revision:
                return {"type": "result", "code": "conflict", "current": current,
                        "messages": [tr(principal.language, "Script changed; reopen the menu")]}
        # The in-game whole-script save: ownership, role, declaration and revision are all checked there.
        guard = ScriptGuard(revision, name if revision is not None else None, edit=True)
        answer = self._command(replace(principal, group_guard=guard), ["save", name, source], "botscript")
        line = next((_LINE.search(text) for text in answer.get("messages", ()) if _LINE.search(text)), None)
        if line:
            answer["line"] = int(line[1])
        answer.pop("data", None)
        if answer["code"] == "ok":
            answer["data"] = self._scripts.detail(name, principal)
        elif answer["code"] == "conflict" and revision is not None:
            # The save that raced past the check above: the page compares against what is there now.
            answer["current"] = self._scripts.detail(name, principal)
        return answer

    def _script_run(self, principal: Principal, name: str, message: dict) -> dict:
        values, requires, revision = message.get("values", {}), message.get("requires"), message.get("revision")
        if (not isinstance(values, dict) or not isinstance(revision, str) or not isinstance(requires, list)
                or not all(isinstance(entry, str) for entry in requires)
                or not all(isinstance(key, str) and type(value) in (str, int, float, bool)
                           for key, value in values.items())):
            return {"type": "result", "code": "invalid_argument"}
        targets = self._run_targets(message.get("targets", {}), values)
        if targets is None:
            return {"type": "result", "code": "invalid_argument"}
        # The run is held to the declaration the form showed (P11), the revision it came from and the targets it chose.
        guard = ScriptGuard(revision, name, values=values, targets=targets, requires=tuple(requires))
        return self._command(replace(principal, group_guard=guard), ["run", name], "botscript")

    @staticmethod
    def _run_targets(targets: object, values: dict) -> dict | None:
        """The targets a form chose, as the in-game form pins them; None when they do not make sense."""
        if not isinstance(targets, dict):
            return None
        pinned = {}
        for parameter, target in targets.items():
            if not isinstance(target, dict) or values.get(parameter) != target.get("value"):
                return None
            value, identity, members = target.get("value"), target.get("identity"), target.get("members")
            if not isinstance(value, str) or not isinstance(identity, str):
                return None
            if members is None:
                pinned[parameter] = ("bot", value, identity)
            elif isinstance(members, list) and all(isinstance(member, str) for member in members):
                pinned[parameter] = ("group", value, identity, tuple(members))
            else:
                return None
        return pinned

    # -- triggers (docs/EVENTS.md E10; docs/WEB_PROTOCOL.md) ---------------------

    def _trigger(self, principal: Principal, action: str, message: dict) -> dict:
        """One trigger operation for this page's principal; the engine checks ownership and visibility."""
        triggers = self._triggers
        if triggers is None:
            return self._unavailable(principal.language, "Triggers are unavailable")
        if action == "list":
            return {"type": "result", "code": "ok", "data": {
                "triggers": [self._trigger_data(trigger, principal) for trigger in triggers.list(principal)],
                "canArm": triggers.max_triggers > 0, "limit": triggers.max_triggers}}
        if action == "create":
            return self._trigger_create(principal, message)
        name = message.get("name")
        if not isinstance(name, str) or not TRIGGER_NAME.fullmatch(name):
            return {"type": "result", "code": "invalid_argument"}
        owner = message.get("owner")
        if owner is not None and (not isinstance(owner, str) or not OWNER_KEY.fullmatch(owner)):
            return {"type": "result", "code": "invalid_argument"}
        try:
            if action == "get":
                trigger = triggers.get(owner, name, principal)
                return {"type": "result", "code": "ok", "data": {
                    "trigger": self._trigger_data(trigger, principal),
                    "requires": self._trigger_requires(trigger, principal)}}
            if action == "update":
                return self._trigger_update(principal, name, owner, message)
            if action in {"enable", "disable"}:
                trigger = getattr(triggers, action)(principal, name, owner)
                self._audit(principal, trigger.name, "armed" if action == "enable" else "disabled")
                return self._changed_answer(trigger, principal)
            if action == "remove":
                trigger = triggers.get(owner, name, principal)
                triggers.remove(principal, name, owner)
                self._audit(principal, trigger.name, "removed")
                return {"type": "result", "code": "ok",
                        "data": {"name": trigger.name, "owner": trigger.owner}, "messages": []}
        except (ValueError, RuntimeError, OSError) as error:
            return self._refused(error, principal)
        return {"type": "result", "code": "unsupported"}

    def _trigger_create(self, principal: Principal, message: dict) -> dict:
        script, kind = message.get("script"), message.get("kind")
        filter_, arguments = message.get("filter", {}), message.get("arguments")
        name, visibility = message.get("name"), message.get("visibility", "private")
        policy = message.get("policy")
        if not isinstance(script, str) or not SCRIPT_NAME.fullmatch(script):
            return {"type": "result", "code": "invalid_argument"}
        if not isinstance(kind, str) or not TRIGGER_KIND.fullmatch(kind):
            return {"type": "result", "code": "invalid_argument"}
        if filter_ is None:
            filter_ = {}
        if not isinstance(filter_, dict) or not self._valid_filter(filter_):
            return {"type": "result", "code": "invalid_argument"}
        if not isinstance(arguments, list) or len(arguments) > MAX_TRIGGER_ARGUMENTS \
                or not all(isinstance(argument, str) and len(argument) <= MAX_TRIGGER_ARGUMENT
                           for argument in arguments):
            return {"type": "result", "code": "invalid_argument"}
        if name is not None and (not isinstance(name, str) or not TRIGGER_NAME.fullmatch(name)):
            return {"type": "result", "code": "invalid_argument"}
        if visibility not in {"private", "shared"}:
            return {"type": "result", "code": "invalid_argument"}
        if policy is not None and not isinstance(policy, dict):
            return {"type": "result", "code": "invalid_argument"}
        try:
            trigger = self._triggers.create(principal, script=script, kind=kind, filter_=filter_,
                                            arguments=arguments, name=name, visibility=visibility, policy=policy)
        except (ValueError, RuntimeError, OSError) as error:
            return self._refused(error, principal)
        self._audit(principal, trigger.name, f"armed for {trigger.kind}")
        answer = self._changed_answer(trigger, principal)
        # A `bot` filter that names no Bot is made all the same (#306 Q-C2); the page shows the first message.
        for bot in self._triggers.unknown_bots(trigger):
            answer["messages"].append(unknown_bot_text(bot, trigger.name, principal.language))
            self._audit(principal, trigger.name, f"no Bot is named {bot}", separator=": ")
        return answer

    def _trigger_update(self, principal: Principal, name: str, owner: str | None, message: dict) -> dict:
        policy, visibility = message.get("policy"), message.get("visibility")
        if policy is None and visibility is None:
            return {"type": "result", "code": "invalid_argument"}
        if policy is not None and not isinstance(policy, dict):
            return {"type": "result", "code": "invalid_argument"}
        if visibility is not None and visibility not in {"private", "shared"}:
            return {"type": "result", "code": "invalid_argument"}
        trigger = None
        try:
            if policy is not None:
                trigger = self._triggers.set_policy(principal, name, policy, owner)
                self._audit(principal, trigger.name, policy_text(trigger.policy), separator=": ")
            if visibility is not None:
                trigger = self._triggers.set_visibility(principal, name, visibility, owner)
                self._audit(principal, trigger.name, f"is now {visibility}")
        except (ValueError, RuntimeError, OSError) as error:
            return self._refused(error, principal)
        return self._changed_answer(trigger, principal)

    def _audit(self, principal: Principal, name: str, what: str, separator: str = " ") -> None:
        """The server log line `/botscript trigger` leaves for the same change, naming who made it."""
        if self._server_log is not None:
            who = principal.name or principal.player_id
            self._server_log("info", f"Trigger {name} of {who}{separator}{what}")

    @staticmethod
    def _changed_answer(trigger, principal: Principal) -> dict:
        return {"type": "result", "code": "ok",
                "data": {"trigger": WebApi._trigger_data(trigger, principal)}, "messages": []}

    @staticmethod
    def _valid_filter(values: dict) -> bool:
        for name, value in values.items():
            if not isinstance(name, str) or not FILTER_FIELD.fullmatch(name):
                return False
            if type(value) is int:
                continue
            if not isinstance(value, str) or len(value) > MAX_FILTER_TEXT:
                return False
        return True

    @staticmethod
    def _trigger_data(trigger, principal: Principal) -> dict:
        return {
            "name": trigger.name,
            "owner": trigger.owner,
            "ownerName": trigger.owner_name,
            "visibility": trigger.visibility,
            "kind": trigger.kind,
            "filter": {name: areas.area_text(value) if isinstance(value, dict) and "within" in value else value
                       for name, value in trigger.filter.items()},
            "script": trigger.script,
            "arguments": list(trigger.arguments),
            "status": trigger.status,
            "reason": trigger.reason,
            "policy": dict(trigger.policy),
            "stats": dict(trigger.stats),
            "approved": {"declaration": list(trigger.approved.get("declaration", ()))},
            "own": trigger.owner == (owner_key(principal) or "console"),
        }

    def _trigger_requires(self, trigger, principal: Principal) -> list[str]:
        """The script's current declaration, for the confirm step before enabling (E7)."""
        declaration = getattr(self._scripts, "declaration", None)
        if declaration is None:
            return []
        try:
            found = declaration(trigger.script, principal)
        except (ValueError, RuntimeError, OSError):
            return []
        requires = found.get("requires") if isinstance(found, dict) else None
        return list(requires) if isinstance(requires, (list, tuple)) else []

    @staticmethod
    def _trigger_topic(topic: object) -> tuple[str, str] | None:
        if not isinstance(topic, str) or len(topic) > MAX_TOPIC or not topic.startswith("trigger:"):
            return None
        owner, slash, name = topic[len("trigger:"):].rpartition("/")
        if not slash or not OWNER_KEY.fullmatch(owner) or not TRIGGER_NAME.fullmatch(name):
            return None
        return owner, name

    def _subscribe_trigger(self, principal: Principal, token: str, conn: str, topic: str,
                           push: Callable[[object], None]) -> dict:
        parsed = self._trigger_topic(topic)
        if parsed is None:
            return {"type": "result", "code": "invalid_argument"}
        if self._triggers is None:
            return self._unavailable(principal.language, "Triggers are unavailable")
        try:
            self._triggers.get(parsed[0], parsed[1], principal)
        except (ValueError, RuntimeError, OSError) as error:
            return self._refused(error, principal)
        return self._subscribe(principal, token, conn, f"trigger:{parsed[0]}/{parsed[1]}", push)

    def _unsubscribe_trigger(self, conn: str, topic: str) -> dict:
        parsed = self._trigger_topic(topic)
        if parsed is None:
            return {"type": "result", "code": "invalid_argument"}
        with self._lock:
            entry = self._subscribers.get(conn)
            if entry is not None:
                entry.topics.discard(f"trigger:{parsed[0]}/{parsed[1]}")
        return {"type": "result", "code": "ok"}

    def trigger_changed(self, trigger, removed: bool = False, before=None) -> None:
        """Push a stored change to the pages subscribed to it, or to the list, that may still see it.

        A removal says so. A trigger that stops being visible to a page (made private) reads as a removal there, but
        only to a page that could see it ``before``: that page already knows the name, and any other hears nothing.
        """
        triggers = self._triggers
        if triggers is None:
            return
        topic = f"trigger:{trigger.owner}/{trigger.name}"
        for entry in self._live(lambda item: topic in item.topics or "triggers" in item.topics):
            principal = self._auth.principal(entry.token, entry.language, active=False)
            if principal is None:
                continue
            if triggers.visible(trigger, principal):
                hidden = False
            elif before is not None and triggers.visible(before, principal):
                hidden = True
            else:
                continue
            data = ({"removed": True, "name": trigger.name, "owner": trigger.owner} if removed or hidden
                    else {"trigger": self._trigger_data(trigger, principal)})
            for wanted in (topic, "triggers"):
                if wanted in entry.topics:
                    entry.push({"type": "event", "topic": wanted, "data": data})

    @staticmethod
    def _unavailable(language: str, template: str) -> dict:
        return {"type": "result", "code": "unavailable", "messages": [tr(language, template)]}

    def _group(self, principal: Principal, action: str, message: dict) -> dict:
        """Group management through /botgroup: the same rules, wording and history as in game."""
        name, bot = message.get("name"), message.get("bot")
        if not isinstance(name, str) or not GROUP_NAME.fullmatch(name):
            return self._invalid(principal, BAD_GROUP_NAME)
        if action in {"create", "delete"}:
            return self._command(principal, [action, f"#{name}"], "botgroup")
        if action == "remove" and bot is None and "index" in message:
            return self._group_remove_gone(principal, name, message["index"])
        if action in {"add", "remove"}:
            if not isinstance(bot, str) or not BOT_NAME.fullmatch(bot):
                return self._invalid(principal, BAD_TARGET)
            return self._command(principal, [action, f"#{name}", bot], "botgroup")
        if action == "result":
            # How each member answered this person's operation on the Group, 1 = the latest. The page reads it
            # for itself, so it stays out of the history, as the status it reads does.
            history = message.get("history", 1)
            if type(history) is not int or not 1 <= history <= HISTORY_SIZE:
                return {"type": "result", "code": "invalid_argument"}
            return self._command(principal, ["result", f"#{name}", str(history)], "botgroup", record=False)
        if action == "visibility":
            # The Group's own visibility. `visibility` as an operation on a Group changes its member Bots instead.
            value = message.get("visibility")
            if not isinstance(value, str) or value not in VISIBILITIES:
                return {"type": "result", "code": "invalid_argument"}
            return self._command(principal, ["visibility", f"#{name}", value], "botgroup")
        return {"type": "result", "code": "unsupported"}

    def _group_remove_gone(self, principal: Principal, name: str, index: object) -> dict:
        """Take out the member at ``index`` (1 = first) whose Bot no longer exists: it has no name to remove it by.

        An index means whatever stands there now, so it is taken for a missing Bot only, and the removal is pinned
        to the members read here: a list that changed under the page is refused, not acted on.
        """
        if type(index) is not int or not 1 <= index <= MAX_MEMBER_INDEX:
            return {"type": "result", "code": "invalid_argument"}
        argv = ["remove", f"#{name}", f"#{name}[{index}]"]
        group = next((group for group in self._commands.visible_groups(principal)
                      if group.name.casefold() == name.casefold()), None)
        if group is None or index > len(group.members):
            return self._command(principal, argv, "botgroup")  # refused in the command's own words
        profiles = self._profiles()
        if profiles is None or group.members[index - 1] in {bot.get("identityId") for bot in profiles}:
            return {"type": "result", "code": "conflict",
                    "messages": [tr(principal.language, "Group changed while the menu was open; reopen the menu")]}
        guard = GroupGuard(group.identity, group.name, members=group.members)
        return self._command(replace(principal, group_guard=guard), argv, "botgroup")

    def _bot(self, principal: Principal, message: dict) -> dict:
        """One Bot's status as fields, for the page to lay out; it reads this itself, so history stays quiet."""
        name = message.get("name")
        if not isinstance(name, str) or not BOT_NAME.fullmatch(name) or name.casefold() in RESERVED_BOT_NAMES:
            return self._invalid(principal, BAD_TARGET)
        try:
            result = self._runner.call([name, "status"], principal, record=False)
        except TimeoutError:
            return {"type": "result", "code": "timeout"}
        answer = {"type": "result", "code": result.code, "messages": [_plain(line) for line in result.messages]}
        if result.code == "ok":
            answer["data"] = result.data
        return answer

    def _query(self, principal, what: object, message: dict) -> dict:
        if what == "bot":
            return self._bot(principal, message)
        readers = {"status": self._status, "bots": self._bots, "groups": self._groups, "runs": self._runs,
                   "log": self._log}
        reader = readers.get(what) if isinstance(what, str) else None
        if reader is None:
            return {"type": "result", "code": "unsupported"}
        return {"type": "result", "code": "ok", "data": reader(principal)}

    def _profiles(self) -> list[dict] | None:
        """Every Bot; None while the runtime is down (it stops with BDS)."""
        try:
            return bot_profiles(self._control)
        except (RuntimeControlError, OSError):
            return None

    def _status(self, principal, profiles: object = ...) -> dict:
        profiles = self._profiles() if profiles is ... else profiles
        return {
            "displayName": self._display_name(),
            "bds": "up" if self._bds_up() else "down",
            "gamertag": principal.name,
            "role": principal.role or "scripter",
            "bots": self._bots(principal, profiles),
            "groups": self._groups(principal, profiles),
            "runs": self._runs(principal),
            "scripts": self._scripts_version(principal),
        }

    def _scripts_version(self, principal) -> str | None:
        """A fingerprint of the scripts this principal sees: an open Scripts tab reloads its list when it moves,
        whoever saved, renamed or deleted a script, here or in game."""
        try:
            listing = self._scripts.listing(principal)
        except Exception:  # noqa: BLE001 - scripting off or refused: the tab asks and shows why itself
            return None
        return hashlib.sha256(json.dumps(listing, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    def _bots(self, principal, profiles: object = ...) -> list[dict] | None:
        """Every Bot, as `/bot list` gives them, unknown while the runtime is down.

        Someone else's private Bot is listed and not ``controllable``: an operation on it is refused, as in game.
        """
        profiles = self._profiles() if profiles is ... else profiles
        if profiles is None:
            return None
        ownership = self._commands.ownership
        return [{"name": bot["name"], "state": bot["connectionState"],
                 **self._owned(ownership, "bots", bot.get("identityId"), principal),
                 "controllable": ownership is None or ownership.visible_to("bots", bot["identityId"], principal)}
                for bot in profiles]

    def _groups(self, principal, profiles: object = ...) -> list[dict]:
        profiles = self._profiles() if profiles is ... else profiles
        names = {bot.get("identityId"): bot["name"] for bot in profiles or ()}
        ownership = self._commands.ownership
        # A member that is gone keeps its place: in-game indexes count it too.
        return [{"name": group.name, "members": [names.get(member) for member in group.members],
                 **self._owned(ownership, "groups", group.identity, principal)}
                for group in self._commands.visible_groups(principal)]

    @staticmethod
    def _owned(ownership, kind: str, identity, principal) -> dict:
        """``owner`` (the display name, never the owner key), ``visibility`` and ``own`` of a Bot or Group."""
        if ownership is None:
            return {"owner": None, "visibility": "shared", "own": False}
        return ownership.shown(kind, identity, principal)

    def _runs(self, principal) -> list[dict]:
        return [{"id": run.identity, "name": run.name} for run in self._scripts.active(principal)]

    def _log(self, principal) -> list[dict]:
        with self._lock:
            events = list(self._logs.get(principal.xuid, ()))
        return [entry if isinstance(entry, dict) else self._entry(moment, entry, principal.language)
                for moment, entry in events]

    @staticmethod
    def _entry(moment: float, event: Event, language: str) -> dict:
        # A line chat holds back (its rate limit, `chat-logs = false`) still belongs in this player's own log.
        lines = render(event, "chat", language) or render(event, "log")
        return {"time": moment, "kind": event.kind, "level": event.level, "run": event.data.get("run"),
                "script": event.data.get("name"), "lines": [_plain(line) for line in lines]}

    def _subscribe(self, principal, token: str, conn: str, topic: str, push: Callable[[object], None]) -> dict:
        with self._lock:
            entry = self._subscribers.get(conn)
            topics = entry.topics if entry is not None else set()
            topics.add(topic)
            self._subscribers[conn] = _Subscriber(principal.xuid, topics, push, principal.language, token)
        return {"type": "result", "code": "ok"}

    def _live(self, wanted: Callable[[_Subscriber], bool]) -> list[_Subscriber]:
        """Who to push to. A page may send nothing for days, so its session is checked here too (P5)."""
        with self._lock:
            targets = {conn: entry for conn, entry in self._subscribers.items() if wanted(entry)}
        live = []
        for conn, entry in targets.items():
            if self._auth.principal(entry.token, active=False) is not None:
                live.append(entry)
            else:
                self.connection_closed(conn)
        return live

    def connection_closed(self, conn: str) -> None:
        with self._lock:
            self._subscribers.pop(conn, None)

    # -- what happened -----------------------------------------------------------

    def record(self, event: Event) -> None:
        """An Event for a player: kept for their log and pushed to their open pages. The console has no page."""
        xuid = getattr(event.to, "xuid", None)
        if not xuid:
            return
        moment = self._clock()
        with self._lock:
            self._logs.setdefault(xuid, deque(maxlen=LOG_LINES)).append((moment, event))
        for entry in self._live(lambda entry: entry.xuid == xuid and "log" in entry.topics):
            entry.push({"type": "event", "topic": "log", "data": self._entry(moment, event, entry.language)})

    def record_result(self, source, arguments: list[str], root: str, result) -> None:
        """What one of this player's commands answered, from chat or the web, for their history."""
        xuid = getattr(source, "xuid", None)
        lines = [_plain(line) for line in result.messages]
        scripted = root == "botscript"
        if not xuid or not lines or (scripted and (arguments[:1] or [""])[0].lower() not in SCRIPT_HISTORY):
            return
        # Past a script's name come its whole source or the values it is run with, which may be anything.
        words = arguments[:2] if scripted else arguments
        moment = self._clock()
        entry = {"time": moment, "kind": "command", "level": "info" if result.code == "ok" else "warning",
                 "command": f"/{root} {' '.join(words)}"[:200], "code": result.code, "lines": lines}
        with self._lock:
            self._logs.setdefault(xuid, deque(maxlen=LOG_LINES)).append((moment, entry))
        for target in self._live(lambda item: item.xuid == xuid and "log" in item.topics):
            target.push({"type": "event", "topic": "log", "data": entry})

    def notify_account(self, xuid: str, kind: str) -> None:
        """A security notice for this account's open pages, such as a passkey just added (P4)."""
        for entry in self._live(lambda entry: entry.xuid == xuid):
            entry.push({"type": "event", "topic": "account", "data": {"kind": kind}})

    def status_changed(self) -> None:
        self.poll()

    def poll(self) -> None:
        """Tell each open page what changed, wherever the change came from: another page, chat or the runtime."""
        targets = self._live(lambda entry: "status" in entry.topics)
        if not targets:
            return
        profiles = self._profiles()
        for entry in targets:
            principal = self._auth.principal(entry.token, entry.language, active=False)
            if principal is None:
                continue
            status = self._status(principal, profiles)
            text = json.dumps(status, sort_keys=True)
            if text != entry.last:
                entry.last = text
                entry.push({"type": "event", "topic": "status", "data": status})

    def start(self) -> None:
        self._poller = threading.Thread(target=self._poll_loop, name="endbotd-web-status", daemon=True)
        self._poller.start()

    def stop(self) -> None:
        self._stopped.set()

    def _poll_loop(self) -> None:
        while not self._stopped.wait(POLL_SECONDS):
            try:
                self.poll()
            except Exception:  # noqa: BLE001, S110 - an update missed now is sent at the next pass
                pass
