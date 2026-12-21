"""Tests for endbot.toml loading and validation (docs/OPERATIONS.md, "Configuration")."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from endbot_cli.config import DEFAULT_ASK_MODEL, DEFAULT_CONTROL_PORT, DEFAULT_WEB_LOCAL_PORT, ConfigError, load_config


class ConfigTests(unittest.TestCase):
    def test_scripting_defaults_and_boolean_opt_in(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertFalse(load_config(self.path).scripting.enabled)
        self.assertEqual(load_config(self.path).scripting.runner, "")
        for value, expected in (("false", False), ("true", True)):
            self.write(base + f"[scripting]\nenabled={value}\nrunner='custom/runner'\n")
            self.assertIs(load_config(self.path).scripting.enabled, expected)
            self.assertEqual(load_config(self.path).scripting.runner, "custom/runner")
        for setting, key in (
            ('enabled="true"', "scripting.enabled"),
            ("enabled=1", "scripting.enabled"),
            ("runner=false", "scripting.runner"),
            ("enabld=true", "scripting.enabld"),
        ):
            with self.subTest(setting=setting):
                self.write(base + f"[scripting]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)
        self.write("scripting=false\n" + base)
        with self.assertRaisesRegex(ConfigError, "scripting"):
            load_config(self.path)

    def test_web_defaults_off_and_takes_a_boolean(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertFalse(load_config(self.path).web.enabled)
        self.write(base + "[web]\nenabled=true\n")
        self.assertTrue(load_config(self.path).web.enabled)
        for setting, key in (('enabled="true"', "web.enabled"), ("enabld=true", "web.enabld")):
            with self.subTest(setting=setting):
                self.write(base + f"[web]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)

    def test_web_local_defaults_types_and_port_bounds(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        web = load_config(self.path).web
        self.assertFalse(web.local)
        self.assertEqual(web.local_port, DEFAULT_WEB_LOCAL_PORT)
        self.write(base + "[web]\nlocal=true\nlocal-port=20002\n")
        web = load_config(self.path).web
        self.assertTrue(web.local)
        self.assertEqual(web.local_port, 20002)
        for setting, key in (
            ('local="true"', "web.local"),
            ("local=1", "web.local"),
            ('local-port="20002"', "web.local-port"),
            ("local-port=true", "web.local-port"),
            ("local-port=0", "web.local-port"),
            ("local-port=65536", "web.local-port"),
            ("local-port=1.5", "web.local-port"),
            ("local_port=20002", "web.local_port"),
            ("bundle-directory='x'", "web.bundle-directory"),
        ):
            with self.subTest(setting=setting):
                self.write(base + f"[web]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)

    def test_web_local_port_collisions_are_refused_only_in_local_mode(self):
        base = ("[server]\npath='server'\n[controllers]\ngamertags=[]\n"
                "[runtime]\ncontrol-port=20000\n[endbotd]\nlink-port=20001\n")
        self.write(base + "[web]\nlocal=true\nlocal-port=20000\n")
        with self.assertRaisesRegex(ConfigError, "runtime.control-port"):
            load_config(self.path)
        self.write(base + "[web]\nlocal=true\nlocal-port=20001\n")
        with self.assertRaisesRegex(ConfigError, "endbotd.link-port"):
            load_config(self.path)
        self.write(base + "[web]\nlocal=false\nlocal-port=20000\n")
        self.assertEqual(load_config(self.path).web.local_port, 20000)

    def test_ask_defaults_custom_values_bounds_types_and_unknown_keys(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        ask = load_config(self.path).ask
        self.assertFalse(ask.enabled)
        self.assertFalse(ask.debug_log)
        self.assertEqual(ask.mode, "decision")
        self.assertEqual(ask.model, DEFAULT_ASK_MODEL)
        self.assertEqual(ask.llm_model, "gemini-3.5-flash-lite")
        self.assertEqual(ask.confirm_below, 0.8)
        self.assertEqual(ask.timeout_seconds, 10)
        self.assertEqual(ask.per_player_per_minute, 6)

        self.write(base + "[ask]\nenabled=true\ndebug-log=true\nmode='llm'\nmodel='gemini-decision-2.5-pro.a'\n"
                          "llm-model='gemma-3-12b-it'\nconfirm-below=0.35\n"
                          "timeout-seconds=30\nper-player-per-minute=60\n")
        ask = load_config(self.path).ask
        self.assertTrue(ask.enabled)
        self.assertTrue(ask.debug_log)
        self.assertEqual(ask.mode, "llm")
        self.assertEqual(ask.model, "gemini-decision-2.5-pro.a")
        self.assertEqual(ask.llm_model, "gemma-3-12b-it")
        self.assertEqual(ask.confirm_below, 0.35)
        self.assertEqual(ask.timeout_seconds, 30)
        self.assertEqual(ask.per_player_per_minute, 60)
        for value, expected in (("0", 0.0), ("1", 1.0), ("0.0", 0.0), ("1.0", 1.0)):
            with self.subTest(confirm_below=value):
                self.write(base + f"[ask]\nconfirm-below={value}\n")
                self.assertEqual(load_config(self.path).ask.confirm_below, expected)

        for setting, key in (
            ('enabled="true"', "ask.enabled"),
            ("enabled=1", "ask.enabled"),
            ('debug-log="true"', "ask.debug-log"),
            ("debug-log=1", "ask.debug-log"),
            ("mode=5", "ask.mode"),
            ("mode='LLM'", "ask.mode"),
            ("mode='decisions'", "ask.mode"),
            ("model=5", "ask.model"),
            ("model='gemini-decision-'", "ask.model"),
            ("model='Gemini-decision-2'", "ask.model"),
            ("model='gemini-decision-" + "a" * 33 + "'", "ask.model"),
            ("llm-model=5", "ask.llm-model"),
            ("llm-model='Gemini-3.5-flash-lite'", "ask.llm-model"),
            ("llm-model='local-model'", "ask.llm-model"),
            ("llm-model='gemini-'", "ask.llm-model"),
            ("llm-model='gemma-" + "a" * 49 + "'", "ask.llm-model"),
            ("confirm-below=true", "ask.confirm-below"),
            ("confirm-below='0.8'", "ask.confirm-below"),
            ("confirm-below=-0.1", "ask.confirm-below"),
            ("confirm-below=1.1", "ask.confirm-below"),
            ("timeout-seconds=true", "ask.timeout-seconds"),
            ("timeout-seconds=1.5", "ask.timeout-seconds"),
            ("timeout-seconds=0", "ask.timeout-seconds"),
            ("timeout-seconds=31", "ask.timeout-seconds"),
            ("per-player-per-minute=true", "ask.per-player-per-minute"),
            ("per-player-per-minute=1.5", "ask.per-player-per-minute"),
            ("per-player-per-minute=0", "ask.per-player-per-minute"),
            ("per-player-per-minute=61", "ask.per-player-per-minute"),
            ("key-path='elsewhere/key'", "ask.key-path"),
            ("enabledd=true", "ask.enabledd"),
        ):
            with self.subTest(setting=setting):
                self.write(base + f"[ask]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)
        self.write("ask=false\n" + base)
        with self.assertRaisesRegex(ConfigError, "ask"):
            load_config(self.path)

    def test_web_origin_and_trusted_site_are_carried_as_written(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base + "[web]\nenabled=true\norigin='https://a.example'\n[web.trusted-site]\nenabled=true\n"
                          "name='A'\nkeys=[{kid='a', public-key-file='a.pem'}]\n")
        web = load_config(self.path).web
        self.assertEqual(web.origin, "https://a.example")
        self.assertEqual(web.trusted_site["keys"][0]["kid"], "a")
        for setting, key in (("origin=5", "web.origin"), ("trusted-site=5", "web.trusted-site"),
                             ("[web.trusted-site]\nnam='A'", "web.trusted-site.nam"),
                             ("[web.trusted-site]\nenabled=1", "web.trusted-site.enabled")):
            with self.subTest(setting=setting):
                self.write(base + f"[web]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)

    def test_events_watched_blocks_default_and_bounds(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertEqual(load_config(self.path).events.max_watched_blocks, 2048)
        self.write(base + "[events]\nmax-watched-blocks=0\n")
        self.assertEqual(load_config(self.path).events.max_watched_blocks, 0)
        self.assertFalse(load_config(self.path).events.chat)
        self.write(base + "[events]\nchat=true\n")
        self.assertTrue(load_config(self.path).events.chat)
        self.write(base + "[events]\nchat='yes'\n")
        with self.assertRaisesRegex(ConfigError, "events.chat"):
            load_config(self.path)
        for value in ("-1", "16385", "true", "'2048'", "1.5"):
            with self.subTest(value=value):
                self.write(base + f"[events]\nmax-watched-blocks={value}\n")
                with self.assertRaisesRegex(ConfigError, "events.max-watched-blocks"):
                    load_config(self.path)
        # The poll period is fixed at 4 ticks so the registry's guarantee stays true; it is not a setting.
        self.write(base + "[events]\nblock-poll-ticks=2\n")
        with self.assertRaisesRegex(ConfigError, "events.block-poll-ticks"):
            load_config(self.path)

    def test_permissions_defaults_and_visibility_values(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        permissions = load_config(self.path).permissions
        self.assertEqual((permissions.bots_default, permissions.groups_default), ("shared", "shared"))
        self.write(base + '[permissions]\nbots-default="private"\ngroups-default="shared"\n')
        permissions = load_config(self.path).permissions
        self.assertEqual((permissions.bots_default, permissions.groups_default), ("private", "shared"))
        for key, value in (("bots-default", '"public"'), ("groups-default", '"Shared"'),
                           ("groups-default", "true"), ("bots-default", "1"), ("bots-default", "''")):
            with self.subTest(key=key, value=value):
                self.write(base + f"[permissions]\n{key}={value}\n")
                with self.assertRaisesRegex(ConfigError, f"permissions.{key}"):
                    load_config(self.path)
        self.write(base + '[permissions]\nbots-default="shared"\nvisibility="private"\n')
        with self.assertRaisesRegex(ConfigError, "permissions.visibility"):
            load_config(self.path)

    def test_bot_limits_defaults_and_bounds(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        limits = load_config(self.path).limits
        self.assertEqual((limits.max_bots, limits.reserved_player_slots, limits.max_bots_per_controller), (0, 1, 0))
        self.write(base + "[limits]\nmax-bots=8\nreserved-player-slots=2\nmax-bots-per-controller=3\n")
        limits = load_config(self.path).limits
        self.assertEqual((limits.max_bots, limits.reserved_player_slots, limits.max_bots_per_controller), (8, 2, 3))
        for setting, key in (
            ('max-bots="8"', "limits.max-bots"),
            ("max-bots=-1", "limits.max-bots"),
            ("max-bots=-2", "limits.max-bots"),
            ("reserved-player-slots=-1", "limits.reserved-player-slots"),
            ("reserved-player-slots=true", "limits.reserved-player-slots"),
            ('max-bots-per-controller="3"', "limits.max-bots-per-controller"),
            ("max-bots-per-controller=-1", "limits.max-bots-per-controller"),
            ("max-bots-per-controller=true", "limits.max-bots-per-controller"),
            ("max-bot=8", "limits.max-bot"),
            ("max-bots-per-controllr=2", "limits.max-bots-per-controllr"),
        ):
            with self.subTest(setting=setting):
                self.write(base + f"[limits]\n{setting}\n")
                with self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)

    def test_hotbar_sync_settings_defaults_and_bounds(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertEqual(load_config(self.path).runtime.hotbar_sync_interval_ticks, 4)
        self.assertEqual(load_config(self.path).runtime.hotbar_sync_resend_ticks, 20)
        for key, attribute, maximum in (
            ("hotbar-sync-interval-ticks", "hotbar_sync_interval_ticks", 1200),
            ("hotbar-sync-resend-ticks", "hotbar_sync_resend_ticks", 72000),
        ):
            for value in (1, 10, maximum):
                self.write(base + f"[runtime]\n{key}={value}\n")
                self.assertEqual(getattr(load_config(self.path).runtime, attribute), value)
            for value in ("0", str(maximum + 1), "true", '"4"', "4.5"):
                self.write(base + f"[runtime]\n{key}={value}\n")
                with self.subTest(key=key, value=value), self.assertRaisesRegex(ConfigError, key):
                    load_config(self.path)

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / "endbot.toml"

    def write(self, text: str) -> None:
        self.path.write_text(text, encoding="utf-8")

    def test_valid_config_loads(self) -> None:
        self.write("[server]\npath = 'server'\n\n[controllers]\ngamertags = [\"ExampleTag\"]\n")
        config = load_config(self.path)
        self.assertEqual(config.server.path, "server")
        self.assertEqual(config.server.transport, "nethernet")
        self.assertEqual(config.controllers.gamertags, ("ExampleTag",))
        self.assertEqual(config.runtime.control_port, DEFAULT_CONTROL_PORT)

    def test_nethernet_signalling_defaults_to_direct_and_lan_is_a_choice(self) -> None:
        self.write("[server]\npath='server'\n[controllers]\ngamertags=[]\n")
        self.assertEqual(load_config(self.path).server.nethernet_signalling, "direct")
        self.write("[server]\npath='server'\nnethernet-signalling='lan'\n[controllers]\ngamertags=[]\n")
        self.assertEqual(load_config(self.path).server.nethernet_signalling, "lan")
        for value in ('"services"', '"Direct"', '""', "1", "true"):
            with self.subTest(value=value):
                self.write(f"[server]\npath='server'\nnethernet-signalling={value}\n[controllers]\ngamertags=[]\n")
                with self.assertRaisesRegex(ConfigError, "server.nethernet-signalling"):
                    load_config(self.path)

    def test_transport_is_explicit_and_validated(self) -> None:
        self.write("[server]\npath='server'\ntransport=\"nethernet\"\n[controllers]\ngamertags=[]\n")
        self.assertEqual(load_config(self.path).server.transport, "nethernet")
        self.write("[server]\npath='server'\ntransport=\"raknet\"\n[controllers]\ngamertags=[]\n")
        with self.assertRaisesRegex(ConfigError, "NetherNet-only"):
            load_config(self.path)
        for transport in ('"auto"', '"RakNet"', '""', "1", "true", "[]"):
            with self.subTest(transport=transport):
                self.write(f"[server]\npath='server'\ntransport={transport}\n[controllers]\ngamertags=[]\n")
                with self.assertRaisesRegex(ConfigError, "server.transport"):
                    load_config(self.path)

    def test_control_port_is_configurable(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = []\n[runtime]\ncontrol-port = 1\n")
        config = load_config(self.path)
        self.assertEqual(config.runtime.control_port, 1)

    def test_chunk_radius_defaults_and_bounds(self) -> None:
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertEqual(load_config(self.path).runtime.chunk_radius, 5)
        for value in (2, 10, 32):
            self.write(base + f"[runtime]\nchunk-radius={value}\n")
            self.assertEqual(load_config(self.path).runtime.chunk_radius, value)
        for value in ("1", "33", "2.5", '"2"', "true"):
            with self.subTest(value=value):
                self.write(base + f"[runtime]\nchunk-radius={value}\n")
                with self.assertRaisesRegex(ConfigError, "runtime.chunk-radius"):
                    load_config(self.path)

    def test_ui_language_defaults_to_auto_and_is_validated(self) -> None:
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n"
        self.write(base)
        self.assertEqual(load_config(self.path).ui.language, "auto")
        for value in ("auto", "en", "ja"):
            self.write(base + f'[ui]\nlanguage="{value}"\n')
            self.assertEqual(load_config(self.path).ui.language, value)
        for value in ('"fr"', '"JA"', '""', "1", "true"):
            with self.subTest(value=value):
                self.write(base + f"[ui]\nlanguage={value}\n")
                with self.assertRaisesRegex(ConfigError, "ui.language"):
                    load_config(self.path)
        self.write(base + '[ui]\nlocale="ja"\n')
        with self.assertRaisesRegex(ConfigError, "ui.locale"):
            load_config(self.path)

    def test_scripting_os_limits_defaults_overrides_and_validation(self):
        base = "[server]\npath='server'\n[controllers]\ngamertags=[]\n[scripting]\n"
        self.write(base)
        config = load_config(self.path).scripting
        self.assertTrue(config.os_confinement)
        self.assertEqual(config.process_memory_bytes, 268435456)
        self.assertEqual(config.cpu_seconds, 60)
        self.assertTrue(config.book_export)
        self.assertTrue(config.chat_logs)
        self.assertFalse(config.ui_pack_editor)
        self.write(base + "os-confinement=false\nprocess-memory-bytes=0\ncpu-seconds=2\nbook-export=false\n"
                   "chat-logs=false\nui-pack-editor=true\n")
        config = load_config(self.path).scripting
        self.assertTrue(config.ui_pack_editor)
        self.assertFalse(config.book_export)
        self.assertFalse(config.chat_logs)
        self.assertFalse(config.os_confinement)
        self.assertEqual(config.process_memory_bytes, 0)
        self.assertEqual(config.cpu_seconds, 2)
        for setting, value in (
            ("os-confinement", "0"), ("os-confinement", "'false'"),
            ("process-memory-bytes", "true"), ("process-memory-bytes", "100663295"),
            ("process-memory-bytes", "-1"), ("cpu-seconds", "true"),
            ("cpu-seconds", "-1"), ("cpu-seconds", "2147483648"), ("book-export", "1"), ("chat-logs", "1"),
            ("ui-pack-editor", "'yes'"), ("replies", "1"), ("replies", "'quiet'"),
        ):
            with self.subTest(setting=setting, value=value):
                self.write(base + f"{setting}={value}\n")
                with self.assertRaisesRegex(ConfigError, f"scripting.{setting}"):
                    load_config(self.path)

    def test_absolute_server_path_is_kept(self) -> None:
        self.write(f"[server]\npath = '{self.root.as_posix()}'\n[controllers]\ngamertags = []\n")
        config = load_config(self.path)
        resolved = config.server.resolve(self.root)
        self.assertTrue(resolved.is_absolute())
        self.assertEqual(resolved, self.root)

    def test_relative_server_path_resolves_against_the_instance(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = []\n")
        config = load_config(self.path)
        self.assertEqual(config.server.resolve(self.root), self.root / "server")

    def test_missing_file_names_the_fix(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        message = str(caught.exception)
        self.assertIn("endbot.toml", message)
        self.assertIn("missing", message)
        self.assertIn("endbot setup", message)

    def test_invalid_toml_names_the_file(self) -> None:
        self.write("[server\npath = 'server'\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("invalid TOML", str(caught.exception))

    def test_numeric_gamertag_is_rejected_with_quoting_hint(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = [1234]\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        message = str(caught.exception)
        self.assertIn("controllers.gamertags[0]", message)
        self.assertIn("quote", message)
        self.assertIn("1234", message)

    def test_float_gamertag_is_rejected(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = [1.5]\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("quote", str(caught.exception))

    def test_empty_gamertag_is_rejected(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = [\"\"]\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("empty", str(caught.exception))

    def test_non_array_gamertags_is_rejected(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = \"ExampleTag\"\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("controllers.gamertags", str(caught.exception))

    def test_unknown_top_level_key_is_named(self) -> None:
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = []\n[contro]\nport = 1\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("contro", str(caught.exception))

    def test_unknown_section_key_is_named(self) -> None:
        self.write("[server]\npath = 'server'\npaht = 'x'\n[controllers]\ngamertags = []\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("server.paht", str(caught.exception))

    def test_missing_server_path_is_named(self) -> None:
        self.write("[server]\n[controllers]\ngamertags = []\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("server.path", str(caught.exception))

    def test_missing_controllers_section_is_named(self) -> None:
        self.write("[server]\npath = 'server'\n")
        with self.assertRaises(ConfigError) as caught:
            load_config(self.path)
        self.assertIn("controllers", str(caught.exception))

    def test_control_port_bounds(self) -> None:
        for value in ("0", "65536", '"19142"', "true"):
            with self.subTest(value=value):
                self.write(
                    f"[server]\npath = 'server'\n[controllers]\ngamertags = []\n[runtime]\ncontrol-port = {value}\n"
                )
                with self.assertRaises(ConfigError) as caught:
                    load_config(self.path)
                self.assertIn("runtime.control-port", str(caught.exception))
        self.write("[server]\npath = 'server'\n[controllers]\ngamertags = []\n[runtime]\ncontrol-port = 65535\n")
        self.assertEqual(load_config(self.path).runtime.control_port, 65535)


if __name__ == "__main__":
    unittest.main()
