"""The ``schedule`` event kind: endbotd raises it on the wall clock (BOT-022 step 6c, EVENTS.md E4, E9).

A watch or trigger names ``every`` (an integer and ``s``, ``m`` or ``h``, from 10s to 24h,
counted from the moment the subscription was made) or ``at`` (``HH:MM`` in endbotd's local
time, fired once a day), or both. A subscription that replaces another (a trigger armed again
while armed: a policy change, or ``enable``) continues that one's due moments instead of
counting again. Each subscription therefore has its own due moments, while
its occurrence carries the fired local time in ``at`` rather than any filter value. The hub's
normal matcher compares an occurrence field with the filter and so cannot select the due
subscription.

Design: :class:`ScheduleTimer` keeps one schedule per live ``schedule`` subscription and, when
one is due, calls ``OccurrenceHub.deliver_to`` to deliver one occurrence to that subscription
only. That private delivery path bypasses filter matching for this kind alone;
``raise_occurrence`` and every other kind are unchanged. The alternative -- one occurrence per
due subscription with a private field the shared matcher compares -- would put a schedule-only
rule in the common matcher and expose the field to subscribers, so this is the simpler design.

The timer runs on its own daemon thread, started and stopped by ``EndbotService``. It keeps no
schedule bookkeeping while no ``schedule`` subscription exists. It checks due schedules every
``tick_seconds``; a late pass fires one occurrence per due schedule and skips the slots it
missed instead of bursting. Schedule occurrences do not depend on the plugin link: they are
raised with BDS stopped, where the trigger engine skips and counts starts (S3) while watches
still receive them.

Restarts (#306 Q-C3): the trigger engine keeps each armed trigger's next ``every`` moment in
``state/trigger-schedules.json`` (:class:`DueFile`) and hands it back as :class:`Resumed` when it arms the
trigger again after a restart, so a restart no longer starts the countdown again. The first firing after a
restart waits for the plugin link, because a start without it would only be counted as skipped (S3): an
interval that came due while endbotd was down fires once, at the moment it fires, and the countdown goes on
from there. The wait ends with the first link after the restart: a later stop of BDS is skipped and counted. Due moments are seconds since the epoch on the wall clock, as before: when the clock is set
forward a schedule fires once and keeps its rhythm; a due moment further away than one interval means the
clock went back, and the countdown starts again from the present.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from endbot_core.watches import parse_duration, parse_time

KIND = "schedule"
# How often a running timer checks its due schedules and how often an idle one looks for interest.
TICK_SECONDS = 0.25
IDLE_SECONDS = 0.25
# The file beside triggers.json that keeps each armed trigger's next `every` moment across a restart.
STATE_FILE = "trigger-schedules.json"
STATE_SCHEMA_VERSION = 1
# A due moment this much further away than one interval can only come from a clock that went back.
CLOCK_SLACK_SECONDS = 1.0


@dataclass
class _Schedule:
    """One subscription's due moments; ``every`` and ``at`` may both be set.

    Kept in ``Subscription.carried`` too, so the subscription that replaces this one shares the same object: while
    both are live, the one fired first moves the due moment for both and the changeover fires nothing twice.
    """

    every: int | None = None
    next_every: float | None = None
    at: tuple[int, int] | None = None
    next_at: datetime | None = None
    # Set from a restart until a start is possible (the plugin is linked) or, when an interval comes due before
    # that, until that firing: it waits for this to answer true.
    ready: Callable[[], bool] | None = None
    # That firing came due while endbotd was down or while it waited: it carries the moment it fires, and the
    # countdown goes on from there.
    late: bool = False


@dataclass(frozen=True)
class Resumed:
    """A trigger's ``every`` schedule from before a restart, given to ``OccurrenceHub.subscribe`` as ``carried``.

    ``next_every`` is the stored due moment and ``every`` the interval it was stored for; the timer takes it
    only for a filter with that interval. ``ready`` says whether a start is possible (the plugin is linked).
    """

    every: int
    next_every: float
    ready: Callable[[], bool]


def due_every(subscription) -> tuple[int, float] | None:
    """The interval and next ``every`` moment the timer keeps for ``subscription``, or None when it has none."""
    carried = subscription.carried
    if not isinstance(carried, (_Schedule, Resumed)) or carried.every is None or carried.next_every is None:
        return None
    return carried.every, carried.next_every


class DueFile:
    """``state/trigger-schedules.json``: the next ``every`` moment of each armed ``schedule`` trigger.

    It is state the engine can lose without harm: a missing, unreadable or malformed file, or one entry that
    does not fit, only means that countdown starts again, as it did before the file existed. It never stops
    triggers from loading, and an endbotd without it never reads it. ``triggers.json`` is unchanged.
    """

    def __init__(self, path: Path, log: Callable[[str, str], None] | None = None) -> None:
        self.path = Path(path)
        self._log = log or (lambda level, message: None)

    def load(self) -> dict[tuple[str, str], tuple[int, float]]:
        """``(owner, name) -> (every, next)`` for every entry that can be used; never raises."""
        try:
            if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
                raise ValueError("not a regular file")  # noqa: TRY301 - one place reports every bad file
            if not self.path.exists():
                return {}
            document = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(document, dict) or document.get("schemaVersion") != STATE_SCHEMA_VERSION:
                raise ValueError("unsupported schemaVersion")  # noqa: TRY301
            rows = document.get("schedules")
            if not isinstance(rows, list):
                raise ValueError("no schedules list")  # noqa: TRY004, TRY301 - persisted JSON, reported below
        except (OSError, ValueError, RecursionError) as error:
            self._log("warning", f"{self.path.name} could not be read ({type(error).__name__}: {error}); "
                                 "schedule countdowns start again")
            return {}
        found = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            owner, name, every, due = row.get("owner"), row.get("name"), row.get("every"), row.get("next")
            if (isinstance(owner, str) and isinstance(name, str) and type(every) is int and every > 0
                    and type(due) in (int, float) and math.isfinite(due)):
                found[(owner, name)] = (every, float(due))
        return found

    def save(self, due: dict[tuple[str, str], tuple[int, float]]) -> None:
        """Write the whole file atomically, as the stores are written."""
        if self.path.is_symlink():
            raise ValueError("Trigger schedules must not be a symlink")
        document = {
            "schemaVersion": STATE_SCHEMA_VERSION,
            "schedules": [{"owner": owner, "name": name, "every": due[owner, name][0], "next": due[owner, name][1]}
                          for owner, name in sorted(due)],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".trigger-schedules-", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(document, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)


def next_time(now: datetime, hour: int, minute: int) -> datetime:
    """The first local ``hour:minute`` strictly after ``now`` (seconds and below dropped)."""
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(days=1)


def _iso(seconds: float) -> str:
    """A due moment as ISO 8601 local time with seconds precision."""
    return datetime.fromtimestamp(seconds).isoformat(timespec="seconds")


class ScheduleTimer:
    """Raises ``schedule`` occurrences for the subscriptions that are due."""

    def __init__(self, hub, *, clock: Callable[[], float] = time.time,
                 tick_seconds: float = TICK_SECONDS, idle_seconds: float = IDLE_SECONDS,
                 log: Callable[[str, str], None] | None = None) -> None:
        self._hub = hub
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._idle_seconds = idle_seconds
        self._log = log or (lambda level, message: None)
        # Subscription -> its schedule. Subscription has identity equality and hashing.
        self._schedules: dict[object, _Schedule] = {}
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def scheduled(self) -> int:
        """How many subscriptions the timer is following."""
        return len(self._schedules)

    def start(self) -> ScheduleTimer:
        self._thread = threading.Thread(target=self._loop, name="endbotd-schedule", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._closed.set()
        if self._thread is not None:
            self._thread.join(5)
        self._schedules.clear()

    def _loop(self) -> None:
        while not self._closed.is_set():
            try:
                self.poll()
            except Exception as error:  # noqa: BLE001 - one bad schedule must not stop the timer
                self._log("warning", f"schedule timer: {type(error).__name__}: {error}")
            wait = self._tick_seconds if self._schedules else self._idle_seconds
            if self._closed.wait(wait):
                return

    def poll(self) -> int:
        """One pass: adopt new subscriptions, fire the due schedules, forget gone subscriptions.

        Returns how many occurrences were delivered. Tests drive this directly with an injected
        clock, so no real sleeping is needed.
        """
        if not self._hub.has_interest(KIND):
            self._schedules.clear()
            return 0
        subscriptions = self._hub.subscriptions(KIND)
        live = set(subscriptions)
        for subscription in list(self._schedules):
            if subscription not in live:
                del self._schedules[subscription]
        now = self._clock()
        delivered = 0
        for subscription in subscriptions:
            schedule = self._schedules.get(subscription)
            if schedule is None:
                schedule = self._adopt(subscription, now)
                if schedule is None:
                    continue
                self._schedules[subscription] = schedule
            delivered += self._fire(subscription, schedule, now)
        return delivered

    def _adopt(self, subscription, now: float) -> _Schedule | None:
        filter_ = subscription.filter
        every = at = None
        if "every" in filter_:
            try:
                every = parse_duration(filter_["every"])
            except ValueError:
                self._log("warning", f"schedule watcher has an invalid every filter: "
                                     f"{str(filter_['every'])[:64]!r}")
        if "at" in filter_:
            try:
                at = parse_time(filter_["at"])
            except ValueError:
                self._log("warning", f"schedule watcher has an invalid at filter: "
                                     f"{str(filter_['at'])[:64]!r}")
        if every is None and at is None:
            return None
        carried = subscription.carried
        if isinstance(carried, _Schedule) and (carried.every, carried.at) == (every, at):
            # It replaces a subscription with the same schedule (#306 C3): `trigger set` must not push the next
            # `every` back by a whole interval each time.
            return carried
        schedule = _Schedule(every=every, at=at)
        if every is not None:
            schedule.next_every = now + every
            if (isinstance(carried, Resumed) and carried.every == every
                    and carried.next_every <= now + every + CLOCK_SLACK_SECONDS):
                # The countdown from before the restart (#306 Q-C3). A due moment further away than one interval
                # is not taken: the clock went back, so this one counts again from now.
                schedule.next_every = carried.next_every
                schedule.ready = carried.ready
                schedule.late = carried.next_every <= now
        if at is not None:
            schedule.next_at = next_time(datetime.fromtimestamp(now), *at)
        subscription.carried = schedule
        return schedule

    def _fire(self, subscription, schedule: _Schedule, now: float) -> int:
        delivered = 0
        if schedule.ready is not None and not schedule.late and schedule.ready():
            # The plugin is linked and nothing came due without it: the restart is over for this schedule. If BDS
            # stops later, the next firing is skipped and counted like any other (S3), not kept for the relink.
            schedule.ready = None
        if schedule.next_every is not None and schedule.next_every - now > schedule.every + CLOCK_SLACK_SECONDS:
            # The wall clock went back: waiting for it to pass the old moment could take as long as the jump.
            schedule.next_every = now + schedule.every
        if schedule.next_every is not None and now >= schedule.next_every:
            if schedule.ready is not None and not schedule.ready():
                # The first firing after a restart waits for the plugin link: without it the trigger would only
                # count a skipped start (S3). The due moment stays as it is, so the state file keeps it overdue.
                schedule.late = True
            elif schedule.late:
                # It came due while endbotd was down or waiting: once, however many intervals passed, at the
                # moment it fires, and the countdown goes on from this firing.
                schedule.ready, schedule.late = None, False
                delivered += self._hub.deliver_to(subscription, {"kind": KIND, "at": _iso(now)})
                schedule.next_every = now + schedule.every
            else:
                schedule.ready = None
                delivered += self._hub.deliver_to(subscription, {"kind": KIND, "at": _iso(schedule.next_every)})
                # Skip slots a late pass missed rather than starting a burst of runs.
                while schedule.next_every <= now:
                    schedule.next_every += schedule.every
        if schedule.next_at is not None and now >= schedule.next_at.timestamp():
            delivered += self._hub.deliver_to(subscription,
                                              {"kind": KIND, "at": schedule.next_at.isoformat(timespec="seconds")})
            while schedule.next_at.timestamp() <= now:
                schedule.next_at += timedelta(days=1)
        return delivered
