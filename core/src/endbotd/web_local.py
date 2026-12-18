"""endbotd's loopback-only web server (localhost mode).

The server mirrors the Worker's browser-facing rules, but terminates them on
127.0.0.1. Its aiohttp loop lives on one daemon thread; account, session and
command work stays on bounded worker threads, and every cross-thread browser
write is scheduled back onto that loop.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from aiohttp import WSMsgType, web

from endbotd.web import local_web_origin
from endbotd.web_assets import safe_asset_path
from endbotd.web_connections import (
    MAX_FRAME_BYTES,
    MAX_REQUEST_WORKERS,
    BrowserConnections,
    _session_hash,
)

MAX_BODY_BYTES = MAX_FRAME_BYTES // 2
REQUEST_SECONDS = 15.0
SESSION_MAX_AGE = 30 * 86_400
BROWSER_CLOSE = 4010
LOCAL_BUCKET = "local"

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                               "form-action 'self'; object-src 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
MIME_TYPES = {
    ".css": "text/css",
    ".gif": "image/gif",
    ".html": "text/html",
    ".ico": "image/x-icon",
    ".jpeg": "image/jpeg",
    ".jpg": "image/jpeg",
    ".js": "text/javascript",
    ".json": "application/json",
    ".map": "application/json",
    ".mjs": "text/javascript",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".txt": "text/plain",
    ".webmanifest": "application/manifest+json",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


def read_cookie(header: str | None, name: str) -> str | None:
    for part in (header or "").split(";"):
        index = part.find("=")
        if index > 0 and part[:index].strip() == name:
            return part[index + 1:].strip() or None
    return None


def _under(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _split_host(header: str | None) -> tuple[str, int | None] | None:
    if not header or len(header) > 255 or any(character.isspace() for character in header):
        return None
    try:
        parts = urlsplit(f"//{header}")
        port = parts.port
    except ValueError:
        return None
    if parts.username is not None or parts.password is not None or parts.path or parts.query or parts.fragment:
        return None
    if not parts.hostname:
        return None
    return parts.hostname, port


class BodyTooLarge(Exception):
    pass


class _SocketState:
    """One browser socket's ordered outgoing queue. Methods here run only on the server loop."""

    def __init__(self, socket: web.WebSocketResponse) -> None:
        self.socket = socket
        self.outgoing: asyncio.Queue[tuple[str, str]] | None = None
        self.writer: asyncio.Task | None = None
        self.closing = False
        self.next_identifier = 1

    def start(self) -> None:
        self.outgoing = asyncio.Queue()
        self.writer = asyncio.create_task(self._write())

    async def _write(self) -> None:
        while True:
            kind, value = await self.outgoing.get()
            try:
                if kind == "close":
                    await self.socket.close(code=BROWSER_CLOSE, message=value.encode("utf-8")[:120])
                    return
                await self.socket.send_str(value)
            except (TimeoutError, ConnectionError, RuntimeError, OSError):
                return

    def send(self, data: str) -> None:
        if not self.closing and self.outgoing is not None:
            self.outgoing.put_nowait(("message", data))

    def close(self, reason: str) -> None:
        if not self.closing and self.outgoing is not None:
            self.closing = True
            self.outgoing.put_nowait(("close", reason))

    def identifier(self) -> int:
        value = self.next_identifier
        self.next_identifier += 1
        return value


class LocalWebServer:
    """The loopback web transport, with a deterministic privately owned event loop."""

    def __init__(self, web_service, port: int, bundle: Path, *,
                 ws_handler: Callable[[str, str, object, Callable[[object], None]], object | None],
                 on_connection_closed: Callable[[str], None], cache: Callable[[], dict],
                 log: Callable[[str, str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._web = web_service
        self.requested_port = port
        self.port = port
        self.origin = local_web_origin(port)
        self.bundle = Path(bundle)
        self._cache = cache
        self._log = log or (lambda level, message: None)
        self._clock = clock
        self._http_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS,
                                                thread_name_prefix="endbotd-local-http")
        self._ws_workers = ThreadPoolExecutor(max_workers=MAX_REQUEST_WORKERS,
                                              thread_name_prefix="endbotd-local-ws")
        self._connections = BrowserConnections(
            web_service,
            ws_handler=ws_handler,
            on_connection_closed=on_connection_closed,
            send_message=self._send_ws,
            close_connection=self._close_ws,
            http_workers=self._http_workers,
            ws_workers=self._ws_workers,
            clock=lambda: self._clock(),
            log=self._log,
            transport="Local web",
        )
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._runner: web.AppRunner | None = None
        self._stop_future: asyncio.Future | None = None
        self._stop_requested = threading.Event()
        self._startup_done = threading.Event()
        self._shutdown_workers = False
        # Loop-confined state: mutated or dereferenced only in callbacks running on that loop.
        self._sockets: dict[str, _SocketState] = {}
        self.listening = threading.Event()
        self.problem: str | None = None

    @property
    def session_cookie(self) -> str:
        return f"__Host-endbot_session_{self.port}"

    # -- lifecycle ---------------------------------------------------------------

    def start(self) -> LocalWebServer:
        self._thread = threading.Thread(target=self._thread_main, name="endbotd-local-web", daemon=True)
        self._thread.start()
        if not self._startup_done.wait(10):
            self.problem = "the local web server did not start"
        return self

    def stop(self) -> None:
        self._stop_requested.set()
        loop = self._loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(self._request_stop)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5)
            if self._thread.is_alive():
                self.problem = "the local web server did not stop"
        if not self._shutdown_workers:
            self._shutdown_workers = True
            self._http_workers.shutdown(wait=False, cancel_futures=True)
            self._ws_workers.shutdown(wait=False, cancel_futures=True)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._run())
        except Exception as error:  # noqa: BLE001 - this daemon thread must report rather than vanish
            self.problem = f"the local web server failed: {type(error).__name__}: {error}"
        finally:
            self._startup_done.set()
            self.listening.clear()
            try:
                loop.close()
            except RuntimeError:
                pass
            asyncio.set_event_loop(None)
            self._loop = None

    def _request_stop(self) -> None:
        future = self._stop_future
        if future is not None and not future.done():
            future.set_result(None)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        self._stop_future = loop.create_future()
        if self._stop_requested.is_set():
            self._stop_future.set_result(None)
        runner: web.AppRunner | None = None
        try:
            application = web.Application()
            application.router.add_route("*", "/{tail:.*}", self._entry)
            runner = web.AppRunner(application, access_log=None)
            self._runner = runner
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", self.requested_port)
            try:
                await site.start()
            except OSError as error:
                self.problem = f"cannot listen on 127.0.0.1:{self.requested_port}: {error}"
            except Exception as error:  # noqa: BLE001 - startup failures leave endbotd running
                self.problem = f"cannot start the local web server: {type(error).__name__}: {error}"
            else:
                address = runner.addresses[0]
                self.port = int(address[1])
                self.origin = local_web_origin(self.port)
                self.problem = None
                self.listening.set()
        finally:
            self._startup_done.set()
        if self.problem is not None:
            if runner is not None:
                await runner.cleanup()
            return
        try:
            await self._stop_future
        finally:
            await self._close_browsers()
            await runner.cleanup()
            self.listening.clear()

    async def _close_browsers(self) -> None:
        states = list(self._sockets.values())
        closers = []
        for state in states:
            state.closing = True
            if state.writer is not None:
                state.writer.cancel()
            if not state.socket.closed:
                closers.append(asyncio.create_task(state.socket.close(code=1001, drain=False)))
        if closers:
            await asyncio.gather(*closers, return_exceptions=True)

    # -- browser socket transport callbacks (any thread) -------------------------

    def _schedule(self, callback: Callable[[], None]) -> None:
        loop = self._loop
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(callback)
        except RuntimeError:
            pass

    def _send_ws(self, conn: str, identifier: int, body: object) -> None:
        data = json.dumps(body, separators=(",", ":"))
        if len(data.encode("utf-8")) > MAX_FRAME_BYTES:
            self._log("warning", "Local web: an outgoing frame over 1 MiB was dropped")
            return

        def deliver() -> None:
            state = self._sockets.get(conn)
            if state is not None:
                state.send(data)

        self._schedule(deliver)

    def _close_ws(self, conn: str, reason: str) -> None:
        def close() -> None:
            state = self._sockets.get(conn)
            if state is not None:
                state.close(reason)

        self._schedule(close)

    def sessions_removed(self, hashes: list[str]) -> None:
        self._connections.sessions_removed(hashes)

    # -- HTTP entry --------------------------------------------------------------

    async def _entry(self, request: web.Request) -> web.StreamResponse:
        try:
            response = await self._dispatch(request)
        except Exception as error:  # noqa: BLE001 - one bad request must not end the server
            self._log("error", f"Local web request failed: {type(error).__name__}: {error}")
            response = self._json_response(500, {"code": "unavailable"})
        if isinstance(response, web.WebSocketResponse):
            return response
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        if _under(request.path, "/api") or _under(request.path, "/auth"):
            response.headers["Cache-Control"] = "no-store"
        return response

    async def _dispatch(self, request: web.Request) -> web.StreamResponse:
        host = self._host_kind(request.headers.get("Host"))
        if host == "loopback":
            if (request.method in {"GET", "HEAD"}
                    and not any(_under(request.path, prefix) for prefix in ("/api", "/auth", "/ws"))):
                query = request.rel_url.raw_query_string
                target = request.rel_url.raw_path + (f"?{query}" if query else "")
                return web.Response(status=302, headers={"Location": self.origin + target})
            return self._json_response(403, {"code": "host"})
        if host != "canonical":
            return self._json_response(403, {"code": "host"})

        path = request.path
        if path == "/auth/site/start" and request.method in {"GET", "HEAD"}:
            return self._json_response(404, {"code": "not_found"})
        if path == "/auth/site/return" and request.method == "POST":
            return self._json_response(404, {"code": "not_found"})
        if path == "/api/display":
            if request.method not in {"GET", "HEAD"}:
                return self._json_response(405, {"code": "method"})
            return await self._display()
        if path == "/ws":
            if request.method != "GET":
                return self._json_response(405, {"code": "method"})
            return await self._websocket(request)
        if _under(path, "/auth"):
            if request.method != "POST":
                return self._json_response(405, {"code": "method"})
            return await self._auth(request)
        if request.method not in {"GET", "HEAD"}:
            return self._json_response(405, {"code": "method"})
        if any(_under(path, prefix) for prefix in ("/api", "/auth", "/ws")):
            return self._json_response(404, {"code": "not_found"})
        return await self._static(request)

    def _host_kind(self, header: str | None) -> str:
        split = _split_host(header)
        if split is None:
            return "foreign"
        hostname, port = split
        if hostname == "localhost" and (port == self.port or (port is None and self.port == 80)):
            return "canonical"
        if hostname in {"127.0.0.1", "::1"}:
            return "loopback"
        return "foreign"

    @staticmethod
    def _json_response(status: int, body: object) -> web.Response:
        data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        return web.Response(status=status, body=data, headers={"Content-Type": "application/json"})

    # -- relayed JSON HTTP --------------------------------------------------------

    async def _display(self) -> web.Response:
        loop = asyncio.get_running_loop()
        try:
            display = await loop.run_in_executor(self._http_workers, self._cache)
        except Exception as error:  # noqa: BLE001 - the sign-in page gets a bounded failure, not the server
            self._log("error", f"Local web display failed: {type(error).__name__}: {error}")
            display = {}
        return self._json_response(200, display if isinstance(display, dict) else {})

    async def _bounded_text(self, request: web.Request) -> str:
        if request.content_length is not None and request.content_length > MAX_BODY_BYTES:
            raise BodyTooLarge()
        chunks = []
        size = 0
        async for chunk in request.content.iter_chunked(8192):
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                raise BodyTooLarge()
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")

    async def _auth(self, request: web.Request) -> web.Response:
        origin = request.headers.get("Origin")
        if origin != self.origin:
            return self._json_response(403, {"code": "origin"})
        content_type = request.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            return self._json_response(415, {"code": "content_type"})
        try:
            text = await self._bounded_text(request)
            body = json.loads(text) if text else {}
        except BodyTooLarge:
            return self._json_response(413, {"code": "too_large"})
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            return self._json_response(400, {"code": "invalid_request"})

        token = read_cookie(request.headers.get("Cookie"), self.session_cookie)
        if token and not self._connections.within_rate(_session_hash(token)):
            return self._json_response(429, {"code": "rate_limited"})

        loop = asyncio.get_running_loop()
        operation = loop.run_in_executor(
            self._http_workers,
            lambda: self._invoke_http(request.path, body, token, origin),
        )
        try:
            answer = await asyncio.wait_for(asyncio.shield(operation), REQUEST_SECONDS)
        except TimeoutError:
            return self._json_response(504, {"code": "timeout"})
        return self._browser_response(answer)

    def _invoke_http(self, path: str, body: object, token: str | None, origin: str | None) -> dict:
        try:
            return self._web.http(path, body, token, request_origin=origin, site_cookie=None, ip_bucket=LOCAL_BUCKET)
        except Exception as error:  # noqa: BLE001 - one request must not end the server
            self._log("error", f"Web request {path} failed: {type(error).__name__}: {error}")
            return {"status": 500, "body": {"code": "unavailable"}}

    def _browser_response(self, answer: object) -> web.Response:
        document = answer if isinstance(answer, dict) else {}
        headers = {}
        session = document.get("session")
        if session:
            headers["Set-Cookie"] = (f"{self.session_cookie}={session}; Secure; HttpOnly; SameSite=Strict; Path=/; "
                                     f"Max-Age={SESSION_MAX_AGE}")
        elif document.get("clearSession"):
            headers["Set-Cookie"] = f"{self.session_cookie}=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        status = document.get("status")
        if type(status) is not int or not 200 <= status < 600:
            status = 502
        location = document.get("location")
        if status == 303 and isinstance(location, str):
            headers["Location"] = location
            return web.Response(status=status, body=b"", headers=headers)
        headers["Content-Type"] = "application/json"
        response_body = document.get("body")
        if response_body is None:
            response_body = {}
        try:
            data = json.dumps(response_body, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            status, data = 502, b'{"code":"unavailable"}'
        return web.Response(status=status, body=data, headers=headers)

    # -- static assets --------------------------------------------------------------

    def _load_asset(self, raw_path: str, path: str) -> tuple[Path, bytes] | None:
        candidate = safe_asset_path(self.bundle, raw_path)
        if candidate is None:
            return None
        try:
            regular = candidate.is_file()
        except OSError:
            regular = False
        if not regular:
            if PurePosixPath(path).suffix:
                return None
            candidate = safe_asset_path(self.bundle, "/index.html")
            if candidate is None:
                return None
            try:
                regular = candidate.is_file()
            except OSError:
                regular = False
            if not regular:
                return None
        try:
            return candidate, candidate.read_bytes()
        except OSError:
            return None

    async def _static(self, request: web.Request) -> web.Response:
        loop = asyncio.get_running_loop()
        loaded = await loop.run_in_executor(self._http_workers, self._load_asset, request.rel_url.raw_path,
                                            request.path)
        if loaded is None:
            return self._json_response(404, {"code": "not_found"})
        path, data = loaded
        content_type = (MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
                        or "application/octet-stream")
        return web.Response(status=200, body=data, headers={"Content-Type": content_type})

    # -- browser WebSocket ------------------------------------------------------------

    async def _websocket(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() != "websocket":
            return self._json_response(426, {"code": "upgrade_required"})
        if request.headers.get("Origin") != self.origin:
            return self._json_response(403, {"code": "origin"})

        socket = web.WebSocketResponse(max_msg_size=MAX_FRAME_BYTES + 1)
        conn = f"l{uuid.uuid4()}"
        state = _SocketState(socket)
        self._sockets[conn] = state
        token = read_cookie(request.headers.get("Cookie"), self.session_cookie)
        loop = asyncio.get_running_loop()
        opening = None
        opening_answered = False
        try:
            await socket.prepare(request)
            state.start()
            opening = self._ws_workers.submit(
                self._connections.open, conn, "ws", "/ws", self.origin, token, None, LOCAL_BUCKET)
            refused = await asyncio.wrap_future(opening, loop=loop)
            opening_answered = True
            if refused is not None:
                # Nothing was ever written on this socket, so its refusal close can be sent directly.
                state.closing = True
                await socket.close(code=BROWSER_CLOSE, message=refused.encode("utf-8")[:120])
                return socket
            async for message in socket:
                if message.type is WSMsgType.ERROR:
                    break
                if message.type is not WSMsgType.TEXT or len(message.data.encode("utf-8")) > MAX_FRAME_BYTES:
                    await socket.close(code=1009, message=b"too large")
                    break
                try:
                    body = json.loads(message.data)
                except (json.JSONDecodeError, RecursionError):
                    await socket.close(code=1007, message=b"not JSON")
                    break
                self._connections.message(conn, state.identifier(), body)
        finally:
            self._sockets.pop(conn, None)
            if state.writer is not None:
                state.writer.cancel()
            if opening is None or opening_answered:
                self._connections.forget(conn)
            else:
                # Cancelling the aiohttp handler cannot cancel the worker-thread open. When that open
                # finishes, its registration still gets exactly one close notification.
                opening.add_done_callback(lambda done: self._connections.forget(conn))
        return socket
