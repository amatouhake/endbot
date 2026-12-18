// The registry-driven form fields, shared by the Bot operation forms, the run form and the trigger editor.
import { describe, expect, it } from "vitest";
import registry from "../../core/src/endbot_core/operations.json";
import {
  areaClause, choicesOf, defaultValues, filterFields, filterValues, formShapes, modesOf, operationFields,
  operationParams, placeFields, runsAtOnce, SCRIPT_NAME, scriptFields, splitArea, storedArguments, triggerArguments, type Mode,
  type Variant,
} from "../src/ui/fields";

const EVENTS = (registry as any).events as Record<string, { filters: Record<string, any>; require: string[][] }>;
const BLOCK_CHANGE = EVENTS["block.change"]!;
const OPERATIONS = (registry as any).operations as Record<string, Variant[]>;

/** The shape of an operation with exactly these required fields. */
function shapeOf(op: string, ...positional: string[]): Variant {
  return OPERATIONS[op]!.find((item) => item.positional.map(([name]) => name).join(" ") === positional.join(" "))!;
}

function namesOf(item: Variant, mode: Mode | null, entityTarget = false): string[] {
  return operationFields(item, mode, entityTarget).map((field) => field.name);
}

describe("the shared field generator", () => {
  it("makes one input per block.change filter, with the area's except beside it", () => {
    const fields = filterFields(BLOCK_CHANGE.filters, BLOCK_CHANGE.require);
    expect(fields.map((field) => [field.name, field.spec.type])).toEqual([
      ["area", "area"],
      ["areaExcept", "string"],
      ["dimension", "dimension"],
      ["from", "block"],
      ["to", "block"],
    ]);
    expect(fields.find((field) => field.name === "area")?.required).toBe(true);
    expect(fields.find((field) => field.name === "areaExcept")?.required).toBe(false);
    const dimension = fields.find((field) => field.name === "dimension")!;
    expect(choicesOf(dimension.name, dimension.spec)).toEqual(["overworld", "nether", "end"]);
  });

  it("offers a filter's choices with a blank, since every filter is optional", () => {
    const fields = filterFields({ bot: { type: "bot" }, job: { type: "string", choices: ["move", "tp", "mining"] } });
    const job = fields.find((field) => field.name === "job")!;
    expect(choicesOf(job.name, job.spec)).toEqual(["move", "tp", "mining"]);
    expect(job.blank).toBe(true);
    expect(fields.find((field) => field.name === "bot")?.blank).toBe(false);
    expect(filterValues(fields, { bot: "Alice", job: "" })).toEqual({ bot: "Alice" });
  });

  it("sends an area as the clause text the server takes", () => {
    const fields = filterFields(BLOCK_CHANGE.filters, BLOCK_CHANGE.require);
    expect(filterValues(fields, { area: "0 64 0 3 65 3", dimension: "overworld" }))
      .toEqual({ area: "within 0 64 0 3 65 3", dimension: "overworld" });
    expect(filterValues(fields, {
      area: " 0 64 0 3 65 3 ", areaExcept: " 1 64 1 ", dimension: "end", from: "stone", to: "air",
    })).toEqual({
      area: "within 0 64 0 3 65 3 except 1 64 1",
      // The plugin names the end `the_end`; the page offers the shorter word.
      dimension: "the_end",
      from: "stone",
      to: "air",
    });
    expect(filterValues(fields, { area: "  ", dimension: "nether" })).toEqual({ dimension: "nether" });
  });

  it("turns the clause text back into its within and except inputs", () => {
    expect(areaClause("0 64 0", "")).toBe("within 0 64 0");
    expect(areaClause("0 64 0 3 65 3", "1 64 1")).toBe("within 0 64 0 3 65 3 except 1 64 1");
    expect(splitArea("within 0 64 0 3 65 3 except 1 64 1"))
      .toEqual({ within: "0 64 0 3 65 3", except: "1 64 1" });
    expect(splitArea("within 0 64 0")).toEqual({ within: "0 64 0", except: "" });
  });

  it("takes the run form's script parameters without the trigger's event", () => {
    const schema = [
      { name: "count", type: "number", default: 2 },
      { name: "event", type: "event" },
      { name: "loud", type: "boolean" },
    ];
    expect(scriptFields(schema).map((field) => field.name)).toEqual(["count", "loud"]);
    expect(triggerArguments(schema, { count: 7, loud: false })).toEqual(["7", "false"]);
    expect(triggerArguments(schema, {})).toEqual(["2", "false"]);
  });

  it("reads a trigger's stored arguments by name or by position, as the server does", () => {
    const schema = [
      { name: "name", type: "choice", choices: ["Miner", "Other"] },
      { name: "start", type: "pos", default: "~ ~ ~" },
      { name: "spots", type: "number", default: 2 },
      { name: "loud", type: "boolean", default: false },
      { name: "note", type: "string", default: "" },
      { name: "event", type: "event" },
    ];
    const shown = { name: "Miner", start: "1.5 64.0 -3.0", spots: 3, loud: true, note: "hello world" };
    // What the in-game trigger form stored for this schema (script_forms.trigger_filter_screen).
    expect(storedArguments(schema, ["name=Miner", "start=1.5 64.0 -3.0", "spots=3", "loud=true", "note=hello world"]))
      .toEqual(shown);
    // What this page stores, and a typed command that mixes the two in another order.
    expect(storedArguments(schema, ["Miner", "1.5 64.0 -3.0", "3", "true", "hello world"])).toEqual(shown);
    expect(storedArguments(schema, ["Miner", "note=hello world", "loud=true", "spots=3", "start=1.5 64.0 -3.0"]))
      .toEqual(shown);
    // Only a declared name makes `name=value`; anything else is the value itself, and a value may hold `=`.
    expect(storedArguments(schema, ["Miner", "0 64 0", "3", "false", "other=1"]).note).toBe("other=1");
    expect(storedArguments(schema, ["note=a=b c"]).note).toBe("a=b c");
    // A parameter left out shows its default, except a relative position, which means nothing on a page.
    expect(storedArguments(schema, ["name=Other"])).toEqual({ name: "Other", spots: 2, loud: false, note: "" });
  });

  it("shows a list the server would refuse as far as it makes sense, and never throws", () => {
    const schema = [{ name: "count", type: "number" }, { name: "loud", type: "boolean" }];
    expect(storedArguments(schema, ["count=1", "count=2", "stray"])).toEqual({ count: 1 });
    expect(storedArguments(schema, ["1", "true", "extra"])).toEqual({ count: 1, loud: true });
    expect(storedArguments(schema, undefined as any)).toEqual({});
    expect(storedArguments(schema, [3, null] as any)).toEqual({});
  });

  it("asks for a place instead of a relative default, which a page has no position to count from", () => {
    const schema = [
      { name: "start", type: "pos", default: "~ ~ ~" },
      { name: "offset", type: "pos", default: "0 64 ~2" },
      { name: "home", type: "pos", default: "0 64 0" },
      { name: "anywhere", type: "pos" },
    ];
    const fields = scriptFields(schema);
    expect(fields.map((field) => [field.name, field.required, field.spec.default])).toEqual([
      ["start", true, undefined], ["offset", true, undefined], ["home", false, "0 64 0"], ["anywhere", false, undefined],
    ]);
    expect(defaultValues(fields)).toEqual({ home: "0 64 0" });
    // The declaration the server sent is left as it was.
    expect(schema[0]!.default).toBe("~ ~ ~");
    expect(triggerArguments(schema, { start: "1 64 2", offset: "3 64 4" })).toEqual(["1 64 2", "3 64 4", "0 64 0", ""]);
  });

  it("takes the script names the store takes: 1 to 16 letters, digits or _, not starting with a digit", () => {
    for (const name of ["a", "_", "my_script", "Row2", "a234567890123456"]) expect(SCRIPT_NAME.test(name)).toBe(true);
    for (const name of ["", "2b", "my-script", "a b", "a2345678901234567", "x".repeat(64), "日本"]) {
      expect(SCRIPT_NAME.test(name)).toBe(false);
    }
  });
});

describe("the operation forms", () => {
  const REPEATING: [string, string[]][] = [
    ["interact", []], ["interact", ["x", "y", "z"]], ["interact", ["x", "y", "z", "face"]], ["interact", ["target"]],
    ["attack", []], ["attack", ["target"]], ["jump", []],
  ];

  it("offers every interact target, attack and jump the same repeat: continuous, interval, for, count and stop", () => {
    for (const [op, positional] of REPEATING) {
      const item = shapeOf(op, ...positional);
      expect(modesOf(item), op).toEqual(["once", "continuous", "interval", "stop"]);
      // An entity target here; a block type also has its area, as the test below says.
      expect(namesOf(item, null, true), op).toEqual(positional);
      expect(namesOf(item, "once", true), op).toEqual(positional);
      expect(namesOf(item, "continuous", true), op).toEqual([...positional, "ticks", "count"]);
      expect(namesOf(item, "interval", true), op).toEqual([...positional, "interval", "ticks", "count"]);
      expect(namesOf(item, "stop", true), op).toEqual(positional);
      const interval = operationFields(item, "interval").find((field) => field.name === "interval")!;
      expect(interval.required, op).toBe(true);
    }
  });

  it("asks a mode only for the clauses its command has", () => {
    // `use` holds, and counts presses.
    const use = shapeOf("use");
    expect(namesOf(use, "once")).toEqual(["hold"]);
    expect(namesOf(use, "continuous")).toEqual(["hold", "ticks", "count"]);
    expect(namesOf(use, "interval")).toEqual(["interval", "hold", "ticks", "count"]);
    // `destroy` has no interval, and its block type takes once and stop as the bare command does.
    for (const item of [shapeOf("destroy"), shapeOf("destroy", "type")]) {
      expect(modesOf(item)).toEqual(["once", "continuous", "stop"]);
      // tool best picks the item for each block; spare keeps worn tools and enchantment narrows the choice.
      expect(namesOf(item, "once").filter((name) => !["type", "area"].includes(name)))
        .toEqual(["tool", "spare", "enchantment"]);
      expect(namesOf(item, "continuous").filter((name) => name !== "type"))
        .toEqual(["ticks", "count", "tool", "spare", "enchantment", "area"]);
      expect(namesOf(item, "stop").filter((name) => name !== "type")).toEqual([]);
    }
    expect(modesOf(shapeOf("destroy", "x", "y", "z"))).toEqual([]);
    expect(namesOf(shapeOf("destroy", "x", "y", "z"), null))
      .toEqual(["x", "y", "z", "face", "tool", "spare", "enchantment"]);
    expect(namesOf(shapeOf("take", "selector"), null)).toEqual(["selector", "count", "from", "fromX", "fromY", "fromZ", "area"]);
    expect(namesOf(shapeOf("craft", "item"), null)).toEqual(["item", "count", "with", "at", "atX", "atY", "atZ", "area"]);
  });

  it("takes a container or a crafting table by name or by position, not both", () => {
    for (const [op, first, named, axis] of [["take", "selector", "from", "from"], ["put", "selector", "into", "into"],
      ["craft", "item", "at", "at"]] as const) {
      const all = operationFields(shapeOf(op, first), null);
      const position = ["X", "Y", "Z"].map((letter) => `${axis}${letter}`);
      const names = (values: Record<string, string>) => placeFields(all, values).map((field) => field.name);
      expect(names({}), op).toEqual(all.map((field) => field.name));
      expect(names({ [named]: "chest" }), op).toEqual(all.map((field) => field.name).filter((name) => !position.includes(name)));
      const values = { [position[1]!]: "0", area: "within 4" };
      expect(names(values), op).not.toContain(named);
      expect(names(values), op).not.toContain("area");
      expect(placeFields(all, values).filter((field) => field.required).map((field) => field.name), op)
        .toEqual([first, ...position]);
    }
    // Another operation's fields stay as they are.
    const destroy = operationFields(shapeOf("destroy", "x", "y", "z"), null);
    expect(placeFields(destroy, { x: "1" })).toBe(destroy);
  });

  it("offers one form per thing to ask, not one per script spelling", () => {
    const offered = (op: string) => formShapes(OPERATIONS[op]!)
      .map((item) => [...item.prefix, ...item.positional.map(([name]) => name)].join(" "));
    // `destroy x y z` already asks the face, so the shape that takes it as a fourth value adds no form.
    expect(offered("destroy")).toEqual(["", "x y z", "type"]);
    // `interact x y z` asks its repeat instead, so the face keeps its own form.
    expect(offered("interact")).toEqual(["", "x y z", "x y z face", "target"]);
    for (const [op, shapes] of Object.entries(OPERATIONS)) {
      if (op !== "destroy") expect(formShapes(shapes), op).toEqual(shapes);
      expect(new Set(offered(op)).size, op).toBe(offered(op).length);
    }
  });

  it("runs at once what needs nothing typed, and entities is one of those with its form kept", () => {
    const names = Object.keys(OPERATIONS);
    // An operation with nothing to ask at all, such as status, has always run from its button.
    const nothingToAsk = names.filter((op) => OPERATIONS[op]!.length === 1
      && OPERATIONS[op]![0]!.positional.length === 0 && Object.keys(OPERATIONS[op]![0]!.options).length === 0);
    expect(nothingToAsk).toContain("status");
    // `entities` gained a type and a limit, which only narrow the list: one click still lists (#306 Q-E2c).
    expect(names.filter((op) => runsAtOnce(OPERATIONS[op]!)).sort()).toEqual([...nothingToAsk, "entities"].sort());
    // What it may be asked is still a form, sent only when it is filled in and run.
    const entities = shapeOf("entities");
    expect(operationFields(entities, null).map((field) => [field.name, field.required]))
      .toEqual([["type", false], ["limit", false]]);
    expect(operationParams(operationFields(entities, null), null, {})).toEqual({});
    expect(operationParams(operationFields(entities, null), null, { type: "@zombie", limit: "5" }))
      .toEqual({ type: "@zombie", limit: 5 });
    // A mode is a choice to make first, a required value is typed first, and several shapes are chosen between.
    for (const op of ["jump", "use", "attack", "block", "blocks", "hold", "spawn", "tp", "entity", "drop"]) {
      expect(runsAtOnce(OPERATIONS[op]!), op).toBe(false);
    }
    expect(runsAtOnce([])).toBe(false);
  });

  it("offers an area with a block type or continuous destroying, and never with an entity or stop", () => {
    const interact = shapeOf("interact", "target");
    for (const mode of [null, "once", "continuous", "interval"] as const) {
      expect(namesOf(interact, mode).at(-1), String(mode)).toBe("area");
      expect(namesOf(interact, mode, true), String(mode)).not.toContain("area");
    }
    expect(namesOf(interact, "stop")).toEqual(["target"]);
    const typed = shapeOf("destroy", "type");
    expect(namesOf(typed, null)).toEqual(["type", "area"]);
    expect(namesOf(typed, "once")).toEqual(["type", "tool", "spare", "enchantment", "area"]);
    expect(namesOf(typed, "stop")).toEqual(["type"]);
    const bare = shapeOf("destroy");
    expect(namesOf(bare, null)).toEqual([]);
    expect(namesOf(bare, "once")).toEqual(["tool", "spare", "enchantment"]);
    expect(namesOf(bare, "stop")).toEqual([]);
    expect(namesOf(shapeOf("blocks", "type"), null)).toEqual(["type", "limit", "area"]);
  });

  it("sends the typed operation the registry takes", () => {
    const block = shapeOf("interact", "target");
    const typed = { target: " stone ", interval: "40", ticks: "", count: "5", area: "within 6" };
    expect(operationParams(operationFields(block, "interval"), "interval", typed))
      .toEqual({ target: "stone", interval: 40, count: 5, area: "within 6" });
    // What a field of another mode or target kind left behind is not sent.
    expect(operationParams(operationFields(block, "continuous", true), "continuous", { ...typed, target: "@cow" }))
      .toEqual({ mode: "continuous", target: "@cow", count: 5 });
    expect(operationParams(operationFields(block, "stop"), "stop", typed)).toEqual({ mode: "stop", target: "stone" });
    const at = shapeOf("interact", "x", "y", "z", "face");
    expect(operationParams(operationFields(at, "continuous"), "continuous", { x: "1", y: "~-1", z: "~", face: "up", ticks: 80 }))
      .toEqual({ mode: "continuous", x: 1, y: "~-1", z: "~", face: "up", ticks: 80 });
    expect(operationParams(operationFields(shapeOf("interact"), "continuous"), "continuous", { count: "3" }))
      .toEqual({ mode: "continuous", count: 3 });
    expect(operationParams(operationFields(shapeOf("jump"), "interval"), "interval", { interval: "10", count: "3" }))
      .toEqual({ interval: 10, count: 3 });
    expect(operationParams(operationFields(shapeOf("destroy", "type"), "once"), "once", { type: "oak_log" }))
      .toEqual({ mode: "once", type: "oak_log" });
  });

  it("builds only what some shape of the operation allows, whatever is chosen and filled in", () => {
    const sample = (name: string, type: string, choices?: string[]): unknown =>
      choices ? choices[0] : type === "integer" || type === "number" ? "5" : type === "coordinate" ? "~"
        : type === "boolean" ? true : type === "area" ? "within 6" : name === "target" ? "@cow" : "stone";
    for (const [op, shapes] of Object.entries(OPERATIONS)) {
      for (const item of shapes) {
        for (const mode of [null, ...modesOf(item)]) {
          for (const entityTarget of [false, true]) {
            const fields = operationFields(item, mode, entityTarget);
            const values = Object.fromEntries(fields.map(({ name, spec }) => [name, sample(name, spec.type, spec.choices)]));
            const sent = Object.keys(operationParams(fields, mode, values));
            const allowed = new Set([...item.positional.map(([name]) => name), ...Object.keys(item.options)]);
            const label = `${op} ${item.positional.map(([name]) => name).join(" ")} ${mode}`;
            expect(sent.filter((name) => !allowed.has(name)), label).toEqual([]);
            expect(item.positional.map(([name]) => name).filter((name) => !sent.includes(name)), label).toEqual([]);
            if (mode !== null && mode !== "interval") expect(item.options.mode?.choices, label).toContain(mode);
            if (mode === "stop") expect(sent, label).toEqual(["mode", ...item.positional.map(([name]) => name)]);
          }
        }
      }
    }
  });
});
