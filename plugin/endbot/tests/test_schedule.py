"""The ``schedule`` event kind (BOT-022 step 6c, EVENTS.md E4, E9, S3).

Filters are validated through the registry; the timer is driven directly with an injected clock,
so no test sleeps. Delivery goes through a real OccurrenceHub into a WatchBuffer.
"""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from endbot_core.i18n import LocalizedError
from endbot_core.operations import EVENTS
from endbot_core.watches import WatchBuffer, parse_duration, parse_time, validate_filter
from endbotd.occurrences import OccurrenceHub
from endbotd.schedule import KIND, DueFile, Resumed, ScheduleTimer, due_every, next_time


def local(year, month, day, hour, minute, second=0):
    """An epoch timestamp for a local wall-clock time."""
    return datetime(year, month, day, hour, minute, second).timestamp()


class Clock:
    """An injected wall clock; only a test advances it."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FilterTests(unittest.TestCase):
    def test_durations_are_an_integer_and_a_unit_from_ten_seconds_to_a_day(self):
        for value, seconds in (("10s", 10), ("30s", 30), ("90s", 90), ("1m", 60), ("90m", 5400),
                               ("2h", 7200), ("24h", 86400), ("1440m", 86400)):
            with self.subTest(value=value):
                self.assertEqual(parse_duration(value), seconds)
                self.assertEqual(validate_filter("schedule", {"every": value}, ()),
                                 ("schedule", {"every": value}))

    def test_anything_else_than_a_duration_in_range_is_refused_with_the_field_and_form(self):
        for value in ("9s", "86401s", "25h", "0s", "1.5s", "1d", "1M", "10", " 10s", "10s ", "-10s", "", None, 10):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_duration(value)
                with self.assertRaises(LocalizedError) as raised:
                    validate_filter("schedule", {"every": value}, ())
                message = str(raised.exception)
                self.assertIn("every", message)
                self.assertIn("10s to 24h", message)

    def test_times_are_hh_mm_in_local_time(self):
        for value, hour_minute in (("00:00", (0, 0)), ("08:05", (8, 5)), ("12:34", (12, 34)),
                                   ("23:59", (23, 59))):
            with self.subTest(value=value):
                self.assertEqual(parse_time(value), hour_minute)
                self.assertEqual(validate_filter("schedule", {"at": value}, ()),
                                 ("schedule", {"at": value}))

    def test_anything_else_than_hh_mm_is_refused_with_the_field_and_form(self):
        for value in ("24:00", "12:60", "9:00", "12:3", "12:00:00", "1230", " 12:00", "", None, 1200):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_time(value)
                with self.assertRaises(LocalizedError) as raised:
                    validate_filter("schedule", {"at": value}, ())
                message = str(raised.exception)
                self.assertIn("at", message)
                self.assertIn("HH:MM", message)

    def test_a_schedule_needs_every_or_at_and_knows_no_other_filter(self):
        with self.assertRaisesRegex(LocalizedError, "needs a filter: every or at"):
            validate_filter("schedule", {}, ())
        self.assertEqual(validate_filter("schedule", {"every": "1m", "at": "09:00"}, ()),
                         ("schedule", {"every": "1m", "at": "09:00"}))
        with self.assertRaisesRegex(LocalizedError, "has no filter phase"):
            validate_filter("schedule", {"phase": "night"}, ())

    def test_a_world_time_phase_is_one_of_the_four_phases(self):
        for phase in ("day", "sunset", "night", "sunrise"):
            with self.subTest(phase=phase):
                self.assertEqual(validate_filter("world.time", {"phase": phase}, ()),
                                 ("world.time", {"phase": phase}))
        self.assertEqual(validate_filter("world.time", {}, ()), ("world.time", {}))
        with self.assertRaisesRegex(LocalizedError, "phase must be one of day, sunset, night, sunrise"):
            validate_filter("world.time", {"phase": "dusk"}, ())

    def test_the_next_time_is_strictly_after_now(self):
        now = datetime(2026, 11, 9, 8, 0, 0)
        self.assertEqual(next_time(now, 9, 0), datetime(2026, 11, 9, 9, 0))
        self.assertEqual(next_time(now, 8, 0), datetime(2026, 11, 10, 8, 0))
        self.assertEqual(next_time(datetime(2026, 11, 9, 8, 59, 59), 9, 0), datetime(2026, 11, 9, 9, 0))


class TimerTests(unittest.TestCase):
    def setUp(self):
        self.interests = []
        self.hub = OccurrenceHub(EVENTS, self.interests.append)
        self.clock = Clock(local(2026, 11, 9, 8, 0, 0))
        self.timer = ScheduleTimer(self.hub, clock=self.clock, log=lambda level, message: None)

    def watch(self, filter_):
        buffer = WatchBuffer(KIND)
        subscription = self.hub.subscribe(KIND, filter_, buffer.on_item, buffer.on_gap)
        self.addCleanup(self.hub.unsubscribe, subscription)
        return buffer

    def item(self, buffer):
        result = buffer.wait(0, lambda: None)
        self.assertTrue(result["ok"], result)
        return result["data"]

    def empty(self, buffer):
        self.assertEqual(buffer.wait(0, lambda: None)["code"], "timeout")

    def test_every_counts_from_the_subscription_and_fires_once_per_interval(self):
        buffer = self.watch({"every": "10s"})
        self.assertEqual(self.timer.poll(), 0)  # adopts the subscription at 08:00:00
        self.clock.advance(9)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:10"})
        self.empty(buffer)
        self.clock.advance(9)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:20"})
        self.assertEqual(self.timer.scheduled, 1)

    def test_at_fires_once_a_day_at_that_minute(self):
        buffer = self.watch({"at": "09:00"})
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(3599)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T09:00:00"})
        self.empty(buffer)
        self.clock.advance(23 * 3600 + 3599)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-10T09:00:00"})
        self.empty(buffer)

    def test_a_subscription_made_after_the_time_waits_for_tomorrow(self):
        self.clock.now = local(2026, 11, 9, 10, 0, 0)
        buffer = self.watch({"at": "09:00"})
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(22 * 3600 + 3599)  # 08:59:59 the next day
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-10T09:00:00"})

    def test_no_schedule_is_kept_or_fired_without_a_subscription(self):
        self.assertEqual(self.timer.poll(), 0)
        self.assertEqual((self.timer.scheduled, self.interests), (0, []))
        self.clock.advance(2 * 86400)
        self.assertEqual(self.timer.poll(), 0)
        buffer = self.watch({"every": "1m"})
        self.assertEqual(self.timer.poll(), 0)  # the baseline: the interval has not passed
        self.assertEqual(self.timer.scheduled, 1)
        self.clock.advance(59)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)  # still the only subscription
        self.item(buffer)

    def test_a_gone_subscription_is_forgotten(self):
        buffer = self.watch({"every": "10s"})
        self.timer.poll()
        self.assertEqual(self.timer.scheduled, 1)
        for subscription in self.hub.subscriptions(KIND):
            self.hub.unsubscribe(subscription)
        self.clock.advance(60)
        self.assertEqual(self.timer.poll(), 0)
        self.assertEqual(self.timer.scheduled, 0)
        self.empty(buffer)

    def test_each_due_subscription_receives_only_its_own_occurrence(self):
        fast = self.watch({"every": "10s"})
        slow = self.watch({"every": "30s"})
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(fast), {"kind": KIND, "at": "2026-11-09T08:00:10"})
        self.empty(slow)
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(fast), {"kind": KIND, "at": "2026-11-09T08:00:20"})
        self.empty(slow)
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 2)
        self.assertEqual(self.item(fast), {"kind": KIND, "at": "2026-11-09T08:00:30"})
        self.assertEqual(self.item(slow), {"kind": KIND, "at": "2026-11-09T08:00:30"})

    def test_a_schedule_is_raised_while_the_plugin_link_is_down(self):
        # S3: schedule is endbotd-sourced, so it is never part of the plugin's interest set, and
        # OccurrenceHub.link_changed was never called (BDS is stopped).
        self.assertEqual(self.hub.interest(), {"revision": 0, "block": [], "kinds": []})
        buffer = self.watch({"every": "10s"})
        self.timer.poll()
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:10"})

    def test_a_late_pass_fires_once_and_skips_missed_slots(self):
        buffer = self.watch({"every": "10s"})
        self.timer.poll()
        self.clock.advance(35)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:10"})
        self.empty(buffer)
        self.clock.advance(5)  # 08:00:40, the next future slot
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:40"})

    def replace(self, previous, filter_):
        buffer = WatchBuffer(KIND)
        subscription = self.hub.subscribe(KIND, filter_, buffer.on_item, buffer.on_gap, replaces=previous)
        self.addCleanup(self.hub.unsubscribe, subscription)
        return subscription, buffer

    def test_a_subscription_that_replaces_another_keeps_its_due_moment(self):
        # #306 C3: `trigger set` re-makes a trigger's subscription; counting again from then pushed `every` back
        # by a whole interval each time.
        old = self.watch({"every": "1m"})
        (first,) = self.hub.subscriptions(KIND)
        self.timer.poll()  # adopted at 08:00:00, due at 08:01:00
        self.clock.advance(50)
        second, new = self.replace(first, {"every": "1m"})
        # Both are live until the caller unsubscribes the old one: the due moment is still one.
        self.assertEqual(self.timer.poll(), 0)
        self.hub.unsubscribe(first)
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(new), {"kind": KIND, "at": "2026-11-09T08:01:00"})
        self.empty(old)
        # A replacement made and replaced again between two passes still continues the first one's countdown.
        self.clock.advance(30)
        third, _ = self.replace(second, {"every": "1m"})
        self.hub.unsubscribe(second)
        _, newest = self.replace(third, {"every": "1m"})
        self.hub.unsubscribe(third)
        self.clock.advance(30)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(newest), {"kind": KIND, "at": "2026-11-09T08:02:00"})
        self.assertEqual(self.timer.scheduled, 1)

    def test_while_both_are_live_the_changeover_fires_once(self):
        old = self.watch({"every": "10s", "at": "08:00"})
        (first,) = self.hub.subscriptions(KIND)
        self.timer.poll()
        _, new = self.replace(first, {"every": "10s", "at": "08:00"})
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.item(old)
        self.empty(new)
        self.hub.unsubscribe(first)
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(new), {"kind": KIND, "at": "2026-11-09T08:00:20"})

    def test_a_replacement_with_another_schedule_counts_from_its_own_start(self):
        self.watch({"every": "1m"})
        (first,) = self.hub.subscriptions(KIND)
        self.timer.poll()
        self.clock.advance(50)
        _, other = self.replace(first, {"every": "30s"})
        self.hub.unsubscribe(first)
        self.timer.poll()  # adopted at 08:00:50, due at 08:01:20
        self.clock.advance(10)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(20)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(other), {"kind": KIND, "at": "2026-11-09T08:01:20"})

    # -- a countdown from before a restart (#306 Q-C3) ---------------------

    def resume(self, filter_, every, due, ready=lambda: True):
        buffer = WatchBuffer(KIND)
        subscription = self.hub.subscribe(KIND, filter_, buffer.on_item, buffer.on_gap,
                                          carried=Resumed(every, due, ready))
        self.addCleanup(self.hub.unsubscribe, subscription)
        return subscription, buffer

    def test_a_resumed_schedule_goes_on_from_its_stored_due_moment(self):
        subscription, buffer = self.resume({"every": "1m"}, 60, self.clock.now + 20)
        self.assertEqual(due_every(subscription), (60, self.clock.now + 20))  # known before the timer's first pass
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(19)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:20"})
        self.clock.advance(60)  # on time, so it keeps the rhythm it had
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:01:20"})
        self.assertEqual(due_every(subscription), (60, local(2026, 11, 9, 8, 2, 20)))

    def test_an_overdue_resumed_schedule_fires_once_at_that_moment_and_counts_from_it(self):
        # Five and a half intervals passed while endbotd was down: one occurrence, not five.
        subscription, buffer = self.resume({"every": "1m"}, 60, self.clock.now - 330)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:00"})
        self.empty(buffer)
        self.assertEqual(due_every(subscription), (60, local(2026, 11, 9, 8, 1, 0)))
        self.clock.advance(59)
        self.assertEqual(self.timer.poll(), 0)
        self.clock.advance(1)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:01:00"})

    def test_the_first_firing_after_a_restart_waits_until_a_start_is_possible(self):
        ready = [False]
        overdue = self.clock.now - 90
        subscription, buffer = self.resume({"every": "1m"}, 60, overdue, lambda: ready[0])
        on_time, other = self.resume({"every": "1m"}, 60, self.clock.now + 10, lambda: ready[0])
        for _ in range(3):
            self.clock.advance(15)
            self.assertEqual(self.timer.poll(), 0)
        # Held, not dropped: the due moments stay where they were, so the state file keeps them overdue.
        self.assertEqual((due_every(subscription), due_every(on_time)), ((60, overdue), (60, overdue + 100)))
        ready[0] = True
        self.assertEqual(self.timer.poll(), 2)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:45"})
        self.assertEqual(self.item(other), {"kind": KIND, "at": "2026-11-09T08:00:45"})
        # One firing each, however long the wait was, and the countdown goes on from that firing.
        self.assertEqual((due_every(subscription), due_every(on_time)),
                         ((60, self.clock.now + 60), (60, self.clock.now + 60)))
        self.assertEqual(self.timer.poll(), 0)
        # Only that one firing waits: with the link down again the schedule fires as it always did (S3 counts it).
        ready[0] = False
        self.clock.advance(60)
        self.assertEqual(self.timer.poll(), 2)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:01:45"})

    def test_the_wait_ends_with_the_first_link_and_a_later_stop_is_not_held(self):
        # Resumed and not overdue, the plugin linked, then BDS stops before the due moment: fired as always (the
        # trigger engine counts it as skipped), not kept for the relink.
        ready = [True]
        subscription, buffer = self.resume({"every": "1m"}, 60, self.clock.now + 20, lambda: ready[0])
        self.assertEqual(self.timer.poll(), 0)  # linked: the restart is over for this schedule
        ready[0] = False
        self.clock.advance(20)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T08:00:20"})
        self.assertEqual(due_every(subscription), (60, local(2026, 11, 9, 8, 1, 20)))

    def test_a_stored_moment_that_does_not_fit_starts_the_countdown_again(self):
        # Another interval than the filter's (the trigger was made again by hand), or further away than one
        # interval (the clock went back): as a new subscription, with nothing held.
        for every, due in ((30, self.clock.now + 5), (60, self.clock.now + 600)):
            with self.subTest(every=every, due=due):
                subscription, buffer = self.resume({"every": "1m"}, every, due, lambda: False)
                self.assertEqual(self.timer.poll(), 0)
                self.assertEqual(due_every(subscription), (60, self.clock.now + 60))
                self.clock.advance(60)
                self.assertEqual(self.timer.poll(), 1)
                self.item(buffer)
                self.hub.unsubscribe(subscription)

    def test_a_replacement_of_a_resumed_schedule_keeps_it_before_and_after_the_first_pass(self):
        first, _ = self.resume({"every": "1m"}, 60, self.clock.now + 20)
        second, _ = self.replace(first, {"every": "1m"})  # `trigger set` before the timer saw the first one
        self.hub.unsubscribe(first)
        self.assertEqual(self.timer.poll(), 0)
        _, newest = self.replace(second, {"every": "1m"})
        self.hub.unsubscribe(second)
        self.clock.advance(20)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(newest), {"kind": KIND, "at": "2026-11-09T08:00:20"})

    def test_a_clock_set_back_starts_the_countdown_again_and_one_set_forward_fires_once(self):
        buffer = self.watch({"every": "1m"})
        (subscription,) = self.hub.subscriptions(KIND)
        self.timer.poll()  # due at 08:01:00
        self.clock.advance(-3600)  # 07:00:00: the due moment is an hour and a minute away
        self.assertEqual(self.timer.poll(), 0)
        self.assertEqual(due_every(subscription), (60, local(2026, 11, 9, 7, 1, 0)))
        self.clock.advance(60)
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T07:01:00"})
        self.clock.advance(3600 + 30)  # 08:01:30: an hour of slots passed at once
        self.assertEqual(self.timer.poll(), 1)
        self.assertEqual(self.item(buffer), {"kind": KIND, "at": "2026-11-09T07:02:00"})
        self.empty(buffer)
        self.assertEqual(due_every(subscription), (60, local(2026, 11, 9, 8, 2, 0)))

    def test_only_an_every_schedule_has_a_stored_moment(self):
        self.watch({"at": "09:00"})
        (subscription,) = self.hub.subscriptions(KIND)
        self.assertIsNone(due_every(subscription))
        self.timer.poll()
        self.assertIsNone(due_every(subscription))


class DueFileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state" / "trigger-schedules.json"
        self.logged = []
        self.file = DueFile(self.path, lambda level, message: self.logged.append((level, message)))

    def test_a_round_trip_is_sorted_lf_json_with_a_schema_version(self):
        due = {("xuid:2535400000000002", "tick"): (600, 1_800_000_100.5), ("console", "sweep"): (10, 1_800_000_005.0)}
        self.file.save(due)
        raw = self.path.read_bytes()
        self.assertNotIn(b"\r\n", raw)
        self.assertTrue(raw.endswith(b"}\n"))
        self.assertEqual(json.loads(raw), {"schemaVersion": 1, "schedules": [
            {"owner": "console", "name": "sweep", "every": 10, "next": 1_800_000_005.0},
            {"owner": "xuid:2535400000000002", "name": "tick", "every": 600, "next": 1_800_000_100.5}]})
        self.assertEqual(self.file.load(), due)
        self.assertEqual([path.name for path in self.path.parent.iterdir()], ["trigger-schedules.json"])
        self.assertEqual(self.logged, [])

    def test_a_missing_file_is_empty_and_says_nothing(self):
        self.assertEqual(self.file.load(), {})
        self.assertEqual(self.logged, [])

    def test_a_file_that_cannot_be_used_is_empty_with_one_warning(self):
        self.path.parent.mkdir(parents=True)
        for content in (b"\xff\xfe", b"{", b"[]", b'{"schemaVersion": 2, "schedules": []}',
                        b'{"schemaVersion": 1}', b'{"schemaVersion": 1, "schedules": {}}', b"[" * 100_000):
            with self.subTest(content=content[:40]):
                self.logged.clear()
                self.path.write_bytes(content)
                self.assertEqual(self.file.load(), {})
                self.assertEqual(len(self.logged), 1)
                self.assertIn("trigger-schedules.json could not be read", self.logged[0][1])
        self.path.unlink()
        self.path.mkdir()  # not a regular file
        self.logged.clear()
        self.assertEqual(self.file.load(), {})
        self.assertEqual(len(self.logged), 1)
        with self.assertRaises(OSError):
            self.file.save({("console", "sweep"): (10, 1.0)})

    def test_entries_that_do_not_fit_are_left_out_and_the_rest_is_used(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({"schemaVersion": 1, "future": True, "schedules": [
            "text", {"owner": "console"}, {"owner": 1, "name": "a", "every": 10, "next": 1.0},
            {"owner": "console", "name": "a", "every": "10", "next": 1.0},
            {"owner": "console", "name": "b", "every": 0, "next": 1.0},
            {"owner": "console", "name": "c", "every": True, "next": 1.0},
            {"owner": "console", "name": "d", "every": 10, "next": "soon"},
            {"owner": "console", "name": "e", "every": 10, "next": float("inf")},
            {"owner": "console", "name": "good", "every": 10, "next": 5, "later": "ignored"}]}), encoding="utf-8")
        self.assertEqual(self.file.load(), {("console", "good"): (10, 5.0)})


if __name__ == "__main__":
    unittest.main()
