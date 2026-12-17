"""Opt-in aiming and repeat check for raknet_spike --aim (issue 306, sections A and B).

Never installed in the product. Fixture blocks, items and actors are confined
to the disposable smoke world; outcomes are read from BDS through the SDK.
It records what happens and judges nothing about which convention is right:
the report is the evidence.
"""

import json
import math
import os
import time
from pathlib import Path

EYE = 1.62
# The second Bot that stands in front of the first as a player.
BUDDY = "AimBuddy"
# The fence gate a repeating block interact clicks, relative to the origin.
GATE = (1, 200, 1)
# One block type per height, four blocks in front of the Bot, to read where a look lands.
COLUMN = ("iron_block", "gold_block", "diamond_block", "emerald_block", "lapis_block")


def install_probe(plugin_class):
    from endstone.inventory import ItemStack
    from endstone.level import Location

    original_enable = plugin_class.on_enable

    def enable(self):
        original_enable(self)
        base = Path(os.environ["ENDBOT_AIM_PROBE"])
        self._aim_probe = None
        # What BDS itself says of each hit: the last damage events, and how many there were.
        self._aim_damage, self._aim_damage_count = [], 0
        try:
            from endstone.event import ActorDamageEvent, event_handler

            plugin = self

            class Damage:
                @event_handler
                def on_damage(self, event: ActorDamageEvent):
                    source = event.damage_source
                    attacker = getattr(source, "actor", None)
                    plugin._aim_damage_count += 1
                    plugin._aim_damage.append({
                        "victim": getattr(event.actor, "name", None) or event.actor.type,
                        "amount": event.damage, "cause": str(source.type),
                        "by": None if attacker is None else getattr(attacker, "name", None) or attacker.type})
                    del plugin._aim_damage[:-20]

            self._aim_damage_listener = Damage()
            self.register_events(self._aim_damage_listener)
        except Exception as error:  # noqa: BLE001 - the probe reports that it could not listen
            self._aim_damage = [repr(error)]

        def sample():
            player = self.server.get_player("RakNetSpike")
            if player is None:
                return
            try:
                request = json.loads((base / "aim-request.json").read_text())
            except (OSError, ValueError):
                return
            if self._aim_probe is None or self._aim_probe["id"] != request["id"]:
                if self._aim_probe is None:
                    loc = player.location
                    self._aim_origin = (math.floor(loc.x), math.floor(loc.z))
                x, z = self._aim_origin
                dimension = player.location.dimension
                for dx in range(-4, 5):
                    for dz in range(-4, 10):
                        dimension.get_block_at(x + dx, 199, z + dz).set_type("minecraft:stone")
                        for y in range(200, 206):
                            dimension.get_block_at(x + dx, y, z + dz).set_type("minecraft:air")
                for actor in dimension.actors:
                    if actor.type != "minecraft:player":
                        actor.remove()
                player.inventory.clear()
                for slot, (item, count) in enumerate(request.get("items", [])):
                    player.inventory.set_item(slot, ItemStack(item, count))
                player.inventory.held_item_slot = 0
                # Location takes the pitch before the yaw. `tilt` is a pitch, and may be one no client can hold.
                player.teleport(Location(dimension, x + 0.5, 200, z + 0.5, float(request.get("tilt", 0)), 0))
                if request.get("buddy") is not None:
                    # A second Bot in front of the first: an attack without a target can pick a player.
                    buddy = self.server.get_player(BUDDY)
                    if buddy is None:
                        return
                    buddy.teleport(Location(dimension, x + 0.5, 200, z + 0.5 + float(request["buddy"]), 0, 180))
                if request.get("column"):
                    for index, block in enumerate(COLUMN):
                        dimension.get_block_at(x, 200 + index, z + 4).set_type(f"minecraft:{block}")
                if request.get("gate"):
                    gx, gy, gz = GATE
                    dimension.get_block_at(x + gx, gy, z + gz).set_type("minecraft:fence_gate")
                if request.get("cow") is not None:
                    distance = float(request["cow"])
                    if request.get("boxed"):
                        # A sealed box around the cow's cell, of stone or of the named block: no way out, and
                        # a line of sight only through a block that lets one through (a fence).
                        shell = "stone" if request["boxed"] is True else str(request["boxed"])
                        cz = z + math.floor(0.5 + distance)
                        for dx in (-1, 0, 1):
                            for dy in (200, 201, 202):
                                for dz in (-1, 0, 1):
                                    inside = dx == 0 and dz == 0 and dy < 202
                                    dimension.get_block_at(x + dx, dy, cz + dz).set_type(
                                        "minecraft:air" if inside else f"minecraft:{shell}")
                    dimension.spawn_actor(Location(dimension, x + 0.5, 200, z + 0.5 + distance, 0, 0), "minecraft:cow")
                self._aim_probe = {"id": request["id"], "toggles": 0, "open": None}
            loc = player.location
            x0, z0 = self._aim_origin
            # A change to the running fixture: cells as [dx, y, dz, block] from the origin, applied once.
            try:
                patch = json.loads((base / "aim-patch.json").read_text())
            except (OSError, ValueError):
                patch = None
            if (patch and patch.get("fixture") == self._aim_probe["id"]
                    and self._aim_probe.get("patch") != patch["id"]):
                for dx, y, dz, block in patch["cells"]:
                    loc.dimension.get_block_at(x0 + dx, y, z0 + dz).set_type(f"minecraft:{block}")
                self._aim_probe["patch"] = patch["id"]
            gate = loc.dimension.get_block_at(x0 + GATE[0], GATE[1], z0 + GATE[2])
            states = dict(getattr(gate.data, "block_states", None) or {})
            is_open = bool(states.get("open_bit")) if str(gate.type) == "minecraft:fence_gate" else None
            if is_open is not None and self._aim_probe["open"] is not None and is_open != self._aim_probe["open"]:
                self._aim_probe["toggles"] += 1
            self._aim_probe["open"] = is_open
            actors = [
                {"type": actor.type, "runtime_id": str(actor.runtime_id),
                 "health": getattr(actor, "health", None),
                 "position": [actor.location.x, actor.location.y, actor.location.z]}
                for actor in loc.dimension.actors if actor.type != "minecraft:player"
            ]
            placed = sum(
                str(loc.dimension.get_block_at(x0 + dx, y, z0 + dz).type) == "minecraft:cobblestone"
                for dx in range(-4, 5) for dz in range(-4, 10) for y in range(200, 206))
            state = {
                **self._aim_probe,
                "damage": list(self._aim_damage),
                "damage_count": self._aim_damage_count,
                "players": [
                    {"name": other.name, "runtime_id": str(other.runtime_id), "health": other.health,
                     "position": [other.location.x, other.location.y, other.location.z]}
                    for other in self.server.online_players if other.name != player.name
                ],
                # Whether a dimension lists its players among its entities.
                "player_actors": sum(actor.type == "minecraft:player" for actor in loc.dimension.actors),
                "origin": [x0, z0],
                "player": [loc.x, loc.y, loc.z],
                "rotation": [loc.yaw, loc.pitch],
                "actors": actors,
                "placed": placed,
                "items": [
                    None if (item := player.inventory.get_item(slot)) is None
                    else {"name": item.type.id, "count": item.amount}
                    for slot in range(9)
                ],
            }
            temporary = base / "aim-state.tmp"
            temporary.write_text(json.dumps(state), encoding="utf-8")
            try:
                temporary.replace(base / "aim-state.json")
            except PermissionError:
                pass

        self.server.scheduler.run_task(self, sample, delay=1, period=1)

    plugin_class.on_enable = enable


def configure_fixture(root: Path, output: Path, environment: dict):
    import shutil

    source = output / "mining-plugin"
    shutil.copy2(root / "scripts/aim_probe.py", source / "_endbot_aim_probe.py")
    with (source / "endstone_endbot/plugin.py").open("a", encoding="utf-8") as stream:
        stream.write(
            "\nfrom _endbot_aim_probe import install_probe as install_aim_probe\n"
            "install_aim_probe(EndbotPlugin)\n"
        )
    environment["ENDBOT_AIM_PROBE"] = str(output)


def exercise_aim(output: Path, console, control, wait, report, log):
    """Drive the product commands through the native parser; record outcomes read from BDS."""
    last = {}
    results = {}
    report["aim"] = results

    def state():
        nonlocal last
        try:
            last = json.loads((output / "aim-state.json").read_text())
        except (OSError, ValueError):
            pass
        return last

    def request(data):
        temporary = output / "aim-request.tmp"
        temporary.write_text(json.dumps(data))
        from e2e_consumer import replace_file

        replace_file(temporary, output / "aim-request.json")

    def command(line, expected, timeout=10):
        offset = len(log())
        console(f"bot RakNetSpike {line}")
        wait(f"reply to {line}", lambda: expected in log()[offset:], timeout)
        return log()[offset:]

    def reply(line, marker="RakNetSpike: "):
        """The Bot's reply to a command, whatever it says."""
        text = command(line, marker)
        return next(row for row in text.splitlines() if marker in row).split(marker, 1)[1].strip()[-200:]

    def prepare(label, **fixture):
        control("stop")
        request({"id": label, **fixture})
        wait(f"{label} fixture ready", lambda: state().get("id") == label, 10)
        if fixture.get("cow") is not None:
            wait(f"{label}: BDS has the cow", lambda: cows(), 10)
            wait(f"{label}: Bot tracks the cow", lambda: any(
                entry["type"] == "minecraft:cow" for entry in control("entities")["entities"]), 10)
        time.sleep(0.5)

    def cows():
        return [actor for actor in state()["actors"] if actor["type"] == "minecraft:cow"]

    def angles(target):
        """Yaw and pitch from the Bot's BDS eye position to a point."""
        px, py, pz = state()["player"]
        dx, dy, dz = target[0] - px, target[1] - (py + EYE), target[2] - pz
        return math.degrees(math.atan2(-dx, dz)) % 360, -math.degrees(math.atan2(dy, math.hypot(dx, dz)))

    def damaged(before, seconds=3):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if any(cow["health"] < before for cow in cows()):
                return True
            time.sleep(0.1)
        return False

    def patch(label, name, cells):
        """Change blocks of the running fixture ``label``; returns when BDS has them, to a tick or two.

        The harness's own wait looks once a second, which would hide the first second after the change."""
        temporary = output / "aim-patch.tmp"
        temporary.write_text(json.dumps({"fixture": label, "id": name, "cells": cells}))
        from e2e_consumer import replace_file

        replace_file(temporary, output / "aim-patch.json")
        deadline = time.monotonic() + 10
        while state().get("patch") != name:
            if time.monotonic() > deadline:
                raise RuntimeError(f"{label}: {name} was not applied")
            time.sleep(0.03)
        return time.monotonic()

    def hits(seconds):
        """When the cow lost health during the next ``seconds``, as monotonic times."""
        times, health = [], min((cow["health"] for cow in cows()), default=0)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            now = min((cow["health"] for cow in cows()), default=0)
            if now < health:
                times.append(time.monotonic())
            health = now
            time.sleep(0.03)
        return times

    def job(channel):
        return ((control("status")["inputs"].get("actions") or {}).get(channel) or {}).get("job")

    def ended(channel):
        return (control("status")["inputs"].get("ended") or {}).get(channel)

    # B2: which height does the runtime hold as the Bot's position? Its entity distance is measured
    # from that position to the entity's position + 0.5; BDS gives both positions.
    convention = []
    for distance in (1.0, 2.0):
        prepare(f"convention-{distance}", cow=distance)
        cow = cows()[0]
        px, py, pz = state()["player"]
        cx, cy, cz = cow["position"]
        listed = next(entry for entry in control("entities")["entities"] if entry["type"] == "minecraft:cow")
        convention.append({
            "bds_player_feet": [px, py, pz], "bds_cow": [cx, cy, cz], "runtime_distance": listed["distance"],
            "expected_if_runtime_position_is_eye": round(math.hypot(cx - px, cy + 0.5 - (py + EYE), cz - pz), 2),
            "expected_if_runtime_position_is_feet": round(math.hypot(cx - px, cy + 0.5 - py, cz - pz), 2),
        })
    results["runtime_position_convention"] = convention

    # B2: a crosshair attack, aimed from BDS positions, one fresh cow per try so a hit cow's panic
    # cannot move the next target. "body" looks at the cow's middle, "level" keeps pitch 0.
    crosshair = []
    for distance in (1.5, 2.0, 3.0, 4.0):
        for mode in ("body", "level"):
            outcome = {"distance": distance, "mode": mode, "tries": []}
            for attempt in range(3):
                prepare(f"crosshair-{distance}-{mode}-{attempt}", cow=distance)
                cow = cows()[0]
                yaw, pitch = angles([cow["position"][0], cow["position"][1] + 0.7, cow["position"][2]])
                if mode == "level":
                    pitch = 0.0
                control("look", yaw=yaw, pitch=pitch)
                time.sleep(0.4)
                health = cow["health"]
                answer = reply("attack")
                hit = damaged(health)
                outcome["tries"].append({"yaw": round(yaw, 1), "pitch": round(pitch, 1), "reply": answer, "hit": hit,
                                         "cow_start": cow["position"], "cow_end": (cows() or [cow])[0]["position"]})
                if hit:
                    break
            outcome["hit"] = outcome["tries"][-1]["hit"]
            crosshair.append(outcome)
    results["crosshair_attack"] = crosshair

    # B1: where does the view land after `look at` and `tp ... facing` a point? The point is the
    # centre of the gold block, four blocks ahead and one up.
    prepare("look-at", column=True)
    ox, oz = state()["origin"]
    point = f"{ox + 0.5} 201.5 {oz + 4.5}"
    looked = reply(f"look at {point}")
    time.sleep(0.5)
    results["look_at"] = {"point": point, "column_bottom_to_top": list(COLUMN), "reply": looked,
                          "bds_rotation": state()["rotation"], "target": reply("target")}
    control("look", yaw=90, pitch=0)
    time.sleep(0.5)
    teleported = reply(f"tp {ox + 0.5} 200 {oz + 0.5} facing {point}")
    time.sleep(1.0)
    results["tp_facing"] = {"reply": teleported, "bds_rotation": state()["rotation"], "target": reply("target")}

    # B3: a cow sealed in stone two blocks away. BDS lets a click on an entity through; a chosen entity
    # (`@cow`) is refused by Endbot's own line of sight (#306 B3), and the crosshair never saw it.
    wall = {}
    prepare("wall-entity-attack", cow=2.0, boxed=True)
    health = cows()[0]["health"]
    wall["attack_at_entity"] = {"reply": reply("attack @cow"), "bds_damaged": damaged(health)}
    prepare("wall-crosshair", cow=2.0, boxed=True)
    cow = cows()[0]
    yaw, pitch = angles([cow["position"][0], cow["position"][1] + 0.7, cow["position"][2]])
    control("look", yaw=yaw, pitch=pitch)
    time.sleep(0.4)
    wall["target_sees"] = reply("target")
    wall["crosshair_attack"] = {"reply": reply("attack"), "bds_damaged": damaged(cow["health"])}
    prepare("wall-entity-interact", cow=2.0, boxed=True, items=[["minecraft:wheat", 5]])
    answer = reply("interact @cow")
    time.sleep(2)
    wall["interact_at_entity"] = {"reply": answer, "wheat_left": (state()["items"][0] or {}).get("count")}
    # A repeat behind stone swings at nothing, says once that it waits, and keeps running.
    prepare("wall-entity-repeat", cow=2.0, boxed=True)
    health, offset = cows()[0]["health"], len(log())
    started = reply("attack @cow continuous")
    struck = damaged(health, 4)
    if not struck:
        # A repeat that hits through the wall (an Endbot without the check) never waits.
        wait("a repeat behind stone says it waits", lambda: "is waiting" in log()[offset:], 15)
    wall["attack_continuous"] = {"reply": started, "bds_damaged": struck, "still_running": job("attack") is not None,
                                 "notice": next((row[-120:] for row in log()[offset:].splitlines()
                                                 if "is waiting" in row), None)}
    reply("attack stop")
    # Glass fills its cell, so it stops the line like stone.
    prepare("glass-entity-attack", cow=2.0, boxed="glass")
    health = cows()[0]["health"]
    wall["glass"] = {"reply": reply("attack @cow"), "bds_damaged": damaged(health)}
    # A fence does not: a Bot outside a pen reaches the animal in it.
    prepare("fence-entity-attack", cow=2.0, boxed="oak_fence")
    health = cows()[0]["health"]
    wall["fence"] = {"reply": reply("attack @cow"), "bds_damaged": damaged(health)}
    prepare("fence-entity-interact", cow=2.0, boxed="oak_fence", items=[["minecraft:wheat", 5]])
    answer = reply("interact @cow")
    time.sleep(2)
    wall["fence_interact"] = {"reply": answer, "wheat_left": (state()["items"][0] or {}).get("count")}
    # A repeat through the fence; then stone replaces the fence between the two, and the fence comes back.
    label = "fence-entity-repeat"
    prepare(label, cow=2.0, boxed="oak_fence")
    front = [[0, y, 1] for y in (200, 201, 202)]
    started = reply("attack @cow continuous")
    wait("the first hit through the fence", lambda: bool(hits(0.5)), 10)
    opened = hits(2.0)
    walled = patch(label, "stone", [[*cell, "stone"] for cell in front])
    behind = hits(3.0)
    reopened = patch(label, "fence", [[*cell, "oak_fence"] for cell in front])
    again = hits(3.0)
    wall["wall_mid_run"] = {
        "reply": started,
        "hits_in_2s_through_the_fence": len(opened),
        # A hit already on its way when the wall went up may still land; none after the next poll.
        "hits_after_the_wall": [round(moment - walled, 2) for moment in behind],
        "first_hit_after_the_fence_is_back": round(again[0] - reopened, 2) if again else None,
        "still_running": job("attack") is not None,
        "cow_health": min((cow["health"] for cow in cows()), default=None),
    }
    reply("attack stop")
    results["through_a_wall"] = wall

    # Q-B3d: `attack` without a target picks its entity in the Bot, among what the plugin reports in sight.
    plain = {}
    results["without_a_target"] = plain

    def face(position, height):
        yaw, pitch = angles([position[0], position[1] + height, position[2]])
        control("look", yaw=yaw, pitch=pitch)
        time.sleep(0.4)

    def swing(health, look_at, height):
        """One counted attack with the look ``height`` above a point: whether the Bot picked an entity (the count
        ends at the first swing that reached one), whether the victim lost health, and what BDS says of it."""
        face(look_at, height)
        earlier, previous, events = ended("attack"), health(), state().get("damage_count", 0)
        console("bot RakNetSpike attack count 1")
        struck, deadline = False, time.monotonic() + 2.5
        while time.monotonic() < deadline:
            now = health()
            struck = struck or (now is not None and previous is not None and now < previous)
            previous = now
            time.sleep(0.03)
        now = ended("attack")
        reply("attack stop")
        new = state().get("damage_count", 0) - events
        return {"picked": now != earlier and (now or {}).get("reason") == "count reached", "bds_damaged": struck,
                "bds_damage_events": state().get("damage", [])[-new:] if new > 0 else []}

    for name, shell in (("stone", True), ("glass", "glass"), ("fence", "oak_fence")):
        prepare(f"plain-{name}", cow=2.0, boxed=shell)
        cow = cows()[0]
        face(cow["position"], 0.7)
        plain[name] = {"reply": reply("attack"), "bds_damaged": damaged(cow["health"])}
    # A repeat through the fence; then stone replaces the fence between the two, and the fence comes back.
    label = "plain-fence-repeat"
    prepare(label, cow=2.0, boxed="oak_fence")
    face(cows()[0]["position"], 0.7)
    def cow_health():
        return min((cow["health"] for cow in cows()), default=None)

    # It hits from its first tick, while the reply is still awaited; a cow has ten hits in it.
    started = reply("attack continuous")
    opened = hits(2.0)
    walled, at_the_wall = patch(label, "stone", [[*cell, "stone"] for cell in front]), cow_health()
    behind = hits(3.0)
    reopened, at_the_fence = patch(label, "fence", [[*cell, "oak_fence"] for cell in front]), cow_health()
    again = hits(3.0)
    plain["wall_mid_run"] = {
        "reply": started,
        "hits_in_2s_through_the_fence": len(opened),
        "cow_health_when_the_wall_went_up": at_the_wall,
        "hits_after_the_wall": [round(moment - walled, 2) for moment in behind],
        "cow_health_when_the_fence_came_back": at_the_fence,
        "first_hit_after_the_fence_is_back": round(again[0] - reopened, 2) if again else None,
        "still_running": job("attack") is not None,
    }
    reply("attack stop")
    # Does BDS need the look on the body? A look over the cow's back, inside the attack's 20 degrees.
    prepare("plain-fence-over-the-back", cow=2.0, boxed="oak_fence")
    plain["cow_with_the_look_over_its_back"] = swing(cow_health, cows()[0]["position"], 1.6)

    # A player: a second Bot ahead of the first. Each case is tried with two looks: the runtime once took another
    # player's eyes for its feet, so that only a look over the head picked it (found by this probe, Q-B3g).
    def buddy():
        return next((entry for entry in state().get("players", []) if entry["name"] == BUDDY), None)

    def buddy_health():
        return buddy()["health"]

    def stand(label, distance, cells=()):
        request({"id": label, "buddy": distance})
        control("stop")
        wait(f"{label} fixture ready", lambda: state().get("id") == label, 10)
        if cells:
            patch(label, "wall", cells)
        wait(f"{label}: the second Bot stands ahead", lambda: abs(
            buddy()["position"][2] - (state()["origin"][1] + 0.5 + distance)) < 0.3, 10)
        time.sleep(1.5)  # the first Bot has the other's new position

    looks = (("at_the_chest", 1.0), ("over_the_head", 2.62))
    console(f"bot {BUDDY} spawn")
    try:
        wait("the second Bot is in the world", lambda: buddy() is not None, 90)
        time.sleep(3)  # a fresh survival spawn finishes falling
        player = {"listed_among_the_dimensions_entities": state()["player_actors"]}
        plain["player"] = player
        # Its position reached the first Bot by a teleport.
        for name, cells in (("open", []), ("stone", [[0, y, 1, "stone"] for y in (200, 201, 202)]),
                            ("fence", [[0, y, 1, "oak_fence"] for y in (200, 201, 202)])):
            player[name] = {}
            for look, height in looks:
                stand(f"plain-player-{name}-{look}", 2.0, cells)
                player[name][look] = swing(buddy_health, buddy()["position"], height)
        # ... by walking, as a real player's does.
        player["after_a_walk"] = {}
        for look, height in looks:
            stand(f"plain-player-walk-{look}", 4.0)
            console(f"bot {BUDDY} move forward for 7")
            time.sleep(2.0)
            where = buddy()["position"]
            player["after_a_walk"][look] = {"blocks_ahead": round(where[2] - (state()["origin"][1] + 0.5), 2),
                                            **swing(buddy_health, where, height)}
        # ... and when the first Bot joins and finds it standing there.
        player["seen_on_joining"] = {}
        for look, height in looks:
            stand(f"plain-player-join-{look}", 2.0)
            reply("despawn")
            wait("the Bot is offline", lambda: control("status")["connectionState"] == "offline", 20)
            reply(f"spawn in overworld at {ox + 0.5} 200 {oz + 0.5}")
            wait("the Bot is online again", lambda: control("status")["connectionState"] == "online", 60)
            time.sleep(2.0)
            player["seen_on_joining"][look] = swing(buddy_health, buddy()["position"], height)
    finally:
        console(f"bot {BUDDY} despawn")

    # Section A: a repeating interact on a block, by coordinates and by type. Each click toggles the gate.
    repeat = {}
    prepare("gate-coordinates", gate=True)
    gate = f"{ox + GATE[0]} {GATE[1]} {oz + GATE[2]}"
    started = reply(f"interact {gate} interval 10 count 3")
    wait("the counted interact on coordinates ends", lambda: job("interact") is None, 15)
    time.sleep(0.5)
    repeat["coordinates"] = {"reply": started, "ended": ended("interact"), "gate_toggles": state()["toggles"],
                             "gate_open": state()["open"]}
    prepare("gate-type", gate=True)
    started = reply("interact fence_gate count 2")
    wait("the counted interact on a block type ends", lambda: job("interact") is None, 15)
    time.sleep(0.5)
    repeat["block_type"] = {"reply": started, "ended": ended("interact"), "gate_toggles": state()["toggles"],
                            "gate_open": state()["open"]}
    # The crosshair: holding cobblestone and looking down ahead places one block per click that lands.
    prepare("crosshair-place", items=[["minecraft:cobblestone", 8]])
    control("look", yaw=0, pitch=50)
    time.sleep(0.5)
    started = reply("interact interval 10 count 3")
    wait("the counted crosshair interact ends", lambda: job("interact") is None, 15)
    time.sleep(0.5)
    repeat["crosshair"] = {"reply": started, "ended": ended("interact"), "blocks_placed": state()["placed"],
                           "cobblestone_left": (state()["items"][0] or {}).get("count")}
    # Nothing to click: one notice, and the job keeps waiting.
    prepare("waiting")
    offset = len(log())
    started = reply("interact diamond_block continuous")
    wait("a waiting block interact says so", lambda: "is waiting" in log()[offset:], 15)
    repeat["waiting_block"] = {"reply": started, "still_running": job("interact") is not None, "notice": next(
        row for row in log()[offset:].splitlines() if "is waiting" in row)[-120:]}
    reply("interact stop")
    offset = len(log())
    started = reply("attack @zombie continuous")
    wait("a waiting entity attack says so", lambda: "is waiting" in log()[offset:], 15)
    repeat["waiting_entity"] = {"reply": started, "still_running": job("attack") is not None, "notice": next(
        row for row in log()[offset:].splitlines() if "is waiting" in row)[-120:]}
    reply("attack stop")
    results["repeating_interact"] = repeat

    # Section A: `use hold <ticks> count <n>` counts presses. Two charged bow shots use two arrows.
    prepare("use-count", items=[["minecraft:bow", 1], ["minecraft:arrow", 8]])
    control("look", yaw=0, pitch=-20)
    time.sleep(0.5)
    started = reply("use hold 25 count 2")
    wait("the counted use ends", lambda: job("use") is None, 20)
    time.sleep(2)
    results["use_count"] = {"reply": started, "ended": ended("use"),
                            "arrows_left": (state()["items"][1] or {}).get("count"),
                            "arrows": [actor["type"] for actor in state()["actors"]]}
    control("stop")

    # Section A: a held jump counts every jump. BDS reports no landing while the key is down, so this ends
    # only if the runtime follows the hops by itself.
    prepare("jump-count")
    jumps = {}
    for label, line in (("held", "jump count 3"), ("interval", "jump interval 20 count 3")):
        started = reply(line)
        wait(f"the counted jump ends ({label})", lambda: job("jump") is None, 20)
        jumps[label] = {"reply": started, "ended": ended("jump")}
        time.sleep(1)
    results["jump_count"] = jumps

    # Section E: the placement, look and entity-list grammar, old forms and new, as BDS applies them.
    prepare("grammar", cow=3.0, column=True, items=[["minecraft:cobblestone", 3], ["minecraft:stone", 2]])
    ox, oz = state()["origin"]
    place, point = f"{ox + 0.5} 200 {oz + 0.5}", f"{ox + 2.5} 201.5 {oz + 0.5}"
    grammar = {"placement": []}
    for line in (f"tp {place} 90 0", f"tp {place} facing 180 10", f"tp {place} facing {point}",
                 f"tp in overworld {place}", f"tp {place} in overworld",
                 f"tp {place} facing 270 0 in overworld"):
        answered = reply(line)
        time.sleep(1.0)
        grammar["placement"].append({"command": line, "reply": answered, "bds_rotation": state()["rotation"]})
    cow = cows()[0]["position"]
    looked = reply("look at @cow")
    time.sleep(0.5)
    grammar["look_at_entity"] = {"reply": looked, "bds_rotation": state()["rotation"],
                                 "expected": list(angles([cow[0], cow[1] + 0.5, cow[2]]))}
    grammar["look_at_missing_entity"] = reply("look at @zombie")
    grammar["entities"] = {line: reply(line) for line in ("entities", "entities @cow limit 1", "entities @zombie")}
    grammar["case"] = {line: reply(line) for line in ("hold Stone", "drop STACK")}
    grammar["items_after_case"] = state()["items"][:2]
    # A face as the fourth value in chat, for both; the registry now writes it the same way for both.
    grammar["face"] = {line: reply(line) for line in (f"destroy {ox} 200 {oz + 4} up",
                                                        f"interact {ox} 200 {oz + 4} north")}
    # Q-B3f: a plugin teleports the Bot with a pitch no client can hold. The runtime ended there, and every
    # Bot with it; now it holds the pitch to the range and goes on.
    prepare("pitch-outside-range", tilt=180)
    time.sleep(1.0)
    status = control("status")
    tilted = {"connection": status["connectionState"], "runtime_look": status["inputs"].get("look"),
              "bds_rotation": state()["rotation"], "next_command": reply("look 10 20")}
    time.sleep(0.5)
    tilted["bds_rotation_after_it"] = state()["rotation"]
    results["pitch_outside_range"] = tilted
    control("stop")
    # Last, since it reconnects the Bot: spawn with the dimension first and a point to face.
    reply("despawn")
    wait("the Bot is offline", lambda: control("status")["connectionState"] == "offline", 20)
    spawned = reply(f"spawn in overworld at {place} facing {point}")
    wait("the Bot is online again", lambda: control("status")["connectionState"] == "online", 60)
    time.sleep(2.0)
    grammar["spawn"] = {"reply": spawned, "bds_position": state()["player"], "bds_rotation": state()["rotation"]}
    results["grammar"] = grammar
