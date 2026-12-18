"""Transport-neutral browser connection bookkeeping and protocol enforcement.

The Cloudflare link and the local web server use different sockets, but the rules
for a browser connection are the same: sessions are checked at open and per
message, rates and connection counts are per session, and work that can block
runs on bounded worker threads.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

WEB_PROTOCOL = json.loads((Path(__file__).parent / "web_protocol.schema.json").read_text(encoding="utf-8"))["version"]
MAX_FRAME_BYTES = 1024 * 1024
MAX_SESSION_CONNECTIONS = 4
MAX_SESSION_REQUESTS_PER_SECOND = 20
MAX_REQUEST_WORKERS = 8
MAX_WS_OPERATIONS_IN_FLIGHT = 2
# An HTTP open that never sends its request is dropped after this long, and no more
# than this many wait at once.
HTTP_OPEN_SECONDS = 30.0
MAX_HTTP_CONNECTIONS = 256
MAX_RATE_WINDOWS = 1024
MAX_CONN_CHARS = 64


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
    # Which transport generation this connection came from: a conn id means something only for that life.
    generation: int = 0
    operations: set[Future] = field(default_factory=set)


@dataclass
class _RateWindow:
    second: int = 0
    count: int = 0
    connections: set = field(default_factory=set)


class BrowserConnections:
    """The browser connection rules, with transport supplied as two small callbacks."""

    def __init__(self, web, *, ws_handler: Callable[[str, str, object, Callable[[object], None]], object | None],
                 on_connection_closed: Callable[[str], None],
                 send_message: Callable[[str, int, object], None],
                 close_connection: Callable[[str, str], None],
                 http_workers: ThreadPoolExecutor, ws_workers: ThreadPoolExecutor,
                 clock: Callable[[], float] = time.monotonic,
                 log: Callable[[str, str], None] | None = None,
                 transport: str = "Web link") -> None:
        self._web = web
        self._ws_handler = ws_handler
        self._on_connection_closed = on_connection_closed
        self._send_message = send_message
        self._close_connection = close_connection
        self._http_workers = http_workers
        self._ws_workers = ws_workers
        self._clock = clock
        self._log = log or (lambda level, message: None)
        self._transport = transport
        self._lock = threading.RLock()
        self._connections: dict[str, _Connection] = {}
        self._rates: dict[str, _RateWindow] = {}
        self.generation = 0

    @staticmethod
    def _text(value: object) -> str | None:
        return value if isinstance(value, str) and value else None

    def advance_generation(self) -> None:
        with self._lock:
            self.generation += 1

    def open(self, conn: object, kind: object, path: object, origin: object = None, session: object = None,
             site_cookie: object = None, ip_bucket: object = None) -> str | None:
        """Open a connection; return why it was refused, or None when it is live."""
        if (not isinstance(conn, str) or not conn or len(conn) > MAX_CONN_CHARS
                or kind not in ("http", "ws") or not isinstance(path, str)):
            return "invalid_request"
        with self._lock:
            duplicate = self._retire_locked(conn)
        if duplicate is not None:
            self._close_connection(conn, "duplicate_connection")
            if duplicate.kind == "ws":
                self._on_connection_closed(duplicate.conn)
            self._log("warning", f"{self._transport}: a duplicate connection id was opened; "
                                   "both connections were closed")
            return "duplicate_connection"
        token = self._text(session)
        connection = _Connection(conn, kind, path, self._text(origin), token, self._text(site_cookie),
                                 self._text(ip_bucket), opened=self._clock(), generation=self.generation)
        if kind == "http":
            with self._lock:
                stale = self._clock() - HTTP_OPEN_SECONDS
                self._connections = {key: entry for key, entry in self._connections.items()
                                     if entry.kind != "http" or entry.answered or entry.opened > stale}
                waiting = sum(1 for entry in self._connections.values() if entry.kind == "http")
            if waiting >= MAX_HTTP_CONNECTIONS:
                self._close_connection(conn, "busy")
                return "busy"
        if kind == "ws":
            # Authenticated when it opens and again per message (P5).
            if self._web.auth is None or self._web.auth.principal(token, active=False) is None:
                self._close_connection(conn, "signed_out")
                return "signed_out"
            connection.hash = _session_hash(token)
            with self._lock:
                window = self._rates.setdefault(connection.hash, _RateWindow())
                if len(window.connections) >= MAX_SESSION_CONNECTIONS:
                    refused = True
                else:
                    refused = False
                    window.connections.add(conn)
            if refused:
                self._close_connection(conn, "too_many_connections")
                return "too_many_connections"
        with self._lock:
            self._connections[conn] = connection
        return None

    def message(self, conn: object, identifier: object, body: object) -> None:
        with self._lock:
            connection = self._connections.get(conn) if isinstance(conn, str) else None
        if connection is None or type(identifier) is not int:
            return
        if connection.kind == "http":
            if connection.answered:
                return
            connection.answered = True
            # P7's limit is per session, whichever way its requests arrive.
            if connection.session and not self.within_rate(_session_hash(connection.session)):
                self._send_message(conn, identifier, {"status": 429, "body": {"code": "rate_limited"}})
                self._close_connection(conn, "done")
                self.forget(conn)
                return
            with self._lock:
                if self._connections.get(connection.conn) is connection:
                    self._submit(self._http_workers, self._http, connection, identifier, body)
            return
        request_id = body.get("id") if isinstance(body, dict) else None
        if not self.within_rate(connection.hash):
            self._send_message(conn, identifier, {"id": request_id, "type": "result", "code": "rate_limited"})
            return
        with self._lock:
            active = (connection.generation == self.generation
                      and self._connections.get(connection.conn) is connection)
            busy = active and len(connection.operations) >= MAX_WS_OPERATIONS_IN_FLIGHT
            if active and not busy:
                self._submit(self._ws_workers, self._ws, connection, identifier, body)
        if busy:
            self._send_message(conn, identifier, {"id": request_id, "type": "result", "code": "busy"})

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
            return (connection.generation == self.generation
                    and self._connections.get(connection.conn) is connection)

    def within_rate(self, session_hash: str) -> bool:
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
        except Exception as error:  # noqa: BLE001 - one request must not end its transport
            self._log("error", f"Web request {connection.path} failed: {type(error).__name__}: {error}")
            result = {"status": 500, "body": {"code": "unavailable"}}
        # This answer may carry a session token: it goes only to the transport its request came from.
        if connection.generation == self.generation:
            self._send_message(connection.conn, identifier, result)
            self._close_connection(connection.conn, "done")
            self.forget(connection.conn)

    def _ws(self, connection: _Connection, identifier: int, body: object) -> None:
        def push(message: object) -> None:
            if connection.generation == self.generation:
                self._send_message(connection.conn, 0, message)

        if not self._current(connection):
            return
        request_id = body.get("id") if isinstance(body, dict) else None
        if self._web.auth is None or self._web.auth.principal(connection.session, active=False) is None:
            self._send_message(connection.conn, identifier, {"id": request_id, "type": "result", "code": "signed_out"})
            self._close_connection(connection.conn, "signed_out")
            self.forget(connection.conn)
            return
        if isinstance(body, dict) and body.get("v") != WEB_PROTOCOL:
            self._send_message(connection.conn, identifier, {"type": "reload"})
            return
        try:
            result = self._ws_handler(connection.session, connection.conn, body, push)
        except Exception as error:  # noqa: BLE001 - one request must not end its transport
            self._log("error", f"Web message failed: {type(error).__name__}: {error}")
            result = {"type": "result", "code": "unavailable"}
        if result is not None and connection.generation == self.generation:
            answer = {"id": request_id, **result}
            # An answer over the frame limit would be dropped, and the page would wait for nothing.
            if len(json.dumps(answer, separators=(",", ":")).encode("utf-8")) > MAX_FRAME_BYTES - 256:
                answer = {"id": request_id, "type": "result", "code": "too_large"}
            self._send_message(connection.conn, identifier, answer)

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

    def forget(self, conn: object) -> None:
        with self._lock:
            connection = self._retire_locked(conn) if isinstance(conn, str) else None
        if connection is not None and connection.kind == "ws":
            self._on_connection_closed(connection.conn)

    def clear(self) -> None:
        """End every connection because its transport ended."""
        with self._lock:
            entries = list(self._connections.values())
            for entry in entries:
                self._cancel_operations(entry)
            conns = [entry.conn for entry in entries if entry.kind == "ws"]
            self._connections.clear()
            self._rates.clear()
        for conn in conns:
            self._on_connection_closed(conn)

    def sessions_removed(self, hashes: list[str]) -> None:
        """Close the connections of ended sessions (P6). The per-request check is what enforces it."""
        removed = set(hashes)
        with self._lock:
            conns = [connection.conn for connection in self._connections.values() if connection.hash in removed]
        for conn in conns:
            self._close_connection(conn, "signed_out")
            self.forget(conn)

