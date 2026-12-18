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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_pem_private_key
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import connect as websocket_connect

from endbotd import web_connections as _web_connections

WEB_PROTOCOL = _web_connections.WEB_PROTOCOL
MAX_FRAME_BYTES = _web_connections.MAX_FRAME_BYTES
MAX_SESSION_CONNECTIONS = _web_connections.MAX_SESSION_CONNECTIONS
MAX_SESSION_REQUESTS_PER_SECOND = _web_connections.MAX_SESSION_REQUESTS_PER_SECOND
MAX_REQUEST_WORKERS = _web_connections.MAX_REQUEST_WORKERS
MAX_WS_OPERATIONS_IN_FLIGHT = _web_connections.MAX_WS_OPERATIONS_IN_FLIGHT
HTTP_OPEN_SECONDS = _web_connections.HTTP_OPEN_SECONDS
MAX_HTTP_CONNECTIONS = _web_connections.MAX_HTTP_CONNECTIONS
MAX_RATE_WINDOWS = _web_connections.MAX_RATE_WINDOWS
MAX_CONN_CHARS = _web_connections.MAX_CONN_CHARS
_Connection = _web_connections._Connection
_RateWindow = _web_connections._RateWindow
_session_hash = _web_connections._session_hash
BrowserConnections = _web_connections.BrowserConnections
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
        self._http_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS, thread_name_prefix="endbotd-web-http")
        self._ws_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS, thread_name_prefix="endbotd-web-ws")
        self._connections_hub = BrowserConnections(
            self._web,
            ws_handler=self._ws_handler,
            on_connection_closed=self._on_connection_closed,
            send_message=self.send,
            close_connection=self.send_close,
            http_workers=self._http_workers,
            ws_workers=self._ws_workers,
            clock=lambda: self._clock(),
            log=self._log,
        )
        self._proved = False
        self.connected = threading.Event()
        # For `endbot doctor` (step 4): why the link is down.
        self.problem: str | None = None

    @property
    def _connections(self):
        return self._connections_hub._connections

    @property
    def _rates(self):
        return self._connections_hub._rates

    @property
    def _generation(self) -> int:
        return self._connections_hub.generation

    # -- lifecycle ---------------------------------------------------------------

    def start(self) -> WebLink:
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
                self._connections_hub.advance_generation()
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
                self._connections_hub.clear()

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
        self._connections_hub.open(frame.get("conn"), frame.get("kind"), frame.get("path"), frame.get("origin"),
                                   frame.get("session"), frame.get("siteCookie"), frame.get("ipBucket"))

    def _message(self, frame: dict) -> None:
        self._connections_hub.message(frame.get("conn"), frame.get("id"), frame.get("body"))

    def _within_rate(self, session_hash: str) -> bool:
        return self._connections_hub.within_rate(session_hash)

    def _forget(self, conn: object) -> None:
        self._connections_hub.forget(conn)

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
        self._connections_hub.sessions_removed(hashes)
