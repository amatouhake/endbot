"""Opt-in live check of `container`, `take` and `put`; installed only in raknet_spike's disposable world.

SDK writes prepare the fixtures and observe the Bot's slots. Every container operation is the ordinary
`/bot` command, so the whole product path runs: command, world targeting, runtime and BDS.
"""

import json
import os
import re
import time
from pathlib import Path

BOT = "RakNetSpike"
GROUP = "#boxes"
CONTAINERS = ("chest", "trapped_chest", "ender_chest", "barrel", "undyed_shulker_box", "red_shulker_box", "hopper",
              "dispenser", "dropper", "copper_chest", "waxed_oxidized_copper_chest")


def install_probe(plugin_class):
    from endstone.actor import Item
    from endstone.inventory import ItemStack
    from endstone.level import Location

    original_enable = plugin_class.on_enable

    def enable(self):
        original_enable(self)
        base = Path(os.environ["ENDBOT_CONTAINER_PROBE"])
        current = None
        origin = None

        def sample():
            nonlocal current, origin
            player = self.server.get_player(BOT)
            if player is None:
                return
            try:
                request = json.loads((base / "container-fixture.json").read_text())
            except (OSError, ValueError):
                return
            dimension = player.location.dimension
            error = None
            if current != request["id"]:
                if origin is None:
                    origin = (int(player.location.x), int(player.location.z))
                x, z = origin
                try:
                    if request.get("reset"):
                        dimension.level.time = 1000  # Zombies would push the Bot off its place at night.
                        for actor in dimension.actors:
                            if isinstance(actor, Item):
                                actor.remove()
                        # An empty floor also serves the walks after the probe, which would leave a small one.
                        depth = 5 if request.get("blocks") else 20
                        for dx in range(-4, 5):
                            for dz in range(-4, depth):
                                dimension.get_block_at(x + dx, 199, z + dz).set_type("minecraft:stone")
                                for y in range(200, 204):
                                    dimension.get_block_at(x + dx, y, z + dz).set_type("minecraft:air")
                        player.inventory.clear()
                        player.teleport(Location(dimension, x + 0.5, 200, z + 0.5, 0, 0))
                    for dx, dy, dz, name in request.get("blocks", ()):
                        dimension.get_block_at(x + dx, 200 + dy, z + dz).set_type(name)
                    for slot, name, count, title in request.get("set", ()):
                        stack = ItemStack(name, count)
                        if title:
                            meta = stack.item_meta
                            meta.display_name = title
                            stack.set_item_meta(meta)
                        player.inventory.set_item(slot, stack)
                except Exception as failure:  # noqa: BLE001 - a broken fixture must be reported, not retried forever
                    error = repr(failure)
                current = request["id"]

            def describe(item):
                name = item.item_meta.display_name if item.item_meta else None
                return [item.type.id.removeprefix("minecraft:"), item.amount, *([name] if name else [])]

            slots = {}
            for slot in range(36):
                item = player.inventory.get_item(slot)
                if item and item.amount > 0:
                    slots[str(slot + 1)] = describe(item)
            state = {"id": current, "origin": origin, "slots": slots, "error": error}
            temporary = base / "container-state.tmp"
            temporary.write_text(json.dumps(state), encoding="utf-8")
            try:
                temporary.replace(base / "container-state.json")
            except PermissionError:
                pass

        self.server.scheduler.run_task(self, sample, delay=1, period=1)

    plugin_class.on_enable = enable


def configure_fixture(root: Path, output: Path, environment: dict):
    import shutil

    source = output / "mining-plugin"
    shutil.copy2(root / "scripts/container_probe.py", source / "_endbot_container_probe.py")
    with (source / "endstone_endbot/plugin.py").open("a", encoding="utf-8") as stream:
        stream.write("\nfrom _endbot_container_probe import install_probe as install_container_probe\n"
                     "install_container_probe(EndbotPlugin)\n")
    environment["ENDBOT_CONTAINER_PROBE"] = str(output)


def exercise_containers(output: Path, console, control, wait, report, logtext):
    from e2e_consumer import replace_file

    results = report["containers"] = []
    counter = 0

    def state():
        for _ in range(50):
            try:
                return json.loads((output / "container-state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):  # Not written yet, or Windows is replacing it this moment.
                time.sleep(0.02)
        return {}

    def fixture(**request):
        nonlocal counter
        counter += 1
        temporary = output / "container-fixture.tmp"
        temporary.write_text(json.dumps({"id": counter, **request}), encoding="utf-8")
        replace_file(temporary, output / "container-fixture.json")
        wait("container fixture", lambda: state().get("id") == counter, 10)

    def setup(block, items=(), more=()):
        fixture(reset=True)  # A filled container spills when it goes, so the second reset clears that.
        time.sleep(0.4)
        fixture(reset=True, blocks=[[0, 0, 2, f"minecraft:{block}"], *more])
        fixture(set=[[slot - 1, f"minecraft:{name}", count, (*rest, None)[0]] for slot, name, count, *rest in items])
        # The plugin reports plugin-set items to the runtime within a few ticks.
        time.sleep(1)

    def send(text):
        offset = len(logtext())
        console(f"bot {BOT} {text}")
        return offset

    def answer(offset, text):
        pattern = re.compile(rf"{BOT}: (.+)")
        found = []

        def replied():
            found[:] = [line for line in pattern.findall(re.sub(r"\x1b\[[0-9;]*m|§.", "", logtext()[offset:]))
                        if " stopped: " not in line]
            return bool(found)

        wait(text, replied, 15)
        return found[-1].strip()

    def case(label, text, reply, slots=None):
        """Run one command; ``reply`` is a pattern and ``slots`` what BDS must say the Bot holds afterwards."""
        started = time.monotonic()
        got = answer(send(text), text)
        took = round(time.monotonic() - started, 2)
        time.sleep(0.4)
        held = state()["slots"]
        ok = re.search(reply, got) is not None and (slots is None or held == slots)
        results.append({"case": label, "command": text, "reply": got, "seconds": took, "slots": held, "ok": ok,
                        **({} if ok else {"expected": {"reply": reply, "slots": slots}})})
        return got

    for block in CONTAINERS:
        setup(block, [(1, "cobblestone", 8), (10, "iron_ingot", 5)])
        x, z = state()["origin"]
        place = f"{x} 200 {z + 2}"
        case(f"{block}: empty", f"container {block}", f"{block} at {place} is empty")
        case(f"{block}: put a count", f"put cobblestone 3 into {place}", f"put cobblestone x3 into {block}$",
             {"1": ["cobblestone", 5], "10": ["iron_ingot", 5]})
        if block == "hopper":
            # Nothing is below it, so it keeps what it holds.
            case("hopper: contents", "container hopper", "1: cobblestone x3")
        case(f"{block}: put all", f"put all into {block}", f"put cobblestone x5, iron_ingot x5 into {block}$", {})
        case(f"{block}: contents", f"container {block} within 4", "1: cobblestone x8, 2: iron_ingot x5")
        case(f"{block}: take a slot", f"take 2 from {block}", f"took iron_ingot x5 from {block}$",
             {"1": ["iron_ingot", 5]})
        case(f"{block}: take more than there is", f"take cobblestone 32 from {block}",
             r"took cobblestone x8 .*\(asked for 32; there are no more\)",
             {"1": ["iron_ingot", 5], "2": ["cobblestone", 8]})
        case(f"{block}: nothing there", f"take all from {block}", "Nothing moved: there are no such items")

    stones = [(slot, "stone", 64) for slot in range(1, 37)]
    pair = [[1, 0, 2, "minecraft:chest"]]
    setup("chest", stones)
    case("full chest", "put all into chest", r"put stone x1728 .*\(the container is full\)",
         {str(slot): ["stone", 64] for slot in range(28, 37)})
    case("full chest: take 4", "take stone 4 from chest", "took stone x4")
    case("full chest: room for 4 only", "put stone 10 into chest", r"put stone x4 .*\(asked for 10; the container is full\)")
    fixture(set=[[slot, "minecraft:dirt", 64, None] for slot in range(36)])
    time.sleep(1)
    case("full inventory", "take all from chest", "Nothing moved: the inventory is full")

    setup("chest", stones, pair)
    # The two blocks placed beside each other pair up only when BDS joins them.
    case("two chests: every stack", "put all into chest", "put stone x(2304|1728)")
    case("two chests: everything back", "take all from chest", "took stone x(2304|1728)",
         {str(slot): ["stone", 64] for slot in range(1, 37)})

    setup("chest", [(1, "diamond_pickaxe", 1, "Alpha"), (2, "diamond_pickaxe", 1), (3, "stone", 5, "Beta"),
                    (4, "stone", 5), (5, "ender_pearl", 10), (6, "ender_pearl", 10)])
    case("own data: put", "put all into chest", "put diamond_pickaxe x2, stone x10, ender_pearl x20 into chest$", {})
    case("own data: contents", "container chest", r"diamond_pickaxe x1 \(1561/1561\).*stone x5.*stone x5.*"
         "ender_pearl x16.*ender_pearl x4")
    case("own data: take", "take all from chest", "took", {
        "1": ["diamond_pickaxe", 1, "Alpha"], "2": ["diamond_pickaxe", 1], "3": ["stone", 5, "Beta"],
        "4": ["stone", 5], "5": ["ender_pearl", 16], "6": ["ender_pearl", 4]})
    # The ordinary transactions must know the slots a visit changed.
    case("swap after a visit", "swap 1 20", "swap 1 20 requested")
    case("drop after a visit", "drop stone", "drop stone x10 requested", {
        "20": ["diamond_pickaxe", 1, "Alpha"], "2": ["diamond_pickaxe", 1], "5": ["ender_pearl", 16],
        "6": ["ender_pearl", 4]})

    setup("undyed_shulker_box", [(1, "red_shulker_box", 1), (2, "stone", 3)])
    case("a shulker box does not go into another", "put all into undyed_shulker_box",
         r"put stone x3 .*\(the server refused the rest\)", {"1": ["red_shulker_box", 1]})

    setup("furnace", [(1, "raw_iron", 3), (2, "oak_log", 4)])
    x, z = state()["origin"]
    place = f"{x} 200 {z + 2}"
    both = {"1": ["raw_iron", 3], "2": ["oak_log", 4]}
    case("furnace: empty slots", "container furnace", f"furnace at {place}: 1: input, 2: fuel, 3: output", both)
    case("furnace: smeltable input", "put raw_iron 3 into furnace", "put raw_iron x3 into furnace$",
         {"2": ["oak_log", 4]})
    case("furnace: input listed", "container furnace", "1: input: raw_iron x3, 2: fuel, 3: output",
         {"2": ["oak_log", 4]})
    case("furnace: input is not overwritten", "put oak_log 4 into furnace", "Nothing moved: its slot is full or holds another item",
         {"2": ["oak_log", 4]})
    case("furnace: input survives the refusal", "container furnace", "1: input: raw_iron x3, 2: fuel, 3: output",
         {"2": ["oak_log", 4]})

    setup("furnace", [(1, "coal", 2)])
    case("furnace: fuel", "put coal 2 into furnace", "put coal x2 into furnace$", {})
    case("furnace: fuel listed", "container furnace", "1: input, 2: fuel: coal x2, 3: output", {})

    setup("furnace", [(1, "oak_log", 4)])
    case("furnace: forced fuel", "put oak_log 4 into furnace fuel", "put oak_log x4 into furnace$", {})
    case("furnace: forced fuel listed", "container furnace", "1: input, 2: fuel: oak_log x4, 3: output", {})

    setup("furnace", [(1, "oak_log", 4)])
    case("furnace: put all refused", "put all into furnace", "put all is not meaningful in this container",
         {"1": ["oak_log", 4]})

    setup("smoker", [(1, "beef", 2), (2, "raw_iron", 1)])
    case("smoker: food input", "put beef 2 into smoker", "put beef x2 into smoker$", {"2": ["raw_iron", 1]})
    case("smoker: input listed", "container smoker", "1: input: beef x2, 2: fuel, 3: output",
         {"2": ["raw_iron", 1]})
    case("smoker: ore refused", "put raw_iron into smoker", "The item neither smelts in this block nor burns as fuel",
         {"2": ["raw_iron", 1]})

    setup("blast_furnace", [(1, "raw_iron", 2)])
    case("blast furnace: ore input", "put raw_iron 2 into blast_furnace", "put raw_iron x2 into blast_furnace$", {})
    case("blast furnace: input listed", "container blast_furnace", "1: input: raw_iron x2, 2: fuel, 3: output", {})

    setup("furnace", [(1, "raw_iron", 1), (2, "oak_planks", 2), (3, "raw_gold", 1)])
    case("furnace output: input", "put raw_iron into furnace", "put raw_iron x1 into furnace$",
         {"2": ["oak_planks", 2], "3": ["raw_gold", 1]})
    case("furnace output: fuel", "put oak_planks 2 into furnace", "put oak_planks x2 into furnace$",
         {"3": ["raw_gold", 1]})
    case("furnace: take all ignores input and fuel", "take all from lit_furnace",
         "Nothing moved: there are no such items", {"3": ["raw_gold", 1]})
    time.sleep(16)
    case("furnace output: different input", "put raw_gold into furnace", "put raw_gold x1 into furnace$", {})
    done = "1: input: raw_gold x1, 2: fuel: oak_planks x1, 3: output"
    case("furnace output: smelted", "container furnace", f"{done}: iron_ingot x1", {})
    case("furnace: take all takes output only", "take all from furnace", "took iron_ingot x1 from furnace$",
         {"1": ["iron_ingot", 1]})

    setup("brewing_stand", [(1, "blaze_powder", 2), (2, "potion", 1), (3, "potion", 1), (4, "nether_wart", 1)])
    potions = {"2": ["potion", 1], "3": ["potion", 1], "4": ["nether_wart", 1]}
    case("brewing stand: empty slots", "container brewing_stand",
         "1: ingredient, 2: bottle 1, 3: bottle 2, 4: bottle 3, 5: fuel",
         {"1": ["blaze_powder", 2], **potions})
    case("brewing stand: fuel", "put blaze_powder into brewing_stand", "put blaze_powder x2 into brewing_stand$",
         potions)
    case("brewing stand: fuel listed", "container brewing_stand", "5: fuel: blaze_powder x[12]$", potions)
    case("brewing stand: bottles", "put potion 2 into brewing_stand", "put potion x2 into brewing_stand$",
         {"4": ["nether_wart", 1]})
    case("brewing stand: bottles listed", "container brewing_stand",
         "2: bottle 1: potion x1, 3: bottle 2: potion x1, 4: bottle 3", {"4": ["nether_wart", 1]})
    case("brewing stand: ingredient", "put nether_wart into brewing_stand", "put nether_wart x1 into brewing_stand$",
         {})
    case("brewing stand: take all takes bottles only", "take all from brewing_stand",
         "took potion x2 from brewing_stand$", {"1": ["potion", 1], "2": ["potion", 1]})
    case("brewing stand: ingredient and fuel stay", "container brewing_stand",
         r"1: ingredient: nether_wart x1, 2: bottle 1, 3: bottle 2, 4: bottle 3, 5: fuel: blaze_powder x[12]",
         {"1": ["potion", 1], "2": ["potion", 1]})

    setup("lit_furnace")
    case("lit furnace: empty slots", "container lit_furnace", "1: input, 2: fuel, 3: output", {})

    setup("chest", [(1, "stone", 5)])
    case("sneak", "sneak on", "sneak on")
    case("sneaking", "container chest", "Bot is sneaking", {"1": ["stone", 5]})
    case("sneak off", "sneak off", "sneak off")
    case("right-click leaves the chest open", "interact chest", "block interaction requested")
    time.sleep(1)
    case("a visit closes it first", "put stone 2 into chest", "put stone x2 into chest$", {"1": ["stone", 3]})
    case("crosshair", "container", "(?i)not looking at a container|not a container|is not a block")
    case("aim", "look at {} 200.5 {}".format(*(value + offset for value, offset in zip(state()["origin"], (0.5, 2.5),
                                                                                  strict=True))), "look")
    case("the container in sight", "take stone", "took stone x2 from chest$", {"1": ["stone", 5]})

    setup("chest", [(1, "stone", 5)], [[0, 1, 2, "minecraft:stone"]])
    case("a covered chest does not open", "container chest", "The container did not open", {"1": ["stone", 5]})
    setup("crafting_table", [(1, "stone", 5)])
    case("other blocks are not clicked", "container crafting_table", "Not a container Bots can use", {"1": ["stone", 5]})

    setup("chest", stones)
    offset = send("put all into chest")
    time.sleep(0.7)
    fixture(blocks=[[0, 0, 2, "minecraft:air"]])
    broken = answer(offset, "put all into a chest that breaks")
    results.append({"case": "the chest breaks during a visit", "reply": broken,
                    "ok": re.search(r"put stone x\d+ into chest", broken) is not None})
    setup("chest", [(1, "stone", 5)])
    case("the next visit works", "put all into chest", "put stone x5 into chest$", {})

    setup("chest", [(1, "stone", 5)])
    for command in (f"create {GROUP}", f"add {GROUP} {BOT}"):
        console(f"botgroup {command}")
        time.sleep(0.5)
    for label, text, reply, left in (("put", "put all into chest", "accepted 1, failed 0", {}),
                                     ("container", "container chest", "1: stone x5", {}),
                                     ("take", "take all from chest", "accepted 1, failed 0", {"1": ["stone", 5]})):
        offset = len(logtext())
        console(f"bot {GROUP} {text}")
        wait(f"{GROUP} {text}", lambda offset=offset, reply=reply: reply in logtext()[offset:], 15)
        time.sleep(0.4)
        held = state()["slots"]
        results.append({"case": f"group: {label}", "reply": reply, "slots": held, "ok": held == left,
                        **({} if held == left else {"expected": left})})
    console(f"botgroup delete {GROUP}")

    setup("chest", [(1, "stone", 5)])
    case("before a reconnect", "put all into chest", "put stone x5 into chest$", {})
    control("reconnect")
    time.sleep(2)
    wait("the Bot is back", lambda: control("status")["connectionState"] == "online", 60)
    time.sleep(3)
    case("after a reconnect", "take all from chest", "took stone x5 from chest$", {"1": ["stone", 5]})
    fixture(reset=True)  # The stages after this one walk where the container stood.

    failed = [entry["case"] for entry in results if not entry["ok"]]
    if failed:
        raise RuntimeError(f"container cases failed: {', '.join(failed)}")
