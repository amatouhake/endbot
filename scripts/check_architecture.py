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


if __name__ == "__main__":
    try:
        check_protocol_pin(ROOT)
    except ValueError as error:
        raise SystemExit(str(error)) from error
