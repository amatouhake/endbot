"""The stdlib Gemini generateContent client against a loopback HTTP server."""

from __future__ import annotations

import http.server
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from endbotd.llm import DEFAULT_ENDPOINT, MAX_RESPONSE_BYTES, LlmClient, LlmError

KEY = "test-generate-content-key-that-must-never-leak"
CONTENTS = [{"role": "user", "parts": [{"text": "plan"}]}]
ANSWER = {"steps": ["come"], "note": "coming"}


class QuietServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, _request, _client_address) -> None:
        pass


class GenerateHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.requests.append({"path": self.path, "headers": dict(self.headers.items()), "body": body})
        behavior = self.server.behavior
        if behavior.get("delay"):
            time.sleep(behavior["delay"])
        payload = behavior.get("payload")
        if payload == "request-headers":
            payload = json.dumps(dict(self.headers.items())).encode("utf-8")
        elif payload is None:
            payload = json.dumps({
                "candidates": [{"content": {"parts": [
                    {"text": "{\"before\":", "thought": True},
                    {"text": json.dumps(ANSWER)},
                ]}}],
            }).encode("utf-8")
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


class GetRecordingHandler(GenerateHandler):
    def do_GET(self) -> None:
        self.do_POST()


class LlmClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.key_path = self.root / "ask-api-key"
        self.key_path.write_text(KEY + "\n", encoding="utf-8")
        self.server = QuietServer(("127.0.0.1", 0), GenerateHandler)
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
        return f"http://{host}:{port}/v1beta/models"

    def client(self, model: str = "gemini-3.5-flash-lite", *, timeout: float = 2.0) -> LlmClient:
        return LlmClient(self.key_path, model, timeout, endpoint=self.endpoint)

    def generate(self, contents=None, *, model: str = "gemini-3.5-flash-lite") -> str:
        return self.client(model).generate(CONTENTS if contents is None else contents)

    def assert_error(self, code: str, function, *args) -> LlmError:
        with self.assertRaises(LlmError) as raised:
            function(*args)
        self.assertEqual(raised.exception.code, code)
        return raised.exception

    def assert_key_not_in_error(self, error: LlmError) -> None:
        text = "\n".join((str(error), repr(error), " ".join(str(part) for part in error.args)))
        self.assertNotIn(KEY, text)

    def test_success_posts_bounded_json_and_joins_non_thought_text_parts(self) -> None:
        self.assertEqual(self.generate(), json.dumps(ANSWER))
        self.assertEqual(len(self.server.requests), 1)
        request = self.server.requests[0]
        self.assertEqual(request["path"], "/v1beta/models/gemini-3.5-flash-lite:generateContent")
        headers = {name.lower(): value for name, value in request["headers"].items()}
        self.assertEqual(headers["x-goog-api-key"], KEY)
        self.assertEqual(headers["content-type"], "application/json")
        body = json.loads(request["body"])
        self.assertEqual(body["contents"], CONTENTS)
        generation = body["generationConfig"]
        self.assertEqual(generation["temperature"], 0.2)
        self.assertEqual(generation["responseMimeType"], "application/json")
        schema = generation["responseSchema"]
        self.assertEqual(set(schema["properties"]), {"steps", "note", "refuse", "ask"})
        self.assertEqual(schema["propertyOrdering"], ["steps", "note", "refuse", "ask"])

    def test_gemma_requests_carry_no_response_mime_type_or_schema(self) -> None:
        self.generate(model="gemma-3-12b-it")
        generation = json.loads(self.server.requests[0]["body"])["generationConfig"]
        self.assertEqual(generation, {"temperature": 0.2})

    def test_multi_turn_contents_are_sent_unchanged(self) -> None:
        contents = [
            *CONTENTS,
            {"role": "model", "parts": [{"text": "first answer"}]},
            {"role": "user", "parts": [{"text": "correct it"}]},
        ]
        self.generate(contents)
        self.assertEqual(json.loads(self.server.requests[0]["body"])["contents"], contents)

    def test_the_default_endpoint_is_the_generative_language_models_endpoint(self) -> None:
        self.assertEqual(DEFAULT_ENDPOINT, "https://generativelanguage.googleapis.com/v1beta/models")

    def test_the_key_is_read_again_on_every_call(self) -> None:
        self.generate()
        second = "second-generate-content-key-that-must-never-leak"
        self.key_path.write_text(second + "\n", encoding="utf-8")
        self.generate()
        keys = [
            {name.lower(): value for name, value in request["headers"].items()}["x-goog-api-key"]
            for request in self.server.requests
        ]
        self.assertEqual(keys, [KEY, second])

    def test_a_missing_or_empty_key_file_is_no_key_and_nothing_is_sent(self) -> None:
        self.key_path.unlink()
        error = self.assert_error("no_key", self.generate)
        self.assert_key_not_in_error(error)
        self.key_path.write_text(" \n\t", encoding="utf-8")
        self.assert_error("no_key", self.generate)
        self.assertEqual(self.server.requests, [])

    def test_a_redirect_is_bad_response_and_nothing_reaches_its_target(self) -> None:
        target = QuietServer(("127.0.0.1", 0), GetRecordingHandler)
        target.behavior = {}
        target.requests = []
        target_thread = threading.Thread(target=target.serve_forever, daemon=True)
        target_thread.start()
        try:
            host, port = target.server_address[:2]
            self.server.behavior = {"status": 302, "redirect_to": f"http://{host}:{port}/target", "payload": b""}
            error = self.assert_error("bad_response", self.generate)
            self.assert_key_not_in_error(error)
            self.assertEqual(target.requests, [])
        finally:
            target.shutdown()
            target.server_close()
            target_thread.join(timeout=3)

    def test_http_statuses_map_to_their_fixed_error_codes_without_echoing_details(self) -> None:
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
                error = self.assert_error(code, self.generate)
                self.assertNotIn("server detail", str(error))
                self.assert_key_not_in_error(error)

    def test_a_quota_response_is_rate_limited_even_when_its_status_is_403(self) -> None:
        payload = json.dumps({"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota details"}})
        self.server.behavior = {"status": 403, "payload": payload}
        error = self.assert_error("rate_limited", self.generate)
        self.assertNotIn("quota details", str(error))
        self.assert_key_not_in_error(error)

    def test_an_http_error_body_echoing_the_key_never_reaches_the_error_text(self) -> None:
        self.server.behavior = {"status": 500, "payload": "request-headers"}
        error = self.assert_error("unavailable", self.generate)
        self.assert_key_not_in_error(error)

    def test_a_timeout_is_unavailable(self) -> None:
        self.server.behavior = {"delay": 0.5}
        error = self.assert_error("unavailable", self.client(timeout=0.05).generate, CONTENTS)
        self.assert_key_not_in_error(error)

    def test_an_oversized_or_malformed_response_is_bad_response(self) -> None:
        payloads = (
            b"x" * (MAX_RESPONSE_BYTES + 1),
            b"not json",
            json.dumps({}).encode("utf-8"),
            json.dumps({"candidates": []}).encode("utf-8"),
            json.dumps({"candidates": [{"content": {"parts": []}}]}).encode("utf-8"),
            json.dumps({"candidates": [{"content": {"parts": [{"text": "hidden", "thought": True}]}}]}).encode("utf-8"),
            ("[" * 2000 + "]" * 2000).encode("utf-8"),
        )
        for payload in payloads:
            with self.subTest(length=len(payload)):
                self.server.behavior = {"payload": payload}
                error = self.assert_error("bad_response", self.generate)
                self.assert_key_not_in_error(error)

    def test_malformed_or_oversized_contents_are_bad_request_before_anything_is_sent(self) -> None:
        malformed = (
            {},
            [],
            [{"role": "user"}],
            [{"role": "user", "parts": [{"text": object()}]}],
        )
        for contents in malformed:
            with self.subTest(contents=type(contents)):
                self.assert_error("bad_request", self.generate, contents)
        self.assert_error("bad_request", self.generate, [{"role": "user", "parts": [{"text": "x" * 70000}]}])
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
