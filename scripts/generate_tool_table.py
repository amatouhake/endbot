#!/usr/bin/env python3
"""Generate the core's block and tool table for `hold best` and `destroy ... tool auto` from minecraft-data.

The table is committed; regenerate it whenever the runtime's protocol data (`gameVersion` in
`runtime/src/config.js`) or `runtime/package-lock.json`'s minecraft-data moves, as with the plugin's block table:

    python scripts/generate_tool_table.py
    python scripts/generate_tool_table.py --data path/to/minecraft-data/data

Without --data, the minecraft-data package installed under runtime/node_modules (`npm ci --prefix runtime`) is read.
`blocks.json`, `items.json` and `materials.json` are found through that package's `dataPaths.json` for the runtime's
Bedrock version, so materials may come from an earlier Bedrock version than the blocks, as minecraft-data ships them.
BDS does not tell a client how fast a block breaks, so these numbers are not checked against the server here:
docs/COMPATIBILITY.md says how to check a few of them in game when the locked BDS moves.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "core/src/endbot_core/tool_table.py"
DEFAULT_DATA = ROOT / "runtime/node_modules/minecraft-data/minecraft-data/data"
# Every tool a material names must be one of these, so a renamed or new kind of tool stops the generator.
TOOL_NAME = re.compile(r"(?:wooden|stone|copper|iron|golden|diamond|netherite)_(?:pickaxe|axe|shovel|hoe|sword)|shears")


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


def load(data: Path, bedrock: str) -> tuple[dict, dict]:
    paths = json.loads((data / "dataPaths.json").read_text(encoding="utf-8"))["bedrock"][bedrock]

    def read(kind):
        return json.loads((data / paths[kind] / f"{kind}.json").read_text(encoding="utf-8"))

    versions = {kind: paths[kind].removeprefix("bedrock/") for kind in ("blocks", "items", "materials")}
    return {"blocks": read("blocks"), "items": read("items"), "materials": read("materials")}, versions


def tables(source: dict) -> tuple[dict, list, dict]:
    items = {str(item["id"]): "minecraft:" + item["name"] for item in source["items"]}

    def tool(item_id: str) -> str:
        name = items.get(item_id)
        if name is None or not TOOL_NAME.fullmatch(name.removeprefix("minecraft:")):
            raise SystemExit(f"minecraft-data names item {item_id} ({name}) as a tool; check the data before using it")
        return name

    materials = {material: {tool(item_id): speed for item_id, speed in sorted(speeds.items(), key=lambda pair: tool(pair[0]))}
                 for material, speeds in sorted(source["materials"].items()) if speeds}
    harvest: list[frozenset] = []
    blocks = {}
    for block in sorted(source["blocks"], key=lambda entry: entry["name"]):
        if not block.get("diggable"):
            continue  # UNBREAKABLE in the plugin's block table; nothing to choose
        hardness = block.get("hardness")
        if not isinstance(hardness, (int, float)) or hardness < 0:
            raise SystemExit(f"{block['name']} is diggable with hardness {hardness!r}")
        material = block.get("material", "default")
        if material not in source["materials"]:
            raise SystemExit(f"{block['name']} names unknown material {material}")
        index = None
        if block.get("harvestTools"):
            needed = frozenset(tool(item_id) for item_id in block["harvestTools"])
            if needed not in harvest:
                harvest.append(needed)
            index = harvest.index(needed)
        blocks["minecraft:" + block["name"]] = (hardness, material if material in materials else None, index)
    return materials, harvest, blocks


def render(materials: dict, harvest: list, blocks: dict, release: str, versions: dict) -> str:
    material_lines = "".join(
        f"    {material!r}: {{\n" + "".join(f"        {name!r}: {speed!r},\n" for name, speed in speeds.items()) + "    },\n"
        for material, speeds in materials.items()
    )
    harvest_lines = "".join(
        "    frozenset({\n" + "".join(f"        {name!r},\n" for name in sorted(names)) + "    }),\n" for names in harvest
    )
    block_lines = "".join(f"    {name!r}: {entry!r},\n" for name, entry in blocks.items())
    return f'''"""Block hardness and tool speeds from minecraft-data {release}. Generated; do not edit.

Blocks and items are Bedrock {versions["blocks"]}, tool speeds Bedrock {versions["materials"]}.
Regenerate with `python scripts/generate_tool_table.py` (see that script).
"""

MINECRAFT_DATA_VERSION = {release!r}
BEDROCK_DATA_VERSION = {versions["blocks"]!r}
MATERIALS_DATA_VERSION = {versions["materials"]!r}

# How much faster each tool breaks a block of the material than a hand: 2 wooden, 4 stone, 5 copper, 6 iron,
# 8 diamond, 9 netherite, 12 golden; 1.5 for a sword on plants, 15 for shears on leaves or a cobweb.
# Efficiency adds level squared plus one to a tool listed here. A material missing here gains from no tool.
MATERIALS = {{
{material_lines}}}

# Where only some tools make a block drop anything, the set of those tools; BLOCKS names one by its index.
HARVEST = (
{harvest_lines})

# Every block a player can break in Survival: (hardness, material in MATERIALS or None, index in HARVEST or None).
# None for HARVEST means any item, or none, makes it drop.
BLOCKS = {{
{block_lines}}}
'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, help="a minecraft-data `data` directory (holding dataPaths.json)")
    arguments = parser.parse_args()
    bedrock, release = runtime_game_version(), pinned_minecraft_data()
    source, versions = load(arguments.data or DEFAULT_DATA, bedrock)
    if versions["blocks"] != bedrock:
        raise SystemExit(f"minecraft-data has no Bedrock {bedrock} blocks (it names {versions['blocks']})")
    materials, harvest, blocks = tables(source)
    OUTPUT.write_text(render(materials, harvest, blocks, release, versions), encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)} ({len(blocks)} blocks, Bedrock {bedrock}, minecraft-data {release})")


if __name__ == "__main__":
    main()
