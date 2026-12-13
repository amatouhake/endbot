import json
import tempfile
import unittest
from pathlib import Path

from scripts.check_architecture import ROOT, check_input_channels, check_protocol_pin


class CheckArchitectureTests(unittest.TestCase):
    def test_repository_pin(self):
        check_protocol_pin(ROOT)
        check_input_channels(ROOT)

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

    def test_matching_input_channel_lists_pass_and_different_lists_fail(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "core/src/endbot_core").mkdir(parents=True)
            (root / "runtime/src").mkdir(parents=True)
            channels = ["move", "jump", "attack", "use", "interact", "sprint", "sneak", "mine"]

            def write(registry_channels, runtime_channels):
                (root / "core/src/endbot_core/operations.json").write_text(
                    json.dumps({"inputChannels": registry_channels}), encoding="utf-8"
                )
                exported = ", ".join(f"'{channel}'" for channel in runtime_channels)
                (root / "runtime/src/actions.js").write_text(
                    f"export const INPUT_CHANNELS = [{exported}]\n", encoding="utf-8"
                )

            write(channels, channels)
            check_input_channels(root)
            write(channels, channels[:-1])
            with self.assertRaisesRegex(ValueError, "INPUT_CHANNELS must equal"):
                check_input_channels(root)
            (root / "runtime/src/actions.js").write_text("const INPUT_CHANNELS = []\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "INPUT_CHANNELS must equal"):
                check_input_channels(root)
