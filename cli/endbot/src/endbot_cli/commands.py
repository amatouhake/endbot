"""Instance lifecycle commands: ``start``, ``stop``, ``console``, ``controllers reset``.

``endbot start`` implements docs/OPERATIONS.md, "Start and stop": regenerate the
derived configs ("Generated files"), run the fail-fast doctor checks ("Checking health"),
refuse on any FAIL or on a ``<server>/version.txt`` mismatch with the lock,
start the runtime, wait for ``endbot_runtime_ready``, re-check
``[local-bot-auth]`` (the owner keys are created by the runtime on the very
first start, after configs are generated), then supervise runtime + BDS in the
foreground until a stop condition.

``endbot stop`` and ``endbot console`` are other-terminal commands over the
``state/run/`` request files (see runstate.py); both refuse clearly when no
live supervisor exists and clean up stale PID files.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence

from endbot_cli.config import ConfigError, load_config
from endbot_cli.configgen import (
    ConfigGenerationError,
    generate_all,
    refresh_runtime_config_throttle,
    uses_lan_discovery,
)
from endbot_cli.controllers import ControllersError, load_controllers, remove_binding, save_controllers
from endbot_cli.doctor import FAIL, DoctorContext, check_local_bot_auth, local_web_origin, run_doctor
from endbot_cli.instance import InstancePaths
from endbot_cli.instance_lock import uses_instance_lock
from endbot_cli.netcheck import lan_discovery_port_problem
from endbot_cli.processes import ToolchainError, process_alive, resolve_toolchain
from endbot_cli.runstate import (
    RUNNING,
    STALE,
    append_console_line,
    clean_supervisor_pid,
    inspect_supervisor,
    read_last_exit,
    request_stop,
)
from endbot_cli.stores import StoreError, StoreLayout
from endbot_cli.stores import migrate as migrate_stores
from endbot_cli.supervisor import Supervisor, SupervisorOptions

_STDIN_DEFAULT = object()


def first_start_tolerable(name: str, paths: InstancePaths) -> bool:
    """True for doctor FAILs that the very first start legitimately produces.

    The runtime creates the control token and the owner key pair after config
    generation, so a first start may not have them yet; the strict
    ``[local-bot-auth]`` re-check runs again right before BDS starts.
    """

    if name == "control-token" and not paths.control_token.exists():
        return True
    return name == "local-bot-auth" and not paths.owner_public_key.exists()


def _print(message: str) -> None:
    print(message, flush=True)


def _fail(message: str) -> int:
    print(message, file=sys.stderr, flush=True)
    return 1


WEB_CHECKS = frozenset({"web", "web-trusted-site"})


@uses_instance_lock("start")
def run_start(
    paths: InstancePaths,
    *,
    exit_with_bds: bool = False,
    environ: Mapping[str, str] | None = None,
    stdin: Iterable[str] | None | object = _STDIN_DEFAULT,
    echo: Callable[[str], None] | None = None,
    install_signal_handlers: bool = True,
    runtime_command: Sequence[str] | None = None,
    server_command: Sequence[str] | None = None,
    endbotd_command: Sequence[str] | None = None,
    installed_endstone_version: Callable[[], str | None] | None = None,
    lan_port_check: Callable[[], str | None] | None = None,
    ready_timeout: float = 30.0,
    stop_timeout: float = 60.0,
    runtime_stop_timeout: float = 15.0,
    poll_interval: float = 0.2,
    restart_initial_backoff: float = 1.0,
    restart_max_backoff: float = 30.0,
    restart_max_failures: int = 5,
    restart_failure_window: float = 300.0,
) -> int:
    """Run the start sequence (docs/OPERATIONS.md, "Start") and supervise in the foreground.

    The ``*_command`` and timing parameters are internal test hooks; production
    callers get the real child commands and the documented timeouts.
    """

    try:
        config = load_config(paths.endbot_toml)
    except ConfigError as error:
        return _fail(f"FAIL start: {error}")

    state = inspect_supervisor(paths.state_run)
    if state.status == RUNNING:
        return _fail(f"FAIL start: a supervisor (pid {state.pid}) is already running; run `endbot stop` first")
    if state.status == STALE:
        _print(f"WARN start: stale {paths.state_run / 'supervisor.pid'} (pid {state.pid} is not running); removed")
        clean_supervisor_pid(paths.state_run)

    server = config.server.resolve(paths.root)
    try:
        # The first start after an update from a version before endbotd moves the stores (P7 amendment).
        for message in migrate_stores(StoreLayout.for_instance(paths, server)):
            _print(message)
    except StoreError as error:
        return _fail(f"FAIL start: {error}")
    try:
        generated = generate_all(config, paths, server)
    except (ConfigGenerationError, ToolchainError) as error:
        # ToolchainError: an unreadable or empty app/current while locating the bundled runner.
        return _fail(f"FAIL start: {error}")
    for message in generated.messages:
        _print(message)

    context = DoctorContext(paths=paths, live=False, installed_endstone_version=installed_endstone_version)
    results = run_doctor(context)
    fatal = False
    for result in results:
        if result.status == FAIL and first_start_tolerable(result.name, paths):
            _print(f"WARN {result.name}: {result.message} (first start: the runtime creates this during start)")
            continue
        if result.status == FAIL and result.name in WEB_CHECKS:
            # endbotd keeps the broken part of the web off; players should not lose the server over it.
            _print(f"WARN {result.name}: {result.message} (the web stays off; the server starts anyway)")
            continue
        _print(result.line())
        if result.status == FAIL:
            fatal = True
    if fatal:
        return _fail("FAIL start: refusing to start (fix the FAIL lines above)")

    server_command_overridden = server_command is not None
    try:
        toolchain = resolve_toolchain(paths, environ)
    except ToolchainError as error:
        if runtime_command is None or server_command is None or endbotd_command is None:
            return _fail(f"FAIL start: {error}")
        toolchain = None
    if runtime_command is None:
        runtime_command = (
            str(toolchain.node),
            str(toolchain.runtime_dir / "src" / "cli.js"),
            "--config",
            str(generated.runtime_config),
        )
    if endbotd_command is None:
        endbotd_command = (str(toolchain.python), "-m", "endbotd", "--config", str(generated.endbotd_config))
    if server_command is None:
        server_command = (
            str(toolchain.python),
            "-m",
            "endbot_cli.endstone_entry",
            "-s",
            str(server),
            "--no-interactive",
        )

    def recheck_local_bot_auth() -> str | None:
        result = check_local_bot_auth(server, paths)
        return None if result.status != FAIL else f"{result.name}: {result.message}"

    def refresh_runtime_config() -> None:
        # `start` after BDS stopped: endstone.toml may have changed meanwhile (docs/WEB.md P10).
        refresh_runtime_config_throttle(generated.runtime_config, server)

    def recheck_ports() -> str | None:
        # The checks a first start runs before the runtime, for `start` after BDS exited (docs/WEB.md P10).
        problem = lan_port_check() if uses_lan_discovery(config) and lan_port_check is not None else None
        return problem

    options = SupervisorOptions(
        run_dir=paths.state_run,
        runtime_command=tuple(runtime_command),
        server_command=tuple(server_command),
        endbotd_command=tuple(endbotd_command),
        control_token_file=paths.control_token,
        control_host="127.0.0.1",
        control_port=config.runtime.control_port,
        ready_timeout=ready_timeout,
        stop_timeout=stop_timeout,
        runtime_stop_timeout=runtime_stop_timeout,
        poll_interval=poll_interval,
        restart_initial_backoff=restart_initial_backoff,
        restart_max_backoff=restart_max_backoff,
        restart_max_failures=restart_max_failures,
        restart_failure_window=restart_failure_window,
        keep_endbotd_after_bds=config.web.enabled and not exit_with_bds,
        refresh_runtime_config=refresh_runtime_config,
    )
    stdin_stream = sys.stdin if stdin is _STDIN_DEFAULT else stdin
    supervisor = Supervisor(
        options, stdin=stdin_stream, echo=echo, pre_server_check=recheck_local_bot_auth,
        pre_restart_check=recheck_ports,
    )
    if not supervisor.discard_stale_requests():
        return _fail("FAIL start: a stale request file from the previous run cannot be removed")
    if supervisor.previous_processes_block_start():
        return _fail("FAIL start: refusing to start over a live process from the previous run")

    # Fake children bring no BDS; production LAN discovery checks its port.
    if uses_lan_discovery(config) and lan_port_check is None and not server_command_overridden:
        lan_port_check = lan_discovery_port_problem
    problem = lan_port_check() if uses_lan_discovery(config) and lan_port_check is not None else None
    if problem is not None:
        return _fail(f"FAIL start: {problem}")

    web_failed = any(result.name == "web" and result.status == FAIL for result in results)
    if config.web.enabled and config.web.local and not web_failed:
        _print(f"Web UI: {local_web_origin(config.web.local_port)}")
    if install_signal_handlers:
        _install_signal_handlers(supervisor)
    return supervisor.run()


def _install_signal_handlers(supervisor: Supervisor) -> None:
    def handler(signum, _frame) -> None:
        supervisor.request_stop(f"interrupt (signal {signum}) received")

    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is None:
            continue
        try:
            signal.signal(signum, handler)
        except (OSError, ValueError):  # not the main thread, or unsupported on this platform
            pass


def _report_stopped(paths: InstancePaths, previous: dict | None) -> int:
    """Report the supervisor's own exit record; an UNCLEAN stop is a failure (docs/OPERATIONS.md, "Stop")."""

    record = read_last_exit(paths.state_run)
    if record is None or record == previous:
        _print("stop: supervisor stopped (no new exit record)")
        return 0
    if record.get("unclean"):
        return _fail(
            f"FAIL stop: supervisor stopped UNCLEAN (runtime exit {record.get('runtimeExit')}, "
            f"server exit {record.get('serverExit')}); see {record.get('logDir')}"
        )
    _print("stop: supervisor stopped cleanly")
    return 0


def run_stop(paths: InstancePaths, *, timeout: float = 120.0, poll_interval: float = 0.25) -> int:
    """Request a stop and wait for the supervisor to exit (docs/OPERATIONS.md, "Stop")."""

    state = inspect_supervisor(paths.state_run)
    if state.status == STALE:
        clean_supervisor_pid(paths.state_run)
        return _fail(
            f"FAIL stop: stale {paths.state_run / 'supervisor.pid'} (pid {state.pid} is not running); "
            "removed it, nothing is running"
        )
    if state.status != RUNNING:
        return _fail(f"FAIL stop: no supervisor is running ({paths.state_run / 'supervisor.pid'} is missing)")
    previous = read_last_exit(paths.state_run)
    request_stop(paths.state_run)
    _print(f"stop: requested; waiting up to {timeout:g}s for supervisor pid {state.pid} to exit")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_alive(state.pid):
            return _report_stopped(paths, previous)
        time.sleep(poll_interval)
    if not process_alive(state.pid):
        return _report_stopped(paths, previous)
    return _fail(
        f"FAIL stop: supervisor pid {state.pid} is still running after {timeout:g}s; "
        f"inspect {paths.state_run / 'last-exit.json'} and {paths.state_run / 'logs'}"
    )


def run_console(paths: InstancePaths, line: str) -> int:
    """Queue one BDS console line for the supervisor (docs/OPERATIONS.md, "Start and stop")."""

    if "\n" in line or "\r" in line:
        return _fail("FAIL console: the request must be a single line")
    state = inspect_supervisor(paths.state_run)
    if state.status == STALE:
        clean_supervisor_pid(paths.state_run)
        return _fail(
            f"FAIL console: stale {paths.state_run / 'supervisor.pid'} (pid {state.pid} is not running); "
            "removed it, nothing is running"
        )
    if state.status != RUNNING:
        return _fail(f"FAIL console: no supervisor is running ({paths.state_run / 'supervisor.pid'} is missing)")
    append_console_line(paths.state_run, line)
    _print(f"console: queued for the BDS console: {line}")
    return 0


def run_controllers_reset(paths: InstancePaths, gamertag: str) -> int:
    """Return one controller binding to pending (docs/OPERATIONS.md, "Granting access")."""

    state = inspect_supervisor(paths.state_run)
    if state.status == RUNNING:
        return _fail(
            f"FAIL controllers reset: a supervisor (pid {state.pid}) is running; "
            "run `endbot stop` first (the plugin rewrites controllers.json while running)"
        )
    if state.status == STALE:
        _print(f"WARN controllers reset: stale {paths.state_run / 'supervisor.pid'} (pid {state.pid}); removed")
        clean_supervisor_pid(paths.state_run)
    try:
        controllers = load_controllers(paths.state_controllers)
    except ControllersError as error:
        return _fail(f"FAIL controllers reset: {error}")
    if controllers.find(gamertag) is None:
        _print(f"controllers reset: {gamertag} has no bootstrap binding; runtime policy overrides are unchanged")
        return 0
    save_controllers(paths.state_controllers, remove_binding(controllers, gamertag))
    _print(f"controllers reset: removed the binding for {gamertag}; bootstrap enrollment is pending again")
    _print(
        "Runtime controller policy overrides are unchanged; use controllers add/remove while running to change access."
    )
    return 0


def _web_operator_request(paths: InstancePaths) -> Callable[[str], dict]:
    from endbot_cli.endbotd_client import web_request

    def request(operation: str) -> dict:
        config = load_config(paths.endbot_toml)
        return web_request(paths.state_run, paths.endbotd_token, config.endbotd.link_port, operation, timeout=30)

    return request


def run_web_deploy(paths: InstancePaths, *, environ: Mapping[str, str] | None = None, **options) -> int:
    """`endbot web deploy` (docs/WEB.md P1, P9)."""
    from endbot_cli.webdeploy import deploy, read_token

    try:
        if load_config(paths.endbot_toml).web.local:
            return _fail("FAIL web deploy: [web] local = true serves the web on this PC; "
                         "set local = false to use Cloudflare")
        token = read_token(os.environ if environ is None else environ)
        return 0 if deploy(paths, token=token, report=_print, request=_web_operator_request(paths), **options) else 1
    except KeyboardInterrupt:
        return _fail("FAIL web deploy: interrupted; run it again")
    except (OSError, ValueError) as error:
        return _fail(f"FAIL web deploy: {error}")


def run_web_rotate_key(paths: InstancePaths, *, environ: Mapping[str, str] | None = None) -> int:
    """`endbot web rotate-key` (docs/WEB.md P1)."""
    from endbot_cli.webdeploy import read_token, rotate_key

    try:
        token = read_token(os.environ if environ is None else environ)
        return 0 if rotate_key(paths, token=token, report=_print, request=_web_operator_request(paths)) else 1
    except KeyboardInterrupt:
        return _fail("FAIL web rotate-key: interrupted; run it again")
    except (OSError, ValueError) as error:
        return _fail(f"FAIL web rotate-key: {error}")


def run_web_revoke(paths: InstancePaths, target: str | None, *, site_sessions: bool = False) -> int:
    """`endbot web revoke`: only endbotd writes the web store (docs/WEB.md P6, P12)."""
    from endbot_cli.endbotd_client import web_request

    if (target is None) == (not site_sessions):
        return _fail("FAIL web revoke: give either a GamerTag or xuid:<id>, or --site-sessions")
    operation = "revoke-site-sessions" if site_sessions else "revoke"
    try:
        config = load_config(paths.endbot_toml)
        result = web_request(paths.state_run, paths.endbotd_token, config.endbotd.link_port, operation, target)
    except ConfigError as error:
        return _fail(f"FAIL web revoke: {error}")
    except KeyboardInterrupt:
        return _fail("FAIL web revoke: interrupted; the result is unknown; run it again")
    except (OSError, ValueError) as error:
        return _fail(f"FAIL web revoke: {error}")
    for message in result["messages"]:
        _print(message) if result["ok"] else _fail(message)
    return 0 if result["ok"] else 1


def run_controllers_live(paths: InstancePaths, operation: str, target: str | None = None,
                         role: str | None = None) -> int:
    """Ask endbotd over its loopback CLI endpoint; only endbotd writes policy (docs/ENDBOTD.md P8)."""
    from endbot_cli.endbotd_client import controllers_request

    try:
        config = load_config(paths.endbot_toml)
    except ConfigError as error:
        return _fail(f"FAIL controllers: {error}")
    try:
        result = controllers_request(
            paths.state_run, paths.endbotd_token, config.endbotd.link_port, operation, target, role=role
        )
    except KeyboardInterrupt:
        return _fail("FAIL controllers: interrupted; result is unknown; inspect controllers list before retrying")
    except (OSError, ValueError) as error:
        return _fail(f"FAIL controllers: {error}")
    for message in result["messages"]:
        _print(message) if result["ok"] else _fail(message)
    return 0 if result["ok"] else 1
