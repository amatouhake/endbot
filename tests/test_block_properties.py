"""The generated block table matches the runtime's protocol data and the pinned minecraft-data (BOT-028, BOT-030)."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugin/endbot/src"))
sys.path.insert(0, str(ROOT / "scripts"))

import generate_block_properties as generator
from endstone_endbot import block_properties


class BlockPropertiesTests(unittest.TestCase):
    def test_the_table_names_the_runtimes_protocol_data_and_the_pinned_minecraft_data(self):
        # Regenerate with scripts/generate_block_properties.py when either moves.
        self.assertEqual(block_properties.BEDROCK_DATA_VERSION, generator.runtime_game_version())
        lock = json.loads((ROOT / "runtime/package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual(block_properties.MINECRAFT_DATA_VERSION,
                         lock["packages"]["node_modules/minecraft-data"]["version"])

    def test_representative_blocks_fall_on_the_agreed_side(self):
        see, through, unbreakable = (block_properties.SEE_THROUGH, block_properties.NO_COLLISION,
                                     block_properties.UNBREAKABLE)
        for name in ("oak_leaves", "glass", "ice", "oak_slab", "oak_stairs", "oak_fence", "glass_pane", "iron_bars",
                     "cobblestone_wall", "short_grass", "torch"):
            self.assertIn(f"minecraft:{name}", see, name)
        for name in ("stone", "oak_log", "dirt", "diamond_ore", "bedrock"):
            self.assertNotIn(f"minecraft:{name}", see, name)
        for name in ("short_grass", "tall_grass", "torch", "snow_layer", "redstone_wire", "lever"):
            self.assertIn(f"minecraft:{name}", through, name)
        for name in ("oak_leaves", "glass", "oak_slab", "oak_fence", "stone"):
            self.assertNotIn(f"minecraft:{name}", through, name)
        for name in ("bedrock", "barrier", "end_portal_frame", "command_block"):
            self.assertIn(f"minecraft:{name}", unbreakable, name)
        self.assertNotIn("minecraft:obsidian", unbreakable)

    def test_a_strike_passes_partial_shapes_and_stops_at_blocks_that_fill_their_cell(self):
        partial = block_properties.PARTIAL_SHAPE
        for name in ("oak_slab", "oak_stairs", "oak_fence", "fence_gate", "cobblestone_wall", "iron_door",
                     "trapdoor", "glass_pane", "iron_bars", "anvil", "cauldron", "hopper"):
            self.assertIn(f"minecraft:{name}", partial, name)
        # Full cubes, see-through ones too, and blocks that nearly fill their cell.
        for name in ("stone", "glass", "oak_leaves", "ice", "barrier", "chest", "farmland", "soul_sand", "mud",
                     "cactus", "honey_block", "grass_path", "oak_double_slab"):
            self.assertNotIn(f"minecraft:{name}", partial, name)
        # Nothing to collide with is NO_COLLISION's side, not a partial shape.
        for name in ("air", "water", "short_grass", "torch"):
            self.assertNotIn(f"minecraft:{name}", partial, name)

    def test_a_state_fills_its_cell_only_with_the_whole_footprint_and_most_of_the_height(self):
        self.assertTrue(generator.fills_cell([[0, 0, 0, 1, 1, 1]]))
        self.assertTrue(generator.fills_cell([[0.025, 0, 0.025, 0.975, 0.95, 0.975]]))  # a chest
        self.assertTrue(generator.fills_cell([[0, 0, 0, 1, 0.875, 1]]))  # soul sand
        self.assertFalse(generator.fills_cell([[0, 0, 0, 1, 0.5, 1]]))  # a slab
        self.assertFalse(generator.fills_cell([[0, 0.5, 0, 1, 1, 1]]))  # a top slab
        self.assertFalse(generator.fills_cell([[0.375, 0, 0.375, 0.625, 1.5, 0.625]]))  # a fence post
        self.assertFalse(generator.fills_cell([]))

    def test_a_block_the_shapes_do_not_name_is_not_a_partial_shape(self):
        collisions = {"blocks": {"known": [1]}, "shapes": {"1": [[0, 0, 0, 1, 0.5, 1]]}}
        self.assertEqual(generator.partial_shapes([{"name": "known"}, {"name": "unknown"}], collisions), {"known"})


if __name__ == "__main__":
    unittest.main()
