"""Small stdlib Gemini ``generateContent`` client for the ``/botask`` planning mode.

The API key is read from its file for every call so rotating it with the CLI needs no endbotd
restart. It is carried only in the ``x-goog-api-key`` request header: errors deliberately contain
fixed text and never quote the server or the request.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024

_MESSAGES = {
    "no_key": "no Gemini API key is saved",
    "unauthorized": "the Gemini API key was rejected",
    "rate_limited": "the Gemini API rate limit or quota was reached",
    "bad_request": "the Gemini API request was refused",
    "unavailable": "the Gemini API is unavailable",
    "bad_response": "the Gemini API answered with an unexpected response",
}

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "steps": {"type": "ARRAY", "items": {"type": "STRING"}},
        "note": {"type": "STRING"},
        "refuse": {"type": "STRING"},
        "ask": {"type": "STRING"},
    },
    # The prompt's order. Without it the model left the note out or wrote it as one more step.
    "propertyOrdering": ["steps", "note", "refuse", "ask"],
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so request headers can never be copied to another host."""

    def redirect_request(self, _req, _fp, _code, _msg, _headers, _newurl):
        return None


class LlmError(RuntimeError):
    """A classified Gemini API failure; ``code`` is stable for callers."""

    def __init__(self, code: str) -> None:
        if code not in _MESSAGES:
            raise ValueError(f"unknown Gemini error code {code!r}")
        self.code = code
        super().__init__(_MESSAGES[code])


class LlmClient:
    """One Gemini endpoint configuration; the key itself is never stored."""

    def __init__(self, key_path: Path, model: str, timeout: float, *, endpoint: str = DEFAULT_ENDPOINT) -> None:
        self.key_path = Path(key_path)
        self.model = model
        self.timeout = timeout
        self.endpoint = endpoint

    def _key(self) -> str:
        try:
            key = self.key_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            key = ""
        if not key:
            raise LlmError("no_key")
        return key

    @staticmethod
    def _http_error(code: int, detail: bytes = b"") -> LlmError:
        quota = b"quota" in detail or b"resource_exhausted" in detail
        if code == 429 or (code in (400, 403) and quota):
            return LlmError("rate_limited")
        if code in (401, 403):
            return LlmError("unauthorized")
        if code in (400, 404, 413):
            return LlmError("bad_request")
        if 500 <= code <= 599:
            return LlmError("unavailable")
        return LlmError("bad_response")

    def _url(self) -> str:
        return f"{self.endpoint.rstrip('/')}/{self.model}:generateContent"

    @staticmethod
    def _valid_contents(contents: object) -> bool:
        if not isinstance(contents, list) or not contents:
            return False
        for content in contents:
            if not isinstance(content, dict) or not isinstance(content.get("role"), str):
                return False
            parts = content.get("parts")
            if (not isinstance(parts, list) or not parts
                    or any(not isinstance(part, dict) or not isinstance(part.get("text"), str) for part in parts)):
                return False
        return True

    def _body(self, contents: list[dict]) -> bytes:
        if not self._valid_contents(contents):
            raise LlmError("bad_request")
        generation = {"temperature": 0.2}
        if not self.model.startswith("gemma-"):
            generation["responseMimeType"] = "application/json"
            generation["responseSchema"] = RESPONSE_SCHEMA
        try:
            body = json.dumps(
                {"contents": contents, "generationConfig": generation},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError):
            raise LlmError("bad_request") from None
        if len(body) > MAX_REQUEST_BYTES:
            raise LlmError("bad_request")
        return body

    def generate(self, contents: list[dict]) -> str:
        """Return the answer text of the first candidate's non-thought parts, or raise ``LlmError``."""

        key = self._key()
        body = self._body(contents)
        request = urllib.request.Request(self._url(), data=body, method="POST")
        request.add_header("x-goog-api-key", key)
        request.add_header("Content-Type", "application/json")
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=self.timeout) as response:
                status = response.status
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            try:
                detail = error.read(4096).lower()
            except OSError:
                detail = b""
            finally:
                error.close()
            raise self._http_error(error.code, detail) from None
        except (OSError, http.client.HTTPException):
            raise LlmError("unavailable") from None

        if status != 200 or len(data) > MAX_RESPONSE_BYTES:
            raise LlmError("bad_response")
        try:
            document = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            raise LlmError("bad_response") from None
        if not isinstance(document, dict):
            raise LlmError("bad_response")
        candidates = document.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            raise LlmError("bad_response")
        content = candidates[0].get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list):
            raise LlmError("bad_response")
        texts = []
        for part in parts:
            if not isinstance(part, dict) or part.get("thought") is True:
                continue
            text = part.get("text")
            if isinstance(text, str):
                texts.append(text)
        if not texts:
            raise LlmError("bad_response")
        return "".join(texts)
