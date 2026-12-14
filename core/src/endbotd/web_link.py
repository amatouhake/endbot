"""endbotd's one outbound link to the Durable Object (docs/WEB.md P1, P2; docs/WEB_PROTOCOL.md).

endbotd proves itself with its Ed25519 key and then serves multiplexed requests.
Everything arriving on the link is untrusted: the Worker is a relay. Each request is
decided by ``WebService`` from endbotd's own state, and a session is checked again
for every WebSocket message.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_private_key
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import connect as websocket_connect

WEB_PROTOCOL = json.loads((Path(__file__).parent / "web_protocol.schema.json").read_text(encoding="utf-8"))["version"]
MAX_FRAME_BYTES = 1024 * 1024
CHALLENGE_SECONDS = 10.0
# The Durable Object retires a link silent for 90 s (docs/WEB_PROTOCOL.md), and its runtime answers this alone.
KEEP_ALIVE_SECONDS = 30.0
KEEP_ALIVE = "link-ping"
KEEP_ALIVE_ANSWER = "link-pong"
# The same 90 s from this side: a link that hears nothing back, not even the pong, is gone (a lost route sends
# no close).
SILENT_SECONDS = 90.0
RETRY_INITIAL = 1.0
# Short enough that a PC whose network comes back is on the web again within about half a minute (step 10).
RETRY_MAX = 30.0
# Cloudflare took about 2 minutes on rc.2 and over 3 on rc.3 (step 10) to hand a rotated key to the Durable Object;
# until then a good proof is refused. The window leaves room for that spread, and the retry stays under the Durable
# Object's 10 link openings a minute per address, or it answers 429.
KEY_SETTLING_SECONDS = 600.0
KEY_SETTLING_RETRY = 10.0
PROOF_REFUSED = 4003
TOO_MANY = 429
MAX_SESSION_CONNECTIONS = 4
MAX_SESSION_REQUESTS_PER_SECOND = 20
MAX_REQUEST_WORKERS = 8
MAX_WS_OPERATIONS_IN_FLIGHT = 2
# The relay is not trusted (P1): an HTTP open that never sends its request is dropped after this long, and no more
# than this many wait at once.
HTTP_OPEN_SECONDS = 30.0
MAX_HTTP_CONNECTIONS = 256
MAX_RATE_WINDOWS = 1024
MAX_CONN_CHARS = 64
PROOF_PREFIX = "endbot-link-v1"


class LinkKeyError(ValueError):
    """The link key is missing or invalid; the web stays offline until `endbot web deploy` runs."""


def load_link_key(path: Path) -> Ed25519PrivateKey:
    path = Path(path)
    if path.is_symlink():
        raise LinkKeyError(f"{path} must not be a symlink")
    if path.exists() and not path.is_file():
        raise LinkKeyError(f"{path} must be a regular file")
    # Whoever can read this key can prove to the Durable Object as this server (P1).
    if os.name != "nt" and path.exists() and path.stat().st_mode & 0o077:
        raise LinkKeyError(f"{path} must be readable only by its owner; run chmod 600")
    try:
        key = load_pem_private_key(path.read_bytes(), password=None)
    except FileNotFoundError:
        raise LinkKeyError(f"{path} is missing; run `endbot web deploy`") from None
    except (OSError, ValueError, TypeError) as error:
        raise LinkKeyError(f"{path} cannot be read: {type(error).__name__}") from None
    if not isinstance(key, Ed25519PrivateKey):
        raise LinkKeyError(f"{path} must be an Ed25519 private key")
    return key


def public_key_bytes(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def key_id(key: Ed25519PrivateKey) -> str:
    """A short name for the public key; rotation changes it."""
    return hashlib.sha256(public_key_bytes(key)).hexdigest()[:16]


def proof_message(origin: str, nonce: str) -> bytes:
    return f"{PROOF_PREFIX}\n{origin}\n{nonce}".encode()


def _sign(key: Ed25519PrivateKey, origin: str, nonce: str) -> str:
    return base64.urlsafe_b64encode(key.sign(proof_message(origin, nonce))).rstrip(b"=").decode("ascii")


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "replace")).hexdigest()


@dataclass
class _Connection:
    conn: str
    kind: str
    path: str
    origin: str | None
    session: str | None
    site_cookie: str | None
    ip_bucket: str | None = None
    opened: float = 0.0
    hash: str | None = None
    answered: bool = False
    # Which link this connection came from: a conn id means something only for the life of its link.
    generation: int = 0
    operations: set[Future] = field(default_factory=set)


@dataclass
class _RateWindow:
    second: int = 0
    count: int = 0
    connections: set = field(default_factory=set)


class LinkProtocolMismatch(Exception):
    pass


class ProofRefused(OSError):
    """The Worker closed the link over the proof: a wrong key, or a rotated one not yet in place."""


class WebLink:
    """One background thread holding the link, reconnecting with a capped backoff."""

    def __init__(self, web, origin: str, key: Ed25519PrivateKey, version: str, *,
                 ws_handler: Callable[[str, str, object, Callable[[object], None]], object | None] | None = None,
                 on_connection_closed: Callable[[str], None] | None = None,
                 cache: Callable[[], dict] | None = None,
                 log: Callable[[str, str], None] | None = None,
                 connect: Callable | None = None, clock: Callable[[], float] = time.monotonic,
                 retry: tuple[float, float] = (RETRY_INITIAL, RETRY_MAX),
                 keep_alive: float = KEEP_ALIVE_SECONDS, silent: float = SILENT_SECONDS,
                 settling: tuple[float, float] = (KEY_SETTLING_SECONDS, KEY_SETTLING_RETRY)) -> None:
        self._web = web
        self.origin = origin
        self._key = key
        self.key_id = key_id(key)
        self._version = version
        self._ws_handler = ws_handler or (lambda token, conn, message, push: {"type": "result", "code": "unsupported"})
        self._on_connection_closed = on_connection_closed or (lambda conn: None)
        self._cache = cache or (lambda: {"displayName": "", "bds": "down"})
        self._log = log or (lambda level, message: None)
        self._connect = connect or websocket_connect
        self._clock = clock
        self._retry = retry
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._socket = None
        self._keep_alive = keep_alive
        self._silent = silent
        self._settling = settling
        self._started = 0.0
        self._send_lock = threading.Lock()
        self._lock = threading.RLock()
        self._connections: dict[str, _Connection] = {}
        self._rates: dict[str, _RateWindow] = {}
        self._generation = 0
        self._proved = False
        self._http_workers: ThreadPoolExecutor | None = None
        self._ws_workers: ThreadPoolExecutor | None = None
        self.connected = threading.Event()
        # For `endbot doctor` (step 4): why the link is down.
        self.problem: str | None = None

    # -- lifecycle ---------------------------------------------------------------

    def start(self) -> WebLink:
        self._http_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS, thread_name_prefix="endbotd-web-http")
        self._ws_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS, thread_name_prefix="endbotd-web-ws")
        self._thread = threading.Thread(target=self._run, name="endbotd-web-link", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        socket = self._socket
        if socket is not None:
            try:
                socket.close()
            except (OSError, WebSocketException):
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._http_workers is not None:
            self._http_workers.shutdown(wait=False, cancel_futures=True)
        if self._ws_workers is not None:
            self._ws_workers.shutdown(wait=False, cancel_futures=True)

    @property
    def _url(self) -> str:
        return self.origin.replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/link"

    def _run(self) -> None:
        delay = self._retry[0]
        self._started = time.monotonic()
        while not self._stop.is_set():
            self._proved = False
            refused = False
            try:
                self._serve_once()
            except LinkProtocolMismatch as error:
                self._down(str(error), "error")
            except ProofRefused as error:
                refused = True
                self._down(f"web link failed: {type(error).__name__}: {error}", "warning")
            except (OSError, ValueError, TimeoutError, WebSocketException) as error:
                # Turned away for trying too often while the key settles: still the key's wait, so no backing off.
                refused = isinstance(error, InvalidStatus) and getattr(error.response, "status_code", None) == TOO_MANY
                self._down(f"web link failed: {type(error).__name__}: {error}", "warning")
            except Exception as error:  # noqa: BLE001 - this thread must outlive anything the relay sends
                self._down(f"web link failed unexpectedly: {type(error).__name__}: {error}", "error")
            self.connected.clear()
            # A link that came up was healthy, whatever ended it: the next try starts from the shortest delay.
            if self._proved:
                delay = self._retry[0]
            # Just after a deploy or rotation the key may still be on its way to the Durable Object: keep trying often.
            if refused and time.monotonic() - self._started < self._settling[0]:
                delay = min(delay, self._settling[1])
            if self._stop.wait(delay):
                return
            delay = min(delay * 2, self._retry[1])

    def _down(self, problem: str, level: str) -> None:
        if problem != self.problem:
            self._log(level, problem)
        self.problem = problem

    def _serve_once(self) -> None:
        with self._connect(self._url, max_size=MAX_FRAME_BYTES, open_timeout=10, close_timeout=2,
                           user_agent_header="Endbot") as socket:
            with self._lock:
                self._socket = socket
                self._generation += 1
            try:
                self._prove(socket)
                self._proved = True
                self.connected.set()
                self.problem = None
                self._log("info", f"Web link up to {self.origin}")
                self.publish_cache()
                # On a clock: a page in use keeps frames coming in, and that must not silence the link.
                next_ping = time.monotonic() + self._keep_alive
                heard = time.monotonic()
                while not self._stop.is_set():
                    if time.monotonic() - heard >= self._silent:
                        raise OSError(f"no answer from the Worker for {self._silent:g} s")
                    if time.monotonic() >= next_ping:
                        self._send_text(KEEP_ALIVE)
                        next_ping = time.monotonic() + self._keep_alive
                    try:
                        raw = socket.recv(timeout=max(0.0, min(next_ping, heard + self._silent) - time.monotonic()))
                    except TimeoutError:
                        continue
                    heard = time.monotonic()
                    if raw == KEEP_ALIVE_ANSWER:
                        continue
                    try:
                        self._frame(raw)
                    except Exception as error:  # noqa: BLE001 - one bad frame must not end the link
                        self._log("warning", f"Web link: a frame was ignored: {type(error).__name__}: {error}")
            except ConnectionClosed as error:
                code = error.rcvd.code if error.rcvd else None
                kind = ProofRefused if code == PROOF_REFUSED and not self._proved else OSError
                raise kind(f"the Worker closed the link ({code if code is not None else 'no code'})") from None
            finally:
                self._socket = None
                self.connected.clear()
                with self._lock:
                    entries = list(self._connections.values())
                    for entry in entries:
                        self._cancel_operations(entry)
                    conns = [entry.conn for entry in entries if entry.kind == "ws"]
                    self._connections.clear()
                    self._rates.clear()
                for conn in conns:
                    self._on_connection_closed(conn)

    def _prove(self, socket) -> None:
        challenge = json.loads(socket.recv(timeout=CHALLENGE_SECONDS))
        if not isinstance(challenge, dict) or challenge.get("t") != "challenge":
            raise ValueError("the Worker did not send a challenge")
        protocol = challenge.get("protocol")
        if protocol != WEB_PROTOCOL:
            raise LinkProtocolMismatch(
                f'Worker speaks web protocol {protocol}, endbotd expects {WEB_PROTOCOL}: run "endbot web deploy"')
        # Signing only for our own origin makes a proof useless anywhere else.
        if challenge.get("origin") != self.origin or not isinstance(challenge.get("nonce"), str):
            raise ValueError(f"the challenge names origin {challenge.get('origin')!r}, not {self.origin}")
        socket.send(json.dumps({"t": "prove", "protocol": WEB_PROTOCOL, "endbotdVersion": self._version,
                                "keyId": self.key_id, "sig": _sign(self._key, self.origin, challenge["nonce"])}))
        answer = json.loads(socket.recv(timeout=CHALLENGE_SECONDS))
        if not isinstance(answer, dict) or answer.get("t") != "ready":
            raise ValueError("the Worker did not accept the proof")

    # -- frames ------------------------------------------------------------------

    def _frame(self, raw: str | bytes) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            self._log("warning", "Web link: a frame that is not JSON was ignored")
            return
        kind = frame.get("t") if isinstance(frame, dict) else None
        if kind == "open":
            self._open(frame)
        elif kind == "msg":
            self._message(frame)
        elif kind == "close":
            self._forget(frame.get("conn"))

    @staticmethod
    def _text(frame: dict, field_name: str) -> str | None:
        value = frame.get(field_name)
        return value if isinstance(value, str) and value else None

    def _open(self, frame: dict) -> None:
        conn, kind, path = frame.get("conn"), frame.get("kind"), frame.get("path")
        if (not isinstance(conn, str) or not conn or len(conn) > MAX_CONN_CHARS
                or kind not in ("http", "ws") or not isinstance(path, str)):
            return
        with self._lock:
            duplicate = self._retire_locked(conn)
        if duplicate is not None:
            self.send_close(conn, "duplicate_connection")
            if duplicate.kind == "ws":
                self._on_connection_closed(duplicate.conn)
            self._log("warning", "Web link: a duplicate connection id was opened; both connections were closed")
            return
        session = self._text(frame, "session")
        connection = _Connection(conn, kind, path, self._text(frame, "origin"), session,
                                 self._text(frame, "siteCookie"), self._text(frame, "ipBucket"),
                                 opened=self._clock(), generation=self._generation)
        if kind == "http":
            with self._lock:
                stale = self._clock() - HTTP_OPEN_SECONDS
                self._connections = {key: entry for key, entry in self._connections.items()
                                     if entry.kind != "http" or entry.answered or entry.opened > stale}
                waiting = sum(1 for entry in self._connections.values() if entry.kind == "http")
            if waiting >= MAX_HTTP_CONNECTIONS:
                self.send_close(conn, "busy")
                return
        if kind == "ws":
            # Authenticated when it opens and again per message (P5).
            if self._web.auth is None or self._web.auth.principal(session, active=False) is None:
                self.send_close(conn, "signed_out")
                return
            connection.hash = _session_hash(session)
            with self._lock:
                window = self._rates.setdefault(connection.hash, _RateWindow())
                if len(window.connections) >= MAX_SESSION_CONNECTIONS:
                    refused = True
                else:
                    refused = False
                    window.connections.add(conn)
            if refused:
                self.send_close(conn, "too_many_connections")
                return
        with self._lock:
            self._connections[conn] = connection

    def _message(self, frame: dict) -> None:
        conn, identifier, body = frame.get("conn"), frame.get("id"), frame.get("body")
        with self._lock:
            connection = self._connections.get(conn) if isinstance(conn, str) else None
        if connection is None or type(identifier) is not int:
            return
        if connection.kind == "http":
            if connection.answered:
                return
            connection.answered = True
            # P7's limit is per session, whichever way its requests arrive.
            if connection.session and not self._within_rate(_session_hash(connection.session)):
                self.send(conn, identifier, {"status": 429, "body": {"code": "rate_limited"}})
                self.send_close(conn, "done")
                self._forget(conn)
                return
            with self._lock:
                if self._connections.get(connection.conn) is connection:
                    self._submit(self._http_workers, self._http, connection, identifier, body)
            return
        request_id = body.get("id") if isinstance(body, dict) else None
        if not self._within_rate(connection.hash):
            self.send(conn, identifier, {"id": request_id, "type": "result", "code": "rate_limited"})
            return
        with self._lock:
            active = (connection.generation == self._generation
                      and self._connections.get(connection.conn) is connection)
            busy = active and len(connection.operations) >= MAX_WS_OPERATIONS_IN_FLIGHT
            if active and not busy:
                self._submit(self._ws_workers, self._ws, connection, identifier, body)
        if busy:
            self.send(conn, identifier, {"id": request_id, "type": "result", "code": "busy"})

    def _submit(self, executor: ThreadPoolExecutor, operation: Callable[[_Connection, int, object], None],
                connection: _Connection, identifier: int, body: object) -> None:
        future = executor.submit(operation, connection, identifier, body)
        connection.operations.add(future)
        future.add_done_callback(lambda done: self._operation_done(connection, done))

    def _operation_done(self, connection: _Connection, future: Future) -> None:
        with self._lock:
            connection.operations.discard(future)

    @staticmethod
    def _cancel_operations(connection: _Connection) -> None:
        for future in tuple(connection.operations):
            future.cancel()

    def _current(self, connection: _Connection) -> bool:
        with self._lock:
            return (connection.generation == self._generation
                    and self._connections.get(connection.conn) is connection)

    def _within_rate(self, session_hash: str) -> bool:
        with self._lock:
            if len(self._rates) > MAX_RATE_WINDOWS:
                # Only windows no connection holds: a count that resets costs at most one extra second's allowance.
                self._rates = {key: entry for key, entry in self._rates.items() if entry.connections}
            window = self._rates.setdefault(session_hash, _RateWindow())
            second = int(self._clock())
            if window.second != second:
                window.second, window.count = second, 0
            window.count += 1
            return window.count <= MAX_SESSION_REQUESTS_PER_SECOND

    def _http(self, connection: _Connection, identifier: int, body: object) -> None:
        if not self._current(connection):
            return
        try:
            result = self._web.http(connection.path, body, connection.session, request_origin=connection.origin,
                                    site_cookie=connection.site_cookie, ip_bucket=connection.ip_bucket)
        except Exception as error:  # noqa: BLE001 - one request must not end the link
            self._log("error", f"Web request {connection.path} failed: {type(error).__name__}: {error}")
            result = {"status": 500, "body": {"code": "unavailable"}}
        # This answer may carry a session token: it goes only to the link its request came from.
        if connection.generation == self._generation:
            self.send(connection.conn, identifier, result)
            self.send_close(connection.conn, "done")
            self._forget(connection.conn)

    def _ws(self, connection: _Connection, identifier: int, body: object) -> None:
        def push(message: object) -> None:
            if connection.generation == self._generation:
                self.send(connection.conn, 0, message)

        if not self._current(connection):
            return
        request_id = body.get("id") if isinstance(body, dict) else None
        if self._web.auth is None or self._web.auth.principal(connection.session, active=False) is None:
            self.send(connection.conn, identifier, {"id": request_id, "type": "result", "code": "signed_out"})
            self.send_close(connection.conn, "signed_out")
            self._forget(connection.conn)
            return
        if isinstance(body, dict) and body.get("v") != WEB_PROTOCOL:
            self.send(connection.conn, identifier, {"type": "reload"})
            return
        try:
            result = self._ws_handler(connection.session, connection.conn, body, push)
        except Exception as error:  # noqa: BLE001 - one request must not end the link
            self._log("error", f"Web message failed: {type(error).__name__}: {error}")
            result = {"type": "result", "code": "unavailable"}
        if result is not None and connection.generation == self._generation:
            answer = {"id": request_id, **result}
            # An answer over the frame limit would be dropped, and the page would wait for nothing.
            if len(json.dumps(answer, separators=(",", ":")).encode("utf-8")) > MAX_FRAME_BYTES - 256:
                answer = {"id": request_id, "type": "result", "code": "too_large"}
            self.send(connection.conn, identifier, answer)

    def _retire_locked(self, conn: str) -> _Connection | None:
        connection = self._connections.pop(conn, None)
        if connection is not None:
            self._cancel_operations(connection)
        if connection is not None and connection.hash is not None:
            window = self._rates.get(connection.hash)
            if window is not None:
                # The window stays: closing and reopening must not reset the request count.
                window.connections.discard(conn)
        return connection

    def _forget(self, conn: object) -> None:
        with self._lock:
            connection = self._retire_locked(conn) if isinstance(conn, str) else None
        if connection is not None and connection.kind == "ws":
            self._on_connection_closed(connection.conn)

    # -- toward the relay --------------------------------------------------------

    def _send_frame(self, frame: dict) -> None:
        socket = self._socket
        if socket is None:
            return
        data = json.dumps(frame, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_FRAME_BYTES:
            self._log("warning", "Web link: an outgoing frame over 1 MiB was dropped")
            return
        self._send_text(data)

    def _send_text(self, data: str) -> None:
        socket = self._socket
        if socket is None:
            return
        try:
            with self._send_lock:
                socket.send(data)
        except (OSError, WebSocketException) as error:
            self._log("warning", f"Web link send failed: {type(error).__name__}")

    def send(self, conn: str, identifier: int, body: object) -> None:
        self._send_frame({"t": "msg", "conn": conn, "id": identifier, "body": body})

    def send_close(self, conn: str, reason: str) -> None:
        self._send_frame({"t": "close", "conn": conn, "reason": reason})

    def publish_cache(self) -> None:
        self._send_frame({"t": "cache", **self._cache()})

    def sessions_removed(self, hashes: list[str]) -> None:
        """Close the connections of ended sessions (P6). The per-request check is what enforces it."""
        removed = set(hashes)
        with self._lock:
            conns = [connection.conn for connection in self._connections.values() if connection.hash in removed]
        for conn in conns:
            self.send_close(conn, "signed_out")
            self._forget(conn)
