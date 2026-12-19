import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from endbot_core.commands import strip_colors
from endbot_core.control import RuntimeControlError
from endbot_core.events import render
from endbot_core.group_forms import group_screen
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.ownership import Ownership, OwnershipStore, OwnershipUnsaved
from endbot_core.principal import Principal
from test_command_service import FakeControl, FakeWorld


def messages(result):
    return "\n".join(strip_colors(message) for message in result.messages)


class GroupControl(FakeControl):
    def request(self, operation, **parameters):
        if "expectedIdentityId" in parameters:
            profile = self.bots.get(parameters["name"])
            if profile is None or profile["identityId"] != parameters["expectedIdentityId"]:
                raise RuntimeControlError("identity_changed", "Bot identity changed; group operation canceled")
        if operation == "capabilities":
            return {"identityPinnedRequests": True, "groupInputBatch": True, "navigation": True}
        if operation == "navigate":
            self.calls.append((operation, parameters))
            profile = self.bots[parameters["name"]]
            if parameters.get("mode") == "prepare":
                job = getattr(self, "next_goto_job", 20)
                self.next_goto_job = job + 1
                profile.setdefault("inputs", {})["navigation"] = {
                    "job": job, "phase": "preparing", "waypoint": 0, "waypoints": 0,
                }
            return {**profile, "connectionState": "online", "current": True}
        if operation == "groupInputBatch":
            self.calls.append((operation, parameters))
            results = []
            for request in parameters["requests"]:
                try:
                    results.append({"ok": True, "result": self.request(request["method"], **request["params"])})
                except RuntimeControlError as error:
                    results.append({"ok": False, "error": {"code": error.code, "message": str(error)}})
            return {"results": results}
        return super().request(operation, **parameters)


class GroupStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "groups.json"
        self.store = GroupStore(self.path)

    def test_atomic_save_failure_preserves_memory_and_disk(self):
        self.store.create("miners")
        before = self.path.read_bytes()
        with (
            patch("endbot_core.fsutil.os.replace", side_effect=OSError("disk unavailable")),
            self.assertRaises(OSError),
        ):
            self.store.create("farmers")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([group.name for group in self.store.groups], ["miners"])
        self.assertEqual(list(self.path.parent.glob(".groups-*.tmp")), [])

    def test_create_accepts_a_prechosen_identity(self):
        identity = "00000000-0000-4000-8000-000000000001"
        group = self.store.create("miners", identity=identity.upper())
        self.assertEqual(group.identity, identity)
        self.assertEqual(GroupStore(self.path).get("miners").identity, identity)

    def test_registration_order_roundtrips_and_removal_readdition_appends(self):
        self.store.create("miners")
        alice, bob = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"
        self.store.add("miners", alice)
        self.store.add("miners", bob)
        self.store.remove("miners", alice)
        self.store.add("miners", alice)
        restored = GroupStore(self.path)
        self.assertEqual(restored.get("MINERS").members, (bob, alice))
        self.assertEqual(restored.select("#miners[1]")[1], ((1, bob),))

    def test_rejects_ambiguous_names_indexes_and_corrupt_state(self):
        self.store.create("miners")
        for name in ("MINERS", "../miners", "#miners", "123", "with space"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.store.create(name)
        for selector in ("#miners[0]", "#miners[-1]", "#miners[1+1]", "#miners[*]", "#miners[1]", "#absent"):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                self.store.select(selector)
        self.path.write_text(json.dumps({"version": 2, "groups": []}), encoding="utf-8")
        with self.assertRaises(ValueError):
            GroupStore(self.path)
        for entry in ({"name": "miners", "members": []}, {"identityId": 7, "name": "miners", "members": []}):
            self.path.write_text(json.dumps({"version": 1, "groups": [entry]}), encoding="utf-8")
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                GroupStore(self.path)


class GroupOwnershipTests(unittest.TestCase):
    """Group creation and deletion record and forget the creator (BOT-024 4a)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = GroupStore(self.root / "groups.json")
        self.ownership = OwnershipStore(self.root / "ownership.json", groups_default="private")
        self.service = GroupCommandService(
            FakeControl(), FakeWorld(), self.store, lambda _: True, ownership=self.ownership,
        )

    @staticmethod
    def player(name="Alice", xuid="2535400000000001"):
        return Principal("player", name=name, xuid=xuid, player_id="0000000a-0000-4000-8000-00000000000b")

    def test_create_records_the_creator_and_delete_forgets_the_group(self):
        result = self.service.execute_group(["create", "#miners"], self.player())
        self.assertIn("group created", messages(result))
        identity = self.store.get("miners").identity
        self.assertEqual(self.ownership.get("groups", identity),
                         Ownership("xuid:2535400000000001", "Alice", "private"))
        deleted = self.service.execute_group(["delete", "#miners"], self.player())
        self.assertIn("group deleted; Bots retained", messages(deleted))
        self.assertIsNone(self.ownership.get("groups", identity))

    def test_a_group_whose_owner_cannot_be_saved_is_not_created(self):
        with patch.object(self.ownership, "_change", side_effect=OwnershipUnsaved()):
            result = self.service.execute_group(["create", "#miners"], self.player())
        self.assertFalse(result.accepted)
        self.assertEqual(result.code, "unavailable")
        self.assertIn("Ownership could not be saved", messages(result))
        self.assertEqual(self.store.groups, ())
        self.assertFalse(self.ownership.has_entries("groups"))
        self.assertIn("group created", messages(self.service.execute_group(["create", "#miners"], self.player())))

    def test_a_group_write_failure_removes_the_recorded_owner(self):
        with patch.object(self.store, "_save", side_effect=OSError("disk failure")):
            result = self.service.execute_group(["create", "#miners"], self.player())
        self.assertFalse(result.accepted)
        self.assertIn("Groups could not be saved", result.message)
        self.assertEqual(self.store.groups, ())
        self.assertFalse(self.ownership.has_entries("groups"))

    def test_death_after_group_ownership_before_the_group_write_leaves_no_unowned_group(self):
        with patch.object(self.store, "_save", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.service.execute_group(["create", "#miners"], self.player())
        self.assertEqual(self.store.groups, ())
        entries = json.loads(self.ownership.path.read_text(encoding="utf-8"))["groups"]
        self.assertEqual(len(entries), 1)
        identity = next(iter(entries))
        self.assertEqual(GroupStore(self.store.path).groups, ())
        reloaded = OwnershipStore(self.ownership.path, groups_default="private")
        self.assertEqual(reloaded.get("groups", identity), Ownership("xuid:2535400000000001", "Alice", "private"))

    def test_console_create_records_nothing(self):
        self.service.execute_group(["create", "#miners"])
        identity = self.store.get("miners").identity
        self.assertIsNone(self.ownership.get("groups", identity))


class GroupOwnershipEnforcementTests(unittest.TestCase):
    """Per-member refusals (S11) and private Groups hidden from others (S4) (BOT-024 4b)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = GroupStore(Path(temporary.name) / "groups.json")
        self.control, self.world = GroupControl(), FakeWorld()
        self.ownership = OwnershipStore()
        self.service = GroupCommandService(self.control, self.world, self.store, lambda _: True,
                                           ownership=self.ownership)
        self.alice = Principal("player", name="Alice", xuid="2535400000000001",
                               player_id="0000000a-0000-4000-8000-00000000000a")
        self.bob = Principal("player", name="Bob", xuid="2535400000000002",
                             player_id="0000000b-0000-4000-8000-00000000000b")
        self.service.execute(["Mine", "spawn"], self.alice)
        self.service.execute(["Common", "spawn"])
        self.ownership.set_visibility("bots", self.control.bots["Mine"]["identityId"], "private")
        self.service.execute_group(["create", "#crew"], self.bob)
        for name in ("Mine", "Common"):
            self.service.execute_group(["add", "#crew", name], self.bob)

    def test_a_group_refuses_only_the_member_the_invoker_may_not_operate(self):
        for argv in (["#crew", "move", "forward"], ["#crew", "status"]):
            with self.subTest(argv=argv):
                self.control.calls.clear()
                result = self.service.execute(argv, self.bob)
                self.assertFalse(result.accepted)
                self.assertEqual(result.code, "unauthorized")
                text = messages(result)
                self.assertTrue("private to Alice" in text or "not permitted 1" in text, text)
                # Nothing was sent for the refused member; the other one ran.
                sent = [request["params"]["name"] for operation, params in self.control.calls
                        if operation == "groupInputBatch" for request in params["requests"]]
                sent += [params.get("name") for operation, params in self.control.calls if operation == "status"]
                self.assertNotIn("Mine", sent)
                self.assertIn("Common", sent)
        self.assertTrue(self.service.execute(["#crew[2]", "move", "forward"], self.bob).accepted)

    def test_someone_elses_private_group_does_not_exist_for_them(self):
        self.service.execute_group(["create", "#secret"], self.alice)
        self.ownership.set_visibility("groups", self.store.get("secret").identity, "private")
        self.assertNotIn("#secret", messages(self.service.execute_group(["list"], self.bob)))
        self.assertIn("#secret", messages(self.service.execute_group(["list"], self.alice)))
        for argv in (["list", "#secret"], ["add", "#secret", "Common"], ["delete", "#secret"]):
            with self.subTest(argv=argv):
                self.assertIn("Group secret does not exist", messages(self.service.execute_group(argv, self.bob)))
        self.assertIn("does not exist", messages(self.service.execute(["#secret", "status"], self.bob)))
        self.assertEqual(self.store.get("secret").members, ())
        # Its name is taken, but creating it does not confirm that it exists.
        refused = messages(self.service.execute_group(["create", "#secret"], self.bob))
        self.assertIn("Group name secret is not available", refused)
        self.assertNotIn("already exists", refused)
        self.assertEqual([group.name for group in self.service.visible_groups(self.bob)], ["crew"])
        self.assertEqual(len(self.service.visible_groups(Principal("console"))), 2)


class GroupOwnerCommandTests(unittest.TestCase):
    """Group owners change their own Group's visibility; only the console assigns owners (BOT-024 4c)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = GroupStore(Path(temporary.name) / "groups.json")
        self.control, self.world = GroupControl(), FakeWorld()
        self.ownership = OwnershipStore()
        self.known = {"Carol": ("xuid:2535400000000003", "Carol")}
        self.service = GroupCommandService(self.control, self.world, self.store, lambda _: True,
                                           ownership=self.ownership, resolve_owner=self.known.get)
        self.alice = Principal("player", name="Alice", xuid="2535400000000001",
                               player_id="0000000a-0000-4000-8000-00000000000a")
        self.bob = Principal("player", name="Bob", xuid="2535400000000002",
                             player_id="0000000b-0000-4000-8000-00000000000b")
        self.service.execute(["Mine", "spawn"], self.alice)
        self.service.execute_group(["create", "#crew"], self.alice)
        self.service.execute_group(["add", "#crew", "Mine"], self.alice)
        self.identity = self.store.get("crew").identity

    def test_the_owner_shares_and_makes_private_their_own_group(self):
        shared = self.service.execute_group(["visibility", "#crew", "shared"], self.alice)
        self.assertTrue(shared.accepted)
        self.assertIn("Group crew is now shared", messages(shared))
        self.assertEqual(self.ownership.get("groups", self.identity).visibility, "shared")
        private = self.service.execute_group(["visibility", "#crew", "private"], self.alice)
        self.assertTrue(private.accepted)
        self.assertIn("Group crew is now private", messages(private))
        self.assertEqual(self.ownership.get("groups", self.identity).visibility, "private")

    def test_visibility_needs_shared_or_private(self):
        for argv in (["visibility", "#crew"], ["visibility", "#crew", "public"], ["share", "#crew"]):
            with self.subTest(argv=argv):
                result = self.service.execute_group(argv, self.alice)
                self.assertEqual((result.accepted, result.code), (False, "invalid_argument"))
        self.assertEqual(self.ownership.get("groups", self.identity).visibility, "shared")

    def test_another_player_cannot_change_someone_elses_group(self):
        for visibility in ("shared", "private"):
            with self.subTest(visibility=visibility):
                result = self.service.execute_group(["visibility", "#crew", visibility], self.bob)
                self.assertEqual((result.accepted, result.code), (False, "unauthorized"))
                self.assertIn("Only Alice or the console can change the visibility of Group crew", messages(result))
        self.assertEqual(self.ownership.get("groups", self.identity).visibility, "shared")

    def test_an_unowned_group_is_refused_for_players_and_the_console(self):
        self.service.execute_group(["create", "#open"])
        identity = self.store.get("open").identity
        for sender in (self.alice, None):
            for visibility in ("shared", "private"):
                with self.subTest(console=sender is None, visibility=visibility):
                    result = self.service.execute_group(["visibility", "#open", visibility], sender)
                    self.assertEqual((result.accepted, result.code), (False, "unauthorized"))
                    self.assertIn(
                        "Group open has no owner; the console can assign one with "
                        "/botgroup owner #open <GamerTag>",
                        messages(result),
                    )
        self.assertIsNone(self.ownership.get("groups", identity))

    def test_the_console_assigns_a_group_owner_and_keeps_the_visibility(self):
        self.assertTrue(self.service.execute_group(["visibility", "#crew", "private"], self.alice).accepted)
        result = self.service.execute_group(["owner", "#crew", "Carol"])
        self.assertTrue(result.accepted)
        self.assertIn("Group crew now belongs to Carol", messages(result))
        self.assertEqual(self.ownership.get("groups", self.identity),
                         Ownership("xuid:2535400000000003", "Carol", "private"))
        self.assertEqual(self.service.execute_group(["list"], self.alice).code, "ok")
        self.assertNotIn("#crew", messages(self.service.execute_group(["list"], self.alice)))

    def test_the_console_assignment_keeps_the_default_for_a_group_without_an_entry(self):
        self.service.execute_group(["create", "#open"])
        identity = self.store.get("open").identity
        self.assertTrue(self.service.execute_group(["owner", "#open", "Carol"]).accepted)
        self.assertEqual(self.ownership.get("groups", identity),
                         Ownership("xuid:2535400000000003", "Carol", "shared"))

    def test_a_player_cannot_reassign_a_group_owner(self):
        result = self.service.execute_group(["owner", "#crew", "Carol"], self.bob)
        self.assertEqual((result.accepted, result.code), (False, "unauthorized"))
        self.assertIn("Only the console can change owners", messages(result))
        self.assertEqual(self.ownership.get("groups", self.identity).owner, "xuid:2535400000000001")

    def test_an_unknown_gamertag_is_an_invalid_argument(self):
        result = self.service.execute_group(["owner", "#crew", "Nobody"])
        self.assertEqual((result.accepted, result.code), (False, "invalid_argument"))
        self.assertIn("Nobody is not a known player; they must have joined or be a controller",
                      messages(result))
        self.assertEqual(self.ownership.get("groups", self.identity).owner, "xuid:2535400000000001")

    def test_the_group_list_and_screen_show_the_owner_and_visibility(self):
        self.service.execute_group(["create", "#open"])
        self.assertEqual(messages(self.service.execute_group(["list"], self.alice)),
                         "Endbot: #crew (1; yours, shared), #open (0; unowned, shared)")
        theirs = messages(self.service.execute_group(["list"], self.bob))
        self.assertIn("#crew (1; Alice, shared)", theirs)
        self.assertNotIn("2535400000000001", theirs)
        self.service.execute_group(["visibility", "#crew", "private"], self.alice)
        self.assertIn("#crew (1; yours, private)", messages(self.service.execute_group(["list"], self.alice)))
        screen = group_screen(self.service.execute_group(["menu", "#crew"], self.alice).view)
        self.assertIn("Group: yours (private)", screen.content)
        self.service.execute_group(["visibility", "#crew", "shared"], self.alice)
        screen = group_screen(self.service.execute_group(["menu", "#crew"], self.bob).view, "ja")
        self.assertIn("グループ: 持ち主 Alice (共有)", screen.content)

    def test_only_the_owner_or_the_console_deletes_a_shared_group(self):
        refused = self.service.execute_group(["delete", "#crew"], self.bob)
        self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
        self.assertIn("Only Alice or the console can delete Group crew", messages(refused))
        self.assertEqual(self.store.get("crew").members, (self.control.bots["Mine"]["identityId"],))
        self.assertEqual(self.ownership.get("groups", self.identity).owner, "xuid:2535400000000001")
        self.assertTrue(self.service.execute_group(["delete", "#crew"], self.alice).accepted)
        self.service.execute_group(["create", "#crew"], self.alice)
        self.assertTrue(self.service.execute_group(["delete", "#crew"]).accepted)
        self.assertEqual(self.store.groups, ())

    def test_only_the_owner_or_the_console_takes_out_the_last_member(self):
        for target in ("Mine", "#crew[1]"):
            with self.subTest(target=target):
                refused = self.service.execute_group(["remove", "#crew", target], self.bob)
                self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
                self.assertIn("Only Alice or the console can remove the last member of Group crew",
                              messages(refused))
        self.assertEqual(len(self.store.get("crew").members), 1)
        # A Bot that is not the member gets the ordinary answer, not the owner's.
        self.service.execute(["Other", "spawn"], self.bob)
        self.assertIn("Bot is not a group member",
                      messages(self.service.execute_group(["remove", "#crew", "Other"], self.bob)))
        # Operating the Group and adding to it stay as they were.
        self.assertTrue(self.service.execute_group(["add", "#crew", "Other"], self.bob).accepted)

    def test_another_controller_takes_out_only_a_bot_of_their_own(self):
        mine = self.control.bots["Mine"]["identityId"]
        self.service.execute(["Other", "spawn"], self.bob)
        other = self.control.bots["Other"]["identityId"]
        self.assertTrue(self.service.execute_group(["add", "#crew", "Other"], self.bob).accepted)
        for target in ("Mine", "#crew[1]"):
            with self.subTest(target=target):
                refused = self.service.execute_group(["remove", "#crew", target], self.bob)
                self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
                self.assertIn("Only Alice or the console can remove a Bot that is not yours from Group crew",
                              messages(refused))
        self.assertEqual(self.store.get("crew").members, (mine, other))
        # Their own Bot leaves by name or by place, while another member remains.
        self.assertTrue(self.service.execute_group(["remove", "#crew", "#crew[2]"], self.bob).accepted)
        self.assertTrue(self.service.execute_group(["add", "#crew", "Other"], self.bob).accepted)
        self.assertTrue(self.service.execute_group(["remove", "#crew", "Other"], self.bob).accepted)
        self.assertEqual(self.store.get("crew").members, (mine,))

    def test_their_own_bot_as_the_last_member_still_stays_with_the_owner(self):
        self.service.execute(["Other", "spawn"], self.bob)
        self.service.execute_group(["add", "#crew", "Other"], self.bob)
        self.assertTrue(self.service.execute_group(["remove", "#crew", "Mine"], self.alice).accepted)
        refused = self.service.execute_group(["remove", "#crew", "Other"], self.bob)
        self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
        self.assertIn("Only Alice or the console can remove the last member of Group crew", messages(refused))
        self.assertTrue(self.service.execute_group(["remove", "#crew", "Other"], self.alice).accepted)
        self.assertEqual(self.store.get("crew").members, ())

    def test_a_member_whose_bot_is_gone_is_taken_out_by_the_owner_or_the_console(self):
        self.service.execute(["Other", "spawn"], self.bob)
        self.service.execute_group(["add", "#crew", "Other"], self.bob)
        del self.control.bots["Other"]
        refused = self.service.execute_group(["remove", "#crew", "#crew[2]"], self.bob)
        self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
        self.assertIn("Only Alice or the console can remove a Bot that is not yours from Group crew",
                      messages(refused))
        self.assertTrue(self.service.execute_group(["remove", "#crew", "#crew[2]"]).accepted)
        self.assertEqual(len(self.store.get("crew").members), 1)

    def test_the_japanese_refusal_names_the_owner(self):
        self.service.execute(["Other", "spawn"], self.bob)
        self.service.execute_group(["add", "#crew", "Other"], self.bob)
        refused = self.service.execute_group(["remove", "#crew", "Mine"], replace(self.bob, language="ja"))
        self.assertIn("グループ crew から自分のものではない Bot を外せるのは Alice とコンソールだけです",
                      messages(refused))

    def test_a_group_with_no_owner_is_deleted_or_emptied_by_any_controller(self):
        self.service.execute_group(["create", "#open"])
        self.service.execute_group(["add", "#open", "Mine"])
        self.assertTrue(self.service.execute_group(["remove", "#open", "Mine"], self.bob).accepted)
        self.assertTrue(self.service.execute_group(["delete", "#open"], self.bob).accepted)

    def test_the_group_screen_offers_its_visibility_to_the_owner_only(self):
        def offered(sender):
            view = self.service.execute_group(["menu", "#crew"], sender).view
            return {item.text: item.action for item in group_screen(view).items if hasattr(item, "action")}

        self.assertEqual({"Make private", "Share with controllers"} & set(offered(self.bob)), set())
        action = offered(self.alice)["Make private"]
        self.assertEqual((action.command, action.commands), ("botgroup", (("visibility", "#crew", "private"),)))
        self.assertTrue(self.service.execute_group(list(action.commands[0]), self.alice).accepted)
        action = offered(self.alice)["Share with controllers"]
        self.assertEqual(action.commands, (("visibility", "#crew", "shared"),))
        self.assertTrue(self.service.execute_group(list(action.commands[0]), self.alice).accepted)
        self.assertIn("Make private", offered(self.alice))
        # A Group with no owner has nobody to switch it but the console, by command.
        self.service.execute_group(["create", "#open"])
        view = self.service.execute_group(["menu", "#open"], self.alice).view
        self.assertNotIn("Make private", [getattr(item, "text", None) for item in group_screen(view).items])

    def test_the_group_screen_offers_delete_and_the_last_removal_to_its_owner_only(self):
        def buttons(sender):
            view = self.service.execute_group(["menu", "#crew"], sender).view
            return [item.text for item in group_screen(view).items if hasattr(item, "action")]

        self.assertIn("Delete group...", buttons(self.alice))
        self.assertIn("Remove member...", buttons(self.alice))
        self.assertNotIn("Delete group...", buttons(self.bob))
        self.assertNotIn("Remove member...", buttons(self.bob))
        self.service.execute(["Other", "spawn"], self.bob)
        self.service.execute_group(["add", "#crew", "Other"], self.bob)
        self.assertIn("Remove member...", buttons(self.bob))
        # The form lists only what this player may take out, and names it by its place in the Group.
        view = self.service.execute_group(["menu", "#crew"], self.bob).view
        self.assertEqual([row["removable"] for row in view.members], [False, True])
        remove = next(item.action.screen for item in group_screen(view).items
                      if getattr(item, "text", None) == "Remove member...")
        self.assertEqual(remove.controls[0].options, ("2: Other",))
        self.assertEqual(remove.build([0]), (("remove", "#crew", "#crew[2]"),))
        view = self.service.execute_group(["menu", "#crew"], self.alice).view
        self.assertEqual([row["removable"] for row in view.members], [True, True])
        self.assertIn("Group operations...", buttons(self.bob))

    def test_a_private_group_disappears_from_another_players_list(self):
        self.assertTrue(self.service.execute_group(["visibility", "#crew", "private"], self.alice).accepted)
        self.assertNotIn("#crew", messages(self.service.execute_group(["list"], self.bob)))
        self.assertIn("#crew", messages(self.service.execute_group(["list"], self.alice)))
        self.assertIn("Group crew does not exist", messages(self.service.execute(["#crew", "status"], self.bob)))
        self.assertTrue(self.service.execute(["#crew", "status"], self.alice).accepted)


class GroupServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = GroupStore(Path(temporary.name) / "groups.json")
        self.control, self.world = GroupControl(), FakeWorld()
        self.allowed = True
        self.service = GroupCommandService(self.control, self.world, self.store, lambda _: self.allowed)
        for name in ("Alice", "Bob", "Carol"):
            self.service.execute([name, "spawn"])
        self.manage("create", "#miners")
        self.manage("add", "#miners", "Alice")
        self.manage("add", "#miners", "Bob")
        self.control.calls.clear()

    def manage(self, *arguments):
        return self.service.execute_group(list(arguments))

    def test_member_lookup_uses_light_profiles_not_full_status(self):
        self.service.execute(["#miners", "stop"])
        self.assertIn("profiles", [op for op, _ in self.control.calls])
        self.assertNotIn("list", [op for op, _ in self.control.calls])

    def test_huge_indexes_uppercase_uuids_and_unwritable_files_fail_cleanly(self):
        for target in ("#miners[" + "9" * 5000 + "]", "#miners[1000000000]"):
            with self.subTest(target=target[:20]):
                self.assertIn("Group target syntax", messages(self.service.execute([target, "stop"])))
        self.assertIn("positive integer", messages(self.manage("result", "#miners", "9" * 5000)))
        identity = self.control.bots["Alice"]["identityId"]
        self.store.remove("miners", identity.upper())
        self.assertNotIn(identity, self.store.get("miners").members)
        with patch.object(self.store, "_save", side_effect=PermissionError(13, "denied", r"C:\secret\groups.json")), \
                self.assertLogs("endbot_core.groups", level="ERROR") as logs:
            text = messages(self.manage("create", "#other"))
        self.assertIn("Groups could not be saved", text)
        self.assertNotIn("secret", text)
        self.assertIn("secret", "\n".join(logs.output))

    def test_index_and_rename_follow_uuid_after_service_restart(self):
        identity = self.control.bots["Alice"]["identityId"]
        result = self.service.execute(["#miners[1]", "rename", "Alicia"])
        self.assertIn("Alicia", messages(result))
        self.assertEqual(self.store.get("miners").members[0], identity)
        service = GroupCommandService(self.control, self.world, GroupStore(self.store.path), lambda _: True)
        result = service.execute(["#miners[1]", "stop"])
        self.assertIn("Alicia", messages(result))
        self.assertEqual(self.control.calls[-1], ("stop", {"name": "Alicia", "expectedIdentityId": identity}))

    def test_missing_profile_retains_its_index_and_does_not_spawn_a_replacement(self):
        del self.control.bots["Alice"]
        result = self.service.execute(["#miners", "spawn"])
        self.assertIn("missing Bot profile 1", messages(result))
        self.assertEqual((result.accepted, result.code), (False, "not_found"))
        self.assertIn("Bob", messages(self.manage("result", "#miners")))
        self.assertNotIn("Alice", self.control.bots)
        self.assertEqual(len(self.store.get("miners").members), 2)
        removed = self.manage("remove", "#miners", "#miners[1]")
        self.assertIn("remove", messages(removed))
        self.assertEqual(len(self.store.get("miners").members), 1)

    def test_unexpected_member_failure_keeps_earlier_results(self):
        original = self.control.request
        def request(operation, **parameters):
            if operation == "spawn" and parameters["name"] == "Bob":
                raise KeyError("connectionState")
            return original(operation, **parameters)
        self.control.request = request
        result = self.service.execute(["#miners", "spawn"])
        text = messages(result)
        self.assertIn("accepted 1", text)
        self.assertIn("unknown 1", text)
        self.assertEqual(result.code, "unavailable")
        history = messages(self.manage("result", "#miners"))
        self.assertIn("Alice: accepted", history)
        self.assertIn("Bob: acceptance unknown", history)

    def test_profiles_are_read_once_per_group_operation(self):
        self.service.execute(["#miners", "spawn"])
        self.assertEqual(sum(op == "profiles" for op, _ in self.control.calls), 1)

    def test_management_replies_are_localized(self):
        source = SimpleNamespace(language="ja")
        missing = self.service.execute_group(["delete", "#absent"], source)
        self.assertIn("グループ absent はありません", messages(missing))
        self.assertIn("グループを作成しました", messages(self.service.execute_group(["create", "#ja"], source)))

    def test_unloadable_store_disables_groups_but_not_bots(self):
        service = GroupCommandService(self.control, self.world, None, lambda _: True)
        self.assertIn("groups file could not be loaded", messages(service.execute_group(["list"])))
        self.assertIn("groups file could not be loaded", messages(service.execute(["#miners", "stop"])))
        self.assertIn("Alice", messages(service.execute(["Alice", "stop"])))

    def test_batch_snapshot_excludes_members_added_during_execution(self):
        original = self.control.request
        def request(operation, **parameters):
            if operation == "stop" and parameters["name"] == "Alice":
                self.store.add("miners", self.control.bots["Carol"]["identityId"])
            return original(operation, **parameters)
        self.control.request = request
        self.service.execute(["#miners", "stop"])
        self.assertEqual([params["name"] for op, params in self.control.calls if op == "stop"], ["Alice", "Bob"])

    def test_member_failure_does_not_skip_later_members(self):
        original = self.control.request
        def request(operation, **parameters):
            if operation == "stop" and parameters["name"] == "Alice":
                raise RuntimeControlError("offline", "Bot is offline")
            return original(operation, **parameters)
        self.control.request = request
        result = self.service.execute(["#miners", "stop"])
        self.assertIn("accepted 1, failed 1", messages(result))
        detail = messages(self.manage("result", "#miners"))
        self.assertIn("Alice: failed - Bot is offline", detail)
        self.assertIn("Bob: accepted - movement and actions stopped", detail)
        # The same rows as fields, for the web page to lay out.
        data = self.manage("result", "#miners").data
        self.assertEqual((data["target"], data["operation"], data["history"], data["total"]),
                         ("#miners", "stop", 1, 1))
        self.assertEqual(data["rows"], [
            {"index": 1, "name": "Alice", "outcome": "failed", "code": "conflict", "status": "failed",
             "detail": "Bot is offline"},
            {"index": 2, "name": "Bob", "outcome": "accepted", "code": "ok", "status": "accepted",
             "detail": "movement and actions stopped (sprint/sneak off)"},
        ])

    def test_revocation_cancels_rest_of_batch_and_keeps_already_completed_result(self):
        original = self.control.request
        def request(operation, **parameters):
            result = original(operation, **parameters)
            if operation == "despawn":
                self.allowed = False
            return result
        self.control.request = request
        result = self.service.execute(["#miners", "despawn"])
        self.assertEqual([params["name"] for op, params in self.control.calls if op == "despawn"], ["Alice"])
        self.assertIn("accepted 1, failed 0, not run 1", messages(result))
        rows = self.service.results.get(None, self.store.get("miners")).rows
        self.assertIn("despawn requested", rows[0].detail)
        self.assertEqual(rows[1].outcome, "skipped")

    def test_revocation_during_lookup_prevents_persistent_membership_change(self):
        original = self.control.request
        def request(operation, **parameters):
            result = original(operation, **parameters)
            if operation == "profiles":
                self.allowed = False
            return result
        self.control.request = request
        result = self.manage("add", "#miners", "Carol")
        self.assertIn("permission was revoked", messages(result))
        self.assertEqual(len(self.store.get("miners").members), 2)

    def test_broadcast_identity_changes_are_rejected_before_any_runtime_request(self):
        for arguments in (["#miners", "rename", "Oops"], ["#miners", "forget"]):
            result = self.service.execute(arguments)
            self.assertIn("requires one Bot", messages(result))
        self.assertEqual(self.control.calls, [])

    def test_group_inputs_use_one_snapshot_and_one_pinned_batch_with_ordinary_replies(self):
        self.world.rotation = {"yaw": 90.0, "pitch": -10.0}
        for arguments in (["jump"], ["move", "forward", "for", "20"], ["hotbar", "2"],
                          ["look", "at", "1", "64", "2"], ["sprint", "on"], ["drop"]):
            self.control.calls.clear()
            result = self.service.execute(["#miners", *arguments])
            self.assertIn("accepted 2, failed 0", messages(result))
            self.assertEqual([row.name for row in self.service.results.get(None, self.store.get("miners")).rows],
                             ["Alice", "Bob"])
            batches = [p for op, p in self.control.calls if op == "groupInputBatch"]
            self.assertEqual(len(batches), 1)
            self.assertEqual(sum(op == "profiles" for op, _ in self.control.calls), 1)
            entries = batches[0]["requests"]
            self.assertEqual([entry["params"]["expectedIdentityId"] for entry in entries],
                             list(self.store.get("miners").members))
        self.assertEqual(len(self.world.look_targets), 2)

    def test_group_goto_fans_out_member_by_member_without_input_batching(self):
        starts = []

        class Manager:
            def start(self, **kwargs):
                starts.append(kwargs)

        self.service.goto = Manager()
        result = self.service.execute(["#miners", "goto", "10", "64", "-2"])
        self.assertIn("accepted 2, failed 0", messages(result))
        self.assertEqual([parameters for operation, parameters in self.control.calls
                          if operation == "groupInputBatch"], [])
        prepares = [parameters for operation, parameters in self.control.calls
                    if operation == "navigate" and parameters.get("mode") == "prepare"]
        self.assertEqual([parameters["name"] for parameters in prepares], ["Alice", "Bob"])
        self.assertTrue(all(parameters["timeoutTicks"] == 3600 for parameters in prepares))
        self.assertEqual([start["name"] for start in starts], ["Alice", "Bob"])
        self.assertEqual(sorted(start["job"] for start in starts), [20, 21])
        self.assertEqual(sorted(row["kind"] for row in result.data["jobs"]), ["goto", "goto"])

    def test_a_group_count_reaches_every_member(self):
        for arguments, expected in (
            (["jump", "count", "3"], {"action": "jump", "mode": "continuous", "count": 3}),
            (["attack", "interval", "20", "count", "2"],
             {"action": "attack", "mode": "interval", "intervalTicks": 20, "count": 2}),
            (["use", "hold", "30", "count", "3"],
             {"action": "use", "mode": "continuous", "holdTicks": 30, "count": 3}),
        ):
            with self.subTest(arguments=arguments):
                self.control.calls.clear()
                result = self.service.execute(["#miners", *arguments])
                self.assertIn("accepted 2, failed 0", messages(result))
                (batch,) = [p for op, p in self.control.calls if op == "groupInputBatch"]
                for entry in batch["requests"]:
                    self.assertEqual(entry["method"], "action")
                    self.assertEqual({key: entry["params"][key] for key in expected}, expected)

    def test_a_group_job_is_recorded_for_every_member(self):
        started = []

        class Jobs:
            def superseding(self, name, kind, status):
                pass

            def started(self, name, identity, kind, job):
                started.append((name, identity, kind, type(job)))

        self.service.jobs = Jobs()
        for bot in self.control.bots.values():
            bot["inputs"] = {"actions": {"jump": {"job": 7}}}  # what the runtime answers for a started job
        result = self.service.execute(["#miners", "jump", "count", "3"])
        self.assertIn("accepted 2, failed 0", messages(result))
        members = list(self.store.get("miners").members)
        self.assertEqual(sorted(entry[1] for entry in started), sorted(members))
        self.assertEqual({entry[2:] for entry in started}, {("jump", int)})

    def test_an_entity_repeat_for_a_group_starts_every_member_with_what_it_sees(self):
        # #306 B3: one world call for the Group, and each member's list inside the one batch.
        for bot in self.control.bots.values():
            bot["inputs"] = {"actions": {"attack": {"job": 7}}}
        self.world.visible = ["9", "12"]
        result = self.service.execute(["#miners", "attack", "@zombie", "continuous"])
        self.assertIn("accepted 2, failed 0", messages(result))
        members = list(self.store.get("miners").members)
        self.assertEqual(self.world.sights, [members])
        batch = [parameters for operation, parameters in self.control.calls if operation == "groupInputBatch"]
        self.assertEqual(len(batch), 1)
        self.assertEqual([(request["method"], request["params"]["target"], request["params"]["visible"])
                          for request in batch[0]["requests"]],
                         [("action", {"type": "minecraft:zombie"}, ["9", "12"])] * 2)
        # Rendering the members' replies asks the world and the runtime nothing more.
        self.assertEqual(len(self.world.sights), 1)
        # Both repeats are then followed by the poll, with one world call for the two.
        self.world.sights.clear()
        self.service.poll_inputs(lambda _: True)
        self.assertEqual([sorted(identities) for identities in self.world.sights], [sorted(members)])

    def test_a_member_the_world_does_not_hold_fails_alone_in_an_entity_repeat(self):
        for bot in self.control.bots.values():
            bot["inputs"] = {"actions": {"attack": {"job": 7}}}
        self.world.absent = {self.control.bots["Bob"]["identityId"]}
        result = self.service.execute(["#miners", "attack", "@zombie", "continuous"])
        self.assertIn("accepted 1, failed 1", messages(result))
        batch = [parameters for operation, parameters in self.control.calls if operation == "groupInputBatch"]
        self.assertEqual([request["params"]["name"] for request in batch[0]["requests"]], ["Alice"])
        self.assertIn("Bot is not present in the world", messages(self.manage("result", "#miners")))

    def test_a_plain_group_input_asks_the_world_for_no_sight(self):
        for bot in self.control.bots.values():
            bot["inputs"] = {"actions": {"jump": {"job": 7}}}
        self.service.execute(["#miners", "jump", "continuous"])
        self.service.execute(["#miners", "use", "continuous"])
        self.service.execute(["#miners", "attack", "stop"])
        self.assertEqual(self.world.sights, [])

    def test_a_group_attack_without_a_target_goes_with_what_each_member_sees(self):
        # #306 B3: a single one too, in the one batch and with one world call.
        for bot in self.control.bots.values():
            bot["inputs"] = {"actions": {"attack": {"job": 7}}}
        self.world.visible = ["9", "12"]
        members = list(self.store.get("miners").members)
        for arguments, repeats in ((["attack"], False), (["attack", "continuous"], True)):
            with self.subTest(arguments=arguments):
                self.control.calls.clear()
                self.world.sights.clear()
                result = self.service.execute(["#miners", *arguments])
                self.assertIn("accepted 2, failed 0", messages(result))
                self.assertEqual(self.world.sights, [members])
                batch = [parameters for operation, parameters in self.control.calls if operation == "groupInputBatch"]
                self.assertEqual(len(batch), 1)
                self.assertEqual([(request["method"], request["params"].get("target"), request["params"]["visible"])
                                  for request in batch[0]["requests"]], [("action", None, ["9", "12"])] * 2)
                self.world.sights.clear()
                self.service.poll_inputs(lambda _: True)
                # Only a repeat is followed by the poll, with one world call for the two members.
                self.assertEqual([sorted(identities) for identities in self.world.sights],
                                 [sorted(members)] if repeats else [])

    def test_a_revoke_ends_the_input_a_group_command_started_on_every_member(self):
        from endbot_core.commands import ENTITY_WATCH_POLLS

        steve = Principal("player", name="Steve", xuid="2535400000000001",
                          player_id="0000000a-0000-4000-8000-00000000000b")
        running = {}

        def request(operation, original=self.control.request, **parameters):
            name = parameters.get("name")
            if operation == "action":
                if parameters["mode"] == "stop":
                    running.pop(name, None)
                else:
                    running[name] = len(running) + 1
            if operation in {"action", "status"} and name in self.control.bots:
                self.control.bots[name]["inputs"] = {"actions": (
                    {"jump": {"job": running[name]}} if name in running else {})}
            return original(operation, **parameters)

        self.control.request = request
        self.assertIn("accepted 2, failed 0", messages(self.service.execute(["#miners", "jump", "continuous"], steve)))
        self.assertEqual(sorted(running), ["Alice", "Bob"])
        notices = [notice for _ in range(ENTITY_WATCH_POLLS) for notice in self.service.poll_inputs(lambda _: False)]
        self.assertEqual(sorted(strip_colors(line) for notice in notices for line in render(notice, "chat")),
                         ["Endbot: Alice: jump stopped: control permission revoked",
                          "Endbot: Bob: jump stopped: control permission revoked"])
        self.assertEqual(running, {})

    def test_revocation_or_shutdown_during_preparation_prevents_all_inputs(self):
        original = self.world.look_at
        for cancel in (lambda: setattr(self, "allowed", False), self.service.cancel_groups):
            self.allowed, self.service._groups_open = True, True
            self.control.calls.clear()
            def look_at(*args, cancel=cancel):
                cancel()
                return original(*args)
            self.world.look_at = look_at
            result = self.service.execute(["#miners", "look", "at", "1", "64", "2"])
            self.assertIn("accepted 0, failed 0, not run 2", messages(result))
            self.assertFalse(any(op == "groupInputBatch" for op, _ in self.control.calls))

    def test_missing_member_is_reported_in_order_and_does_not_retarget_by_name(self):
        del self.control.bots["Alice"]
        result = self.service.execute(["#miners", "jump"])
        self.assertIn("missing Bot profile 1", messages(result))
        self.assertIn("Bob: accepted - jump once requested", messages(self.manage("result", "#miners")))
        batch = next(p for op, p in self.control.calls if op == "groupInputBatch")
        self.assertEqual(len(batch["requests"]), 1)

    def test_old_group_runtime_cannot_fall_back_to_staggered_inputs(self):
        original = self.control.request
        self.control.request = lambda op, **p: ({"identityPinnedRequests": True} if op == "capabilities"
                                                 else original(op, **p))
        result = self.service.execute(["#miners", "jump"])
        self.assertIn("not run 2", messages(result))
        self.assertIn("matching updated Endbot runtime", messages(self.manage("result", "#miners")))
        self.assertEqual(self.control.calls, [])

    def test_batched_inputs_keep_the_controllers_reply_language(self):
        result = self.service.execute(["#miners", "jump"], SimpleNamespace(language="ja"))
        self.assertIn("受付 2, 失敗 0", messages(result))
        self.assertTrue(all("accepted" in strip_colors(line) for line in result.log_messages))
        details = self.service.execute_group(["result", "#miners"], SimpleNamespace(language="ja"))
        self.assertIn("Alice: 受付 - jump once を要求しました", messages(details))

    def test_delete_only_removes_the_group_and_shutdown_prevents_further_work(self):
        self.manage("delete", "#miners")
        self.assertEqual(set(self.control.bots), {"Alice", "Bob", "Carol"})
        self.service.cancel_groups()
        result = self.manage("create", "#miners")
        self.assertIn("command canceled", messages(result))
        self.assertEqual(self.store.groups, ())

    def test_old_runtime_is_rejected_before_any_bot_operation(self):
        self.control.request = lambda *args, **kwargs: {"identityPinnedRequests": False}
        result = self.service.execute(["#miners", "stop"])
        self.assertIn("not run 2", messages(result))
        self.assertIn("matching updated Endbot runtime", messages(self.manage("result", "#miners")))
        self.assertEqual(self.control.calls, [])

    def test_list_scopes_to_members_and_existing_saved_groups_need_no_migration(self):
        self.service.groups = GroupStore(self.store.path)
        self.assertEqual(messages(self.manage("list")), "Endbot: #miners (2)")
        result = messages(self.manage("list", "#MINERS"))
        self.assertIn("#miners[1]: Alice", result)
        self.assertIn("#miners[2]: Bob", result)
        self.assertEqual([row["name"] for row in json.loads(self.store.path.read_text())["groups"]], ["miners"])
        self.manage("create", "#empty")
        self.assertIn("#empty: no members", messages(self.manage("list", "#empty")))

    def test_unprefixed_or_indexed_group_arguments_and_members_are_rejected_without_effects(self):
        before = self.store.path.read_bytes()
        for command in (["create", "new"], ["delete", "miners"], ["list", "miners"],
                        ["add", "miners", "Carol"], ["remove", "miners", "Alice"],
                        ["list", "#miners[1]"], ["create", "##new"], ["create", "#"],
                        ["list", "#miners", "extra"]):
            with self.subTest(command=command):
                text = messages(self.manage(*command))
                self.assertTrue("Group syntax" in text or "Invalid group command" in text, text)
                self.assertEqual(self.store.path.read_bytes(), before)
        self.assertIn("Invalid group command", messages(self.manage("members", "#miners")))
        self.assertEqual(self.control.calls, [])

    def test_help_and_mutation_flow_use_the_same_prefixed_group_references(self):
        help_text = messages(self.manage("help"))
        self.assertIn("list [#group]", help_text)
        self.assertNotIn("members <", help_text)
        self.assertIn("remove: Alice", messages(self.manage("remove", "#miners", "Alice")))
        self.assertIn("add: Carol", messages(self.manage("add", "#miners", "Carol")))
        self.assertEqual([identity for _, identity in self.store.select("#miners")[1]],
                         [self.control.bots[name]["identityId"] for name in ("Bob", "Carol")])
        self.assertIn("group deleted; Bots retained", messages(self.manage("delete", "#miners")))
        self.assertIn("no groups", messages(self.manage("list")))


if __name__ == "__main__":
    unittest.main()
