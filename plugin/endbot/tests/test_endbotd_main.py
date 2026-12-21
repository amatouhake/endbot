"""endbotd process entry-point behavior."""

import unittest
from unittest.mock import patch

from endbotd.__main__ import _configure_utf8_stdio


class Stream:
    def __init__(self):
        self.calls = []

    def reconfigure(self, **kwargs):
        self.calls.append(kwargs)


class EndbotdMainTests(unittest.TestCase):
    def test_standard_streams_are_reconfigured_as_utf8_with_replacement(self):
        stdout, stderr = Stream(), Stream()
        with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            _configure_utf8_stdio()
        expected = [{"encoding": "utf-8", "errors": "replace"}]
        self.assertEqual(stdout.calls, expected)
        self.assertEqual(stderr.calls, expected)


if __name__ == "__main__":
    unittest.main()
