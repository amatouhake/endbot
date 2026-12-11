#!/usr/bin/env python3
"""Generate the plugin's block sight/aim/strike/break table from minecraft-data (BOT-028, BOT-030, #306 B3).

The table is committed; regenerate it whenever the runtime's protocol data (`gameVersion` in
`runtime/src/config.js`) or `runtime/package-lock.json`'s minecraft-data moves:

    python scripts/generate_block_properties.py
    python scripts/generate_block_properties.py --blocks path/to/bedrock/<version>/blocks.json

Without --blocks, the minecraft-data package installed under runtime/node_modules (`npm ci --prefix runtime`)
is read. `blockCollisionShapes.json` is read from the same directory as `blocks.json`. `tests/test_block_properties.py` checks that the committed table names the runtime's protocol data version
and the pinned minecraft-data release. That is the locked BDS version, or an earlier one with the same protocol when
minecraft-data has no data for the locked BDS yet (BDS 1.26.65 uses the 1.26.60 data, protocol 2225).
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "plugin/endbot/src/endstone_endbot/block_properties.py"


def runtime_game_version() -> str:
    """The minecraft-data Bedrock version the runtime speaks by default (`gameVersion`)."""
    text = (ROOT / "runtime/src/config.js").read_text(encoding="utf-8")
    match = re.search(r"gameVersion: value\.gameVersion \?\? '([0-9.]+)'", text)
    if match is None:
        raise SystemExit("runtime/src/config.js has no default gameVersion")
    return match.group(1)


def pinned_minecraft_data() -> str:
    packages = json.loads((ROOT / "runtime/package-lock.json").read_text(encoding="utf-8"))["packages"]
    return packages["node_modules/minecraft-data"]["version"]


# A collision box that fills its cell for a strike: the whole footprint, from the floor to at least this high.
# Chests, farmland, soul sand, mud, cactus and honey are a little smaller than a cube and still stop a hit.
FILL_EDGE = 0.07
FILL_HEIGHT = 0.8


def fills_cell(shape: list[list[float]]) -> bool:
    """One of a state's collision boxes covers nearly the whole cell."""
    return any(box[0] <= FILL_EDGE and box[2] <= FILL_EDGE and box[3] >= 1 - FILL_EDGE and box[5] >= 1 - FILL_EDGE
               and box[1] <= 0.01 and box[4] >= FILL_HEIGHT for box in shape)


def partial_shapes(blocks: list[dict], collisions: dict) -> set[str]:
    """Blocks with a collision box that leaves part of the cell open in at least one state: slabs, stairs,
    fences, walls, doors, panes. A block the shapes do not name is left out, so it stops a strike."""
    partial = set()
    for block in blocks:
        entry = collisions["blocks"].get(block["name"])
        if entry is None:
            continue
        shapes = [collisions["shapes"][str(index)] for index in (entry if isinstance(entry, list) else [entry])]
        if any(shapes) and not all(fills_cell(shape) for shape in shapes):
            partial.add(block["name"])
    return partial


def render(blocks: list[dict], bedrock: str, release: str, collisions: dict) -> str:
    partial = partial_shapes(blocks, collisions)

    def names(predicate):
        selected = sorted("minecraft:" + block["name"] for block in blocks if predicate(block))
        return "frozenset({\n" + "".join(f"    {name!r},\n" for name in selected) + "})"

    return f'''"""Block properties from minecraft-data {release}, Bedrock {bedrock}. Generated; do not edit.

Regenerate with `python scripts/generate_block_properties.py` (see that script).
"""

MINECRAFT_DATA_VERSION = {release!r}
BEDROCK_DATA_VERSION = {bedrock!r}

# Light passes (`transparent`): air, liquids, plants, leaves, glass, ice and partial shapes such as slabs, stairs,
# fences, walls, panes and bars. A player sees the blocks around them, so `blocks` lists what touches them.
SEE_THROUGH = {names(lambda block: block.get("transparent"))}

# No collision box (`boundingBox: empty`): air, liquids, plants, torches, rails, buttons, signs, snow layers.
# An explicitly named target is aimed at through them.
NO_COLLISION = {names(lambda block: block.get("boundingBox") == "empty")}

# A collision box that leaves part of the cell open in at least one state (`blockCollisionShapes`): slabs, stairs,
# fences, walls, doors, trapdoors, panes, bars. A strike at an entity passes them; glass, leaves, ice and blocks that
# nearly fill their cell (chests, farmland, soul sand, mud) are not here, so they stop it.
PARTIAL_SHAPE = {names(lambda block: block["name"] in partial)}

# Not diggable in Survival (`diggable: false`): bedrock, barriers, portals, command blocks, air and liquids.
UNBREAKABLE = {names(lambda block: not block.get("diggable"))}
'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--blocks", type=Path, help="a minecraft-data bedrock/<version>/blocks.json")
    arguments = parser.parse_args()
    bedrock, release = runtime_game_version(), pinned_minecraft_data()
    path = arguments.blocks or (ROOT / "runtime/node_modules/minecraft-data/minecraft-data/data/bedrock"
                                / bedrock / "blocks.json")
    blocks = json.loads(path.read_text(encoding="utf-8"))
    collisions = json.loads(path.with_name("blockCollisionShapes.json").read_text(encoding="utf-8"))
    OUTPUT.write_text(render(blocks, bedrock, release, collisions), encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({len(blocks)} blocks, Bedrock {bedrock}, minecraft-data {release})")


if __name__ == "__main__":
    main()
