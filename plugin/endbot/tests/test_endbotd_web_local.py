"""EndbotService wiring for localhost web mode."""

import http.client
import importlib.util
import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from endbotd import web_assets
from endbotd.config import EndbotdConfig
from endbotd.service import EndbotService
from test_command_service import FakeControl
from test_link import TOKEN

HAS_LIBRARIES = all(importlib.util.find_spec(name) for name in ("aiohttp", "webauthn", "cbor2"))
PROTOCOL = json.loads(
    (Path(web_assets.__file__).parent / "web_protocol.schema.json").read_text(encoding="utf-8")
)["version"]


def free_port() -> int:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


@unittest.skipUnless(HAS_LIBRARIES, "the web libraries are not installed")
class LocalWebServiceCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "endbotd.token").write_text(TOKEN + "\n", encoding="utf-8")
        self.control = FakeControl()
        self.logs = []

    def write_bundle(self, path: Path) -> Path:
        (path / "assets").mkdir(parents=True)
        (path / "assets" / "index.html").write_text("<html>endbot</html>\n", encoding="utf-8")
        (path / "manifest.json").write_text(json.dumps({"protocol": PROTOCOL}) + "\n", encoding="utf-8")
        return path

    def start_service(self, port: int, bundle: Path | None) -> EndbotService:
        web = {"enabled": True, "local": True, "local-port": port, "display-name": "Local Endbot",
                   "origin": "https://previous.example"}
        config = EndbotdConfig(
            base=self.root, link_port=0, link_token_file=self.root / "endbotd.token", stores_directory=self.root,
            scripts_folder=self.root / "scripts", authorization={"controller-policy-file": "controller-policy.json"},
            ui={"language": "en"}, hotbar={"hotbar-sync-interval-ticks": 2}, permissions={}, web=web,
            web_link_key_file=self.root / "missing-web-link.key", web_local=True, web_local_port=port,
            web_bundle_directory=bundle,
        )
        service = EndbotService(config, control=self.control,
                                log=lambda level, message: self.logs.append((level, message)))
        service.start()
        self.addCleanup(service.close)
        return service

    def test_the_canonical_local_origin_omits_only_port_80(self):
        from endbotd.web import local_web_origin

        self.assertEqual(local_web_origin(80), "http://localhost")
        self.assertEqual(local_web_origin(19144), "http://localhost:19144")

    def test_local_mode_starts_the_loopback_server_and_not_the_cloudflare_link(self):
        port = free_port()
        bundle = self.write_bundle(self.root / "bundle")
        with patch("endbotd.web_link.WebLink") as web_link:
            service = self.start_service(port, bundle)
        web_link.assert_not_called()
        self.assertIsNone(service.web_link)
        self.assertIsNotNone(service.web_server)
        self.assertTrue(service.web_server.listening.is_set(), service.web_server.problem)
        self.assertEqual(service.web.origin, f"http://localhost:{port}")
        self.assertEqual(service.web.auth.rp_id, "localhost")
        self.assertIsNone(service.web.site)
        self.assertIs(service.web.on_sessions_removed.__self__, service.web_server)
        self.assertEqual(service._web_status()["messages"],
                         [f"Local web is listening at http://localhost:{port}"])

        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        connection.putrequest("GET", "/api/display", skip_host=True)
        connection.putheader("Host", f"localhost:{port}")
        connection.endheaders()
        response = connection.getresponse()
        display = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(display["displayName"], "Local Endbot")

        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        connection.putrequest("POST", "/auth/info", skip_host=True)
        connection.putheader("Host", f"localhost:{port}")
        connection.putheader("Origin", f"http://localhost:{port}")
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", "2")
        connection.endheaders(b"{}")
        response = connection.getresponse()
        info = json.loads(response.read())
        connection.close()
        self.assertEqual(response.status, 200)
        self.assertEqual(info, {"site": None})

    def test_a_missing_bundle_logs_a_warning_and_endbotd_stays_up(self):
        service = self.start_service(free_port(), self.root / "missing-bundle")
        self.assertIsNone(service.web_server)
        self.assertGreater(service.link.address[1], 0)
        self.assertTrue(any(level == "warning" and "Local web is off" in message and "manifest.json" in message
                            for level, message in self.logs), self.logs)
        status = service._web_status()
        self.assertFalse(status["linked"])
        self.assertIn("Local web is not listening", status["messages"][0])
        self.assertIn("manifest.json", status["messages"][0])

    def test_a_bind_failure_logs_a_warning_and_endbotd_stays_up(self):
        blocker = socket.socket()
        self.addCleanup(blocker.close)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        port = blocker.getsockname()[1]
        service = self.start_service(port, self.write_bundle(self.root / "bundle"))
        self.assertIsNotNone(service.web_server)
        self.assertFalse(service.web_server.listening.is_set())
        self.assertGreater(service.link.address[1], 0)
        self.assertTrue(any(level == "warning" and "cannot listen on 127.0.0.1" in message
                            for level, message in self.logs), self.logs)
        self.assertIn("cannot listen on 127.0.0.1", service._web_status()["messages"][0])

    def test_reload_stops_the_old_loopback_server_and_starts_the_new_one(self):
        first_port = free_port()
        second_port = free_port()
        bundle = self.write_bundle(self.root / "bundle")
        service = self.start_service(first_port, bundle)
        first = service.web_server
        (self.root / "endbotd.toml").write_text(
            "[web]\n"
            "enabled = true\n"
            "local = true\n"
            f"local-port = {second_port}\n"
            f"bundle-directory = '{bundle.as_posix()}'\n",
            encoding="utf-8")
        result = service._cli_web({"operation": "reload"})
        self.assertTrue(result["ok"], result)
        self.assertFalse(first.listening.is_set())
        self.assertIsNot(service.web_server, first)
        self.assertTrue(service.web_server.listening.is_set(), service.web_server.problem)
        self.assertEqual(service.web.origin, f"http://localhost:{second_port}")
        self.assertEqual(result["messages"], [f"Local web is listening at http://localhost:{second_port}"])

    def test_switching_modes_does_not_call_domain_changed(self):
        service = self.start_service(free_port(), self.write_bundle(self.root / "bundle"))
        (self.root / "endbotd.toml").write_text(
            '[web]\nenabled = true\nlocal = false\norigin = "https://endbot.example"\n', encoding="utf-8")
        with patch.object(service.web, "domain_changed") as domain_changed:
            result = service._cli_web({"operation": "reload"})
        domain_changed.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(service.web.origin, "https://endbot.example")
        self.assertIsNone(service.web_server)
        self.assertIsNone(service.web_link)

    def test_closing_endbotd_stops_the_loopback_server(self):
        service = self.start_service(free_port(), self.write_bundle(self.root / "bundle"))
        server = service.web_server
        service.close()
        self.assertFalse(server.listening.is_set())


if __name__ == "__main__":
    unittest.main()
