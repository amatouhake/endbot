"""The Triggers forms (BOT-022 step 5c): they resolve to the same /botscript trigger commands."""

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from endbot_core import areas, forms
from endbot_core.commands import strip_colors
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.menu_views import menu_view, script_view
from endbot_core.operations import EVENTS
from endbot_core.principal import Principal
from endbot_core.script_config import ScriptConfig
from endbot_core.script_inputs import OwnedInputs
from endbot_core.script_store import ScriptStore
from endbot_core.scripting import Declaration, ScriptService
from endbot_core.trigger_store import TriggerStore
from endbotd.occurrences import OccurrenceHub
from endbotd.triggers import TriggerEngine
from test_command_service import FakeControl
from test_scripting import FakeRunner

SCHEMA = [{"name": "event", "type": "event"}, {"name": "count", "type": "number", "default": 2}]
ALICE = Principal("player", name="Alice", xuid="2535400000000001", player_id="00000000-0000-4000-8000-0000000000a1",
                  grant_revision=3, role="scripter")
BOB = Principal("player", name="Bob", xuid="2535400000000002", player_id="00000000-0000-4000-8000-0000000000b2",
                grant_revision=1, role="scripter")


class TriggerFormTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.config = ScriptConfig(enabled=True)
        self.inputs = OwnedInputs(FakeControl())
        groups = GroupStore(root / "groups.json")
        service = GroupCommandService(self.inputs, None, groups, lambda source: True)
        self.store = ScriptStore(root / "scripts.json", self.config)
        self.store.save("guard", "params { param.event('event'), param.number('count', 2) }\n", None,
                        "xuid:2535400000000001", "Alice")
        self.host = ScriptService(self.config, self.store, service, self.inputs, root, lambda source: True,
                                  process_factory=lambda *args: FakeRunner([{"type": "done"}], schema=SCHEMA),
                                  bootstrap="trusted")
        self.host.inspect = lambda script, source: Declaration(list(SCHEMA), ("observe.chat",))
        self.host.ordered = lambda callback: callback()
        self.host.notify = lambda *args, **kwargs: None
        self.host.publish = lambda event: None
        self.addCleanup(self.host.close)
        self.interests = []
        self.hub = OccurrenceHub(EVENTS, self.interests.append)
        self.hub.link_changed("epoch-1")
        self.engine = TriggerEngine(TriggerStore(root / "triggers.json"), self.hub, self.host,
                                    authorize=lambda source: True)
        self.addCleanup(self.engine.close)
        self.host.triggers = self.engine
        self.engine.create(ALICE, script="guard", kind="block.change", filter_={"area": "within 0 64 0"},
                           name="watch")

    def screen(self, result, source=None):
        self.assertIsNone(result.view)
        view = menu_view(result, source or ALICE)
        self.assertIsInstance(view, forms.ScriptMenuView)
        return script_view(view.data)

    def test_the_script_menu_opens_the_trigger_list_and_a_trigger(self):
        listed = self.screen(self.host.execute(["menu"], ALICE))
        self.assertIn("Triggers...", [item.text for item in listed.items])
        trigger_button = next(item for item in listed.items if item.text == "Triggers...")
        self.assertEqual(trigger_button.action, forms.Run((("trigger", "menu"),), command="botscript"))

        result = self.host.execute(["trigger", "menu"], ALICE)
        self.assertEqual(result.data["menu"], "scriptTriggers")
        screen = self.screen(result)
        self.assertEqual([item.text for item in screen.items],
                         ["watch: block.change -> guard (armed)", "+ New trigger...", "Back to scripts"])
        self.assertEqual(screen.items[1].action, forms.Run((("trigger", "new"),), command="botscript"))

        result = self.host.execute(["trigger", "menu", "watch"], ALICE)
        self.assertEqual(result.data["menu"], "scriptTrigger")
        screen = self.screen(result)
        self.assertIn("Trigger watch", screen.content)
        self.assertIn("Owner: Alice", screen.content)
        self.assertIn("Filter: area within 0 64 0", screen.content)
        self.assertEqual([item.text for item in screen.items], ["Enable", "Disable", "Remove", "Back to triggers"])

    def test_the_trigger_screen_and_show_say_why_the_last_start_failed(self):
        def shown(lang="en"):
            source = replace(ALICE, language=lang)
            screen = self.screen(self.host.execute(["trigger", "menu", "watch"], source), source)
            lines = [strip_colors(line) for line in self.host.execute(["trigger", "show", "watch"], source).messages]
            return screen.content, lines

        content, lines = shown()
        self.assertNotIn("Last error", content)
        self.assertFalse([line for line in lines if "Last error" in line])
        trigger = self.engine.list(ALICE)[0]
        self.engine._stat((trigger.owner, trigger.name), lastError="Script guard was not found")
        content, lines = shown()
        self.assertEqual(content.splitlines()[-1], "Last error: Script guard was not found")
        self.assertEqual(lines[-1], "Endbot: Last error: Script guard was not found")
        content, lines = shown("ja")
        self.assertEqual(content.splitlines()[-1], "最後のエラー: Script guard was not found")
        # A start that works clears it, and the line goes with it.
        self.engine._stat((trigger.owner, trigger.name), lastError=None)
        self.assertNotIn("Last error", shown()[0])

    def enable_confirmation(self, source=None):
        """The screen the trigger screen's Enable button opens, as the form adapter would reach it."""
        source = source or ALICE
        screen = self.screen(self.host.execute(["trigger", "menu", "watch"], source), source)
        button = next(item for item in screen.items if item.text == "Enable")
        self.assertEqual(button.action, forms.Run((("trigger", "menu", "watch", "enable"),), command="botscript"))
        result = self.host.execute(list(button.action.commands[0]), replace(source, group_guard=button.action.guard))
        self.assertEqual(result.data["menu"], "scriptTriggerEnable")
        return self.screen(result, source)

    def press(self, button, source=None):
        return self.host.execute(list(button.action.commands[0]),
                                 replace(source or ALICE, group_guard=button.action.guard))

    def test_enable_shows_the_declaration_before_it_approves_anything(self):
        # #306 C6: the button approved the script's declaration without showing it, though EVENTS.md E7 says
        # enabling shows it and the web asks first.
        self.engine.disable(ALICE, "watch")
        self.host.inspect = lambda script, source: Declaration(list(SCHEMA), ("observe.chat", "observe.presence"))
        confirm = self.enable_confirmation()
        self.assertEqual(confirm.title, "Enable trigger")
        self.assertEqual(confirm.content,
                         "Enable trigger watch? It runs guard with: observe.chat, observe.presence")
        self.assertEqual([item.text for item in confirm.items], ["Enable", "Cancel"])
        # Nothing was approved by opening the confirmation.
        stored = self.engine.get(None, "watch", ALICE)
        self.assertEqual((stored.status, stored.approved["declaration"]), ("disabled", ["observe.chat"]))
        enable, cancel = confirm.items
        self.assertEqual(cancel.action, forms.Run((("trigger", "menu", "watch"),), command="botscript"))
        self.assertEqual(self.screen(self.press(cancel)).title, "Trigger watch")
        self.assertEqual(self.engine.get(None, "watch", ALICE).status, "disabled")
        self.assertEqual(enable.action.commands, (("trigger", "enable", "watch"),))
        self.assertEqual(enable.action.guard.requires, ("observe.chat", "observe.presence"))
        result = self.press(enable)
        self.assertTrue(result.accepted)
        self.assertIn("observe.chat, observe.presence", str(result.messages))
        stored = self.engine.get(None, "watch", ALICE)
        self.assertEqual((stored.status, stored.approved["declaration"]),
                         ("armed", ["observe.chat", "observe.presence"]))

    def test_enable_approves_only_the_declaration_that_was_shown(self):
        self.engine.disable(ALICE, "watch")
        confirm = self.enable_confirmation()
        self.assertEqual(confirm.content, "Enable trigger watch? It runs guard with: observe.chat")
        # The script declares more by the time the button is pressed: that was never shown, so it is not approved.
        self.host.inspect = lambda script, source: Declaration(list(SCHEMA), ("observe.chat", "observe.presence"))
        result = self.press(confirm.items[0])
        self.assertFalse(result.accepted)
        self.assertIn("Script changed; reopen the menu", str(result.messages))
        stored = self.engine.get(None, "watch", ALICE)
        self.assertEqual((stored.status, stored.approved["declaration"]), ("disabled", ["observe.chat"]))
        # A script that declares nothing beyond the basic set says so.
        self.host.inspect = lambda script, source: Declaration(list(SCHEMA), ())
        self.assertEqual(self.enable_confirmation().content, "Enable trigger watch? It runs guard with: basic only")

    def test_the_list_does_not_inspect_scripts_and_a_typed_enable_stays_one_step(self):
        inspected = []

        def inspect(script, source):
            inspected.append(script.name)
            return Declaration(list(SCHEMA), ("observe.chat",))

        self.host.inspect = inspect
        # The list embeds every trigger's screen; the declaration is read only for the one being enabled.
        listed = self.screen(self.host.execute(["trigger", "menu"], ALICE))
        self.assertIsInstance(listed.items[0].action, forms.Show)
        self.screen(self.host.execute(["trigger", "menu", "watch"], ALICE))
        self.assertEqual(inspected, [])
        self.enable_confirmation()
        self.assertEqual(inspected, ["guard"])
        self.engine.disable(ALICE, "watch")
        result = self.host.execute(["trigger", "enable", "watch"], ALICE)
        self.assertTrue(result.accepted)
        self.assertIsNone(result.data)
        self.assertEqual(self.engine.get(None, "watch", ALICE).status, "armed")

    def test_the_confirmation_is_refused_as_the_enable_would_be(self):
        self.engine.set_visibility(ALICE, "watch", "shared")
        result = self.host.execute(["trigger", "menu", "Alice/watch", "enable"], BOB)
        self.assertFalse(result.accepted)
        self.assertIn("Only the owner Alice may change trigger watch", str(result.messages))
        self.store.delete("guard", self.store.get("guard").revision)
        result = self.host.execute(["trigger", "menu", "watch", "enable"], ALICE)
        self.assertFalse(result.accepted)
        self.assertIn("Script guard does not exist", str(result.messages))

    def test_a_shared_trigger_shows_no_owner_actions(self):
        self.engine.set_visibility(ALICE, "watch", "shared")
        screen = self.screen(self.host.execute(["trigger", "menu", "Alice/watch"], BOB), BOB)
        self.assertEqual([item.text for item in screen.items], ["Back to triggers"])

    def test_the_add_form_has_the_kind_filters_parameters_and_declaration(self):
        result = self.host.execute(["trigger", "new"], ALICE)
        self.assertEqual(result.data["menu"], "scriptTriggerScripts")
        screen = self.screen(result)
        self.assertEqual([item.text for item in screen.items], ["guard (yours, private)", "Back to triggers"])
        script_button = screen.items[0]
        self.assertEqual(script_button.action.commands, (("trigger", "new", "guard"),))
        kinds = self.screen(self.host.execute(list(script_button.action.commands[0]),
                                              replace(ALICE, group_guard=script_button.action.guard)))
        self.assertEqual(kinds.controls[0].label, "Event kind")
        self.assertEqual(kinds.controls[0].options, tuple(EVENTS))
        (kind_command,) = forms.modal_commands(kinds, json.dumps([0]))
        self.assertEqual(kind_command, ("trigger", "new", "guard", "block.change"))
        form = self.screen(self.host.execute(list(kind_command),
                                             replace(ALICE, group_guard=kinds.guard)))
        self.assertIsInstance(form.controls[0], forms.Label)
        self.assertEqual(form.controls[0].text, "This script also uses: observe.chat")
        labels = [control.label for control in form.controls[1:]]
        self.assertEqual(labels, ["Trigger name (empty: guard)", "Shared: others can see this trigger",
                                  "area (area)", "dimension (dimension)", "from (block)", "to (block)",
                                  "count (number)"])
        self.assertFalse(any("event" in control.label for control in form.controls
                             if isinstance(control, forms.TextInput)))
        self.assertEqual(form.controls[4].default_value, "overworld")
        self.assertEqual(form.controls[-1].default_value, "2")

    def test_a_submitted_form_is_the_same_trigger_command(self):
        kinds = self.screen(self.host.execute(["trigger", "new", "guard"], ALICE))
        (kind_command,) = forms.modal_commands(kinds, json.dumps([0]))
        form = self.screen(self.host.execute(list(kind_command), replace(ALICE, group_guard=kinds.guard)))
        (command,) = forms.modal_commands(form, json.dumps(["", False, "0 64 0", "overworld", "stone", "air", "3"]))
        self.assertEqual(command, (
            "trigger", "add", "guard", "block.change",
            'area="within 0 64 0"', "dimension=overworld", "from=stone", "to=air",
            "--", "count=3",
        ))
        result = self.host.execute(list(command), replace(ALICE, group_guard=form.guard))
        self.assertTrue(result.accepted)
        trigger = next(trigger for trigger in self.engine.list(ALICE) if trigger.name == "guard")
        self.assertEqual(areas.area_text(trigger.filter["area"]), "within 0 64 0")
        self.assertEqual((trigger.filter["from"], trigger.filter["to"]),
                         ("minecraft:stone", "minecraft:air"))
        self.assertEqual(trigger.arguments, ["count=3"])

    def test_the_form_names_and_shares_a_trigger(self):
        # Found in the 0.7.0 release pass: the form had no name field, so a kind with no filters armed a trigger
        # named after the script on the first Add, and a second trigger from the same script could not be made.
        kinds = self.screen(self.host.execute(["trigger", "new", "guard"], ALICE))
        (kind_command,) = forms.modal_commands(kinds, json.dumps([list(EVENTS).index("job.finished")]))
        form = self.screen(self.host.execute(list(kind_command), replace(ALICE, group_guard=kinds.guard)))
        self.assertEqual([type(control) for control in form.controls[:3]],
                         [forms.Label, forms.TextInput, forms.Toggle])
        (command,) = forms.modal_commands(form, json.dumps(["", "my job", True, "", "", "3"]))
        self.assertEqual(command, ("trigger", "add", "guard", "job.finished", 'name="my job"', "visibility=shared",
                                   "--", "count=3"))
        (command,) = forms.modal_commands(form, json.dumps(["", "jobs", False, "Bob", "", "3"]))
        self.assertEqual(command, ("trigger", "add", "guard", "job.finished", "bot=Bob", "name=jobs", "--",
                                   "count=3"))
        result = self.host.execute(list(command), replace(ALICE, group_guard=form.guard))
        self.assertTrue(result.accepted)
        trigger = next(trigger for trigger in self.engine.list(ALICE) if trigger.name == "jobs")
        self.assertEqual((trigger.kind, trigger.visibility), ("job.finished", "private"))


if __name__ == "__main__":
    unittest.main()
