"""``state/generated/endbotd.toml``, generated from ``endbot.toml`` on every start.

Sections::

    [link]           host, port, token-file          the plugin link (P2)
    [runtime]        host, port, token-file, timeout-seconds
    [plugin]         hotbar-sync-interval-ticks, hotbar-sync-resend-ticks
    [stores]         directory (groups.json, scripts.json: ``state/``), scripts-folder
                     (the operator's ``.luau`` files: ``<instance>/scripts/``, S1)
    [run]            journal-file                    the run journal (P6)
    [permissions]    bots-default, groups-default    Bot and Group ownership defaults (BOT-024 4a)
    [authorization]  [limits]  [ui]  [scripting]      as the plugin config had them
    [events]         max-watched-blocks              event watches (BOT-022, docs/EVENTS.md)
    [web]            enabled, local, local-port, origin, display-name, link-key-file,
                     bundle-directory, [web.trusted-site]   the web (docs/WEB.md)
    [ask]            enabled, debug-log, mode, model, llm-model, confirm-below, timeout-seconds,
                     per-player-per-minute, key-path          /botask decisions and LLM planning

Relative paths resolve against the file's directory. Developers with a manual
plugin install write this file themselves (docs/ENDBOTD.md S3).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_LINK_PORT = 19143
DEFAULT_RUNTIME_PORT = 19142
DEFAULT_WEB_LOCAL_PORT = 19144
DEFAULT_ASK_MODEL = "gemini-decision-2"
DEFAULT_ASK_MODE = "decision"
DEFAULT_ASK_LLM_MODEL = "gemini-3.5-flash-lite"
ASK_MODEL = re.compile(r"^gemini-decision-[0-9a-z.-]{1,32}$")
ASK_LLM_MODEL = re.compile(r"^(gemini|gemma)-[0-9a-z.-]{1,48}$")
ASK_MODES = ("decision", "llm")


def _table(document: dict, name: str) -> dict:
    value = document.get(name, {})
    if not isinstance(value, dict):
        raise ValueError(f"[{name}] must be a table")  # noqa: TRY004 - a config error, like the others
    return value


def _port(table: dict, section: str, default: int) -> int:
    value = table.get("port", default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 65535:
        raise ValueError(f"{section}.port must be an integer from 1 to 65535")
    return value


@dataclass(frozen=True)
class EndbotdConfig:
    base: Path
    link_host: str = "127.0.0.1"
    link_port: int = DEFAULT_LINK_PORT
    link_token_file: Path = Path("endbotd.token")
    runtime_host: str = "127.0.0.1"
    runtime_port: int = DEFAULT_RUNTIME_PORT
    runtime_token_file: Path = Path("control.token")
    runtime_timeout: float = 10.0
    stores_directory: Path = Path(".")
    scripts_folder: Path = Path("scripts")
    journal_file: Path = Path("endbotd-runs.json")
    hotbar: dict = field(default_factory=dict)
    authorization: dict = field(default_factory=dict)
    limits: dict | None = None
    ui: dict = field(default_factory=dict)
    scripting: dict = field(default_factory=dict)
    permissions: dict = field(default_factory=dict)
    web: dict = field(default_factory=dict)
    events: dict = field(default_factory=dict)
    web_link_key_file: Path | None = None
    web_local: bool = False
    web_local_port: int = DEFAULT_WEB_LOCAL_PORT
    web_bundle_directory: Path | None = None
    ask_enabled: bool = False
    ask_debug_log: bool = False
    ask_mode: str = DEFAULT_ASK_MODE
    ask_model: str = DEFAULT_ASK_MODEL
    ask_llm_model: str = DEFAULT_ASK_LLM_MODEL
    ask_confirm_below: float = 0.8
    ask_timeout: int = 10
    ask_per_minute: int = 6
    ask_key_path: Path = Path("ask-api-key")

    @classmethod
    def load(cls, path: Path) -> EndbotdConfig:
        path = Path(path)
        document = tomllib.loads(path.read_text(encoding="utf-8"))
        base = path.resolve().parent

        def resolve(value: object, default: str) -> Path:
            candidate = Path(str(value if value is not None else default))
            return candidate if candidate.is_absolute() else base / candidate

        link, runtime, plugin, stores, run, web, ask = (
            _table(document, name) for name in ("link", "runtime", "plugin", "stores", "run", "web", "ask")
        )
        timeout = runtime.get("timeout-seconds", 10.0)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 300:
            raise ValueError("runtime.timeout-seconds must be a number from 0 to 300")
        web_local = web.get("local", False)
        if type(web_local) is not bool:
            raise ValueError("web.local must be a boolean")
        web_local_port = web.get("local-port", DEFAULT_WEB_LOCAL_PORT)
        if isinstance(web_local_port, bool) or not isinstance(web_local_port, int) or not 1 <= web_local_port <= 65535:
            raise ValueError("web.local-port must be an integer from 1 to 65535")
        bundle_directory = web.get("bundle-directory")
        if bundle_directory is not None and (not isinstance(bundle_directory, str) or not bundle_directory):
            raise ValueError("web.bundle-directory must be a non-empty string")
        ask_enabled = ask.get("enabled", False)
        if type(ask_enabled) is not bool:
            raise ValueError("ask.enabled must be a boolean")
        ask_debug_log = ask.get("debug-log", False)
        if type(ask_debug_log) is not bool:
            raise ValueError("ask.debug-log must be a boolean")
        ask_mode = ask.get("mode", DEFAULT_ASK_MODE)
        if ask_mode not in ASK_MODES:
            raise ValueError('ask.mode must be "decision" or "llm"')
        ask_model = ask.get("model", DEFAULT_ASK_MODEL)
        if not isinstance(ask_model, str) or not ASK_MODEL.fullmatch(ask_model):
            raise ValueError("ask.model must match ^gemini-decision-[0-9a-z.-]{1,32}$")
        ask_llm_model = ask.get("llm-model", DEFAULT_ASK_LLM_MODEL)
        if not isinstance(ask_llm_model, str) or not ASK_LLM_MODEL.fullmatch(ask_llm_model):
            raise ValueError("ask.llm-model must match ^(gemini|gemma)-[0-9a-z.-]{1,48}$")
        ask_confirm_below = ask.get("confirm-below", 0.8)
        if (
            isinstance(ask_confirm_below, bool)
            or not isinstance(ask_confirm_below, (int, float))
            or not 0.0 <= ask_confirm_below <= 1.0
        ):
            raise ValueError("ask.confirm-below must be a number from 0.0 to 1.0")
        ask_timeout = ask.get("timeout-seconds", 10)
        if isinstance(ask_timeout, bool) or not isinstance(ask_timeout, int) or not 1 <= ask_timeout <= 30:
            raise ValueError("ask.timeout-seconds must be an integer from 1 to 30")
        ask_per_minute = ask.get("per-player-per-minute", 6)
        if isinstance(ask_per_minute, bool) or not isinstance(ask_per_minute, int) or not 1 <= ask_per_minute <= 60:
            raise ValueError("ask.per-player-per-minute must be an integer from 1 to 60")
        ask_key_path = ask.get("key-path")
        if ask_key_path is not None and (not isinstance(ask_key_path, str) or not ask_key_path):
            raise ValueError("ask.key-path must be a non-empty string")
        return cls(
            base=base,
            link_host=str(link.get("host", "127.0.0.1")),
            link_port=_port(link, "link", DEFAULT_LINK_PORT),
            link_token_file=resolve(link.get("token-file"), "endbotd.token"),
            runtime_host=str(runtime.get("host", "127.0.0.1")),
            runtime_port=_port(runtime, "runtime", DEFAULT_RUNTIME_PORT),
            runtime_token_file=resolve(runtime.get("token-file"), "control.token"),
            runtime_timeout=float(timeout),
            stores_directory=resolve(stores.get("directory"), "."),
            scripts_folder=resolve(stores.get("scripts-folder"), "scripts"),
            journal_file=resolve(run.get("journal-file"), "endbotd-runs.json"),
            hotbar={key: plugin[key] for key in ("hotbar-sync-interval-ticks", "hotbar-sync-resend-ticks")
                    if key in plugin},
            authorization=_table(document, "authorization"),
            limits=document.get("limits"),
            ui=_table(document, "ui"),
            scripting=_table(document, "scripting"),
            permissions=_table(document, "permissions"),
            web=web,
            events=_table(document, "events"),
            web_link_key_file=resolve(web.get("link-key-file"), "web-link.key"),
            web_local=web_local,
            web_local_port=web_local_port,
            web_bundle_directory=resolve(bundle_directory, "") if bundle_directory is not None else None,
            ask_enabled=ask_enabled,
            ask_debug_log=ask_debug_log,
            ask_mode=ask_mode,
            ask_model=ask_model,
            ask_llm_model=ask_llm_model,
            ask_confirm_below=float(ask_confirm_below),
            ask_timeout=ask_timeout,
            ask_per_minute=ask_per_minute,
            ask_key_path=resolve(ask_key_path, "ask-api-key"),
        )
