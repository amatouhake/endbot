// One place that turns registry fields into form inputs (docs/WEB.md P11, docs/EVENTS.md E10).
// The Bot operation forms, the run form and the trigger editor all draw a field with the same component,
// so a registry type gains its input once, and a trigger filter is generated exactly like an operation field.

export type Spec = {
  type: string;
  choices?: string[];
  default?: unknown;
  maxBlocks?: number;
  clause?: string;
};

/** What one input needs beyond the registry spec: where it came from, and what its label says. */
export type Field = {
  name: string;
  spec: Spec;
  required: boolean;
  /** A name to label this input with when it is not the registry name (an area's `except`, for one). */
  label?: string;
  /** A script chooses its own parameter names, so those stay as written rather than through the field table. */
  rawLabel?: boolean;
  hint?: "ticks" | "area" | "duration" | "time" | "cooldown" | "rate" | "queue";
  placeholder?: string;
  options?: { value: string; label: string }[];
  /** A select starts with an empty choice, for a value that may be left out. */
  blank?: boolean;
};

const CHOICES: Record<string, string[]> = { dimension: ["overworld", "nether", "end"] };

/** Event dimension filters are named `the_end` on the wire, as the plugin reports them; people read `end`. */
export const DIMENSION_END = "the_end";

export function choicesOf(name: string, spec: Spec): string[] | undefined {
  return spec.choices ?? CHOICES[name];
}

export function inputType(spec: Spec): "number" | "text" {
  return spec.type === "integer" || spec.type === "number" ? "number" : "text";
}

/** A typed value as the operation or trigger message takes it. */
export function convert(value: any, spec: Spec): any {
  if (spec.type === "boolean") return value === true;
  if (spec.type === "integer" || spec.type === "number") return Number(value);
  const text = String(value).trim();
  const numeric = /^-?\d+(\.\d+)?$/.test(text);
  if (spec.type === "coordinate") return numeric ? Number(text) : text;
  if (spec.type === "stringOrInteger" || spec.type === "integerOrDefault") return numeric ? Number(text) : text;
  return text;
}

/** A value for a field, with a default standing in while it has not been typed. */
export function valueOf(field: Field, values: Record<string, any>): any {
  return values[field.name] === undefined || values[field.name] === "" ? field.spec.default : values[field.name];
}

export function defaultValues(fields: Field[]): Record<string, any> {
  return Object.fromEntries(fields
    .filter((field) => field.spec.default !== undefined)
    .map((field) => [field.name, field.spec.default]));
}

/** One shape of an operation in the registry: what it must be given, what it may be, and its literal words. */
export type Variant = { positional: [string, Spec][]; options: Record<string, Spec>; prefix: string[] };
export type Mode = "once" | "continuous" | "interval" | "stop";

// Left to the typed command, as in the in-game forms.
const COMMAND_ONLY = new Set(["facing", "facingX", "facingY", "facingZ"]);
// Each mode takes only its own clauses: `interval` replaces once and continuous, and `once` has no duration.
// A shape is asked only for those it has: `destroy` has no interval, and only `use` a hold.
const MODE_FIELDS: Record<Mode, string[]> = {
  once: ["hold", "tool", "spare", "enchantment"],
  continuous: ["hold", "ticks", "count", "tool", "spare", "enchantment"],
  interval: ["interval", "hold", "ticks", "count"], stop: [],
};

export function shownOptions(item: Variant): [string, Spec][] {
  return Object.entries(item.options).filter(([name, spec]) => spec.type !== "area" && !COMMAND_ONLY.has(name));
}

/** The command's modes as buttons, as on the in-game menu's first screen. */
export function modesOf(item: Variant | undefined): Mode[] {
  const named = item?.options.mode?.choices as Mode[] | undefined;
  if (!item || !named) return [];
  return item.options.interval ? [...named.filter((name) => name !== "stop"), "interval", "stop"] : named;
}

/** The grammar takes an area with a block type, or with continuous destroying; an entity and `stop` take none. */
export function areaOffered(item: Variant, mode: Mode | null, entityTarget = false): boolean {
  if (!item.options.area) return false;
  return item.positional.length ? !entityTarget && mode !== "stop" : mode === "continuous";
}

/**
 * An operation form's inputs: what names the target, then the chosen mode's clauses, then an area where one applies.
 * `mode` is one of `modesOf(item)` or nothing yet; `entityTarget` says the one typed target is an `@` entity.
 */
export function operationFields(item: Variant, mode: Mode | null, entityTarget = false): Field[] {
  const positional = item.positional.map(([name, spec]): Field => ({ name, spec, required: true, blank: true }));
  const within = item.options.area;
  const area: Field[] = within && areaOffered(item, mode, entityTarget)
    ? [{ name: "area", spec: within, required: false, blank: true, placeholder: "within 6 except ~ ~-1 ~" }] : [];
  if (modesOf(item).length) {
    const clauses = (mode === null ? [] : MODE_FIELDS[mode]).flatMap((name): Field[] => {
      const spec = item.options[name];
      return spec ? [{ name, spec, required: name === "interval", blank: true }] : [];
    });
    return [...positional, ...clauses, ...area];
  }
  return [
    ...positional,
    ...shownOptions(item).map(([name, spec]): Field => ({ name, spec, required: false, blank: true })),
    ...area,
  ];
}

/**
 * The shapes an operation form offers. A shape that only moves an option another shape's form already asks for into
 * a required place (`destroy x y z face`, beside `destroy x y z` with its `face` input) is a second spelling for
 * scripts, not another form.
 */
export function formShapes(shapes: Variant[]): Variant[] {
  const words = (item: Variant, names: string[]) => [...item.prefix, ...names];
  const asked = (item: Variant) => words(item, operationFields(item, null).map((field) => field.name));
  const named = (item: Variant) => words(item, item.positional.map(([name]) => name));
  // The other form asks every value this shape requires, in order; what it asks after them is optional.
  const covers = (other: Variant, item: Variant) => named(item).every((word, index) => asked(other)[index] === word);
  return shapes.filter((item) => !shapes.some((other) => other !== item
    && other.positional.length < item.positional.length && covers(other, item)));
}

/**
 * Whether choosing the operation runs it at once: it has one shape, and nothing must be typed or picked first.
 * `entities` is such a one though it has inputs: its type and limit only narrow the list, so the list comes with
 * one click and the form stays under it for a narrower one. A mode is a choice to make first.
 */
export function runsAtOnce(shapes: Variant[]): boolean {
  const only = shapes.length === 1 ? shapes[0] : undefined;
  return only !== undefined && only.positional.length === 0 && modesOf(only).length === 0
    && operationFields(only, null).every((field) => !field.required);
}

// A container or a crafting table is named or given by its position, never both, and an area goes with the name.
const POSITIONS: Record<string, string[]> = {
  from: ["fromX", "fromY", "fromZ"], into: ["intoX", "intoY", "intoZ"], at: ["atX", "atY", "atZ"],
};

/** The inputs left to fill once the place was started one way: the other way goes, and a position needs all three. */
export function placeFields(fields: Field[], values: Record<string, any>): Field[] {
  const filled = (name: string) => values[name] !== undefined && String(values[name]).trim() !== "";
  for (const [named, position] of Object.entries(POSITIONS)) {
    if (!fields.some((field) => field.name === named) || !fields.some((field) => field.name === position[0])) continue;
    if (filled(named)) return fields.filter((field) => !position.includes(field.name));
    if (position.some(filled)) {
      return fields.filter((field) => field.name !== named && field.name !== "area")
        .map((field) => (position.includes(field.name) ? { ...field, required: true } : field));
    }
  }
  return fields;
}

/** The params of the typed operation a form sends. `interval` is said by its own clause, so it is no mode word. */
export function operationParams(fields: Field[], mode: Mode | null, values: Record<string, any>): Record<string, unknown> {
  const given: Record<string, unknown> = mode && mode !== "interval" ? { mode } : {};
  for (const { name, spec } of fields) {
    const value = values[name];
    if (value === undefined || value === "" || (spec.type === "boolean" && value === false)) continue;
    given[name] = convert(value, spec);
  }
  return given;
}

/** The area clause text the server reads: `within <values> [except <values>]`. */
export function areaClause(within: unknown, except: unknown = ""): string {
  const inside = String(within ?? "").trim();
  if (!inside) return "";
  const outside = String(except ?? "").trim();
  return outside ? `within ${inside} except ${outside}` : `within ${inside}`;
}

/** The canonical clause text back into the two inputs the form shows. */
export function splitArea(text: unknown): { within: string; except: string } {
  const full = String(text ?? "").trim().replace(/^within\s+/, "");
  const at = full.search(/\sexcept\s/);
  return at < 0
    ? { within: full, except: "" }
    : { within: full.slice(0, at), except: full.slice(at + " except ".length) };
}

/** The filter inputs of an event kind, in registry order. An area is its `within` values and an optional `except`. */
export function filterFields(filters: Record<string, Spec>, require: string[][] = []): Field[] {
  // A field in every alternative is needed whichever one is chosen; a field in only one is not.
  const required = new Set<string>();
  for (const name of require[0] ?? []) {
    if (require.every((names) => names.includes(name))) required.add(name);
  }
  const fields: Field[] = [];
  for (const [name, spec] of Object.entries(filters)) {
    if (spec.type === "area") {
      fields.push({
        name, spec, required: required.has(name), label: name,
        hint: "area", placeholder: "0 64 0 3 65 3",
      });
      fields.push({
        name: `${name}Except`, spec: { type: "string" }, required: false, label: "except",
        placeholder: "1 64 1",
      });
      continue;
    }
    fields.push({
      name, spec, required: required.has(name), label: name,
      hint: spec.type === "duration" ? "duration" : spec.type === "time" ? "time" : undefined,
      placeholder: spec.type === "block" ? "minecraft:stone" : undefined,
      // A filter is optional, so a list of choices needs a way to choose none.
      blank: spec.type === "dimension" || Boolean(spec.choices),
    });
  }
  return fields;
}

/** The values a filter form sends; blank filters are left out so the kind's defaults apply. */
export function filterValues(fields: Field[], values: Record<string, any>): Record<string, string | number> {
  const given: Record<string, string | number> = {};
  const areas = new Set(fields.filter((field) => field.spec.type === "area").map((field) => field.name));
  for (const field of fields) {
    if (field.spec.type === "area") {
      const text = areaClause(values[field.name], values[`${field.name}Except`]);
      if (text) given[field.name] = text;
      continue;
    }
    if (field.label === "except" && areas.has(field.name.slice(0, -"Except".length))) continue;
    const value = values[field.name];
    if (value === undefined || value === "" || (typeof value === "string" && value.trim() === "")) continue;
    if (field.spec.type === "dimension") {
      given[field.name] = value === "end" ? DIMENSION_END : String(value);
    } else if (field.spec.type === "integer") {
      given[field.name] = Number(value);
    } else {
      given[field.name] = String(value).trim();
    }
  }
  return given;
}

/** The run form's inputs for a declared schema, without the trigger's `event` parameter. */
export function scriptFields(schema: any[], groups: any[] = [], bots: any[] = []): Field[] {
  return (schema ?? []).filter((spec) => spec?.type !== "event").map((spec) => {
    const field: Field = { name: spec.name, spec, required: false, label: spec.name, rawLabel: true };
    if (spec.type === "group") {
      field.options = groups.map((group) => ({ value: `#${group.name}`, label: `#${group.name}` }));
      field.blank = true;
    } else if (spec.type === "bot") {
      field.options = bots.map((bot) => ({ value: bot.name, label: bot.name }));
      field.blank = true;
    } else if (spec.type === "choice") {
      field.options = (spec.choices ?? []).map((choice: string) => ({ value: choice, label: choice }));
    } else if (spec.type === "pos") {
      field.placeholder = "x y z";
      // `~` counts from where a player stands, and a page stands nowhere: a relative default cannot stand in
      // for a value here, so the place is asked for. In game the form fills in the player's own position.
      if (relativePosition(spec.default)) {
        const { default: _relative, ...absolute } = spec;
        field.spec = absolute;
        field.required = true;
      }
    }
    return field;
  });
}

/** The name of a stored script, as the script store takes it (`script_name` in endbot_core/script_store.py). */
export const SCRIPT_NAME = /^[A-Za-z_][A-Za-z0-9_]{0,15}$/;

function relativePosition(value: unknown): boolean {
  return typeof value === "string" && value.trim().split(/\s+/).some((token) => token.startsWith("~"));
}

// `name=value`, as the server's `split_named` reads a stored argument (core/src/endbot_core/script_params.py).
const NAMED = /^([A-Za-z_][A-Za-z0-9_]{0,31})=([\s\S]*)$/;

/**
 * Stored arguments by parameter name, read as the server reads them: positional values first, then `name=value`
 * for declared parameters in any order. The in-game form stores every argument by name and this page by
 * position. This only shows them, so a list the server would refuse is read as far as it makes sense.
 */
function namedArguments(names: string[], arguments_: unknown): Record<string, string> {
  const values: Record<string, string> = {};
  let position = 0;
  let named = false;
  for (const text of Array.isArray(arguments_) ? arguments_ : []) {
    if (typeof text !== "string") continue;
    const match = NAMED.exec(text);
    if (match && names.includes(match[1]!)) {
      named = true;
      if (!(match[1]! in values)) values[match[1]!] = match[2]!;
    } else if (!named && position < names.length) {
      values[names[position]!] = text;
      position += 1;
    }
  }
  return values;
}

/** A stored argument list as the values the read-only script parameter fields show. */
export function storedArguments(schema: any[], arguments_: string[]): Record<string, any> {
  const values: Record<string, any> = {};
  const fields = scriptFields(schema);
  const stored = namedArguments(fields.map((field) => field.name), arguments_);
  fields.forEach((field) => {
    const text = stored[field.name];
    if (text === undefined) {
      if (field.spec.default !== undefined) values[field.name] = field.spec.default;
      return;
    }
    if (field.spec.type === "number") values[field.name] = text === "" ? "" : Number(text);
    else if (field.spec.type === "boolean") values[field.name] = text === "true";
    else values[field.name] = text;
  });
  return values;
}

/** The positional arguments a trigger stores: one per run parameter, in order, defaults filling the gaps. */
export function triggerArguments(schema: any[], values: Record<string, any>): string[] {
  return scriptFields(schema).map((field) => {
    const value = valueOf(field, values);
    if (field.spec.type === "boolean") return value === true ? "true" : "false";
    return value === undefined || value === null ? "" : String(value).trim();
  });
}

/** A filter value as a read-only field shows it, mapping the wire's dimension name back to the page's. */
export function shownFilterValue(field: Field, filter: Record<string, any>): any {
  if (field.spec.type === "area") return splitArea(filter[field.name]).within;
  if (field.label === "except") return splitArea(filter[field.name.slice(0, -"Except".length)]).except;
  const value = filter[field.name];
  if (field.spec.type === "dimension" && value === DIMENSION_END) return "end";
  return value === undefined ? field.spec.default : value;
}
