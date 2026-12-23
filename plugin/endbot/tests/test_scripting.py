"""No native runner or Endstone required: exercise the real host lifecycle."""

import json
import queue
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from endbot_core import events, forms, script_forms
from endbot_core.commands import HELP_TOPICS, CommandResult, error_code, parse_command, strip_colors, typed_areas
from endbot_core.control import RuntimeControlError
from endbot_core.events import Event, render
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.i18n import LocalizedError, localize_error
from endbot_core.link import LinkError
from endbot_core.menu_views import menu_view, script_view
from endbot_core.operations import CAPABILITIES, HOST_REQUESTS, OPERATIONS, operation_argv
from endbot_core.principal import Principal
from endbot_core.script_config import SOURCE_BYTES, ScriptConfig
from endbot_core.script_inputs import OwnedInputs
from endbot_core.script_params import BASIC_CAPABILITIES, arguments, declarations, required
from endbot_core.script_process import STDERR_TAIL_BYTES, RunnerProcess
from endbot_core.script_store import BUILTIN_OWNER, Script, ScriptChanged, ScriptStore, load_builtins
from endbot_core.scripting import Declaration, ScriptRun, ScriptService


def screen(result, source):
    """The /botscript screen the plugin builds for a menu outcome (the outcome itself is data)."""
    view = menu_view(result, source)
    return script_view(view.data) if isinstance(view, forms.ScriptMenuView) else view


class ConfigStorageParamsTests(unittest.TestCase):
    def test_default_runner_uses_product_name_inside_core_package(self):
        executable = ScriptConfig().executable(Path("data"))
        self.assertEqual(executable.name, "endbot-luau-runner.exe" if sys.platform == "win32" else "endbot-luau-runner")
        self.assertEqual(executable.parent.name, "runner")
        self.assertEqual(executable.parent.parent.name, "endbot_core")

    def test_startup_defaults_and_strict_settings(self):
        self.assertFalse(ScriptConfig.from_config({}).enabled)
        self.assertFalse(ScriptConfig.from_config({}).ui_pack_editor)
        self.assertTrue(ScriptConfig.from_config({"ui-pack-editor": True}).ui_pack_editor)
        self.assertEqual(ScriptConfig.from_config({}).wall_seconds, 0)
        self.assertEqual(ScriptConfig.from_config({"wall-seconds": 0}).limits()["wallMs"], 0)
        self.assertEqual(ScriptConfig.from_config({"wall-seconds": 3}).limits()["wallMs"], 3000)
        for setting in (
            {"enabled": "false"},
            {"server-runs": True},
            {"wall-seconds": -1},
            {"wall-seconds": True},
            {"interrupt-budget": -1},
            {"max-script-bytes": 65537},
            {"unknown": 1},
            {"ui-pack-editor": "yes"},
            [],
        ):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                ScriptConfig.from_config(setting)

    def test_shipped_config_loads_through_tomlkit_like_endstone(self):
        try:
            import tomlkit
        except ImportError:
            self.skipTest("tomlkit is Endstone's config loader; not installed here")
        shipped = Path(__file__).resolve().parents[1] / "src" / "endstone_endbot" / "config.toml"
        # The plugin config holds only the endbotd link; scripting settings live in endbotd.toml.
        self.assertEqual(set(tomlkit.parse(shipped.read_text(encoding="utf-8"))), {"endbotd"})
        document = tomlkit.parse("[scripting]\nenabled = true\nserver-runs = 8\n")
        config = ScriptConfig.from_config(document["scripting"])
        self.assertTrue(config.enabled)
        self.assertIs(type(config.server_runs), int)
        config = ScriptConfig.from_config({"enabled": True, "server-runs": 16, "runner": "runner/host.exe"})
        self.assertEqual(config.executable(Path("data")), Path("data/runner/host.exe"))
        self.assertEqual(config.limits()["interruptBudget"], 1000000)

    def test_atomic_storage_revisions_names_limits_and_disabled_retention(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "scripts.json"
            store = ScriptStore(path, ScriptConfig(max_scripts=1, max_script_bytes=30))
            store.save("test", "params {}\n")
            script = store.get("TEST")
            with self.assertRaises(ValueError):
                store.save("../escape", "params {}")
            with self.assertRaises(ValueError):
                store.save("other", "params {}")
            with self.assertRaises(ValueError):
                store.save("test", "params {}")
            with (
                patch("endbot_core.fsutil.os.replace", side_effect=OSError("disk full")),
                self.assertRaises(OSError),
            ):
                store.save("test", "params {a=1}", script.revision)
            self.assertEqual(store.get("test"), script)
            self.assertEqual(ScriptStore(path, ScriptConfig(enabled=False)).get("test"), script)
            with self.assertRaises(ValueError):
                store.delete("test", "stale")
            # A revision that is no longer current is a conflict, as the web's own check calls it; the name
            # rule and the limit above are bad arguments.
            for stale in (lambda: store.save("test", "params {}"), lambda: store.save("test", "params {}", "stale"),
                          lambda: store.delete("test", "stale"), lambda: store.rename("test", "next", "stale"),
                          lambda: store.set_visibility("test", "shared", "stale"),
                          lambda: store.set_owner("test", "xuid:1", "Alice", "stale")):
                with self.assertRaises(ScriptChanged) as changed:
                    stale()
                self.assertEqual((error_code(changed.exception), str(changed.exception)),
                                 ("conflict", "Script changed; reopen the menu"))
            with self.assertRaises(LocalizedError) as limit:
                store.save("other", "params {}")
            self.assertEqual(error_code(limit.exception), "invalid_argument")
            store.delete("test", script.revision)
            self.assertEqual(store.list(), ())
            self.assertEqual(json.loads(path.read_text())["version"], 2)

    def test_all_param_types_relative_positions_and_declaration_order(self):
        groups = type("Groups", (), {"get": lambda self, name: type("G", (), {"name": name})()})()
        schema = [
            {"name": "group", "type": "group"},
            {"name": "name", "type": "bot"},
            {"name": "flag", "type": "boolean", "default": False},
            {"name": "origin", "type": "pos", "default": "~ ~ ~"},
            {"name": "spacing", "type": "number", "default": 2},
            {"name": "text", "type": "string", "default": "x"},
        ]
        self.assertEqual(list(declarations(schema)), [spec["name"] for spec in schema])
        result = arguments(
            schema,
            ["#miners", "alice", "true"],
            groups=groups,
            bots=[{"name": "Alice"}],
            origin={"x": 1, "y": 64, "z": 2},
        )
        self.assertEqual(list(result), [spec["name"] for spec in schema])
        defaulted = arguments(schema, ["#miners", "alice"], groups=groups, bots=[{"name": "Alice"}],
                              origin={"x": 1, "y": 64, "z": 2})
        self.assertFalse(defaulted["flag"])
        self.assertEqual(defaulted["spacing"], 2)
        self.assertEqual(defaulted["text"], "x")
        self.assertEqual(
            result,
            {
                "flag": True,
                "group": "#miners",
                "name": "Alice",
                "origin": {"x": 1, "y": 64, "z": 2},
                "spacing": 2.0,
                "text": "x",
            },
        )
        for kind, value in (
            ("boolean", 1),
            ("number", True),
            ("number", "nan"),
            ("pos", "~ ~ ~"),
            ("bot", "missing"),
            ("group", "miners"),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                arguments([{"name": "x", "type": kind}], [value], groups=groups, bots=[], origin=None)
        # With no position to count from (the console, the web, a trigger) a `~` says what to type instead,
        # whether it was given or is the declared default.
        for schema, given in (([{"name": "start", "type": "pos"}], ["~ ~1 ~"]),
                              ([{"name": "start", "type": "pos"}], ["0 64 ~-2"]),
                              ([{"name": "start", "type": "pos", "default": "~ ~ ~"}], [])):
            with self.subTest(schema=schema, given=given), self.assertRaises(LocalizedError) as caught:
                arguments(schema, given, groups=groups, bots=[], origin=None)
            self.assertEqual(str(caught.exception),
                             "Script argument start must be an absolute position here (x y z, no ~)")
            self.assertEqual(localize_error(caught.exception, "ja"),
                             "スクリプト引数 start には、ここでは絶対座標 (x y z、~ なし) を指定してください")
        self.assertEqual(arguments([{"name": "start", "type": "pos", "default": "~ ~ ~"}], ["1 64 2"], groups=groups,
                                   bots=[], origin=None), {"start": {"x": 1, "y": 64, "z": 2}})
        with self.assertRaisesRegex(LocalizedError, "Invalid script argument: start"):
            arguments([{"name": "start", "type": "pos"}], ["1 2"], groups=groups, bots=[], origin=None)
        for schema, message in (
            ({}, "Script parameters must be an array"),
            ({"n": {"type": "number"}}, "Script parameters must be an array"),
            ([{"name": "bad key", "type": "number"}], "Invalid script parameter name"),
            ([{"name": "n", "type": "number", "default": True}], "Invalid script parameter default"),
            ([{"name": "n", "type": "boolean", "default": "false"}], "Invalid script parameter default"),
            ([{"name": "n", "type": "command"}], "Unknown script parameter type"),
            ([{"name": "n", "type": []}], "Unknown script parameter type"),
            ([{"name": "n", "type": "number"}] * 2, "Duplicate script parameter name"),
            ([{"type": "number"}], "Invalid script parameter name"),
            ([1], "Invalid script parameter declarations"),
        ):
            with self.subTest(schema=schema), self.assertRaisesRegex(LocalizedError, message) as caught:
                declarations(schema)
            self.assertNotEqual(localize_error(caught.exception, "ja"), message)
        with self.assertRaisesRegex(LocalizedError, "Too many"):
            arguments([], [1], groups=groups, bots=[])
        with self.assertRaisesRegex(LocalizedError, "Unknown script argument"):
            arguments([], {"x": 1}, groups=groups, bots=[])

    def test_requires_names_the_capabilities_beyond_the_basic_set(self):
        self.assertEqual(required(None), ())
        self.assertEqual(required(["wait", "log", "act.bot", "read.world"]), ())
        for names, message in (
            ("observe.chat", "requires expects a list"),
            ([1], "requires expects a list"),
            (["wait", "wait"], "requires expects a list"),
            (["wait"] * 33, "requires expects a list"),
            (["observe.unknown"], "Unknown capability"),
            (["act.everything"], "Unknown capability"),
        ):
            with self.subTest(names=names), self.assertRaisesRegex(LocalizedError, message) as caught:
                required(names)
            self.assertNotEqual(localize_error(caught.exception, "ja"), caught.exception.template)
        # Order does not make a different declaration.
        self.assertEqual(required(["observe.presence", "wait", "observe.chat"]),
                         required(["observe.chat", "observe.presence"]))
        self.assertEqual(required(["observe.presence", "observe.chat"]), ("observe.chat", "observe.presence"))

    def test_the_basic_set_is_fixed_and_covers_what_the_registry_names(self):
        # S8: the basic set is these four. The registry may only use them, so a capability it gains is never basic
        # by being used there; it has to be added to the declared set, which scripts must name.
        self.assertEqual(BASIC_CAPABILITIES, {"act.bot", "read.world", "wait", "log"})
        self.assertLessEqual(set(CAPABILITIES.values()), BASIC_CAPABILITIES)
        self.assertLessEqual(set(HOST_REQUESTS.values()) - {"operation", "declaration"}, BASIC_CAPABILITIES)


class OperationParityTests(unittest.TestCase):
    def test_every_named_help_operation_is_in_generated_api(self):
        self.assertTrue(
            {"tp" if name == "teleport" else name for name, topic in HELP_TOPICS.items() if topic.named}
            <= OPERATIONS.keys()
        )

    def test_every_operation_and_overload_produces_equivalent_command(self):
        examples = {
            "spawn": [
                ({}, ["spawn"]),
                (
                    {"x": 1, "y": 64, "z": 2, "yaw": 90, "pitch": 0, "dimension": "overworld"},
                    ["spawn", "at", "1", "64", "2", "facing", "90", "0", "in", "overworld"],
                ),
            ],
            "rename": [({"name": "Other"}, ["rename", "Other"])],
            "owner": [({"gamertag": "Bob"}, ["owner", "Bob"])],
            "visibility": [({"visibility": "private"}, ["visibility", "private"])],
            "tp": [
                ({"target": "Player"}, ["tp", "Player"]),
                (
                    {"x": 1, "y": 64, "z": 2, "dimension": "overworld", "facingX": 3, "facingY": 64, "facingZ": 4},
                    ["tp", "in", "overworld", "1", "64", "2", "facing", "3", "64", "4"],
                ),
            ],
            "move": [({"direction": "forward", "ticks": 20}, ["move", "forward", "for", "20"])],
            "goto": [
                ({"target": "Player"}, ["goto", "Player"]),
                ({"x": 1, "y": "~", "z": 2}, ["goto", "1", "~", "2"]),
            ],
            "look": [
                ({"yaw": 90, "pitch": 0}, ["look", "90", "0"]),
                ({"x": "~", "y": 64, "z": 1}, ["look", "at", "~", "64", "1"]),
            ],
            "swap": [({"a": 1, "b": 10}, ["swap", "1", "10"])],
            "hold": [
                ({"item": "stone"}, ["hold", "stone"]),
                ({"block": "stone", "spare": 5, "enchantment": "fortune"},
                 ["hold", "best", "for", "stone", "spare", "5", "with", "fortune"]),
            ],
            "hotbar": [({}, ["hotbar"]), ({"slot": 2}, ["hotbar", "2"])],
            "recipe": [({"item": "iron_pickaxe"}, ["recipe", "iron_pickaxe"])],
            "radius": [({}, ["radius"]), ({"value": "default"}, ["radius", "default"])],
            "interact": [
                ({"x": 1, "y": 64, "z": 2, "face": "up"}, ["interact", "1", "64", "2", "up"]),
                ({}, ["interact"]),
                ({"x": 1, "y": 64, "z": 2}, ["interact", "1", "64", "2"]),
                ({"target": "@cow"}, ["interact", "@cow"]),
                ({"target": "chest"}, ["interact", "chest"]),
                ({"target": "@42"}, ["interact", "@42"]),
            ],
            "destroy": [
                ({"mode": "continuous", "count": 64}, ["destroy", "continuous", "count", "64"]),
                ({"x": 1, "y": 64, "z": 2, "face": "up"}, ["destroy", "1", "64", "2", "up"]),
                ({"tool": "best", "spare": 3, "enchantment": "silk_touch"},
                 ["destroy", "tool", "best", "spare", "3", "with", "silk_touch"]),
            ],
            "drop": [({}, ["drop"]), ({"selector": "all"}, ["drop", "all"])],
            "container": [
                ({}, ["container"]),
                ({"x": 1, "y": "~-1", "z": "~"}, ["container", "1", "~-1", "~"]),
                ({"target": "chest", "area": "within 4"}, ["container", "chest", "within", "4"]),
            ],
            **{op: [
                ({"selector": "all"}, [op, "all"]),
                ({"selector": "stone", "count": 5, word: "chest", "area": "within 4"},
                 [op, "stone", "5", word, "chest", "within", "4"]),
                ({"selector": 5, f"{word}X": 10, f"{word}Y": "~", f"{word}Z": 5}, [op, "5", word, "10", "~", "5"]),
            ] for op, word in (("take", "from"), ("put", "into"))},
            "craft": [
                ({"item": "stick"}, ["craft", "stick"]),
                ({"item": "iron_pickaxe", "count": 2, "at": "crafting_table", "area": "within 4"},
                 ["craft", "iron_pickaxe", "2", "at", "crafting_table", "within", "4"]),
                ({"item": "torch", "atX": 1, "atY": "~", "atZ": 2}, ["craft", "torch", "at", "1", "~", "2"]),
            ],
            "block": [({"x": 1, "y": "~-1", "z": "~"}, ["block", "1", "~-1", "~"])],
            "blocks": [
                ({"type": "oak_log"}, ["blocks", "oak_log"]),
                ({"type": "oak_log", "limit": 3, "area": "within 16"},
                 ["blocks", "oak_log", "limit", "3", "within", "16"]),
                ({"type": "oak_log", "area": "within 16 of 1 70 2 except ~ ~-1 ~ except 0 64 0 2 66 2"},
                 ["blocks", "oak_log", "within", "16", "of", "1", "70", "2", "except", "~", "~-1", "~",
                  "except", "0", "64", "0", "2", "66", "2"]),
            ],
            **{
                op: [({"mode": "continuous", "ticks": 20}, [op, "continuous", "for", "20"])]
                for op in ("jump", "attack", "use")
            },
            **{op: [({"value": True}, [op, "on"])] for op in ("sprint", "sneak")},
            "help": [({}, ["help"]), ({"topic": "move"}, ["help", "move"])],
        }
        for op in OPERATIONS:
            for params, suffix in examples.get(op, [({}, [op])]):
                for target in ("Alice", "#miners", "#miners[1]"):
                    with self.subTest(operation=op, params=params, target=target):
                        expected = suffix if op in {"list", "help", "ping"} else [target, *suffix]
                        argv = operation_argv(target, op, params)
                        self.assertEqual(argv, expected)
                        with typed_areas():  # a typed area may chain except clauses
                            self.assertEqual(parse_command(argv), parse_command(expected))
        for op, params in (
            ("move", {"direction": "forward", "raw": "stop"}),
            ("look", {"yaw": True, "pitch": 0}),
            ("drop", {"selector": "all stop"}),
            ("unknown", {}),
        ):
            with self.assertRaises(ValueError):
                operation_argv("Alice", op, params)


class FakeControl:
    def __init__(self):
        self.calls = []

    def request(self, method, **params):
        self.calls.append((method, params))
        status = {"name": "Alice", "identityId": "11111111-1111-4111-8111-111111111111",
                  "connectionState": "online", "desiredState": "online"}
        if method in {"list", "profiles"}:
            return [status]
        if method == "capabilities":
            return {"identityPinnedRequests": True, "groupInputBatch": True, "navigation": True}
        if method == "navigate":
            if params.get("mode") == "prepare":
                status["inputs"] = {"navigation": {"job": 5, "phase": "preparing"}, "actions": {}}
            return status
        if method == "groupInputBatch":
            return {
                "results": [
                    {"ok": True, "result": {"name": request["params"]["name"], "connectionState": "online"}}
                    for request in params["requests"]
                ]
            }
        if method == "mine":
            status["mining"] = {"loopId": "loop-1", "job": 4}
        if method == "move" and params.get("direction") != "stop":
            status["inputs"] = {"movement": params["direction"], "movementJob": 3, "actions": {}}
        return status


class FakeRunner:
    def __init__(self, events, schema=None):
        self.events = queue.Queue()
        for event in [{"type": "params", "id": 1, "schema": [] if schema is None else schema}, *events]:
            self.events.put(event)
        self.replies = []
        self.closed = False
        self.after_reply = None

    def receive(self, deadline, canceled, check):
        while True:
            check()
            if canceled.is_set() or (deadline is not None and time.monotonic() >= deadline):
                raise ValueError("stopped")
            try:
                return self.events.get(timeout=0.01)
            except queue.Empty:
                pass

    def send(self, reply):
        self.replies.append(reply)
        if self.after_reply:
            self.after_reply(reply)

    def close(self):
        self.closed = True


class RunnerPipeTests(unittest.TestCase):
    def test_runner_failure_reports_a_bounded_stderr_tail_without_source_or_tokens(self):
        source, token = "private script source", "private runner token"
        child = (
            "import sys\n"
            "sys.stdin.buffer.readline()\n"
            "sys.stderr.buffer.write(b'terminate called without an active exception\\n' "
            "+ b'x' * 200_000 + b'\\n' "
            "+ b\"terminate called after throwing an instance of 'std::bad_alloc'\\n\" "
            f"+ {source.encode()!r} + b'\\n' + {token.encode()!r} + b'\\n')\n"
            "sys.exit(1)\n"
        )
        with patch("endbot_core.script_process.Confinement") as confinement:
            confinement.return_value.popen_kwargs = {}
            confinement.return_value.runner_args = ["-c", child]
            confinement.return_value.failure.return_value = None
            process = RunnerProcess(Path(sys.executable), source, "", {}, {"wallMs": 0})
        self.addCleanup(process.close)

        with self.assertRaises(LocalizedError) as failure:
            process.receive(time.monotonic() + 5, threading.Event(), lambda: None)
        outcome = events.reason_text(events.reason(failure.exception))
        self.assertIn("runner stderr: std::bad_alloc", outcome)
        self.assertNotIn("without an active exception", outcome)
        self.assertNotIn(source, outcome)
        self.assertNotIn(token, outcome)
        self.assertEqual(len(process._stderr_tail), STDERR_TAIL_BYTES)

    def test_zero_wall_time_has_no_watchdog_positive_wall_time_has_one(self):
        for milliseconds in (0, 2000):
            with patch("endbot_core.script_process.subprocess.Popen") as popen, \
                 patch("endbot_core.script_process.Confinement") as confinement, \
                 patch("endbot_core.script_process.threading.Thread"), \
                 patch("endbot_core.script_process.threading.Timer") as timer:
                confinement.return_value.popen_kwargs = {}
                confinement.return_value.runner_args = []
                process = RunnerProcess(
                    Mock(is_file=lambda: True), "params {}", "bootstrap", {}, {"wallMs": milliseconds}
                )
                if milliseconds:
                    timer.assert_called_once_with(2, process._terminate)
                    timer.return_value.start.assert_called_once()
                else:
                    timer.assert_not_called()
                process.close()
                popen.return_value.wait.assert_called_once_with(timeout=5)

    def test_receive_without_deadline_rechecks_and_obeys_cancel(self):
        process = RunnerProcess.__new__(RunnerProcess)
        process._events = queue.Queue()
        process._process = Mock()
        process._events.put({"type": "done"})
        canceled, check = threading.Event(), Mock()
        self.assertEqual(process.receive(None, canceled, check), {"type": "done"})
        check.assert_called_once()
        canceled.set()
        with self.assertRaises(ValueError):
            process.receive(None, canceled, check)
        with self.assertRaises(ValueError):
            process.receive(time.monotonic() - 1, threading.Event(), check)
        process._process.poll.return_value = None
        with self.assertRaisesRegex(ValueError, "revoked"):
            process.receive(None, threading.Event(), Mock(side_effect=[None, ValueError("revoked")]))

    def test_a_failed_runner_write_logs_the_runners_fate(self):
        # BOT-032: an intermittent "[Errno 32] Broken pipe" on save left no trace of why the runner was gone.
        process = RunnerProcess.__new__(RunnerProcess)
        process._confinement_error = None
        process._host_terminated = False
        process._confine = Mock(failure=Mock(return_value=None))
        process._process = Mock(pid=4321)
        process._process.stdin.write.side_effect = BrokenPipeError(32, "Broken pipe")
        process._process.poll.return_value = 9
        with self.assertLogs("endbot_core.script_process", "WARNING") as logs, \
             self.assertRaisesRegex(ValueError, "Broken pipe"):
            process.send({"type": "load", "source": "secret source"})
        self.assertIn("pid=4321 exit=9 host_terminated=False event=load", logs.output[0])
        self.assertNotIn("secret source", logs.output[0])

    def test_a_burst_of_logs_past_the_queue_bound_waits_instead_of_killing_the_runner(self):
        # Regression (2026-10-25 client check): a script logging 15 lines at once ended "runner exited" at
        # line 8, because the reader failed on a full 8-event queue while the host was still handling logs.
        import io

        frames = b"".join(json.dumps({"type": "log", "text": f"line {i}"}).encode() + b"\n" for i in range(20))
        process = RunnerProcess.__new__(RunnerProcess)
        process._events = queue.Queue(maxsize=8)
        process._closed = threading.Event()
        process._confinement_error = None
        process._host_terminated = False
        process._process = Mock(stdout=io.BytesIO(frames + json.dumps({"type": "done"}).encode() + b"\n"))
        process._process.poll.return_value = 0  # the runner already exited after writing everything
        process._terminate = Mock()
        process._confine = Mock(failure=Mock(return_value=None))
        process._reader = threading.Thread(target=process._read, daemon=True)
        process._reader.start()
        received = []
        while not received or received[-1].get("type") != "done":
            time.sleep(0.02)  # a slow host
            received.append(process.receive(time.monotonic() + 3, threading.Event(), Mock()))
        self.assertEqual([event.get("text") for event in received[:-1]], [f"line {i}" for i in range(20)])
        process._reader.join(timeout=3)
        # Only after the reader drained the pipe does the exit count as a failure (its EOF note, or
        # "runner exited" when the queue was still full at EOF).
        with self.assertRaisesRegex(ValueError, "EOF|runner exited"):
            process.receive(time.monotonic() + 3, threading.Event(), Mock())


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = ScriptConfig(enabled=True, wall_seconds=2)
        self.raw = FakeControl()
        self.inputs = OwnedInputs(self.raw)
        self.allowed = True
        self.source = Principal("player", player_id="controller", name="Caller", grant_revision=1)
        groups = GroupStore(Path(self.directory.name) / "groups.json")
        self.service = GroupCommandService(self.inputs, None, groups, lambda source: self.allowed)
        self.store = ScriptStore(Path(self.directory.name) / "scripts.json", self.config)
        self.runner = FakeRunner([])
        self.host = ScriptService(
            self.config,
            self.store,
            self.service,
            self.inputs,
            Path(self.directory.name),
            lambda source: self.allowed,
            process_factory=lambda *args: self.runner,
            bootstrap="trusted",
        )
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.worker.shutdown)
        self.host.ordered = lambda callback: self.worker.submit(callback).result(timeout=3)
        self.addCleanup(self.host.close)
        self.notifications = []
        self.chat_flags = []

        def notify(source, result, chat=True):
            self.notifications.append(result)
            self.chat_flags.append(chat)

        self.host.notify = notify

        def publish(event):
            # The chat and console log sinks, as the command runner delivers them.
            notify(event.to, CommandResult(True, render(event, "chat"), log_level=event.level,
                                           log_messages=render(event, "log")))

        self.host.publish = publish

    def start(self, events):
        self.runner = FakeRunner(events)
        identity = self.host.start(Script("test", "params {}", "r1"), [], self.source)
        return identity

    def wait_finished(self):
        deadline = time.monotonic() + 4
        while self.host.active() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.host.active(), ())
        self.assertTrue(self.runner.closed)

    @staticmethod
    def op(identity, operation, params):
        return {"type": "operation", "id": identity, "target": "Alice", "operation": operation, "params": params}

    def test_operation_results_carry_their_outcome_code(self):
        self.start([self.op(2, "move", {"direction": "forward"}), self.op(3, "status", {}),
                    self.op(4, "move", {"direction": "up"}), {"type": "done"}])
        self.wait_finished()
        results = {reply["id"]: reply["result"] for reply in self.runner.replies if "result" in reply}
        self.assertEqual([results[key].get("code") for key in (2, 3, 4)], ["ok", "ok", "invalid_argument"])

    def test_normal_end_cleans_own_inputs_and_uuid_pins_cleanup(self):
        self.start([self.op(2, "move", {"direction": "forward"}), {"type": "done"}])
        self.wait_finished()
        moves = [params for op, params in self.raw.calls if op == "move"]
        self.assertEqual([p["direction"] for p in moves], ["forward", "stop"])
        self.assertIn("expectedIdentityId", moves[-1])
        deadline = time.monotonic() + 2
        while not self.notifications and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(
            any(
                "input cleanup completed" in line
                for result in self.notifications for line in result.log_messages or ()
            )
        )

    def test_unlimited_run_wait_and_inspection_still_has_five_second_cap(self):
        self.host.config = replace(self.config, wall_seconds=0)
        with patch.object(self.host, "_process", return_value=self.runner) as process:
            self.host.inspect(Script("draft", "params {}", "r1"), self.source)
            process.assert_called_once_with("params {}", 5, foreground=True, builtin=False)
        identity = self.start([{"type": "wait", "id": 2, "ticks": 100000}])
        run = self.host.active()[0]
        self.assertIsNone(run.deadline)
        with patch("endbot_core.scripting.time.monotonic", return_value=10**12):
            self.host._alive(run)
        self.host.stop(self.source, identity)
        self.wait_finished()

    def test_unlimited_run_ipc_rate_bounds_logs_and_zero_waits(self):
        self.host.config = replace(self.config, wall_seconds=0, operations_per_second=1)
        for kind in ("log", "wait"):
            events = [{"type": kind, "id": i, "ticks": 0, "text": "bounded"} for i in range(2, 8)]
            self.start(events)
            self.wait_finished()
            self.assertLess(len(self.runner.replies), 7)
        logs = [line for result in self.notifications for line in result.log_messages or ()]
        self.assertTrue(any("rate limit" in line for line in logs))

    def logs(self):
        return [line for result in self.notifications for line in result.log_messages or ()]

    def test_script_text_in_logs_and_errors_cannot_forge_lines_or_drive_a_terminal(self):
        self.start([{"type": "log", "text": "ok\r\n[12:00 INFO]: forged \x1b[2J\u00a7cred"},
                    {"type": "error", "message": "boom\nline\x1b]0;title\x07"}])
        self.wait_finished()
        deadline = time.monotonic() + 2
        while not any("ended" in line for line in self.logs()) and time.monotonic() < deadline:
            time.sleep(0.01)
        for line in self.logs():
            self.assertNotRegex(line, r"[\x00-\x1f\x7f]")
            self.assertNotIn("\u00a7", line)
        self.assertTrue(any("forged" in line for line in self.logs()))

    def test_log_budget_drops_logs_past_the_limit_with_one_notice(self):
        self.host.config = replace(self.config, operations_per_second=100000)
        with patch("endbot_core.scripting.LOG_LINES", 3):
            self.start([*({"type": "log", "text": f"line {i}"} for i in range(6)), {"type": "done"}])
            self.wait_finished()
        logs = [line for line in self.logs() if "line " in line or "log limit" in line]
        self.assertEqual(len([line for line in logs if "line " in line]), 3)
        self.assertEqual(len([line for line in logs if "log limit" in line]), 1)

    def chat_after_end(self, events):
        """Chat messages of a run that logs ``events`` and ends; the end message is the last one."""
        self.host.config = replace(self.config, operations_per_second=100000)
        self.start([*events, {"type": "done"}])
        self.wait_finished()
        deadline = time.monotonic() + 2
        while not any("ended" in line for line in self.logs()) and time.monotonic() < deadline:
            time.sleep(0.01)
        return [message for result in self.notifications for message in result.messages]

    def test_log_lines_reach_the_starters_chat_without_formatting(self):
        chat = self.chat_after_end([{"type": "log", "text": "§cnot red " + "x" * 300},
                                    {"type": "log", "text": "second"}])
        self.assertIn("test (", strip_colors(chat[0]))
        self.assertIn("not red " + "x" * 248 + "...", strip_colors(chat[0]))
        self.assertNotIn("§c", chat[0])
        self.assertTrue(strip_colors(chat[1]).endswith(": second"))
        self.assertIn("ended", chat[-1])
        # The console log keeps the whole line.
        self.assertTrue(any("x" * 300 in line for line in self.logs()))

    def test_chat_logs_are_limited_per_window_and_count_what_was_held_back(self):
        chat = self.chat_after_end([{"type": "log", "text": f"line {i}"} for i in range(13)])
        lines = [strip_colors(message) for message in chat if "line " in message]
        self.assertEqual(len(lines), 10)
        self.assertTrue(strip_colors(chat[-1]).endswith("(3 log lines not shown)"))
        self.assertEqual(len([line for line in self.logs() if "line " in line]), 13)
        # The next window shows the next line with the count of those held back.
        run = ScriptRun("r", "test", self.source, chat_window=1.0, chat_lines=10, chat_skipped=2)
        with patch("endbot_core.scripting.time.monotonic", return_value=7.0):
            self.assertTrue(self.host._chat_log(run))
        self.assertEqual(self.host._skipped_logs(run), 2)
        self.assertEqual(run.chat_skipped, 0)
        shown = render(Event(self.source, "run.log", {"run": "r", "name": "test", "text": "again", "limited": False,
                                                       "chat": True, "skipped": 2}), "chat")
        self.assertTrue(strip_colors(shown[0]).endswith("again (2 log lines not shown)"))

    def test_a_triggers_ordinary_run_end_stays_out_of_chat(self):
        def ended(outcome, trigger, cleanup=True, skipped=0):
            return Event(self.source, "run.ended", {"run": "r", "name": "guard", "outcome": {"template": outcome,
                         "params": {}}, "cleanup": cleanup, "controller": "Alice", "skipped": skipped,
                         "trigger": trigger})

        self.assertEqual(render(ended("completed", "guard"), "chat"), ())
        self.assertTrue(render(ended("completed", "guard"), "log"))
        self.assertTrue(render(ended("completed", None), "chat"))  # a run someone started still reports
        self.assertTrue(render(ended("stopped", "guard"), "chat"))  # anything but a clean end still reports
        self.assertTrue(render(ended("completed", "guard", cleanup=False), "chat"))
        self.assertTrue(render(ended("completed", "guard", skipped=3), "chat"))

    def test_operation_replies_follow_the_replies_policy(self):
        accepted = CommandResult(True, ("ok",))
        rejected = CommandResult(True, ("no",), accepted=False)
        for mode, accepted_chat, rejected_chat in (("all", True, True), ("failures", False, True),
                                                   ("none", False, False)):
            self.host.config = replace(self.config, replies=mode)
            self.assertEqual(self.host._reply_chat(accepted), accepted_chat, mode)
            self.assertEqual(self.host._reply_chat(rejected), rejected_chat, mode)

    def test_vanished_destroy_target_is_not_echoed_as_a_failure(self):
        # #186: the target can vanish between the script's read and the swing.
        gone = CommandResult(True, ("no",), accepted=False, code="not_a_target")
        blocked = CommandResult(True, ("no",), accepted=False, code="blocked")
        self.host.config = replace(self.config, replies="failures")
        self.assertFalse(self.host._reply_chat(gone, "destroy"))
        self.assertTrue(self.host._reply_chat(blocked, "destroy"))
        self.assertTrue(self.host._reply_chat(gone, "interact"))
        self.host.config = replace(self.config, replies="all")
        self.assertTrue(self.host._reply_chat(gone, "destroy"))

    def test_a_craft_that_needs_a_table_is_not_echoed_as_a_failure(self):
        def refused(reason):
            return CommandResult(True, ("no",), accepted=False, data={"reason": reason})

        self.host.config = replace(self.config, replies="failures")
        self.assertFalse(self.host._reply_chat(refused("needs_crafting_table"), "craft"))
        self.assertTrue(self.host._reply_chat(refused("missing"), "craft"))
        self.host.config = replace(self.config, replies="all")
        self.assertTrue(self.host._reply_chat(refused("needs_crafting_table"), "craft"))

    def test_default_config_reports_failures_only(self):
        self.assertEqual(ScriptConfig.from_config({}).replies, "failures")
        self.assertEqual(ScriptConfig.from_config({"replies": "all"}).replies, "all")
        with self.assertRaises(ValueError):
            ScriptConfig.from_config({"replies": "quiet"})

    def test_accepted_operation_echo_follows_the_reply_policy(self):
        for mode, expected in (("all", True), ("failures", False)):
            self.host.config = replace(self.config, operations_per_second=100000, replies=mode)
            self.chat_flags.clear()
            self.notifications.clear()
            self.start([self.op(2, "move", {"direction": "forward"}), {"type": "done"}])
            self.wait_finished()
            self.assertEqual(self.chat_flags[0], expected, mode)

    def test_chat_logs_can_be_turned_off_and_console_runs_never_chat(self):
        self.config = replace(self.config, chat_logs=False)
        self.assertEqual([m for m in self.chat_after_end([{"type": "log", "text": "quiet"}]) if "quiet" in m], [])
        self.config = replace(self.config, chat_logs=True)
        self.host.config = self.config
        console = ScriptRun("r", "test", Principal())
        self.assertFalse(self.host._chat_log(console))
        self.assertFalse(ScriptConfig.from_config({}).chat_logs is False)
        with self.assertRaises(ValueError):
            ScriptConfig.from_config({"chat-logs": 1})

    def test_console_lists_and_stops_every_controllers_runs_and_actions_are_audited(self):
        console = Principal()
        other = Principal("player", player_id="other", name="Other", grant_revision=1)
        self.store.save("loop", "params {}", None)
        first = self.start([{"type": "wait", "id": 2, "ticks": 100000}])
        self.runner = FakeRunner([{"type": "wait", "id": 2, "ticks": 100000}])
        self.host.start(Script("loop", "params {}", "r1"), [], other)
        self.assertEqual(len(self.host.visible(self.source)), 1)
        listing = self.host.execute(["runs"], console)
        self.assertIn(f"{first} test (Caller)", listing.messages[0])
        self.assertIn("(Other)", listing.messages[0])
        self.assertEqual(self.host.execute(["stop", "all"], self.source).log_messages,
                         ("Stopping 1 script runs (all) by Caller",))
        stopped = self.host.execute(["stop", "all"], console)
        self.assertEqual(stopped.log_messages, ("Stopping 1 script runs (all) by console",))
        deadline = time.monotonic() + 4
        while self.host.active() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.host.active(), ())
        self.assertTrue(any("(controller Other)" in line for line in self.logs()))

    def test_wait_online_rejects_an_invalid_target(self):
        self.start([{"type": "waitOnline", "id": 2, "target": "x" * 5000}])
        self.wait_finished()
        self.assertTrue(any("Invalid script target" in line for line in self.logs()))

    def results(self):
        return {reply["id"]: reply["result"] for reply in self.runner.replies if "result" in reply}

    def ended_with(self, text):
        """Whether the run's end line, which is published just after the run leaves ``active``, has ``text``."""
        deadline = time.monotonic() + 2
        while not any("ended" in line for line in self.logs()) and time.monotonic() < deadline:
            time.sleep(0.01)
        return any(text in line for line in self.logs())

    def test_a_group_that_does_not_exist_is_a_not_found_result_like_a_missing_bot(self):
        # #306 C8: this ended the run, while a Bot that does not exist returned not_found.
        missing = {"ok": False, "code": "not_found", "reason": "Group nogroup does not exist"}
        self.start([{**self.op(2, "move", {"direction": "forward"}), "target": "#nogroup"},
                    {"type": "waitOnline", "id": 3, "target": "#nogroup"},
                    {"type": "waitOnline", "id": 4, "target": "#NoGroup[2]", "timeout": 40},
                    {"type": "waitMining", "id": 5, "target": "#nogroup", "timeout": 0},
                    self.op(6, "jump", {}), {"type": "done"}])
        self.wait_finished()
        results = self.results()
        self.assertEqual((results[2], results[3]), (missing, missing))
        self.assertEqual(results[4], {**missing, "reason": "Group NoGroup does not exist"})
        # A mining or job wait reports it as its failed status query, as it does for a Bot that does not exist.
        self.assertEqual((results[5]["ok"], results[5]["reason"]), (False, "Group nogroup does not exist"))
        # The run went on: the script read the code and decided.
        self.assertTrue(results[6]["ok"])
        self.assertFalse(any(op == "move" for op, _ in self.raw.calls))

    def test_members_of_a_group_that_does_not_exist_is_a_not_found_result_too(self):
        # #306 Q-C8: members() ended the run here. It answers with the failure an operation returns, in place of
        # its count, and the run goes on.
        self.service.groups.create("miners")
        self.service.groups.add("miners", "11111111-1111-4111-8111-111111111111")
        self.start([{"type": "members", "id": 2, "target": "#nogroup"},
                    {"type": "members", "id": 3, "target": "#miners"},
                    self.op(4, "jump", {}), {"type": "done"}])
        self.wait_finished()
        replies = {reply["id"]: reply for reply in self.runner.replies}
        self.assertEqual(replies[2], {"type": "reply", "id": 2, "accepted": True, "result": {
            "ok": False, "code": "not_found", "reason": "Group nogroup does not exist"}})
        self.assertEqual(replies[3], {"type": "reply", "id": 3, "accepted": True, "count": 1})
        self.assertTrue(replies[4]["result"]["ok"])

    # -- world.time() and world.players() (#306 Q-C10) -----------------------

    def world_run(self, events, requires=(), world="fake"):
        calls = []
        if world == "fake":
            world = SimpleNamespace(
                world_time=lambda: calls.append("time") or {"time": 13500, "phase": "night"},
                online_players=lambda: calls.append("players") or ["anna", "Builder"])
        self.service.world = world
        self.runner = FakeRunner([*events, {"type": "done"}])
        self.runner.events.queue[0]["requires"] = list(requires)
        self.host.start(Script("test", "params {}", "r1"), [], self.source)
        self.wait_finished()
        return calls

    def test_the_time_of_day_is_a_result_with_the_time_and_its_phase(self):
        calls = self.world_run([{"type": "worldTime", "id": 2}])
        self.assertEqual(self.runner.replies[1], {"type": "reply", "id": 2, "accepted": True, "result": {
            "ok": True, "code": "ok", "data": {"time": 13500, "phase": "night"}}})
        self.assertEqual(calls, ["time"])

    def test_online_players_are_names_and_need_the_presence_capability(self):
        calls = self.world_run([{"type": "worldPlayers", "id": 2}], requires=("observe.presence",))
        self.assertEqual(self.runner.replies[1], {"type": "reply", "id": 2, "accepted": True, "result": {
            "ok": True, "code": "ok", "data": {"players": ["anna", "Builder"]}}})
        self.assertEqual(calls, ["players"])
        # Undeclared, and declared for something else: stopped with the capability named, before the world is read.
        for requires in ((), ("observe.chat",)):
            with self.subTest(requires=requires):
                self.notifications.clear()
                calls = self.world_run([{"type": "worldPlayers", "id": 2}, {"type": "worldTime", "id": 3}],
                                       requires=requires)
                self.assertEqual((calls, list(self.results())), ([], []))
                self.assertTrue(self.ended_with("world.players() needs observe.presence in requires {}"))

    def test_a_world_that_cannot_be_read_is_an_unavailable_result_and_the_run_goes_on(self):
        def down():
            raise LinkError("unavailable", "Endbot service is restarting")

        def broken():
            raise KeyError("time")

        for world, reason in ((SimpleNamespace(world_time=down, online_players=down), "Endbot service is restarting"),
                              (SimpleNamespace(world_time=broken, online_players=broken), "'time'"),
                              (None, "The world cannot be read here")):
            with self.subTest(reason=reason):
                self.world_run([{"type": "worldTime", "id": 2}, {"type": "worldPlayers", "id": 3},
                                self.op(4, "jump", {})], requires=("observe.presence",), world=world)
                results = self.results()
                for identity in (2, 3):
                    self.assertEqual(results[identity], {"ok": False, "code": "unavailable", "reason": reason})
                self.assertTrue(results[4]["ok"])

    def test_world_reads_count_toward_the_operation_rate(self):
        self.host.config = replace(self.config, operations_per_second=2)
        started = time.monotonic()
        self.world_run([{"type": "worldTime", "id": identity} for identity in range(2, 5)])
        self.assertEqual([result["ok"] for result in self.results().values()], [True] * 3)
        self.assertGreaterEqual(time.monotonic() - started, 0.8)  # the third read waits for the next second

    def test_a_group_deleted_after_the_run_used_it_ends_the_run(self):
        # SCRIPTING.md: membership is fixed at the first use; a Group replaced (or gone) after that ends the run.
        self.service.groups.create("miners")
        self.service.groups.add("miners", "11111111-1111-4111-8111-111111111111")
        self.runner = FakeRunner([{**self.op(2, "jump", {}), "target": "#miners"},
                                  {**self.op(3, "jump", {}), "target": "#miners"}])
        self.runner.after_reply = lambda reply: reply["id"] == 2 and self.service.groups.delete("miners")
        self.host.start(Script("test", "params {}", "r1"), [], self.source)
        self.wait_finished()
        self.assertEqual(list(self.results()), [2])
        self.assertTrue(self.ended_with("Group miners does not exist"))

    def test_wait_online_returns_a_status_failure_instead_of_ending_the_run_or_waiting_on(self):
        original = self.raw.request

        def request(method, **params):
            if method == "status" and params.get("name") == "Nobody":
                raise RuntimeControlError("not_found", "Bot Nobody does not exist")
            return original(method, **params)

        with patch.object(self.raw, "request", side_effect=request):
            # Without a timeout the wait has no end of its own: it must return on the failure.
            self.start([{"type": "waitOnline", "id": 2, "target": "Nobody"},
                        {"type": "waitOnline", "id": 3, "target": "Nobody", "timeout": 40},
                        {"type": "waitOnline", "id": 4, "target": "Alice"}, {"type": "done"}])
            self.wait_finished()
        results = self.results()
        for identity in (2, 3):
            self.assertEqual((results[identity]["ok"], results[identity]["code"]), (False, "not_found"))
            self.assertIn("Nobody", results[identity]["reason"])
        self.assertEqual(results[4], {"ok": True, "code": "ok", "reason": "online"})

    def test_inspection_returns_the_requires_declaration_with_the_schema(self):
        self.runner.events.queue[0]["requires"] = ["read.world", "wait"]
        declaration = self.host.inspect(Script("draft", "params {}", "r1"), self.source)
        # The basic set needs no declaration, so naming it declares nothing beyond it.
        self.assertEqual(declaration, Declaration([], ()))
        self.runner = FakeRunner([])
        self.runner.events.queue[0]["requires"] = ["observe.unknown"]
        with self.assertRaises(LocalizedError) as raised:
            self.host.inspect(Script("draft", "params {}", "r1"), self.source)
        self.assertEqual(raised.exception.template, "Unknown capability in requires: {name}")

    def test_a_run_whose_requires_differs_from_its_inspection_stops_before_any_operation(self):
        self.runner = FakeRunner([self.op(2, "move", {"direction": "forward"}), {"type": "done"}])
        self.host.start(Script("test", "params {}", "r1"), [], self.source, requires=("observe.chat",))
        self.wait_finished()
        self.assertEqual(self.raw.calls, [])
        self.assertEqual(self.runner.replies, [])
        self.assertTrue(any("Script requires changed between inspection and run" in line for line in self.logs()))
        # The same run held to the declaration it makes proceeds.
        self.runner = FakeRunner([self.op(2, "move", {"direction": "forward"}), {"type": "done"}])
        self.host.start(Script("test", "params {}", "r1"), [], self.source, requires=())
        self.wait_finished()
        self.assertTrue(any(op == "move" for op, _ in self.raw.calls))

    def test_inspection_holds_a_run_slot_while_it_runs(self):
        self.host.config = replace(self.config, controller_runs=1)
        started = threading.Event()
        release = threading.Event()

        def slow(*args, **options):
            started.set()
            release.wait(2)
            return self.runner

        with patch.object(self.host, "_process", side_effect=slow):
            worker = threading.Thread(target=self.host.inspect, args=(Script("d", "params {}", "r1"), self.source))
            worker.start()
            started.wait(2)
            with self.assertRaisesRegex(ValueError, "concurrency"):
                self.host.inspect(Script("d", "params {}", "r1"), self.source)
            release.set()
            worker.join(2)
        self.assertEqual(self.host._inspecting, {})

    def test_status_structured_runtime_job_and_group_member_payload(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        self.service.groups.create("miners")
        self.service.groups.add("miners", identity)
        original = self.raw.request
        for mining, active, mode in (
            (
                {"state": "waiting", "continuous": True, "loopId": "job", "blocksBroken": 1, "blockCount": 2},
                True,
                "continuous",
            ),
            (
                {"state": "completed", "blocksBroken": 2, "blockCount": 2, "reason": "block count reached"},
                False,
                "continuous",
            ),
            ({"state": "failed", "reason": "protected"}, False, "once"),
            ({}, False, None),
        ):
            def request(method, mining=mining, **params):
                status = original(method, **params)
                return {**status, "mining": mining} if method == "status" else status
            with patch.object(self.raw, "request", side_effect=request):
                status = self.service.execute(["Alice", "status"], self.source).data
                group = self.service.execute(["#miners", "status"], self.source).data
            self.assertEqual(status["mining"]["active"], active)
            self.assertEqual(status["mining"]["mode"], mode)
            self.assertEqual(status["mining"]["reason"], None if active else mining.get("reason"))
            self.assertEqual(group["results"][0]["data"], status)

    def test_wait_mining_completion_timeout_offline_failure_and_group(self):
        run = ScriptRun("run", "test", self.source)
        def status(active, reason=None, connection="online", state="completed"):
            return {"name": "Alice", "identityId": "uuid", "connectionState": connection,
                    "mining": {"active": active, "state": state, "reason": reason}}
        event = {"target": "Alice", "timeout": 20}
        for reason in ("block count reached", "duration elapsed", "stopped"):
            payloads = [{"result": {"ok": True, "data": status(True)}},
                        {"result": {"ok": True, "data": status(False, reason)}}]
            with patch.object(self.host, "_operation", side_effect=payloads), patch.object(self.host, "_wait") as pause:
                result = self.host._wait_mining(run, event)
                self.assertTrue(result["ok"])
                self.assertEqual(result["reason"], reason)
                self.assertEqual(len(result["results"]), 1)
                pause.assert_called_once()
        for data, reason in ((status(True), "timeout"), (status(False, connection="offline"), "offline"),
                             (status(False, "protected", state="failed"), "protected")):
            with patch.object(self.host, "_operation", return_value={"result": {"ok": True, "data": data}}):
                result = self.host._wait_mining(run, {**event, "timeout": 0})
                self.assertFalse(result["ok"])
                self.assertEqual(result["reason"], reason)
        rows = [{"ok": True, "name": name, "data": status(False, "block count reached")} for name in ("A", "B")]
        with patch.object(self.host, "_operation", return_value={"result": {"ok": True, "data": {"results": rows}}}):
            result = self.host._wait_mining(run, {"target": "#miners"})
            self.assertTrue(result["ok"])
            self.assertEqual([row["name"] for row in result["results"]], ["A", "B"])
        pending = [rows[0], {"ok": True, "name": "B", "data": status(True)}]
        with patch.object(self.host, "_operation", side_effect=[
            {"result": {"ok": True, "data": {"results": pending}}},
            {"result": {"ok": True, "data": {"results": rows}}},
        ]), patch.object(self.host, "_wait") as pause:
            result = self.host._wait_mining(run, {"target": "#miners"})
            self.assertTrue(result["ok"])
            pause.assert_called_once()
        mixed = [rows[0], {"ok": True, "name": "B", "data": status(False, connection="offline")}]
        with patch.object(self.host, "_operation", return_value={"result": {"ok": True, "data": {"results": mixed}}}):
            result = self.host._wait_mining(run, {"target": "#miners"})
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "offline")
            self.assertEqual([row["reason"] for row in result["results"]], ["block count reached", "offline"])
        for ticks in (-1, True, float("inf"), 1.5):
            with self.assertRaises(ValueError):
                self.host._wait_mining(run, {**event, "timeout": ticks})

    def test_wait_mining_rechecks_authority_stop_and_group_membership(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        self.service.groups.create("miners")
        self.service.groups.add("miners", identity)
        original = self.raw.request
        def request(method, **params):
            value = original(method, **params)
            return {**value, "mining": {"state": "waiting", "loopId": "job"}} if method == "status" else value
        for change in ("revoke", "stop", "shutdown", "membership"):
            run = ScriptRun("run", "test", self.source)
            self.allowed = True
            self.host._open = True
            def pause(*args, change=change, run=run):
                if change == "revoke":
                    self.allowed = False
                elif change == "stop":
                    run.canceled.set()
                elif change == "shutdown":
                    self.host.cancel()
                else:
                    self.service.groups.remove("miners", identity)
            with (
                patch.object(self.raw, "request", side_effect=request),
                patch.object(self.host, "_wait", side_effect=pause),
                self.assertRaises(ValueError),
            ):
                self.host._wait_mining(run, {"target": "#miners", "timeout": 20})
        self.allowed = True
        self.host._open = True

    def test_job_wait_follows_its_own_job_until_it_ends_and_reports_why(self):
        status = {**self.raw.request("status", name="Alice"), "inputs": {"movementJob": 7, "actions": {}}}
        identity, polls = status["identityId"], []

        def request(method, **params):
            polls.append(method)
            if polls.count("status") > 1:
                # A later job of another channel does not end ours; the recorded end of ours does.
                status["inputs"] = {"actions": {"jump": {"job": 9}},
                                    "ended": {"move": {"job": 7, "reason": "duration elapsed"}}}
            return dict(status)

        run = ScriptRun("run", "test", self.source)
        job = {"kind": "move", "ids": {identity: 7}}
        with patch.object(self.raw, "request", side_effect=request), patch.object(self.host, "_wait"):
            result = self.host._wait_job(run, {"target": "Alice", "job": job})
            self.assertEqual((result["ok"], result["code"], result["reason"]), (True, "ok", "duration elapsed"))
            status["inputs"] = {"movementJob": 8, "actions": {}, "ended": {"move": {"job": 7, "reason": "replaced"}}}
            polls.clear()
            self.assertEqual(self.host._wait_job(run, {"target": "Alice", "job": job})["reason"], "replaced")
            status["inputs"] = {"movementJob": 7, "actions": {}}
            polls.clear()
            timed_out = self.host._wait_job(run, {"target": "Alice", "job": job, "timeout": 0})
        self.assertEqual((timed_out["ok"], timed_out["code"], timed_out["reason"]), (False, "timeout", "timeout"))
        tp = {"kind": "tp", "ids": {identity: 3}}
        with (
            patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
            patch.object(self.host, "_wait"),
        ):
            status["inputs"] = {"teleports": 2, "actions": {}}
            self.assertEqual(self.host._wait_job(run, {"target": "Alice", "job": tp, "timeout": 0})["code"], "timeout")
            status["inputs"] = {"teleports": 3, "actions": {}}
            arrived = self.host._wait_job(run, {"target": "Alice", "job": tp})
        self.assertEqual((arrived["ok"], arrived["reason"]), (True, "arrived"))
        # Through Luau and the runner's JSON a job id can come back as a float.
        with (
            patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
            patch.object(self.host, "_wait"),
        ):
            via_luau = self.host._wait_job(run, {"target": "Alice", "job": {"kind": "tp", "ids": {identity: 3.0}}})
        self.assertEqual(via_luau["reason"], "arrived")
        goto = {"kind": "goto", "ids": {identity: 7}}
        with (
            patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
            patch.object(self.host, "_wait"),
        ):
            status["inputs"] = {"navigation": {"job": 7}, "actions": {}}
            active = self.host._wait_job(run, {"target": "Alice", "job": goto, "timeout": 0})
            status["inputs"] = {"ended": {"goto": {"job": 7, "reason": "no_path"}}, "actions": {}}
            finished = self.host._wait_job(run, {"target": "Alice", "job": goto})
        self.assertEqual((active["ok"], active["reason"]), (False, "timeout"))
        self.assertEqual((finished["ok"], finished["reason"]), (True, "no_path"))
        self.service.jobs = SimpleNamespace(
            outcome=lambda bot, kind, job: "node_limit" if (bot, kind, job) == (identity, "goto", 7) else None,
        )
        with (
            patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
            patch.object(self.host, "_wait"),
        ):
            detailed = self.host._wait_job(run, {"target": "Alice", "job": goto})
        self.assertEqual(detailed["reason"], "node_limit")
        self.service.jobs = SimpleNamespace(
            outcome=lambda bot, kind, job: "target moved" if (bot, kind, job) == (identity, "goto", 7) else None,
        )
        with (
            patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
            patch.object(self.host, "_wait"),
        ):
            detailed = self.host._wait_job(run, {"target": "Alice", "job": goto})
        self.assertEqual(detailed["reason"], "target moved")
        self.service.jobs = None
        for terminal in ("arrived", "no_path", "too_far", "stuck", "timeout", "died", "disconnected",
                         "dimension changed", "mining started", "container opened"):
            with (
                self.subTest(terminal=terminal),
                patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)),
                patch.object(self.host, "_wait"),
            ):
                status["inputs"] = {"ended": {"goto": {"job": 7, "reason": terminal}}, "actions": {}}
                self.assertEqual(self.host._wait_job(run, {"target": "Alice", "job": goto})["reason"], terminal)
        for bad in (None, {"kind": "fly", "ids": {identity: 1}}, {"kind": "move", "ids": {}},
                    {"kind": "move", "ids": {identity: "7"}}, {"kind": "move", "ids": {identity: 7.5}},
                    {"kind": "move", "ids": {identity: True}}, {"kind": "mining", "ids": {}},
                    {"kind": "mining", "ids": {identity: "7"}}):
            with self.subTest(job=bad), self.assertRaises(LocalizedError):
                self.host._wait_job(run, {"target": "Alice", "job": bad})

    def test_mining_job_wait_follows_its_own_job_not_a_replacement(self):
        base = self.raw.request("status", name="Alice")
        identity = base["identityId"]
        run = ScriptRun("run", "test", self.source)
        job = {"kind": "mining", "ids": {identity: 7}}
        status = {**base, "mining": {"state": "active", "job": 7}, "inputs": {"actions": {}}}
        polls = []

        def request(method, **params):
            polls.append(method)
            if polls.count("status") > 1:
                status["mining"] = {"state": "failed", "job": 7, "reason": "target moved out of reach"}
                status["inputs"] = {"actions": {},
                                    "ended": {"mining": {"job": 7, "reason": "target moved out of reach",
                                                         "state": "failed"}}}
            return dict(status)

        with patch.object(self.raw, "request", side_effect=request), patch.object(self.host, "_wait") as pause:
            result = self.host._wait_job(run, {"target": "Alice", "job": job})
        self.assertEqual((result["ok"], result["code"], result["reason"]),
                         (False, "conflict", "target moved out of reach"))
        self.assertIn("mining", result["results"][0])
        pause.assert_called_once()

        status["mining"] = {"state": "active", "job": 8}
        status["inputs"] = {"actions": {}, "ended": {"mining": {"job": 7, "reason": "target changed",
                                                                          "state": "canceled"}}}
        with patch.object(self.raw, "request", return_value=dict(status)), patch.object(self.host, "_wait") as pause:
            replaced = self.host._wait_job(run, {"target": "Alice", "job": job})
        self.assertEqual((replaced["ok"], replaced["reason"]), (True, "target changed"))
        pause.assert_not_called()
        status["inputs"] = {"actions": {}, "ended": {"mining": {"job": 8, "reason": "stopped"}}}
        with patch.object(self.raw, "request", return_value=dict(status)):
            overwritten = self.host._wait_job(
                run, {"target": "Alice", "job": {"kind": "mining", "ids": {identity: 7.0}}}
            )
        self.assertEqual((overwritten["ok"], overwritten["reason"]), (True, "ended"))

    def test_mining_job_handle_without_ids_keeps_the_legacy_wait(self):
        base = self.raw.request("status", name="Alice")
        status = {**base, "mining": {"state": "active", "job": 7}, "inputs": {"actions": {}}}

        def replace_then_finish(*args):
            if status["mining"]["job"] == 7:
                status["mining"] = {"state": "active", "job": 8}
            else:
                status["mining"] = {"state": "completed", "job": 8, "reason": "stopped"}
                status["inputs"] = {"actions": {},
                                    "ended": {"mining": {"job": 8, "reason": "stopped"}}}

        with patch.object(self.raw, "request", side_effect=lambda method, **params: dict(status)), \
                patch.object(self.host, "_wait", side_effect=replace_then_finish) as pause:
            result = self.host._wait_job(
                ScriptRun("run", "test", self.source), {"target": "Alice", "job": {"kind": "mining"}}
            )
        self.assertEqual((result["ok"], result["reason"]), (True, "stopped"))
        self.assertEqual(pause.call_count, 2)

    def test_stop_job_host_request_reaches_the_job_stop_result(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        outcome = {"ok": True, "code": "ok", "reason": "stopped", "results": []}
        event = {"type": "stopJob", "id": 2, "target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}}
        with patch.object(self.host, "_stop_job", return_value=outcome) as stop:
            self.start([event, {"type": "done"}])
            self.wait_finished()
        stop.assert_called_once()
        self.assertEqual(self.results()[2], outcome)

    def test_job_stop_sends_the_channel_stop_only_when_the_job_is_current(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        run = ScriptRun("run", "test", self.source)
        for kind, operation, params in (
            ("move", "move", {"direction": "stop"}),
            ("jump", "jump", {"mode": "stop"}),
            ("attack", "attack", {"mode": "stop"}),
            ("use", "use", {"mode": "stop"}),
            ("interact", "interact", {"mode": "stop"}),
            ("mining", "destroy", {"mode": "stop"}),
        ):
            with self.subTest(kind=kind):
                status = {"name": "Alice", "identityId": identity, "connectionState": "online",
                          "running": {kind: 7}, "ended": {}}
                calls = []

                def answer(run_, event, audit=True, calls=calls, status=status):
                    calls.append((event, audit))
                    if event["operation"] == "status":
                        return {"result": {"ok": True, "data": dict(status)}}
                    return {"result": {"ok": True, "code": "ok", "data": {}}}

                with patch.object(self.host, "_operation", side_effect=answer):
                    result = self.host._stop_job(run, {"target": "Alice", "job": {"kind": kind, "ids": {identity: 7}}})
                self.assertEqual((result["ok"], result["code"], result["reason"]), (True, "ok", "stopped"))
                self.assertEqual((result["results"][0]["ok"], result["results"][0]["reason"]), (True, "stopped"))
                self.assertEqual([(event["operation"], event["params"]) for event, _ in calls],
                                 [("status", {}), (operation, params)])
                self.assertEqual([audit for _, audit in calls], [False, True])
                self.assertEqual("mining" in result["results"][0], kind == "mining")

    def test_job_stop_reaches_the_runtime_as_the_channel_stop(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        answer = self.raw.request
        for kind, method, expected in (
            ("move", "move", {"direction": "stop"}),
            ("jump", "action", {"action": "jump", "mode": "stop"}),
            ("attack", "action", {"action": "attack", "mode": "stop"}),
            ("use", "action", {"action": "use", "mode": "stop"}),
            ("interact", "action", {"action": "interact", "mode": "stop"}),
            ("mining", "mine", {"mode": "stop"}),
        ):
            with self.subTest(kind=kind):
                def request(method_, kind=kind, **params):
                    result = answer(method_, **params)
                    if method_ == "status":
                        if kind == "mining":
                            result["mining"] = {"state": "active", "job": 7}
                        elif kind == "move":
                            result["inputs"] = {"movementJob": 7, "actions": {}}
                        else:
                            result["inputs"] = {"actions": {kind: {"job": 7}}}
                    return result

                self.raw.calls.clear()
                with patch.object(self.raw, "request", side_effect=request):
                    result = self.host._stop_job(
                        ScriptRun("run", "test", self.source),
                        {"target": "Alice", "job": {"kind": kind, "ids": {identity: 7}}},
                    )
                self.assertEqual((result["ok"], result["reason"]), (True, "stopped"))
                self.assertEqual(sum(method_ == "status" for method_, _ in self.raw.calls), 1)
                sent = [params for method_, params in self.raw.calls if method_ == method]
                self.assertEqual(len(sent), 1)
                self.assertLessEqual(expected.items(), sent[0].items())
                self.assertEqual(sent[0]["expectedIdentityId"], identity)
                self.assertFalse(any(method_ == "stop" for method_, _ in self.raw.calls))

    def test_job_stop_uses_the_ordinary_operation_path(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        answer = self.raw.request

        def request(method, **params):
            result = answer(method, **params)
            if method == "status":
                result["inputs"] = {"movementJob": 7, "actions": {}}
            return result

        with patch.object(self.raw, "request", side_effect=request):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}},
            )
        self.assertEqual((result["ok"], result["reason"]), (True, "stopped"))
        moves = [params for method, params in self.raw.calls if method == "move"]
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["direction"], "stop")
        self.assertEqual(moves[0]["expectedIdentityId"], identity)
        self.assertFalse(any(method == "stop" for method, _ in self.raw.calls))
        self.assertEqual(len(self.notifications), 1)

    def test_job_stop_uses_one_ordered_call_for_the_check_and_stop(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        status = {"name": "Alice", "identityId": identity, "connectionState": "online",
                  "running": {"move": 7}, "ended": {}}
        ordered, operations = 0, []

        def work(callback):
            nonlocal ordered
            ordered += 1
            return callback()

        def answer(run_, event, audit=True):
            operations.append(event["operation"])
            if event["operation"] == "status":
                return {"result": {"ok": True, "data": dict(status)}}
            return {"result": {"ok": True, "code": "ok", "data": {}}}

        with patch.object(self.host, "ordered", side_effect=work), \
                patch.object(self.host, "_operation", side_effect=answer):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}},
            )
        self.assertTrue(result["ok"])
        self.assertEqual(ordered, 1)
        self.assertEqual(operations, ["status", "move"])

    def test_goto_job_stop_cancels_only_that_navigation_job(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        status = {"name": "Alice", "identityId": identity, "connectionState": "online",
                  "running": {"goto": 7}, "ended": {}}

        def answer(run_, event, audit=True):
            if event["operation"] == "status":
                return {"result": {"ok": True, "data": dict(status)}}
            raise AssertionError("goto stop must not use the public input stop")

        self.raw.calls.clear()
        with patch.object(self.host, "_operation", side_effect=answer):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "goto", "ids": {identity: 7}}},
            )
        self.assertEqual((result["ok"], result["reason"]), (True, "stopped"))
        self.assertEqual(self.raw.calls, [
            ("navigate", {"name": "Alice", "expectedIdentityId": identity, "mode": "stop", "job": 7}),
        ])

        status["running"] = {}
        status["ended"] = {"goto": {"job": 7, "reason": "no_path"}}
        self.service.jobs = SimpleNamespace(
            outcome=lambda bot, kind, job: "node_limit" if (bot, kind, job) == (identity, "goto", 7) else None,
        )
        self.raw.calls.clear()
        with patch.object(self.host, "_operation", side_effect=answer):
            ended = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "goto", "ids": {identity: 7}}},
            )
        self.service.jobs = None
        self.assertEqual((ended["ok"], ended["reason"]), (True, "node_limit"))
        self.assertEqual(self.raw.calls, [])

    def test_job_stop_propagates_a_failed_status_read(self):
        identity = self.raw.request("status", name="Alice")["identityId"]

        def answer(run_, event, audit=True):
            return {"result": {"ok": False, "code": "not_found", "reason": "missing"}}

        with patch.object(self.host, "_operation", side_effect=answer) as operation:
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}},
            )
        self.assertEqual((result["ok"], result["code"], result["reason"]), (False, "not_found", "missing"))
        self.assertEqual(operation.call_count, 1)

    def test_job_stop_reports_a_refused_stop_instead_of_claiming_it(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        status = {"name": "Alice", "identityId": identity, "connectionState": "online",
                  "running": {"move": 7}, "ended": {}}

        def answer(run_, event, audit=True):
            if event["operation"] == "status":
                return {"result": {"ok": True, "data": dict(status)}}
            return {"result": {"ok": False, "code": "unauthorized", "reason": "not allowed"}}

        with patch.object(self.host, "_operation", side_effect=answer):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}},
            )
        self.assertEqual((result["ok"], result["code"], result["reason"]), (False, "unauthorized", "not allowed"))
        self.assertEqual((result["results"][0]["ok"], result["results"][0]["reason"]), (False, "not allowed"))

    def test_group_job_wait_counts_only_members_that_started(self):
        def status(name, identity, connection="online", running=None, ended=None):
            return {"name": name, "identityId": identity, "connectionState": connection,
                    "running": running or {}, "ended": ended or {}}

        rows = [
            {"index": 1, "name": "Alice", "identityId": "a", "ok": True,
             "data": status("Alice", "a", ended={"goto": {"job": 7, "reason": "arrived"}})},
            {"index": 2, "name": "Bob", "identityId": "b", "ok": True,
             "data": status("Bob", "b", connection="offline")},
        ]
        with patch.object(self.host, "_operation", return_value={"result": {"ok": True, "data": {"results": rows}}}):
            result = self.host._wait_job(
                ScriptRun("run", "test", self.source),
                {"target": "#miners", "job": {"kind": "goto", "ids": {"a": 7}}},
            )
        self.assertEqual((result["ok"], result["code"]), (True, "ok"))
        self.assertEqual(
            [(row["name"], row["ok"], row["code"], row["reason"]) for row in result["results"]],
            [("Alice", True, "ok", "arrived"), ("Bob", True, "ok", "no job")],
        )

    def test_group_job_stop_counts_only_members_that_started(self):
        def status(name, identity, connection="online", running=None):
            return {"name": name, "identityId": identity, "connectionState": connection,
                    "running": running or {}, "ended": {}}

        rows = [
            {"index": 1, "name": "Alice", "identityId": "a", "ok": True,
             "data": status("Alice", "a", running={"goto": 7})},
            {"index": 2, "name": "Bob", "identityId": "b", "ok": True,
             "data": status("Bob", "b", connection="offline")},
        ]
        with patch.object(self.host, "_operation", return_value={"result": {"ok": True, "data": {"results": rows}}}):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "#miners", "job": {"kind": "goto", "ids": {"a": 7}}},
            )
        self.assertEqual((result["ok"], result["code"]), (True, "ok"))
        self.assertEqual(
            [(row["name"], row["ok"], row["code"], row["reason"]) for row in result["results"]],
            [("Alice", True, "ok", "stopped"), ("Bob", True, "ok", "no job")],
        )
        self.assertEqual(self.raw.calls, [
            ("navigate", {"name": "Alice", "expectedIdentityId": "a", "mode": "stop", "job": 7}),
        ])

    def test_group_job_stop_stops_only_the_matching_member_jobs(self):
        def status(name, identity, running=None, connection="online"):
            return {"name": name, "identityId": identity, "connectionState": connection,
                    "running": {"move": running} if running is not None else {}, "ended": {}}

        rows = [
            {"index": 1, "name": "Alice", "identityId": "a", "ok": True, "data": status("Alice", "a", 7)},
            {"index": 2, "name": "Bob", "identityId": "b", "ok": True, "data": status("Bob", "b", 9)},
            {"index": 3, "name": "Carol", "identityId": "c", "ok": True,
             "data": status("Carol", "c", 4, connection="offline")},
        ]
        calls = []

        def answer(run_, event, audit=True):
            calls.append(event)
            if event["operation"] == "status":
                return {"result": {"ok": True, "data": {"results": [dict(row) for row in rows]}}}
            return {"result": {"ok": True, "code": "ok", "data": {}}}

        with patch.object(self.host, "_operation", side_effect=answer):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "#miners", "job": {"kind": "move", "ids": {"a": 7, "b": 8, "c": 4}}},
            )
        self.assertEqual((result["ok"], result["code"], result["reason"]), (False, "conflict", "offline"))
        self.assertEqual([(row["ok"], row["reason"]) for row in result["results"]],
                         [(True, "stopped"), (True, "replaced"), (False, "offline")])
        stops = [event for event in calls if event["operation"] == "move"]
        self.assertEqual([(event["target"], event["params"]) for event in stops],
                         [("#miners[1]", {"direction": "stop"})])

    def test_group_job_stop_reads_each_member_status_once_and_stays_identity_pinned(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        self.service.groups.create("miners")
        self.service.groups.add("miners", identity)
        answer = self.raw.request

        def request(method, **params):
            result = answer(method, **params)
            if method == "status":
                result["inputs"] = {"movementJob": 7, "actions": {}}
            return result

        self.raw.calls.clear()
        with patch.object(self.raw, "request", side_effect=request):
            result = self.host._stop_job(
                ScriptRun("run", "test", self.source),
                {"target": "#miners", "job": {"kind": "move", "ids": {identity: 7}}},
            )
        self.assertEqual((result["ok"], result["reason"]), (True, "stopped"))
        self.assertEqual(len([params for method, params in self.raw.calls if method == "status"]), 1)
        moves = [params for method, params in self.raw.calls if method == "move"]
        self.assertEqual(len(moves), 1)
        self.assertEqual(moves[0]["direction"], "stop")
        self.assertEqual(moves[0]["expectedIdentityId"], identity)

    def test_job_stop_already_ended_replaced_offline_teleport_and_missing_ids(self):
        identity = self.raw.request("status", name="Alice")["identityId"]
        run = ScriptRun("run", "test", self.source)

        def status(connection="online", running=None, ended=None):
            return {"name": "Alice", "identityId": identity, "connectionState": connection,
                    "running": running or {}, "ended": ended or {}}

        cases = (
            (status(ended={"move": {"job": 7, "reason": "duration elapsed"}}), True, "ok", "duration elapsed"),
            (status(ended={"move": {"job": 8, "reason": "duration elapsed"}}), True, "ok", "already ended"),
            (status(running={"move": 8}, ended={"move": {"job": 7, "reason": "replaced"}}), True, "ok", "replaced"),
            (status(connection="offline", running={"move": 7}), False, "conflict", "offline"),
        )
        for data, ok, code, reason in cases:
            with self.subTest(reason=reason):
                operations = []

                def answer(run_, event, audit=True, operations=operations, data=data):
                    operations.append(event["operation"])
                    return {"result": {"ok": True, "data": dict(data)}}

                with patch.object(self.host, "_operation", side_effect=answer):
                    result = self.host._stop_job(
                        run, {"target": "Alice", "job": {"kind": "move", "ids": {identity: 7}}}
                    )
                self.assertEqual((result["ok"], result["code"], result["reason"]), (ok, code, reason))
                self.assertEqual((result["results"][0]["ok"], result["results"][0]["code"],
                                  result["results"][0]["reason"]), (ok, code, reason))
                self.assertEqual(operations, ["status"])
        for job, reason in (
            ({"kind": "tp", "ids": {identity: 7}}, "a teleport cannot be stopped"),
            ({"kind": "move"}, "this job cannot be stopped; use the stop operation"),
            ({"kind": "mining"}, "this job cannot be stopped; use the stop operation"),
        ):
            with self.subTest(job=job):
                result = self.host._stop_job(run, {"target": "Alice", "job": job})
                self.assertEqual(result, {"ok": False, "code": "invalid_argument", "reason": reason, "results": []})

    def test_a_group_job_covers_every_member_that_started_one(self):
        data = {"jobs": [{"identityId": "a", "name": "Alice", "kind": "jump", "id": 4},
                         {"identityId": "b", "name": "Bob", "kind": "jump", "id": 9}], "accepted": 2}
        self.assertEqual(ScriptService._job(data), {"kind": "jump", "ids": {"a": 4, "b": 9}})
        mining = {"identityId": "a", "name": "Alice", "kind": "mining", "id": 7}
        self.assertEqual(ScriptService._job({"jobs": [mining], "accepted": 1}),
                         {"kind": "mining", "ids": {"a": 7}})
        self.assertIsNone(ScriptService._job({"accepted": 2}))
        self.assertIsNone(ScriptService._job({"jobs": [{"identityId": "a", "kind": "jump", "id": 1},
                                                       {"identityId": "b", "kind": "move", "id": 2}]}))

    def test_continuing_operations_name_their_job_for_scripts(self):
        self.start([self.op(2, "move", {"direction": "forward", "ticks": 40}), self.op(3, "status", {}),
                    self.op(4, "destroy", {"mode": "continuous"}), {"type": "done"}])
        self.wait_finished()
        results = {reply["id"]: reply["result"] for reply in self.runner.replies if "result" in reply}
        identity = self.raw.request("status", name="Alice")["identityId"]
        self.assertEqual(results[2]["job"]["kind"], "move")
        self.assertEqual(results[2]["job"]["ids"], {identity: 3})
        self.assertNotIn("job", results[3])
        self.assertEqual(results[4]["job"], {"kind": "mining", "ids": {identity: 4}})

    def test_wait_mining_pins_literal_bot_identity_between_polls(self):
        status = {**self.raw.request("status", name="Alice"), "mining": {"state": "active"}}
        identity, requests = status["identityId"], []
        def request(method, **params):
            requests.append(params)
            if params.get("expectedIdentityId") and params["expectedIdentityId"] != status["identityId"]:
                raise RuntimeControlError("identity_changed", "Bot identity changed")
            return status
        def replace_bot(*args):
            status["identityId"] = "22222222-2222-4222-8222-222222222222"
        with (
            patch.object(self.raw, "request", side_effect=request),
            patch.object(self.host, "_wait", side_effect=replace_bot),
        ):
            result = self.host._wait_mining(ScriptRun("run", "test", self.source), {"target": "Alice"})
        self.assertFalse(result["ok"])
        self.assertIn("identity changed", result["reason"])
        self.assertEqual(requests[-1]["expectedIdentityId"], identity)

    def test_wait_mining_protocol_and_short_timeout_at_low_operation_rate(self):
        self.start([{"type": "waitMining", "id": 2, "target": "Alice", "timeout": 0}, {"type": "done"}])
        self.wait_finished()
        result = next(reply["result"] for reply in self.runner.replies if reply["id"] == 2)
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "idle")
        self.host.config = replace(self.config, operations_per_second=1)
        run, clock = ScriptRun("wait", "test", self.source), [100.0]
        status = {**self.raw.request("status", name="Alice"), "mining": {"state": "active"}}
        self.host.ordered = lambda callback: callback()
        def pause(run, seconds):
            clock[0] += seconds
        with patch.object(self.raw, "request", return_value=status) as request, \
             patch.object(self.host, "_wait", side_effect=pause), \
             patch("endbot_core.scripting.time.monotonic", side_effect=lambda: clock[0]):
            result = self.host._wait_mining(run, {"target": "Alice", "timeout": 1})
        self.assertEqual(result["reason"], "timeout")
        self.assertEqual(request.call_count, 1)
        self.assertAlmostEqual(clock[0], 100.05)

    def test_revocation_is_checked_before_each_operation_and_cleanup_survives_it(self):
        self.runner = FakeRunner(
            [self.op(2, "move", {"direction": "forward"}), self.op(3, "look", {"yaw": 1, "pitch": 0})]
        )
        self.runner.after_reply = lambda reply: setattr(self, "allowed", False) if reply["id"] == 2 else None
        self.host.start(Script("test", "params {}", "r1"), [], self.source)
        self.wait_finished()
        self.assertFalse(any(op == "look" for op, _ in self.raw.calls))
        self.assertTrue(any(op == "move" and params["direction"] == "stop" for op, params in self.raw.calls))

    def test_cleanup_failure_is_reported_without_a_success_diagnostic(self):
        with patch.object(self.inputs, "cleanup", return_value=["unavailable"]):
            self.start([{"type": "done"}])
            self.wait_finished()
            deadline = time.monotonic() + 2
            while not self.notifications and time.monotonic() < deadline:
                time.sleep(0.01)
        output = "\n".join(line for result in self.notifications for line in result.log_messages or ())
        self.assertIn("input cleanup failed", output)
        self.assertNotIn("input cleanup completed", output)

    def test_stop_limits_and_shutdown(self):
        identity = self.start([self.op(2, "move", {"direction": "forward"}), {"type": "wait", "id": 3, "ticks": 100}])
        with self.assertRaises(ValueError):
            other = replace(self.host.config, controller_runs=1)
            with patch.object(self.host, "config", other):
                self.host.start(Script("other", "params {}", "r1"), [], self.source)
        self.assertEqual(self.host.stop(self.source, identity), 1)
        self.wait_finished()
        self.assertEqual(self.host.stop(self.source, "test"), 0)
        self.start([{"type": "wait", "id": 2, "ticks": 100}])
        self.host.ordered(self.host.close)
        self.wait_finished()

    def test_later_controller_input_is_not_cleaned_but_other_run_channels_are(self):
        with self.inputs.scope("run1", lambda: None):
            self.inputs.request("mine", name="Alice", mode="start")
            self.inputs.request("move", name="Alice", direction="forward")
            self.inputs.request("action", name="Alice", action="jump", mode="continuous")
        self.inputs.request("move", name="Alice", direction="left")
        self.raw.calls.clear()
        self.inputs.cleanup("run1")
        self.assertFalse(any(op == "move" for op, _ in self.raw.calls))
        self.assertEqual({op for op, _ in self.raw.calls}, {"action", "mine"})
        self.assertEqual(next(p for op, p in self.raw.calls if op == "mine")["loopId"], "loop-1")

    def test_crash_and_timeout_retire_only_affected_run(self):
        self.start([self.op(2, "move", {"direction": "forward"}), {"type": "error", "message": "crash"}])
        self.wait_finished()
        self.assertEqual([p["direction"] for op, p in self.raw.calls if op == "move"], ["forward", "stop"])
        self.host.config = replace(self.config, wall_seconds=1)
        self.start([])
        self.wait_finished()

    def test_operations_over_the_rate_wait_for_a_slot_and_the_log_notes_it_once(self):
        # BOT-031: a read-only loop without wait completes at the configured rate instead of ending the run.
        self.host.config = replace(self.config, operations_per_second=2, wall_seconds=0)
        started = time.monotonic()
        self.start([*(self.op(index, "status", {}) for index in range(2, 7)), {"type": "done"}])
        self.wait_finished()
        elapsed = time.monotonic() - started
        results = [reply["result"] for reply in self.runner.replies if "result" in reply]
        self.assertEqual(len(results), 5)
        self.assertTrue(all(result["ok"] for result in results))
        # Five operations at two per second need two full windows of waiting.
        self.assertGreaterEqual(elapsed, 1.9)
        deadline = time.monotonic() + 2
        while not any("ended" in line for line in self.logs()) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len([line for line in self.logs() if "wait for a free slot" in line]), 1)
        self.assertTrue(any("ended: completed" in line for line in self.logs()))

    def test_a_throttled_operation_still_ends_at_the_deadline_or_stop(self):
        self.host.config = replace(self.config, operations_per_second=1, wall_seconds=1)
        self.start([self.op(index, "look", {"yaw": index, "pitch": 0}) for index in range(2, 6)])
        self.wait_finished()
        self.assertLess(sum(op == "look" for op, _ in self.raw.calls), 3)
        self.host.config = replace(self.config, operations_per_second=1, wall_seconds=0)
        self.raw.calls.clear()
        identity = self.start([self.op(index, "look", {"yaw": index, "pitch": 0}) for index in range(2, 6)])
        deadline = time.monotonic() + 2
        while not any(op == "look" for op, _ in self.raw.calls) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(self.host.stop(self.source, identity), 1)
        self.wait_finished()
        self.assertEqual(sum(op == "look" for op, _ in self.raw.calls), 1)

    def test_throttle_waits_outside_the_ordered_server_task(self):
        self.host.config = replace(self.config, operations_per_second=1)
        run, clock, inside = ScriptRun("throttle", "test", self.source), [100.0], []
        run.calls.append(100.0)
        def pause(run, seconds):
            inside.append(seconds)
            clock[0] += seconds
        with patch.object(self.host, "_wait", side_effect=pause), \
             patch("endbot_core.scripting.time.monotonic", side_effect=lambda: clock[0]):
            self.host._throttle(run)
        self.assertEqual(inside, [1.0])
        self.assertTrue(run.throttled)
        self.assertEqual(list(run.calls), [101.0])

    def test_group_replacement_after_members_enumeration_is_rejected(self):
        group = self.service.groups.create("miners")
        self.service.groups.add("miners", "11111111-1111-4111-8111-111111111111")
        event = {"type": "members", "id": 2, "target": "#miners"}
        self.runner = FakeRunner([event, {**self.op(3, "move", {"direction": "forward"}), "target": "#miners[1]"}])

        def replace_group(reply):
            if reply["id"] == 2:
                self.service.groups.delete("miners")
                self.service.groups.create("miners")
                self.service.groups.add("miners", "11111111-1111-4111-8111-111111111111")

        self.runner.after_reply = replace_group
        self.host.start(Script("test", "params {}", "r1"), [], self.source)
        self.wait_finished()
        self.assertNotEqual(self.service.groups.get("miners").identity, group.identity)
        self.assertFalse(any(op == "move" for op, _ in self.raw.calls))

    def test_batch_ownership_per_request_auth_and_unreachable_cleanup(self):
        checks = []
        batch = [
            {
                "method": "move",
                "params": {
                    "name": "Alice",
                    "direction": "forward",
                    "expectedIdentityId": "11111111-1111-4111-8111-111111111111",
                },
            }
        ]
        with self.inputs.scope("run1", lambda: checks.append(True)):
            self.inputs.request("groupInputBatch", requests=batch)
            self.inputs.request("action", name="Alice", action="jump", mode="continuous")
        self.assertEqual(len(checks), len(self.raw.calls))
        with patch.object(self.raw, "request", side_effect=RuntimeControlError("unavailable", "offline")) as request:
            self.assertEqual(self.inputs.cleanup("run1"), ["offline"])
            self.assertEqual(request.call_count, 1)
        owned = self.inputs.owned("run1")
        self.assertEqual({item["channel"] for item in owned}, {"move", "jump"})
        self.assertTrue(all(item["stopping"] is True for item in owned))
        self.assertEqual(self.inputs.retry_stopping(), 2)
        self.assertEqual(self.inputs.owned("run1"), [])

    def test_parameter_form_rejects_recreated_group_and_declared_bot_requests_pin_uuid(self):
        old = self.service.groups.create("miners")
        self.service.groups.delete("miners")
        self.service.groups.create("miners")
        self.runner = FakeRunner([{"type": "done"}], [{"name": "g", "type": "group"}])
        self.host.start(
            Script("test", "params {}", "r1"),
            {"g": "#miners"},
            self.source,
            {"g": ("group", "#miners", old.identity, old.members)},
        )
        self.wait_finished()
        self.assertEqual([reply for reply in self.runner.replies if reply.get("args")], [])
        self.raw.calls.clear()
        self.runner = FakeRunner(
            [self.op(2, "move", {"direction": "forward"}), {"type": "done"}], [{"name": "name", "type": "bot"}]
        )
        self.host.start(Script("test", "params {}", "r1"), {"name": "Alice"}, self.source)
        self.wait_finished()
        first = next(params for method, params in self.raw.calls if method == "move")
        self.assertEqual(first["expectedIdentityId"], "11111111-1111-4111-8111-111111111111")

    def test_a_new_chain_for_a_bot_replaces_the_starters_earlier_one(self):
        chain = Script("chain", "params {}", "builtin:1", "builtin", "Endbot", "shared")
        schema = [{"name": "bot", "type": "bot"}]
        runners = []

        def factory(*args):
            runners.append(FakeRunner([], schema))
            return runners[-1]

        self.host.process_factory = factory

        def run_of(identity):
            deadline = time.monotonic() + 3
            run = next(run for run in self.host.active() if run.identity == identity)
            while not run.bot_pins and time.monotonic() < deadline:
                time.sleep(0.01)
            return run

        def request(run):
            # The chain's first request (after its steps parsed) is when it takes the Bot.
            runners[index[run.identity]].events.put({"type": "wait", "id": 2, "ticks": 0})
            deadline = time.monotonic() + 3
            while not run.claimed and time.monotonic() < deadline:
                time.sleep(0.01)

        index = {}

        def start(source):
            identity = self.host.start(chain, {"bot": "Alice"}, source)
            run = run_of(identity)
            index[identity] = len(runners) - 1
            return run

        first = start(self.source)
        request(first)
        # Another controller's chain for the same Bot is theirs: it keeps running.
        other = start(replace(self.source, player_id="someone"))
        request(other)
        second = start(self.source)
        # Steps that never parse make no request, so they never stop the earlier chain.
        time.sleep(0.1)
        self.assertFalse(first.canceled.is_set())
        request(second)
        self.assertTrue(first.canceled.wait(3))
        time.sleep(0.1)
        self.assertFalse(other.canceled.is_set())
        self.assertFalse(second.canceled.is_set())
        # An ordinary script never replaces anything.
        self.assertFalse(Script("chain", "params {}", "r1").one_run_per_bot)
        self.host.cancel()

    def test_a_chain_accepted_earlier_but_ready_later_does_not_replace_the_newer_one(self):
        chain = Script("chain", "params {}", "builtin:1", "builtin", "Endbot", "shared")
        schema = [{"name": "bot", "type": "bot"}]
        late = FakeRunner([], schema)
        held = late.events
        late.events = queue.Queue()  # its declaration has not arrived yet
        newer = FakeRunner([{"type": "wait", "id": 2, "ticks": 0}, {"type": "done"}], schema)
        runners = iter([late, newer])
        self.host.process_factory = lambda *args: next(runners)
        stale = self.host.start(chain, {"bot": "Alice"}, self.source)
        stale_run = next(run for run in self.host.active() if run.identity == stale)
        self.host.start(chain, {"bot": "Alice"}, self.source)
        deadline = time.monotonic() + 3
        while len(self.host.active()) > 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        # The newer chain claimed Alice and finished; the earlier one gets ready only now and is stopped.
        late.events = held
        late.events.put({"type": "wait", "id": 2, "ticks": 0})
        self.assertTrue(stale_run.canceled.wait(3))
        self.host.cancel()

    def test_stale_mining_poll_cannot_disown_a_newer_runs_loop(self):
        status = self.raw.request("status", name="Alice")
        first = {**status, "mining": {"loopId": "first"}}
        second = {**status, "mining": {"loopId": "second"}}
        with patch.object(self.raw, "request", side_effect=[status, first, status, second, second]):
            with self.inputs.scope("run1", lambda: None):
                self.inputs.request("mine", name="Alice", mode="start")
            with self.inputs.scope("run2", lambda: None):
                self.inputs.request("mine", name="Alice", mode="start")
            self.inputs.request("mine", name="Alice", mode="stop", loopId="first")
        self.raw.calls.clear()
        self.assertEqual(self.inputs.cleanup("run1"), [])
        self.inputs.cleanup("run2")
        self.assertEqual(self.raw.calls[0][1]["loopId"], "second")

    def test_lost_ack_retains_pinned_cleanup_and_later_inputs_replace_it(self):
        original = self.raw.request

        def lost_move(method, **params):
            if method == "move":
                raise RuntimeControlError("unavailable", "lost acknowledgement")
            return original(method, **params)

        with (
            self.inputs.scope("run1", lambda: None),
            patch.object(self.raw, "request", side_effect=lost_move),
            self.assertRaises(RuntimeControlError),
        ):
            self.inputs.request("move", name="Alice", direction="forward")
        self.raw.calls.clear()
        self.inputs.cleanup("run1")
        self.assertEqual(self.raw.calls[-1][1]["direction"], "stop")
        self.assertIn("expectedIdentityId", self.raw.calls[-1][1])
        with (
            self.inputs.scope("run2", lambda: None),
            patch.object(self.raw, "request", side_effect=lost_move),
            self.assertRaises(RuntimeControlError),
        ):
            self.inputs.request("move", name="Alice", direction="forward")
        self.inputs.request("move", name="Alice", direction="left")
        self.raw.calls.clear()
        self.inputs.cleanup("run2")
        self.assertEqual(self.raw.calls, [])

    def test_disabled_service_rejects_every_entry_without_constructing_runner(self):
        with patch.object(self.host, "config", ScriptConfig()), patch.object(self.host, "_process") as process:
            for argv in ([], ["list"], ["runs"], ["help"], ["menu"], ["show", "test"], ["run", "test"],
                         ["stop", "test"], ["delete", "test"], ["save", "test", "params {}"]):
                for source in (self.source, Principal()):
                    with self.subTest(argv=argv, console=source.player_id is None):
                        result = self.host.execute(argv, source)
                        self.assertFalse(result.accepted)
                        self.assertIn("Scripting is disabled", " ".join(result.messages))
            process.assert_not_called()

    def test_runner_declaration_line_errors_are_localized_and_invalid_schema_is_not_saved(self):
        for message in ("Script parameters must be an array", "Duplicate script parameter name",
                        "Invalid script parameter name", "Unknown script parameter type"):
            self.runner = FakeRunner([])
            self.runner.events = queue.Queue()
            self.runner.events.put({"type": "error", "message": f"script:4: {message}"})
            source = replace(self.source, language="ja", group_guard=script_forms.ScriptGuard(edit=True))
            result = self.host.execute(["save", "bad", "params {bad=1}"], source)
            self.assertFalse(result.accepted)
            self.assertIn("script:4", " ".join(result.messages))
            self.assertNotIn(message, " ".join(result.messages))
            self.assertEqual(self.store.list(), ())
        for schema in ({}, [{"name": "x", "type": "number"}] * 2):
            self.runner = FakeRunner([], schema)
            result = self.host.execute(["save", "bad", "params {}"],
                                       replace(self.source, group_guard=script_forms.ScriptGuard(edit=True)))
            self.assertFalse(result.accepted)
            self.assertEqual(self.store.list(), ())

    def test_raw_save_is_rejected_and_form_save_inspects_without_body_acceptance(self):
        self.assertFalse(self.host.execute(["save", "test", "params {}"], self.source).accepted)
        source = replace(self.source, group_guard=script_forms.ScriptGuard(edit=True))
        result = self.host.execute(["save", "test", "params {}"], source)
        self.assertTrue(result.accepted)
        self.assertEqual(self.store.get("test").source, "params {}")
        self.assertEqual(self.runner.replies, [])


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "scripts.json"
        self.config = ScriptConfig(enabled=True)
        self.store = ScriptStore(self.path, self.config)
        self.host = ScriptService(self.config, self.store, None, None, Path(directory.name), lambda source: True,
                                  process_factory=lambda *args: FakeRunner([]), bootstrap="trusted",
                                  resolve_owner=lambda gamertag: (
                                      ("xuid:999", "Carol") if gamertag == "Carol" else None))
        self.alice = Principal("player", player_id="a-uuid", xuid="111", name="Alice", grant_revision=0)
        self.bob = Principal("player", player_id="b-uuid", xuid="222", name="Bob", grant_revision=0)
        self.console = Principal()

    def save(self, source, name, text, revision=None):
        guard = script_forms.ScriptGuard(revision, None if revision is None else name, edit=True)
        return self.host.execute(["save", name, text], replace(source, group_guard=guard))

    def test_the_0_4_0_share_and_private_spellings_are_removed(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n").accepted)
        for argv in (["share", "mine"], ["private", "mine"]):
            with self.subTest(argv=argv):
                result = self.host.execute(argv, self.alice)
                self.assertFalse(result.accepted)
                self.assertEqual(result.code, "invalid_argument")
                self.assertIn("visibility <name> shared|private", str(result.messages))
        self.assertEqual(self.store.get("mine").visibility, "private")
        self.assertTrue(self.host.execute(["visibility", "mine", "shared"], self.alice).accepted)
        self.assertEqual(self.store.get("mine").visibility, "shared")
        self.assertFalse(self.host.execute(["visibility", "mine", "public"], self.alice).accepted)
        self.assertEqual(self.store.get("mine").visibility, "shared")

    def test_a_controller_runs_and_narrows_but_never_authors(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v1").accepted)
        self.assertTrue(self.host.execute(["visibility", "mine", "shared"], self.alice).accepted)
        self.assertTrue(self.save(self.alice, "theirs", "params {}\n").accepted)
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v2", self.store.get("mine").revision).accepted)
        # Alice becomes a controller: S6 lists what authoring is.
        controller = replace(self.alice, role="controller")
        before = self.store.get("mine")
        for argv in (["copy", "mine", "x"], ["rename", "mine", "other"], ["restore", "mine", "1"],
                     ["visibility", "mine", "shared"], ["edit", "mine"], ["import", "fresh"]):
            with self.subTest(argv=argv):
                result = self.host.execute(argv, controller)
                self.assertFalse(result.accepted)
                self.assertEqual(result.code, "unauthorized")
                self.assertIn("ask the operator for the scripter role", self.text(result))
        refused = self.save(controller, "new", "params {}\n")
        self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
        refused = self.save(controller, "mine", "params {}\n-- v3", before.revision)
        self.assertEqual((refused.accepted, refused.code), (False, "unauthorized"))
        self.assertEqual(self.store.get("mine"), before)
        self.assertEqual({script.name for script in self.store.list()}, {"mine", "theirs"})
        # Japanese players read it in Japanese.
        japanese = self.host.execute(["copy", "mine", "x"], replace(controller, language="ja"))
        self.assertIn("scripter ロール", self.text(japanese))
        # Running, private and deleting their own scripts only narrow what others can use.
        self.assertTrue(self.host.execute(["show", "mine"], controller).accepted)
        self.assertTrue(self.host.execute(["visibility", "mine", "private"], controller).accepted)
        self.assertTrue(self.host.execute(["delete", "theirs"], controller).accepted)
        # The console and scripters (and grants with no role recorded) still author.
        self.assertTrue(self.host.execute(["copy", "mine", "x"], replace(self.alice, role="scripter")).accepted)
        self.assertTrue(self.host.execute(["copy", "mine", "y"], self.alice).accepted)
        self.assertTrue(self.host.execute(["copy", "mine", "z"], self.console).accepted)
        # A caller that is not a Principal authors only if it is console-like (fails closed).
        self.assertFalse(ScriptService._author(SimpleNamespace(player_id="a-uuid", xuid=None)))
        self.assertTrue(ScriptService._author(SimpleNamespace(player_id=None, xuid=None)))

    def test_a_controllers_menus_leave_out_authoring(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n").accepted)
        self.assertTrue(self.host.execute(["visibility", "mine", "shared"], self.alice).accepted)
        controller = replace(self.alice, role="controller")

        def labels(screen):
            found = []
            for item in screen.items:
                found.append(item.text)
                action = getattr(item, "action", None)
                if isinstance(action, forms.Show) and isinstance(action.screen, forms.ActionScreen):
                    found.extend(button.text for button in action.screen.items)
            return found

        for source, author in ((self.alice, True), (controller, False)):
            with self.subTest(author=author):
                listing = script_view(self.host.execute(["menu"], source).data)
                self.assertEqual("+ New script..." in labels(listing), author)
                shown = labels(script_view(self.host.execute(["menu", "mine"], source).data))
                for authoring in ("Copy and edit...", "Edit lines...", "Rename..."):
                    self.assertEqual(authoring in shown, author, authoring)
                # The owner may still make it private and delete it.
                for kept in ("Run", "Make private", "Delete"):
                    self.assertIn(kept, shown)
        bob = replace(self.bob, role="controller")
        other = script_view(self.host.execute(["menu", "mine"], bob).data)
        self.assertTrue(other.content.startswith("Shared by Alice. Run it.\n"))
        self.assertTrue(self.host.execute(["visibility", "mine", "private"], self.alice).accepted)
        shown = labels(script_view(self.host.execute(["menu", "mine"], controller).data))
        self.assertNotIn("Share with controllers", shown)
        self.assertIn("Share with controllers", labels(script_view(self.host.execute(["menu", "mine"],
                                                                                    self.alice).data)))
        guard = script_forms.ScriptGuard(self.store.get("mine").revision, "mine")
        history = script_view(self.host.execute(["history", "mine"], replace(controller, group_guard=guard)).data)
        # Earlier revisions are listed, not restorable.
        self.assertFalse(any(isinstance(getattr(item, "action", None), forms.Show) for item in history.items))

    def text(self, result):
        return " ".join(result.messages)

    def test_owner_visibility_copy_history_and_restore(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v1").accepted)
        script = self.store.get("mine")
        self.assertEqual((script.owner, script.owner_name, script.visibility), ("xuid:111", "Alice", "private"))
        # Private: hidden from Bob, who cannot run, show, edit or delete it.
        self.assertNotIn("mine", self.text(self.host.execute(["list"], self.bob)))
        for argv in (["show", "mine"], ["run", "mine"], ["delete", "mine"], ["copy", "mine", "x"]):
            self.assertIn("does not exist", self.text(self.host.execute(argv, self.bob)), argv)
        self.assertIn("mine (yours, private)", self.text(self.host.execute(["list"], self.alice)))
        self.assertTrue(self.host.execute(["visibility", "mine", "shared"], self.alice).accepted)
        # Shared: Bob may run, show and copy, never change.
        self.assertIn("mine (Alice, shared)", self.text(self.host.execute(["list"], self.bob)))
        self.assertTrue(self.host.execute(["show", "mine"], self.bob).accepted)
        for argv in (["delete", "mine"], ["visibility", "mine", "private"], ["restore", "mine", "1"]):
            self.assertIn("Only the owner Alice", self.text(self.host.execute(argv, self.bob)), argv)
        stale = self.store.get("mine").revision
        self.assertIn("Only the owner", self.text(self.save(self.bob, "mine", "params {}\n-- bob", stale)))
        self.assertTrue(self.host.execute(["copy", "mine", "bobs"], self.bob).accepted)
        copy = self.store.get("bobs")
        self.assertEqual((copy.owner, copy.visibility, copy.source), ("xuid:222", "private", "params {}\n-- v1"))
        self.assertIn("already exists", self.text(self.host.execute(["copy", "mine", "bobs"], self.bob)))
        # History: each save keeps the previous source; restore brings it back as a new revision.
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v2", stale).accepted)
        self.assertEqual([r.source for r in self.store.get("mine").history], ["params {}\n-- v1"])
        self.assertIn("1: ", self.text(self.host.execute(["history", "mine"], self.alice)))
        self.assertTrue(self.host.execute(["restore", "mine", "1"], self.alice).accepted)
        restored = self.store.get("mine")
        self.assertEqual(restored.source, "params {}\n-- v1")
        self.assertEqual([r.source for r in restored.history], ["params {}\n-- v2", "params {}\n-- v1"])
        self.assertIn("out of range", self.text(self.host.execute(["restore", "mine", "9"], self.alice)))
        # The console is the operator: it sees and changes every script.
        self.assertTrue(self.host.execute(["visibility", "bobs", "private"], self.console).accepted)
        self.assertIn("bobs (Bob, private)", self.text(self.host.execute(["list"], self.console)))
        reloaded = ScriptStore(self.path, self.config).get("mine")
        self.assertEqual(reloaded, restored)

    def test_the_console_reassigns_a_scripts_owner_keeping_revision_and_history(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v1").accepted)
        first = self.store.get("mine")
        self.assertTrue(self.save(self.alice, "mine", "params {}\n-- v2", first.revision).accepted)
        before = self.store.get("mine")
        result = self.host.execute(["owner", "mine", "Carol"], self.console)
        self.assertTrue(result.accepted)
        self.assertIn("Script mine now belongs to Carol", self.text(result))
        after = self.store.get("mine")
        self.assertEqual((after.owner, after.owner_name), ("xuid:999", "Carol"))
        self.assertEqual((after.revision, after.history), (before.revision, before.history))
        self.assertEqual(ScriptStore(self.path, self.config).get("mine").owner, "xuid:999")
        # Ownership is not a source edit: only the owner entries changed.
        self.assertEqual((after.source, after.visibility, after.saved_at),
                         (before.source, before.visibility, before.saved_at))

    def test_a_player_cannot_reassign_a_scripts_owner(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n").accepted)
        result = self.host.execute(["owner", "mine", "Carol"], self.alice)
        self.assertEqual((result.accepted, result.code), (False, "unauthorized"))
        self.assertIn("Only the console can change owners", self.text(result))
        self.assertEqual(self.store.get("mine").owner, "xuid:111")

    def test_a_file_script_has_no_owner_to_reassign(self):
        self.host.files_directory.mkdir(exist_ok=True)
        (self.host.files_directory / "op.luau").write_text("params {}\n", encoding="utf-8")
        self.host.reload_files()
        self.assertTrue(self.store.get("op").file)
        result = self.host.execute(["owner", "op", "Carol"], self.console)
        self.assertEqual((result.accepted, result.code), (False, "invalid_argument"))
        self.assertIn("File scripts have no owner; the file is the source", self.text(result))

    def test_an_unknown_gamertag_is_refused(self):
        self.assertTrue(self.save(self.alice, "mine", "params {}\n").accepted)
        result = self.host.execute(["owner", "mine", "Nobody"], self.console)
        self.assertEqual((result.accepted, result.code), (False, "invalid_argument"))
        self.assertIn("Nobody is not a known player; they must have joined or be a controller", self.text(result))

    def test_history_is_bounded_and_legacy_scripts_are_claimed_by_their_next_editor(self):
        self.path.write_text(json.dumps({"version": 1, "scripts": [
            {"name": "old", "source": "params {}", "revision": "r0"}]}), encoding="utf-8")
        store = ScriptStore(self.path, self.config)
        self.host.store = store
        legacy = store.get("old")
        self.assertEqual((legacy.owner, legacy.visibility), (None, "shared"))
        self.assertIn("old (unowned, shared)", self.text(self.host.execute(["list"], self.bob)))
        revision = "r0"
        for index in range(12):
            self.assertTrue(self.save(self.bob, "old", f"params {{}}\n-- {index}", revision).accepted)
            revision = store.get("old").revision
        claimed = store.get("old")
        self.assertEqual((claimed.owner, claimed.owner_name, claimed.visibility), ("xuid:222", "Bob", "shared"))
        self.assertEqual(len(claimed.history), 10)
        self.assertIn("Only the owner Bob", self.text(self.save(self.alice, "old", "params {}", revision)))

    def test_menus_offer_owner_actions_only_to_the_owner(self):
        self.save(self.alice, "mine", "params {}\n")
        script = self.store.get("mine")
        own = button_texts(script_forms.script_screen(script, "en", True))
        other = button_texts(script_forms.script_screen(script, "en", False))
        self.assertEqual([button.text for button in script_forms.script_screen(script, "en", True).items],
                         ["Run", "Stop runs", "Edit lines...", "More...", "Scripts..."])
        self.assertIn("Share with controllers", own)
        self.assertNotIn("Edit lines...", other)
        self.assertNotIn("Delete", other)
        self.assertIn("Copy and edit...", other)
        copy = next(button for button in script_forms.script_screen(script, "en", False).items
                    if button.text == "Copy and edit...").action.screen
        self.assertEqual(copy.controls[-1].default_value, "mine_copy")
        self.assertIsNone(copy.guard.revision)
        self.host.execute(["visibility", "mine", "shared"], self.alice)
        self.assertIn("Only the owner", self.text(self.host.execute(["edit", "mine"], self.bob)))

    def test_line_editor_offers_the_whole_script_field_from_config(self):
        self.save(self.alice, "mine", "params {}\nlog('a')\n")
        label = "Edit all at once (UI pack)..."
        result = self.host.execute(["edit", "mine"], self.alice)
        self.assertNotIn(label, [item.text for item in screen(result, self.alice).items])
        host = ScriptService(replace(self.config, ui_pack_editor=True), self.store, None, None, self.path.parent,
                             lambda source: True, process_factory=lambda *args: FakeRunner([]), bootstrap="trusted")
        view = screen(host.execute(["edit", "mine"], self.alice), self.alice)
        self.assertIn(label, [item.text for item in view.items])
        script = self.store.get("mine")
        guard = script_forms.ScriptGuard(script.revision, "mine", edit=True, page=1)
        saved = host.execute(["save", "mine", "params {}\nlog('b')\n"], replace(self.alice, group_guard=guard))
        self.assertIn(label, [item.text for item in screen(saved, self.alice).items])

    def test_new_script_menus_carry_the_whole_script_setting(self):
        self.save(self.alice, "mine", "params {}\nlog('a')\n")
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                host = ScriptService(replace(self.config, ui_pack_editor=enabled), self.store, None, None,
                                     self.path.parent, lambda source: True,
                                     process_factory=lambda *args: FakeRunner([]), bootstrap="trusted")
                self.assertIs(host.execute(["menu"], self.alice).data["whole_editor"], enabled)
                self.assertIs(host.execute(["menu", "mine"], self.alice).data["whole_editor"], enabled)
                # The new-script screen's reply saves through the service like any other save.
                name = f"new{int(enabled)}"
                new = script_forms.new_screen("params {}\nlog(1)\n", whole_editor=enabled)
                values = (None, "params {}\nlog(2)", None, False) if enabled else (None, None)
                (argv,) = submit(new, *values, name)
                result = host.execute(list(argv), replace(self.alice, group_guard=script_forms.ScriptGuard(edit=True)))
                self.assertTrue(result.accepted)
                self.assertEqual(self.store.get(name).source,
                                 "params {}\nlog(2)\n" if enabled else "params {}\nlog(1)\n")

    def test_saves_from_menus_come_back_to_the_editor_or_the_new_script(self):
        result = self.save(self.alice, "mine", "params {}\nlog('a')\n")
        self.assertEqual(screen(result, self.alice).title, "mine")
        script = self.store.get("mine")
        guard = script_forms.ScriptGuard(script.revision, "mine", edit=True, page=1)
        result = self.host.execute(["save", "mine", "params {}\n"], replace(self.alice, group_guard=guard))
        self.assertTrue(result.accepted)
        self.assertIn("Tap a line", screen(result, self.alice).content)
        # Saving with the old revision again is refused instead of overwriting.
        stale = self.host.execute(["save", "mine", "params {}\n-- x"], replace(self.alice, group_guard=guard))
        self.assertIn("changed", self.text(stale))
        self.assertIsNone(self.save(self.console, "other", "params {}\n").view)


def button_texts(screen):
    """Button texts of a screen and of the action screens it opens."""
    texts = []
    for item in screen.items:
        texts.append(item.text)
        if isinstance(item.action, forms.Show) and isinstance(item.action.screen, forms.ActionScreen):
            texts += button_texts(item.action.screen)
    return texts


def submit(screen, *values):
    return forms.modal_commands(screen, json.dumps(list(values)))


class FileScriptTests(unittest.TestCase):
    """`<name>.luau` files in the operator's folder: shared, read-only, reloaded on demand."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        self.folder = self.data / "scripts"
        self.folder.mkdir()
        self.config = ScriptConfig(enabled=True)
        self.store = ScriptStore(self.data / "scripts.json", self.config)
        self.runner = lambda *args: FakeRunner([])
        self.host = ScriptService(self.config, self.store, None, None, self.data, lambda source: True,
                                  process_factory=lambda *args: self.runner(*args), bootstrap="trusted")
        self.alice = Principal("player", player_id="a-uuid", xuid="111", name="Alice", grant_revision=0)

    def text(self, result):
        return " ".join(result.messages)

    def write(self, name, text):
        (self.folder / name).write_bytes(text.encode("utf-8"))

    def test_files_load_shared_and_read_only(self):
        self.write("patrol.luau", "params {}\r\nlog('a')\r\n")
        self.write("notes.txt", "ignored")
        self.assertEqual(self.host.reload_files(), (("patrol",), []))
        script = self.store.get("PATROL")
        self.assertEqual((script.source, script.visibility, script.file), ("params {}\nlog('a')\n", "shared", True))
        self.assertIn("patrol (file, shared)", self.text(self.host.execute(["list"], self.alice)))
        self.assertTrue(self.host.execute(["show", "patrol"], self.alice).accepted)
        for argv in (["delete", "patrol"], ["rename", "patrol", "other"], ["visibility", "patrol", "shared"],
                     ["edit", "patrol"]):
            with self.subTest(argv=argv):
                self.assertIn("comes from a file", self.text(self.host.execute(argv, self.alice)))
        guard = script_forms.ScriptGuard(script.revision, "patrol", edit=True)
        self.assertIn("comes from a file", self.text(
            self.host.execute(["save", "patrol", "params {}\n"], replace(self.alice, group_guard=guard))))
        self.assertIn("already exists", self.text(self.host.execute(
            ["save", "patrol", "params {}\n"], replace(self.alice, group_guard=script_forms.ScriptGuard(edit=True)))))
        # A copy is an ordinary stored script of the copier.
        self.assertTrue(self.host.execute(["copy", "patrol", "mine"], self.alice).accepted)
        self.assertEqual(self.store.get("mine").owner, "xuid:111")
        screen = script_forms.script_screen(script, "en", self.host.can_edit(script, self.alice))
        self.assertIn("From scripts/patrol.luau", screen.content)
        self.assertNotIn("Edit lines...", [item.text for item in screen.items])
        # The file is never written to scripts.json.
        self.assertNotIn("patrol", (self.data / "scripts.json").read_text(encoding="utf-8"))

    def test_reload_replaces_files_and_reports_problems(self):
        self.write("a.luau", "params {}\n")
        self.host.reload_files()
        revision = self.store.get("a").revision
        self.host.reload_files()
        self.assertEqual(self.store.get("a").revision, revision)
        self.write("a.luau", "params {}\n-- v2\n")
        self.write("bad-name.luau", "params {}\n")
        self.write("empty.luau", "  \n")
        self.write("broken.luau", "params {")
        self.write("latin.luau", "")
        (self.folder / "latin.luau").write_bytes(b"params {}\n-- \xff\n")
        self.store.save("taken", "params {}\n", None, "xuid:111", "Alice")
        self.write("taken.luau", "params {}\n-- file\n")

        def runner(executable, source, *args):
            if source.startswith("params {}"):
                return FakeRunner([])
            fake = FakeRunner([])
            fake.events = queue.Queue()
            fake.events.put({"type": "error", "message": "script:1: Expected '}'"})
            return fake

        self.runner = runner
        result = self.host.execute(["reload"], self.alice)
        self.assertIn("Loaded 1 script files from scripts/", self.text(result))
        for name in ("bad-name.luau", "empty.luau", "broken.luau", "latin.luau", "taken.luau"):
            self.assertIn(name, self.text(result))
        self.assertIn("Script files reloaded by Alice: 1 loaded", result.log_messages[0])
        # A controller learns the clash; the console (the operator) also gets the stored script's owner.
        self.assertIn("taken.luau: Not loaded: a stored script named taken already exists", self.text(result))
        self.assertNotIn("(owner", self.text(result))
        console = self.text(self.host.execute(["reload"], Principal()))
        self.assertIn("named taken already exists (owner Alice)", console)
        self.assertNotEqual(self.store.get("a").revision, revision)
        self.assertEqual(self.store.get("taken").source, "params {}\n")
        for name in ("broken", "empty", "latin"):
            self.assertIn("does not exist", self.text(self.host.execute(["show", name], self.alice)))
        (self.folder / "a.luau").unlink()
        self.host.reload_files()
        self.assertIn("does not exist", self.text(self.host.execute(["show", "a"], self.alice)))

    def test_reload_keeps_files_it_could_not_check(self):
        # Review A1: busy run slots or a missing runner said nothing about the file but dropped every one.
        self.write("ok.luau", "params {}\n")
        for error in ("Script concurrency limit reached", "scripting runner not built/installed"):
            with self.subTest(error=error), patch.object(self.host, "inspect", side_effect=LocalizedError(error)):
                result = self.text(self.host.execute(["reload"], self.alice))
                self.assertIn("Loaded 1 script files", result)
                self.assertIn("ok.luau: Loaded without a declaration check: " + error, result)
                self.assertTrue(self.store.get("ok").file)
        # The file's own fault still drops it.
        with patch.object(self.host, "inspect", side_effect=LocalizedError(
                "Script declaration failed: {error}", error="script:1: boom")):
            self.assertIn("Loaded 0 script files", self.text(self.host.execute(["reload"], self.alice)))

    def test_reload_skips_checks_for_shadowed_files_and_caps_the_folder(self):
        self.store.save("taken", "params {}\n", None, "xuid:111", "Alice")
        self.write("taken.luau", "params {}\n")
        with patch.object(self.host, "inspect") as inspect:
            self.host.reload_files(self.alice)
        inspect.assert_not_called()
        self.host.config = replace(self.config, max_scripts=2)
        for name in ("a", "b", "c"):
            self.write(f"{name}.luau", "params {}\n")
        loaded, problems = self.host.reload_files()
        self.assertEqual(loaded, ("a", "b"))
        self.assertIn(("c.luau", "Too many script files (at most 2)"), [(n, str(e)) for n, e in problems])

    def test_bad_script_names_say_script(self):
        self.write("bad-name.luau", "params {}\n")
        _, problems = self.host.reload_files()
        self.assertIn("Script names must", str(problems[0][1]))
        guard = script_forms.ScriptGuard(edit=True)
        self.assertIn("Script names must", self.text(
            self.host.execute(["save", "no good", "params {}\n"], replace(self.alice, group_guard=guard))))

    def test_a_folder_that_is_not_a_directory_is_refused(self):
        self.folder.rmdir()
        self.folder.write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(LocalizedError, "regular directory"):
            self.host.reload_files()


class ScriptFormTests(unittest.TestCase):
    def setUp(self):
        self.script = Script("sample", "params {}\nfor i = 1, 2 do\n    log(i)\nend\n", "r1")

    def test_script_screen_shows_the_source_with_a_colored_gutter(self):
        content = script_forms.script_screen(self.script, "en", True).content
        self.assertIn("§71§r params {}\n§72§r for i = 1, 2 do\n§73§r     log(i)", content)
        long = Script("big", "".join(f"log({index})\n" for index in range(2000)), "r1")
        content = script_forms.script_screen(long, "en", True).content
        self.assertLess(len(content), script_forms.VIEW_CHARS + 500)
        self.assertIn("more lines; see /botscript show big", content)

    def test_previews_show_formatting_codes_as_text(self):
        # A shared script must not color, hide (§0) or scramble (§k) its own lines in the preview.
        script = Script("sneaky", 'params {}\nlog("§kgone")\n', "r1")
        previews = [
            script_forms.script_screen(script, "en", False).content,
            script_forms.lines_screen(script, 1).items[2].text,
            script_forms.line_screen(script, 1, 1).controls[0].text,
            "\n".join(script_forms.source_pages(script)),
        ]
        for preview in previews:
            with self.subTest(preview=preview):
                self.assertIn('log("\\u{a7}kgone")', preview)
                self.assertNotIn("§k", preview)
        # The line field keeps the real text, so saving it unchanged changes nothing.
        self.assertEqual(script_forms.line_screen(script, 1, 1).controls[1].default_value, 'log("§kgone")')

    def test_line_buttons_open_the_line_filled_in(self):
        screen = script_forms.lines_screen(self.script, 1)
        texts = [item.text for item in screen.items]
        self.assertEqual(texts[:3], ["+ Add a first line", "§81§r params {}", "§82§r for i = 1, 2 do"])
        self.assertEqual(texts[-3:], ["+ Add a line at the end", "Replace all from held book", "Back"])
        line = screen.items[3].action.screen
        self.assertEqual(line.controls[1].default_value, "    log(i)")
        self.assertEqual(line.guard, script_forms.ScriptGuard("r1", "sample", edit=True, page=1))
        # A client may send null for the label.
        self.assertEqual(submit(line, None, "    log(i * 2)", "", False),
                         (("save", "sample", "params {}\nfor i = 1, 2 do\n    log(i * 2)\nend\n"),))
        # A new line below takes the edited line's indentation unless it brings its own.
        self.assertEqual(submit(line, "    log(i)", "wait(1)", False),
                         (("save", "sample", "params {}\nfor i = 1, 2 do\n    log(i)\n    wait(1)\nend\n"),))
        self.assertEqual(submit(line, "    log(i)", "  wait(1)", True),
                         (("save", "sample", "params {}\nfor i = 1, 2 do\n  wait(1)\nend\n"),))
        # A paste that kept line breaks becomes several lines; nothing changed goes back to the editor.
        self.assertEqual(submit(line, "    a\r\n    b", "", False),
                         (("save", "sample", "params {}\nfor i = 1, 2 do\n    a\n    b\nend\n"),))
        self.assertEqual(submit(line, "    log(i)", "", False), (("edit", "sample", "1"),))
        with self.assertRaises(forms.FormResponseError):
            submit(line, "    log(i)", "", "yes")

    def test_whole_script_field_is_offered_only_when_enabled(self):
        texts = [item.text for item in script_forms.lines_screen(self.script, 1).items]
        self.assertNotIn("Edit all at once (UI pack)...", texts)
        screen = script_forms.lines_screen(self.script, 1, whole_editor=True)
        texts = [item.text for item in screen.items]
        self.assertEqual(texts[-4:], ["+ Add a line at the end", "Edit all at once (UI pack)...",
                                      "Replace all from held book", "Back"])
        whole = screen.items[-3].action.screen
        field = whole.controls[-1]
        self.assertTrue(field.multiline)
        self.assertEqual(field.default_value, self.script.source.removesuffix("\n"))
        self.assertEqual(whole.guard, script_forms.ScriptGuard("r1", "sample", edit=True, page=1))

    def test_new_script_offers_the_same_whole_script_field(self):
        plain = script_forms.new_screen("params {}\n", "row")
        self.assertEqual([getattr(control, "multiline", None) for control in plain.controls], [None, None, False])
        self.assertEqual(submit(plain, None, None, "row"), (("save", "row", "params {}\n"),))
        whole = script_forms.new_screen("params {}\nlog(1)\n", "row", whole_editor=True)
        # The template stays readable above the field: a client without the pack cannot use the field at all.
        self.assertIsNotNone(getattr(whole.controls[0], "text", None))
        field = whole.controls[1]
        self.assertTrue(field.multiline)
        self.assertEqual(field.default_value, "params {}\nlog(1)")
        self.assertEqual(submit(whole, None, "params {}\nlog(2)", None, False, "row"),
                         (("save", "row", "params {}\nlog(2)\n"),))
        # A reply that lost its line breaks is refused, as in the line editor's whole-script field.
        with self.assertRaisesRegex(forms.FormResponseError, "turn on Save as shown"):
            submit(whole, None, "params {} log(1)", None, False, "row")
        # Without the pack, Save as shown keeps the template whatever the collapsed field holds.
        self.assertEqual(submit(whole, None, "params {} log(1)", None, True, "row"),
                         (("save", "row", "params {}\nlog(1)\n"),))
        with self.assertRaises(forms.FormResponseError):
            submit(whole, None, "params {}\nlog(2)", None, "yes", "row")
        # A one-line template may stay one line.
        single = script_forms.new_screen("params {}\n", "", whole_editor=True)
        self.assertEqual(submit(single, None, "params { log(1) }", None, False, ""),
                         (("save", "", "params { log(1) }\n"),))
        # Copy and edit offers the same field.
        more = next(item for item in script_forms.script_screen(self.script, whole_editor=True).items
                    if item.text == "More...")
        copy = next(item for item in more.action.screen.items if item.text == "Copy and edit...")
        self.assertTrue(copy.action.screen.controls[1].multiline)

    def test_new_script_button_passes_the_setting_to_its_screens(self):
        def new_screens(screen):
            button = next(item for item in screen.items if item.text == "+ New script...")
            return [item.action.screen for item in button.action.screen.items]

        plain = new_screens(script_forms.list_screen((self.script,), "en"))
        self.assertFalse(any(getattr(control, "multiline", None) for control in plain[0].controls))
        whole = new_screens(script_forms.list_screen((self.script,), "en", whole_editor=True))
        self.assertTrue(whole[0].controls[1].multiline)

    def test_whole_script_field_saves_line_breaks_and_refuses_a_reply_without_them(self):
        whole = script_forms.source_screen(self.script, 2)
        # Unchanged text (even with trailing blank lines or CRLF) goes back to the editor page.
        self.assertEqual(submit(whole, None, self.script.source.replace("\n", "\r\n") + "\n"),
                         (("edit", "sample", "2"),))
        self.assertEqual(submit(whole, None, "params {}\nlog('a')  \n\n"),
                         (("save", "sample", "params {}\nlog('a')\n"),))
        # A client without the UI pack drops the line breaks; that reply must never replace the script.
        with self.assertRaisesRegex(forms.FormResponseError, "line breaks were lost"):
            submit(whole, None, "params {}for i = 1, 2 do    log(i)end")
        with self.assertRaises(forms.FormResponseError):
            submit(whole, None, 3)
        # A one-line script may stay one line.
        single = script_forms.source_screen(Script("one", "params {}\n", "r1"), 1)
        self.assertEqual(submit(single, None, "params {} log(1)"), (("save", "one", "params {} log(1)\n"),))

    def test_added_lines_ask_for_the_multiline_field(self):
        line = script_forms.line_screen(self.script, 1, 1)
        self.assertEqual([getattr(control, "multiline", None) for control in line.controls],
                         [None, False, True, None])
        add = script_forms.lines_screen(self.script, 1).items[0].action.screen
        self.assertTrue(add.controls[0].multiline)

    def test_lines_are_added_at_the_top_or_end_and_paged(self):
        screen = script_forms.lines_screen(self.script, 1)
        top, end = screen.items[0].action.screen, screen.items[-3].action.screen
        self.assertEqual(submit(top, "-- note"), (("save", "sample", "-- note\n" + self.script.source),))
        self.assertEqual(submit(end, "log('done')"), (("save", "sample", self.script.source + "log('done')\n"),))
        self.assertEqual(submit(end, ""), (("edit", "sample", "1"),))
        long = Script("big", "".join(f"log({index})\n" for index in range(90)), "r1")
        self.assertEqual(script_forms.edit_pages(long), 3)
        middle = [item.text for item in script_forms.lines_screen(long, 2).items]
        self.assertEqual(middle[0], "§841§r log(40)")
        self.assertIn("Previous page", middle)
        self.assertIn("Next page", middle)
        self.assertNotIn("+ Add a first line", middle)
        self.assertEqual(script_forms.lines_screen(long, 2).items[0].action.screen.guard.page, 2)

    def test_new_script_saves_the_template_under_the_typed_name(self):
        screen = script_forms.new_screen("params {}\n", "row")
        self.assertEqual(screen.controls[-1].default_value, "row")
        self.assertEqual(submit(screen, None, None, " row2 "), (("save", "row2", "params {}\n"),))
        self.assertTrue(screen.guard.edit)
        self.assertIsNone(screen.guard.revision)

    def test_param_controls_and_generated_values(self):
        script = Script("sample", "params {}", "r1")
        schema = [
            {"name": "g", "type": "group"},
            {"name": "b", "type": "bot"},
            {"name": "p", "type": "pos", "default": "~ ~ ~"},
            {"name": "n", "type": "number", "default": 2},
            {"name": "f", "type": "boolean", "default": False},
            {"name": "s", "type": "string", "default": "x"},
        ]
        group = type("G", (), {"name": "miners", "identity": "group-id", "members": ("bot-id",)})()
        screen = script_forms.run_screen(
            script, schema, [group], [{"name": "Alice", "identityId": "bot-id"}], {"x": 1, "y": 64, "z": 2}
        )
        self.assertIsInstance(screen.controls[0], forms.Dropdown)  # g
        self.assertIsInstance(screen.controls[1], forms.Dropdown)  # b
        self.assertIsInstance(screen.controls[4], forms.Toggle)  # f
        self.assertEqual(screen.controls[2].default_value, "1 64 2")
        self.assertEqual([control.label for control in screen.controls], [f"{s['name']} ({s['type']})" for s in schema])
        self.assertEqual(
            forms.modal_commands(screen, json.dumps([0, 0, "1 64 2", "3", True, "hello world"])),
            (("run", "sample", "g=#miners", "b=Alice", 'p="1 64 2"', "n=3", "f=true", 's="hello world"'),),
        )
        self.assertEqual(screen.guard.values["g"], "#miners")
        self.assertEqual(screen.guard.values["s"], "hello world")
        self.assertEqual(screen.guard.targets["g"], ("group", "#miners", "group-id", ("bot-id",)))
        self.assertEqual(screen.guard.targets["b"], ("bot", "Alice", "bot-id"))

    def test_templates_paged_source_and_hidden_menu(self):
        self.assertEqual(set(script_forms.TEMPLATES), {"Group row", "Simple patrol", "Mine at spots"})
        source = "x" * 4000
        pages = script_forms.source_pages(Script("sample", source, "r1"))
        self.assertGreater(len(pages), 1)
        self.assertEqual(sum(page.count("x") for page in pages), 4000)
        for enabled in (True, False):
            screen = forms.bot_list_screen(forms.BotListView((), scripting=enabled))
            self.assertEqual(any(button.text == "Scripts..." for button in screen.items), enabled)


class BuiltinScriptTests(unittest.TestCase):
    """Scripts shipped with Endbot: shared, read-only, owned by Endbot, never stored."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name)
        (self.data / "scripts").mkdir()
        shipped = self.data / "shipped"
        shipped.mkdir()
        (shipped / "kit.luau").write_bytes(b"params {}\r\nlog('kit')\r\n")
        self.builtins = load_builtins(shipped)
        self.config = ScriptConfig(enabled=True)
        self.store = ScriptStore(self.data / "scripts.json", self.config, self.builtins)
        self.host = ScriptService(self.config, self.store, None, None, self.data, lambda source: True,
                                  process_factory=lambda *args: FakeRunner([]), bootstrap="trusted")
        self.alice = Principal("player", player_id="a-uuid", xuid="111", name="Alice", grant_revision=0)

    def text(self, result):
        return " ".join(result.messages)

    def save(self, name, text, revision=None):
        guard = script_forms.ScriptGuard(revision, None if revision is None else name, edit=True)
        return self.host.execute(["save", name, text], replace(self.alice, group_guard=guard))

    def test_endbot_ships_the_chain_script(self):
        shipped = load_builtins()
        self.assertIn("chain", shipped)
        chain = shipped["chain"]
        self.assertEqual((chain.owner_name, chain.visibility, chain.builtin), ("Endbot", "shared", True))
        self.assertLess(len(chain.source.encode("utf-8")), SOURCE_BYTES)

    def test_built_ins_are_listed_shared_and_read_only(self):
        script = self.store.get("KIT")
        self.assertEqual((script.source, script.owner_name, script.visibility, script.builtin, script.file),
                         ("params {}\nlog('kit')\n", "Endbot", "shared", True, False))
        self.assertTrue(script.revision.startswith("builtin:"))
        self.assertIn("kit (Endbot, shared)", self.text(self.host.execute(["list"], self.alice)))
        self.assertTrue(self.host.can_run(script, self.alice))
        self.assertFalse(self.host.can_edit(script, self.alice))
        self.assertTrue(self.host.execute(["show", "kit"], self.alice).accepted)
        for argv in (["delete", "kit"], ["rename", "kit", "other"], ["visibility", "kit", "private"],
                     ["edit", "kit"], ["restore", "kit", "1"]):
            with self.subTest(argv=argv):
                self.assertIn("built into Endbot", self.text(self.host.execute(argv, self.alice)))
        self.assertIn("built into Endbot", self.text(self.save("kit", "params {}\n", script.revision)))
        self.assertIn("already exists", self.text(self.save("kit", "params {}\n")))
        self.assertIn("built into Endbot", self.text(self.host.execute(["owner", "kit", "Alice"], Principal())))
        # A copy is an ordinary stored script of the copier, and nothing built in is written to scripts.json.
        self.assertTrue(self.host.execute(["copy", "kit", "mine"], self.alice).accepted)
        self.assertEqual(self.store.get("mine").owner, "xuid:111")
        stored = json.loads((self.data / "scripts.json").read_text(encoding="utf-8"))["scripts"]
        self.assertEqual([row["name"] for row in stored], ["mine"])
        japanese = self.host.execute(["delete", "kit"], replace(self.alice, language="ja"))
        self.assertIn("Endbot に組み込まれています", self.text(japanese))

    def test_a_stored_script_saved_before_the_built_in_keeps_winning(self):
        path = self.data / "older.json"
        ScriptStore(path, self.config).save("kit", "params {}\n-- mine\n", None, "xuid:111", "Alice")
        store = ScriptStore(path, self.config, self.builtins)
        self.assertEqual((store.get("kit").owner, store.get("kit").source), ("xuid:111", "params {}\n-- mine\n"))
        # It stays the owner's to change; deleting it brings the built-in back.
        store.delete("kit", store.get("kit").revision)
        self.assertTrue(store.get("kit").builtin)

    def test_a_built_in_over_a_lowered_player_limit_still_starts(self):
        large = "params {}\n-- " + "x" * 100
        config = replace(self.config, max_script_bytes=32)
        seen, started = [], threading.Event()

        def factory(executable, source, bootstrap, operations, limits):
            seen.append(dict(limits))
            started.set()
            return FakeRunner([])

        host = ScriptService(config, self.store, None, None, self.data, lambda source: True,
                             process_factory=factory, bootstrap="trusted")
        builtin = Script("big", large, "builtin:test", BUILTIN_OWNER, "Endbot")
        host.start(builtin, [], self.alice)
        self.assertTrue(started.wait(2))
        self.assertGreater(len(large.encode("utf-8")), config.max_script_bytes)
        self.assertEqual(seen[0]["maxSourceBytes"], SOURCE_BYTES)

        self.store.save("mine", large, None, "xuid:111", "Alice")
        with self.assertRaisesRegex(LocalizedError, "too large"):
            host.start(self.store.get("mine"), [], self.alice)

    def test_a_file_with_a_built_in_name_is_not_loaded(self):
        (self.data / "scripts" / "kit.luau").write_text("params {}\n-- file\n", encoding="utf-8")
        loaded, problems = self.host.reload_files()
        self.assertEqual(loaded, ())
        self.assertEqual([(name, error.template) for name, error in problems],
                         [("kit.luau", "Not loaded: Endbot has a built-in script named {name}")])
        self.assertTrue(self.store.get("kit").builtin)


if __name__ == "__main__":
    unittest.main()


class FakeTag:
    def __init__(self, value):
        self.value = value


class FakeItem:
    def __init__(self, kind, pages=None):
        self.type = type("T", (), {"id": kind})()
        self.nbt = None if pages is None else {"pages": [{"text": FakeTag(page)} for page in pages]}


class BookWorld:
    """Stands in for the server-thread world: one player's main-hand item."""

    def __init__(self, item):
        self.item, self.written = item, None

    def held_book_pages(self, player_id, writable=False):
        from endbot_core.script_books import book_pages

        return book_pages(self.item, writable)

    def fill_held_book(self, player_id, pages, expected=None):
        # fill_book's checks without the endstone.nbt write.
        from endbot_core.script_books import written

        current = self.held_book_pages(player_id, writable=True)
        if written(current) and current != expected:
            raise LocalizedError("The book and quill is not empty; hold an empty one" if expected is None
                                 else "The book changed; check it again")
        self.written = pages


class BookTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = ScriptConfig(enabled=True, book_export=True)
        self.store = ScriptStore(Path(directory.name) / "scripts.json", self.config)
        self.world = BookWorld(FakeItem("minecraft:writable_book", ["params {}", "log('a')\n", "", ""]))
        self.host = ScriptService(self.config, self.store, Mock(world=self.world), None, Path(directory.name),
                                  lambda source: True, process_factory=lambda *args: FakeRunner([]),
                                  bootstrap="trusted")
        self.alice = Principal("player", player_id="a-uuid", xuid="111", name="Alice", grant_revision=0)
        self.bob = Principal("player", player_id="b-uuid", xuid="222", name="Bob", grant_revision=0)

    def text(self, result):
        return " ".join(result.messages)

    def test_pages_round_trip_by_whole_lines(self):
        from endbot_core.script_books import BOOK_PAGE_CHARS, pages_to_source, source_to_pages

        self.assertEqual(pages_to_source(["a\nb", "c\n", "d", "  "]), "a\nb\nc\nd\n")
        source = "".join(f"line {index} " + "x" * 40 + "\n" for index in range(30))
        pages = source_to_pages(source)
        self.assertTrue(all(len(page) <= BOOK_PAGE_CHARS for page in pages))
        self.assertEqual(pages_to_source(pages), source)
        with self.assertRaisesRegex(LocalizedError, "Line 2 is longer"):
            source_to_pages("ok\n" + "y" * (BOOK_PAGE_CHARS + 1))
        with self.assertRaisesRegex(LocalizedError, "does not fit in one book"):
            source_to_pages("z" * BOOK_PAGE_CHARS + "\n" + ("z" * BOOK_PAGE_CHARS + "\n") * 50)
        with self.assertRaisesRegex(LocalizedError, "empty"):
            pages_to_source(["", " "])

    def test_import_creates_then_revises_and_respects_ownership(self):
        result = self.host.execute(["import", "fromBook"], self.alice)
        self.assertIn("imported from the book (2 lines)", self.text(result))
        script = self.store.get("frombook")
        self.assertEqual((script.name, script.source, script.owner), ("fromBook", "params {}\nlog('a')\n", "xuid:111"))
        self.world.item = FakeItem("minecraft:written_book", ["params {}\n-- v2"])
        self.assertTrue(self.host.execute(["import", "FROMBOOK"], self.alice).accepted)
        script = self.store.get("frombook")
        self.assertEqual((script.name, script.source), ("fromBook", "params {}\n-- v2\n"))
        self.assertEqual(len(script.history), 1)
        self.host.execute(["visibility", "fromBook", "shared"], self.alice)
        self.assertIn("Only the owner Alice", self.text(self.host.execute(["import", "fromBook"], self.bob)))
        self.world.item = FakeItem("minecraft:stick")
        self.assertIn("Hold a book", self.text(self.host.execute(["import", "other"], self.alice)))
        self.assertIn("only to players", self.text(self.host.execute(["import", "other"], Principal())))

    def test_export_fills_only_an_empty_book_and_can_be_disabled(self):
        self.host.execute(["import", "mine"], self.alice)
        self.assertIn("not empty", self.text(self.host.execute(["export", "mine"], self.alice)))
        self.world.item = FakeItem("minecraft:writable_book")
        self.assertIn("written into the book (1 pages)", self.text(self.host.execute(["export", "mine"], self.alice)))
        self.assertEqual(self.world.written, ["params {}\nlog('a')"])
        # Others may export only scripts they can see.
        self.assertIn("does not exist", self.text(self.host.execute(["export", "mine"], self.bob)))
        self.host.config = replace(self.config, book_export=False)
        self.assertIn("disabled", self.text(self.host.execute(["export", "mine"], self.alice)))
        self.assertNotIn("Write into held book",
                         button_texts(script_forms.script_screen(self.store.get("mine"), "en", True)))
        self.assertIn("Write into held book",
                      button_texts(script_forms.script_screen(self.store.get("mine"), "en", True, True)))

    def menu(self, source, **guard):
        return replace(source, group_guard=script_forms.ScriptGuard(**guard))

    def test_importing_an_unchanged_book_saves_no_revision(self):
        self.host.execute(["import", "mine"], self.alice)
        script = self.store.get("mine")
        for source in (self.alice, self.menu(self.alice, revision=script.revision, name="mine")):
            result = self.host.execute(["import", "mine"], source)
            self.assertIn("already has the book's source", self.text(result))
            self.assertIsNone(result.view)
            self.assertIsNone(menu_view(result, source))
        self.assertEqual(self.store.get("mine").revision, script.revision)

    def test_copy_names_fit_the_name_limit(self):
        script = Script("sixteen_letters_", "params {}\n", "r1")
        copy = next(item for item in script_forms.script_screen(script, "en", False).items
                    if item.text == "Copy and edit...").action.screen
        self.assertEqual(copy.controls[-1].default_value, "sixteen_let_copy")

    def test_menu_replace_from_a_book_shows_the_book_first(self):
        self.host.execute(["import", "mine"], self.alice)
        script = self.store.get("mine")
        self.world.item = FakeItem("minecraft:writable_book", ["params {}\n-- v2"])
        result = self.host.execute(["import", "mine"], self.menu(self.alice, revision=script.revision, name="mine"))
        confirm = screen(result, self.alice)
        self.assertIsInstance(confirm, forms.ConfirmScreen)
        self.assertIn("(2 lines) with the book below (2 lines)", confirm.content)
        self.assertIn("§72§r -- v2", confirm.content)
        self.assertEqual(self.store.get("mine").source, "params {}\nlog('a')\n")
        # The book changed after it was shown: nothing is saved.
        self.world.item = FakeItem("minecraft:writable_book", ["params {}\n-- v3"])
        stale = self.host.execute(["import", "mine"], replace(self.alice, group_guard=confirm.action.guard))
        self.assertIn("The book changed", self.text(stale))
        self.world.item = FakeItem("minecraft:writable_book", ["params {}\n-- v2"])
        done = self.host.execute(["import", "mine"], replace(self.alice, group_guard=confirm.action.guard))
        self.assertIn("imported from the book", self.text(done))
        self.assertEqual(self.store.get("mine").source, "params {}\n-- v2\n")
        # A new script from a book never overwrites an existing name.
        self.assertIn("already exists", self.text(self.host.execute(["import", "mine"], self.menu(self.alice))))

    def test_menu_export_overwrites_a_written_book_after_showing_it(self):
        self.host.execute(["import", "mine"], self.alice)
        revision = self.store.get("mine").revision
        self.world.item = FakeItem("minecraft:writable_book", ["my long draft", ""])
        self.assertIn("add overwrite", self.text(self.host.execute(["export", "mine"], self.alice)))
        result = self.host.execute(["export", "mine"], self.menu(self.alice, revision=revision, name="mine"))
        confirm = screen(result, self.alice)
        self.assertIsInstance(confirm, forms.ConfirmScreen)
        self.assertIn("(2 pages)", confirm.content)
        self.assertIn("my long draft", confirm.content)
        self.assertIsNone(self.world.written)
        self.world.item = FakeItem("minecraft:writable_book", ["other text"])
        self.assertIn("The book changed", self.text(
            self.host.execute(list(confirm.action.commands[0]), replace(self.alice, group_guard=confirm.action.guard))))
        self.world.item = FakeItem("minecraft:writable_book", ["my long draft", ""])
        self.assertIn("written into the book", self.text(
            self.host.execute(list(confirm.action.commands[0]), replace(self.alice, group_guard=confirm.action.guard))))
        self.assertEqual(self.world.written, ["params {}\nlog('a')"])
        self.world.item = FakeItem("minecraft:written_book", ["signed"])
        self.assertIn("Hold a book and quill", self.text(
            self.host.execute(["export", "mine"], self.menu(self.alice, revision=revision, name="mine"))))
        # The menu's Overwrite is the typed command plus its check that the book is the one shown.
        self.assertEqual(confirm.action.commands, (("export", "mine", "overwrite"),))
        self.world.item, self.world.written = FakeItem("minecraft:writable_book", ["another draft"]), None
        self.assertIn("written into the book", self.text(self.host.execute(["export", "mine", "overwrite"],
                                                                           self.alice)))
        self.assertEqual(self.world.written, ["params {}\nlog('a')"])
        self.world.item = FakeItem("minecraft:written_book", ["signed"])
        self.assertIn("Hold a book and quill", self.text(self.host.execute(["export", "mine", "overwrite"],
                                                                           self.alice)))

    def test_a_parameterless_script_starts_from_the_menu(self):
        self.store.save("plain", "params {}\n")
        self.host.inspect = lambda script, source: Declaration([], ())
        started = []

        def start(script, values, source, targets, requires=None):
            started.append((script.name, values, targets, requires))
            return "run-9"

        self.host.start = start
        result = self.host.execute(["parameters", "plain"], self.alice)
        # The run is held to the declaration this inspection read (S3).
        self.assertEqual(started, [("plain", [], None, ())])
        self.assertIn("Script plain started: run-9", self.text(result))
        self.assertEqual(strip_colors(result.messages[0]), "/botscript run plain")

    def test_fill_book_writes_pages_into_the_item_tag(self):
        from endbot_core.script_books import fill_book

        nbt = types.ModuleType("endstone.nbt")
        nbt.CompoundTag, nbt.ListTag, nbt.StringTag = dict, list, FakeTag
        with patch.dict(sys.modules, {"endstone": types.ModuleType("endstone"), "endstone.nbt": nbt}):
            item = fill_book(FakeItem("minecraft:writable_book", []), ["a", "b"])
        self.assertEqual([page["text"].value for page in item.nbt["pages"]], ["a", "b"])
        with self.assertRaisesRegex(LocalizedError, "Hold a book and quill"):
            fill_book(FakeItem("minecraft:written_book", []), ["a"])
        written = FakeItem("minecraft:writable_book", ["draft"])
        with self.assertRaisesRegex(LocalizedError, "not empty"):
            fill_book(written, ["a"])
        with self.assertRaisesRegex(LocalizedError, "book changed"):
            fill_book(written, ["a"], ["other"])
        with patch.dict(sys.modules, {"endstone": types.ModuleType("endstone"), "endstone.nbt": nbt}):
            item = fill_book(written, ["a"], ["draft"])
        self.assertEqual([page["text"].value for page in item.nbt["pages"]], ["a"])

    def test_a_script_without_params_gets_a_clear_message(self):
        host = ScriptService(self.config, self.store, Mock(world=self.world), None, Path("."), lambda source: True,
                             process_factory=lambda *args: FakeRunner.__new__(FakeRunner), bootstrap="trusted")
        runner = FakeRunner([])
        runner.events.get()  # drop the params event: the script finished without declaring
        runner.events.put({"type": "done"})
        host.process_factory = lambda *args: runner
        self.assertIn("params {}", self.text(host.execute(["import", "noparams"], self.alice)))


SYNTAX_SCHEMA = ({"name": "group", "type": "group"}, {"name": "origin", "type": "pos", "default": "~ ~ ~"},
                 {"name": "spacing", "type": "number", "default": 2},
                 {"name": "mode", "type": "choice", "choices": ["once", "continuous"], "default": "once"})


class SyntaxTests(unittest.TestCase):
    def args(self, values):
        groups = Mock(get=lambda name: type("G", (), {"name": name})())
        return arguments(list(SYNTAX_SCHEMA), values, groups=groups, bots=[], origin={"x": 1, "y": 64, "z": 2})

    def test_named_arguments_follow_positional_ones(self):
        result = self.args(["#miners", "spacing=3"])
        self.assertEqual((result["origin"], result["spacing"], result["mode"]), ({"x": 1, "y": 64, "z": 2}, 3, "once"))
        moved = self.args(["#miners", "mode=continuous", "origin=0 70 0"])
        self.assertEqual(moved["origin"], {"x": 0, "y": 70, "z": 0})
        for values, message in ((["#miners", "spacing=3", "~ ~ ~"], "must come before"),
                                (["#miners", "group=#x"], "given twice"),
                                (["#miners", "spacing=1", "spacing=2"], "given twice"),
                                (["#miners", "mode=twice"], "Invalid script argument: mode"),
                                (["#miners", "~ ~ ~", "1", "once", "extra"], "Too many")):
            with self.subTest(values=values), self.assertRaisesRegex(LocalizedError, message):
                self.args(values)
        # An undeclared name=value is an ordinary positional value.
        self.assertEqual(arguments([{"name": "text", "type": "string"}], ["note=hi"], groups=None, bots=[]),
                         {"text": "note=hi"})

    def test_choice_declarations(self):
        self.assertEqual(declarations(list(SYNTAX_SCHEMA))["mode"]["choices"], ["once", "continuous"])
        for spec, message in (({"choices": []}, "declarations"), ({"choices": ["a", "a"]}, "declarations"),
                              ({"choices": ["a", 1]}, "declarations"), ({"choices": ["a"], "default": "b"}, "default"),
                              ({}, "declarations")):
            with self.subTest(spec=spec), self.assertRaisesRegex(LocalizedError, message):
                declarations([{"name": "m", "type": "choice", **spec}])
        with self.assertRaisesRegex(LocalizedError, "declarations"):
            declarations([{"name": "n", "type": "number", "choices": ["a"]}])

    def test_choice_is_a_dropdown_in_the_run_form(self):
        screen = script_forms.run_screen(Script("s", "params {}", "r1"), list(SYNTAX_SCHEMA[2:]), [], [], None)
        self.assertIsInstance(screen.controls[1], forms.Dropdown)
        self.assertEqual(screen.controls[1].options, ("once", "continuous"))
        forms.modal_commands(screen, json.dumps(["5", 1]))
        self.assertEqual(screen.guard.values, {"spacing": "5", "mode": "continuous"})

    def test_rename_keeps_history_and_ownership(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = ScriptConfig(enabled=True)
        store = ScriptStore(Path(directory.name) / "scripts.json", config)
        host = ScriptService(config, store, None, None, Path(directory.name), lambda source: True,
                             process_factory=lambda *args: FakeRunner([]), bootstrap="trusted")
        alice = Principal("player", player_id="a-uuid", xuid="111", name="Alice", grant_revision=0)
        bob = Principal("player", player_id="b-uuid", xuid="222", name="Bob", grant_revision=0)
        store.save("row", "params {}\n-- 1", None, "xuid:111", "Alice")
        store.save("row", "params {}\n-- 2", store.get("row").revision, "xuid:111", "Alice")
        store.save("other", "params {}", None, "xuid:111", "Alice")
        store.set_visibility("row", "shared", store.get("row").revision)
        self.assertIn("Only the owner", " ".join(host.execute(["rename", "row", "bobrow"], bob).messages))
        self.assertIn("already exists", " ".join(host.execute(["rename", "row", "OTHER"], alice).messages))
        self.assertTrue(host.execute(["rename", "row", "line"], alice).accepted)
        renamed = store.get("line")
        self.assertEqual((renamed.name, renamed.owner, renamed.visibility, len(renamed.history)),
                         ("line", "xuid:111", "shared", 1))
        self.assertTrue(host.execute(["rename", "line", "Line"], alice).accepted)
        self.assertEqual(store.get("line").name, "Line")
        with self.assertRaises(LocalizedError):
            store.get("row")
