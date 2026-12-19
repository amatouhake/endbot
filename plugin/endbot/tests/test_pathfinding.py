"""Pure block-grid path search: movement rules, safety margins, statuses, and speed."""

import time
import unittest

from endbot_core.pathfinding import HAZARD, LIQUID, OPEN, SOLID, TALL_SOLID, UNKNOWN, Terrain, find_path, simplify

CHARS = {".": OPEN, "#": SOLID, "!": HAZARD, "~": LIQUID, "?": UNKNOWN,
         "F": TALL_SOLID, "W": TALL_SOLID}
HORIZONTAL = ((1, 0), (-1, 0), (0, 1), (0, -1))


def build_terrain(*layers: str, origin=(0, 0, 0)) -> Terrain:
    """Build a Terrain from layers ordered upward, rows ordered by z and characters by x."""
    if not layers:
        raise ValueError("at least one layer is required")
    drawn = []
    width = depth = None
    for layer in layers:
        rows = [row.strip() for row in layer.strip().splitlines() if row.strip()]
        if not rows:
            raise ValueError("empty layer")
        if width is None:
            width = len(rows[0])
            depth = len(rows)
        if len(rows) != depth or any(len(row) != width for row in rows):
            raise ValueError("layers must be rectangular and equally sized")
        drawn.append(rows)

    cells = bytearray()
    for rows in drawn:
        for row in rows:
            for char in row:
                if char not in CHARS:
                    raise ValueError(f"unknown terrain character {char!r}")
                cells.append(CHARS[char])
    return Terrain(origin, (width, len(drawn), depth), bytes(cells))


def flat_terrain(width: int, depth: int) -> Terrain:
    floor = "\n".join("#" * width for _ in range(depth))
    open_layer = "\n".join("." * width for _ in range(depth))
    return build_terrain(floor, open_layer, open_layer)


class TerrainTests(unittest.TestCase):
    def test_index_order_origin_and_unknown_outside_the_box(self):
        cells = bytes([0, 1, 2, 3, 4, 0, 1, 2])
        terrain = Terrain((10, 60, 20), (2, 2, 2), cells)
        self.assertEqual(terrain.at(11, 60, 21), 3)  # (y * dz + z) * dx + x == 3
        self.assertEqual(terrain.at(10, 61, 20), 4)
        self.assertEqual(terrain.at(9, 60, 20), UNKNOWN)
        self.assertEqual(terrain.at(10, 62, 20), UNKNOWN)

    def test_size_and_cell_count_are_validated(self):
        with self.assertRaises(ValueError):
            Terrain((0, 0, 0), (0, 1, 1), b"\0")
        with self.assertRaises(ValueError):
            Terrain((0, 0, 0), (1, 130, 1), bytes(130))
        with self.assertRaises(ValueError):
            Terrain((0, 0, 0), (2, 1, 1), b"\0")


class PathfindingTests(unittest.TestCase):
    def test_flat_walk(self):
        terrain = flat_terrain(5, 1)
        result = find_path(terrain, (0, 1, 0), (4, 1, 0))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path, tuple((x, 1, 0) for x in range(5)))
        self.assertEqual(result.cost, 20)

    def test_wall_detour(self):
        terrain = build_terrain(
            """
            #####
            #####
            #####
            """,
            """
            ..#..
            ..#..
            .....
            """,
            """
            ..#..
            ..#..
            .....
            """,
            """
            .....
            .....
            .....
            """,
        )
        result = find_path(terrain, (0, 1, 0), (4, 1, 0))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.cost, 40)
        self.assertTrue(all(z == 2 for x, _, z in result.path if x == 2))

    def test_a_one_block_fence_or_wall_is_a_detour_not_a_step_up(self):
        for block in ("F", "W"):
            with self.subTest(block=block):
                terrain = build_terrain(
                    """
                    #####
                    #####
                    #####
                    """,
                    f"""
                    .....
                    ..{block}..
                    .....
                    """,
                    """
                    .....
                    .....
                    .....
                    """,
                    """
                    .....
                    .....
                    .....
                    """,
                )
                result = find_path(terrain, (0, 1, 1), (4, 1, 1))
                self.assertEqual(result.status, "found")
                self.assertEqual(result.cost, 30)
                self.assertNotIn((2, 1, 1), result.path)
                self.assertNotIn((2, 2, 1), result.path)

    def test_a_full_fence_or_wall_line_has_no_path(self):
        for block in ("F", "W"):
            with self.subTest(block=block):
                rows = "\n".join(f"..{block}.." for _ in range(3))
                open_rows = "\n".join("....." for _ in range(3))
                terrain = build_terrain(
                    "\n".join("#####" for _ in range(3)), rows, open_rows, open_rows,
                )
                result = find_path(terrain, (0, 1, 1), (4, 1, 1))
                self.assertEqual(result.status, "no_path")

    def test_a_tall_solid_is_not_a_drop_landing(self):
        terrain = build_terrain(
            """
            ####
            """,
            """
            #F..
            """,
            """
            #...
            """,
            """
            ....
            """,
            """
            ....
            """,
        )
        result = find_path(terrain, (0, 3, 0), (3, 1, 0))
        self.assertEqual(result.status, "no_path")

    def test_one_block_step_up(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            ..###
            """,
            """
            .....
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 1, 0), (4, 2, 0))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path, ((0, 1, 0), (1, 1, 0), (2, 2, 0), (3, 2, 0), (4, 2, 0)))
        self.assertEqual(result.cost, 25)

    def test_two_block_wall_cannot_be_climbed(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            ..#..
            """,
            """
            ..#..
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 1, 0), (4, 1, 0))
        self.assertEqual(result.status, "no_path")
        self.assertEqual(result.path, ())

    def test_drop_of_three_is_allowed(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            .....
            """,
            """
            .....
            """,
            """
            ##...
            """,
            """
            .....
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 4, 0), (4, 1, 0))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path, ((0, 4, 0), (1, 4, 0), (2, 1, 0), (3, 1, 0), (4, 1, 0)))
        self.assertEqual(result.cost, 26)

    def test_drop_of_four_is_refused(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            .....
            """,
            """
            .....
            """,
            """
            .....
            """,
            """
            ##...
            """,
            """
            .....
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 5, 0), (4, 1, 0))
        self.assertEqual(result.status, "no_path")

    def test_low_ceiling_leaves_no_head_room_for_step_up(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            ..###
            """,
            """
            .....
            """,
            """
            .#...
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 1, 0), (4, 2, 0))
        self.assertEqual(result.status, "no_path")

    def test_lava_detour_respects_the_horizontal_hazard_margin(self):
        terrain = build_terrain(
            """
            #########
            #########
            #########
            #########
            #########
            """,
            """
            .........
            .........
            ..!!.!!..
            .........
            .........
            """,
            """
            .........
            .........
            .........
            .........
            .........
            """,
        )
        result = find_path(terrain, (4, 1, 0), (4, 1, 4))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.cost, 60)
        self.assertNotIn((4, 1, 2), result.path)
        for x, y, z in result.path:
            for level in (y - 1, y, y + 1):
                for dx, dz in HORIZONTAL:
                    self.assertNotEqual(terrain.at(x + dx, level, z + dz), HAZARD)

    def test_water_is_blocked(self):
        terrain = build_terrain(
            """
            #####
            """,
            """
            ..~..
            """,
            """
            .....
            """,
        )
        result = find_path(terrain, (0, 1, 0), (4, 1, 0))
        self.assertEqual(result.status, "no_path")

    def test_goal_radius_accepts_the_nearest_standable_cell(self):
        terrain = flat_terrain(7, 5)
        result = find_path(terrain, (0, 1, 2), (6, 1, 2), goal_radius=2)
        self.assertEqual(result.status, "found")
        self.assertEqual(result.cost, 20)
        self.assertEqual(result.path[-1], (4, 1, 2))

    def test_goal_radius_can_reach_an_unstandable_target_block(self):
        terrain = build_terrain(
            """
            #######
            #######
            #######
            """,
            """
            .......
            ......#
            .......
            """,
            """
            .......
            .......
            .......
            """,
        )
        result = find_path(terrain, (0, 1, 1), (6, 1, 1), goal_radius=1)
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path[-1], (5, 1, 1))
        self.assertEqual(result.cost, 25)

    def test_an_excluded_player_goal_steps_out_to_a_neighbour(self):
        terrain = flat_terrain(5, 3)
        result = find_path(terrain, (2, 1, 1), (2, 1, 1), goal_radius=1, exclude_goal=True)
        self.assertEqual(result.status, "found")
        self.assertEqual(len(result.path), 2)
        final = result.path[-1]
        self.assertNotEqual((final[0], final[2]), (2, 1))
        self.assertLessEqual(max(abs(final[0] - 2), abs(final[2] - 1)), 1)
        self.assertTrue(all(not (x == 2 and z == 1 and abs(y - 1) <= 1) for x, y, z in result.path[1:]))

    def test_an_excluded_player_goal_is_not_a_way_through_to_the_far_side(self):
        terrain = build_terrain(
            """
            ######
            """,
            """
            ..#...
            """,
            """
            ..#...
            """,
            """
            ......
            """,
        )
        result = find_path(terrain, (0, 1, 0), (3, 1, 0), goal_radius=1, exclude_goal=True)
        self.assertEqual(result.status, "no_path")

    def test_start_one_block_too_high_is_corrected(self):
        terrain = flat_terrain(3, 1)
        result = find_path(terrain, (0, 2, 0), (2, 1, 0))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path[0], (0, 1, 0))
        self.assertEqual(result.cost, 10)

    def test_node_limit(self):
        terrain = flat_terrain(7, 1)
        result = find_path(terrain, (0, 1, 0), (6, 1, 0), max_nodes=1)
        self.assertEqual(result.status, "node_limit")
        self.assertEqual(result.path, ())
        self.assertEqual(result.expanded, 1)

    def test_positions_outside_the_box(self):
        terrain = flat_terrain(5, 1)
        goal_result = find_path(terrain, (0, 1, 0), (99, 1, 0))
        start_result = find_path(terrain, (-1, 1, 0), (4, 1, 0))
        self.assertEqual(goal_result.status, "goal_outside")
        self.assertEqual(start_result.status, "start_not_standable")
        self.assertEqual(terrain.at(99, 1, 0), UNKNOWN)

    def test_simplify_keeps_only_direction_or_height_changes(self):
        path = ((0, 1, 0), (1, 1, 0), (2, 1, 0), (3, 2, 0), (4, 2, 0), (4, 2, 1), (4, 2, 2))
        self.assertEqual(simplify(path), ((0, 1, 0), (2, 1, 0), (3, 2, 0), (4, 2, 0), (4, 2, 2)))
        self.assertEqual(simplify(()), ())
        self.assertEqual(simplify(((1, 2, 3),)), ((1, 2, 3),))

    def test_deterministic_tie_break_gives_the_same_path_twice(self):
        terrain = flat_terrain(7, 5)
        first = find_path(terrain, (0, 1, 0), (4, 1, 2))
        second = find_path(terrain, (0, 1, 0), (4, 1, 2))
        self.assertEqual(first.status, "found")
        self.assertEqual(first.path, second.path)
        self.assertEqual(first.cost, second.cost)

    def test_large_flat_box_completes_quickly(self):
        width, height, depth = 129, 32, 129
        floor_y = 7
        cells = bytearray(width * height * depth)
        floor_row = bytes([SOLID]) * width
        for z in range(depth):
            offset = (floor_y * depth + z) * width
            cells[offset:offset + width] = floor_row
        terrain = Terrain((0, 0, 0), (width, height, depth), bytes(cells))

        started = time.perf_counter()
        result = find_path(terrain, (1, 8, 1), (61, 8, 1))
        elapsed = time.perf_counter() - started

        self.assertEqual(result.status, "found")
        self.assertEqual(result.cost, 300)
        self.assertLess(elapsed, 3.0)


if __name__ == "__main__":
    unittest.main()
