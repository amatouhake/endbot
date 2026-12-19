"""endbotd's service: the control plane the plugin used to run inside BDS (docs/ENDBOTD.md P4, P5).

It owns authorization, Groups, scripting and the ordered command worker, and
reaches the world only through the plugin link. Outbound traffic to the plugin
(chat lines, form views, control permissions) leaves on one delivery thread,
in the order it was produced, so the link's ordered thread never waits on the
plugin.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import UUID

from endbot_core.command_runner import AsyncCommandRunner
from endbot_core.commands import reply, strip_colors
from endbot_core.control import RuntimeControlClient, RuntimeControlError, bot_profiles
from endbot_core.enrollment import _is_xuid
from endbot_core.events import LoggerSink
from endbot_core.groups import GroupCommandService, GroupStore
from endbot_core.i18n import DEFAULT_LANGUAGE_SETTING, LocalizedError, language_setting, resolve_language, tr
from endbot_core.limits import BotLimits
from endbot_core.link import LinkError, LinkServer, Submission, load_token
from endbot_core.operations import REGISTRY
from endbot_core.ownership import FILE_NAME as OWNERSHIP_FILE
from endbot_core.ownership import KINDS, VISIBILITIES, OwnershipStore
from endbot_core.principal import Principal
from endbot_core.script_config import ScriptConfig
from endbot_core.script_inputs import OwnedInputs
from endbot_core.script_store import ScriptStore, load_builtins
from endbot_core.scripting import ScriptService
from endbot_core.trigger_store import FILE_NAME as TRIGGERS_FILE
from endbot_core.trigger_store import TriggerStore
from endbot_core.wire_views import decode_view, encode_view
from endbotd import __version__
from endbotd.ask_service import AskService
from endbotd.authority import Authority
from endbotd.config import EndbotdConfig
from endbotd.goto import GotoManager
from endbotd.journal import RunJournal
from endbotd.occurrences import DEFAULT_MAX_WATCHED_BLOCKS, MAX_WATCHED_BLOCKS, OccurrenceHub
from endbotd.runtime_kinds import RuntimeKinds
from endbotd.schedule import STATE_FILE as SCHEDULE_STATE_FILE
from endbotd.schedule import ScheduleTimer
from endbotd.triggers import DEFAULT_MAX_TRIGGERS, TriggerEngine
from endbotd.web import WebService

LOGGER = logging.getLogger("endbotd")
# Mining loops renew every 4 ticks, as they did on the BDS scheduler.
POLL_SECONDS = 0.2
# Below the link's request deadline, so a stuck server tick fails one world call, not the worker.
WORLD_SECONDS = 8.0
DELIVERY_SECONDS = 5.0
CLOSE_SECONDS = 10.0
# The whole pre-link runtime wait (ownership reconciliation and stopping the inputs an unclean exit
# left); it must leave room inside the supervisor's 30 s wait for endbotd_ready for everything else
# start() does (cli/endbot/src/endbot_cli/supervisor.py).
PRE_LINK_RUNTIME_SECONDS = 25.0
RECONCILE_RETRY_SECONDS = 0.5
# Why the runs a previous endbotd left have ended (docs/ENDBOTD.md P6).
RESTARTED = "Endbot service restarted"


_CONTROLS = dict.fromkeys([*range(0x20), *range(0x7F, 0xA0)], " ")


class _Sender:
    """A player or the console, reached through the plugin with ``deliver``."""

    def __init__(self, service: EndbotService, to: str) -> None:
        self.to = to
        self._service = service

    def send_message(self, message: str) -> None:
        self._service.deliver_now(self.to, [message])


def _control_timeout(control) -> float:
    """The request timeout a control client applies; anything else is treated as instant."""
    timeout = getattr(control, "timeout", 0.0)
    return timeout if isinstance(timeout, (int, float)) else 0.0


class _LocalBridge:
    """What the command worker expects of the server thread: ``call`` runs under the
    authorization lock, ``post`` queues on the delivery thread."""

    def __init__(self, lock: threading.RLock, delivery: ThreadPoolExecutor) -> None:
        self._lock = lock
        self._delivery = delivery

    def call(self, callback, timeout=None):
        with self._lock:
            return callback()

    def post(self, callback) -> bool:
        try:
            self._delivery.submit(callback)
        except RuntimeError:
            return False
        return True


class EndbotService:
    def __init__(self, config: EndbotdConfig, *, control=None, log: Callable[[str, str], None] | None = None,
                 world_timeout: float = WORLD_SECONDS) -> None:
        self.config = config
        self._log = log or (lambda level, message: getattr(LOGGER, level, LOGGER.info)(message))
        try:
            self._language_setting = language_setting(config.ui.get("language"))
        except ValueError as error:
            self._language_setting = DEFAULT_LANGUAGE_SETTING
            self._log("warning", f"{error}; using {DEFAULT_LANGUAGE_SETTING}")
        self._languages: dict[str, str] = {}  # XUID -> language of that player's last command
        try:
            limits = BotLimits.from_config(config.limits)
        except ValueError as error:
            # A limits typo must not take /bot down with it; use the safe defaults.
            limits = BotLimits()
            self._log("warning", f"Invalid [limits] config: {error}; using the default limits")
        try:
            script_config = ScriptConfig.from_config(config.scripting)
        except (TypeError, ValueError) as error:
            # A scripting typo must not take /bot down with it; scripts stay off.
            script_config = ScriptConfig()
            self._log("warning", f"Invalid [scripting] config: {error}; scripting is disabled")
        try:
            bots_default, groups_default = self._ownership_defaults(config.permissions)
        except ValueError as error:
            # A permissions typo must not take /bot down with it; new items stay shared.
            self._log("warning", f"Invalid [permissions] config: {error}; using shared")
            bots_default = groups_default = "shared"
        self.occurrences = OccurrenceHub(
            REGISTRY.get("events", {}), lambda interest: self.link.send_interest(interest),
            max_watched_blocks=self._max_watched_blocks(config.events),
            max_watched_blocks_per_owner=getattr(limits, "max_watched_blocks_per_controller", 1024),
            turned_off=() if config.events.get("chat") is True else ("player.chat",), log=self._log)
        self.link = LinkServer(
            config.link_host, config.link_port, load_token(config.link_token_file), version=__version__,
            config={"language": self._language_setting, "hotbar": dict(config.hotbar)},
            on_submit=self._submit, on_presence=self._presence, on_events=self.occurrences.accept,
            on_link=self.occurrences.link_changed, grant_revision=self._grant_revision,
            role=self._role, log=self._log, world_timeout=world_timeout,
            cli_handlers={"controllers": self._cli_controllers, "web": self._cli_web},
        )
        self.authority = Authority.from_config(self.link.presence, config.authorization, config.base, log=self._log)
        for gamertag in self.authority.controllers.pending():
            self._log("info", f"Controller {gamertag} is pending; it binds on its first Xbox-authenticated join.")
        self.web = WebService(config.web, config.stores_directory, self.authority, base=config.base, log=self._log,
                              local_port=config.web_local_port)
        self.web.on_passkey_added = self._passkey_added
        # A GamerTag removed from endbot.toml is revoked by this load, with no live command to end its sessions (P6);
        # the trigger engine makes the same check for its owners when it starts.
        self.web.grants_changed()
        self.web_link = None
        self.web_server = None
        self.web_server_problem = None
        self.web_api = None
        self._delivery = ThreadPoolExecutor(max_workers=1, thread_name_prefix="endbotd-delivery")
        self._closed = threading.Event()
        # Injectable for tests: the start-up runtime wait measures itself with these.
        self._clock = time.monotonic
        self._sleep = time.sleep
        # Set when the runtime proves unreachable during start-up; recovery defers its stops.
        self._runtime_unavailable = False
        if control is None:
            control = RuntimeControlClient(config.runtime_host, config.runtime_port, config.runtime_token_file,
                                           timeout=config.runtime_timeout)
        # Read-only web queries use this one: OwnedInputs records the run journal on every request it carries.
        self._runtime_control = control
        # Runtime-sourced kinds (BOT-022 6b): profile polling only while bot.online or bot.offline is wanted.
        self.runtime_kinds = RuntimeKinds(self.occurrences, self._runtime_control, log=self._log)
        # The wall-clock timer for the schedule kind (BOT-022 6c); it needs no link.
        self.schedule = ScheduleTimer(self.occurrences, log=self._log)
        control = OwnedInputs(control)
        self._inputs = control
        # Owner/name metadata for runs whose only remaining journal state is a failed stop.
        self._run_records = {}
        journal_file = config.journal_file if config.journal_file.is_absolute() else config.base / config.journal_file
        self.journal = RunJournal(journal_file, self._log)
        # Read before anything can rewrite it; start() ends these runs.
        self._journaled = self.journal.load()
        # Runs ended by the restart whose owners hear about it if online at the plugin's first snapshot.
        self._notices: list[dict] = []
        world = self.link.world
        stores = config.stores_directory
        try:
            groups = GroupStore(stores / "groups.json")
        except (ValueError, OSError) as error:
            # A broken groups file must not take /bot down with it.
            self._log("error", f"Groups disabled: groups.json could not be loaded ({error}); fix or move it "
                               "and restart Endbot")
            groups = None
        self.commands = GroupCommandService(
            control, world, groups, authorize=self.authority.authorize, limits=limits,
            capacity=lambda bot_ids: tuple(world.capacity(sorted(bot_ids))),
            ownership=OwnershipStore(stores / OWNERSHIP_FILE, bots_default=bots_default,
                                     groups_default=groups_default),
            resolve_owner=self._resolve_owner,
        )
        # Every job a command starts is recorded there, for the job.finished event kind.
        self.commands.jobs = self.runtime_kinds
        # Composite navigation orchestration uses the unwrapped control client: script ownership is recorded
        # only by the public prepare call that came through OwnedInputs, never by the manager's internal modes.
        self.goto = GotoManager(
            self._runtime_control, world, jobs=self.runtime_kinds,
            publish=lambda event: self.runner.publish(event), log=self._log,
        )
        self.commands.goto = self.goto
        try:
            scripts = ScriptStore(stores / "scripts.json", script_config, load_builtins())
        except (ValueError, OSError, KeyError) as error:
            self._log("error", f"Scripts unavailable: scripts.json could not be loaded ({error})")
            scripts = None
        self.scripts = ScriptService(script_config, scripts, self.commands, control, config.base,
                                     authorize=self.authority.authorize, files_directory=config.scripts_folder,
                                     resolve_owner=self._resolve_owner)
        self.scripts.occurrences = self.occurrences
        # Triggers (BOT-022): stored in state/triggers.json, which a version without them ignores.
        self.triggers = TriggerEngine(
            TriggerStore(stores / TRIGGERS_FILE), self.occurrences, self.scripts,
            authorize=self.authority.authorize, role=self._role, grant_revision=self._grant_revision,
            linked=lambda: self.link.connected,
            publish=lambda event: self.scripts.publish(event) if self.scripts.publish else None,
            max_triggers=getattr(limits, "max_triggers_per_controller", DEFAULT_MAX_TRIGGERS), log=self._log,
            language=self._player_language,
            # Each schedule trigger's next due moment, in a file of its own that an older endbotd never reads.
            schedule_state=stores / SCHEDULE_STATE_FILE)
        # The /botscript trigger commands and forms call this engine; it is None outside endbotd.
        self.scripts.triggers = self.triggers
        # A stored trigger change reaches open pages that subscribed to it (BOT-022 step 7a).
        self.triggers.on_changed = self._trigger_changed
        if scripts is not None and script_config.enabled:
            # Start-up only reads the operator's files; `/botscript reload` also checks their declarations.
            try:
                self.scripts.files_directory.mkdir(exist_ok=True)
                loaded, problems = self.scripts.reload_files()
                self._log("info", f"Loaded {len(loaded)} script files from {self.scripts.files_directory}")
                for name, error in problems:
                    self._log("warning", f"Script file {name} skipped: {error}")
            except (LocalizedError, OSError) as error:
                self._log("error", f"Script files unavailable: {error}")
        self.runner = AsyncCommandRunner(
            self.commands, _LocalBridge(self.authority.lock, self._delivery), self._resolve_sender,
            authorize=self.authority.authorize, log_sink=LoggerSink(LOGGER), show_view=self._show_view,
            scripts=self.scripts, on_event=self._record_event, on_result=self._web_result,
        )
        self.ask_service = AskService(
            config,
            bots=self._ask_bots,
            control=self._runtime_control,
            world=world,
            scripting_enabled=lambda: self.scripts.config.enabled,
            chain_problem=self._chain_problem,
            run=lambda argv, principal: self.runner.submit(argv, principal, command="botscript"),
            deliver=self._ask_deliver,
            log=self._log,
        )

    # -- lifecycle -----------------------------------------------------------

    def _max_watched_blocks(self, section: dict) -> int:
        """``[events] max-watched-blocks``: positions the server watches for every watch and trigger together."""
        value = section.get("max-watched-blocks", DEFAULT_MAX_WATCHED_BLOCKS)
        if type(value) is not int or not 0 <= value <= MAX_WATCHED_BLOCKS:
            self._log("warning", f"Invalid [events] max-watched-blocks; it must be an integer from 0 to "
                                 f"{MAX_WATCHED_BLOCKS}; using {DEFAULT_MAX_WATCHED_BLOCKS}")
            return DEFAULT_MAX_WATCHED_BLOCKS
        return value

    def _ownership_defaults(self, section: dict) -> tuple[str, str]:
        """The ``[permissions]`` defaults; an invalid value raises ``ValueError`` for the caller to report."""
        values = []
        for kind in ("bots", "groups"):
            value = section.get(f"{kind}-default", "shared")
            if value not in VISIBILITIES:
                raise ValueError(f"{kind}-default must be shared or private, found {value!r}")
            values.append(value)
        return values[0], values[1]

    def _grants_changed(self) -> None:
        """A controller grant changed: web sessions and triggers of a revoked owner end (P6, EVENTS.md E7)."""
        self.web.grants_changed()
        self.triggers.grants_changed()

    def start(self) -> EndbotService:
        # One budget for every runtime call before the link opens: reconciliation, then recovery.
        deadline = self._clock() + PRE_LINK_RUNTIME_SECONDS
        self._reconcile_ownership(deadline)
        self._recover(deadline)
        self.triggers.start()
        self._inputs.on_change = self.scripts.on_runs_changed = self._record_runs
        self.link.start()
        self.runtime_kinds.start()
        self.schedule.start()
        self._start_web()
        threading.Thread(target=self._poll_loop, name="endbotd-mining", daemon=True).start()
        return self

    def _start_web(self) -> None:
        """Start the configured web transport, or leave the rest of endbotd running if it cannot start."""
        self.web_server_problem = None
        self.web.on_sessions_removed = lambda hashes: None
        if self.config.web_local:
            self._start_local_web()
        else:
            self._start_web_link()

    def _start_web_api(self) -> None:
        from endbotd.web_api import WebApi

        self.web_api = WebApi(self.web.auth, runner=self.runner, commands=self.commands, scripts=self.scripts,
                              control=self._runtime_control, triggers=self.triggers, log=self._log,
                              bds_up=lambda: self.link.connected, display_name=lambda: self.web.display_name)
        self.web_api.start()

    def _start_local_web(self) -> None:
        if self.web.auth is None:
            return
        try:
            from endbotd.web_assets import WebBundleError, resolve_bundle
            from endbotd.web_local import LocalWebServer
        except ImportError as error:
            self.web_server_problem = f"a library is missing ({error}); reinstall Endbot"
            self._log("error", f"Local web is off: {self.web_server_problem}")
            return
        try:
            bundle = resolve_bundle(self.config.base, self.config.web_bundle_directory)
        except WebBundleError as error:
            self.web_server_problem = str(error)
            self._log("warning", f"Local web is off: {error}")
            return

        self._start_web_api()
        self.web_server = LocalWebServer(
            self.web, self.config.web_local_port, bundle, ws_handler=self.web_api.handle,
            on_connection_closed=self.web_api.connection_closed, cache=self._web_cache, log=self._log)
        self.web.on_sessions_removed = self.web_server.sessions_removed
        self.web_server.start()
        if self.web_server.problem is not None:
            self.web_server_problem = self.web_server.problem
            self._log("warning", f"Local web is off: {self.web_server.problem}")

    def _start_web_link(self) -> None:
        """The outbound link to the Worker (docs/WEB.md P1). Only endbotd opens it; nothing listens here."""
        if self.web.auth is None or self.config.web_link_key_file is None:
            return
        try:
            from endbotd.web_link import LinkKeyError, WebLink, load_link_key
        except ImportError as error:
            self._log("error", f"Web link is off: a library is missing ({error}); reinstall Endbot")
            return

        try:
            key = load_link_key(self.config.web_link_key_file)
        except LinkKeyError as error:
            self._log("warning", f"Web link is off: {error}")
            return
        self._start_web_api()
        self.web_link = WebLink(self.web, self.web.origin, key, __version__, ws_handler=self.web_api.handle,
                                on_connection_closed=self.web_api.connection_closed, cache=self._web_cache,
                                log=self._log)
        self.web.on_sessions_removed = self.web_link.sessions_removed
        self.web_link.start()

    def _record_event(self, event) -> None:
        # job.ended Events also feed the job.finished event kind (BOT-022 6b).
        self.runtime_kinds.on_event(event)
        if self.web_api is not None:
            self.web_api.record(event)

    def _trigger_changed(self, trigger, *, removed: bool = False, before=None) -> None:
        """A stored trigger changed or was removed: push it to subscribed pages (docs/EVENTS.md E10)."""
        if self.web_api is not None:
            self.web_api.trigger_changed(trigger, removed=removed, before=before)

    def _web_result(self, source, arguments, root, result) -> None:
        if self.web_api is not None:
            self.web_api.record_result(source, arguments, root, result)

    def _web_status(self) -> dict:
        if self.config.web_local:
            server = self.web_server
            if server is not None and server.listening.is_set():
                return {"ok": True, "linked": True, "messages": [f"Local web is listening at {server.origin}"]}
            from endbotd.web import local_web_origin

            origin = server.origin if server is not None else local_web_origin(self.config.web_local_port)
            detail = ((server.problem if server is not None else None) or self.web_server_problem
                      or "see the endbotd log")
            return {"ok": True, "linked": False, "messages": [f"Local web is not listening at {origin}: {detail}"]}
        link = self.web_link
        if link is not None and link.connected.is_set():
            return {"ok": True, "linked": True, "messages": [f"Web link is up to {link.origin}"]}
        if link is not None:
            detail = link.problem or "connecting"
            return {"ok": True, "linked": False, "messages": [f"Web link to {link.origin} is down: {detail}"]}
        return {"ok": True, "linked": False, "messages": ["Web link is off; see the endbotd log"]}

    def _reload_web(self) -> dict:
        """After a deploy or rotation: read the generated settings and the key again, without a restart."""
        try:
            config = EndbotdConfig.load(self.config.base / "endbotd.toml")
        except (OSError, ValueError) as error:
            return {"ok": False, "messages": [f"endbotd.toml cannot be read: {error}"]}
        if self.web_api is not None:
            self.web_api.stop()
        if self.web_link is not None:
            self.web_link.stop()
            self.web_link = None
        if self.web_server is not None:
            self.web_server.stop()
            self.web_server = None
        # The log keeps its lines only for the WebApi it belongs to; a new key or origin starts it again.
        self.config = config
        self.web.configure(config.web, config.base, local_port=config.web_local_port)
        self._start_web()
        return self._web_status()

    def _web_cache(self) -> dict:
        """All that Cloudflare keeps: what the sign-in page shows (P8)."""
        return {"displayName": self.web.display_name, "bds": "up" if self.link.connected else "down"}

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self.ask_service.close()
        self.schedule.close()
        self.triggers.close()
        self.runtime_kinds.close()
        if self.web_link is not None:
            self.web_link.stop()
        if self.web_server is not None:
            self.web_server.stop()
        # Cleanup (stopping scripts, Group work, mining and navigation) still reaches the runtime.
        self.runner.close(timeout=CLOSE_SECONDS)
        self.goto.close()
        # A clean stop leaves only runs whose input cleanup did not finish for the next start.
        self.journal.write([run for run in self._journal_runs() if run["channels"]], final=True)
        self.link.stop()
        self._delivery.shutdown(wait=False)

    # -- run journal (docs/ENDBOTD.md P6) ------------------------------------

    def _journal_runs(self) -> list[dict]:
        active = {run.identity: run for run in self.scripts.active()}
        stopping = self._inputs.stopping()
        self._run_records = {run_id: record for run_id, record in self._run_records.items()
                             if run_id in active or run_id in stopping}
        runs = []
        for run in active.values():
            owner = {"playerId": run.source.player_id, "xuid": run.source.xuid, "name": run.source.name,
                     "language": run.source.language}
            self._run_records[run.identity] = {"name": run.name, "owner": owner}
            runs.append({"run": run.identity, "name": run.name, "channels": self._inputs.owned(run.identity),
                         "owner": owner})
        for run_id, channels in stopping.items():
            if run_id in active or not channels:
                continue
            record = self._run_records.get(run_id)
            if record is not None:
                runs.append({"run": run_id, "name": record["name"], "channels": channels,
                             "owner": dict(record["owner"])})
        return runs

    def _record_runs(self) -> None:
        self.journal.write(self._journal_runs())

    def _reconcile_ownership(self, deadline: float) -> None:
        """Resolve crashed creates and remove ownership entries whose Bot or Group is gone.

        Legacy unowned items have no entry, so reconciliation never claims or removes the items themselves.
        """
        ownership = self.commands.ownership
        if ownership is None:
            return
        work = {kind for kind in KINDS if ownership.has_entries(kind)}
        if ownership.pending_bots():
            work.add("bots")
        if not work:
            return
        profiles = None
        if "bots" in work:
            attempt_timeout = _control_timeout(self._runtime_control)
            # Journaled runs still need one control timeout to stop their inputs in _recover.
            reserved = attempt_timeout if self._journaled else 0.0
            failure = None
            waiting_logged = False
            attempts = 0
            # The first attempt always runs; a later one starts only if it can finish inside the budget.
            while attempts == 0 or self._clock() + attempt_timeout <= deadline - reserved:
                attempts += 1
                try:
                    profiles = bot_profiles(self._runtime_control)
                    failure = None
                    break
                except Exception as error:  # noqa: BLE001 - reconciliation must not stop endbotd's start
                    failure = error
                    # Only an unreachable runtime is worth retrying; anything else is final.
                    if (not isinstance(error, RuntimeControlError) or error.code != "unavailable"
                            or self._clock() + attempt_timeout > deadline - reserved):
                        break
                    if not waiting_logged:
                        self._log("info", f"Bot ownership reconciliation waiting for the runtime: {error}")
                        waiting_logged = True
                    self._sleep(RECONCILE_RETRY_SECONDS)
            if failure is not None:
                self._log("warning", f"Bot ownership reconciliation skipped: runtime profiles unavailable "
                                     f"({type(failure).__name__}: {failure})")
                self._runtime_unavailable = (isinstance(failure, RuntimeControlError)
                                             and failure.code == "unavailable")
        if profiles is not None:
            by_name = {}
            identities = set()
            for profile in profiles:
                if not isinstance(profile, dict):
                    continue
                name = profile.get("name")
                identity = profile.get("identityId")
                if isinstance(name, str):
                    by_name[name.casefold()] = profile
                if isinstance(identity, str):
                    try:
                        identities.add(str(UUID(identity)))
                    except ValueError:
                        pass
            for pending in ownership.pending_bots():
                profile = by_name.get(pending.name.casefold())
                try:
                    if profile is None:
                        ownership.drop_pending_bot(pending.name)
                        self._log("info", f"Pending ownership intent for Bot {pending.name} removed: "
                                          "the Bot no longer exists")
                    else:
                        identity = str(UUID(str(profile["identityId"])))
                        ownership.finalize_pending_bot(pending.name, identity)
                        self._log("info", f"Pending ownership intent for Bot {pending.name} attached to {identity}")
                except (KeyError, TypeError, ValueError, OSError) as error:
                    self._log("error", f"Pending ownership intent for Bot {pending.name} could not be resolved: "
                                       f"{type(error).__name__}: {error}")
            try:
                for identity in ownership.forget_missing("bots", identities):
                    self._log("info", f"Ownership entry for Bot {identity} removed: the Bot no longer exists")
            except (OSError, ValueError) as error:
                self._log("error", f"Dangling Bot ownership entries could not be removed: "
                                   f"{type(error).__name__}: {error}")
        if self.commands.groups is None:
            return
        try:
            group_identities = [group.identity for group in self.commands.groups.groups]
            for identity in ownership.forget_missing("groups", group_identities):
                self._log("info", f"Ownership entry for Group {identity} removed: the Group no longer exists")
        except (OSError, ValueError) as error:
            self._log("error", f"Dangling Group ownership entries could not be removed: "
                               f"{type(error).__name__}: {error}")

    def _recover(self, deadline: float) -> None:
        """End the runs an unclean exit left: stop their channels, log each, and queue the owners' notices."""
        runs, self._journaled = self._journaled, []
        attempt_timeout = _control_timeout(self._runtime_control)
        for run in runs:
            name = strip_colors(run["name"]).translate(_CONTROLS)
            self._run_records[run["run"]] = {"name": run["name"], "owner": dict(run["owner"])}
            self._inputs.adopt(run["run"], run["channels"])
            if self._runtime_unavailable or self._clock() + attempt_timeout > deadline:
                # Do not pay a dead runtime's timeout per run; the stops retry on the ordinary poll.
                self._inputs.defer(run["run"])
                failures = ["stop deferred: the runtime did not answer during start-up"]
            else:
                try:
                    failures = self._inputs.cleanup(run["run"])
                except Exception as error:  # noqa: BLE001 - a recovery failure must not stop endbotd's start
                    failures = [f"{type(error).__name__}: {error}"]
                if self._inputs.last_unavailable is not None:
                    # The next runs would only spend another control timeout on a dead runtime.
                    self._runtime_unavailable = True
            self._log("info", tr("en", "Script {name} ({run}) ended: {reason}", name=name, run=run["run"],
                                 reason=RESTARTED))
            if failures:
                self._log("warning", f"Script {name} ({run['run']}): input cleanup failed: "
                                     f"{'; '.join(failures)[:500]}")
            if run["owner"]["playerId"] or run["owner"]["xuid"]:
                self._notices.append({**run, "name": name})
        self.journal.write([run for run in self._journal_runs() if run["channels"]])

    def _notify_restarted(self, records: list[dict]) -> None:
        notices, self._notices = self._notices, []
        for notice in notices:
            owner = notice["owner"]
            record = next((record for record in records
                           if record["playerId"] == owner["playerId"]
                           or (owner["xuid"] and record.get("xuid") == owner["xuid"])), None)
            if record is not None:
                language = owner["language"]
                self.deliver(record["playerId"], [reply(tr(language, "Script {name} ({run}) ended: {reason}",
                                                           name=notice["name"], run=notice["run"],
                                                           reason=tr(language, RESTARTED)))])

    def _poll_loop(self) -> None:
        published = None
        while not self._closed.wait(POLL_SECONDS):
            try:
                self.runner.poll()
            except Exception as error:  # noqa: BLE001 - one bad poll must not stop the later ones
                self._log("error", f"Bot loop poll failed: {type(error).__name__}: {error}")
            link = self.web_link
            try:
                if link is not None and link.connected.is_set():
                    bds = self.link.connected
                    if bds != published:
                        link.publish_cache()
                        if published is not None:
                            self.web_api.status_changed()
                        published = bds
            except Exception as error:  # noqa: BLE001 - a web hiccup must not stop lease renewals
                self._log("error", f"Web status poll failed: {type(error).__name__}: {error}")

    # -- link callbacks (the link's ordered thread) -------------------------

    def _grant_revision(self, player_id: str) -> int:
        return self.authority.grant_revisions.get(player_id)

    def _role(self, xuid: str) -> str:
        return self.authority.role(xuid)

    def _resolve_owner(self, gamertag: str) -> tuple[str, str] | None:
        """4c: an online player's XUID by GamerTag, else an allowed controller grant or binding."""
        matched = (gamertag or "").casefold()
        for record in self.link.presence.online():
            name, xuid = record.get("name") or "", record.get("xuid") or ""
            # Local Bots and unauthenticated players have no XUID and can never own anything.
            if _is_xuid(xuid) and name.casefold() == matched:
                return f"xuid:{xuid}", name
        with self.authority.lock:
            rows = self.authority.report()
        for row in rows:
            if (row.get("state") == "allowed" and row.get("xuid")
                    and row["name"].casefold() == matched):
                return f"xuid:{row['xuid']}", row["name"]
        return None

    def _presence(self, kind: str, records: list[dict]) -> None:
        if kind == "snapshot" and self._notices:
            self._notify_restarted(records)
        if kind in {"snapshot", "join"}:
            self._send_permissions(self.authority.joined(records, snapshot=kind == "snapshot"))
        elif kind == "quit":
            for record in records:
                self.authority.quit(record["playerId"])

    def _submit(self, submission: Submission) -> dict:
        principal = submission.principal
        if submission.guard is not None:
            try:
                principal = replace(principal, group_guard=decode_view(submission.guard))
            except ValueError as error:
                raise LinkError("invalid", f"invalid form guard: {error}") from None
        to = principal.player_id or "console"
        if principal.kind == "player":
            record = self.link.presence.player(principal.player_id)
            with self.authority.lock:
                allowed = record is not None and self.authority.allows(record)
            if not allowed:
                self.deliver(to, [f"Endbot: {tr(principal.language, 'you do not have Bot control permission')}"])
                return {"accepted": False, "code": "unauthorized"}
            # What a player last used is what a later notice to them speaks while they are offline.
            if record.get("xuid"):
                self._languages[record["xuid"]] = principal.language
        if submission.root == "botcontrollers":
            if not principal.console:
                self.deliver(to, ["Endbot: controller management is available only from the server console"])
                return {"accepted": False, "code": "unauthorized"}
            lines, permissions = self.authority.manage(list(submission.argv or ()))
            self._grants_changed()
            self.deliver("console", lines)
            self._send_permissions(permissions)
            return {"accepted": True, "code": "ok"}
        if submission.root == "botweb":
            return self._botweb(submission, principal, to)
        if submission.root == "botask":
            if submission.argv is None:
                raise LinkError("unsupported", "operation submissions are not supported yet")
            accepted = self.ask_service.submit(" ".join(submission.argv), principal)
            return {"accepted": accepted, "code": "ok" if accepted else "refused"}
        if submission.argv is None:
            raise LinkError("unsupported", "operation submissions are not supported yet")
        if not self.runner.submit(list(submission.argv), principal, command=submission.root):
            self.deliver(to, [f"Endbot: {tr(principal.language, 'command service is unavailable')}"])
            return {"accepted": False, "code": "unavailable"}
        return {"accepted": True, "code": "ok"}

    def _botweb(self, submission: Submission, principal: Principal, to: str) -> dict:
        if principal.kind != "player":
            self.deliver(to, ["Endbot: /botweb is available only to players; use `endbot web revoke` here"])
            return {"accepted": False, "code": "unauthorized"}
        if submission.argv is None:
            raise LinkError("unsupported", "operation submissions are not supported yet")
        # Allowed above, from the same presence record: the XUID here is endbotd's, not the plugin's word.
        record = self.link.presence.player(principal.player_id)
        lines = self.web.command(record, principal.language, list(submission.argv)) if record is not None else []
        self.deliver(to, [f"Endbot: {line}" for line in lines])
        return {"accepted": True, "code": "ok"}

    def _passkey_added(self, account: dict) -> None:
        """Someone added a passkey to this account: if that was not its owner, they should hear (P4)."""
        if self.web_api is not None:
            self.web_api.notify_account(account["xuid"], "passkey_added")
        record = next((record for record in self.link.presence.online() if record.get("xuid") == account["xuid"]),
                      None)
        if record is not None:
            line = tr(self._player_language(account["xuid"]), "A passkey was added to your web account")
            self.deliver(record["playerId"], [f"Endbot: {line}"])

    # -- the endbot CLI (its connection's ordered thread) ---------------------

    def _cli_controllers(self, body: dict) -> dict:
        """``endbot controllers add|remove|list`` (P8): run as the console, answered on the CLI connection."""
        operation, target, role = body.get("operation"), body.get("target"), body.get("role")
        if operation not in {"add", "remove", "list"}:
            raise ValueError("expected add, remove or list")
        if operation == "list":
            if target is not None:
                raise ValueError("list takes no target")
        elif not isinstance(target, str) or not target.strip() or not target.isprintable() or len(target) > 256:
            raise ValueError("a non-empty printable target of at most 256 characters is required")
        if role is not None:
            if not isinstance(role, str) or role not in {"scripter", "controller"}:
                raise ValueError("role must be scripter or controller")
            if operation != "add":
                raise ValueError("role is only accepted for add")
        # The target is one whole name; it is never reparsed as console text.
        result, permissions = self.authority.operation([operation], target, role=role)
        self._grants_changed()
        self._send_permissions(permissions)
        if operation != "list":
            self._log("info", f"endbot CLI controllers {operation}: {result['messages'][0]}")
        return {"ok": result["ok"], "messages": list(result["messages"]), "entries": result.get("entries", [])}

    def _cli_web(self, body: dict) -> dict:
        """``endbot web revoke``: run as the console, answered on the CLI connection."""
        operation, target = body.get("operation"), body.get("target")
        if operation == "revoke-site-sessions":
            return self.web.revoke_site_sessions()
        if operation == "domain-change":
            return self.web.domain_changed()
        if operation == "status":
            return self._web_status()
        if operation == "reload":
            return self._reload_web()
        if operation != "revoke":
            raise ValueError("expected revoke, revoke-site-sessions, domain-change, status or reload")
        if not isinstance(target, str) or not target.strip() or not target.isprintable() or len(target) > 256:
            raise ValueError("a non-empty printable target of at most 256 characters is required")
        return self.web.revoke(target)

    # -- toward the plugin (the delivery thread) ----------------------------

    def _player_language(self, xuid: str) -> str:
        """The language a notice to this player speaks when no command of theirs carries one (a trigger's).

        The language of their last command since endbotd started (the plugin already applied [ui] language to it);
        before any, their client locale under [ui] language while online; otherwise "auto" falls back to English.
        """
        if self._languages.get(xuid):
            return self._languages[xuid]
        record = next((record for record in self.link.presence.online() if record.get("xuid") == xuid), None)
        if record is not None and record.get("locale"):
            return resolve_language(self._language_setting, record["locale"])
        return "en" if self._language_setting == DEFAULT_LANGUAGE_SETTING else self._language_setting

    def _resolve_sender(self, source: Principal):
        if source.player_id is None:
            return _Sender(self, "console")
        return _Sender(self, source.player_id) if self.link.presence.player(source.player_id) else None

    def _show_view(self, sender: _Sender, view) -> None:
        try:
            wire = encode_view(view)
        except TypeError as error:
            self._log("warning", f"A form view could not be sent to the plugin: {error}")
            return
        self.deliver_now(sender.to, [], wire)

    def _chain_problem(self) -> str | None:
        """Why `/botscript run chain` would not reach Endbot's built-in: no store, or an older stored script."""
        store = self.scripts.store
        if store is None:
            return "scripts_unavailable"
        try:
            return None if store.get("chain").builtin else "chain_shadowed"
        except LocalizedError:
            return "chain_shadowed"

    def _ask_bots(self, principal: Principal) -> list[dict]:
        """Online Bot profiles ``principal`` may control, using ownership's visibility rule itself."""
        ownership = self.commands.ownership
        bots = []
        for profile in bot_profiles(self._runtime_control):
            if not isinstance(profile, dict) or profile.get("connectionState") != "online":
                continue
            identity = profile.get("identityId")
            try:
                visible = ownership is None or ownership.visible_to("bots", str(identity), principal)
            except (TypeError, ValueError):
                visible = False
            if visible:
                bots.append(profile)
        return bots

    def _ask_deliver(self, to: str, lines: list[str], view=None) -> None:
        """Queue /botask output; encode a form inside the delivery task so ordering is unchanged."""
        if view is None:
            self.deliver(to, lines)
            return

        def deliver_view() -> None:
            try:
                wire = encode_view(view)
            except TypeError as error:
                self._log("warning", f"A /botask form view could not be sent to the plugin: {error}")
                return
            self.deliver_now(to, lines, wire)

        try:
            self._delivery.submit(deliver_view)
        except RuntimeError:
            pass

    def deliver(self, to: str, lines: list[str]) -> None:
        """Queue chat lines behind every earlier delivery."""
        try:
            self._delivery.submit(self.deliver_now, to, lines)
        except RuntimeError:
            pass

    def deliver_now(self, to: str, lines: list[str], view: dict | None = None) -> None:
        if to == "console":
            lines = [strip_colors(line) for line in lines]
        try:
            delivered = self.link.deliver(to, lines, view, timeout=DELIVERY_SECONDS)
        except LinkError as error:
            if error.code != "unavailable":
                self._log("warning", f"Delivery to the plugin failed: {error}")
            return
        if not delivered:
            dropped = "a form and " if view is not None else ""
            self._log("warning", f"Delivery to player {to} dropped {dropped}{len(lines)} line(s): player offline")

    def _send_permissions(self, permissions: list[tuple[str, bool]]) -> None:
        def send(player_id: str, allowed: bool) -> None:
            try:
                self.link.permission(player_id, allowed, timeout=DELIVERY_SECONDS)
            except LinkError as error:
                if error.code != "unavailable":
                    self._log("warning", f"Control permission update failed: {error}")

        for player_id, allowed in permissions:
            try:
                self._delivery.submit(send, player_id, allowed)
            except RuntimeError:
                return
