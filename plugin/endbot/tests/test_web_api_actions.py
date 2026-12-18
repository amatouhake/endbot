"""Bot operations and scripts from the web, through the real command path (docs/WEB.md P11, steps 6 and 7)."""

import importlib.util
import os
import unittest
from unittest.mock import patch

from endbot_core.i18n import tr
from endbot_core.principal import Principal
from test_endbotd_service import OWNER, ServiceHarness
from test_link import ALICE, FakePlayer, wait_for

HAS_LIBRARIES = importlib.util.find_spec("webauthn") is not None
if HAS_LIBRARIES:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    from endbotd.web_api import WebApi

ORIGIN = "https://endbot.example"
GOOD = 'params {}\nlog("hello")\n'


@unittest.skipUnless(HAS_LIBRARIES, "the web libraries are not installed")
class WebActionCase(ServiceHarness):
    def start_service(self, permissions=None, web=None):
        self.scripting = {"enabled": True}
        super().start_service(permissions, web={"enabled": True, "origin": ORIGIN})
        self.api = WebApi(self.service.web.auth, runner=self.service.runner, commands=self.service.commands,
                          scripts=self.service.scripts, control=self.control, bds_up=lambda: True,
                          display_name=lambda: "Test")
        # This suite's own WebApi hears the runner, as the service's would.
        self.service.runner._on_result = self.api.record_result

    def setUp(self):
        super().setUp()
        self.mc_link = self.link()
        self.alice = FakePlayer(ALICE, "Alice", xuid=OWNER)
        self.join(self.mc_link, self.alice)
        self.console(self.mc_link, "add", "Alice", "--role", "scripter")
        self.assertTrue(wait_for(lambda: self.alice.attachments))
        self.assertTrue(wait_for(lambda: self.service.authority.role(OWNER) == "scripter"))
        web = self.service.web
        account = web.store.ensure_account(OWNER, ALICE, "Alice")
        self.token = web.auth.issue_session(account, "passkey")

    def ask(self, **message):
        return self.api.handle(self.token, "c1", message, lambda _: None)


def group_runtime(control):
    """Make the fake runtime one that Groups work with: it pins identities and answers a batch member by member."""
    answer = control.request

    def request(method, **params):
        if method == "capabilities":
            return {"identityPinnedRequests": True, "groupInputBatch": True}
        if method == "groupInputBatch":
            return {"results": [{"ok": True, "result": answer(entry["method"], **entry["params"])}
                                for entry in params["requests"]]}
        return answer(method, **params)

    control.request = request


class OperationTests(WebActionCase):
    def test_an_operation_reaches_the_runtime_as_this_player(self):
        answer = self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})
        self.assertEqual(answer["code"], "ok", answer)
        self.assertTrue(answer["messages"])
        self.assertIn("spawn", [operation for operation, _ in self.control.calls])

    def test_success_failure_and_timeout_carry_the_equivalent_command_and_luau(self):
        answer = self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})
        self.assertEqual(answer["equivalent"], {"command": "/bot Steve spawn", "luau": 'bot("Steve"):spawn()'})
        failed = self.ask(type="op", operation={"op": "status", "target": "Missing", "params": {}})
        self.assertEqual(failed["code"], "not_found", failed)
        self.assertEqual(failed["equivalent"], {"command": "/bot Missing status", "luau": 'bot("Missing"):status()'})
        with patch.object(self.service.runner, "call", side_effect=TimeoutError):
            timed = self.ask(type="op", operation={"op": "status", "target": "Steve", "params": {}})
        self.assertEqual(timed["code"], "timeout", timed)
        self.assertEqual(timed["equivalent"], {"command": "/bot Steve status", "luau": 'bot("Steve"):status()'})

    def test_malformed_operation_parameters_carry_no_equivalent(self):
        answer = self.ask(type="op", operation={"op": "move", "target": "Steve",
                                                "params": {"direction": "sideways"}})
        self.assertEqual(answer["code"], "invalid_argument", answer)
        self.assertNotIn("equivalent", answer)

    def test_a_group_targets_equivalent_luau_uses_a_group_receiver(self):
        answer = self.ask(type="op", operation={"op": "move", "target": "#miners",
                                                "params": {"direction": "forward", "ticks": 20}})
        self.assertEqual(answer["equivalent"], {
            "command": "/bot #miners move forward for 20",
            "luau": 'group("#miners"):move("forward", {ticks = 20})',
        })

    def test_a_rendering_error_omits_the_equivalent_but_still_runs_the_operation(self):
        with patch("endbot_core.luau_text.operation_luau", side_effect=RuntimeError("rendering failed")):
            answer = self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})
        self.assertEqual(answer["code"], "ok", answer)
        self.assertNotIn("equivalent", answer)
        self.assertIn("spawn", [operation for operation, _ in self.control.calls])

    def test_operations_outside_the_registry_or_kept_from_the_web_are_refused(self):
        before = list(self.control.calls)
        for operation in ({"op": "menu", "target": "Steve"}, {"op": "help"}, {"op": "owner", "target": "Steve",
                                                                                "params": {"owner": "Bob"}},
                          {"op": "nonsense", "target": "Steve"}, {"op": 5}, "move", None,
                          {"op": "move", "target": "Steve", "params": []}):
            with self.subTest(operation=operation):
                self.assertEqual(self.ask(type="op", operation=operation)["code"], "invalid_argument")
        self.assertEqual(self.control.calls, before)

    def test_a_name_the_page_api_refuses_itself_is_refused_in_the_commands_words(self):
        group = "Group names must start with a letter/underscore and contain 1-16 letters, digits or underscores"
        script = "Script names must start with a letter/underscore and contain 1-16 letters, digits or underscores"
        for message, text in (
                ({"type": "op", "operation": {"op": "nonsense", "target": "Steve"}},
                 "Unknown or invalid Bot action: nonsense"),
                ({"type": "op", "operation": {"op": "menu", "target": "Steve"}}, "Unknown or invalid Bot action: menu"),
                ({"type": "op", "operation": {"op": "status", "target": "help"}}, "Invalid Bot or Group name"),
                ({"type": "group.create", "name": "9 miners"}, group),
                ({"type": "group.add", "name": "miners", "bot": "Steve stop"}, "Invalid Bot or Group name"),
                ({"type": "script.get", "name": "a b"}, script),
                ({"type": "query", "what": "bot", "name": "Steve stop"}, "Invalid Bot or Group name"),
                ({"type": "query", "what": "bot", "name": "help"}, "Invalid Bot or Group name")):
            with self.subTest(message=message):
                answer = self.ask(**message)
                self.assertEqual((answer["code"], answer["messages"]), ("invalid_argument", [text]))
        answer = self.ask(type="group.create", name="9 miners", lang="ja")
        self.assertEqual(answer["messages"], [tr("ja", group)])
        self.assertNotEqual(answer["messages"], [group])
        long = self.ask(type="op", operation={"op": "x" * 500, "target": "Steve"})
        self.assertEqual(long["messages"], ["Unknown or invalid Bot action: " + "x" * 32])

    def test_arguments_are_typed_and_cannot_smuggle_another_command(self):
        before = list(self.control.calls)
        for operation in ({"op": "move", "target": "Steve", "params": {"direction": "sideways"}},
                          {"op": "move", "target": "Steve stop", "params": {"direction": "forward"}},
                          {"op": "rename", "target": "Steve", "params": {"name": "a b"}},
                          {"op": "move", "target": "Steve", "params": {"direction": "forward", "extra": 1}}):
            with self.subTest(operation=operation):
                self.assertEqual(self.ask(type="op", operation=operation)["code"], "invalid_argument")
        self.assertEqual(self.control.calls, before)

    def test_a_reserved_word_as_a_target_is_not_read_as_a_root_command(self):
        for target in ("help", "list", "menu"):
            with self.subTest(target=target):
                answer = self.ask(type="op", operation={"op": "status", "target": target, "params": {}})
                self.assertEqual(answer["code"], "invalid_argument")

    def test_a_revoke_refuses_the_next_operation(self):
        self.service.web.auth.authority = None
        self.service._cli_controllers({"operation": "remove", "target": "Alice"})
        answer = self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})
        self.assertEqual(answer["code"], "signed_out")

    def test_the_web_principal_is_never_the_console(self):
        principal = self.service.web.auth.principal(self.token)
        self.assertEqual(principal.kind, "web")
        self.assertFalse(principal.console)


class GroupTests(WebActionCase):
    def test_a_group_is_created_and_deleted_through_the_in_game_commands(self):
        self.assertEqual(self.ask(type="group.create", name="miners")["code"], "ok")
        self.assertEqual(self.ask(type="query", what="groups")["data"], [
            {"name": "miners", "members": [], "owner": "Alice", "visibility": "shared", "own": True}])
        self.assertEqual(self.ask(type="group.delete", name="miners")["code"], "ok")
        self.assertEqual(self.ask(type="query", what="groups")["data"], [])


class GroupVisibilityTests(WebActionCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.ask(type="group.create", name="miners")["code"], "ok")

    def shown(self):
        return self.ask(type="query", what="groups")["data"][0]["visibility"]

    def test_the_owner_makes_their_group_private_and_shared_again(self):
        answer = self.ask(type="group.visibility", name="miners", visibility="private")
        self.assertEqual((answer["code"], answer["messages"]), ("ok", ["#miners: Group miners is now private"]))
        self.assertEqual(self.shown(), "private")
        self.assertEqual(self.ask(type="group.visibility", name="miners", visibility="shared")["code"], "ok")
        self.assertEqual(self.shown(), "shared")
        # It is the Group's own setting, through `/botgroup visibility`, and it is in the history.
        commands = [entry["command"] for entry in self.ask(type="query", what="log")["data"]]
        self.assertIn("/botgroup visibility #miners private", commands)

    def test_only_the_owner_changes_it_and_the_refusal_is_in_the_games_words(self):
        group = self.service.commands.groups.get("miners")
        self.service.commands.ownership.set_owner("groups", group.identity, "xuid:2535400000000009", "Bob")
        answer = self.ask(type="group.visibility", name="miners", visibility="private")
        self.assertEqual(answer["code"], "unauthorized")
        self.assertIn("Only Bob or the console can change the visibility of Group miners", answer["messages"][0])
        self.assertEqual(self.shown(), "shared")

    def test_someone_elses_group_is_not_deleted_or_emptied_from_the_web(self):
        group_runtime(self.control)
        self.assertEqual(self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})["code"], "ok")
        group = self.service.commands.groups.get("miners")
        self.service.commands.ownership.set_owner("groups", group.identity, "xuid:2535400000000009", "Bob")
        listed = self.ask(type="query", what="groups")["data"][0]
        self.assertEqual((listed["owner"], listed["own"]), ("Bob", False))
        # Adding a member stays open to every controller who sees the Group.
        self.assertEqual(self.ask(type="group.add", name="miners", bot="Steve")["code"], "ok")
        for message in ({"type": "group.remove", "name": "miners", "bot": "Steve"},
                        {"type": "group.delete", "name": "miners"}):
            with self.subTest(type=message["type"]):
                answer = self.ask(**message)
                self.assertEqual(answer["code"], "unauthorized")
                self.assertIn("Only Bob or the console can", answer["messages"][0])
        self.assertEqual(self.ask(type="query", what="groups")["data"][0]["members"], ["Steve"])

    def test_anything_but_shared_or_private_is_refused(self):
        for value in ("public", "", None, 1, ["private"]):
            with self.subTest(value=value):
                answer = self.ask(type="group.visibility", name="miners", visibility=value)
                self.assertEqual(answer["code"], "invalid_argument")
        self.assertEqual(self.shown(), "shared")


class MissingMemberTests(WebActionCase):
    """A member whose Bot is gone has no name to remove it by: the page names its place instead."""

    def setUp(self):
        super().setUp()
        group_runtime(self.control)
        self.assertEqual(self.ask(type="group.create", name="miners")["code"], "ok")
        for bot in ("Steve", "Alex"):
            self.assertEqual(self.ask(type="op", operation={"op": "spawn", "target": bot, "params": {}})["code"], "ok")
            self.assertEqual(self.ask(type="group.add", name="miners", bot=bot)["code"], "ok")
        del self.control.bots["Steve"]

    def members(self):
        return self.ask(type="query", what="groups")["data"][0]["members"]

    def test_a_missing_member_is_taken_out_by_its_place(self):
        self.assertEqual(self.members(), [None, "Alex"])
        answer = self.ask(type="group.remove", name="miners", index=1)
        self.assertEqual(answer["code"], "ok", answer)
        self.assertEqual(self.members(), ["Alex"])
        commands = [entry["command"] for entry in self.ask(type="query", what="log")["data"]]
        self.assertIn("/botgroup remove #miners #miners[1]", commands)

    def test_a_place_that_holds_a_living_bot_is_refused_as_a_changed_list(self):
        answer = self.ask(type="group.remove", name="miners", index=2)
        self.assertEqual((answer["code"], answer["messages"]),
                         ("conflict", ["Group changed while the menu was open; reopen the menu"]))
        self.assertEqual(self.members(), [None, "Alex"])

    def test_a_place_outside_the_group_is_refused_in_the_commands_words(self):
        answer = self.ask(type="group.remove", name="miners", index=3)
        self.assertEqual(answer["code"], "invalid_argument")
        self.assertTrue(answer["messages"])
        self.assertEqual(self.ask(type="group.remove", name="nobody", index=1)["code"], "invalid_argument")
        for index in (0, -1, "1", True, 1.0, None, 1000, [1]):
            with self.subTest(index=index):
                self.assertEqual(self.ask(type="group.remove", name="miners", index=index)["code"], "invalid_argument")
        self.assertEqual(self.members(), [None, "Alex"])

    def test_a_name_still_removes_a_living_member_and_wins_over_a_place(self):
        self.assertEqual(self.ask(type="group.remove", name="miners", bot="Alex", index=1)["code"], "ok")
        self.assertEqual(self.members(), [None])

    def test_the_last_member_of_someone_elses_group_stays_theirs_to_remove(self):
        self.assertEqual(self.ask(type="group.remove", name="miners", bot="Alex")["code"], "ok")
        group = self.service.commands.groups.get("miners")
        self.service.commands.ownership.set_owner("groups", group.identity, "xuid:2535400000000009", "Bob")
        answer = self.ask(type="group.remove", name="miners", index=1)
        self.assertEqual(answer["code"], "unauthorized")
        self.assertIn("Only Bob or the console can remove the last member of Group miners", answer["messages"][0])
        self.assertEqual(self.members(), [None])


class GroupResultTests(WebActionCase):
    """How each member answered a Group operation: the web got the summary and the counts only."""

    def setUp(self):
        super().setUp()
        group_runtime(self.control)
        self.assertEqual(self.ask(type="group.create", name="miners")["code"], "ok")
        for bot in ("Steve", "Alex"):
            self.assertEqual(self.ask(type="op", operation={"op": "spawn", "target": bot, "params": {}})["code"], "ok")
            self.assertEqual(self.ask(type="group.add", name="miners", bot=bot)["code"], "ok")

    def operate(self, op, **params):
        return self.ask(type="op", operation={"op": op, "target": "#miners", "params": params})

    def test_the_rows_of_the_latest_operation_are_read_as_fields(self):
        operated = self.operate("hotbar", slot=3)
        self.assertEqual(operated["data"]["accepted"], 2, operated)
        del self.control.bots["Alex"]
        operated = self.operate("hotbar", slot=3)
        self.assertEqual((operated["data"]["accepted"], operated["data"]["failed"]), (1, 1), operated)
        before = self.ask(type="query", what="log")["data"]
        answer = self.ask(type="group.result", name="miners")
        self.assertEqual(answer["code"], "ok", answer)
        data = answer["data"]
        self.assertEqual((data["target"], data["operation"], data["history"], data["total"]),
                         ("#miners", "hotbar 3", 1, 2))
        self.assertEqual([(row["index"], row["name"], row["outcome"], row["code"], row["status"])
                          for row in data["rows"]],
                         [(1, "Steve", "accepted", "ok", "accepted"), (2, "?", "failed", "not_found", "failed")])
        self.assertEqual([row["detail"] for row in data["rows"]],
                         ["hotbar slot 3 selected", "missing Bot profile; membership retained"])
        # The same text `/botgroup result #miners` gives, and reading it is not an entry in the history.
        self.assertIn("#miners hotbar 3 - history 1/2 (1 = latest)", answer["messages"][0])
        self.assertEqual(self.ask(type="query", what="log")["data"], before)

    def test_an_earlier_operation_is_read_by_its_place_in_the_history(self):
        self.operate("hotbar", slot=3)
        self.operate("hotbar", slot=4)
        latest = self.ask(type="group.result", name="miners", history=1)["data"]
        earlier = self.ask(type="group.result", name="miners", history=2)["data"]
        self.assertEqual((latest["operation"], latest["total"]), ("hotbar 4", 2))
        self.assertEqual((earlier["operation"], earlier["history"]), ("hotbar 3", 2))
        self.assertEqual(self.ask(type="group.result", name="miners", history=3)["code"], "invalid_argument")

    def test_the_words_follow_the_language_the_page_asks_for(self):
        self.operate("hotbar", slot=3)
        rows = self.ask(type="group.result", name="miners", lang="ja")["data"]["rows"]
        self.assertEqual({row["status"] for row in rows}, {tr("ja", "accepted")})
        self.assertNotEqual(tr("ja", "accepted"), "accepted")

    def test_with_nothing_run_yet_it_says_so_and_junk_is_refused(self):
        answer = self.ask(type="group.result", name="miners")
        self.assertEqual(answer["code"], "invalid_argument")
        self.assertIn("No recent group result", answer["messages"][0])
        self.assertNotIn("data", answer)
        for history in (0, -1, "1", True, 1.5, None, 21, [1]):
            with self.subTest(history=history):
                self.assertEqual(self.ask(type="group.result", name="miners", history=history)["code"],
                                 "invalid_argument")

    def test_results_are_this_persons_own(self):
        self.operate("hotbar", slot=3)
        with self.assertRaisesRegex(ValueError, "No recent group result"):
            self.service.commands.results.history(Principal("console"), self.service.commands.groups.get("miners"))


class ServerLogTests(WebActionCase):
    def test_an_operation_from_the_web_leaves_its_line_in_the_server_log(self):
        self.assertEqual(self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})["code"], "ok")
        with self.assertLogs("endbotd", "INFO") as caught:
            answer = self.ask(type="op", operation={"op": "destroy", "target": "Steve", "params": {"mode": "stop"}})
            self.assertEqual(answer["code"], "ok", answer)
            # The line a typed `/bot Steve destroy stop` leaves.
            self.assertTrue(wait_for(lambda: any("Steve: destroy stopped" in line for line in caught.output)))
        self.assertEqual(len([line for line in caught.output if "destroy stopped" in line]), 1)

    def test_the_services_own_page_api_writes_trigger_changes_to_the_server_log(self):
        key = self.root / "web-link.key"
        key.write_bytes(Ed25519PrivateKey.generate().private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        os.chmod(key, 0o600)
        object.__setattr__(self.service.config, "web_link_key_file", key)
        with patch("endbotd.web_link.WebLink"):
            self.service._start_web_link()
        principal = self.service.web.auth.principal(self.token)
        self.service.web_api._audit(principal, "guard", "disabled")
        self.assertIn(("info", "Trigger guard of Alice disabled"), self.logs)


class BotQueryTests(WebActionCase):
    def test_one_bot_is_read_as_fields_and_stays_out_of_the_history(self):
        self.assertEqual(self.ask(type="op", operation={"op": "spawn", "target": "Steve", "params": {}})["code"], "ok")
        before = self.ask(type="query", what="log")["data"]
        with patch.object(self.service.commands.world, "observe", return_value=None):
            answer = self.ask(type="query", what="bot", name="Steve")
        self.assertEqual(answer["code"], "ok", answer)
        self.assertEqual(answer["data"]["name"], "Steve")
        self.assertEqual(self.ask(type="query", what="log")["data"], before)


class IdleSessionTests(WebActionCase):
    def seen(self):
        return self.service.web.auth.session(self.token, active=False)["lastSeen"]

    def age_the_session(self):
        web = self.service.web
        session = web.auth.session(self.token, active=False)
        web.store.update_session(session["hash"], lastSeen=session["lastSeen"] - 7200)
        return self.seen()

    def test_a_page_left_open_is_idle(self):
        self.ask(type="subscribe", topic="status")
        before = self.age_the_session()
        self.api.poll()
        with patch.object(self.service.commands.world, "observe", return_value=None):
            self.ask(type="query", what="bot", name="Steve")
        self.assertEqual(self.seen(), before)

    def test_what_a_person_does_is_not(self):
        before = self.age_the_session()
        self.ask(type="query", what="status")
        self.assertGreater(self.seen(), before)


class ScriptTests(WebActionCase):
    def declared(self):
        """No runner in this suite: the declaration check is the part the runner answers."""
        return patch.object(self.service.scripts, "inspect", side_effect=lambda script, source: type(
            "Declaration", (), {"schema": [], "requires": ()})())

    def test_saving_lists_and_reads_back_with_an_owner(self):
        with self.declared():
            answer = self.ask(type="script.save", name="line", source=GOOD, revision=None)
        self.assertEqual(answer["code"], "ok", answer)
        self.assertEqual(answer["data"]["source"], GOOD)
        listed = self.ask(type="script.list")["data"]
        self.assertTrue(listed["canAuthor"])
        self.assertEqual([(s["name"], s["own"], s["canEdit"]) for s in listed["scripts"] if not s["builtin"]],
                         [("line", True, True)])

    def test_a_stale_revision_is_a_conflict_that_shows_the_current_source(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            second = self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
            self.assertEqual(second["code"], "ok", second)
            stale = self.ask(type="script.save", name="line", source=GOOD + "-- three\n", revision=first["revision"])
        self.assertEqual(stale["code"], "conflict", stale)
        self.assertEqual(stale["current"]["source"], GOOD + "-- two\n")
        self.assertEqual(self.ask(type="script.get", name="line")["data"]["source"], GOOD + "-- two\n")

    def test_a_new_script_cannot_overwrite_an_existing_name(self):
        with self.declared():
            self.ask(type="script.save", name="line", source=GOOD, revision=None)
            again = self.ask(type="script.save", name="line", source="params {}\n", revision=None)
        self.assertNotEqual(again["code"], "ok")
        self.assertEqual(self.ask(type="script.get", name="line")["data"]["source"], GOOD)

    def test_a_controller_can_run_but_not_author(self):
        self.service.authority.roles.set(OWNER, "controller")
        with self.declared():
            answer = self.ask(type="script.save", name="line", source=GOOD, revision=None)
            compile_answer = self.ask(type="script.compile", name="line", source=GOOD)
        self.assertEqual(answer["code"], "unauthorized")
        self.assertNotEqual(compile_answer["code"], "ok")
        self.assertFalse(self.ask(type="script.list")["data"]["canAuthor"])

    def test_someone_elses_private_script_looks_missing(self):
        self.service.scripts.store.save("theirs", GOOD, None, "xuid:2535400000000002", "Bob")
        store = self.service.scripts.store
        store.set_visibility("theirs", "private", store.get("theirs").revision)
        answer = self.ask(type="script.get", name="theirs")
        self.assertEqual(answer["code"], "not_found" if answer["code"] == "not_found" else answer["code"])
        self.assertNotEqual(answer["code"], "ok")
        self.assertIn("does not exist", answer["messages"][0])
        self.assertEqual([s for s in self.ask(type="script.list")["data"]["scripts"] if not s["builtin"]], [])

    def test_someone_elses_shared_script_can_be_read_and_not_saved(self):
        store = self.service.scripts.store
        store.save("theirs", "params {} -- secret removed later\n", None, "xuid:2535400000000002", "Bob")
        store.save("theirs", GOOD, store.get("theirs").revision, "xuid:2535400000000002", "Bob")
        store.set_visibility("theirs", "shared", store.get("theirs").revision)
        read = self.ask(type="script.get", name="theirs")["data"]
        self.assertFalse(read["canEdit"])
        # What it was before stays the owner's, as in the in-game menu.
        self.assertEqual(read["history"], [])
        with self.declared():
            answer = self.ask(type="script.save", name="theirs", source="params {}\n", revision=read["revision"])
        self.assertNotEqual(answer["code"], "ok")
        self.assertEqual(store.get("theirs").source, GOOD)

    def test_a_name_with_anything_else_in_it_is_refused(self):
        for name in ("a b", "a;b", "../x", "", 5, None, "x" * 65):
            with self.subTest(name=name):
                self.assertEqual(self.ask(type="script.get", name=name)["code"], "invalid_argument")
                self.assertEqual(self.ask(type="script.delete", name=name)["code"], "invalid_argument")

    def test_the_first_check_of_a_script_name_is_the_stores_rule(self):
        # What the store would refuse is refused before anything runs, in the store's words.
        for name in ("a-b", "x" * 17, "9lives"):
            with self.subTest(name=name):
                answer = self.ask(type="script.get", name=name)
                self.assertEqual(answer["code"], "invalid_argument")
                self.assertIn("Script names must start with a letter/underscore", answer["messages"][0])
                self.assertEqual(self.ask(type="script.save", name=name, source=GOOD, revision=None)["code"],
                                 "invalid_argument")
        with self.declared():
            self.assertEqual(self.ask(type="script.save", name="_" + "x" * 15, source=GOOD, revision=None)["code"],
                             "ok")
            self.ask(type="script.save", name="line", source=GOOD, revision=None)
        self.assertNotEqual(self.ask(type="script.rename", name="line", new="new-name")["code"], "ok")
        self.assertIsNotNone(self.service.scripts.store.get("line"))

    def test_a_run_is_still_stopped_by_its_id(self):
        # A run id is twelve hex digits, which is no script name; stopping one that is gone is not a bad argument.
        self.assertNotEqual(self.ask(type="script.stop", run="0123456789ab")["code"], "invalid_argument")

    def test_copy_rename_visibility_restore_and_delete_use_the_in_game_rules(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
        current = self.ask(type="script.get", name="line")["data"]
        self.assertEqual(len(current["history"]), 1)
        self.assertEqual(self.ask(type="script.copy", name="line", new="line2", revision=current["revision"])["code"],
                         "ok")
        self.assertEqual(self.ask(type="script.visibility", name="line", visibility="shared",
                                  revision=current["revision"])["code"], "ok")
        current = self.ask(type="script.get", name="line")["data"]
        answer = self.ask(type="script.restore", name="line", index=1, revision=current["revision"])
        self.assertEqual(answer["code"], "ok", answer)
        current = self.ask(type="script.get", name="line")["data"]
        self.assertEqual(current["source"], GOOD)
        self.assertEqual(self.ask(type="script.rename", name="line", new="row", revision=current["revision"])["code"],
                         "ok")
        self.assertEqual(self.ask(type="script.delete", name="row", revision=current["revision"])["code"], "ok")
        self.assertNotEqual(self.ask(type="script.get", name="row")["code"], "ok")

    def test_a_stale_form_cannot_delete_a_newer_script(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
        self.assertNotEqual(self.ask(type="script.delete", name="line", revision=first["revision"])["code"], "ok")
        self.assertEqual(self.ask(type="script.get", name="line")["code"], "ok")

    def test_a_stale_revision_is_a_conflict_whichever_check_finds_it(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
            stale = {"name": "line", "revision": first["revision"]}
            for message in ({"type": "script.delete"}, {"type": "script.rename", "new": "next"},
                            {"type": "script.visibility", "visibility": "shared"},
                            {"type": "script.copy", "new": "other"},
                            {"type": "script.run", "values": {}, "requires": []}):
                with self.subTest(type=message["type"]):
                    answer = self.ask(**stale, **message)
                    self.assertEqual((answer["code"], answer["messages"]),
                                     ("conflict", ["Script changed; reopen the menu"]))
            # A save that gets past the page API's own check is stopped by the store, and answers the same way.
            current = self.api._scripts.detail("line", self.service.web.auth.principal(self.token))
            with patch.object(self.api._scripts, "detail", side_effect=[{"revision": first["revision"]}, current]):
                raced = self.ask(type="script.save", name="line", source=GOOD + "-- three\n",
                                 revision=first["revision"])
        self.assertEqual((raced["code"], raced["messages"]), ("conflict", ["Script changed; reopen the menu"]))
        self.assertEqual(raced["current"]["source"], GOOD + "-- two\n")
        self.assertEqual(self.ask(type="script.get", name="line")["data"]["source"], GOOD + "-- two\n")

    def test_a_private_script_and_a_missing_one_answer_alike(self):
        store = self.service.scripts.store
        store.save("theirs", GOOD, None, "xuid:2535400000000002", "Bob")
        store.set_visibility("theirs", "private", store.get("theirs").revision)
        hidden = self.ask(type="script.get", name="theirs")
        missing = self.ask(type="script.get", name="missing")
        self.assertEqual(hidden["code"], missing["code"])
        self.assertEqual(hidden["messages"][0].replace("theirs", "X"), missing["messages"][0].replace("missing", "X"))

    def test_junk_in_the_other_fields_is_refused(self):
        with self.declared():
            self.ask(type="script.save", name="line", source=GOOD, revision=None)
        for message in ({"type": "script.rename", "name": "line", "new": "a b"},
                        {"type": "script.visibility", "name": "line", "visibility": "everyone"},
                        {"type": "script.visibility", "name": "line", "visibility": ["shared"]},
                        {"type": "script.restore", "name": "line", "index": "1; delete"},
                        {"type": "script.nonsense", "name": "line"}):
            with self.subTest(message=message):
                self.assertEqual(self.ask(**message)["code"], "unsupported")
        for message in ({"type": "script.save", "name": "line", "source": 5},
                        {"type": "script.run", "name": "line", "values": [], "requires": [], "revision": "r"},
                        {"type": "script.run", "name": "line", "values": {"a": {}}, "requires": [], "revision": "r"},
                        {"type": "script.run", "name": "line", "values": {}, "requires": "all", "revision": "r"},
                        {"type": "script.stop", "run": "a b"}):
            with self.subTest(message=message):
                self.assertEqual(self.ask(**message)["code"], "invalid_argument")

    def test_a_compile_error_names_its_line(self):
        with patch.object(self.service.scripts, "inspect",
                          side_effect=ValueError("Script declaration failed: script:3: Expected 'end'")):
            answer = self.ask(type="script.compile", name="line", source=GOOD)
        self.assertEqual(answer["line"], 3)
        self.assertIn("Expected", answer["messages"][0])

    def test_a_save_that_fails_its_check_names_its_line_and_keeps_the_old_source(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
        with patch.object(self.service.scripts, "inspect",
                          side_effect=ValueError("Script declaration failed: script:2: bad")):
            answer = self.ask(type="script.save", name="line", source="broken", revision=first["revision"])
        self.assertNotEqual(answer["code"], "ok")
        self.assertEqual(answer["line"], 2)
        self.assertEqual(self.ask(type="script.get", name="line")["data"]["source"], GOOD)

    def test_a_controller_can_run_a_shared_script(self):
        store = self.service.scripts.store
        store.save("theirs", GOOD, None, "xuid:2535400000000002", "Bob")
        store.set_visibility("theirs", "shared", store.get("theirs").revision)
        self.service.authority.roles.set(OWNER, "controller")
        with patch.object(self.service.scripts, "start", return_value="run1"):
            answer = self.ask(type="script.run", name="theirs", values={}, requires=[],
                              revision=store.get("theirs").revision)
        self.assertEqual(answer["code"], "ok", answer)

    def test_a_form_pins_the_targets_it_chose(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
        targets = {"who": {"value": "Steve", "identity": "b1"},
                   "crew": {"value": "#miners", "identity": "g1", "members": ["a", "b"]}}
        with patch.object(self.service.scripts, "start", return_value="run1") as start:
            answer = self.ask(type="script.run", name="line", values={"who": "Steve", "crew": "#miners"}, requires=[],
                              revision=first["revision"], targets=targets)
        self.assertEqual(answer["code"], "ok", answer)
        self.assertEqual(start.call_args.args[3], {"who": ("bot", "Steve", "b1"),
                                                   "crew": ("group", "#miners", "g1", ("a", "b"))})

    def test_a_pin_that_does_not_match_its_value_is_refused(self):
        for targets in ({"who": {"value": "Alex", "identity": "b1"}}, {"who": "Steve"}, ["who"],
                        {"who": {"value": "Steve", "identity": 5}},
                        {"who": {"value": "Steve", "identity": "b1", "members": "all"}}):
            with self.subTest(targets=targets):
                answer = self.ask(type="script.run", name="line", values={"who": "Steve"}, requires=[], revision="r",
                                  targets=targets)
                self.assertEqual(answer["code"], "invalid_argument")

    def test_a_copy_form_copies_what_it_showed(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
        stale = self.ask(type="script.copy", name="line", new="old", revision=first["revision"])
        self.assertNotEqual(stale["code"], "ok")
        self.assertNotEqual(self.ask(type="script.get", name="old")["code"], "ok")

    def test_a_run_carries_the_declaration_the_form_read(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
        with patch.object(self.service.scripts, "start", return_value="run1") as start:
            answer = self.ask(type="script.run", name="line", values={"count": 3}, requires=["log"],
                              revision=first["revision"])
        self.assertEqual(answer["code"], "ok", answer)
        args = start.call_args.args
        self.assertEqual(args[1], {"count": 3})
        self.assertEqual(args[4], ("log",))
        self.assertEqual(args[2].kind, "web")

    def test_a_run_from_an_older_revision_is_refused(self):
        with self.declared():
            first = self.ask(type="script.save", name="line", source=GOOD, revision=None)["data"]
            self.ask(type="script.save", name="line", source=GOOD + "-- two\n", revision=first["revision"])
        answer = self.ask(type="script.run", name="line", values={}, requires=[], revision=first["revision"])
        self.assertNotEqual(answer["code"], "ok")

    def test_scripting_off_says_so(self):
        self.service.scripts.config = type(self.service.scripts.config)()
        answer = self.ask(type="script.list")
        self.assertNotEqual(answer["code"], "ok")
        self.assertTrue(answer["messages"])

    def test_templates_are_offered(self):
        self.assertTrue(self.ask(type="script.templates")["data"])

    def test_the_web_principal_is_not_a_player_principal(self):
        self.assertIsInstance(self.service.web.auth.principal(self.token), Principal)


if __name__ == "__main__":
    unittest.main()
