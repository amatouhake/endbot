"""Opt-in live check of `hold best` and `destroy ... tool best`; runs in raknet_spike's disposable world.

SDK writes prepare the fixtures and observe the Bot's slots. The choices are made by the ordinary `/bot` commands, so
the whole product path runs: command, inventory read (Efficiency, Silk Touch), hotbar select or swap, and BDS.

The sweep asks BDS itself what each block of the table drops to a hand, to a Silk Touch pickaxe and to shears, with
`loot spawn ... mine`, and writes `tool-drops.json`. The hand-kept lists in `endbot_core.tools` must agree with it.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

BOT = "RakNetSpike"
# A block with chance drops (seeds, saplings) is asked this many times.
ROLLS = 12
KINDS = ("hand", "silk", "shears")
CHANCE = {f"minecraft:{name}" for name in ("short_grass", "tall_grass", "fern", "large_fern")}


def install_probe(plugin_class):
    from endstone.actor import Item
    from endstone.event import BlockBreakEvent, event_handler
    from endstone.inventory import ItemStack
    from endstone.level import Location

    original_enable = plugin_class.on_enable

    @event_handler
    def on_tools_break(self, event: BlockBreakEvent):
        record = getattr(self, "_tools_breaks", None)
        if record is not None and event.player.name == BOT:
            item = event.player.inventory.item_in_main_hand
            record.append([event.block.type.removeprefix("minecraft:"),
                           item.type.id.removeprefix("minecraft:") if item and item.amount > 0 else None])

    def stack_for(name, count=1, damage=0, enchants=None):
        stack = ItemStack(f"minecraft:{name}", count)
        if damage or enchants:
            meta = stack.item_meta
            if damage:
                meta.damage = damage
            for enchantment, level in (enchants or {}).items():
                meta.add_enchant(f"minecraft:{enchantment}", level)
            stack.set_item_meta(meta)
        return stack

    def enable(self):
        original_enable(self)
        base = Path(os.environ["ENDBOT_TOOLS_PROBE"])
        self._tools_breaks = []
        current = origin = error = None
        sweep = None

        def step_sweep(dimension, x, z):
            """One block a tick: read what the last one dropped, then place the next and mine it three ways."""
            spots = {kind: x + 5 * index - 5 for index, kind in enumerate(KINDS)}
            if sweep["asked"] is not None:
                found = {kind: set() for kind in KINDS}
                for actor in dimension.actors:
                    if isinstance(actor, Item) and actor.location.y > 205:
                        kind = min(KINDS, key=lambda name: abs(spots[name] + 0.5 - actor.location.x))
                        found[kind].add(actor.item_stack.type.id.removeprefix("minecraft:"))
                        actor.remove()
                sweep["drops"][sweep["asked"]] = {kind: sorted(names) for kind, names in found.items()}
                sweep["asked"] = None
            if not sweep["left"]:
                return True
            name = sweep["left"].pop(0)
            cell = (x, 210, z + 6)
            block = dimension.get_block_at(*cell)
            block.set_type("minecraft:air", False)
            try:
                block.set_type(name, False)
            except Exception as failure:  # noqa: BLE001 - a block that cannot stand is reported, not asked
                sweep["unplaced"][name] = repr(failure)
                return False
            if dimension.get_block_at(*cell).type != name:
                sweep["unplaced"][name] = dimension.get_block_at(*cell).type
                return False
            mine = f"mine {cell[0]} {cell[1]} {cell[2]}"
            for _ in range(ROLLS):
                for kind, tail in (("hand", ""), ("silk", " mainhand"), ("shears", " shears")):
                    command = f"loot spawn {spots[kind]} 212 {z} {mine}{tail}"
                    if kind == "silk":
                        command = f"execute as {BOT} at {BOT} run {command}"
                    self.server.dispatch_command(self.server.command_sender, command)
            sweep["asked"] = name
            return False

        def sample():
            nonlocal current, origin, error, sweep
            player = self.server.get_player(BOT)
            if player is None:
                return
            try:
                request = json.loads((base / "tools-fixture.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            dimension = player.location.dimension
            if origin is None:
                origin = (int(player.location.x), int(player.location.z))
            x, z = origin
            if current != request["id"]:
                error = None
                try:
                    for actor in dimension.actors:
                        if isinstance(actor, Item):
                            actor.remove()
                    for dx in range(-4, 5):
                        for dz in range(-4, 8):
                            dimension.get_block_at(x + dx, 199, z + dz).set_type("minecraft:stone")
                            for y in range(200, 204):
                                dimension.get_block_at(x + dx, y, z + dz).set_type("minecraft:air")
                    for index, name in enumerate(request.get("blocks", ())):
                        dimension.get_block_at(x, 201, z + 2 + index).set_type(f"minecraft:{name}")
                    player.inventory.clear()
                    for slot, spec in request.get("items", {}).items():
                        player.inventory.set_item(int(slot) - 1, stack_for(**spec))
                    player.inventory.held_item_slot = 0
                    player.teleport(Location(dimension, x + 0.5, 200, z + 0.5, 0, 0))
                    self._tools_breaks = []
                    sweep = None
                    if request.get("sweep"):
                        sweep = {"left": list(request["sweep"]), "asked": None, "drops": {}, "unplaced": {}}
                except Exception as failure:  # noqa: BLE001 - a broken fixture must be reported, not retried forever
                    error = repr(failure)
                current = request["id"]
            done = None
            if sweep is not None:
                done = step_sweep(dimension, x, z)
                if done:
                    (base / "tool-drops.json").write_text(json.dumps(
                        {"drops": sweep["drops"], "unplaced": sweep["unplaced"]}, indent=1), encoding="utf-8")
                    sweep = None
                    self._tools_swept = current
            slots = {}
            for slot in range(36):
                item = player.inventory.get_item(slot)
                if item and item.amount > 0:
                    meta = item.item_meta
                    slots[str(slot + 1)] = [item.type.id.removeprefix("minecraft:"), meta.damage if meta else 0]
            state = {"id": current, "error": error, "slots": slots, "held": player.inventory.held_item_slot + 1,
                     "breaks": self._tools_breaks, "swept": getattr(self, "_tools_swept", None) == current,
                     "blocks": [dimension.get_block_at(x, 201, z + 2 + index).type.removeprefix("minecraft:")
                                for index in range(len(request.get("blocks", ())))]}
            temporary = base / "tools-state.tmp"
            temporary.write_text(json.dumps(state), encoding="utf-8")
            try:
                temporary.replace(base / "tools-state.json")
            except PermissionError:
                pass  # The next tick writes the latest state.

        self.server.scheduler.run_task(self, sample, delay=1, period=1)

    plugin_class.on_tools_break = on_tools_break
    plugin_class.on_enable = enable


def configure_fixture(root: Path, output: Path, environment: dict):
    import shutil

    source = output / "mining-plugin"
    shutil.copy2(root / "scripts/tools_probe.py", source / "_endbot_tools_probe.py")
    with (source / "endstone_endbot/plugin.py").open("a", encoding="utf-8") as stream:
        stream.write("\nfrom _endbot_tools_probe import install_probe as install_tools_probe\n"
                     "install_tools_probe(EndbotPlugin)\n")
    environment["ENDBOT_TOOLS_PROBE"] = str(output)


def drop_list_errors(drops: dict) -> list[str]:
    """Blocks where what `tools` says makes them drop differs from what BDS dropped."""
    from endbot_core import tools

    wrong = []
    for name, found in sorted(drops.items()):
        asked = {"hand": (None, False), "silk": ("minecraft:diamond_pickaxe", True), "shears": (tools.SHEARS, False)}
        said = {kind: tools.break_ticks(name, item, 0, silk)[1] for kind, (item, silk) in asked.items()}
        real = {kind: bool(found[kind]) for kind in KINDS}
        if not any(real.values()):
            continue  # Nothing makes it drop, so no choice gets it wrong.
        listed = not all(said.values())
        # An unlisted block may miss every roll of a chance drop: saplings from leaves, seeds from grass and ferns.
        chance = not listed and (real["hand"] or "_leaves" in name or name in CHANCE)
        if said != real and not chance:
            wrong.append(f"{name}: table {said}, BDS {real}")
    return wrong


def exercise_tools(output: Path, console, wait, report, logtext):
    from e2e_consumer import replace_file

    # The smoke may run from a bundle's Python, which has an installed endbot_core of its own.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core/src"))
    for name in [name for name in sys.modules if name.split(".")[0] == "endbot_core"]:
        del sys.modules[name]
    from endbot_core.tool_table import BLOCKS

    results = report["tools"] = []
    counter = 0

    def state():
        for _ in range(50):
            try:
                return json.loads((output / "tools-state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):  # Not written yet, or Windows is replacing it this moment.
                time.sleep(0.02)
        return {}

    def fixture(**request):
        nonlocal counter
        counter += 1
        temporary = output / "tools-fixture.tmp"
        temporary.write_text(json.dumps({"id": counter, **request}), encoding="utf-8")
        replace_file(temporary, output / "tools-fixture.json")
        wait("tools fixture", lambda: state().get("id") == counter, 10)
        if state()["error"]:
            raise RuntimeError(f"tools fixture: {state()['error']}")
        time.sleep(0.6)  # The selected slot and the items reach the runtime within a few ticks.

    def send(text):
        offset = len(logtext())
        console(f"bot {BOT} {text}")
        return offset

    def answer(offset, text):
        pattern = re.compile(rf"{BOT}: (.+)")
        found = []

        def replied():
            found[:] = pattern.findall(re.sub(r"\x1b\[[0-9;]*m|§.", "", logtext()[offset:]))
            return bool(found)

        wait(text, replied, 10)
        return found[0].strip()

    def record(label, ok, **details):
        results.append({"case": label, "ok": bool(ok), **details})

    def holds(label, text, reply, item, items, blocks=()):
        """Run `hold best`; BDS must then say the Bot holds ``item`` (None: an empty slot)."""
        fixture(items=items, blocks=list(blocks))
        got = answer(send(text), text)
        time.sleep(0.4)
        now = state()
        held = (now["slots"].get(str(now["held"])) or [None])[0]
        record(label, re.search(reply, got) and held == item, command=text, reply=got, held=held, want=item)

    pick = {"1": {"name": "wooden_pickaxe"}, "2": {"name": "diamond_pickaxe"}, "3": {"name": "stone_pickaxe"},
            "4": {"name": "iron_axe"}, "5": {"name": "iron_shovel"}, "20": {"name": "iron_pickaxe"}}
    holds("obsidian needs diamond", "hold best for obsidian", "diamond_pickaxe", "diamond_pickaxe", pick)
    holds("logs take the axe", "hold best for oak_log", "iron_axe", "iron_axe", pick)
    holds("dirt takes the shovel", "hold best for dirt", "iron_shovel", "iron_shovel", pick)
    holds("the block in sight", "hold best", "for oak_log", "iron_axe", pick, ["oak_log"])
    holds("leaves spend no tool", "hold best for oak_leaves", "empty hand", None, pick)
    holds("a tool in the main inventory is swapped in", "hold best for stone", "slot 20", "iron_pickaxe",
          {"1": {"name": "dirt"}, "20": {"name": "iron_pickaxe"}})
    holds("Efficiency is read", "hold best for deepslate", "iron_pickaxe", "iron_pickaxe",
          {"1": {"name": "diamond_pickaxe"}, "2": {"name": "iron_pickaxe", "enchants": {"efficiency": 5}}})
    holds("Silk Touch is read", "hold best for glass", "iron_pickaxe", "iron_pickaxe",
          {"1": {"name": "diamond_pickaxe"}, "2": {"name": "iron_pickaxe", "enchants": {"silk_touch": 1}}})
    holds("spare keeps a worn tool", "hold best for stone spare 5", "stone_pickaxe", "stone_pickaxe",
          {"1": {"name": "iron_pickaxe", "damage": 247}, "2": {"name": "stone_pickaxe"}})
    holds("an unknown block keeps the held item", "hold best for bedrock", "no break data", "wooden_pickaxe", pick)
    holds("with silk_touch takes only that enchantment", "hold best for stone with silk_touch", "stone_pickaxe",
          "stone_pickaxe", {"1": {"name": "diamond_pickaxe"},
                            "2": {"name": "stone_pickaxe", "enchants": {"silk_touch": 1}}})
    holds("with fortune takes the highest level", "hold best for diamond_ore with fortune", "fortune",
          "diamond_pickaxe", {"1": {"name": "iron_pickaxe", "enchants": {"fortune": 1}},
                              "2": {"name": "diamond_pickaxe", "enchants": {"fortune": 3}},
                              "3": {"name": "netherite_pickaxe"}})
    fixture(items={"1": {"name": "diamond_pickaxe"}})
    text = "hold best for stone with silk_touch"
    got = answer(send(text), text)
    record("with silk_touch and none carried is refused", re.search("silk_touch", got) and "requested" not in got,
           command=text, reply=got)

    def breaks(label, text, blocks, items, want, seconds=15):
        """Run a destroy; ``want`` is [block, item in hand] for each break event, in order."""
        fixture(items=items, blocks=blocks)
        offset = send(text)
        try:
            wait(label, lambda: len(state().get("breaks", [])) >= len(want), seconds)
        except Exception as error:  # noqa: BLE001 - the case below records what did happen
            print(f"tools probe: {label}: {error}")
        time.sleep(0.4)
        now = state()
        console(f"bot {BOT} destroy stop")
        time.sleep(0.3)
        record(label, now["breaks"] == want, command=text, breaks=now["breaks"], want=want, slots=now["slots"],
               log=re.sub(r"\x1b\[[0-9;]*m|§.", "", logtext()[offset:])[-600:])

    # The swap must land before the first hit: BDS would otherwise break the block with the old item.
    breaks("one block, tool swapped in first", "destroy tool best", ["stone"],
           {"1": {"name": "dirt"}, "20": {"name": "iron_pickaxe"}}, [["stone", "iron_pickaxe"]])
    breaks("one block, hotbar tool", "destroy tool best", ["oak_log"], pick, [["oak_log", "iron_axe"]])
    breaks("a loop changes tools", "destroy continuous tool best", ["stone", "oak_log", "dirt"],
           {"1": {"name": "iron_shovel"}, "2": {"name": "iron_axe"}, "3": {"name": "iron_pickaxe"}},
           [["stone", "iron_pickaxe"], ["oak_log", "iron_axe"], ["dirt", "iron_shovel"]])
    breaks("a loop over one kind keeps its tool", "destroy continuous tool best", ["stone", "stone", "stone"],
           {"1": {"name": "dirt"}, "20": {"name": "iron_pickaxe"}}, [["stone", "iron_pickaxe"]] * 3)

    breaks("with silk_touch, a loop keeps to the enchanted tool", "destroy continuous tool best with silk_touch",
           ["stone", "glass"], {"1": {"name": "diamond_pickaxe"},
                                "2": {"name": "iron_pickaxe", "enchants": {"silk_touch": 1}}},
           [["stone", "iron_pickaxe"], ["glass", "iron_pickaxe"]])

    breaks("a named tool", "destroy tool iron_axe", ["stone"],
           {"1": {"name": "iron_pickaxe"}, "20": {"name": "iron_axe"}}, [["stone", "iron_axe"]])

    # What BDS drops, against the table.
    free = sorted(name for name, (_, _, harvest) in BLOCKS.items() if harvest is None)
    fixture(items={"1": {"name": "diamond_pickaxe", "enchants": {"silk_touch": 1}}}, sweep=free)
    wait("drop sweep", lambda: state().get("swept"), 60 + len(free) // 5)
    swept = json.loads((output / "tool-drops.json").read_text(encoding="utf-8"))
    wrong = drop_list_errors(swept["drops"])
    record("drop lists agree with BDS", not wrong and any(any(found.values()) for found in swept["drops"].values()),
           asked=len(swept["drops"]), unplaced=swept["unplaced"], wrong=wrong)

    fixture()
    failed = [entry["case"] for entry in results if not entry["ok"]]
    if failed:
        raise RuntimeError(f"tool choice cases failed: {', '.join(failed)}")
