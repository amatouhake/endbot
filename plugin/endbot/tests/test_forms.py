import json
import queue
import types
import unittest

from endbot_core import forms
from endbot_core.command_runner import AsyncCommandRunner
from endbot_core.commands import (
    BotCommandService,
    CommandResult,
    CommandSyntaxError,
    parse_command,
    strip_colors,
)
from endbot_core.i18n import JA, tr
from endbot_core.menu_views import menu_view
from endbot_core.principal import Principal
from plain_service import PlainCommandService
from test_command_service import FakeControl, FakeWorld

from endstone_endbot.dispatch import ServerThreadBridge
from endstone_endbot.form_adapter import FormPresenter

ONLINE = {
    "identityId": "00000000-0000-4000-8000-000000000001",
    "name": "Alice",
    "desiredState": "online",
    "connectionState": "online",
    "chunkRadius": 12,
    "chunkRadiusSource": "bot",
}
OBSERVED = {"dimension": "Overworld", "x": 1.0, "y": 64.0, "z": 2.0, "yaw": 91.0, "pitch": -12.0}


def buttons(screen, depth=1):
    """Buttons of a screen and (by default) of its category screens, by text."""
    result = {}
    for item in screen.items:
        if not isinstance(item, forms.Button):
            continue
        if depth and isinstance(item.action, forms.Show) and isinstance(item.action.screen, forms.ActionScreen):
            result.update(buttons(item.action.screen, depth - 1))
        else:
            result[item.text] = item.action
    return result


def at(screen, *path):
    """Follow button texts through Show actions to a nested screen."""
    for text in path:
        screen = next(item.action.screen for item in screen.items if getattr(item, "text", None) == text)
    return screen


def submit(screen, *values):
    return forms.modal_commands(screen, json.dumps(list(values)))


class ScreenTests(unittest.TestCase):
    def online_screen(self, caller="Steve", players=("Steve", "Alice", "Some Name")):
        view = forms.BotView("Alice", "Alice: online", ONLINE, OBSERVED)
        return forms.bot_screen(view, caller, players)

    def test_bot_list_shows_online_bots_and_hides_offline_ones_behind_a_button(self):
        screen = forms.bot_list_screen(
            forms.BotListView(
                (
                    {"name": "Bob", "connectionState": "offline"},
                    {"name": "Zed", "connectionState": "online"},
                    {"name": "Alice", "connectionState": "online"},
                    {"name": "Cy", "connectionState": "failed"},
                    {"name": "Dee", "connectionState": "offline"},
                )
            )
        )
        self.assertEqual(
            [strip_colors(i.text) for i in screen.items],
            ["Alice", "Zed", "FAIL · Cy", "Offline (2)...", "+ New Bot here", "Manage groups..."],
        )
        actions = buttons(screen)
        self.assertEqual(actions["Alice"], forms.Run((("Alice", "menu"),)))
        self.assertEqual(actions["Bob"], forms.Run((("Bob", "menu"),)))
        self.assertEqual(actions["Manage groups..."], forms.Run((("menu",),), command="botgroup"))
        offline = next(i.action.screen for i in screen.items if i.text.startswith("Offline"))
        self.assertEqual([i.text for i in offline.items], ["Bob", "Dee", "Back to Bot list"])
        self.assertEqual(submit(actions["+ New Bot here"].screen, " Carol "), (("Carol", "spawn"),))
        empty = forms.bot_list_screen(forms.BotListView(()))
        self.assertIn("No Bot profiles", empty.content)
        self.assertEqual([i.text for i in empty.items], ["+ New Bot here", "Manage groups..."])

    def test_group_targets_come_before_creation_and_other_commands(self):
        guard = object()
        screen = forms.bot_list_screen(
            forms.BotListView(
                ({"name": "Alice", "connectionState": "online"},),
                groups=(forms.GroupTarget("miners", 3, guard),),
                scripting=True,
            )
        )
        self.assertEqual(
            [getattr(item, "text", None) for item in screen.items],
            ["Alice", "#miners (3)", "+ New Bot here", "Manage groups...", "Scripts..."],
        )
        self.assertEqual(screen.items[1].action, forms.Run((("#miners", "menu"),), guard=guard))
        self.assertEqual(screen.items[-1].action, forms.Run((("menu",),), command="botscript"))

    def test_a_form_without_controls_accepts_an_empty_submission(self):
        screen = forms.ModalScreen("Run", (), lambda values: (("run", "plain"),))
        for response in (None, "", "[]"):
            with self.subTest(response=response):
                self.assertEqual(forms.modal_commands(screen, response), (("run", "plain"),))

    def test_main_screen_groups_actions_like_the_game_controls(self):
        screen = self.online_screen()
        self.assertEqual(
            [item.text for item in screen.items],
            [
                "Stop everything",
                "Movement...",
                "Look...",
                "Teleport...",
                "Gameplay...",
                "Inventory...",
                "Bot...",
                "Back to Bot list",
            ],
        )
        for item in screen.items:
            if isinstance(item.action, forms.Show) and isinstance(item.action.screen, forms.ActionScreen):
                self.assertLessEqual(len(item.action.screen.items), 9)
                self.assertEqual(item.action.screen.items[-1].text, "Back to Bot")

    def test_long_bot_names_keep_state_first_on_one_line(self):
        name = "RakNetTest1234567"
        screen = forms.bot_list_screen(forms.BotListView(({"name": name, "connectionState": "reconnecting"},)))
        self.assertEqual(strip_colors(screen.items[0].text), f"RETRY · {name}")
        self.assertNotIn("\n", screen.items[0].text)

    def test_offline_bot_offers_only_connection_and_radius(self):
        view = forms.BotView("Bob", "Bob: offline", {**ONLINE, "name": "Bob", "connectionState": "offline"})
        screen = forms.bot_screen(view, "Steve")
        self.assertEqual(strip_colors(screen.content), "offline · chunk radius 12")
        actions = buttons(screen)
        self.assertEqual(actions["Resume (where it was)"], forms.Run((("Bob", "resume"),)))
        self.assertEqual(actions["Spawn here"], forms.Run((("Bob", "spawn"),)))
        self.assertNotIn("Forward", actions)
        self.assertIn("Despawn...", actions)
        self.assertEqual(actions["Back to Bot list"], forms.Run((("menu",),)))
        self.assertFalse(any(isinstance(item, forms.Header) for item in screen.items))

    def test_online_bot_screen_shows_status_and_command_backed_buttons(self):
        screen = self.online_screen()
        self.assertEqual(strip_colors(screen.content), "online · Overworld 1.0 64.0 2.0")
        actions = buttons(screen)
        self.assertEqual(actions["Stop everything"], forms.Run((("Alice", "stop"),)))
        self.assertEqual(
            [item.text for item in at(screen, "Movement...").items],
            ["Move...", "Go to...", "Jump...", "Sprint / sneak...", "Back to Bot"],
        )
        self.assertEqual(actions["Reconnect"], forms.Run((("Alice", "reconnect"),)))
        confirm = actions["Despawn..."].screen
        self.assertEqual(confirm.action, forms.Run((("Alice", "despawn"),)))
        self.assertEqual(
            [item.text for item in at(screen, "Gameplay...").items],
            ["Attack...", "Use item...", "Destroy blocks...", "Interact...", "Interact with entity...", "Dismount",
             "Look around...", "Back to Bot"],
        )
        profile = at(screen, "Bot...", "Profile...")
        self.assertIn("Rename...", buttons(profile))
        self.assertIn("Forget...", buttons(profile))

    def test_full_status_stays_under_bot_and_hotbar_defaults_to_current_slot(self):
        view = forms.BotView("Alice", "full status and radius details", {**ONLINE, "selectedHotbarSlot": 9}, OBSERVED)
        screen = forms.bot_screen(view, "Steve")
        connection = next(item.action.screen for item in screen.items if item.text == "Bot...")
        self.assertEqual(connection.content, view.summary)
        self.assertEqual(buttons(screen)["Hotbar slot..."].screen.controls[0].default_index, 8)

    def test_inventory_listing_runs_the_same_command_for_bot_and_group(self):
        for name in ("Alice", "#miners", "#miners[1]"):
            for lang, label in (("en", "List inventory"), ("ja", "持ち物を表示")):
                view = forms.BotView(name, "summary", ONLINE, OBSERVED)
                screen = forms.bot_screen(view, "Steve", lang=lang)
                # Category wording is resolved through the same catalog as the label.
                category = tr(lang, "Inventory...")
                inventory = at(screen, category)
                self.assertEqual(buttons(inventory)[label], forms.Run(((name, "inventory"),)))

    def test_teleport_targets_quote_player_names_for_the_command_tokenizer(self):
        actions = buttons(self.online_screen(caller="Some Name"))
        (to_me,) = actions["Teleport to me"].commands
        self.assertEqual(parse_command(list(to_me)).parameters, {"target": "Some Name"})
        modal = actions["Teleport..."].screen
        destinations = modal.controls[0].options
        self.assertEqual(destinations, ("Steve", "Some Name", forms.TELEPORT_COORDINATES))
        (command,) = submit(modal, 1, "", 0)
        self.assertEqual(parse_command(list(command)).parameters, {"target": "Some Name"})
        (command,) = submit(modal, 2, " 10 ~ -3 ", 0)
        self.assertEqual(command, ("Alice", "tp", "10", "~", "-3"))

    def test_the_spawn_and_teleport_forms_name_a_dimension_for_coordinates(self):
        for modal, start in ((forms.teleport_modal("Alice", ("Steve",)), ("Alice", "tp")),
                             (forms.spawn_at_modal("Alice", "en", ("Steve",)), ("Alice", "spawn", "at"))):
            with self.subTest(command=start[1]):
                dimension = modal.controls[-1]
                self.assertEqual(dimension.options, ("Not specified", "Overworld", "Nether", "The End"))
                self.assertEqual(dimension.default_index, 0)
                # The first choice, "Not specified", writes no `in <dimension>`: what the form always wrote.
                self.assertEqual(submit(modal, 1, "1 64 2", 0), ((*start, "1", "64", "2"),))
                for index, word in ((1, "overworld"), (2, "nether"), (3, "the_end")):
                    (command,) = submit(modal, 1, "1 64 2", index)
                    self.assertEqual(command, (*start, "1", "64", "2", "in", word))
                    self.assertEqual(parse_command(list(command)).parameters["dimension"], word)
                # A player is where they are, so the choice is not written.
                self.assertEqual(submit(modal, 0, "~ ~ ~", 2), ((*start, "Steve"),))
                with self.assertRaises(forms.FormResponseError):
                    submit(modal, 1, "1 64 2", 4)
        group = forms.spawn_at_modal("#miners")
        self.assertEqual(submit(group, "1 64 2", 3), (("#miners", "spawn", "at", "1", "64", "2", "in", "the_end"),))
        # In Japanese the first choice has its own words and still writes nothing.
        for modal, start in ((forms.teleport_modal("Alice", ("Steve",), "ja"), ("Alice", "tp")),
                             (forms.spawn_at_modal("Alice", "ja", ("Steve",)), ("Alice", "spawn", "at"))):
            with self.subTest(command=start[1], lang="ja"):
                self.assertEqual(modal.controls[-1].options[0], "指定しない")
                self.assertEqual(submit(modal, 1, "1 64 2", 0), ((*start, "1", "64", "2"),))

    def test_only_the_owner_is_offered_the_visibility_of_a_bot(self):
        def profile(owned):
            view = forms.BotView("Alice", "Alice: online", ONLINE, OBSERVED, owned=owned)
            return buttons(at(forms.bot_screen(view, "Steve"), "Bot...", "Profile..."))

        for owned in (None, {"owner": "Alex", "visibility": "shared", "own": False},
                      {"owner": None, "visibility": "shared", "own": False}):
            with self.subTest(owned=owned):
                self.assertEqual({"Make private", "Share with controllers"} & set(profile(owned)), set())
        mine = profile({"owner": "Steve", "visibility": "shared", "own": True})
        self.assertEqual(mine["Make private"].commands, (("Alice", "visibility", "private"),))
        self.assertNotIn("Share with controllers", mine)
        private = profile({"owner": "Steve", "visibility": "private", "own": True})
        self.assertEqual(private["Share with controllers"].commands, (("Alice", "visibility", "shared"),))
        for command in (*mine["Make private"].commands, *private["Share with controllers"].commands):
            self.assertEqual(parse_command(list(command)).operation, "visibility")

    def test_every_modal_produces_commands_the_parser_accepts(self):
        actions = buttons(self.online_screen())
        cases = [
            ("Look...", (90.0, -15.0, ""), [("Alice", "look", "90", "-15")]),
            ("Look...", (0, 0, "1 64 ~2"), [("Alice", "look", "at", "1", "64", "~2")]),
            ("Sprint / sneak...", (1, 2), [("Alice", "sprint", "on"), ("Alice", "sneak", "off")]),
            ("Sprint / sneak...", (0, 0), []),
            ("Hotbar slot...", (8,), [("Alice", "hotbar", "9")]),
            ("Selected one / stack...", (0,), [("Alice", "drop")]),
            ("Selected one / stack...", (1,), [("Alice", "drop", "stack")]),
            ("Chunk radius...", (False, 16.0), [("Alice", "radius", "16")]),
            ("Chunk radius...", (True, 16.0), [("Alice", "radius", "default")]),
            ("Spawn at...", (2, "~1 64 ~2", 0), [("Alice", "spawn", "at", "~1", "64", "~2")]),
            ("Spawn at...", (2, "1 64 2", 2), [("Alice", "spawn", "at", "1", "64", "2", "in", "nether")]),
            # A player is where they are: the dimension choice is for coordinates only.
            ("Spawn at...", (1, "~ ~ ~", 3), [("Alice", "spawn", "at", "'Some Name'")]),
            ("Interact with entity...", (" @Cow ",), [("Alice", "interact", "@cow")]),
        ]
        actions.update(buttons(forms.drop_screen("Alice")))
        for button, values, expected in cases:
            with self.subTest(button=button, values=values):
                commands = submit(actions[button].screen, *values)
                self.assertEqual([tuple(command) for command in commands], expected)
                for command in commands:
                    parse_command(list(command))

    def test_profile_forms_mirror_rename_and_forget_without_broadcast(self):
        actions = buttons(at(self.online_screen(), "Bot...", "Profile..."))
        self.assertEqual(submit(actions["Rename..."].screen, "Alicia"), (("Alice", "rename", "Alicia"),))
        self.assertEqual(actions["Forget..."].screen.action.commands, (("Alice", "forget"),))

    def test_action_forms_mirror_command_modes_and_clauses(self):
        screen = self.online_screen()
        jump = at(screen, "Movement...", "Jump...")
        self.assertEqual(
            [item.text for item in jump.items], ["once", "continuous...", "interval...", "stop", "Back to Bot"]
        )
        use = at(screen, "Gameplay...", "Use item...")
        self.assertEqual(
            [item.text for item in use.items],
            ["once...", "continuous...", "interval...", "for...", "stop", "Back to Bot"],
        )
        destroy = at(screen, "Gameplay...", "Destroy blocks...")
        self.assertEqual(
            [item.text for item in destroy.items],
            ["Crosshair...", "x y z...", "<block type>...", "stop", "Back to Bot"],
        )
        attack = at(screen, "Gameplay...", "Attack...")
        self.assertEqual(
            [item.text for item in attack.items],
            ["Crosshair...", "@<entity>...", "stop", "Back to Bot"],
        )
        interact = at(screen, "Gameplay...", "Interact...")
        self.assertEqual(
            [item.text for item in interact.items],
            ["Crosshair...", "x y z...", "<block type>...", "@<entity>...", "stop", "Back to Bot"],
        )
        immediate = [
            (jump, "once", ("Alice", "jump", "once")),
            (jump, "stop", ("Alice", "jump", "stop")),
            (attack, "stop", ("Alice", "attack", "stop")),
            (interact, "stop", ("Alice", "interact", "stop")),
            (use, "stop", ("Alice", "use", "stop")),
            (destroy, "stop", ("Alice", "destroy", "stop")),
        ]
        for parent, text, command in immediate:
            with self.subTest(text=text, command=command):
                self.assertEqual(buttons(parent, 0)[text], forms.Run((command,)))
        forms_cases = [
            (("Movement...", "Move..."), (0, ""), ("Alice", "move", "forward")),
            (("Movement...", "Move..."), (1, " 40 "), ("Alice", "move", "backward", "for", "40")),
            (("Movement...", "Move..."), (4, ""), ("Alice", "move", "stop")),
            (("Movement...", "Go to..."), (0, ""), ("Alice", "goto", "Steve")),
            (("Movement...", "Go to..."), (1, ""), ("Alice", "goto", "'Some Name'")),
            (("Movement...", "Go to..."), (2, " 10 ~ -3 "), ("Alice", "goto", "10", "~", "-3")),
            (("Movement...", "Jump...", "continuous..."), ("", ""), ("Alice", "jump", "continuous")),
            (("Movement...", "Jump...", "continuous..."), ("100", ""), ("Alice", "jump", "continuous", "for", "100")),
            (("Movement...", "Jump...", "continuous..."), ("", "3"), ("Alice", "jump", "continuous", "count", "3")),
            (
                ("Movement...", "Jump...", "interval..."),
                ("20", "100", ""),
                ("Alice", "jump", "interval", "20", "for", "100"),
            ),
            (
                ("Movement...", "Jump...", "interval..."),
                ("20", "", "5"),
                ("Alice", "jump", "interval", "20", "count", "5"),
            ),
            # attack, interact and destroy ask for the target first; the crosshair form holds the mode.
            (("Gameplay...", "Attack...", "Crosshair..."), (0, "", "", ""), ("Alice", "attack", "once")),
            (("Gameplay...", "Attack...", "Crosshair..."), (2, " 40 ", "", ""), ("Alice", "attack", "interval", "40")),
            (
                ("Gameplay...", "Attack...", "Crosshair..."),
                (1, "", "200", "10"),
                ("Alice", "attack", "continuous", "for", "200", "count", "10"),
            ),
            (("Gameplay...", "Interact...", "Crosshair..."), (0, "", "", ""), ("Alice", "interact", "once")),
            (("Gameplay...", "Interact...", "Crosshair..."), (1, "", "", ""), ("Alice", "interact", "continuous")),
            (
                ("Gameplay...", "Interact...", "Crosshair..."),
                (1, "", "", "4"),
                ("Alice", "interact", "continuous", "count", "4"),
            ),
            (
                ("Gameplay...", "Interact...", "Crosshair..."),
                (2, "10", "200", "4"),
                ("Alice", "interact", "interval", "10", "for", "200", "count", "4"),
            ),
            (("Gameplay...", "Use item...", "once..."), ("",), ("Alice", "use", "once")),
            (("Gameplay...", "Use item...", "once..."), ("30",), ("Alice", "use", "once", "hold", "30")),
            (("Gameplay...", "Use item...", "continuous..."), ("", "", ""), ("Alice", "use", "continuous")),
            (
                ("Gameplay...", "Use item...", "continuous..."),
                ("25", "200", ""),
                ("Alice", "use", "continuous", "hold", "25", "for", "200"),
            ),
            (
                ("Gameplay...", "Use item...", "interval..."),
                ("30", "20", "80", ""),
                ("Alice", "use", "interval", "30", "hold", "20", "for", "80"),
            ),
            (("Gameplay...", "Use item...", "for..."), ("40",), ("Alice", "use", "for", "40")),
            (("Gameplay...", "Destroy blocks...", "Crosshair..."), (0, "", "", "", ""), ("Alice", "destroy", "once")),
            (
                ("Gameplay...", "Destroy blocks...", "Crosshair..."),
                (1, "", "", "", ""),
                ("Alice", "destroy", "continuous"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "Crosshair..."),
                (1, "200", "", "", ""),
                ("Alice", "destroy", "continuous", "for", "200"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "Crosshair..."),
                (1, "", "64", "", ""),
                ("Alice", "destroy", "continuous", "count", "64"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "Crosshair..."),
                (1, "200", "64", "", ""),
                ("Alice", "destroy", "continuous", "for", "200", "count", "64"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "Crosshair..."),
                (1, "", "20", " 6 ", "~ ~-1 ~"),
                ("Alice", "destroy", "continuous", "count", "20", "within", "6", "except", "~", "~-1", "~"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "x y z..."),
                ("~ ~-1 ~", 0),
                ("Alice", "destroy", "~", "~-1", "~"),
            ),
            (
                ("Gameplay...", "Destroy blocks...", "x y z..."),
                ("1 64 2", 2),
                ("Alice", "destroy", "1", "64", "2", "up"),
            ),
        ]
        for path, values, expected in forms_cases:
            with self.subTest(path=path, values=values):
                (command,) = submit(at(screen, *path), *values)
                self.assertEqual(tuple(command), expected)
                parse_command(list(command))
        for path, values in (
            (("Movement...", "Jump...", "interval..."), (" ", "", "")),
            (("Gameplay...", "Use item...", "for..."), ("",)),
        ):
            with self.subTest(path=path), self.assertRaisesRegex(forms.FormResponseError, "enter"):
                submit(at(screen, *path), *values)

    def test_use_counts_presses_and_optional_fields_start_blank(self):
        screen = self.online_screen()
        held = at(screen, "Gameplay...", "Use item...", "continuous...")
        pressed = at(screen, "Gameplay...", "Use item...", "interval...")
        self.assertEqual(held.controls[-1].label, forms.HELD_PRESSES_FIELD)
        self.assertEqual(pressed.controls[-1].label, forms.PRESSES_FIELD)
        self.assertEqual(len(held.controls), 3)
        self.assertEqual(len(pressed.controls), 4)
        self.assertEqual(submit(held, "30", "", "3"), (("Alice", "use", "continuous", "hold", "30", "count", "3"),))
        self.assertEqual(submit(pressed, "40", "", "", "5"), (("Alice", "use", "interval", "40", "count", "5"),))
        for argv in (("use", "continuous", "hold", "30", "count", "3"), ("use", "interval", "40", "count", "5")):
            parse_command(["Alice", *argv])
        with self.assertRaisesRegex(CommandSyntaxError, "needs hold or interval"):
            parse_command(["Alice", "use", "continuous", "count", "3"])
        # An attack counts hits on an entity; its count field says so, and interact's still counts times.
        for path, label in ((("Attack...", "Crosshair..."), forms.HITS_FIELD),
                            (("Attack...", "@<entity>..."), forms.HITS_FIELD),
                            (("Interact...", "Crosshair..."), forms.TIMES_FIELD),
                            (("Interact...", "@<entity>..."), forms.TIMES_FIELD)):
            self.assertEqual(at(screen, "Gameplay...", *path).controls[-1].label, label, path)
        continuous = at(screen, "Movement...", "Jump...", "continuous...")
        self.assertEqual([control.label for control in continuous.controls],
                         [tr("en", forms.FOR_FIELD, ticks=forms.TICKS), forms.TIMES_FIELD])
        self.assertEqual([control.default_value for control in continuous.controls], ["", ""])
        for path in (("Attack...", "Crosshair..."), ("Interact...", "Crosshair..."),
                     ("Destroy blocks...", "Crosshair..."), ("Attack...", "@<entity>..."),
                     ("Interact...", "x y z..."), ("Interact...", "<block type>..."),
                     ("Interact...", "@<entity>..."), ("Destroy blocks...", "<block type>...")):
            modal = at(screen, "Gameplay...", *path)
            optional = [control for control in modal.controls[1:] if isinstance(control, forms.TextInput)]
            self.assertEqual([control.default_value for control in optional], [""] * len(optional), path)

    def test_target_forms_build_every_typed_target_and_repeat(self):
        screen = self.online_screen()
        once, continuous, interval = 0, 1, 2
        cases = [
            # interact <x> <y> <z> [face]: automatic leaves the face out, as destroy's form does.
            (("Interact...", "x y z..."), ("1 64 2", 0, once, "", "", ""), "interact 1 64 2 once"),
            (("Interact...", "x y z..."), ("1 64 2", 2, once, "", "", ""), "interact 1 64 2 up once"),
            (("Interact...", "x y z..."), ("~ ~-1 ~", 0, continuous, "", "", ""), "interact ~ ~-1 ~ continuous"),
            (("Interact...", "x y z..."), ("~ ~-1 ~", 1, continuous, "", "100", "8"),
             "interact ~ ~-1 ~ down continuous for 100 count 8"),
            (("Interact...", "x y z..."), ("1 64 2", 0, interval, " 10 ", "", "3"),
             "interact 1 64 2 interval 10 count 3"),
            # interact <block type> [within <area>] [except <area>]
            (("Interact...", "<block type>..."), (" Lever ", once, "", "", "", "", ""), "interact lever once"),
            (("Interact...", "<block type>..."), ("oak_door", once, "", "", "", "3", "~ ~-1 ~"),
             "interact oak_door once within 3 except ~ ~-1 ~"),
            (("Interact...", "<block type>..."), ("minecraft:lever", continuous, "", "", "5", "4 of 1 64 2", ""),
             "interact minecraft:lever continuous count 5 within 4 of 1 64 2"),
            (("Interact...", "<block type>..."), ("lever", interval, "20", "200", "", "0 60 0 4 70 4", "2"),
             "interact lever interval 20 for 200 within 0 60 0 4 70 4 except 2"),
            # A bare command word in the block type field stays a block type.
            (("Interact...", "<block type>..."), ("stop", once, "", "", "", "", ""),
             "interact minecraft:stop once"),
            # interact @<type|id|nearest> and attack @<type|id|nearest>
            (("Interact...", "@<entity>..."), ("nearest", once, "", "", ""), "interact @nearest once"),
            (("Interact...", "@<entity>..."), ("Cow", continuous, "", "", "2"), "interact @cow continuous count 2"),
            (("Interact...", "@<entity>..."), ("@9", interval, "40", "400", ""), "interact @9 interval 40 for 400"),
            (("Attack...", "@<entity>..."), ("zombie", once, "", "", ""), "attack @zombie once"),
            (("Attack...", "@<entity>..."), ("nearest", continuous, "", "", ""), "attack @nearest continuous"),
            (("Attack...", "@<entity>..."), ("12", continuous, "", "600", "5"),
             "attack @12 continuous for 600 count 5"),
            (("Attack...", "@<entity>..."), ("minecraft:zombie", interval, "10", "", "20"),
             "attack @minecraft:zombie interval 10 count 20"),
            # destroy <block type> [once|continuous] [for <ticks>] [count <blocks>] [within <area>] [except <area>]
            (("Destroy blocks...", "<block type>..."), ("oak_log", once, "", "", "", ""), "destroy oak_log once"),
            (("Destroy blocks...", "<block type>..."), ("oak_log", once, "", "", "6", ""),
             "destroy oak_log once within 6"),
            (("Destroy blocks...", "<block type>..."), ("acacia_log", continuous, "", "20", "6", "~ ~-1 ~"),
             "destroy acacia_log continuous count 20 within 6 except ~ ~-1 ~"),
            (("Destroy blocks...", "<block type>..."), ("stone", continuous, "400", "", "", "1 64 2 3 66 4"),
             "destroy stone continuous for 400 except 1 64 2 3 66 4"),
            (("Destroy blocks...", "<block type>..."), ("count", continuous, "", "", "", ""),
             "destroy minecraft:count continuous"),
        ]
        for path, values, typed in cases:
            with self.subTest(typed=typed):
                (command,) = submit(at(screen, "Gameplay...", *path), *values)
                self.assertEqual(command, ("Alice", *typed.split()))
                parse_command(list(command))
        # A form and the shortest typed command mean the same thing.
        same = [
            ("interact 1 64 2 once", "interact 1 64 2"),
            ("interact oak_door once within 3 except ~ ~-1 ~", "interact oak_door within 3 except ~ ~-1 ~"),
            ("interact minecraft:lever continuous count 5 within 4 of 1 64 2",
             "interact lever within 4 of 1 64 2 count 5"),
            ("interact @nearest once", "interact @nearest"),
            ("attack @12 continuous for 600 count 5", "attack @12 for 600 count 5"),
            ("destroy oak_log once within 6", "destroy oak_log within 6"),
            ("destroy acacia_log continuous count 20 within 6 except ~ ~-1 ~",
             "destroy acacia_log within 6 except ~ ~-1 ~ count 20"),
            ("destroy continuous count 20 within 6 except ~ ~-1 ~", "destroy count 20 within 6 except ~ ~-1 ~"),
        ]
        for built, typed in same:
            with self.subTest(built=built):
                self.assertEqual(parse_command(["Alice", *built.split()]), parse_command(["Alice", *typed.split()]))

    def test_target_forms_leave_contradictions_to_the_parser(self):
        screen = self.online_screen()
        once, continuous, interval = 0, 1, 2
        # The mode stays in the command, so once with a limit or a stray interval is refused, never guessed.
        refused = [
            (("Interact...", "x y z..."), ("1 64 2", 0, once, "", "100", "")),
            (("Interact...", "x y z..."), ("1 64 2", 0, once, "", "", "3")),
            (("Interact...", "x y z..."), ("1 64 2", 0, continuous, "20", "", "")),
            (("Interact...", "<block type>..."), ("lever", once, "", "", "3", "", "")),
            (("Interact...", "<block type>..."), ("lever", once, "", "", "", "6 7", "")),
            (("Interact...", "@<entity>..."), ("cow", once, "", "100", "")),
            (("Attack...", "@<entity>..."), ("cow", once, "", "", "3")),
            (("Attack...", "@<entity>..."), ("cow", continuous, "20", "", "")),
            (("Destroy blocks...", "<block type>..."), ("oak_log", once, "100", "", "", "")),
            (("Destroy blocks...", "<block type>..."), ("oak_log", once, "", "5", "", "")),
            (("Destroy blocks...", "<block type>..."), ("oak_log", continuous, "", "", "64", "")),
            (("Destroy blocks...", "Crosshair..."), (1, "", "", "", "1 2")),
            # An area at the crosshair narrows continuous only; its label says so and the parser refuses once.
            (("Destroy blocks...", "Crosshair..."), (0, "", "", "6", "")),
            (("Attack...", "Crosshair..."), (0, "", "100", "")),
            (("Interact...", "Crosshair..."), (1, "20", "", "")),
        ]
        for path, values in refused:
            with self.subTest(path=path, values=values):
                (command,) = submit(at(screen, "Gameplay...", *path), *values)
                with self.assertRaises(CommandSyntaxError):
                    parse_command(list(command))
        rejected = [
            (("Interact...", "x y z..."), ("1 64 2", 0, interval, " ", "", ""), "enter"),
            (("Interact...", "x y z..."), ("1 64", 0, once, "", "", ""), "three coordinates"),
            (("Interact...", "x y z..."), ("1 64 2", 7, once, "", "", ""), "not understood"),
            (("Interact...", "x y z..."), ("1 64 2", 0, 3, "", "", ""), "not understood"),
            (("Interact...", "<block type>..."), ("oak door", once, "", "", "", "", ""), "Enter one block type"),
            (("Interact...", "<block type>..."), ("", once, "", "", "", "", ""), "Enter one block type"),
            (("Interact...", "@<entity>..."), ("cow pig", once, "", "", ""), "Enter one entity"),
            (("Attack...", "@<entity>..."), ("cow", interval, "", "", ""), "enter"),
            (("Destroy blocks...", "<block type>..."), ("oak_log", interval, "", "", "", ""), "not understood"),
            (("Destroy blocks...", "<block type>..."), ("@cow", once, "", "", "", ""), "Enter one block type"),
        ]
        for path, values, message in rejected:
            with self.subTest(path=path, values=values), self.assertRaisesRegex(forms.FormResponseError, message):
                submit(at(screen, "Gameplay...", *path), *values)

    def test_group_counts_are_labelled_per_bot(self):
        screen = forms.bot_screen(forms.BotView("#miners", "summary", ONLINE, OBSERVED), "Steve")
        for path, label in (
            (("Movement...", "Jump...", "continuous..."), "count <n> (optional; per Bot)"),
            (("Gameplay...", "Attack...", "Crosshair..."), forms.GROUP_HITS_FIELD),
            (("Gameplay...", "Attack...", "@<entity>..."), forms.GROUP_HITS_FIELD),
            (("Gameplay...", "Interact...", "Crosshair..."), "count <n> (optional; per Bot)"),
            (("Gameplay...", "Interact...", "<block type>..."), "count <n> (optional; per Bot)"),
            (("Gameplay...", "Destroy blocks...", "Crosshair..."), "count <blocks> (optional; per Bot)"),
            (("Gameplay...", "Destroy blocks...", "<block type>..."), "count <blocks> (optional; per Bot)"),
        ):
            with self.subTest(path=path):
                self.assertIn(label, [control.label for control in at(screen, *path).controls])
        (command,) = submit(at(screen, "Gameplay...", "Interact...", "@<entity>..."), "cow", 1, "", "", "2")
        self.assertEqual(command, ("#miners", "interact", "@cow", "continuous", "count", "2"))
        parse_command(list(command))

    def test_new_labels_are_translated_and_command_words_stay_english(self):
        # test_i18n scans the plugin sources only, so the labels these forms add are checked here.
        for template in (forms.TIMES_FIELD, forms.MODE_INTERVAL_FIELD, forms.WITHIN_FIELD, forms.EXCEPT_FIELD,
                         "count <n> (optional; per Bot)", "count <blocks> (optional; per Bot)", "Interact...",
                         forms.TARGET_CONTENT, forms.CROSSHAIR_BUTTON, forms.CROSSHAIR_WITHIN_FIELD,
                         forms.CROSSHAIR_EXCEPT_FIELD, forms.HITS_FIELD, forms.GROUP_HITS_FIELD):
            self.assertIn(template, JA)
        for name in ("Alice", "#miners"):
            english, japanese = (
                forms.bot_screen(forms.BotView(name, "summary", ONLINE, OBSERVED), "Steve", lang=lang)
                for lang in ("en", "ja")
            )
            gameplay = tr("ja", "Gameplay...")
            for category, path in (
                ("Interact...", ("Crosshair...",)), ("Interact...", ("x y z...",)),
                ("Interact...", ("<block type>...",)), ("Interact...", ("@<entity>...",)),
                ("Attack...", ("Crosshair...",)), ("Attack...", ("@<entity>...",)),
                ("Destroy blocks...", ("Crosshair...",)), ("Destroy blocks...", ("<block type>...",)),
            ):
                with self.subTest(name=name, category=category, path=path):
                    plain = at(english, "Gameplay...", category, *path)
                    translated = at(japanese, gameplay, tr("ja", category), *(tr("ja", step) for step in path))
                    self.assertEqual(translated.title, plain.title)
                    for ours, theirs in zip(translated.controls, plain.controls, strict=True):
                        if isinstance(ours, forms.TextInput):
                            self.assertNotEqual(ours.label, theirs.label)
                        elif ours.label != "face":
                            # mode and its choices are the command words themselves.
                            self.assertEqual((ours.label, ours.options), ("mode", theirs.options))
        modal = forms.block_type_modal("Alice", "interact", "ja")
        self.assertEqual(
            [control.label for control in modal.controls],
            [
                "ブロックの種類",
                "mode",
                "interval <ticks> (mode が interval のときだけ。20 で 1 秒)",
                "for <ticks> (任意。20 で 1 秒。空欄なら止めるまで)",
                "count <n> (任意。その回数に達したら停止)",
                "within <area> (任意。r、r of x y z、x y z、x1 y1 z1 x2 y2 z2 のどれか。/bot help area を参照)",
                "except <area> (任意。書き方は同じ。その範囲のブロックを除く)",
            ],
        )
        self.assertEqual(forms.interact_modal("Alice", "ja").controls[1].options, ("自動", *forms.FACES))
        self.assertEqual(
            forms.modal_commands(forms.interact_modal("Alice", "ja"), '["1 2 3", 0, 0, "", "", ""]'),
            (("Alice", "interact", "1", "2", "3", "once"),),
        )

    def test_modal_defaults_reflect_current_bot_state(self):
        actions = buttons(self.online_screen())
        yaw, pitch, _ = actions["Look..."].screen.controls
        self.assertEqual((yaw.default_value, pitch.default_value), (91, -12))
        use_default, radius = actions["Chunk radius..."].screen.controls
        self.assertEqual((use_default.default_value, radius.default_value), (False, 12))

    def test_malformed_responses_are_rejected_without_commands(self):
        actions = buttons(self.online_screen())
        move = actions["Hotbar slot..."].screen
        destroy = at(self.online_screen(), "Gameplay...", "Destroy blocks...", "x y z...")
        for screen, response in (
            (move, None),
            (move, "not json"),
            (move, json.dumps({"0": 1})),
            (move, json.dumps([0, 1])),
            (move, json.dumps([9])),
            (move, json.dumps([-1])),
            (move, json.dumps([True])),
            (move, json.dumps([0.5])),
            (move, json.dumps(["0"])),
            (destroy, json.dumps(["1 2", 0])),
            (actions["Chunk radius..."].screen, json.dumps(["yes", 4])),
            (forms.spawn_modal(), json.dumps(["  "])),
        ):
            with self.subTest(response=response), self.assertRaises(forms.FormResponseError):
                forms.modal_commands(screen, response)


class ServiceMenuTests(unittest.TestCase):
    def setUp(self):
        self.control = FakeControl()
        self.control.bots["Alice"] = dict(ONLINE)
        self.world = FakeWorld()
        self.world.observe = lambda identity: OBSERVED
        self.service = PlainCommandService(self.control, self.world)
        self.player = Principal("player", player_id="11111111-2222-4333-8444-555555555555")

    def test_menu_is_player_only_and_needs_no_runtime_for_the_refusal(self):
        for service in (self.service, PlainCommandService()):
            for arguments in (["menu"], ["Alice", "menu"]):
                result = service.execute(arguments, Principal())
                self.assertEqual(result.messages, ("Endbot: menu is available only to players; use /bot help",))
                self.assertIsNone(result.view)

    def test_menu_outcomes_carry_runtime_data_and_the_status_reply(self):
        listing = self.service.execute(["menu"], self.player)
        self.assertEqual(listing.messages, ())
        # The service answers with data; the in-game UI layer builds the screen.
        self.assertIsNone(listing.view)
        self.assertEqual(listing.data, {"menu": "bots", "bots": [ONLINE]})
        self.assertEqual(menu_view(listing, self.player), forms.BotListView((ONLINE,)))
        self.assertEqual(menu_view(listing, self.player, scripting=True).scripting, True)
        # Players see the colored status reply in the form, exactly as in chat.
        colored = BotCommandService(self.control, self.world)
        bot = menu_view(colored.execute(["Alice", "MENU"], self.player), self.player)
        status = colored.execute(["Alice", "status"], self.player)
        self.assertEqual(bot.summary, status.message)
        self.assertNotEqual(strip_colors(bot.summary), bot.summary)
        self.assertEqual((bot.name, bot.observed), ("Alice", OBSERVED))
        self.assertIsNone(menu_view(status, self.player))

    def test_bare_bot_opens_list_for_players_and_help_for_console(self):
        self.assertEqual(menu_view(self.service.execute([], self.player), self.player), forms.BotListView((ONLINE,)))
        self.assertIn("Endbot help page 1", self.service.execute([], Principal()).message)

    def test_unknown_bot_menu_fails_like_any_command(self):
        result = self.service.execute(["Ghost", "menu"], self.player)
        self.assertIsNone(result.view)
        self.assertEqual(result.message, "Endbot: Ghost: menu failed: Bot Ghost does not exist")

    def test_menu_help_is_listed(self):
        self.assertIn("/bot menu - open the Bot control forms (players only)", self.service.execute(["help"]).messages)
        detail = self.service.execute(["help", "menu"]).messages
        self.assertIn("/bot <name> menu", detail)


class ScheduledCallbacks:
    def __init__(self):
        self.callbacks = queue.Queue()

    def schedule(self, callback):
        self.callbacks.put(callback)

    def run_next(self, timeout=1.0):
        self.callbacks.get(timeout=timeout)()


class DispatchViewTests(unittest.TestCase):
    def run_view(self, allowed, resolved=True):
        scheduled = ScheduledCallbacks()
        bridge = ServerThreadBridge(scheduled.schedule)
        self.addCleanup(bridge.close)
        view = forms.BotListView(())
        shown, checks, self.logged = [], iter(allowed), []
        player = types.SimpleNamespace(unique_id="11111111-2222-4333-8444-555555555555", location=object())
        sink = types.SimpleNamespace(write=lambda level, line: self.logged.append((level, line)))

        class Service:
            def execute(self, arguments, source):
                return CommandResult(True, view=view)

        runner = AsyncCommandRunner(
            Service(),
            bridge,
            lambda source: player if resolved else None,
            authorize=lambda source: next(checks),
            log_sink=sink,
            show_view=lambda target, value: shown.append((target, value)),
        )
        self.addCleanup(runner.close)
        runner.submit(["menu"], Principal("player", player_id=player.unique_id))
        scheduled.run_next()  # worker authorization
        scheduled.run_next()  # delivery
        return shown, player, view

    def test_view_is_shown_on_the_server_thread_after_authorization(self):
        shown, player, view = self.run_view([True, True])
        self.assertEqual(shown, [(player, view)])
        self.assertEqual(self.logged, [])

    def test_view_is_dropped_when_permission_is_revoked_before_delivery(self):
        shown, player, _ = self.run_view([True, False])
        self.assertEqual(shown, [])
        dropped = f"A BotListView form for player {player.unique_id} was dropped: not authorized at delivery"
        self.assertEqual(self.logged, [("warning", dropped)])

    def test_view_is_dropped_and_logged_when_the_sender_is_unresolved(self):
        shown, player, _ = self.run_view([True], resolved=False)
        self.assertEqual(shown, [])
        dropped = f"A BotListView form for player {player.unique_id} was dropped: sender unresolved"
        self.assertEqual(self.logged, [("warning", dropped)])


class FakeFormModule:
    """Records the endstone.form calls the presenter makes."""

    def __init__(self):
        module = self

        class Control:
            def __init__(self, *args, **kwargs):
                self.args, self.kwargs = args, kwargs

        class ActionForm(Control):
            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.items = []

            def add_header(self, text):
                self.items.append(("header", text, None))

            def add_button(self, text, on_click=None):
                self.items.append(("button", text, on_click))

        self.ActionForm = ActionForm
        for name in ("MessageForm", "ModalForm", "Dropdown", "Slider", "StepSlider", "Toggle", "TextInput", "Label"):
            setattr(module, name, type(name, (Control,), {}))


class FakePlayer:
    name = "Steve"

    def __init__(self):
        self.forms, self.messages = [], []

    def send_form(self, form):
        self.forms.append(form)

    def send_message(self, message):
        self.messages.append(message)


class PresenterTests(unittest.TestCase):
    def test_script_paste_view_routes_save_with_capability_and_does_not_echo_source(self):
        from endbot_core.script_forms import line_screen
        from endbot_core.script_store import Script

        submitted = []
        presenter = FormPresenter(lambda player, argv, **kwargs: submitted.append((argv, kwargs)),
                                  form_module=FakeFormModule())
        player = FakePlayer()
        screen = line_screen(Script("example", "params {}\n", "r1"), 0, 1)
        presenter.show_view(player, screen)
        # The context label, the line, the line below and the delete toggle.
        player.forms[-1].kwargs["on_submit"](player, json.dumps([None, "params {}", "log('test')", False]))
        self.assertEqual(submitted[0][0], ["save", "example", "params {}\nlog('test')\n"])
        self.assertEqual(submitted[0][1]["command"], "botscript")
        self.assertTrue(submitted[0][1]["group_guard"].edit)
        self.assertEqual(player.messages, [])

    def test_multiline_inputs_carry_the_ui_pack_marker_in_their_label(self):
        presenter = FormPresenter(lambda player, argv, **kwargs: None, form_module=FakeFormModule())
        screen = forms.ModalScreen("t", (forms.TextInput("one"), forms.TextInput("many", multiline=True)),
                                   lambda values: ())
        controls = presenter.render(screen).kwargs["controls"]
        self.assertEqual([control.args[0] for control in controls], ["one", forms.MULTILINE_MARKER + "many"])
        # The marker is formatting codes only, so a client without the pack shows the plain label.
        self.assertEqual(strip_colors(forms.MULTILINE_MARKER), "")

    def test_script_menus_echo_only_commands_a_player_could_type(self):
        from endbot_core.script_forms import run_screen, script_screen
        from endbot_core.script_store import Script

        presenter = FormPresenter(lambda player, argv, **kwargs: None, form_module=FakeFormModule())
        player = FakePlayer()
        script = Script("hop", "params {}\n", "r1")
        presenter.show_view(player, script_screen(script, "en", True))
        for kind, text, click in player.forms[-1].items:
            if kind == "button" and text in {"Run", "Stop runs", "Edit lines..."}:
                click(player)
        # Run and Edit lines only open forms; Stop runs is a real command.
        self.assertEqual([strip_colors(message) for message in player.messages], ["/botscript stop hop"])
        player.messages.clear()
        schema = [{"name": "name", "type": "string"}, {"name": "origin", "type": "pos"}]
        presenter.show_view(player, run_screen(script, schema, [], [], None))
        player.forms[-1].kwargs["on_submit"](player, json.dumps(["Alice", "1 64 2"]))
        self.assertEqual([strip_colors(message) for message in player.messages],
                         ['/botscript run hop name=Alice origin="1 64 2"'])

    def setUp(self):
        self.submitted = []
        self.presenter = FormPresenter(
            lambda player, argv, **_: self.submitted.append(argv), lambda: ("Steve", "Alice"), FakeFormModule()
        )
        self.player = FakePlayer()

    def bot_form(self):
        self.presenter.show_view(self.player, forms.BotView("Alice", "Alice: online", ONLINE, OBSERVED))
        form = self.player.forms[-1]
        clicks = {}

        # Only category buttons open ActionForms; do not invoke commands or
        # modal/confirmation buttons while collecting the nested callbacks.
        for kind, text, click in form.items:
            if kind != "button":
                continue
            if text in {"Movement...", "Teleport...", "Gameplay...", "Inventory...", "Bot..."}:
                click(self.player)
                for child_kind, child_text, child_click in self.player.forms[-1].items:
                    if child_kind == "button":
                        clicks[child_text] = child_click
            else:
                clicks[text] = click
        return form, clicks

    def test_buttons_submit_commands_or_open_screens(self):
        form, clicks = self.bot_form()
        self.assertEqual(strip_colors(form.kwargs["content"]), "online · Overworld 1.0 64.0 2.0")
        self.assertEqual(len(form.items), 8)
        clicks["Teleport to me"](self.player)
        clicks["Stop everything"](self.player)
        self.assertEqual(self.submitted, [["Alice", "tp", "Steve"], ["Alice", "stop"]])
        clicks["Hotbar slot..."](self.player)
        modal = self.player.forms[-1]
        self.assertEqual(type(modal).__name__, "ModalForm")
        self.assertEqual(modal.kwargs["submit_button"], "Select")
        self.submitted.clear()
        modal.kwargs["on_submit"](self.player, json.dumps([1]))
        self.assertEqual(self.submitted, [["Alice", "hotbar", "2"]])
        # Commands from forms echo their typed form; navigation does not.
        self.assertEqual(
            [strip_colors(message) for message in self.player.messages],
            ["/bot Alice tp Steve", "/bot Alice stop", "/bot Alice hotbar 2"],
        )
        clicks["Recipe..."](self.player)
        modal = self.player.forms[-1]
        self.assertEqual(type(modal).__name__, "ModalForm")
        self.submitted.clear()
        self.player.messages.clear()
        modal.kwargs["on_submit"](self.player, json.dumps(["Iron_Pickaxe"]))
        self.assertEqual(self.submitted, [["Alice", "recipe", "iron_pickaxe"]])
        self.assertEqual(strip_colors(self.player.messages[-1]), "/bot Alice recipe iron_pickaxe")

    def test_modal_errors_reply_instead_of_submitting(self):
        _, clicks = self.bot_form()
        clicks["Destroy blocks..."](self.player)
        {text: c for _, text, c in self.player.forms[-1].items}["x y z..."](self.player)
        self.player.forms[-1].kwargs["on_submit"](self.player, json.dumps(["1 2", 0]))
        clicks["Sprint / sneak..."](self.player)
        self.player.forms[-1].kwargs["on_submit"](self.player, json.dumps([0, 0]))
        self.assertEqual(self.submitted, [])
        self.assertEqual(
            [strip_colors(message) for message in self.player.messages],
            [
                "Endbot: Alice: destroy x y z: enter exactly three coordinates: x y z",
                "Endbot: Alice: sprint / sneak: nothing to change",
            ],
        )

    def test_mode_screen_form_closes_back_to_the_mode_screen(self):
        _, clicks = self.bot_form()
        clicks["Use item..."](self.player)
        modes = {text: c for _, text, c in self.player.forms[-1].items}
        modes["interval..."](self.player)
        self.player.forms[-1].kwargs["on_close"](self.player)
        self.assertEqual(self.player.forms[-1].kwargs["title"], "Alice: use")
        modes["interval..."](self.player)
        self.player.forms[-1].kwargs["on_submit"](self.player, json.dumps(["30", "20", "80", ""]))
        self.assertEqual(self.submitted, [["Alice", "use", "interval", "30", "hold", "20", "for", "80"]])
        self.assertEqual(
            strip_colors(self.player.messages[-1]), "/bot Alice use interval 30 hold 20 for 80"
        )

    def test_closing_an_input_or_confirm_form_returns_to_its_category(self):
        self.presenter.show_view(self.player, forms.BotView("Alice", "Alice: online", ONLINE, OBSERVED))
        main = self.player.forms[-1]
        click = {text: c for kind, text, c in main.items if kind == "button"}
        click["Movement..."](self.player)
        movement = self.player.forms[-1]
        {text: c for _, text, c in movement.items}["Move..."](self.player)
        modal = self.player.forms[-1]
        self.assertEqual(type(modal).__name__, "ModalForm")
        modal.kwargs["on_close"](self.player)
        self.assertEqual(self.player.forms[-1].kwargs["title"], "Alice: movement")
        click["Inventory..."](self.player)
        click_inventory = self.player.forms[-1]
        self.assertEqual(click_inventory.kwargs["title"], "Alice: inventory")
        click["Bot..."](self.player)
        {text: c for _, text, c in self.player.forms[-1].items}["Despawn..."](self.player)
        confirm = self.player.forms[-1]
        {text: c for _, text, c in confirm.items}["Cancel"](self.player)
        self.assertEqual(self.player.forms[-1].kwargs["title"], "Alice: bot")
        self.assertEqual(self.submitted, [])

    def test_despawn_needs_the_confirm_button(self):
        _, clicks = self.bot_form()
        clicks["Despawn..."](self.player)
        confirm = self.player.forms[-1]
        self.assertEqual(type(confirm).__name__, "ActionForm")
        self.assertIn("Alice", confirm.kwargs["content"])
        {text: c for _, text, c in confirm.items}["Cancel"](self.player)
        self.assertEqual(self.submitted, [])
        {text: c for _, text, c in confirm.items}["Despawn"](self.player)
        self.assertEqual(self.submitted, [["Alice", "despawn"]])

    def test_a_script_menu_outcome_builds_its_screen_here(self):
        # Script screens carry form builders, which are functions and cannot cross the endbotd
        # link, so endbotd delivers the outcome data and the plugin builds the screen (BOT-020).
        submitted = []

        def submit(player, argv, command="bot", **_) -> None:
            submitted.append((command, argv))

        presenter = FormPresenter(submit, lambda: ("Steve",), FakeFormModule(), language=lambda player: "en")
        data = {
            "menu": "scriptParameters",
            "lang": "en",
            "script": {"name": "hop", "source": "params {}\n", "revision": "r1", "owner": "xuid:1",
                       "owner_name": "Alice", "visibility": "shared", "history": [], "saved_at": 0},
            "schema": [{"name": "times", "type": "number", "default": 3}],
            "groups": [],
            "bots": [],
        }
        presenter.show_view(self.player, forms.ScriptMenuView(data))
        modal = self.player.forms[-1]
        self.assertEqual(type(modal).__name__, "ModalForm")
        self.assertEqual(modal.kwargs["title"], "hop")
        modal.kwargs["on_submit"](self.player, json.dumps(["5"]))
        self.assertEqual(submitted, [("botscript", ["run", "hop", "times=5"])])

    def test_list_view_renders_bot_buttons(self):
        self.presenter.show_view(self.player, forms.BotListView(({"name": "Alice", "connectionState": "online"},)))
        form = self.player.forms[-1]
        {text: click for _, text, click in form.items}["Alice"](self.player)
        self.assertEqual(self.submitted, [["Alice", "menu"]])

    def test_japanese_viewer_gets_japanese_screens_and_errors_but_english_commands(self):
        presenter = FormPresenter(
            lambda player, argv, **_: self.submitted.append(argv),
            lambda: ("Steve", "Alice"),
            FakeFormModule(),
            language=lambda player: "ja",
        )
        presenter.show_view(self.player, forms.BotView("Alice", "Alice: online", ONLINE, OBSERVED))
        main = self.player.forms[-1]
        click = {text: c for kind, text, c in main.items if kind == "button"}
        self.assertIn("すべて止める (stop)", click)
        click["ゲームプレイ..."](self.player)
        self.assertEqual(self.player.forms[-1].kwargs["title"], "Alice: ゲームプレイ")
        {text: c for _, text, c in self.player.forms[-1].items}["ブロックを壊す (destroy)..."](self.player)
        modes = {text: c for _, text, c in self.player.forms[-1].items}
        modes["x y z..."](self.player)
        self.player.forms[-1].kwargs["on_submit"](self.player, json.dumps(["1 2", 0]))
        self.assertEqual(
            strip_colors(self.player.messages[-1]),
            "Endbot: Alice: destroy x y z: 座標は x y z の 3 つを入力してください",
        )
        modes["stop"](self.player)
        self.assertEqual(self.submitted, [["Alice", "destroy", "stop"]])
        self.assertEqual(strip_colors(self.player.messages[-1]), "/bot Alice destroy stop")


if __name__ == "__main__":
    unittest.main()
