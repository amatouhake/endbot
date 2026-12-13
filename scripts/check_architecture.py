"""Check the runtime dependency pin documented in the architecture guide."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check_protocol_pin(root: Path) -> None:
    package = json.loads((root / "runtime/package.json").read_text(encoding="utf-8"))
    expected = package["dependencies"]["bedrock-protocol"]
    architecture = (root / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`bedrock-protocol@([^`\s]+)`", architecture))
    if documented != {expected}:
        raise ValueError(
            f"docs/ARCHITECTURE.md must document `bedrock-protocol@{expected}` from runtime/package.json; "
            f"found {', '.join(sorted(documented)) or 'no pin'}"
        )


def check_input_channels(root: Path) -> None:
    expected = json.loads((root / "core/src/endbot_core/operations.json").read_text(encoding="utf-8"))["inputChannels"]
    actions = (root / "runtime/src/actions.js").read_text(encoding="utf-8")
    exported = re.search(r"export\s+const\s+INPUT_CHANNELS\s*=\s*\[([^\]]*)\]", actions)
    actual = re.findall(r"['\"]([a-z]+)['\"]", exported.group(1)) if exported else []
    if actual != expected:
        raise ValueError(
            "runtime/src/actions.js INPUT_CHANNELS must equal core/src/endbot_core/operations.json inputChannels; "
            f"found {actual or 'no exported list'}, expected {expected}"
        )


if __name__ == "__main__":
    try:
        check_protocol_pin(ROOT)
        check_input_channels(ROOT)
    except ValueError as error:
        raise SystemExit(str(error)) from error
