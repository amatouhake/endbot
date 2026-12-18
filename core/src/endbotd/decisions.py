"""Small stdlib client for Google's Gemini Decisions API.

The API key is read from its file for every call so rotating it with the CLI
needs no endbotd restart. It is carried only in the ``x-goog-api-key`` request
header: errors deliberately contain fixed text and never quote the server or
the request.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/decisions"
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 1024 * 1024

_MESSAGES = {
    "no_key": "no Decisions API key is saved",
    "unauthorized": "the Decisions API key was rejected",
    "rate_limited": "the Decisions API rate limit or quota was reached",
    "bad_request": "the Decisions API request was refused",
    "unavailable": "the Decisions API is unavailable",
    "bad_response": "the Decisions API answered with an unexpected response",
}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect so request headers can never be copied to another host."""

    def redirect_request(self, _req, _fp, _code, _msg, _headers, _newurl):
        return None


class DecisionsError(RuntimeError):
    """A classified Decisions API failure; ``code`` is stable for callers."""

    def __init__(self, code: str) -> None:
        if code not in _MESSAGES:
            raise ValueError(f"unknown Decisions error code {code!r}")
        self.code = code
        super().__init__(_MESSAGES[code])


class DecisionsClient:
    """One API endpoint configuration; the key itself is never stored."""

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
            raise DecisionsError("no_key")
        return key

    @staticmethod
    def _http_error(code: int) -> DecisionsError:
        if code in (401, 403):
            return DecisionsError("unauthorized")
        if code == 429:
            return DecisionsError("rate_limited")
        if code in (400, 404, 413):
            return DecisionsError("bad_request")
        if 500 <= code <= 599:
            return DecisionsError("unavailable")
        return DecisionsError("bad_response")

    def decide(self, input_text: str, questions: dict) -> dict:
        """Return the response's ``answers`` object, or raise ``DecisionsError``."""

        key = self._key()
        if not isinstance(input_text, str) or not isinstance(questions, dict):
            raise DecisionsError("bad_request")
        try:
            body = json.dumps(
                {"model": self.model, "input": input_text, "questions": questions},
                separators=(",", ":"),
            ).encode("utf-8")
        except (TypeError, ValueError):
            raise DecisionsError("bad_request") from None
        if len(body) > MAX_REQUEST_BYTES:
            raise DecisionsError("bad_request")

        request = urllib.request.Request(self.endpoint, data=body, method="POST")
        request.add_header("x-goog-api-key", key)
        request.add_header("Content-Type", "application/json")
        try:
            opener = urllib.request.build_opener(_NoRedirectHandler())
            with opener.open(request, timeout=self.timeout) as response:
                status = response.status
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as error:
            error.close()
            raise self._http_error(error.code) from None
        except (OSError, http.client.HTTPException):
            raise DecisionsError("unavailable") from None

        if status != 200 or len(data) > MAX_RESPONSE_BYTES:
            raise DecisionsError("bad_response")
        try:
            document = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise DecisionsError("bad_response") from None
        if not isinstance(document, dict):
            raise DecisionsError("bad_response")
        answers = document.get("answers")
        if not isinstance(answers, dict):
            raise DecisionsError("bad_response")
        return answers
