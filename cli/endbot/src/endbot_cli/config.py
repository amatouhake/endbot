"""Typed loading and validation of ``endbot.toml`` (docs/OPERATIONS.md, "Configuration").

``endbot.toml`` is the only file operators edit. Every error names the file,
the offending key, and the fix so the operator can repair the file by hand.
Identifiers (GamerTags) must be strings and numbers must be quoted; TOML
quoting style itself cannot be re-checked after parsing, so only value types
are validated here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from endbot_cli.compat import tomllib

DEFAULT_CONTROL_PORT = 19142
DEFAULT_LINK_PORT = 19143
DEFAULT_WEB_LOCAL_PORT = 19144
DEFAULT_ASK_MODEL = "gemini-decision-2"
DEFAULT_ASK_MODE = "decision"
DEFAULT_ASK_LLM_MODEL = "gemini-3.5-flash-lite"
ASK_MODEL = re.compile(r"^gemini-decision-[0-9a-z.-]{1,32}$")
ASK_LLM_MODEL = re.compile(r"^(gemini|gemma)-[0-9a-z.-]{1,48}$")
ASK_MODES = ("decision", "llm")
DEFAULT_CHUNK_RADIUS = 5
DEFAULT_TRANSPORT = "nethernet"
# BDS 1.26.70 removed RakNet and the server.properties transport key; Bots use NetherNet.
TRANSPORTS = ("nethernet",)
# direct dials server-port over HTTP; lan needs UDP 7551, which one program per machine can own.
DEFAULT_NETHERNET_SIGNALLING = "direct"
NETHERNET_SIGNALLINGS = ("direct", "lan")
SECTIONS = (
    "server", "controllers", "runtime", "endbotd", "limits", "ui", "scripting", "permissions", "events", "web", "ask"
)
LANGUAGES = ("auto", "en", "ja")
DEFAULT_LANGUAGE = "auto"
VISIBILITIES = ("shared", "private")


class ConfigError(ValueError):
    """``endbot.toml`` is invalid; the message names file, key, and fix."""


@dataclass(frozen=True, slots=True)
class ServerConfig:
    path: str
    transport: str = DEFAULT_TRANSPORT
    nethernet_signalling: str = DEFAULT_NETHERNET_SIGNALLING

    def resolve(self, instance_root: Path) -> Path:
        """Return the BDS directory; relative paths resolve against the instance."""

        candidate = Path(self.path)
        return candidate if candidate.is_absolute() else instance_root / candidate


@dataclass(frozen=True, slots=True)
class ControllersConfig:
    gamertags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RuntimeConfig:
    control_port: int = DEFAULT_CONTROL_PORT
    chunk_radius: int = DEFAULT_CHUNK_RADIUS
    hotbar_sync_interval_ticks: int = 4
    hotbar_sync_resend_ticks: int = 20


@dataclass(frozen=True, slots=True)
class EndbotdConfig:
    link_port: int = DEFAULT_LINK_PORT


@dataclass(frozen=True, slots=True)
class LimitsConfig:
    max_bots: int = 0
    reserved_player_slots: int = 1
    max_bots_per_controller: int = 0
    max_watches_per_controller: int = 32
    max_triggers_per_controller: int = 8
    max_watched_blocks_per_controller: int = 1024


@dataclass(frozen=True, slots=True)
class UiConfig:
    language: str = DEFAULT_LANGUAGE


@dataclass(frozen=True, slots=True)
class ScriptingConfig:
    enabled: bool = False
    runner: str = ""
    os_confinement: bool = True
    process_memory_bytes: int = 268435456
    cpu_seconds: int = 60
    book_export: bool = True
    chat_logs: bool = True
    ui_pack_editor: bool = False
    replies: str = "failures"


@dataclass(frozen=True, slots=True)
class PermissionsConfig:
    bots_default: str = "shared"
    groups_default: str = "shared"


# Positions the server watches for block.change, all watches and triggers together
# (EVENT_MEASUREMENTS.md#block-changes).
DEFAULT_MAX_WATCHED_BLOCKS = 2048
# The interest set lists every watched cell in one 1 MiB link frame (endbotd.occurrences.MAX_WATCHED_BLOCKS).
MAX_WATCHED_BLOCKS = 16384


@dataclass(frozen=True, slots=True)
class EventsConfig:
    max_watched_blocks: int = DEFAULT_MAX_WATCHED_BLOCKS
    # player.chat is opt-in: the locked Endstone raises chat before a pack's mute runs
    # (EVENT_MEASUREMENTS.md#presence-and-chat).
    chat: bool = False


@dataclass(frozen=True, slots=True)
class WebConfig:
    enabled: bool = False
    local: bool = False
    local_port: int = DEFAULT_WEB_LOCAL_PORT
    origin: str = ""
    display_name: str = ""
    # Written by `endbot web deploy`; neither is secret.
    account_id: str = ""
    worker_name: str = ""
    # [web.trusted-site] as written (docs/WEB.md P12): endbotd and `endbot doctor` validate it.
    trusted_site: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AskConfig:
    enabled: bool = False
    debug_log: bool = False
    mode: str = DEFAULT_ASK_MODE
    model: str = DEFAULT_ASK_MODEL
    llm_model: str = DEFAULT_ASK_LLM_MODEL
    confirm_below: float = 0.8
    timeout_seconds: int = 10
    per_player_per_minute: int = 6


@dataclass(frozen=True, slots=True)
class EndbotConfig:
    server: ServerConfig
    controllers: ControllersConfig
    runtime: RuntimeConfig
    endbotd: EndbotdConfig = EndbotdConfig()
    limits: LimitsConfig = LimitsConfig()
    ui: UiConfig = UiConfig()
    scripting: ScriptingConfig = ScriptingConfig()
    permissions: PermissionsConfig = PermissionsConfig()
    events: EventsConfig = EventsConfig()
    web: WebConfig = WebConfig()
    ask: AskConfig = AskConfig()


def _fail(path: Path, key: str, problem: str, fix: str) -> ConfigError:
    return ConfigError(f"{path}: key {key!r} {problem}; {fix}")


def _require_table(path: Path, document: dict[str, Any], name: str) -> dict[str, Any]:
    table = document.get(name)
    if table is None:
        raise _fail(
            path, name, "is missing", f"add a [{name}] section as shown in docs/OPERATIONS.md, \"Configuration\""
        )
    if not isinstance(table, dict):
        raise _fail(path, name, "must be a table", f"write it as a [{name}] section")
    return table


def _reject_unknown_keys(path: Path, table: dict[str, Any], section: str, known: tuple[str, ...]) -> None:
    for key in table:
        if key not in known:
            raise _fail(
                path,
                f"{section}.{key}",
                "is not recognized",
                f"remove it or fix the spelling (known keys: {', '.join(known)})",
            )


def _load_server(path: Path, document: dict[str, Any]) -> ServerConfig:
    table = _require_table(path, document, "server")
    _reject_unknown_keys(path, table, "server", ("path", "transport", "nethernet-signalling"))
    if "path" not in table:
        raise _fail(path, "server.path", "is missing", "add [server] path = 'server' (the BDS directory)")
    value = table["path"]
    if not isinstance(value, str) or not value:
        raise _fail(path, "server.path", "must be a non-empty string", "quote the value, e.g. path = 'server'")
    transport = table.get("transport", DEFAULT_TRANSPORT)
    if not isinstance(transport, str) or transport not in TRANSPORTS:
        raise _fail(
            path,
            "server.transport",
            f"must be 'nethernet', found {transport!r}",
            'Endbot and BDS 1.26.70 are NetherNet-only: remove [server] transport or set it to "nethernet" '
            "(the key selects only the Bot runtime transport; BDS no longer has one)",
        )
    signalling = table.get("nethernet-signalling", DEFAULT_NETHERNET_SIGNALLING)
    if not isinstance(signalling, str) or signalling not in NETHERNET_SIGNALLINGS:
        raise _fail(
            path,
            "server.nethernet-signalling",
            f"must be one of {NETHERNET_SIGNALLINGS}, found {signalling!r}",
            'use nethernet-signalling = "direct" (HTTP on server-port, the default) or "lan" (UDP 7551 discovery)',
        )
    return ServerConfig(path=value, transport=transport, nethernet_signalling=signalling)


def _load_controllers(path: Path, document: dict[str, Any]) -> ControllersConfig:
    table = _require_table(path, document, "controllers")
    _reject_unknown_keys(path, table, "controllers", ("gamertags",))
    if "gamertags" not in table:
        raise _fail(
            path,
            "controllers.gamertags",
            "is missing",
            'add [controllers] gamertags = ["ExampleTag"] (an empty list is allowed)',
        )
    value = table["gamertags"]
    if not isinstance(value, list):
        raise _fail(path, "controllers.gamertags", "must be an array of strings", 'e.g. gamertags = ["ExampleTag"]')
    gamertags: list[str] = []
    for index, entry in enumerate(value):
        key = f"controllers.gamertags[{index}]"
        if isinstance(entry, (bool, int, float)):
            raise _fail(
                path,
                key,
                f"must be a string, found number {entry!r}",
                f'quote the GamerTag, e.g. "{entry}" (identifiers are always strings)',
            )
        if not isinstance(entry, str):
            raise _fail(path, key, f"must be a string, found {type(entry).__name__}", 'e.g. "ExampleTag"')
        if not entry:
            raise _fail(path, key, "is empty", "remove the entry or use the real GamerTag")
        gamertags.append(entry)
    return ControllersConfig(gamertags=tuple(gamertags))


def _load_runtime(path: Path, document: dict[str, Any]) -> RuntimeConfig:
    table = document.get("runtime", {})
    if not isinstance(table, dict):
        raise _fail(path, "runtime", "must be a table", "write it as a [runtime] section")
    _reject_unknown_keys(
        path,
        table,
        "runtime",
        ("control-port", "chunk-radius", "hotbar-sync-interval-ticks", "hotbar-sync-resend-ticks"),
    )
    sync_values = []
    for key, default, maximum in (
        ("hotbar-sync-interval-ticks", 4, 1200),
        ("hotbar-sync-resend-ticks", 20, 72000),
    ):
        setting = table.get(key, default)
        if isinstance(setting, bool) or not isinstance(setting, int) or not 1 <= setting <= maximum:
            raise _fail(path, f"runtime.{key}", f"must be an integer from 1 to {maximum}", f"use {key} = {default}")
        sync_values.append(setting)
    radius = table.get("chunk-radius", DEFAULT_CHUNK_RADIUS)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 2 <= radius <= 32:
        raise _fail(
            path,
            "runtime.chunk-radius",
            "must be an integer from 2 to 32 chunks",
            f"use chunk-radius = {DEFAULT_CHUNK_RADIUS} (the default)",
        )
    value = table.get("control-port", DEFAULT_CONTROL_PORT)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _fail(
            path,
            "runtime.control-port",
            f"must be an integer, found {type(value).__name__} {value!r}",
            f"use an integer 1..65535, e.g. control-port = {DEFAULT_CONTROL_PORT}",
        )
    if not 1 <= value <= 65535:
        raise _fail(
            path,
            "runtime.control-port",
            f"must be between 1 and 65535, found {value}",
            f"use a valid TCP port, e.g. control-port = {DEFAULT_CONTROL_PORT}",
        )
    return RuntimeConfig(
        control_port=value,
        chunk_radius=radius,
        hotbar_sync_interval_ticks=sync_values[0],
        hotbar_sync_resend_ticks=sync_values[1],
    )


def _load_limits(path: Path, document: dict[str, Any]) -> LimitsConfig:
    table = document.get("limits", {})
    if not isinstance(table, dict):
        raise _fail(path, "limits", "must be a table", "write it as a [limits] section")
    _reject_unknown_keys(path, table, "limits", ("max-bots", "reserved-player-slots", "max-bots-per-controller",
                                                 "max-watches-per-controller", "max-triggers-per-controller",
                                                 "max-watched-blocks-per-controller"))
    max_bots = table.get("max-bots", 0)
    reserved = table.get("reserved-player-slots", 1)
    per_controller = table.get("max-bots-per-controller", 0)
    watches = table.get("max-watches-per-controller", 32)
    triggers = table.get("max-triggers-per-controller", 8)
    cells = table.get("max-watched-blocks-per-controller", 1024)
    for key, value in (
        ("max-bots", max_bots),
        ("reserved-player-slots", reserved),
        ("max-bots-per-controller", per_controller),
        ("max-watches-per-controller", watches),
        ("max-triggers-per-controller", triggers),
        ("max-watched-blocks-per-controller", cells),
    ):
        if type(value) is not int:
            raise _fail(path, f"limits.{key}", "must be an integer", "use 0 or a positive integer")
    if max_bots < 0:
        raise _fail(path, "limits.max-bots", "must be 0 or a positive integer", "use 0 for no separate Bot cap")
    if reserved < 0:
        raise _fail(path, "limits.reserved-player-slots", "must be 0 or more", "use 0 to disable the reserve")
    if per_controller < 0:
        raise _fail(path, "limits.max-bots-per-controller", "must be 0 or a positive integer",
                    "use 0 for no per-controller Bot limit")
    if not 0 <= watches <= 1024:
        raise _fail(path, "limits.max-watches-per-controller", "must be from 0 to 1024",
                    "use 32 (the default); 0 turns watches off")
    if not 0 <= triggers <= 256:
        raise _fail(path, "limits.max-triggers-per-controller", "must be from 0 to 256",
                    "use 8 (the default); 0 turns triggers off")
    if not 0 <= cells <= 16384:
        raise _fail(path, "limits.max-watched-blocks-per-controller", "must be from 0 to 16384",
                    "use 1024 (the default); 0 leaves only the server-wide [events] max-watched-blocks")
    return LimitsConfig(max_bots=max_bots, reserved_player_slots=reserved,
                        max_bots_per_controller=per_controller, max_watches_per_controller=watches,
                        max_triggers_per_controller=triggers, max_watched_blocks_per_controller=cells)


def _load_endbotd(path: Path, document: dict[str, Any], runtime: RuntimeConfig) -> EndbotdConfig:
    table = document.get("endbotd", {})
    if not isinstance(table, dict):
        raise _fail(path, "endbotd", "must be a table", "write it as an [endbotd] section")
    _reject_unknown_keys(path, table, "endbotd", ("link-port",))
    value = table.get("link-port", DEFAULT_LINK_PORT)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise _fail(path, "endbotd.link-port", f"must be an integer from 1 to 65535, found {value!r}",
                    f"use a free loopback TCP port, e.g. link-port = {DEFAULT_LINK_PORT}")
    if value == runtime.control_port:
        raise _fail(path, "endbotd.link-port", "must differ from runtime.control-port",
                    f"use another port, e.g. link-port = {DEFAULT_LINK_PORT}")
    return EndbotdConfig(link_port=value)


def _load_ui(path: Path, document: dict[str, Any]) -> UiConfig:
    table = document.get("ui", {})
    if not isinstance(table, dict):
        raise _fail(path, "ui", "must be a table", "write it as a [ui] section")
    _reject_unknown_keys(path, table, "ui", ("language",))
    language = table.get("language", DEFAULT_LANGUAGE)
    if not isinstance(language, str) or language not in LANGUAGES:
        raise _fail(
            path,
            "ui.language",
            f"must be one of {LANGUAGES}, found {language!r}",
            f'use language = "{DEFAULT_LANGUAGE}" (per-player game language), "en" or "ja"',
        )
    return UiConfig(language=language)


def _load_scripting(path: Path, document: dict[str, Any]) -> ScriptingConfig:
    table = document.get("scripting", {})
    if not isinstance(table, dict):
        raise _fail(path, "scripting", "must be a table", "write it as a [scripting] section")
    _reject_unknown_keys(
        path, table, "scripting",
        ("enabled", "runner", "os-confinement", "process-memory-bytes", "cpu-seconds", "book-export", "chat-logs",
         "ui-pack-editor", "replies"),
    )
    enabled = table.get("enabled", False)
    if type(enabled) is not bool:
        raise _fail(path, "scripting.enabled", "must be a boolean", "use enabled = false or true")
    runner = table.get("runner", "")
    if not isinstance(runner, str):
        raise _fail(path, "scripting.runner", "must be a string", "quote the executable path or use an empty string")
    confinement = table.get("os-confinement", True)
    if type(confinement) is not bool:
        raise _fail(path, "scripting.os-confinement", "must be a boolean", "use os-confinement = true or false")
    book_export = table.get("book-export", True)
    if type(book_export) is not bool:
        raise _fail(path, "scripting.book-export", "must be a boolean", "use book-export = true or false")
    chat_logs = table.get("chat-logs", True)
    if type(chat_logs) is not bool:
        raise _fail(path, "scripting.chat-logs", "must be a boolean", "use chat-logs = true or false")
    ui_pack_editor = table.get("ui-pack-editor", False)
    if type(ui_pack_editor) is not bool:
        raise _fail(path, "scripting.ui-pack-editor", "must be a boolean", "use ui-pack-editor = false or true")
    replies = table.get("replies", "failures")
    if not isinstance(replies, str) or replies not in ("all", "failures", "none"):
        raise _fail(path, "scripting.replies", "must be all, failures or none",
                    'use replies = "failures" (rejected operations only), "all" or "none"')
    memory = table.get("process-memory-bytes", 268435456)
    cpu = table.get("cpu-seconds", 60)
    for key, value in (("process-memory-bytes", memory), ("cpu-seconds", cpu)):
        if type(value) is not int or not 0 <= value <= 2147483647:
            raise _fail(path, f"scripting.{key}", "must be a nonnegative 32-bit integer", "use 0 to disable the cap")
    # Managed instances use the plugin's 32 MiB VM default plus 64 MiB native headroom.
    if memory and memory < 100663296:
        raise _fail(path, "scripting.process-memory-bytes", "is too small", "use at least 100663296 bytes, or 0")
    return ScriptingConfig(
        enabled=enabled, runner=runner, os_confinement=confinement, process_memory_bytes=memory, cpu_seconds=cpu,
        book_export=book_export, chat_logs=chat_logs, ui_pack_editor=ui_pack_editor, replies=replies,
    )


def _load_events(path: Path, document: dict[str, Any]) -> EventsConfig:
    table = document.get("events", {})
    if not isinstance(table, dict):
        raise _fail(path, "events", "must be a table", "write it as an [events] section")
    _reject_unknown_keys(path, table, "events", ("max-watched-blocks", "chat"))
    value = table.get("max-watched-blocks", DEFAULT_MAX_WATCHED_BLOCKS)
    if type(value) is not int or not 0 <= value <= MAX_WATCHED_BLOCKS:
        raise _fail(path, "events.max-watched-blocks",
                    f"must be an integer from 0 to {MAX_WATCHED_BLOCKS}, found {value!r}",
                    f"use max-watched-blocks = {DEFAULT_MAX_WATCHED_BLOCKS} (the default); 0 turns block watches off")
    chat = table.get("chat", False)
    if type(chat) is not bool:
        raise _fail(path, "events.chat", f"must be true or false, found {chat!r}",
                    "use chat = false (the default) or chat = true to let scripts watch public chat")
    return EventsConfig(max_watched_blocks=value, chat=chat)


def _load_permissions(path: Path, document: dict[str, Any]) -> PermissionsConfig:
    table = document.get("permissions", {})
    if not isinstance(table, dict):
        raise _fail(path, "permissions", "must be a table", "write it as a [permissions] section")
    _reject_unknown_keys(path, table, "permissions", ("bots-default", "groups-default"))
    values = {}
    for key in ("bots-default", "groups-default"):
        value = table.get(key, "shared")
        if not isinstance(value, str) or value not in VISIBILITIES:
            raise _fail(
                path,
                f"permissions.{key}",
                f"must be one of {VISIBILITIES}, found {value!r}",
                f'use {key} = "shared" (the default) or "private"',
            )
        values[key] = value
    return PermissionsConfig(bots_default=values["bots-default"], groups_default=values["groups-default"])


def _load_web(path: Path, document: dict[str, Any], runtime: RuntimeConfig, endbotd: EndbotdConfig) -> WebConfig:
    table = document.get("web", {})
    if not isinstance(table, dict):
        raise _fail(path, "web", "must be a table", "write it as a [web] section")
    _reject_unknown_keys(
        path, table, "web",
        ("enabled", "local", "local-port", "origin", "display-name", "account-id", "worker-name", "trusted-site"),
    )
    enabled = table.get("enabled", False)
    if type(enabled) is not bool:
        raise _fail(path, "web.enabled", "must be a boolean", "use enabled = false or true")
    local = table.get("local", False)
    if type(local) is not bool:
        raise _fail(path, "web.local", "must be a boolean", "use local = false or true")
    local_port = table.get("local-port", DEFAULT_WEB_LOCAL_PORT)
    if isinstance(local_port, bool) or not isinstance(local_port, int) or not 1 <= local_port <= 65535:
        raise _fail(
            path,
            "web.local-port",
            f"must be an integer from 1 to 65535, found {local_port!r}",
            f"use a free loopback TCP port, e.g. local-port = {DEFAULT_WEB_LOCAL_PORT}",
        )
    if local and local_port == runtime.control_port:
        raise _fail(
            path,
            "web.local-port",
            "must differ from runtime.control-port when web.local is true",
            "use another free loopback TCP port",
        )
    if local and local_port == endbotd.link_port:
        raise _fail(
            path,
            "web.local-port",
            "must differ from endbotd.link-port when web.local is true",
            "use another free loopback TCP port",
        )
    origin = table.get("origin", "")
    if not isinstance(origin, str):
        raise _fail(path, "web.origin", "must be a string", 'use origin = "https://your-host"')
    display_name = table.get("display-name", "")
    if not isinstance(display_name, str) or len(display_name) > 64 or not display_name.isprintable():
        raise _fail(path, "web.display-name", "must be printable text of at most 64 characters",
                    "it is shown on the sign-in page and kept by Cloudflare; leave it empty to show nothing")
    deployed = {}
    for key in ("account-id", "worker-name"):
        deployed[key] = table.get(key, "")
        if not isinstance(deployed[key], str):
            raise _fail(path, f"web.{key}", "must be a string", "`endbot web deploy` writes it")
    site = table.get("trusted-site")
    if site is not None:
        if not isinstance(site, dict):
            raise _fail(path, "web.trusted-site", "must be a table", "write it as a [web.trusted-site] section")
        _reject_unknown_keys(path, site, "web.trusted-site", ("enabled", "name", "mode", "issuer", "start-url", "keys"))
        if type(site.get("enabled", False)) is not bool:
            raise _fail(path, "web.trusted-site.enabled", "must be a boolean", "use enabled = false or true")
    return WebConfig(enabled=enabled, local=local, local_port=local_port, origin=origin, display_name=display_name,
                     account_id=deployed["account-id"], worker_name=deployed["worker-name"], trusted_site=site)


def _load_ask(path: Path, document: dict[str, Any]) -> AskConfig:
    table = document.get("ask", {})
    if not isinstance(table, dict):
        raise _fail(path, "ask", "must be a table", "write it as an [ask] section")
    _reject_unknown_keys(
        path, table, "ask",
        ("enabled", "debug-log", "mode", "model", "llm-model", "confirm-below", "timeout-seconds",
         "per-player-per-minute")
    )
    enabled = table.get("enabled", False)
    if type(enabled) is not bool:
        raise _fail(path, "ask.enabled", "must be a boolean", "use enabled = false or true")
    debug_log = table.get("debug-log", False)
    if type(debug_log) is not bool:
        raise _fail(path, "ask.debug-log", "must be a boolean", "use debug-log = false or true")
    mode = table.get("mode", DEFAULT_ASK_MODE)
    if mode not in ASK_MODES:
        raise _fail(
            path,
            "ask.mode",
            f"must be \"decision\" or \"llm\", found {mode!r}",
            'use mode = "decision" (the default) or mode = "llm"',
        )
    model = table.get("model", DEFAULT_ASK_MODEL)
    if not isinstance(model, str) or not ASK_MODEL.fullmatch(model):
        raise _fail(
            path,
            "ask.model",
            f"must match {ASK_MODEL.pattern}, found {model!r}",
            f'use model = "{DEFAULT_ASK_MODEL}" or a later gemini-decision model name',
        )
    llm_model = table.get("llm-model", DEFAULT_ASK_LLM_MODEL)
    if not isinstance(llm_model, str) or not ASK_LLM_MODEL.fullmatch(llm_model):
        raise _fail(
            path,
            "ask.llm-model",
            f"must match {ASK_LLM_MODEL.pattern}, found {llm_model!r}",
            f'use llm-model = "{DEFAULT_ASK_LLM_MODEL}" or another Gemini or Gemma model name',
        )
    confirm_below = table.get("confirm-below", 0.8)
    if (
        isinstance(confirm_below, bool)
        or not isinstance(confirm_below, (int, float))
        or not 0.0 <= confirm_below <= 1.0
    ):
        raise _fail(
            path,
            "ask.confirm-below",
            f"must be a number from 0.0 to 1.0, found {confirm_below!r}",
            "use confirm-below = 0.8 (the default)",
        )
    timeout_seconds = table.get("timeout-seconds", 10)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 30:
        raise _fail(
            path,
            "ask.timeout-seconds",
            f"must be an integer from 1 to 30, found {timeout_seconds!r}",
            "use timeout-seconds = 10 (the default)",
        )
    per_minute = table.get("per-player-per-minute", 6)
    if isinstance(per_minute, bool) or not isinstance(per_minute, int) or not 1 <= per_minute <= 60:
        raise _fail(
            path,
            "ask.per-player-per-minute",
            f"must be an integer from 1 to 60, found {per_minute!r}",
            "use per-player-per-minute = 6 (the default)",
        )
    return AskConfig(
        enabled=enabled,
        debug_log=debug_log,
        mode=mode,
        model=model,
        llm_model=llm_model,
        confirm_below=float(confirm_below),
        timeout_seconds=timeout_seconds,
        per_player_per_minute=per_minute,
    )


def load_config(path: Path) -> EndbotConfig:
    """Load and validate ``endbot.toml``; raise :class:`ConfigError` on any violation."""

    try:
        raw = path.read_bytes()
    except FileNotFoundError as error:
        raise ConfigError(
            f"{path}: file is missing; run `endbot setup` to create it (see docs/OPERATIONS.md, \"Configuration\")"
        ) from error
    except OSError as error:
        raise ConfigError(f"{path}: file cannot be read: {error}; fix the file permissions") from error
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: file is not valid UTF-8: {error}; re-save it as UTF-8") from error
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}; fix the syntax") from error
    for key in document:
        if key not in SECTIONS:
            raise _fail(
                path, key, "is not recognized", f"remove it or fix the spelling (known keys: {', '.join(SECTIONS)})"
            )
    runtime = _load_runtime(path, document)
    endbotd = _load_endbotd(path, document, runtime)
    return EndbotConfig(
        server=_load_server(path, document),
        controllers=_load_controllers(path, document),
        runtime=runtime,
        endbotd=endbotd,
        limits=_load_limits(path, document),
        ui=_load_ui(path, document),
        scripting=_load_scripting(path, document),
        permissions=_load_permissions(path, document),
        events=_load_events(path, document),
        web=_load_web(path, document, runtime, endbotd),
        ask=_load_ask(path, document),
    )
