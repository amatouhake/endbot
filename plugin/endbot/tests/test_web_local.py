"""endbotd's localhost web server against a real loopback socket."""

import asyncio
import hashlib
import importlib.util
import json
import tempfile
import threading
import unittest
from pathlib import Path

HAS_LIBRARIES = all(importlib.util.find_spec(name) for name in ("aiohttp", "webauthn", "cbor2"))
if HAS_LIBRARIES:
    from aiohttp import ClientConnectionError, ClientSession, WSMsgType
    from endbotd.web_connections import (
        MAX_FRAME_BYTES,
        MAX_SESSION_CONNECTIONS,
        MAX_SESSION_REQUESTS_PER_SECOND,
        WEB_PROTOCOL,
    )
    from endbotd.web_local import MAX_BODY_BYTES, LocalWebServer

GOOD = "good-token"


async def async_wait(condition, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if condition():
            return True
        await asyncio.sleep(0.01)
    return False


class FakeAuth:
    def __init__(self):
        self.allowed = {GOOD}

    def principal(self, token, language="en", active=True):
        return object() if token in self.allowed else None


class FakeWeb:
    def __init__(self):
        self.auth = FakeAuth()
        self.requests = []

    def http(self, path, body, token, *, request_origin=None, site_cookie=None, ip_bucket=None):
        self.requests.append({
            "path": path, "body": body, "token": token, "origin": request_origin, "bucket": ip_bucket,
        })
        if path == "/auth/login/verify":
            return {"status": 200, "body": {"gamertag": "Alice"}, "session": GOOD}
        if path == "/auth/logout":
            return {"status": 200, "body": {}, "clearSession": True}
        return {"status": 200, "body": {"path": path, "echo": body}}


class Handler:
    def __init__(self):
        self.messages = []
        self.hold_release = threading.Event()
        self._condition = threading.Condition()
        self.holding = 0

    def __call__(self, token, conn, message, push):
        self.messages.append((token, message))
        if isinstance(message, dict) and message.get("type") == "push":
            push({"type": "event", "data": "pushed"})
        if isinstance(message, dict) and message.get("type") == "hold":
            with self._condition:
                self.holding += 1
                self._condition.notify_all()
            self.hold_release.wait(5)
        return {"type": "result", "code": "ok"}


@unittest.skipUnless(HAS_LIBRARIES, "the web libraries are not installed")
class LocalWebCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "index.html").write_text("<html>local endbot</html>", encoding="utf-8")
        (assets / "app.js").write_bytes(b"console.log('endbot');\n")
        self.web = FakeWeb()
        self.handler = Handler()
        self.closed = []
        self.clock = [1000.0]
        self.server = LocalWebServer(
            self.web, 0, self.root, ws_handler=self.handler, on_connection_closed=self.closed.append,
            cache=lambda: {"displayName": "Local server", "bds": "up"}, clock=lambda: self.clock[0])
        self.server.start()
        self.assertTrue(self.server.listening.is_set(), self.server.problem)
        self.client = ClientSession()
        self.sockets = []

    async def asyncTearDown(self):
        for socket in self.sockets:
            if not socket.closed:
                await socket.close()
        await self.client.close()
        self.server.stop()

    @property
    def base(self):
        return f"http://127.0.0.1:{self.server.port}"

    def headers(self, **extra):
        headers = {"Host": f"localhost:{self.server.port}"}
        headers.update(extra)
        return headers

    def browser_headers(self, token=GOOD, **extra):
        headers = self.headers(Origin=self.server.origin)
        if token is not None:
            headers["Cookie"] = f"{self.server.session_cookie}={token}"
        headers.update(extra)
        return headers

    async def json(self, response):
        return json.loads(await response.text())

    async def connect(self, token=GOOD, compress=0):
        socket = await self.client.ws_connect(
            self.base + "/ws", headers=self.browser_headers(token), compress=compress)
        self.sockets.append(socket)
        return socket

    async def result(self, socket):
        message = await socket.receive(timeout=3)
        self.assertEqual(message.type, WSMsgType.TEXT)
        return json.loads(message.data)


class HttpTests(LocalWebCase):
    async def test_display_is_live_json_no_store_and_carries_the_security_headers(self):
        async with self.client.get(self.base + "/api/display", headers=self.headers()) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await self.json(response), {"displayName": "Local server", "bds": "up"})
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])
            self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
            self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
            self.assertNotIn("Strict-Transport-Security", response.headers)

    async def test_a_numeric_loopback_host_is_redirected_for_pages_but_refused_for_endpoints(self):
        host = {"Host": f"127.0.0.1:{self.server.port}"}
        async with self.client.get(self.base + "/bots?x=1", headers=host, allow_redirects=False) as response:
            self.assertEqual(response.status, 302)
            self.assertEqual(response.headers["Location"], f"{self.server.origin}/bots?x=1")
        for path in ("/api/display", "/auth/info", "/ws"):
            with self.subTest(path=path):
                async with self.client.get(self.base + path, headers=host) as response:
                    self.assertEqual(response.status, 403)

    async def test_other_hosts_are_refused_before_any_route(self):
        for host in ("example.test", "localhost.evil.test", f"127.0.0.1.evil.test:{self.server.port}"):
            with self.subTest(host=host):
                async with self.client.get(self.base + "/", headers={"Host": host}) as response:
                    self.assertEqual(response.status, 403)
                    self.assertEqual((await self.json(response))["code"], "host")

    async def test_auth_requires_the_exact_origin_and_normalized_json_content_type(self):
        headers = self.browser_headers(token=None, **{"Content-Type": "application/json"})
        for origin in (None, "http://localhost", "https://localhost:" + str(self.server.port)):
            with self.subTest(origin=origin):
                actual = dict(headers)
                actual.pop("Origin", None)
                if origin is not None:
                    actual["Origin"] = origin
                async with self.client.post(self.base + "/auth/info", headers=actual, data="{}") as response:
                    self.assertEqual(response.status, 403)
                    self.assertEqual((await self.json(response))["code"], "origin")
        for content_type in ("text/json", "application/jsonx", ""):
            with self.subTest(content_type=content_type):
                actual = self.browser_headers(token=None)
                if content_type:
                    actual["Content-Type"] = content_type
                async with self.client.post(self.base + "/auth/info", headers=actual, data="{}") as response:
                    self.assertEqual(response.status, 415)
        actual = self.browser_headers(token=None, **{"Content-Type": "application/json; charset=utf-8"})
        async with self.client.post(self.base + "/auth/info", headers=actual, data="{}") as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(self.web.requests[-1]["bucket"], "local")

    async def test_auth_body_is_bounded_and_malformed_json_is_refused(self):
        headers = self.browser_headers(token=None, **{"Content-Type": "application/json"})
        async with self.client.post(self.base + "/auth/info", headers=headers, data="{") as response:
            self.assertEqual(response.status, 400)
        async with self.client.post(
                self.base + "/auth/info", headers=headers, data=b" " * (MAX_BODY_BYTES + 1)) as response:
            self.assertEqual(response.status, 413)
            self.assertEqual((await self.json(response))["code"], "too_large")

    async def test_the_session_cookie_uses_the_port_specific_name_and_never_exposes_the_token(self):
        headers = self.browser_headers(token=None, **{"Content-Type": "application/json"})
        async with self.client.post(self.base + "/auth/login/verify", headers=headers, data="{}") as response:
            self.assertEqual(response.status, 200)
            self.assertNotIn(GOOD, await response.text())
            cookie = response.headers["Set-Cookie"]
            self.assertTrue(cookie.startswith(f"__Host-endbot_session_{self.server.port}={GOOD}; "), cookie)
            self.assertIn("Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000", cookie)
        cookie_header = {"Cookie": f"{self.server.session_cookie}={GOOD}"}
        async with self.client.post(
                self.base + "/auth/logout", headers={**headers, **cookie_header}, data="{}") as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(response.headers["Set-Cookie"].startswith(
                f"__Host-endbot_session_{self.server.port}=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"))
        self.assertEqual(self.web.requests[-1]["token"], GOOD)

    async def test_authenticated_http_requests_share_the_twenty_per_second_session_limit(self):
        headers = self.browser_headers(**{"Content-Type": "application/json"})
        statuses = []
        for _ in range(MAX_SESSION_REQUESTS_PER_SECOND + 1):
            async with self.client.post(self.base + "/auth/info", headers=headers, data="{}") as response:
                statuses.append(response.status)
        self.assertEqual(statuses, [200] * MAX_SESSION_REQUESTS_PER_SECOND + [429])
        self.clock[0] += 1
        async with self.client.post(self.base + "/auth/info", headers=headers, data="{}") as response:
            self.assertEqual(response.status, 200)

    async def test_trusted_site_routes_are_not_offered_locally(self):
        async with self.client.get(self.base + "/auth/site/start", headers=self.headers()) as response:
            self.assertEqual(response.status, 404)
        headers = self.browser_headers(token=None, **{"Content-Type": "application/json"})
        async with self.client.post(self.base + "/auth/site/return", headers=headers, data="{}") as response:
            self.assertEqual(response.status, 404)


class StaticTests(LocalWebCase):
    async def test_static_assets_have_their_mime_type(self):
        async with self.client.get(self.base + "/app.js", headers=self.headers()) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.text(), "console.log('endbot');\n")
            self.assertTrue(response.headers["Content-Type"].startswith("text/javascript"),
                            response.headers["Content-Type"])

    async def test_extensionless_paths_use_the_spa_fallback_but_extensions_do_not(self):
        async with self.client.get(self.base + "/bots/Miner", headers=self.headers()) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.text(), "<html>local endbot</html>")
        for path, status in (("/missing.js", 404), ("/api/missing", 404), ("/auth/missing", 405)):
            with self.subTest(path=path):
                async with self.client.get(self.base + path, headers=self.headers()) as response:
                    self.assertEqual(response.status, status)

    async def test_traversal_is_refused_rather_than_mapped_or_falling_back(self):
        for path in ("/%2e%2e%2fsecret", "/assets%5capp.js", "/..%2fsecret"):
            with self.subTest(path=path):
                async with self.client.get(self.base + path, headers=self.headers()) as response:
                    self.assertEqual(response.status, 404)
                    self.assertNotEqual(await response.text(), "<html>local endbot</html>")


class WebSocketTests(LocalWebCase):
    async def test_a_valid_session_opens_and_a_message_is_answered(self):
        socket = await self.connect()
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": 9, "type": "query", "what": "status"}))
        self.assertEqual(await self.result(socket), {"id": 9, "type": "result", "code": "ok"})
        self.assertEqual(self.handler.messages[0][0], GOOD)

    async def test_an_invalid_session_is_accepted_then_closed_signed_out(self):
        socket = await self.connect("wrong")
        message = await socket.receive(timeout=3)
        self.assertEqual(message.type, WSMsgType.CLOSE)
        self.assertEqual((socket.close_code, message.data), (4010, 4010))
        self.assertEqual(message.extra, "signed_out")

    async def test_pushes_are_thread_safe_ordered_and_reach_the_browser(self):
        socket = await self.connect()
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": 8, "type": "push"}))
        self.assertEqual(await self.result(socket), {"type": "event", "data": "pushed"})
        self.assertEqual(await self.result(socket), {"id": 8, "type": "result", "code": "ok"})

    async def test_the_session_is_checked_again_for_every_message(self):
        socket = await self.connect()
        self.web.auth.allowed.clear()
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": 4, "type": "query"}))
        self.assertEqual((await self.result(socket))["code"], "signed_out")
        message = await socket.receive(timeout=3)
        self.assertEqual((message.type, message.data, message.extra), (WSMsgType.CLOSE, 4010, "signed_out"))

    async def test_a_wrong_browser_protocol_gets_reload(self):
        socket = await self.connect()
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL + 1, "id": 3, "type": "query"}))
        self.assertEqual(await self.result(socket), {"type": "reload"})
        self.assertEqual(self.handler.messages, [])

    async def test_a_session_is_limited_to_four_connections(self):
        sockets = [await self.connect() for _ in range(MAX_SESSION_CONNECTIONS)]
        extra = await self.connect()
        message = await extra.receive(timeout=3)
        self.assertEqual((message.type, message.data, message.extra),
                         (WSMsgType.CLOSE, 4010, "too_many_connections"))
        for socket in sockets:
            self.assertFalse(socket.closed)

    async def test_a_session_is_limited_to_twenty_messages_per_second(self):
        socket = await self.connect()
        for identifier in range(MAX_SESSION_REQUESTS_PER_SECOND + 1):
            await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": identifier, "type": "query"}))
        answers = [await self.result(socket) for _ in range(MAX_SESSION_REQUESTS_PER_SECOND + 1)]
        by_id = {answer["id"]: answer["code"] for answer in answers}
        self.assertEqual(by_id[MAX_SESSION_REQUESTS_PER_SECOND], "rate_limited")
        self.assertEqual(list(by_id.values()).count("rate_limited"), 1)
        self.clock[0] += 1
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": 99, "type": "query"}))
        self.assertEqual((await self.result(socket))["code"], "ok")

    async def test_a_third_operation_in_flight_is_busy(self):
        socket = await self.connect()
        for identifier in (1, 2):
            await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": identifier, "type": "hold"}))
        self.assertTrue(await async_wait(lambda: self.handler.holding == 2))
        await socket.send_str(json.dumps({"v": WEB_PROTOCOL, "id": 3, "type": "query"}))
        self.assertEqual(await self.result(socket), {"id": 3, "type": "result", "code": "busy"})
        self.handler.hold_release.set()
        self.assertEqual({(await self.result(socket))["id"] for _ in range(2)}, {1, 2})

    async def test_binary_and_oversized_frames_close_with_1009(self):
        binary = await self.connect()
        await binary.send_bytes(b"binary")
        message = await binary.receive(timeout=3)
        self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, 1009))
        # Browsers deflate frames, so a compressed frame over the limit reaches the server's own size
        # check whole; the server then runs a full close handshake and the 1009 always arrives.
        deflated = await self.connect(compress=15)
        self.assertTrue(deflated.compress)
        await deflated.send_str(" " * (MAX_FRAME_BYTES + 1))
        message = await deflated.receive(timeout=5)
        self.assertEqual((message.type, message.data), (WSMsgType.CLOSE, 1009))

    async def test_an_uncompressed_oversized_frame_is_refused_from_its_header(self):
        # aiohttp refuses an uncompressed frame from its declared length: it sends the 1009 close frame,
        # then drops the transport with the rest of the payload unread, so the peer resets the connection.
        # The client's write races that reset and may fail. Usually the close frame is still read, but
        # when the reset tears the client transport down first the frame is lost (seen about 1 in 400
        # runs on Linux), so only "refused and dropped" is deterministic here. The deflated case in
        # test_binary_and_oversized_frames_close_with_1009 pins the 1009 code itself.
        large = await self.connect()
        try:
            await large.send_str(" " * (MAX_FRAME_BYTES + 1))
        except (ClientConnectionError, ConnectionError):
            pass
        message = await large.receive(timeout=5)
        if message.type is WSMsgType.CLOSE:
            self.assertEqual(message.data, 1009)
        else:
            self.assertIn(message.type, (WSMsgType.CLOSED, WSMsgType.ERROR))
        self.assertTrue(large.closed)
        self.assertTrue(await async_wait(lambda: len(self.closed) == 1))

    async def test_malformed_json_closes_with_1007(self):
        socket = await self.connect()
        await socket.send_str("not JSON")
        message = await socket.receive(timeout=3)
        self.assertEqual((message.type, message.data, message.extra), (WSMsgType.CLOSE, 1007, "not JSON"))

    async def test_a_browser_close_reports_the_connection_so_subscriptions_end(self):
        socket = await self.connect()
        await socket.close()
        self.assertTrue(await async_wait(lambda: len(self.closed) == 1))

    async def test_sessions_removed_closes_with_4010_and_reports_the_connection(self):
        socket = await self.connect()
        token_hash = hashlib.sha256(GOOD.encode()).hexdigest()
        self.server.sessions_removed([token_hash])
        message = await socket.receive(timeout=3)
        self.assertEqual((message.type, message.data, message.extra), (WSMsgType.CLOSE, 4010, "signed_out"))
        self.assertEqual(len(self.closed), 1)


if __name__ == "__main__":
    unittest.main()
