"""`endbot ask`: local Gemini API key management.

The key is prompted without echo or read through ``--stdin`` for scripts. It is
never accepted in argv, printed, or logged; only its fixed instance file is written.
"""

from __future__ import annotations

import getpass
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from endbot_cli.config import ConfigError, load_config
from endbot_cli.fsutil import atomic_write_text
from endbot_cli.instance import InstancePaths
from endbot_cli.terminal import has_terminal


class AskKeyError(ValueError):
    """A key input or storage problem whose message never carries the key."""


def _ask_fail(command: str, message: str) -> int:
    print(f"FAIL ask {command}: {message}", file=sys.stderr, flush=True)
    return 1


def _validate_ask_key(key: str) -> None:
    if not key:
        raise AskKeyError("the API key is empty")
    if len(key) > 512:
        raise AskKeyError("the API key is longer than 512 characters")
    if any(character.isspace() or not character.isprintable() for character in key):
        raise AskKeyError("the API key must not contain whitespace or control characters")


def _read_ask_key(
    use_stdin: bool,
    *,
    stdin: TextIO | None = None,
    prompt: Callable[[str], str] | None = None,
) -> str:
    stream = sys.stdin if stdin is None else stdin
    if use_stdin:
        try:
            line = stream.readline()
        except OSError as error:
            raise AskKeyError(f"the API key could not be read from stdin: {error}") from error
        if line == "":
            raise AskKeyError("no API key line was read from stdin")
        return line.rstrip("\r\n")
    if not has_terminal(stream):
        raise AskKeyError("there is no interactive terminal to prompt on; use --stdin for scripts")
    prompt = getpass.getpass if prompt is None else prompt
    try:
        return prompt("Gemini API key (input hidden): ")
    except EOFError as error:
        raise AskKeyError("the API key prompt ended before a key was entered") from error


def _write_ask_key(path: Path, key: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, key + "\n")
    if os.name != "nt":
        os.chmod(path, 0o600)


def run_ask_set_key(paths: InstancePaths, *, use_stdin: bool = False) -> int:
    """Save the operator's Gemini key without ever printing or storing it beyond its file."""

    try:
        key = _read_ask_key(use_stdin)
        _validate_ask_key(key)
        _write_ask_key(paths.ask_key, key)
    except KeyboardInterrupt:
        return _ask_fail("set-key", "interrupted; the key was not saved")
    except (OSError, AskKeyError) as error:
        return _ask_fail("set-key", str(error))
    print(f"API key saved to {paths.ask_key}")
    return 0


def run_ask_clear_key(paths: InstancePaths) -> int:
    try:
        paths.ask_key.unlink()
    except FileNotFoundError:
        print(f"No API key was set at {paths.ask_key}")
        return 0
    except OSError as error:
        return _ask_fail("clear-key", str(error))
    print(f"API key deleted from {paths.ask_key}")
    return 0


def run_ask_status(paths: InstancePaths) -> int:
    try:
        config = load_config(paths.endbot_toml)
        key_set = paths.ask_key.is_file()
    except ConfigError as error:
        return _ask_fail("status", str(error))
    except OSError as error:
        return _ask_fail("status", str(error))
    print("enabled" if config.ask.enabled else "disabled")
    print(f"key: {'set' if key_set else 'not set'}")
    print(f"debug-log: {'true' if config.ask.debug_log else 'false'}")
    print(f"mode: {config.ask.mode}")
    print(f"model: {config.ask.model}")
    print(f"llm-model: {config.ask.llm_model}")
    print(f"confirm-below: {config.ask.confirm_below:g}")
    return 0
