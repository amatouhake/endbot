import json
import tempfile
import unittest
from pathlib import Path

from scripts.check_architecture import ROOT, check_protocol_pin


class CheckArchitectureTests(unittest.TestCase):
    def test_repository_pin(self):
        check_protocol_pin(ROOT)

    def test_missing_stale_or_conflicting_pins_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime").mkdir()
            (root / "runtime/package.json").write_text(
                json.dumps({"dependencies": {"bedrock-protocol": "3.2.1"}}), encoding="utf-8"
            )
            (root / "docs").mkdir()
            for content in ("no pin", "`bedrock-protocol@3.2.0`",
                            "`bedrock-protocol@3.2.1` and `bedrock-protocol@3.2.0`"):
                with self.subTest(content=content):
                    (root / "docs/ARCHITECTURE.md").write_text(content, encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, r"must document `bedrock-protocol@3\.2\.1`"):
                        check_protocol_pin(root)
