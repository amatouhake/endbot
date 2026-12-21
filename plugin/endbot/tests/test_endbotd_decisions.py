"""The stdlib Gemini Decisions API client against a loopback HTTP server."""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from endbotd.config import EndbotdConfig
from endbotd.decisions import DEFAULT_ENDPOINT, MAX_RESPONSE_BYTES, DecisionsClient, DecisionsError

KEY = "test-gemini-key-that-must-never-leak"
QUESTIONS = {"action": {"type": "string", "enum": ["chain", "none"]}}


class QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, _request, _client_address) -> None:
        pass


class DecisionsHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append({
            "path": self.path,
            "headers": dict(self.headers.items()),
            "body": body,
        })
        behavior = self.server.behavior
        delay = behavior.get("delay", 0.0)
        if delay:
            time.sleep(delay)
        payload = behavior.get("payload")
        if payload == "request-headers":
            payload = json.dumps(dict(self.headers.items())).encode("utf-8")
        elif payload is None:
            payload = json.dumps({"answers": {"action": "chain"}, "usage": {"tokens": 3}}).encode("utf-8")
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        self.send_response(behavior.get("status", 200))
        if behavior.get("redirect_to") is not None:
            self.send_header("Location", behavior["redirect_to"])
        self.send_header("Content-Type", behavior.get("content_type", "application/json"))
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, _format, *_args) -> None:
        pass


class GetRecordingHandler(DecisionsHandler):
    def do_GET(self) -> None:
        self.do_POST()


class DecisionsClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.key_path = self.root / "ask-api-key"
        self.key_path.write_text(KEY + "\n", encoding="utf-8")
        self.server = QuietServer(("127.0.0.1", 0), DecisionsHandler)
        self.server.behavior = {}
        self.server.requests = []
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    @property
    def endpoint(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1beta/decisions"

    def client(self, *, timeout: float = 2.0) -> DecisionsClient:
        return DecisionsClient(self.key_path, "gemini-decision-2", timeout, endpoint=self.endpoint)

    def decide(self, text: str = "summon two bots", questions: dict | None = None):
        return self.client().decide(text, QUESTIONS if questions is None else questions)

    def assert_error(self, code: str, function, *args) -> DecisionsError:
        with self.assertRaises(DecisionsError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def assert_key_not_in_error(self, error: DecisionsError) -> None:
        text = "\n".join((str(error), repr(error), " ".join(str(part) for part in error.args)))
        self.assertNotIn(KEY, text)

    def test_success_sends_the_key_header_and_json_body_and_returns_answers(self) -> None:
        answers = self.decide()
        self.assertEqual(answers, {"action": "chain"})
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["path"], "/v1beta/decisions")
        headers = {name.lower(): value for name, value in request["headers"].items()}
        self.assertEqual(headers["x-goog-api-key"], KEY)
        self.assertEqual(headers["content-type"], "application/json")
        body = json.loads(request["body"])
        self.assertEqual(body, {"model": "gemini-decision-2", "input": "summon two bots", "questions": QUESTIONS})

    def test_a_redirect_is_bad_response_and_nothing_reaches_its_target(self) -> None:
        target = QuietServer(("127.0.0.1", 0), GetRecordingHandler)
        target.behavior = {}
        target.requests = []
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()
        try:
            host, port = target.server_address[:2]
            self.server.behavior = {
                "status": 302,
                "redirect_to": f"http://{host}:{port}/v1beta/decisions",
                "payload": b"",
            }
            error = self.assert_error("bad_response", self.decide)
            self.assert_key_not_in_error(error)
            self.assertEqual(len(self.server.requests), 1)
            self.assertEqual(target.requests, [])
        finally:
            target.shutdown()
            target.server_close()
            target_thread.join(timeout=3)

    def test_the_default_endpoint_is_the_decisions_api(self) -> None:
        self.assertEqual(
            DEFAULT_ENDPOINT,
            "https://generativelanguage.googleapis.com/v1beta/decisions",
        )

    def test_the_key_is_read_again_on_every_call(self) -> None:
        self.decide()
        second = "second-test-key-that-must-never-leak"
        self.key_path.write_text(second + "\n", encoding="utf-8")
        self.decide()
        keys = [
            {name.lower(): value for name, value in request["headers"].items()}["x-goog-api-key"]
            for request in self.server.requests
        ]
        self.assertEqual(keys, [KEY, second])

    def test_a_missing_or_empty_key_file_is_no_key_and_nothing_is_sent(self) -> None:
        self.key_path.unlink()
        error = self.assert_error("no_key", self.decide)
        self.assert_key_not_in_error(error)
        self.key_path.write_text(" \n\t", encoding="utf-8")
        self.assert_error("no_key", self.decide)
        self.assertEqual(self.server.requests, [])

    def test_http_statuses_map_to_their_fixed_error_codes(self) -> None:
        cases = (
            (401, "unauthorized"),
            (403, "unauthorized"),
            (429, "rate_limited"),
            (400, "bad_request"),
            (404, "bad_request"),
            (413, "bad_request"),
            (500, "unavailable"),
            (503, "unavailable"),
            (418, "bad_response"),
        )
        for status, code in cases:
            with self.subTest(status=status):
                self.server.behavior = {"status": status, "payload": json.dumps({"error": "server detail"})}
                error = self.assert_error(code, self.decide)
                self.assertNotIn("server detail", str(error))
                self.assert_key_not_in_error(error)

    def test_an_http_error_body_echoing_the_key_never_reaches_the_error_text(self) -> None:
        self.server.behavior = {"status": 500, "payload": "request-headers"}
        error = self.assert_error("unavailable", self.decide)
        self.assert_key_not_in_error(error)

    def test_a_timeout_is_unavailable(self) -> None:
        self.server.behavior = {"delay": 0.5}
        client = self.client(timeout=0.05)
        error = self.assert_error("unavailable", client.decide, "wait", QUESTIONS)
        self.assert_key_not_in_error(error)

    def test_an_oversized_response_is_bad_response(self) -> None:
        self.server.behavior = {"payload": b"x" * (MAX_RESPONSE_BYTES + 1)}
        error = self.assert_error("bad_response", self.decide)
        self.assert_key_not_in_error(error)

    def test_malformed_and_wrongly_typed_responses_are_bad_response(self) -> None:
        payloads = (
            b"not json",
            json.dumps({}).encode("utf-8"),
            json.dumps({"answers": []}).encode("utf-8"),
            json.dumps({"answers": "chain"}).encode("utf-8"),
            json.dumps(["not", "an", "object"]).encode("utf-8"),
        )
        for payload in payloads:
            with self.subTest(payload=payload[:40]):
                self.server.behavior = {"payload": payload}
                error = self.assert_error("bad_response", self.decide)
                self.assert_key_not_in_error(error)

    def test_an_oversized_request_is_refused_before_anything_is_sent(self) -> None:
        error = self.assert_error("bad_request", self.decide, "x" * (64 * 1024))
        self.assert_key_not_in_error(error)
        self.assertEqual(self.server.requests, [])

    def test_wrongly_typed_or_unserializable_arguments_are_bad_request(self) -> None:
        self.assert_error("bad_request", self.client().decide, 5, QUESTIONS)
        self.assert_error("bad_request", self.client().decide, "text", [])
        self.assert_error("bad_request", self.client().decide, "text", {"bad": object()})
        self.assertEqual(self.server.requests, [])


class EndbotdAskConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / "endbotd.toml"

    def load(self, text: str) -> EndbotdConfig:
        self.path.write_text(text, encoding="utf-8")
        return EndbotdConfig.load(self.path)

    def test_ask_defaults_when_the_table_is_absent(self) -> None:
        config = self.load("")
        self.assertFalse(config.ask_enabled)
        self.assertFalse(config.ask_debug_log)
        self.assertEqual(config.ask_mode, "decision")
        self.assertEqual(config.ask_model, "gemini-decision-2")
        self.assertEqual(config.ask_llm_model, "gemini-3.5-flash-lite")
        self.assertEqual(config.ask_confirm_below, 0.8)
        self.assertEqual(config.ask_timeout, 10)
        self.assertEqual(config.ask_per_minute, 6)
        self.assertEqual(config.ask_key_path, self.root.resolve() / "ask-api-key")

    def test_ask_settings_load_and_relative_key_path_uses_the_config_directory(self) -> None:
        config = self.load(
            "[ask]\nenabled = true\ndebug-log = true\nmode = 'llm'\nmodel = 'gemini-decision-2.1'\n"
            "llm-model = 'gemma-3-12b-it'\n"
            "confirm-below = 1\ntimeout-seconds = 30\nper-player-per-minute = 60\nkey-path = 'secrets/ask-key'\n"
        )
        self.assertTrue(config.ask_enabled)
        self.assertTrue(config.ask_debug_log)
        self.assertEqual(config.ask_mode, "llm")
        self.assertEqual(config.ask_model, "gemini-decision-2.1")
        self.assertEqual(config.ask_llm_model, "gemma-3-12b-it")
        self.assertEqual(config.ask_confirm_below, 1.0)
        self.assertEqual(config.ask_timeout, 30)
        self.assertEqual(config.ask_per_minute, 60)
        self.assertEqual(config.ask_key_path, self.root.resolve() / "secrets" / "ask-key")

    def test_ask_model_suffix_may_be_32_characters(self) -> None:
        model = "gemini-decision-" + "a" * 32
        config = self.load(f"[ask]\nmodel = '{model}'\n")
        self.assertEqual(config.ask_model, model)

    def test_ask_settings_are_validated(self) -> None:
        cases = (
            ('enabled = 1', "ask.enabled"),
            ('enabled = "true"', "ask.enabled"),
            ("debug-log = 1", "ask.debug-log"),
            ('debug-log = "true"', "ask.debug-log"),
            ("mode = 5", "ask.mode"),
            ("mode = 'llm3'", "ask.mode"),
            ("mode = 'LLM'", "ask.mode"),
            ("model = 5", "ask.model"),
            ("model = 'gemini-decision-'", "ask.model"),
            ("model = 'Gemini-decision-2'", "ask.model"),
            ("model = 'gemini-decision-" + "a" * 33 + "'", "ask.model"),
            ("llm-model = 5", "ask.llm-model"),
            ("llm-model = 'Gemini-3.5-flash-lite'", "ask.llm-model"),
            ("llm-model = 'local-model'", "ask.llm-model"),
            ("llm-model = 'gemini-'", "ask.llm-model"),
            ("llm-model = 'gemini-" + "a" * 49 + "'", "ask.llm-model"),
            ("confirm-below = true", "ask.confirm-below"),
            ("confirm-below = '0.8'", "ask.confirm-below"),
            ("confirm-below = -0.1", "ask.confirm-below"),
            ("confirm-below = 1.1", "ask.confirm-below"),
            ("timeout-seconds = true", "ask.timeout-seconds"),
            ("timeout-seconds = 1.5", "ask.timeout-seconds"),
            ("timeout-seconds = 0", "ask.timeout-seconds"),
            ("timeout-seconds = 31", "ask.timeout-seconds"),
            ("per-player-per-minute = true", "ask.per-player-per-minute"),
            ("per-player-per-minute = 1.5", "ask.per-player-per-minute"),
            ("per-player-per-minute = 0", "ask.per-player-per-minute"),
            ("per-player-per-minute = 61", "ask.per-player-per-minute"),
            ("key-path = 5", "ask.key-path"),
            ("key-path = ''", "ask.key-path"),
        )
        for setting, key in cases:
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, key):
                self.load(f"[ask]\n{setting}\n")
        with self.assertRaisesRegex(ValueError, r"\[ask\]"):
            self.load("ask = false\n")


if __name__ == "__main__":
    unittest.main()
