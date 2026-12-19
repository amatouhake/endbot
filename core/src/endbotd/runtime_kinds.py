"""Runtime- and endbotd-sourced event kinds (BOT-022 step 6b, EVENTS.md E4, E9).

The runtime has no push channel, so endbotd adapts its Bot profiles by polling
``bot_profiles`` once a second while a watch or trigger wants ``bot.online`` or
``bot.offline`` (E4 allows this adapter). The first poll after interest appears
is the baseline: no occurrence. After that, a Bot that becomes ``online`` raises
``bot.online``; a Bot that was ``online`` and is no longer (including a removed
profile) raises ``bot.offline``, with the new state (or ``removed``) as reason.

``job.finished`` covers every job a Bot keeps doing after its command returns:
``move``, ``jump``, ``attack``, ``use``, ``interact``, ``tp``, ``goto`` and ``mining``.
A mining job reports its own end as a ``job.ended`` Event, which becomes the
occurrence. The others end inside the runtime, which also has no push channel,
so the command service tells this monitor about each start (``started``) and
the monitor reads the Bot's status while a watch or trigger wants the kind,
until the job is no longer the one running. A job a command stopped or
replaced raises nothing, as a mining job never has; a job endbotd itself
ended (``finished``) is reported with endbotd's reason.

``server.started`` is raised by ``OccurrenceHub.link_changed`` from the
plugin's boot id and needs no poll. None of these kinds reaches the plugin:
all four are sourced by endbotd (``bot.*`` and ``job.finished`` here,
``server.started`` in the hub), never by the plugin.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from collections.abc import Callable

from endbot_core.control import RuntimeControlError, bot_profiles
from endbot_core.events import Event, reason_text

POLL_SECONDS = 1.0
# How often an idle monitor looks for a new subscription, so interest starts the poll promptly.
IDLE_SECONDS = 0.25
RUNTIME_KINDS = ("bot.online", "bot.offline")
JOB_EVENT = "job.ended"
JOB_KIND = "job.finished"
# Ends a command asked for (``mining started``: a destroy command stopped the job). They raise nothing: the next
# command is already the controller's answer to them, and a trigger whose script starts the job again would
# otherwise start itself.
COMMANDED_ENDS = frozenset({"stopped", "replaced", "mining started", "container opened"})
# job.ended names the operation; both mining operations are one mining job to a script.
JOB_KINDS = {"destroy": "mining", "destroy continuous": "mining"}
# Reasons only endbotd's navigation orchestrator knows and only after the runtime accepted that finish.
DETAILED_GOTO_REASONS = frozenset({
    "arrived", "no_path", "node_limit", "too_far", "read timeout", "stuck", "target moved", "target lost",
})


class RuntimeKinds:
    """Polls Bot profiles while wanted and turns command Events into occurrences."""

    def __init__(self, hub, control, *, poll_seconds: float = POLL_SECONDS,
                 idle_seconds: float = IDLE_SECONDS,
                 log: Callable[[str, str], None] | None = None) -> None:
        self._hub = hub
        self._control = control
        self._poll_seconds = poll_seconds
        self._idle_seconds = idle_seconds
        self._log = log or (lambda level, message: None)
        self._lock = threading.Lock()
        # identityId -> (name, connectionState) from the last successful poll; None until a baseline exists.
        self._profiles: dict[str, tuple[str, str]] | None = None
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._sampled: float | None = None
        self._failure: str | None = None
        # (identityId, job kind) -> (Bot name, job id, when it was last known to be running). One job per Bot and
        # kind: a newer one replaces it in the runtime too.
        self._jobs: dict[tuple[str, str], tuple[str, int, float]] = {}
        # (identityId, job kind, job id) -> endbotd's detailed finish reason. Runtime status remains the
        # end witness; this only annotates reasons its smaller finish vocabulary cannot represent.
        self._outcomes = OrderedDict()

    def start(self) -> RuntimeKinds:
        self._thread = threading.Thread(target=self._loop, name="endbotd-runtime-kinds", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closed.set()
        if self._thread is not None:
            self._thread.join(5)

    def _loop(self) -> None:
        due = 0.0
        while not self._closed.is_set():
            wait = self._idle_seconds
            if self._hub.has_interest(*RUNTIME_KINDS):
                if time.monotonic() >= due:
                    self.poll()
                    due = time.monotonic() + self._poll_seconds
                wait = max(0.0, due - time.monotonic())
            else:
                # No one is watching: the next poll after interest returns is a fresh baseline.
                with self._lock:
                    self._profiles = None
                due = 0.0
            if self.sample_jobs():
                # A job's end is looked for more often than a Bot's presence: a script may be waiting on it.
                wait = min(wait, self._idle_seconds)
            if self._closed.wait(wait):
                return

    def poll(self) -> bool:
        """One profile poll; False when no watch or trigger wants the runtime kinds."""
        if not self._hub.has_interest(*RUNTIME_KINDS):
            return False
        sampled = time.perf_counter()  # the same clock as Subscription.created
        try:
            current = self._snapshot(bot_profiles(self._control))
        except Exception as error:  # noqa: BLE001 - a runtime hiccup must not stop the monitor
            failure = f"{type(error).__name__}: {error}"
            if failure != self._failure:
                self._log("warning", f"Bot presence poll failed: {failure}")
                if self._failure is None:
                    # Changes during the outage are not reconstructed (S4): watches and triggers learn of the gap.
                    self._hub.gap("runtime", "source restarted")
                self._failure = failure
            with self._lock:
                # The next successful poll is a baseline, not a burst of offline reports for a runtime restart.
                self._profiles = None
            return True
        self._failure = None
        with self._lock:
            previous, self._profiles = self._profiles, current
            since, self._sampled = self._sampled, sampled
        if previous is not None:
            self._transitions(previous, current, since)
        return True

    @staticmethod
    def _snapshot(profiles) -> dict[str, tuple[str, str]]:
        current = {}
        for profile in profiles if isinstance(profiles, list) else ():
            if not isinstance(profile, dict):
                continue
            name, state = profile.get("name"), profile.get("connectionState")
            if not isinstance(name, str) or not name or not isinstance(state, str):
                continue
            key = profile.get("identityId")
            key = key if isinstance(key, str) and key else name
            current[key] = (name, state)
        return current

    def _transitions(self, previous: dict[str, tuple[str, str]], current: dict[str, tuple[str, str]],
                     since: float | None) -> None:
        """Raise each change between two samples; a watch or trigger made after the earlier sample is skipped,
        since the change may predate it."""
        def raise_(item):
            if since is not None:
                item["_since"] = since
            self._hub.raise_occurrence("runtime", item)

        for key, (name, state) in current.items():
            before = previous.get(key)
            if state == "online" and (before is None or before[1] != "online"):
                raise_({"kind": "bot.online", "bot": name})
        for key, (name, state) in previous.items():
            if state != "online":
                continue
            now = current.get(key)
            if now is None:
                raise_({"kind": "bot.offline", "bot": name, "reason": "removed"})
            elif now[1] != "online":
                raise_({"kind": "bot.offline", "bot": now[0], "reason": now[1]})

    def wanted(self) -> bool:
        """Whether a watch or trigger wants job.finished; nothing reads a Bot's status for it otherwise."""
        return self._hub.has_interest(JOB_KIND)

    def started(self, name: str, identity: str, kind: str, job: int) -> None:
        """The command service started ``job`` on a Bot. It is recorded even while no one watches, so a watch
        made while it runs still learns of its end."""
        if isinstance(identity, str) and identity and type(job) is int:
            with self._lock:
                self._jobs[(identity, kind)] = (name, job, time.perf_counter())
                # Runtime job numbering can restart with the runtime process; a new job must never inherit
                # the detailed outcome of an old job that happened to reuse its id.
                self._outcomes.pop((identity, kind, job), None)

    def superseding(self, name: str, kind: str, status) -> None:
        """Before a command that takes the channel of a recorded job: read how that job stands, so one that has
        already ended by itself is reported and not mistaken for one the command replaced. ``status`` is called
        only when it is needed."""
        if not self.wanted():
            return
        with self._lock:
            known = any(key[1] == kind and entry[0].casefold() == name.casefold()
                        for key, entry in self._jobs.items())
        if not known:
            return
        sampled = time.perf_counter()
        try:
            self.settle(status(), sampled)
        except (RuntimeError, ValueError):
            pass  # The command that follows reports what is wrong with the Bot.

    def finished(self, identity: str, kind: str, job: int, reason: str) -> None:
        """endbotd ended this job itself. Stops are recorded before their runtime request so they are not
        taken for a command's; navigation finishes are recorded after the runtime accepts them. A job that
        is no longer the recorded one raises no duplicate occurrence, though its runtime-confirmed detail
        can still be kept for a later wait."""
        with self._lock:
            if kind == "goto" and reason in DETAILED_GOTO_REASONS:
                # The caller records this only after the runtime accepted that exact finish. The monitor may
                # already have observed the same runtime end and removed the active-job entry in a race, but
                # the detail is still needed by a later job:wait.
                key = (identity, kind, job)
                self._outcomes[key] = reason
                self._outcomes.move_to_end(key)
                while len(self._outcomes) > 1024:
                    self._outcomes.popitem(last=False)
            entry = self._jobs.get((identity, kind))
            if entry is None or entry[1] != job:
                return
            del self._jobs[(identity, kind)]
        self._raise(entry[0], kind, reason, entry[2])

    def outcome(self, identity: str, kind: str, job: int) -> str | None:
        """endbotd's detailed finish reason for one runtime-confirmed ended job, when it has one."""
        with self._lock:
            return self._outcomes.get((identity, kind, job))

    def finish(self, name: str, kind: str, reason: str) -> None:
        """A job that is not sampled here (mining) ended in a way its job.ended Event does not report."""
        self._raise(name, kind, reason, None)

    def sample_jobs(self) -> bool:
        """Read the status of every Bot with a recorded job; False when nothing wants the kind or none is
        recorded."""
        if not self.wanted():
            return False
        with self._lock:
            bots = {identity: entry[0] for (identity, _), entry in self._jobs.items()}
        for identity, name in bots.items():
            sampled = time.perf_counter()
            try:
                status = self._control.request("status", name=name)
            except RuntimeControlError as error:
                if error.code == "not_found":
                    self._forget(identity)  # Forgotten or renamed: bot.offline tells of a removed Bot.
                continue
            except Exception:  # noqa: BLE001, S112 - the next sample asks again; the jobs stay recorded
                continue
            if not isinstance(status, dict) or status.get("identityId") != identity:
                self._forget(identity)
                continue
            self.settle(status, sampled)
        return bool(bots)

    def settle(self, status: dict, sampled: float) -> None:
        """Report the recorded jobs of one Bot that its status, read at ``sampled``, no longer shows running."""
        identity = status.get("identityId")
        ended = []
        with self._lock:
            for key in [key for key in self._jobs if key[0] == identity]:
                name, job, seen = self._jobs[key]
                if seen > sampled:
                    continue  # Started after this status was read: the status cannot show it yet.
                reason = self._outcome(status, key[1], job)
                if reason is None:
                    self._jobs[key] = (status.get("name") or name, job, sampled)
                else:
                    del self._jobs[key]
                    ended.append((status.get("name") or name, key[1], reason, seen))
        for name, kind, reason, seen in ended:
            self._raise(name, kind, reason, seen)

    @staticmethod
    def _outcome(status: dict, kind: str, job: int) -> str | None:
        """Why ``job`` ended, or None while it runs. The same reading as a script's ``job:wait``."""
        inputs = status.get("inputs") if isinstance(status.get("inputs"), dict) else {}
        online = status.get("connectionState") == "online"
        if kind == "tp":
            arrived = inputs.get("teleports")
            if type(arrived) is int and arrived >= job:
                return "arrived"
            return None if online else "disconnected"
        running = (inputs.get("movementJob") if kind == "move"
                   else (inputs.get("navigation") or {}).get("job") if kind == "goto"
                   else ((inputs.get("actions") or {}).get(kind) or {}).get("job"))
        if running == job:
            return None
        end = (inputs.get("ended") or {}).get(kind) or {}
        if end.get("job") == job and isinstance(end.get("reason"), str):
            return end["reason"]
        # The runtime keeps one end per kind, and none across its own restart.
        return "ended" if online else "disconnected"

    def _forget(self, identity: str) -> None:
        with self._lock:
            for key in [key for key in self._jobs if key[0] == identity]:
                del self._jobs[key]

    def _raise(self, name: str, kind: str, reason: str, since: float | None) -> None:
        # ``stopped`` and ``replaced`` are commanded ends for every job. For goto, the interaction-matrix causes
        # are real terminal outcomes (and the starter is not necessarily the controller who mined or opened the
        # container); older primitive-input policy still treats them as effects of the command that caused them.
        if reason in {"stopped", "replaced"} or (kind != "goto" and reason in COMMANDED_ENDS):
            return
        item = {"kind": JOB_KIND, "bot": name, "job": kind, "reason": reason}
        if since is not None:
            # The job was running then. A watch made later may have been made after it ended, so it is skipped.
            item["_since"] = since
        self._hub.raise_occurrence("endbotd", item)

    def on_event(self, event: Event) -> None:
        """The service's Event hook: one job.ended Event of a mining job becomes one job.finished occurrence."""
        if event.kind != JOB_EVENT:
            return
        data = event.data if isinstance(event.data, dict) else {}
        if data.get("occurrence") is False:
            return  # A notice for chat and the log; the job's own record above raises its occurrence.
        bot, job = data.get("bot"), data.get("job")
        if not isinstance(bot, str) or not bot or not isinstance(job, str) or not job:
            return
        reason = data.get("reason")
        self._hub.raise_occurrence("endbotd", {
            "kind": "job.finished", "bot": bot, "job": JOB_KINDS.get(job, job),
            "reason": "ended" if reason is None else reason_text(reason),
        })
