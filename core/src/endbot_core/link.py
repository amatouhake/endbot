"""The persistent duplex link between the Endbot plugin and endbotd.

One loopback TCP connection carries newline-delimited JSON in both directions
(docs/ENDBOTD.md P2). The plugin dials out and opens with ``hello``; after
that either side sends requests and replies:

    {"id": 7, "type": "world", "body": {...}}              a request
    {"id": 7, "ok": true, "result": ...}                   its reply
    {"id": 7, "ok": false, "error": {"code", "message"}}   or a failure

Request ids are per sender, so a reply always answers a request its receiver
sent. Each side handles the other's requests in arrival order on one thread,
except types it declares concurrent (the plugin's ``world`` calls), so
presence reports and commands reach endbotd in the order they happened (P4).

Events (BOT-022, EVENTS.md E4): endbotd sends ``interest``, the whole set of
positions and event kinds it wants reported, after every hello and on every
change; the plugin answers with one ``events`` frame per tick holding at most
``MAX_EVENT_ITEMS`` occurrences and the count it had to drop. Neither carries
an owner: endbotd maps occurrences to watches and triggers itself.

Bounds: loopback only on both ends, a 1 MiB frame limit, the token compared in
constant time and never logged, a deadline on every request, and explicit
error codes. A protocol or registry-hash mismatch refuses the link.

The same listener is endbotd's CLI endpoint (P8): a ``hello`` with
``"client": "cli"`` and the same token opens a short connection that carries
only the CLI request types. Its request ids must be unique on the connection,
so a replayed request is refused instead of run twice.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import queue
import socket
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from pathlib import Path

from endbot_core import areas
from endbot_core.i18n import LocalizedError
from endbot_core.operations import REGISTRY
from endbot_core.principal import Principal

PROTOCOL = 3
MAX_FRAME_BYTES = 1024 * 1024
# One tick's occurrences in one ``events`` frame; the rest are counted in ``dropped`` (EVENTS.md E4).
MAX_EVENT_ITEMS = 256
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
HANDSHAKE_SECONDS = 10.0
REQUEST_SECONDS = 10.0
# Outbound frames waiting for the writer; a peer that stops reading loses the link, not memory.
MAX_QUEUED_FRAMES = 4096
MIN_TOKEN_LENGTH = 32
# CLI connections are short; these bound what a stuck or misbehaving one can hold.
MAX_CLI_CONNECTIONS = 4
MAX_CLI_REQUESTS = 64
CLI_IDLE_SECONDS = 60.0

LOGGER = logging.getLogger(__name__)

ROOTS = frozenset({"bot", "botask", "botgroup", "botscript", "botcontrollers", "botweb"})
PRESENCE_KINDS = frozenset({"snapshot", "join", "quit", "locale"})
# The ServerThreadWorld methods endbotd may call on the plugin.
WORLD_METHODS = frozenset({
    "default_spawn", "resolve_spawn_placement", "queue_spawn_placement", "clear_pending_placement", "observe",
    "target", "block_info", "reachable_block", "find_blocks", "resolve_area", "describe_entities", "inventory",
    "held_book_pages", "fill_held_book", "teleport", "look_at", "resolve_interaction", "resolve_mining",
    "resolve_mining_batch", "resolve_interaction_batch", "resolve_goto",
    "terrain_begin", "terrain_status", "terrain_cancel",
    "resolve_dismount", "assert_name_available", "capacity", "world_time", "online_players", "entity_sight",
    "visible_scan_begin", "visible_scan_status", "visible_scan_cancel",
})


class LinkError(RuntimeError):
    """A link failure with a wire-safe code (``unavailable``, ``timeout``, ``unauthorized``, ...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def registry_hash() -> str:
    """Fingerprint of the operation registry; both ends of a link must agree on it."""
    canonical = json.dumps(REGISTRY, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def require_loopback(host: str) -> str:
    if host not in LOOPBACK_HOSTS:
        raise ValueError("the endbotd link must use loopback")
    return host


def _peer_is_loopback(sock: socket.socket) -> bool:
    try:
        return ipaddress.ip_address(sock.getpeername()[0].split("%", 1)[0]).is_loopback
    except (OSError, ValueError):
        return False


def load_token(path: Path) -> str:
    """Read the link token; errors never include its contents."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise LinkError("unavailable", f"endbotd token unavailable: {type(error).__name__}") from None
    if len(token) < MIN_TOKEN_LENGTH:
        raise LinkError("unavailable", "endbotd token is invalid")
    return token


def token_matches(expected: str, supplied: object) -> bool:
    if not isinstance(supplied, str):
        return False
    return hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))


def encode(message: dict) -> bytes:
    try:
        body = json.dumps(message, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise LinkError("invalid", f"message is not JSON: {error}") from None
    if len(body) + 1 > MAX_FRAME_BYTES:
        raise LinkError("too_large", "message exceeds the 1 MiB frame limit")
    return body + b"\n"


class FrameReader:
    """Read newline-delimited JSON objects through one bounded buffer."""

    def __init__(self, sock: socket.socket) -> None:
        self._sock = sock
        self._buffer = bytearray()

    def read(self) -> dict:
        while True:
            index = self._buffer.find(b"\n")
            if index >= 0:
                line = bytes(self._buffer[:index])
                del self._buffer[:index + 1]
                break
            if len(self._buffer) >= MAX_FRAME_BYTES:
                raise LinkError("protocol", "frame exceeds the 1 MiB limit")
            chunk = self._sock.recv(65536)
            if not chunk:
                raise LinkError("unavailable", "link closed")
            self._buffer.extend(chunk)
        if len(line) + 1 > MAX_FRAME_BYTES:
            raise LinkError("protocol", "frame exceeds the 1 MiB limit")
        return _decode_frame(line)


def _decode_frame(line: bytes) -> dict:
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise LinkError("protocol", "frame is not JSON") from None
    except RecursionError:
        raise LinkError("protocol", "frame is too deeply nested") from None
    except Exception as error:  # noqa: BLE001 - every decoder failure is a protocol error, never a dead thread
        raise LinkError("protocol", f"frame could not be decoded: {type(error).__name__}") from None
    if not isinstance(message, dict) or not isinstance(message.get("id"), int):
        raise LinkError("protocol", "frame is not a message")
    return message


# -- value codecs ---------------------------------------------------------

_PRINCIPAL_WIRE = {
    "kind": "kind", "name": "name", "xuid": "xuid", "grant_revision": "grantRevision", "language": "language",
    "origin": "origin", "player_id": "playerId", "authorization_revision": "authorizationRevision",
    "run_id": "runId", "role": "role",
}


def principal_to_wire(principal: Principal) -> dict:
    """A Principal without its form guard, which travels as its own field."""
    wire = {}
    for field, key in _PRINCIPAL_WIRE.items():
        value = getattr(principal, field)
        if value is not None:
            wire[key] = list(value) if isinstance(value, tuple) else value
    return wire


def principal_from_wire(wire: object) -> Principal:
    if not isinstance(wire, dict):
        raise LinkError("invalid", "principal must be an object")
    values = {field: wire[key] for field, key in _PRINCIPAL_WIRE.items() if wire.get(key) is not None}
    if isinstance(values.get("authorization_revision"), list):
        values["authorization_revision"] = tuple(values["authorization_revision"])
    try:
        return Principal(**values)
    except (TypeError, ValueError) as error:
        raise LinkError("invalid", f"invalid principal: {error}") from None


def encode_value(value):
    """JSON-safe form of world-call arguments; Principals are tagged."""
    if isinstance(value, Principal):
        return {"$principal": principal_to_wire(value)}
    if isinstance(value, dict):
        return {str(key): encode_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode_value(item) for item in value]
    return value


def decode_value(value):
    if isinstance(value, dict):
        if set(value) == {"$principal"}:
            return principal_from_wire(value["$principal"])
        return {key: decode_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_value(item) for item in value]
    return value


def error_to_wire(error: BaseException) -> dict:
    """Keep the exception class that callers branch on: ValueError (and its
    LocalizedError template) stays a user-facing failure, everything else is a
    LinkError with a code."""
    if isinstance(error, LinkError):
        return {"code": error.code, "message": str(error)}
    if isinstance(error, LocalizedError):
        params = {key: value if value is None or isinstance(value, (str, int, float, bool)) else str(value)
                  for key, value in error.params.items()}
        wire = {"code": "invalid", "message": str(error), "template": error.template, "params": params}
        # A refusal's outcome code and data (BOT-028: out_of_reach, blocked with its obstruction, ...).
        outcome, data = getattr(error, "code", None), getattr(error, "data", None)
        if isinstance(outcome, str):
            wire["outcome"] = outcome
        if isinstance(data, dict):
            wire["data"] = data
        return wire
    if isinstance(error, ValueError):
        return {"code": "invalid", "message": str(error)}
    if isinstance(error, TimeoutError):
        return {"code": "timeout", "message": str(error) or "timed out"}
    if isinstance(error, RuntimeError):
        return {"code": "failed", "message": str(error)}
    return {"code": "internal", "message": type(error).__name__}


def error_from_wire(detail: object) -> Exception:
    if not isinstance(detail, dict):
        return LinkError("protocol", "malformed error")
    code, message = str(detail.get("code", "internal")), str(detail.get("message", ""))
    if code == "invalid":
        template, params = detail.get("template"), detail.get("params")
        if isinstance(template, str) and isinstance(params, dict):
            error = LocalizedError(template, **params)
            if isinstance(detail.get("outcome"), str):
                error.code = detail["outcome"]
            if isinstance(detail.get("data"), dict):
                error.data = detail["data"]
            return error
        return ValueError(message)
    return LinkError(code, message)


BLOCK_FACE_NUMBERS = {"down": 0, "up": 1, "north": 2, "south": 3, "west": 4, "east": 5}


def resolve_interaction_batch(world, requests: list[dict]) -> list[dict]:
    """Resolve one click per request for the repeating interactions of a poll, isolating failures per item.

    A request is ``{"identityId": str}`` plus one target: ``"crosshair": True``, ``"blockType": str``
    (with an optional resolved ``"area"``) or ``"coordinates": [x, y, z]`` (with an optional ``"face"``).
    Item *i* of the result is ``{"block": <resolve_interaction result>}``, ``{"entity": {"runtimeId": str}}``
    (the crosshair is on an entity), ``{}`` when there is nothing to click now, or ``{"error":
    error_to_wire(exc)}``. A ``ValueError`` from the world means nothing to click: out of reach, hidden, or
    the Bot not in the world for the moment. Malformed input raises ``ValueError`` for the whole call.
    """
    if not isinstance(requests, list):
        raise ValueError("interaction batch must be a list")  # noqa: TRY004 - malformed input is a ValueError here
    for request in requests:
        if not isinstance(request, dict) or not isinstance(request.get("identityId"), str) or not request["identityId"]:
            raise ValueError("interaction batch items need a non-empty identityId")
        if sum(key in request for key in ("crosshair", "blockType", "coordinates")) != 1:
            raise ValueError("interaction batch items need exactly one target")
    results = []
    for request in requests:
        identity = request["identityId"]
        try:
            try:
                if request.get("crosshair"):
                    seen = world.target(identity)
                    if seen["kind"] == "entity":
                        results.append({"entity": {"runtimeId": str(seen["entity"]["runtimeId"])}})
                        continue
                    if seen["kind"] != "block":
                        results.append({})
                        continue
                    block = seen["block"]
                    parameters = {"coordinates": [block["x"], block["y"], block["z"]],
                                  "face": BLOCK_FACE_NUMBERS[block["face"]]}
                elif "blockType" in request:
                    area = request.get("area")
                    cell = (world.reachable_block(identity, request["blockType"], 6.0) if area is None
                            else world.reachable_block(identity, request["blockType"], 6.0, area=area))
                    parameters = {"coordinates": cell}
                else:
                    parameters = {"coordinates": request["coordinates"],
                                  **({"face": request["face"]} if request.get("face") is not None else {})}
                results.append({"block": world.resolve_interaction(identity, parameters, None)})
            except ValueError:
                results.append({})
        except Exception as error:  # noqa: BLE001 - one job's failure stays with its item
            results.append({"error": error_to_wire(error)})
    return results


def resolve_mining_batch(world, requests: list[dict]) -> list[dict]:
    """Resolve one mining target per request, isolating failures per item.

    ``requests`` is a list of ``{"identityId": str, "blockType": str | None[, "area": dict]}``; a
    resolved ``area`` (BOT-027) narrows a typed loop's candidates and turns a sight loop's target outside
    it into no target.
    Item *i* of the result is ``{"target": <dict or None>}`` or ``{"error":
    error_to_wire(exc)}``, in request order. A typed request keeps the old
    waiting semantics (a ``ValueError`` means no target); any other exception
    stays with its own item so one loop cannot fail the batch. Malformed input
    raises ``ValueError`` for the whole call before any world call is made.
    """
    if not isinstance(requests, list):
        raise ValueError("mining batch must be a list")  # noqa: TRY004 - malformed input is a ValueError here
    parsed = []
    for request in requests:
        if not isinstance(request, dict):
            raise ValueError("mining batch items must be objects")  # noqa: TRY004 - see above
        identity = request.get("identityId")
        if not isinstance(identity, str) or not identity:
            raise ValueError("mining batch needs a non-empty identityId")
        block_type = request.get("blockType")
        if block_type is not None and not isinstance(block_type, str):
            raise ValueError("mining batch blockType must be a string or null")
        area = request.get("area")
        if area is not None and not isinstance(area, dict):
            raise ValueError("mining batch area must be an object or absent")
        parsed.append((identity, block_type, area))
    results = []
    for identity, block_type, area in parsed:
        try:
            if block_type is not None:
                try:
                    if area is None:
                        cell = world.reachable_block(identity, block_type, 6.0, dry=True)
                    else:
                        cell = world.reachable_block(identity, block_type, 6.0, area=area, dry=True)
                    target = {**world.resolve_mining(identity, {"coordinates": cell}, None), "turn": True}
                except ValueError:
                    target = None
            else:
                target = world.resolve_mining(identity, {"continuous": True}, None)
                if target is not None and not areas.contains(area, target["blockPosition"]):
                    target = None  # the crosshair rests outside the area: wait, as with nothing in sight
        except Exception as error:  # noqa: BLE001 - one item's failure must not end the batch
            results.append({"error": error_to_wire(error)})
        else:
            results.append({"target": target})
    return results


# -- the connection ------------------------------------------------------

_STOP = object()


class LinkConnection:
    """One established link: a reader, a writer, an ordered handler thread and
    an optional pool for request types that may run concurrently.

    ``handlers`` maps a request type to ``handler(body) -> result``. The reader
    thread only parses frames; it never runs a handler.
    """

    def __init__(
        self,
        sock: socket.socket,
        reader: FrameReader,
        handlers: dict[str, Callable[[dict], object]],
        *,
        concurrent: frozenset[str] = frozenset(),
        workers: int = 4,
        on_close: Callable[[LinkConnection, str], None] | None = None,
        first_id: int = 1,
        unique_ids: bool = False,
    ) -> None:
        self._sock = sock
        self._reader = reader
        self._handlers = handlers
        self._concurrent = concurrent
        self._on_close = on_close
        self._lock = threading.Lock()
        self._next_id = first_id
        self._pending: dict[int, Future] = {}
        self._closed = False
        self._outbound: queue.Queue = queue.Queue(MAX_QUEUED_FRAMES)
        self._ordered: queue.Queue = queue.Queue()
        self._pool = ThreadPoolExecutor(workers, thread_name_prefix="endbot-link") if concurrent else None
        # Request ids already received, when the peer must never reuse one (CLI connections).
        self._seen: set[int] | None = set() if unique_ids else None
        self.close_reason: str | None = None
        # The plugin's epoch for a plugin link (set by endbotd's handshake), so a late close names its link.
        self.epoch: str | None = None

    def start(self) -> LinkConnection:
        for target in (self._read_loop, self._write_loop, self._ordered_loop):
            threading.Thread(target=target, name=f"endbot-link-{target.__name__}", daemon=True).start()
        return self

    @property
    def closed(self) -> bool:
        return self._closed

    def send(self, kind: str, body: dict) -> Future:
        """Queue a request; the Future resolves with its result or exception."""
        future: Future = Future()
        with self._lock:
            if self._closed:
                future.set_exception(LinkError("unavailable", "link is closed"))
                return future
            request_id = self._next_id
            self._next_id += 1
            self._pending[request_id] = future
        try:
            frame = encode({"id": request_id, "type": kind, "body": body})
        except LinkError as error:
            with self._lock:
                self._pending.pop(request_id, None)
            future.set_exception(error)
            return future
        self._enqueue(frame)
        return future

    def request(self, kind: str, body: dict, timeout: float = REQUEST_SECONDS):
        future = self.send(kind, body)
        try:
            return future.result(timeout)
        except FutureTimeoutError:
            with self._lock:
                self._pending.pop(self._id_of(future), None)
            raise LinkError("timeout", f"{kind} request timed out after {timeout:g} s") from None

    def _id_of(self, future: Future) -> int | None:
        for request_id, pending in self._pending.items():
            if pending is future:
                return request_id
        return None

    def close(self, reason: str = "closed") -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.close_reason = reason
            pending = tuple(self._pending.values())
            self._pending.clear()
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
        for future in pending:
            if not future.done():
                future.set_exception(LinkError("unavailable", f"link closed: {reason}"))
        for channel in (self._outbound, self._ordered):
            try:
                channel.put_nowait(_STOP)
            except queue.Full:
                pass
        if self._pool is not None:
            self._pool.shutdown(wait=False)
        if self._on_close is not None:
            self._on_close(self, reason)

    def _enqueue(self, frame: bytes) -> None:
        try:
            self._outbound.put_nowait(frame)
        except queue.Full:
            self.close("peer stopped reading")

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                message = self._reader.read()
                if "type" in message:
                    self._accept_request(message)
                else:
                    self._accept_reply(message)
        except LinkError as error:
            self.close(str(error))
        except OSError as error:
            self.close(f"link failed: {type(error).__name__}")
        except Exception as error:  # the reader must close the link, never die silently
            LOGGER.exception("Endbot link receive loop failed unexpectedly")
            self.close(f"link receive failed: {type(error).__name__}: {error}")

    def _accept_request(self, message: dict) -> None:
        kind, body = message.get("type"), message.get("body")
        if not isinstance(kind, str) or not isinstance(body, dict):
            raise LinkError("protocol", "malformed request")
        duplicate = False
        if self._seen is not None:
            duplicate = message["id"] in self._seen
            if not duplicate and len(self._seen) >= MAX_CLI_REQUESTS:
                raise LinkError("protocol", "too many requests on one connection")
            self._seen.add(message["id"])
        if kind in self._concurrent:
            try:
                self._pool.submit(self._handle, message["id"], kind, body, duplicate)
            except RuntimeError:
                return
        else:
            # A duplicate's refusal is queued too, so replies keep the arrival order.
            self._ordered.put((message["id"], kind, body, duplicate))

    def _accept_reply(self, message: dict) -> None:
        with self._lock:
            future = self._pending.pop(message["id"], None)
        if future is None or future.done():
            return  # The request already timed out.
        if message.get("ok") is True:
            future.set_result(message.get("result"))
        else:
            future.set_exception(error_from_wire(message.get("error")))

    def _ordered_loop(self) -> None:
        while True:
            item = self._ordered.get()
            if item is _STOP:
                return
            self._handle(*item)

    def _handle(self, request_id: int, kind: str, body: dict, duplicate: bool = False) -> None:
        handler = self._handlers.get(kind)
        try:
            if duplicate:
                raise LinkError("duplicate", f"request id {request_id} was already used; it was not run again")
            if handler is None:
                raise LinkError("unsupported", f"unknown request type {kind}")
            reply = {"id": request_id, "ok": True, "result": handler(body)}
        except Exception as error:  # noqa: BLE001 - every handler failure becomes an explicit error reply
            reply = {"id": request_id, "ok": False, "error": error_to_wire(error)}
        try:
            frame = encode(reply)
        except LinkError as error:
            frame = encode({"id": request_id, "ok": False, "error": error_to_wire(error)})
        if not self._closed:
            self._enqueue(frame)

    def _write_loop(self) -> None:
        while True:
            frame = self._outbound.get()
            if frame is _STOP:
                return
            try:
                self._sock.sendall(frame)
            except OSError as error:
                self.close(f"link failed: {type(error).__name__}")
                return


def connect(
    host: str,
    port: int,
    hello: dict,
    handlers: dict[str, Callable[[dict], object]],
    *,
    concurrent: frozenset[str] = frozenset(),
    on_close: Callable[[LinkConnection, str], None] | None = None,
    timeout: float = HANDSHAKE_SECONDS,
) -> tuple[LinkConnection, dict]:
    """Dial endbotd, send ``hello`` (which carries the token) and return the
    started connection with endbotd's hello result. Refusals raise LinkError."""
    require_loopback(host)
    try:
        sock = socket.create_connection((host, port), timeout)
    except OSError as error:
        raise LinkError("unavailable", f"endbotd unavailable: {type(error).__name__}") from None
    try:
        if not _peer_is_loopback(sock):
            raise LinkError("unauthorized", "endbotd is not on loopback")
        sock.sendall(encode({"id": 0, "type": "hello", "body": hello}))
        reader = FrameReader(sock)
        reply = reader.read()
        if reply.get("id") != 0 or "type" in reply:
            raise LinkError("protocol", "endbotd did not answer hello")
        if reply.get("ok") is not True:
            raise error_from_wire(reply.get("error"))
        result = reply.get("result")
        if not isinstance(result, dict) or result.get("protocol") != PROTOCOL:
            raise LinkError("protocol_mismatch", "endbotd speaks another link protocol")
        sock.settimeout(None)
    except BaseException as error:
        sock.close()
        if isinstance(error, OSError):
            raise LinkError("unavailable", f"endbotd hello failed: {type(error).__name__}") from None
        raise
    connection = LinkConnection(sock, reader, handlers, concurrent=concurrent, on_close=on_close)
    return connection.start(), result


# -- endbotd's end -------------------------------------------------------

class Presence:
    """Who is online, as the connected plugin reported it (P4).

    Every link starts a new ``epoch`` with a snapshot. Each player's session
    revision is ``(epoch, join counter)``: the counter numbers every join this
    epoch, so a quit and rejoin, a reconnect or a permission change endbotd
    decides (``bump``) always yields a new revision. No plugin, no presence.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.epoch: str | None = None
        self._joins = 0
        self._players: dict[str, dict] = {}

    def reset(self, epoch: str | None) -> None:
        with self._lock:
            self.epoch = epoch
            self._joins = 0
            self._players = {}

    def apply(self, body: dict) -> list[dict]:
        """Apply one report; return the player records it touched."""
        kind = body.get("kind")
        if kind not in PRESENCE_KINDS:
            raise LinkError("invalid", "unknown presence kind")
        with self._lock:
            if self.epoch is None:
                raise LinkError("unavailable", "no plugin link")
            if kind == "snapshot":
                players = body.get("players")
                if not isinstance(players, list):
                    raise LinkError("invalid", "snapshot needs players")
                self._players = {}
                return [self._join(_player_record(player)) for player in players]
            if kind == "join":
                return [self._join(_player_record(body.get("player")))]
            player_id = body.get("playerId")
            if not isinstance(player_id, str):
                raise LinkError("invalid", "presence needs playerId")
            if kind == "quit":
                record = self._players.pop(player_id, None)
                return [record] if record is not None else []
            record = self._players.get(player_id)
            if record is None:
                return []
            record["locale"] = body.get("locale") if isinstance(body.get("locale"), str) else None
            return [dict(record)]

    def _join(self, record: dict) -> dict:
        self._joins += 1
        record["revision"] = (self.epoch, self._joins)
        self._players[record["playerId"]] = record
        return dict(record)

    def bump(self, player_id: str) -> None:
        with self._lock:
            record = self._players.get(player_id)
            if record is not None:
                self._join(record)

    def player(self, player_id: str) -> dict | None:
        with self._lock:
            record = self._players.get(player_id)
            return dict(record) if record is not None else None

    def session_revision(self, player_id: str):
        record = self.player(player_id)
        return None if record is None else record["revision"]

    def online(self) -> list[dict]:
        with self._lock:
            return [dict(record) for record in self._players.values()]


def _player_record(player: object) -> dict:
    if not isinstance(player, dict) or not isinstance(player.get("playerId"), str) or not player["playerId"]:
        raise LinkError("invalid", "player needs playerId")
    return {"playerId": player["playerId"],
            "name": player.get("name") if isinstance(player.get("name"), str) else None,
            "xuid": player.get("xuid") if isinstance(player.get("xuid"), str) else None,
            "locale": player.get("locale") if isinstance(player.get("locale"), str) else None}


def parse_events(body: dict) -> dict:
    """Validate one ``events`` frame from the plugin; the items keep their payload as sent."""
    revision, epoch, tick, items, dropped = (body.get(key) for key in ("revision", "epoch", "tick", "items",
                                                                        "dropped"))
    if type(revision) is not int or revision < 0:
        raise LinkError("invalid", "events need a revision")
    if not isinstance(epoch, str) or not epoch:
        raise LinkError("invalid", "events need an epoch")
    if type(tick) is not int or tick < 0:
        raise LinkError("invalid", "events need a tick")
    if type(dropped) is not int or dropped < 0:
        raise LinkError("invalid", "events need a dropped count")
    if not isinstance(items, list) or len(items) > MAX_EVENT_ITEMS:
        raise LinkError("invalid", f"events carry a list of at most {MAX_EVENT_ITEMS} items")
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
            raise LinkError("invalid", "every event item needs a kind")
    return {"revision": revision, "epoch": epoch, "tick": tick, "items": items, "dropped": dropped}


@dataclass(frozen=True, slots=True)
class Submission:
    """A command line or form reply the plugin forwarded, with the principal
    endbotd derived from presence at the point it arrived on the stream."""

    root: str
    principal: Principal
    argv: tuple[str, ...] | None = None
    operation: dict | None = None
    guard: dict | None = None


class LinkServer:
    """endbotd's listener: accepts one authenticated plugin link at a time.

    A newer authenticated link replaces the older one (a restarted BDS
    reconnects before the old socket is noticed dead). ``on_submit`` and
    ``on_presence`` run on the link's ordered thread, in stream order.
    """

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        *,
        version: str,
        config: dict,
        on_submit: Callable[[Submission], object],
        on_presence: Callable[[str, list[dict]], None] | None = None,
        on_events: Callable[[dict], None] | None = None,
        on_link: Callable[..., None] | None = None,
        grant_revision: Callable[[str], int] | None = None,
        role: Callable[[str], str] | None = None,
        log: Callable[[str, str], None] | None = None,
        expected_registry: str | None = None,
        handshake_timeout: float = HANDSHAKE_SECONDS,
        world_timeout: float = REQUEST_SECONDS,
        cli_handlers: dict[str, Callable[[dict], object]] | None = None,
    ) -> None:
        self._host = require_loopback(host)
        self._port = port
        if len(token) < MIN_TOKEN_LENGTH:
            raise ValueError("endbotd token is invalid")
        self._token = token
        self._version = version
        self._config = config
        self._on_submit = on_submit
        self._on_presence = on_presence
        self._on_events = on_events
        # Called with the new epoch and boot id after a plugin links, and with (None, its epoch) after that link goes
        # away (EVENTS.md E4 gaps, E9 server.started); a close that names an older epoch than the current link is
        # stale.
        self._on_link = on_link
        self._grant_revision = grant_revision or (lambda player_id: 0)
        # A player's role by XUID, read for each command (S5); without one every player is a scripter.
        self._role = role or (lambda xuid: None)
        self._log = log or (lambda level, message: None)
        self._registry = expected_registry or registry_hash()
        self._handshake_timeout = handshake_timeout
        self._lock = threading.Lock()
        self._listener: socket.socket | None = None
        self._link: LinkConnection | None = None
        self._cli_handlers = cli_handlers or {}
        self._cli: set[LinkConnection] = set()
        self._stopped = False
        self.presence = Presence()
        self.world = LinkWorld(self, world_timeout)

    @property
    def address(self) -> tuple[str, int]:
        return self._listener.getsockname()[:2]

    @property
    def connected(self) -> bool:
        with self._lock:
            return self._link is not None

    def start(self) -> LinkServer:
        family = socket.AF_INET6 if self._host == "::1" else socket.AF_INET
        listener = socket.socket(family, socket.SOCK_STREAM)
        listener.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", self._port))
        listener.listen(4)
        self._listener = listener
        threading.Thread(target=self._accept_loop, name="endbotd-link-accept", daemon=True).start()
        return self

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            link, self._link = self._link, None
            listener = self._listener
            cli, self._cli = self._cli, set()
        if listener is not None:
            # On Linux, close() alone leaves a thread blocked in accept() holding the socket, which keeps
            # listening: a stopped endbotd would still accept and drop connections instead of refusing them.
            try:
                listener.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass  # Windows: not connected; close() already stops listening there.
            listener.close()
        if link is not None:
            link.close("endbotd stopping")
        for connection in cli:
            connection.close("endbotd stopping")
        self.presence.reset(None)

    def drop_link(self, reason: str = "dropped") -> None:
        with self._lock:
            link = self._link
        if link is not None:
            link.close(reason)

    def _accept_loop(self) -> None:
        while True:
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            if self._stopped:
                sock.close()
                return
            if not _peer_is_loopback(sock):
                sock.close()
                continue
            threading.Thread(target=self._handshake, args=(sock,), name="endbotd-link-hello", daemon=True).start()

    def _handshake(self, sock: socket.socket) -> None:
        reader = FrameReader(sock)
        cli = False
        try:
            sock.settimeout(self._handshake_timeout)
            message = reader.read()
            body = message.get("body")
            if message.get("type") != "hello" or not isinstance(body, dict):
                raise LinkError("protocol", "the link must open with hello")
            cli = body.get("client") == "cli"
            if not token_matches(self._token, body.get("token")):
                raise LinkError("unauthorized", "invalid endbotd token")
            peer = "endbot CLI" if cli else "plugin"
            if body.get("protocol") != PROTOCOL:
                raise LinkError("protocol_mismatch", f"{peer} speaks link protocol {body.get('protocol')!r}, "
                                                     f"endbotd speaks {PROTOCOL}")
            if cli:
                if not self._cli_handlers:
                    raise LinkError("unsupported", "this endbotd takes no CLI connections")
                sock.settimeout(CLI_IDLE_SECONDS)
                self._accept_cli(sock, reader)
                return
            if body.get("registryHash") != self._registry:
                raise LinkError("registry_mismatch", "plugin and endbotd carry different operation registries")
            epoch = body.get("epoch")
            if not isinstance(epoch, str) or not epoch:
                raise LinkError("invalid", "hello needs an epoch")
            boot = body.get("boot")
            if not isinstance(boot, str) or not boot:
                raise LinkError("invalid", "hello needs a boot")
            sock.settimeout(None)
        except (LinkError, OSError) as error:
            if isinstance(error, LinkError) and error.code != "unavailable":
                self._log("warning", f"{'endbot CLI connection' if cli else 'Endbot plugin link'} refused: {error}")
                try:
                    sock.sendall(encode({"id": 0, "ok": False, "error": error_to_wire(error)}))
                except OSError:
                    pass
            sock.close()
            return
        handlers: dict[str, Callable[[dict], object]] = {}
        connection = LinkConnection(sock, reader, handlers, on_close=self._closed)
        connection.epoch = epoch
        handlers.update({
            "presence": lambda body, connection=connection: self._presence(connection, body),
            "submit": lambda body, connection=connection: self._submit(connection, body),
            "events": self._events,
        })
        with self._lock:
            if self._stopped:
                sock.close()
                return
            previous, self._link = self._link, connection
            self.presence.reset(epoch)
            connection._enqueue(encode({"id": 0, "ok": True, "result": {
                "protocol": PROTOCOL, "endbotdVersion": self._version, "config": self._config}}))
            connection.start()
        if previous is not None:
            previous.close("replaced by a newer plugin link")
        self._log("info", f"Endbot plugin {body.get('pluginVersion')} linked")
        if self._on_link is not None:
            self._on_link(epoch, boot=boot if body.get("firstLink") is True else None)

    def _accept_cli(self, sock: socket.socket, reader: FrameReader) -> None:
        """Run one CLI connection beside the plugin link; it never replaces the link."""
        connection = LinkConnection(sock, reader, self._cli_handlers, on_close=self._cli_closed, unique_ids=True)
        with self._lock:
            if self._stopped:
                raise LinkError("unavailable", "endbotd is stopping")
            if len(self._cli) >= MAX_CLI_CONNECTIONS:
                raise LinkError("busy", "too many endbot CLI connections; retry shortly")
            self._cli.add(connection)
            connection._enqueue(encode({"id": 0, "ok": True, "result": {
                "protocol": PROTOCOL, "endbotdVersion": self._version}}))
            connection.start()

    def _cli_closed(self, connection: LinkConnection, reason: str) -> None:
        with self._lock:
            self._cli.discard(connection)

    def _closed(self, connection: LinkConnection, reason: str) -> None:
        with self._lock:
            if self._link is not connection:
                return
            self._link = None
            self.presence.reset(None)
        self._log("warning", f"Endbot plugin link closed: {reason}")
        if self._on_link is not None:
            self._on_link(None, connection.epoch)

    def _presence(self, connection: LinkConnection, body: dict) -> dict:
        with self._lock:
            if self._link is not connection:
                raise LinkError("unavailable", "the plugin link was replaced")
            records = self.presence.apply(body)
            epoch = connection.epoch
        if self._on_presence is not None:
            self._on_presence(body["kind"], records)
        return {"epoch": epoch}

    def _events(self, body: dict) -> dict:
        events = parse_events(body)
        if events["epoch"] != self.presence.epoch:
            raise LinkError("invalid", "events from another epoch")
        if self._on_events is not None:
            self._on_events(events)
        return {}

    def _submit(self, connection: LinkConnection, body: dict):
        wire = body.get("sender")
        player_id = wire.get("playerId") if isinstance(wire, dict) else None
        with self._lock:
            if self._link is not connection:
                raise LinkError("unavailable", "the plugin link was replaced")
            if isinstance(player_id, str) and player_id:
                record = self.presence.player(player_id) or {}
            else:
                record = {}
        root = body.get("root")
        if root not in ROOTS:
            raise LinkError("invalid", "unknown command root")
        argv, operation, guard = body.get("argv"), body.get("operation"), body.get("guard")
        if (argv is None) == (operation is None):
            raise LinkError("invalid", "submit needs argv or operation")
        if argv is not None and (not isinstance(argv, list) or not all(isinstance(item, str) for item in argv)):
            raise LinkError("invalid", "argv must be a list of strings")
        if operation is not None and not isinstance(operation, dict):
            raise LinkError("invalid", "operation must be an object")
        if guard is not None and not isinstance(guard, dict):
            raise LinkError("invalid", "guard must be an object")
        return self._on_submit(Submission(root, self._sender(wire, record),
                                          None if argv is None else tuple(argv), operation, guard))

    def _sender(self, wire: object, record: dict | None = None) -> Principal:
        """Only the plugin's word on who typed it; revisions, names and XUIDs come from endbotd's own state."""
        if not isinstance(wire, dict) or wire.get("kind") not in {"player", "console"}:
            raise LinkError("invalid", "sender must be a player or the console")
        language = wire.get("language") if isinstance(wire.get("language"), str) else "en"
        origin = wire.get("origin") if isinstance(wire.get("origin"), dict) else None
        if wire["kind"] == "console":
            return Principal("console", origin=origin)
        player_id = wire.get("playerId")
        if not isinstance(player_id, str) or not player_id:
            raise LinkError("invalid", "a player sender needs playerId")
        if record is None:
            record = self.presence.player(player_id) or {}
        xuid = record.get("xuid")
        return Principal(
            "player", name=record.get("name"), xuid=xuid,
            grant_revision=self._grant_revision(player_id), language=language, origin=origin,
            player_id=player_id, authorization_revision=record.get("revision"),
            role=self._role(xuid) if xuid else None,
        )

    def request(self, kind: str, body: dict, timeout: float):
        with self._lock:
            link = self._link
        if link is None:
            raise LinkError("unavailable", "the Endbot plugin is not connected")
        return link.request(kind, body, timeout)

    def deliver(self, to: str, lines: list[str], view: dict | None = None, timeout: float = REQUEST_SECONDS) -> bool:
        """Chat lines (and an optional form view) to a player id or ``console``."""
        body = {"to": to, "lines": list(lines)}
        if view is not None:
            body["view"] = view
        return bool(self.request("deliver", body, timeout).get("delivered"))

    def send_interest(self, interest: dict) -> bool:
        """Replace the plugin's interest set; False when no plugin is linked (the next hello resends it)."""
        with self._lock:
            link = self._link
        if link is None:
            return False

        def failed(future) -> None:
            error = future.exception()
            if error is not None and getattr(error, "code", None) != "unavailable":
                self._log("warning", f"the Endbot plugin refused the event interest set: {error}")

        link.send("interest", interest).add_done_callback(failed)
        return True

    def permission(self, player_id: str, allowed: bool, timeout: float = REQUEST_SECONDS) -> bool:
        """Set one player's control attachment; False when the player is not online."""
        return bool(self.request("permission", {"playerId": player_id, "allowed": bool(allowed)},
                                 timeout).get("applied"))


class LinkWorld:
    """The ServerThreadWorld methods, answered by the plugin over the link."""

    def __init__(self, server: LinkServer, timeout: float) -> None:
        self._server = server
        self._timeout = timeout

    def __getattr__(self, method: str):
        if method not in WORLD_METHODS:
            raise AttributeError(method)

        def call(*args, **kwargs):
            body = {"method": method, "args": encode_value(list(args)), "kwargs": encode_value(kwargs)}
            return self._server.request("world", body, self._timeout)

        return call
