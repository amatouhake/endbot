"""The generated tool table matches the runtime's protocol data and the pinned minecraft-data."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core/src"))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_tool_table as generator
from endbot_core import tool_table


class ToolTableTests(unittest.TestCase):
    def test_the_table_names_the_runtimes_protocol_data_and_the_pinned_minecraft_data(self):
        # Regenerate with scripts/generate_tool_table.py when either moves.
        self.assertEqual(tool_table.BEDROCK_DATA_VERSION, generator.runtime_game_version())
        lock = json.loads((ROOT / "runtime/package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(tool_table.MINECRAFT_DATA_VERSION, lock["packages"]["node_modules/minecraft-data"]["version"])

    def test_tool_tiers_keep_their_vanilla_speeds(self):
        pickaxe = tool_table.MATERIALS["mineable/pickaxe"]
        speeds = {tier: pickaxe[f"minecraft:{tier}_pickaxe"]
                  for tier in ("wooden", "stone", "copper", "iron", "diamond", "netherite", "golden")}
        self.assertEqual(speeds, {"wooden": 2, "stone": 4, "copper": 5, "iron": 6, "diamond": 8, "netherite": 9,
                                  "golden": 12})

    def test_every_entry_points_at_a_material_and_a_harvest_set_that_exist(self):
        for name, (hardness, material, harvest) in tool_table.BLOCKS.items():
            with self.subTest(block=name):
                self.assertGreaterEqual(hardness, 0)
                self.assertTrue(material is None or material in tool_table.MATERIALS)
                self.assertTrue(harvest is None or 0 <= harvest < len(tool_table.HARVEST))

    def test_representative_blocks(self):
        blocks = tool_table.BLOCKS
        self.assertEqual(blocks["minecraft:stone"][:2], (1.5, "mineable/pickaxe"))
        self.assertIsNone(blocks["minecraft:dirt"][2])  # a hand makes dirt drop
        self.assertEqual(tool_table.HARVEST[blocks["minecraft:obsidian"][2]],
                         {"minecraft:diamond_pickaxe", "minecraft:netherite_pickaxe"})
        for name in ("minecraft:bedrock", "minecraft:barrier", "minecraft:air"):
            self.assertNotIn(name, blocks)


if __name__ == "__main__":
    unittest.main()
