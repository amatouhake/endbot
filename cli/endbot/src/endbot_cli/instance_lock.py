"""Instance-wide lifecycle lock in ``state/run/instance.lock``.

The lock serializes commands that mutate or supervise one instance. It is an
OS-level lock on the file, not the file's existence: the file may remain after
a command exits, but the lock is released automatically when the process dies.
The locked file records the command and PID so a refused command can say what
is holding the instance. Windows locks only byte zero and the JSON record starts
at byte one, because a locked byte is inaccessible even to a reader there.
"""

from __future__ import annotations

import errno
import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

INSTANCE_LOCK = "instance.lock"
_WINDOWS_LOCK_BYTES = 1
_WINDOWS_CONTENTION_ERRNOS = frozenset(
    (
        getattr(errno, "EACCES", 13),
        getattr(errno, "EBUSY", 16),
        getattr(errno, "EDEADLOCK", 33),
        getattr(errno, "EDEADLK", 36),
    )
)


class InstanceLockError(RuntimeError):
    """The instance lock cannot be acquired."""


def instance_lock_path(run_dir: Path) -> Path:
    return Path(run_dir) / INSTANCE_LOCK


def _describe_holder(path: Path) -> str | None:
    try:
        with open(path, "rb") as handle:
            handle.seek(1)
            document = json.loads(handle.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    command = document.get("command")
    pid = document.get("pid")
    if not isinstance(command, str) or not command:
        return None
    if isinstance(pid, int) and pid > 0:
        return f"{command}, pid {pid}"
    return command


def _busy_error(path: Path) -> InstanceLockError:
    holder = _describe_holder(path)
    detail = f" ({holder})" if holder else ""
    return InstanceLockError(
        f"another endbot command is using this instance{detail}; wait for it to finish (lock: {path})"
    )


class _InstanceFileLock:
    def __init__(self, path: Path, command: str) -> None:
        self.path = path
        self.command = command
        self._handle = None

    def acquire(self) -> _InstanceFileLock:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")  # noqa: SIM115 - closed in release() while the lock is held
        except OSError as error:
            raise InstanceLockError(f"could not open instance lock {self.path}: {error}") from error
        try:
            self._lock_os(handle)
        except InstanceLockError:
            handle.close()
            raise
        except OSError as error:
            handle.close()
            raise InstanceLockError(f"could not lock {self.path}: {error}") from error
        try:
            self._write_record(handle)
        except OSError as error:
            self._release_os(handle)
            handle.close()
            raise InstanceLockError(f"could not record the instance lock holder in {self.path}: {error}") from error
        self._handle = handle
        return self

    def _lock_os(self, handle) -> None:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, _WINDOWS_LOCK_BYTES)
            except OSError as error:
                if error.errno in _WINDOWS_CONTENTION_ERRNOS:
                    raise _busy_error(self.path) from error
                raise
            return

        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                raise _busy_error(self.path) from error
            raise

    def _write_record(self, handle) -> None:
        record = {
            "command": self.command,
            "pid": os.getpid(),
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        handle.seek(0)
        handle.truncate(0)
        handle.write(b"\n" + (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8"))
        handle.flush()

    def _release_os(self, handle) -> None:
        if os.name != "nt":
            return
        import msvcrt

        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, _WINDOWS_LOCK_BYTES)
        except OSError:
            pass

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        self._release_os(handle)
        handle.close()


@contextmanager
def hold_instance_lock(run_dir: Path, command: str) -> Iterator[_InstanceFileLock]:
    """Acquire the instance lock for ``command``; release it on every exit."""

    lock = _InstanceFileLock(instance_lock_path(Path(run_dir)), command).acquire()
    try:
        yield lock
    finally:
        lock.release()


def uses_instance_lock(command: str, *, label: str | None = None) -> Callable:
    """Decorator for a ``run_*`` command whose first argument is InstancePaths.

    ``command`` is recorded in the lock file; ``label`` is the command name used
    in the failure line (``update --rollback`` still reports ``FAIL update``).
    """

    failure_label = label or command.split()[0]

    def decorator(function: Callable) -> Callable:
        @wraps(function)
        def wrapper(paths, *args, **kwargs):
            try:
                with hold_instance_lock(paths.state_run, command):
                    return function(paths, *args, **kwargs)
            except InstanceLockError as error:
                print(f"FAIL {failure_label}: {error}", file=sys.stderr, flush=True)
                return 1

        return wrapper

    return decorator


__all__ = ["INSTANCE_LOCK", "InstanceLockError", "hold_instance_lock", "instance_lock_path", "uses_instance_lock"]
