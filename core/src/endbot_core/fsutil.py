"""Durably atomic filesystem writes shared by endbotd's stores."""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def _fsync_directory(directory: Path) -> None:
    """Flush ``directory``'s rename to disk on POSIX; Windows cannot open directories this way."""
    if os.name == "nt":
        return
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _create_temporary(path: Path, *, prefix: str, suffix: str, mode: int) -> tuple[int, Path]:
    """Create a new temporary file beside ``path`` without following an existing one."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    flags |= getattr(os, "O_BINARY", 0)
    for _ in range(100):
        temporary = path.parent / f"{prefix}{secrets.token_hex(8)}{suffix}"
        try:
            return os.open(temporary, flags, mode), temporary
        except FileExistsError:
            continue
    raise FileExistsError(f"could not create a temporary file in {path.parent}")


def _atomic_write(path: Path, data: str | bytes, *, binary: bool, encoding: str, newline: str | None,
                  mode: int, prefix: str | None, suffix: str, dir_mode: int | None) -> None:
    path = Path(path)
    if dir_mode is None:
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        path.parent.mkdir(mode=dir_mode, parents=True, exist_ok=True)
    prefix = f".{path.stem}-" if prefix is None else prefix
    descriptor, temporary = _create_temporary(path, prefix=prefix, suffix=suffix, mode=mode)
    try:
        try:
            stream = os.fdopen(descriptor, "wb" if binary else "w", encoding=None if binary else encoding,
                               newline=None if binary else newline)
        except BaseException:
            os.close(descriptor)
            raise
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8", newline: str | None = None,
                      mode: int = 0o600, prefix: str | None = None, suffix: str = ".tmp",
                      dir_mode: int | None = None) -> None:
    """Write ``text`` atomically and flush both the file and, on POSIX, its directory.

    The temporary file is created in the target directory, so ``os.replace`` is a rename on one filesystem.
    ``mode`` is the creation mode before the umask, matching the call site's previous file creation behavior.
    """
    _atomic_write(path, text, binary=False, encoding=encoding, newline=newline, mode=mode, prefix=prefix,
                  suffix=suffix, dir_mode=dir_mode)


def atomic_write_bytes(path: Path, data: bytes, *, mode: int = 0o600, prefix: str | None = None,
                       suffix: str = ".tmp", dir_mode: int | None = None) -> None:
    """Write ``data`` atomically and flush both the file and, on POSIX, its directory."""
    _atomic_write(path, data, binary=True, encoding="utf-8", newline=None, mode=mode, prefix=prefix,
                  suffix=suffix, dir_mode=dir_mode)
