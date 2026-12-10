"""spawn and tp place and turn a Bot the same way in the world (#306 E1)."""

import unittest

from test_world import FakeLocation, FakePlayer, FakeServer

import endstone_endbot.world as world_module
from endstone_endbot.world import EYE_HEIGHT, EndstoneWorld


class PlacementTests(unittest.TestCase):
    def setUp(self):
        world_module.Location = FakeLocation
        self.server = FakeServer()
        overworld = self.server.dimensions["Overworld"]
        self.alice = FakePlayer("00000000-0000-4000-8000-000000000001", "Alice", FakeLocation(overworld, 0, 64, 0))
        self.steve = FakePlayer("00000000-0000-4000-8000-000000000002", "Steve",
                                FakeLocation(overworld, 8, 70, 9, 20, 30))
        for player in (self.alice, self.steve):
            self.server.players[str(player.unique_id)] = player
            self.server.players[player.name.casefold()] = player
        self.world = EndstoneWorld(self.server)
        self.identity = str(self.alice.unique_id)

    def teleported(self, parameters, sender=None):
        self.world.teleport(self.identity, parameters, sender)
        location = self.alice.teleports[-1]
        return location.yaw, location.pitch

    def test_spawn_facing_a_player_turns_as_tp_facing_that_player(self):
        parameters = {"coordinates": [100.0, 64.0, 100.0], "dimension": "overworld", "facingTarget": "Steve"}
        placement = self.world.resolve_spawn_placement(parameters, None)
        self.assertEqual(tuple(placement["rotation"]), self.teleported(parameters))
        expected = self.world._facing([100.0, 64.0, 100.0], [8.0, 70.0, 9.0])
        self.assertAlmostEqual(placement["rotation"][0], expected[0])
        self.assertAlmostEqual(placement["rotation"][1], expected[1])

    def test_spawn_facing_a_point_aims_from_the_eyes_as_tp_does(self):
        parameters = {"coordinates": [100.0, 64.0, 100.0], "dimension": "overworld",
                      "facingCoordinates": [100.0, 64.0, 110.0]}
        placement = self.world.resolve_spawn_placement(parameters, None)
        self.assertEqual(tuple(placement["rotation"]), self.teleported(parameters))
        expected = self.world._facing([100.0, 64.0 + EYE_HEIGHT, 100.0], [100.0, 64.0, 110.0])
        self.assertAlmostEqual(placement["rotation"][0], expected[0])
        self.assertAlmostEqual(placement["rotation"][1], expected[1])
        self.assertGreater(placement["rotation"][1], 0)  # the point is at foot height: the eyes look down

    def test_spawn_facing_relative_coordinates_are_measured_from_the_caller(self):
        parameters = {"coordinates": [100.0, 64.0, 100.0],
                      "facingCoordinates": [("relative", 1), ("relative", 0), ("relative", 0)]}
        placement = self.world.resolve_spawn_placement(parameters, self.steve)
        self.assertEqual(tuple(placement["rotation"]), self.teleported(parameters, self.steve))
        with self.assertRaisesRegex(ValueError, "Relative coordinates require a player"):
            self.world.resolve_spawn_placement({**parameters, "dimension": "overworld"}, None)

    def test_spawn_facing_an_offline_player_fails_as_tp_does(self):
        parameters = {"coordinates": [1.0, 64.0, 2.0], "dimension": "overworld", "facingTarget": "Bob"}
        for call in (lambda: self.world.resolve_spawn_placement(parameters, None),
                     lambda: self.world.teleport(self.identity, parameters, None)):
            with self.assertRaisesRegex(ValueError, "Player Bob is not online"):
                call()
        self.assertEqual(self.alice.teleports, [])

    def test_spawn_angles_and_the_default_rotation_are_unchanged(self):
        placement = self.world.resolve_spawn_placement(
            {"coordinates": [1.0, 64.0, 2.0], "dimension": "nether", "rotation": [90.0, 5.0]}, None)
        self.assertEqual((placement["rotation"], placement["dimension"]), ([90.0, 5.0], "Nether"))
        placement = self.world.resolve_spawn_placement({"coordinates": [1.0, 64.0, 2.0]}, self.steve)
        self.assertEqual(placement["rotation"], [30.0, 20.0])  # the caller's own rotation

    def test_spawn_at_a_player_is_where_that_player_stands_and_looks(self):
        placement = self.world.resolve_spawn_placement({"target": "Steve"}, None)
        location = self.steve.location
        self.assertEqual(placement, {"coordinates": [8.0, 70.0, 9.0], "rotation": [location.yaw, location.pitch],
                                     "dimension": "Overworld"})

    def test_spawn_at_me_is_the_caller_and_needs_one(self):
        placement = self.world.resolve_spawn_placement({"target": "ME"}, self.steve)
        self.assertEqual(placement, self.world.default_spawn(self.steve))
        with self.assertRaisesRegex(ValueError, "spawn at me requires a player command source"):
            self.world.resolve_spawn_placement({"target": "me"}, None)
        with self.assertRaisesRegex(ValueError, "tp me requires a player command source"):
            self.world.teleport(self.identity, {"target": "me"}, None)

    def test_spawn_at_an_offline_player_fails_as_tp_does(self):
        for call in (lambda: self.world.resolve_spawn_placement({"target": "Bob"}, self.steve),
                     lambda: self.world.teleport(self.identity, {"target": "Bob"}, self.steve)):
            with self.assertRaisesRegex(ValueError, "Player Bob is not online"):
                call()

    def test_look_at_a_player_turns_to_their_eyes_as_tp_facing_them_does(self):
        yaw, pitch = self.world.look_at(self.identity, {"player": "Steve"})
        here = [0.0, 64.0, 0.0]
        expected = self.world._facing(self.world._eye(here), self.world._eye([8.0, 70.0, 9.0]))
        self.assertEqual((yaw, pitch), expected)
        self.assertEqual((yaw, pitch), self.teleported({"coordinates": here, "facingTarget": "Steve"}))
        # The same turn as naming the point where those eyes are.
        self.assertEqual((yaw, pitch), self.world.look_at(self.identity, [8.0, 70.0 + EYE_HEIGHT, 9.0]))

    def test_look_at_an_offline_player_fails_as_tp_facing_does(self):
        with self.assertRaisesRegex(ValueError, "Player Bob is not online"):
            self.world.look_at(self.identity, {"player": "Bob"})


if __name__ == "__main__":
    unittest.main()
