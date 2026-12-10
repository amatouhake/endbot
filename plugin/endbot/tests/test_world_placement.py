"""spawn and tp place and turn a Bot the same way in the world (#306 E1)."""

import unittest
from types import SimpleNamespace
from uuid import UUID

from endbot_core.principal import Principal
from test_world import FakeLocation, FakePlayer, FakeServer

import endstone_endbot.world as world_module
from endstone_endbot.dispatch import ServerThreadWorld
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

    def test_facing_me_is_the_caller_in_spawn_and_tp_and_needs_one(self):
        place = {"coordinates": [100.0, 64.0, 100.0], "dimension": "overworld"}
        named = self.teleported({**place, "facingTarget": "Steve"})
        for word in ("me", "ME"):
            with self.subTest(word=word):
                parameters = {**place, "facingTarget": word}
                self.assertEqual(self.teleported(parameters, self.steve), named)
                self.assertEqual(tuple(self.world.resolve_spawn_placement(parameters, self.steve)["rotation"]), named)
        teleports = len(self.alice.teleports)
        for call in (lambda: self.world.resolve_spawn_placement({**place, "facingTarget": "me"}, None),
                     lambda: self.world.teleport(self.identity, {**place, "facingTarget": "me"}, None)):
            with self.assertRaisesRegex(ValueError, "facing me requires a player command source"):
                call()
        self.assertEqual(len(self.alice.teleports), teleports)

    def test_look_at_me_is_the_caller_and_needs_one(self):
        named = self.world.look_at(self.identity, {"player": "Steve"})
        self.assertEqual(self.world.look_at(self.identity, {"player": "me"}, self.steve), named)
        self.assertEqual(self.world.look_at(self.identity, {"player": "Me"}, self.steve), named)
        with self.assertRaisesRegex(ValueError, "look at me requires a player command source"):
            self.world.look_at(self.identity, {"player": "me"})
        with self.assertRaisesRegex(ValueError, "look at me requires a player command source"):
            self.world.look_at(self.identity, {"player": "me"}, None)

    def test_a_player_called_me_is_no_longer_who_me_names(self):
        """The approved change of meaning (#306 Q-E1a): `me` is the sender everywhere a player is named."""
        overworld = self.server.dimensions["Overworld"]
        other = FakePlayer("00000000-0000-4000-8000-000000000003", "me", FakeLocation(overworld, -40, 64, -40))
        self.server.players[str(other.unique_id)] = other
        self.server.players["me"] = other
        place = {"coordinates": [100.0, 64.0, 100.0], "dimension": "overworld"}
        self.assertEqual(self.teleported({**place, "facingTarget": "me"}, self.steve),
                         self.teleported({**place, "facingTarget": "Steve"}))
        self.assertEqual(self.world.look_at(self.identity, {"player": "me"}, self.steve),
                         self.world.look_at(self.identity, {"player": "Steve"}))
        # tp and spawn at already read it this way.
        self.world.teleport(self.identity, {"target": "me"}, self.steve)
        self.assertIs(self.alice.teleports[-1], self.steve)


STEVE, BOB = "00000000-0000-4000-8000-000000000002", "00000000-0000-4000-8000-0000000000b0"
PLACE = {"coordinates": [100.0, 64.0, 100.0], "dimension": "overworld"}
# Every way to say `me`, with the words its refusal starts with.
ME_FORMS = (
    ("tp me", lambda world, bot, who: world.teleport(bot, {"target": "me"}, who)),
    ("spawn at me", lambda world, bot, who: world.resolve_spawn_placement({"target": "me"}, who)),
    ("facing me", lambda world, bot, who: world.teleport(bot, {**PLACE, "facingTarget": "me"}, who)),
    ("facing me", lambda world, bot, who: world.resolve_spawn_placement({**PLACE, "facingTarget": "me"}, who)),
    ("look at me", lambda world, bot, who: world.look_at(bot, {"player": "me"}, who)),
)
# Who can send a command, and what `tp me` has always answered them. Steve is in the game and Bob is not.
CALLERS = (
    ("a player", Principal("player", player_id=STEVE), None),
    ("a script run of a player in the game", Principal("run", player_id=STEVE, run_id="run1"), None),
    ("a web session of a player in the game", Principal("web", player_id=STEVE), None),
    ("the console", Principal("console"), "{form} requires a player command source"),
    ("a script run of the console", Principal("run", run_id="run1"), "{form} requires a player command source"),
    # A trigger's start is a run of its owner (EVENTS.md E7), so it is these two rows.
    ("a script run of a player who left", Principal("run", player_id=BOB, run_id="run1"),
     "{form} requires a player command source"),
    ("a web session of a player not in the game", Principal("web", player_id=BOB),
     "{form} requires a player command source"),
    ("a player who left meanwhile", Principal("player", player_id=BOB), "Command player is no longer online"),
)


class CallerTests(unittest.TestCase):
    """`facing me` and `look at me` answer every kind of caller exactly as `tp me` does (#306 Q-E1a)."""

    def setUp(self):
        world_module.Location = FakeLocation
        self.server = FakeServer()
        self.server.command_sender = SimpleNamespace(name="Server")
        overworld = self.server.dimensions["Overworld"]
        self.alice = FakePlayer("00000000-0000-4000-8000-000000000001", "Alice", FakeLocation(overworld, 0, 64, 0))
        self.steve = FakePlayer(STEVE, "Steve", FakeLocation(overworld, 8, 70, 9, 20, 30))
        for player in (self.alice, self.steve):
            self.server.players[str(player.unique_id)] = player
            self.server.players[player.name.casefold()] = player
        self.identity = str(self.alice.unique_id)

        def resolve_sender(source):
            # The plugin's rule (EndbotPlugin.on_enable): a player id is looked up again, anyone else is the console.
            if source.player_id is not None:
                return self.server.get_player(UUID(source.player_id))
            return self.server.command_sender

        self.world = ServerThreadWorld(
            EndstoneWorld(self.server), SimpleNamespace(call=lambda callback: callback()), resolve_sender)

    def test_every_form_of_me_answers_each_caller_as_tp_me_does(self):
        for caller, principal, refusal in CALLERS:
            for form, call in ME_FORMS:
                with self.subTest(caller=caller, form=form):
                    if refusal is None:
                        call(self.world, self.identity, principal)
                        continue
                    with self.assertRaises(ValueError) as caught:
                        call(self.world, self.identity, principal)
                    self.assertEqual(str(caught.exception), refusal.format(form=form))

    def test_me_is_the_player_the_caller_is_in_the_game(self):
        for caller, principal, refusal in CALLERS:
            if refusal is not None:
                continue
            with self.subTest(caller=caller):
                self.assertEqual(self.world.look_at(self.identity, {"player": "me"}, principal),
                                 self.world.look_at(self.identity, {"player": "Steve"}))
                self.world.teleport(self.identity, {**PLACE, "facingTarget": "me"}, principal)
                faced = self.alice.teleports[-1]
                self.world.teleport(self.identity, {**PLACE, "facingTarget": "Steve"}, principal)
                named = self.alice.teleports[-1]
                self.assertEqual((faced.yaw, faced.pitch), (named.yaw, named.pitch))

    def test_a_look_that_does_not_say_me_resolves_no_sender(self):
        """Only `look at me` asks who sent it: every other look still works for a caller `tp` would refuse."""
        def nobody(source):
            raise AssertionError("this look must not ask who sent it")

        plain = EndstoneWorld(self.server)
        world = ServerThreadWorld(plain, SimpleNamespace(call=lambda callback: callback()), nobody)
        for target in ({"player": "Steve"}, [8.0, 70.0, 9.0]):
            with self.subTest(target=target):
                self.assertEqual(world.look_at(self.identity, target), plain.look_at(self.identity, target))
        with self.assertRaisesRegex(AssertionError, "must not ask"):
            world.look_at(self.identity, {"player": "me"}, Principal("player", player_id=BOB))


if __name__ == "__main__":
    unittest.main()
