"""Opt-in live check of `craft`; runs in raknet_spike's disposable world with the container probe's fixture.

The container probe's plugin hook places blocks, sets the Bot's slots and reports them back from BDS. Every craft is
the ordinary `/bot` command, so the whole product path runs: command, world targeting, runtime and BDS.
"""

import json
import re
import time
from pathlib import Path

BOT = "RakNetSpike"
GROUP = "#crafters"


def exercise_crafting(output: Path, console, control, wait, report, logtext):
    results = report["crafting"] = []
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
        temporary.write_text(json.dumps({"id": f"craft-{counter}", **request}), encoding="utf-8")
        for _ in range(50):
            try:
                temporary.replace(output / "container-fixture.json")
                break
            except PermissionError:
                time.sleep(0.02)
        wait("crafting fixture", lambda: state().get("id") == f"craft-{counter}", 10)

    def setup(items, block=None):
        fixture(reset=True, blocks=[[0, 0, 2, f"minecraft:{block}"]] if block else [])
        fixture(set=[[slot - 1, f"minecraft:{name}", count, None] for slot, (name, count) in enumerate(items, 1)])
        # The plugin reports plugin-set items to the runtime within a few ticks.
        time.sleep(1)

    def totals():
        held = {}
        for name, count, *_ in state()["slots"].values():
            held[name] = held.get(name, 0) + count
        return held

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

    def case(label, text, reply, held=None):
        """Run one command; ``reply`` is a pattern and ``held`` the item totals BDS must report afterwards."""
        started = time.monotonic()
        got = answer(send(text), text)
        took = round(time.monotonic() - started, 2)
        time.sleep(0.4)
        now = totals()
        ok = re.search(reply, got) is not None and (held is None or now == held)
        results.append({"case": label, "command": text, "reply": got, "seconds": took, "held": now, "ok": ok,
                        **({} if ok else {"expected": {"reply": reply, "held": held}})})
        return got

    # The Bot's own 2x2 grid.
    setup([("oak_planks", 4)])
    case("sticks in the 2x2 grid", "craft stick 4", "crafted stick x4$", {"oak_planks": 2, "stick": 4})
    case("rounded up to whole crafts", "craft stick 3", "crafted stick x4$", {"stick": 8})
    setup([("oak_log", 2)])
    case("planks from logs", "craft oak_planks 8", "crafted oak_planks x8$", {"oak_planks": 8})
    setup([("oak_planks", 1), ("birch_planks", 1)])
    case("any planks, two kinds", "craft stick", "crafted stick x4$", {"stick": 4})
    setup([("coal", 1), ("stick", 1)])
    case("torch", "craft torch", "crafted torch x4$", {"torch": 4})
    setup([("charcoal", 1), ("stick", 1)])
    case("torch from charcoal", "craft torch", "crafted torch x4$", {"torch": 4})
    setup([("oak_planks", 6)])
    case("ingredients run out", "craft stick 16", r"crafted stick x12 \(asked for 16; the ingredients ran out\)",
         {"stick": 12})
    case("nothing left", "craft stick", "Not enough ingredients for stick", {"stick": 12})
    case("no such recipe", "craft bedrock", "No crafting recipe makes bedrock", {"stick": 12})
    setup([("iron_ingot", 3), ("stick", 2)])
    case("3x3 needs a table", "craft iron_pickaxe", "needs a crafting table", {"iron_ingot": 3, "stick": 2})
    # Recipes that name tags and items with data, as BDS really sends them.
    for item, count, held in (("crafting_table", 1, [("crimson_planks", 4)]), ("wooden_button", 1, [("oak_planks", 1)]),
                              ("white_carpet", 3, [("white_wool", 2)]), ("iron_ingot", 9, [("iron_block", 1)]),
                              ("soul_torch", 4, [("coal", 1), ("stick", 1), ("soul_soil", 1)]),
                              ("shears", 1, [("iron_ingot", 2)]), ("red_dye", 1, [("poppy", 1)])):
        setup(held, "crafting_table")
        case(f"{item} by its recipe", f"craft {item} at crafting_table", rf"crafted {item} x{count}$", {item: count})
    # Which items carry a tag is this runtime's own list, so BDS must take every member it can pick.
    woods = ("acacia", "birch", "cherry", "crimson", "dark_oak", "jungle", "mangrove", "oak", "pale_oak", "poplar",
             "spruce", "warped")
    colors = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan",
              "purple", "blue", "brown", "green", "red", "black")
    logs = [f"{strip}{wood}_{kind}" for wood in woods for strip in ("", "stripped_")
            for kind in (("stem", "hyphae") if wood in {"crimson", "warped"} else ("log", "wood"))]
    stones = ("cobblestone", "cobbled_deepslate", "blackstone")
    for tag, made, members, count, others in (
            ("logs", "smoker", logs, 4, [("furnace", 1)]),
            ("planks", "crafting_table", [f"{wood}_planks" for wood in (*woods, "bamboo")], 4, []),
            ("wooden_slabs", "composter", [f"{wood}_slab" for wood in (*woods, "bamboo")], 7, []),
            ("wool", "painting", [f"{color}_wool" for color in colors], 1, [("stick", 8)]),
            ("coals", "copper_torch", ("coal", "charcoal"), 1, [("copper_nugget", 1), ("stick", 1)]),
            ("stone_tool_materials", "stone_sword", stones, 2, [("stick", 1)]),
            ("stone_crafting_materials", "furnace", stones, 8, []),
            ("soul_fire_base_blocks", "soul_torch", ("soul_sand", "soul_soil"), 1, [("coal", 1), ("stick", 1)]),
            ("egg", "pumpkin_pie", ("egg", "brown_egg", "blue_egg"), 1, [("pumpkin", 1), ("sugar", 1)]),
            ("metal_nuggets", "name_tag", ("iron_nugget", "gold_nugget", "copper_nugget"), 1, [("paper", 1)]),
            ("mushrooms_for_stew", "mushroom_stew", ("brown_mushroom", "red_mushroom", "shelf_mushroom"), 2,
             [("bowl", 1)])):
        for member in members:
            setup([(member, count), *others], "crafting_table")
            case(f"{tag}: {member}", f"craft {made} at crafting_table", rf"crafted {made} x\d+$")
    # `with` takes the named ingredient only, also when another one could make more.
    both = [("oak_planks", 64), ("birch_planks", 2)]
    setup(both)
    case("with one kind of planks", "craft stick 8 with birch_planks",
         r"crafted stick x4 \(asked for 8; the ingredients ran out\)$", {"oak_planks": 64, "stick": 4})
    case("with what ran out", "craft stick with birch_planks", "one craft takes birch_planks x2",
         {"oak_planks": 64, "stick": 4})
    case("with no ingredient of it", "craft stick with dirt", "No crafting recipe makes stick with dirt$")
    setup([("oak_planks", 2), ("bamboo", 2)])
    case("with another recipe's ingredient", "craft stick with bamboo", r"crafted stick x\d+$",
         {"oak_planks": 2, "stick": 1})
    setup([("oak_log", 3), ("spruce_log", 3), ("stick", 3), ("charcoal", 1)], "crafting_table")
    case("with one of two tags", "craft campfire with spruce_log at crafting_table", "crafted campfire x1$",
         {"oak_log": 3, "campfire": 1})
    # A full inventory: the output takes the slot the ingredients leave.
    setup([("oak_log", 1)] + [("cobblestone", 64)] * 35)
    case("full inventory, one log", "craft oak_planks", "crafted oak_planks x4$",
         {"oak_planks": 4, "cobblestone": 35 * 64})
    setup([("oak_planks", 64), ("oak_planks", 2)] + [("cobblestone", 64)] * 34)
    case("full inventory, a small stack frees a slot", "craft stick", "crafted stick x4$",
         {"oak_planks": 64, "stick": 4, "cobblestone": 34 * 64})
    setup([("oak_log", 2)] + [("cobblestone", 64)] * 35)
    case("full inventory, no room", "craft oak_planks", "the inventory is full", {"oak_log": 2, "cobblestone": 35 * 64})
    # The ordinary transactions must know the slots a craft changed.
    setup([("oak_planks", 4)])
    case("craft before a swap", "craft stick", "crafted stick x4$")
    case("swap after a craft", "swap 1 20", "swap 1 20 requested")
    case("drop after a craft", "drop stick", "drop stick x4 requested", {"oak_planks": 2})

    # A crafting table in front of the Bot.
    setup([("iron_ingot", 3), ("stick", 2)], "crafting_table")
    case("pickaxe at a table", "craft iron_pickaxe at crafting_table", "crafted iron_pickaxe x1$", {"iron_pickaxe": 1})
    setup([("cobblestone", 8)], "crafting_table")
    x, z = state()["origin"]
    case("furnace at a table position", f"craft furnace at {x} 200 {z + 2}", "crafted furnace x1$", {"furnace": 1})
    setup([("oak_log", 64)], "crafting_table")
    case("a big batch", "craft oak_planks 256 at crafting_table within 4", r"crafted oak_planks x\d+")
    setup([("iron_ingot", 3), ("stick", 2)], "chest")
    case("a chest is not a table", "craft iron_pickaxe at chest", "chest is not a crafting table",
         {"iron_ingot": 3, "stick": 2})
    setup([("iron_ingot", 3), ("stick", 2)], "crafting_table")
    case("sneak", "sneak on", "sneak on")
    case("sneaking at a table", "craft iron_pickaxe at crafting_table", "Bot is sneaking", {"iron_ingot": 3, "stick": 2})
    case("sneak off", "sneak off", "sneak off")
    case("after sneaking", "craft iron_pickaxe at crafting_table", "crafted iron_pickaxe x1$", {"iron_pickaxe": 1})

    setup([("oak_planks", 2)])
    for command in (f"create {GROUP}", f"add {GROUP} {BOT}"):
        console(f"botgroup {command}")
        time.sleep(0.5)
    offset = len(logtext())
    console(f"bot {GROUP} craft stick")
    wait(f"{GROUP} craft stick", lambda: "accepted 1, failed 0" in logtext()[offset:], 15)
    time.sleep(0.4)
    held = totals()
    results.append({"case": "group: craft", "held": held, "ok": held == {"stick": 4},
                    **({} if held == {"stick": 4} else {"expected": {"stick": 4}})})
    console(f"botgroup delete {GROUP}")
    fixture(reset=True)  # The stages after this one walk where the table stood.

    failed = [entry["case"] for entry in results if not entry["ok"]]
    if failed:
        raise RuntimeError(f"crafting cases failed: {', '.join(failed)}")
