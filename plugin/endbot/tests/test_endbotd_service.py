"""endbotd's service and the plugin adapter through the real link, with fake Endstone objects."""

import itertools
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from endbot_core.control import RuntimeControlError
from endbot_core.events import Event, reason
from endbot_core.forms import ActionScreen, BotListView, Button, Run
from endbot_core.group_forms import GroupGuard, GroupView
from endbot_core.link import principal_from_wire, principal_to_wire
from endbot_core.ownership import Ownership, OwnershipStore
from endbot_core.principal import Principal
from endbot_core.script_forms import ScriptGuard
from endbot_core.watches import WatchBuffer
from endbot_core.wire_views import decode_view, encode_view
from endbotd import service as service_module
from endbotd.config import EndbotdConfig
from endbotd.service import EndbotService
from test_command_service import FakeControl
from test_link import ALICE, TOKEN, FakePlayer, FakeServer, RecordingWorld, ServerThread, wait_for

from endstone_endbot.dispatch import ServerThreadBridge
from endstone_endbot.link_adapter import PluginLink

OWNER = "2535412345678901"
CORE = Path(__file__).resolve().parents[3] / "core" / "src"


class CapacityWorld(RecordingWorld):
    def capacity(self, bot_ids):
        return 10, 1


class FakeClock:
    """A monotonic clock the service's sleeps advance, so no test really waits."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FlakyControl(FakeControl):
    """FakeControl whose ``profiles`` call raises each queued error before answering normally.

    With ``clock`` and ``block``, a failing call first advances the fake clock by ``block`` seconds,
    as if the runtime held the request for the whole control timeout. ``timeout`` mirrors the real
    client's attribute, which the service reads to keep its last attempt inside the wait budget.
    """

    def __init__(self, errors, clock=None, block=0.0, timeout=0.0):
        super().__init__()
        self.errors = iter(errors)
        self.profiles_calls = 0
        self.timeout = timeout
        self._clock = clock
        self._block = block

    def request(self, operation, **parameters):
        if operation == "profiles":
            self.profiles_calls += 1
            error = next(self.errors, None)
            if error is not None:
                if self._clock is not None:
                    self._clock.sleep(self._block)
                raise error
        return super().request(operation, **parameters)


class DownControl(FakeControl):
    """A runtime that never answers: every request advances the fake clock by ``block``, then raises."""

    def __init__(self, clock, block=10.0, timeout=10.0):
        super().__init__()
        self.timeout = timeout
        self.profiles_calls = 0
        self._clock = clock
        self._block = block

    def request(self, operation, **parameters):
        self.calls.append((operation, parameters))
        if operation == "profiles":
            self.profiles_calls += 1
        self._clock.sleep(self._block)
        raise RuntimeControlError("unavailable", "runtime unavailable: timed out")


class CountingRunner:
    def __init__(self):
        self._condition = threading.Condition()
        self._calls = 0

    def poll(self):
        with self._condition:
            self._calls += 1
            self._condition.notify_all()

    def calls(self):
        with self._condition:
            return self._calls

    def close(self, timeout=0.0):
        pass


class ServiceHarness(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "endbotd.token").write_text(TOKEN + "\n", encoding="utf-8")
        self.control = FakeControl()
        self.logs = []
        self.start_service()
        self.server_thread = ServerThread()
        self.addCleanup(self.server_thread.stop)
        self.bridge = ServerThreadBridge(self.server_thread.schedule)
        self.addCleanup(self.bridge.close)
        self.mc = FakeServer()
        self.views = []
        self.configs = []

    def start_service(self, permissions=None, web=None, clock=None, sleep=None):
        config = EndbotdConfig(
            base=self.root, link_port=0, link_token_file=self.root / "endbotd.token", stores_directory=self.root,
            scripts_folder=self.root / "scripts",
            authorization={"controller-policy-file": "controller-policy.json"},
            ui={"language": "en"}, hotbar={"hotbar-sync-interval-ticks": 2},
            permissions=permissions if permissions is not None else {}, web=web if web is not None else {},
            scripting=getattr(self, "scripting", {}),
            ask_enabled=getattr(self, "ask_enabled", False),
            ask_confirm_below=getattr(self, "ask_confirm_below", 0.5),
            ask_per_minute=getattr(self, "ask_per_minute", 6),
        )
        self.service = EndbotService(config, control=self.control,
                                     log=lambda level, message: self.logs.append((level, message)))
        if clock is not None:
            self.service._clock = clock
        if sleep is not None:
            self.service._sleep = sleep
        self.service.start()
        self.addCleanup(self.service.close)

    def restart_service(self):
        self.service.close()
        self.logs.clear()
        self.start_service()

    def link(self, **overrides):
        options = {"host": "127.0.0.1", "port": self.service.link.address[1], "token_file": self.root / "endbotd.token",
                   "plugin_version": "0.4.0", "plugin": object(), "server": self.mc, "bridge": self.bridge,
                   "world": CapacityWorld(), "resolve_sender": self.resolve_sender,
                   "show_view": lambda player, view: self.views.append((player.name, view)),
                   "on_config": self.configs.append, "call_deadline": 0.5, "retry": (0.05, 0.2)}
        options.update(overrides)
        link = PluginLink(**options).start()
        self.addCleanup(link.stop)
        self.assertTrue(wait_for(lambda: link.connected and self.service.link.connected))
        return link

    def resolve_sender(self, principal):
        if principal.player_id is None:
            return self.mc.command_sender
        return self.mc.get_player(principal.player_id)

    def call(self, callback):
        return self.bridge.call(callback, timeout=2)

    def join(self, link, player):
        def joined():
            self.mc.players[str(player.unique_id)] = player
            link.player_joined(player)

        self.call(joined)

    def submit(self, link, sender, root, *argv, guard=None):
        return self.call(lambda: link.submit(root, sender, argv=list(argv), guard=guard)).result(5)

    def console(self, link, *argv):
        return self.submit(link, Principal("console"), "botcontrollers", *argv)


class EndbotServiceTests(ServiceHarness):
    def install_counting_runner(self):
        original_seconds = service_module.POLL_SECONDS
        self.addCleanup(setattr, service_module, "POLL_SECONDS", original_seconds)
        service_module.POLL_SECONDS = 0.02
        original_runner = self.service.runner
        self.addCleanup(setattr, self.service, "runner", original_runner)
        runner = CountingRunner()
        self.service.runner = runner
        return runner

    def test_the_poll_loop_survives_the_web_link_being_reloaded_mid_iteration(self):
        runner = self.install_counting_runner()
        service = self.service
        published = threading.Event()

        class Connected:
            def is_set(self):
                service.web_link = None
                return True

        class ReloadedWebLink:
            def __init__(self):
                self.connected = Connected()

            def publish_cache(self):
                published.set()

        service.web_link = ReloadedWebLink()
        self.assertTrue(wait_for(published.is_set, timeout=2))
        calls = runner.calls()
        self.assertTrue(wait_for(lambda: runner.calls() > calls, timeout=2))

    def test_the_poll_loop_keeps_polling_after_a_web_status_notification_fails(self):
        runner = self.install_counting_runner()
        service = self.service

        class Connected:
            def is_set(self):
                return True

        class WebLink:
            def __init__(self):
                self.connected = Connected()
                self.publishes = 0

            def publish_cache(self):
                self.publishes += 1

            def stop(self):
                pass

        class FailingWebApi:
            def __init__(self):
                self.calls = 0

            def status_changed(self):
                self.calls += 1
                raise RuntimeError("status boom")

        class BdsLink:
            connected = False

        web_link, web_api, bds = WebLink(), FailingWebApi(), BdsLink()
        original_link = service.link
        self.addCleanup(setattr, service, "link", original_link)
        service.link = bds
        service.web_api = web_api
        service.web_link = web_link
        self.assertTrue(wait_for(lambda: web_link.publishes >= 1, timeout=2))
        bds.connected = True
        self.assertTrue(wait_for(lambda: web_api.calls >= 1, timeout=2))
        calls = runner.calls()
        self.assertTrue(wait_for(lambda: runner.calls() > calls, timeout=2))
        self.assertTrue(any(level == "error" and "Web status poll failed: RuntimeError: status boom" in message
                            for level, message in self.logs))

    def test_hello_carries_the_language_and_hotbar_settings(self):
        self.link()
        # The link is live before its thread hands the hello's config on, so wait for it rather than race it.
        self.assertTrue(wait_for(lambda: self.configs))
        self.assertEqual(self.configs, [{"language": "en", "hotbar": {"hotbar-sync-interval-ticks": 2}}])

    def test_a_job_ended_event_reaches_a_job_finished_watch(self):
        buffer = WatchBuffer("job.finished")
        subscription = self.service.occurrences.subscribe("job.finished", {}, buffer.on_item, buffer.on_gap)
        self.addCleanup(self.service.occurrences.unsubscribe, subscription)
        self.service._record_event(Event(Principal("console"), "job.ended", {
            "bot": "Miner", "job": "destroy", "reason": reason("disconnected")}))
        result = buffer.wait(0, lambda: None)
        self.assertEqual(result["data"], {"kind": "job.finished", "bot": "Miner", "job": "mining",
                                          "reason": "disconnected"})

    def test_schedule_countdowns_are_kept_in_a_file_of_their_own_beside_the_triggers(self):
        # #306 Q-C3: triggers.json gains no field, so an older endbotd reads it as before.
        self.assertEqual(self.service.triggers.store.path, self.root / "triggers.json")
        self.assertEqual(self.service.triggers._schedule_file.path, self.root / "trigger-schedules.json")
        self.assertFalse((self.root / "trigger-schedules.json").exists())  # nothing to keep: no file

    def test_trigger_change_notices_reach_the_web_api_with_removals(self):
        pushed = []

        class RecordingWebApi:
            def trigger_changed(self, trigger, removed=False, before=None):
                pushed.append((trigger, removed, before))

        self.service.web_api = RecordingWebApi()
        self.service.triggers.on_changed("changed")
        self.service.triggers.on_changed("gone", removed=True)
        self.service.triggers.on_changed("private", before="shared")
        self.assertEqual(pushed, [("changed", False, None), ("gone", True, None), ("private", False, "shared")])

    def test_only_granted_players_command_bots_and_grants_reach_the_attachment(self):
        link = self.link()
        alice = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(link, alice)
        alice_sender = Principal("player", player_id=ALICE)
        self.assertEqual(self.submit(link, alice_sender, "bot", "Steve", "spawn"),
                         {"accepted": False, "code": "unauthorized"})
        self.assertTrue(wait_for(lambda: alice.messages == ["Endbot: you do not have Bot control permission"]))
        self.assertEqual(self.console(link, "add", "Alice"), {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: alice.attachments
                                 and alice.attachments[0].permissions == {"endbot.command.control": True}))
        self.assertTrue(wait_for(lambda: any("controller Alice updated" in line
                                             for line in self.mc.command_sender.messages)))
        self.assertEqual(self.submit(link, alice_sender, "bot", "Steve", "spawn"), {"accepted": True, "code": "ok"})
        self.assertTrue(wait_for(lambda: any("Steve" in message for message in alice.messages[1:])))
        self.assertIn("spawn", [operation for operation, _ in self.control.calls])

    def test_each_command_carries_the_senders_current_role(self):
        link = self.link()
        self.join(link, FakePlayer(ALICE, "Alice", xuid=OWNER))
        self.console(link, "add", "Alice")
        sender = {"kind": "player", "playerId": ALICE}
        # A new grant without --role is a controller (least privilege).
        self.assertEqual(self.service.link._sender(sender).role, "controller")
        self.assertFalse(self.service.link._sender(sender).can_author)
        # S5: the role is read for each command, with no restart or grant revision change.
        self.service.authority.roles.set(OWNER, "scripter")
        principal = self.service.link._sender(sender)
        self.assertEqual((principal.role, principal.can_author), ("scripter", True))
        self.assertEqual(principal.grant_revision, 0)
        self.assertEqual(self.service.link._sender({"kind": "console"}).role, None)
        self.assertEqual(principal_from_wire(principal_to_wire(principal)).role, "scripter")
        with self.assertRaises(ValueError):
            Principal("player", player_id=ALICE, role="operator")

    def test_the_cli_path_passes_a_role_and_refuses_an_invalid_one(self):
        result = self.service._cli_controllers({"operation": "add", "target": "Pending Tag", "role": "scripter"})
        self.assertTrue(result["ok"])
        self.assertEqual(self.service.authority.roles.pending_role("Pending Tag"), "scripter")
        self.assertEqual(result["entries"][0]["role"], "scripter")
        with self.assertRaises(ValueError):
            self.service._cli_controllers({"operation": "add", "target": "Other", "role": "admin"})
        self.assertIsNone(self.service.authority.roles.pending_role("Other"))
        with self.assertRaises(ValueError):
            self.service._cli_controllers({"operation": "remove", "target": "Pending Tag", "role": "scripter"})
        self.assertEqual(self.service.authority.roles.pending_role("Pending Tag"), "scripter")

    def test_controller_management_is_refused_to_players_even_over_the_link(self):
        link = self.link()
        alice = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(link, alice)
        self.console(link, "add", "Alice")
        answer = self.submit(link, Principal("player", player_id=ALICE), "botcontrollers", "add", "Mallory")
        self.assertEqual(answer, {"accepted": False, "code": "unauthorized"})
        self.assertTrue(wait_for(lambda: any("only from the server console" in line for line in alice.messages)))

    def test_players_online_before_the_link_get_their_permission_from_the_snapshot(self):
        link = self.link()
        alice = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(link, alice)
        self.console(link, "add", "Alice")
        self.assertTrue(wait_for(lambda: alice.attachments))
        link.stop()
        alice.attachments.clear()
        self.link()
        self.assertTrue(wait_for(lambda: alice.attachments
                                 and alice.attachments[0].permissions == {"endbot.command.control": True}))

    def test_a_menu_result_opens_its_screen_on_the_plugin(self):
        link = self.link()
        alice = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(link, alice)
        self.console(link, "add", "Alice")
        self.submit(link, Principal("player", player_id=ALICE), "bot", "menu")
        self.assertTrue(wait_for(lambda: self.views))
        name, view = self.views[0]
        self.assertEqual((name, type(view).__name__), ("Alice", "BotListView"))

    def test_console_replies_reach_the_bds_console_and_logged_results_the_endbotd_log(self):
        link = self.link()
        self.submit(link, Principal("console"), "bot", "Steve", "spawn")
        self.assertTrue(wait_for(lambda: any("Steve" in line for line in self.mc.command_sender.messages)))
        with self.assertLogs("endbotd", level="INFO") as captured:
            self.submit(link, Principal("console"), "bot", "Steve", "destroy", "stop")
            self.assertTrue(wait_for(lambda: any("destroy stopped" in line for line in captured.output)))

    def test_a_delivery_to_an_offline_player_is_logged(self):
        self.link()
        self.service.deliver_now(ALICE, ["hello"], encode_view(BotListView(())))
        self.assertIn(("warning", f"Delivery to player {ALICE} dropped a form and 1 line(s): player offline"),
                      self.logs)

    def test_a_pending_bot_intent_is_attached_when_the_runtime_has_the_bot(self):
        identity = "00000000-0000-4000-8000-000000000101"
        self.control.bots["Miner"] = {
            "identityId": identity, "name": "Miner", "desiredState": "online", "connectionState": "connecting",
        }
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        ownership.record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE),
        )
        self.restart_service()
        store = self.service.commands.ownership
        self.assertEqual(store.get("bots", identity), Ownership(f"xuid:{OWNER}", "Alice", "private"))
        self.assertEqual(store.pending_bots(), ())
        self.assertIn(("info", f"Pending ownership intent for Bot Miner attached to {identity}"), self.logs)

    def test_a_pending_bot_intent_is_attached_when_the_runtime_answers_on_a_retry(self):
        identity = "00000000-0000-4000-8000-000000000107"
        self.control = FlakyControl([RuntimeControlError("unavailable", "runtime unavailable: timed out")])
        self.control.bots["Miner"] = {
            "identityId": identity, "name": "Miner", "desiredState": "online", "connectionState": "connecting",
        }
        clock = FakeClock()
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        ownership.record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE),
        )
        self.service.close()
        self.logs.clear()
        self.start_service(clock=clock.monotonic, sleep=clock.sleep)
        store = self.service.commands.ownership
        self.assertEqual(store.get("bots", identity), Ownership(f"xuid:{OWNER}", "Alice", "private"))
        self.assertEqual(store.pending_bots(), ())
        self.assertIn(("info", f"Pending ownership intent for Bot Miner attached to {identity}"), self.logs)
        self.assertIn(("info", ("Bot ownership reconciliation waiting for the runtime: "
                                "runtime unavailable: timed out")), self.logs)
        self.assertFalse(any(level == "warning" and "Bot ownership reconciliation skipped" in message
                             for level, message in self.logs))
        self.assertEqual(self.control.profiles_calls, 2)

    def test_reconciliation_is_skipped_when_the_runtime_stays_unavailable_past_the_wait_budget(self):
        self.control = FlakyControl(
            itertools.repeat(RuntimeControlError("unavailable", "runtime unavailable: timed out")))
        clock = FakeClock()
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        alice = Principal("player", name="Alice", xuid=OWNER, player_id=ALICE)
        ownership.record_pending_bot("Miner", alice)
        gone_group = "00000000-0000-4000-8000-000000000108"
        ownership.record("groups", gone_group, alice)
        self.service.close()
        self.logs.clear()
        self.start_service(clock=clock.monotonic, sleep=clock.sleep)
        store = self.service.commands.ownership
        self.assertGreater(self.control.profiles_calls, 1)
        self.assertLessEqual(self.control.profiles_calls, 51)
        warnings = [message for level, message in self.logs
                    if level == "warning" and "Bot ownership reconciliation skipped" in message]
        self.assertEqual(warnings, [("Bot ownership reconciliation skipped: runtime profiles unavailable "
                                     "(RuntimeControlError: runtime unavailable: timed out)")])
        self.assertEqual([pending.name for pending in store.pending_bots()], ["Miner"])
        self.assertIsNone(store.get("groups", gone_group))
        self.assertIn(("info", f"Ownership entry for Group {gone_group} removed: the Group no longer exists"),
                      self.logs)

    def test_an_unanswered_runtime_call_gets_only_the_attempts_that_fit_the_wait_budget(self):
        clock = FakeClock()
        self.control = FlakyControl(
            itertools.repeat(RuntimeControlError("unavailable", "runtime unavailable: timed out")),
            clock=clock, block=10.0, timeout=10.0)
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        ownership.record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE),
        )
        self.service.close()
        self.logs.clear()
        self.start_service(clock=clock.monotonic, sleep=clock.sleep)
        self.assertEqual(self.control.profiles_calls, 2)
        warnings = [message for level, message in self.logs
                    if level == "warning" and "Bot ownership reconciliation skipped" in message]
        self.assertEqual(warnings, [("Bot ownership reconciliation skipped: runtime profiles unavailable "
                                     "(RuntimeControlError: runtime unavailable: timed out)")])
        self.assertLessEqual(clock.now, service_module.PRE_LINK_RUNTIME_SECONDS)

    def test_a_dead_runtime_spends_one_start_budget_across_reconciliation_and_recovery(self):
        clock = FakeClock()
        self.control = DownControl(clock, block=10.0, timeout=10.0)
        self.service.close()
        self.logs.clear()
        steve, alex = "00000000-0000-4000-8000-000000000201", "00000000-0000-4000-8000-000000000202"
        OwnershipStore(self.root / "ownership.json", bots_default="private").record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE))
        (self.root / "endbotd-runs.json").write_text(json.dumps({"version": 1, "runs": [
            {"run": "r1", "name": "miner",
             "owner": {"playerId": ALICE, "xuid": OWNER, "name": "Alice", "language": "en"},
             "channels": [{"identityId": steve, "channel": "mine", "name": "Steve", "loopId": "loop-1"}]},
            {"run": "r2", "name": "patrol",
             "owner": {"playerId": None, "xuid": None, "name": "console", "language": "en"},
             "channels": [{"identityId": alex, "channel": "attack", "name": "Alex", "loopId": None}]},
        ]}), encoding="utf-8")
        self.start_service(clock=clock.monotonic, sleep=clock.sleep)
        # Checked first: the running poll keeps retrying the deferred stops and advancing the clock.
        self.assertLessEqual(clock.now, service_module.PRE_LINK_RUNTIME_SECONDS)
        self.assertEqual(self.control.profiles_calls, 1)
        self.assertFalse(any(operation in {"move", "action", "flag", "mine", "stop", "groupInputBatch"}
                             for operation, _ in self.control.calls))
        stopping = self.service._inputs.stopping()
        self.assertEqual({item["channel"] for item in stopping["r1"]}, {"mine"})
        self.assertEqual({item["channel"] for item in stopping["r2"]}, {"attack"})
        recorded = json.loads((self.root / "endbotd-runs.json").read_text(encoding="utf-8"))["runs"]
        self.assertEqual(sorted(run["run"] for run in recorded), ["r1", "r2"])
        self.assertTrue(all(channel.get("stopping") for run in recorded for channel in run["channels"]))
        self.assertIn(("warning", ("Script miner (r1): input cleanup failed: stop deferred: "
                                   "the runtime did not answer during start-up")), self.logs)
        self.assertIn(("warning", ("Script patrol (r2): input cleanup failed: stop deferred: "
                                   "the runtime did not answer during start-up")), self.logs)

    def test_a_non_unavailable_runtime_error_skips_reconciliation_without_retrying(self):
        self.control = FlakyControl([RuntimeControlError("protocol", "runtime returned an invalid response")])
        clock = FakeClock()
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        ownership.record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE),
        )
        self.service.close()
        self.logs.clear()
        self.start_service(clock=clock.monotonic, sleep=clock.sleep)
        self.assertEqual(self.control.profiles_calls, 1)
        self.assertIn(("warning", ("Bot ownership reconciliation skipped: runtime profiles unavailable "
                                   "(RuntimeControlError: runtime returned an invalid response)")), self.logs)
        self.assertEqual([pending.name for pending in self.service.commands.ownership.pending_bots()], ["Miner"])

    def test_a_pending_bot_intent_is_dropped_when_the_runtime_does_not_have_the_bot(self):
        ownership = OwnershipStore(self.root / "ownership.json", bots_default="private")
        ownership.record_pending_bot(
            "Miner", Principal("player", name="Alice", xuid=OWNER, player_id=ALICE),
        )
        self.restart_service()
        store = self.service.commands.ownership
        self.assertEqual(store.pending_bots(), ())
        self.assertFalse(store.has_entries("bots"))
        self.assertIn(
            ("info", "Pending ownership intent for Bot Miner removed: the Bot no longer exists"), self.logs,
        )

    def test_start_removes_dangling_ownership_entries_and_leaves_legacy_unowned_items(self):
        kept_bot = "00000000-0000-4000-8000-000000000102"
        gone_bot = "00000000-0000-4000-8000-000000000103"
        legacy_bot = "00000000-0000-4000-8000-000000000104"
        gone_group = "00000000-0000-4000-8000-000000000105"
        legacy_group = "00000000-0000-4000-8000-000000000106"
        self.control.bots["Keeper"] = {
            "identityId": kept_bot, "name": "Keeper", "desiredState": "offline", "connectionState": "offline",
        }
        self.control.bots["Legacy"] = {
            "identityId": legacy_bot, "name": "Legacy", "desiredState": "offline", "connectionState": "offline",
        }
        (self.root / "groups.json").write_text(json.dumps({"version": 1, "groups": [
            {"identityId": legacy_group, "name": "legacy", "members": []},
        ]}), encoding="utf-8")
        entry = {"owner": f"xuid:{OWNER}", "ownerName": "Alice", "visibility": "shared"}
        (self.root / "ownership.json").write_text(json.dumps({
            "version": 1,
            "bots": {kept_bot: entry, gone_bot: entry},
            "groups": {gone_group: entry},
        }), encoding="utf-8")
        self.restart_service()
        store = self.service.commands.ownership
        self.assertIsNotNone(store.get("bots", kept_bot))
        self.assertIsNone(store.get("bots", gone_bot))
        self.assertIsNone(store.get("groups", gone_group))
        self.assertIn(("info", f"Ownership entry for Bot {gone_bot} removed: the Bot no longer exists"), self.logs)
        self.assertIn(("info", f"Ownership entry for Group {gone_group} removed: the Group no longer exists"),
                      self.logs)
        self.assertEqual(self.service.commands.groups.get("legacy").identity, legacy_group)
        self.assertIsNone(store.get("groups", legacy_group))
        self.assertIn("Legacy", self.control.bots)
        self.assertIsNone(store.get("bots", legacy_bot))

    def test_permissions_defaults_configure_the_ownership_store(self):
        self.service.close()
        self.start_service(permissions={"bots-default": "private", "groups-default": "shared"})
        store = self.service.commands.ownership
        alice = Principal("player", name="Alice", xuid=OWNER, player_id=ALICE)
        store.record("bots", "0000000a-0000-4000-8000-00000000000b", alice)
        store.record("groups", "0000000a-0000-4000-8000-00000000000c", alice)
        self.assertEqual(store.get("bots", "0000000a-0000-4000-8000-00000000000b").visibility, "private")
        self.assertEqual(store.get("groups", "0000000a-0000-4000-8000-00000000000c").visibility, "shared")
        self.assertEqual(store.path, self.root / "ownership.json")

    def test_invalid_permissions_warn_and_use_shared(self):
        self.service.close()
        self.start_service(permissions={"bots-default": "private", "groups-default": "public"})
        self.assertIn(("warning", ("Invalid [permissions] config: groups-default must be shared or private, "
                                   "found 'public'; using shared")), self.logs)
        store = self.service.commands.ownership
        alice = Principal("player", name="Alice", xuid=OWNER, player_id=ALICE)
        store.record("bots", "0000000a-0000-4000-8000-00000000000d", alice)
        store.record("groups", "0000000a-0000-4000-8000-00000000000e", alice)
        self.assertEqual(store.get("bots", "0000000a-0000-4000-8000-00000000000d").visibility, "shared")
        self.assertEqual(store.get("groups", "0000000a-0000-4000-8000-00000000000e").visibility, "shared")

    def test_a_malformed_form_guard_is_refused(self):
        link = self.link()
        with self.assertRaises(ValueError):
            self.submit(link, Principal("console"), "bot", "ping", guard={"$view": "nope", "fields": {}})


class WireViewTests(unittest.TestCase):
    def test_views_screens_and_guards_round_trip(self):
        guard = GroupGuard("g1", "miners", ("a", "b"), bot_identity="a", return_to_management=True)
        values = (
            GroupView("g1", "miners", ({"name": "Steve"},), (), 2),
            ScriptGuard("r1", "test", values={"name": "Alice"}),
            ActionScreen("Title", "Body", (Button("Go", Run((("Alice", "stop"),), guard=guard)),)),
        )
        for value in values:
            with self.subTest(type(value).__name__):
                wire = json.loads(json.dumps(encode_view(value)))
                self.assertEqual(decode_view(wire), value)

    def test_unknown_types_are_refused_both_ways(self):
        with self.assertRaises(TypeError):
            encode_view(object())
        with self.assertRaises(ValueError):
            decode_view({"$view": "os.system", "fields": {}})


class EntryPointTests(unittest.TestCase):
    def test_endbotd_reports_ready_and_stops_when_its_stdin_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "endbotd.token").write_text(TOKEN, encoding="utf-8")
            (root / "endbotd.toml").write_text(
                "[link]\nport = 0\ntoken-file = 'endbotd.token'\n[plugin]\ndata-folder = '.'\n", encoding="utf-8")
            # port 0 is not a valid configured port; the entry point must refuse it with a clear error.
            refused = subprocess.run([sys.executable, "-m", "endbotd", "--config", str(root / "endbotd.toml")],
                                     capture_output=True, text=True, env=_environment(), timeout=30, check=False)
            self.assertEqual(refused.returncode, 1)
            self.assertIn("link.port", refused.stdout)
            (root / "endbotd.toml").write_text(
                f"[link]\nport = {_free_port()}\ntoken-file = 'endbotd.token'\n[plugin]\ndata-folder = '.'\n",
                encoding="utf-8")
            process = subprocess.Popen([sys.executable, "-m", "endbotd", "--config", str(root / "endbotd.toml")],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                       env=_environment())
            try:
                ready = json.loads(process.stdout.readline())
                self.assertEqual(ready["event"], "endbotd_ready")
                process.stdin.close()
                started = time.monotonic()
                self.assertEqual(process.wait(15), 0)
                self.assertLess(time.monotonic() - started, 15)
                self.assertNotIn(TOKEN, process.stdout.read())
            finally:
                if process.poll() is None:
                    process.kill()
                process.stdout.close()


def _free_port():
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _environment():
    import os

    return {**os.environ, "PYTHONPATH": str(CORE)}


if __name__ == "__main__":
    unittest.main()
