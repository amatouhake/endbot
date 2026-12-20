<script lang="ts">
  // Operating a Bot or a Group, with the in-game menu's categories: anything is two clicks away and needs no scrolling.
  // The fields come from the registry (docs/WEB.md P11), so an operation added there appears here with its checks.
  import registry from "../../../core/src/endbot_core/operations.json";
  import type { Connection } from "./api";
  import { confirmDialog } from "./dialogs.svelte";
  import { equivalentOf, scriptText, type Equivalent } from "./equivalent";
  import {
    formShapes, modesOf, operationFields, operationParams, placeFields, runsAtOnce, shownOptions, type Field, type Mode,
    type Variant,
  } from "./fields";
  import FieldInput from "./FieldInput.svelte";
  import { fieldLabel, opLabel, refusalText, t } from "./i18n";

  let { connection, target, group = false, botState = "online", onchanged }: {
    connection: Connection;
    target: string;
    group?: boolean;
    botState?: string;
    onchanged: (op: string, fields: Record<string, unknown>, target: string) => void;
  } = $props();

  const OPERATIONS = (registry as unknown as { operations: Record<string, Variant[]> }).operations;

  type SectionKey = "catMove" | "catLook" | "catTp" | "catAct" | "catInventory" | "catInfo" | "catBot" | "catOther";
  const SECTIONS: { key: SectionKey; operations: string[] }[] = [
    { key: "catMove", operations: ["jump", "sprint", "sneak"] },
    { key: "catLook", operations: ["look"] },
    { key: "catTp", operations: ["tp", "goto"] },
    { key: "catAct", operations: ["attack", "destroy", "use", "interact", "dismount"] },
    { key: "catInventory", operations: ["inventory", "recipe", "hotbar", "hold", "swap", "drop", "container", "take", "put", "craft"] },
    { key: "catInfo", operations: ["status", "target", "block", "blocks", "entities", "entity"] },
    { key: "catBot", operations: ["spawn", "resume", "reconnect", "despawn", "radius", "rename", "visibility", "forget"] },
  ];
  // Whatever the registry gains appears here until someone gives it a better home.
  const PLACED = new Set(SECTIONS.flatMap((item) => item.operations));
  // Move is the pad on the movement section, and stop is always on show above this; the rest are not for the web.
  const NOT_LISTED = new Set(["move", "stop", "menu", "help", "owner", "list", "ping"]);
  const OTHERS = Object.keys(OPERATIONS).filter((name) => !PLACED.has(name) && !NOT_LISTED.has(name));
  if (OTHERS.length) SECTIONS.push({ key: "catOther", operations: OTHERS });
  // `take ... from` and `put ... into` name the container; a trigger's `from` is something else.
  const CONTAINER_FIELDS = new Set(["from", "into"]);
  // `craft ... at` names a crafting table; without it the Bot uses its own 2x2 grid.
  const TABLE_FIELDS = new Set(["at"]);
  // `destroy ... tool` takes best or an item, and `craft ... with` an ingredient.
  const ITEM_HINTS: Record<string, string> = { tool: "best, iron_pickaxe", with: "oak_planks" };
  // Asked again before running, as the in-game menu asks. Each says what it does: a forgotten Bot cannot be brought
  // back from here, and one taken offline can.
  const CONFIRM = new Set(["forget", "despawn"]);
  // The command refuses these for a Group: they need one Bot.
  const ONE_BOT_ONLY = new Set(["rename", "forget"]);
  // What the in-game menu offers a Bot that is not online; one on its way in or out can also be taken out of that.
  const WHEN_OFFLINE = new Set(["spawn", "resume", "radius", "rename", "visibility", "forget"]);
  const WHEN_BETWEEN = new Set([...WHEN_OFFLINE, "reconnect", "despawn", "status"]);
  // The grammar takes these two together.
  const PAIRED: Record<string, string> = { yaw: "pitch", pitch: "yaw" };
  const TICK_FIELDS = new Set(["ticks", "hold", "interval"]);

  const RECENT_KEY = "endbot.recentOps";
  const CATEGORY_KEY = "endbot.opCategory";
  const RECENT_COUNT = 5;

  function remembered<T>(key: string, fallback: T, valid: (value: unknown) => boolean): T {
    try {
      const value = JSON.parse(localStorage.getItem(key) ?? "null");
      return valid(value) ? value : fallback;
    } catch {
      return fallback;
    }
  }

  function keep(key: string, value: unknown): void {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      // A convenience only: the page works the same without it.
    }
  }

  let ticks = $state(20);
  let category = $state<SectionKey>(remembered(CATEGORY_KEY, "catMove", (value) => typeof value === "string"));
  let recent = $state<string[]>(remembered(RECENT_KEY, [],
    (value) => Array.isArray(value) && value.every((item) => typeof item === "string")));
  let operation = $state("");
  let variant = $state<number | null>(null);
  let mode = $state<Mode | null>(null);
  let fields = $state<Record<string, any>>({});
  let busy = $state(false);
  let results = $state<{ text: string; failed: boolean }[]>([]);
  let equivalent = $state<Equivalent | null>(null);
  let copied = $state(false);
  let copyTicket = 0;

  const sections = $derived(SECTIONS
    .map((section) => ({ key: section.key, operations: section.operations.filter(available) }))
    .filter((section) => section.operations.length > 0));
  const section = $derived(sections.find((item) => item.key === category) ?? sections[0]);
  // A section of one operation has nothing to choose between.
  const active = $derived(section?.operations.includes(operation) ? operation
    : section?.operations.length === 1 ? section.operations[0] : "");
  const shapes = $derived(formShapes(OPERATIONS[active] ?? []));
  const shape = $derived(variant !== null ? shapes[variant] : shapes[0] && hasFields(shapes[0]) ? shapes[0] : undefined);
  const toggle = $derived(shapes.length === 1 && shapes[0].positional.length === 1 && shapes[0].positional[0][1].type === "boolean");
  const inputs = $derived(toggle || !shape ? [] : placeFields(inputsOf(shape), fields));
  const entityTarget = $derived(String(fields.target ?? "").trim().startsWith("@"));
  // The server paces a repeat on a block or the crosshair; an entity is clicked as often as asked.
  const paced = $derived(active === "interact" && !entityTarget && !!shape
    && ["continuous", "interval"].includes(modeOf(shape) ?? ""));
  const recentShown = $derived(recent.filter((op) => (op === "move" ? botState === "online" : available(op))));

  function available(op: string): boolean {
    if (group) return !ONE_BOT_ONLY.has(op);
    return botState === "online" || (botState === "offline" ? WHEN_OFFLINE : WHEN_BETWEEN).has(op);
  }

  function sectionOf(op: string): SectionKey | undefined {
    return op === "move" ? "catMove" : sections.find((item) => item.operations.includes(op))?.key;
  }

  function modeOf(item: Variant): Mode | null {
    return mode && modesOf(item).includes(mode) ? mode : null;
  }

  function hasFields(item: Variant): boolean {
    return item.positional.length > 0 || shownOptions(item).length > 0;
  }

  function targetHint(): string | undefined {
    if (active === "interact") return t("interactTargetHint");
    if (active === "attack") return t("attackTargetHint");
    if (active === "container") return "chest";
    return undefined;
  }

  /** Interact's one target is an entity or a block type: both repeat, and only the block type takes an area. */
  function inputsOf(item: Variant): Field[] {
    return operationFields(item, modeOf(item), entityTarget)
      .map((field) => (field.name === "target" ? { ...field, placeholder: targetHint() }
        : CONTAINER_FIELDS.has(field.name) ? { ...field, label: "container", placeholder: t("containerHint") }
        : TABLE_FIELDS.has(field.name) ? { ...field, label: "crafting table", placeholder: t("craftingTableHint") }
        : field.name in ITEM_HINTS ? { ...field, placeholder: ITEM_HINTS[field.name] } : field));
  }

  function requiredOf(field: Field): boolean {
    const pair = PAIRED[field.name];
    return field.required || (pair !== undefined && !!fields[pair]);
  }

  function variantLabel(item: Variant): string {
    const words = [...item.prefix, ...item.positional.map(([name]) => fieldLabel(name))];
    return words.length ? words.join(" ") : t("variantPlain");
  }

  function modeLabel(name: Mode): string {
    return t(({ once: "modeOnce", continuous: "modeContinuous", interval: "modeInterval", stop: "modeStop" } as const)[name]);
  }

  function parameters(): Record<string, unknown> {
    return operationParams(inputs, shape ? modeOf(shape) : null, fields);
  }

  export async function send(op: string, params: Record<string, unknown> = {}): Promise<any> {
    busy = true;
    const aimed = target;  // the answer belongs to this target, even if the page has moved to another meanwhile
    const answer = await connection.request("op", { operation: { op, target: aimed, params } });
    busy = false;
    equivalent = equivalentOf(answer);
    copied = false;
    copyTicket += 1;
    const failed = answer.code !== "ok";
    // Replies already say which Bot they are about; only a reply with no words needs the label.
    const lines: string[] = answer.messages?.length ? answer.messages
      : [`${aimed} ${opLabel(op)}: ${failed ? refusalText(answer.code) : t("opDone")}`];
    results = [...lines.map((text) => ({ text, failed })), ...results].slice(0, 40);
    if (!failed) onchanged(op, params, aimed);
    return answer;
  }

  async function copyEquivalent(): Promise<void> {
    const luau = equivalent?.luau;
    if (luau == null) return;
    const ticket = ++copyTicket;
    try {
      await navigator.clipboard.writeText(scriptText(luau));
    } catch {
      return;
    }
    if (ticket !== copyTicket) return;
    copied = true;
    setTimeout(() => {
      if (ticket === copyTicket) copied = false;
    }, 1500);
  }

  /** Asks first where it must, then sends; null when the person said no. The page's own buttons use this too. */
  export async function confirmed(op: string, params: Record<string, unknown> = {}): Promise<any> {
    if (CONFIRM.has(op)) {
      const options = op === "despawn" ? { message: t("despawnConfirm", { name: target }) }
        : { message: t("opCannotUndo"), danger: true };
      if (!(await confirmDialog(`${target}: ${opLabel(op)}`, opLabel(op), options))) return null;
    }
    return send(op, params);
  }

  /** From this panel: what worked is offered again under Recent. */
  async function run(op: string, params: Record<string, unknown> = {}): Promise<void> {
    const answer = await confirmed(op, params);
    if (answer?.code !== "ok") return;
    recent = [op, ...recent.filter((item) => item !== op)].slice(0, RECENT_COUNT);
    keep(RECENT_KEY, recent);
  }

  function reset(): void {
    variant = null;
    mode = null;
    fields = {};
  }

  function chooseCategory(key: SectionKey): void {
    category = key;
    keep(CATEGORY_KEY, key);
    operation = "";
    reset();
  }

  function choose(op: string): void {
    operation = op;
    reset();
    // Also an operation whose inputs may all be left out (`entities`): its form stays open for a narrower ask.
    if (runsAtOnce(OPERATIONS[op])) void run(op);
  }

  function chooseRecent(op: string): void {
    const key = sectionOf(op);
    if (!key) return;
    chooseCategory(key);
    if (op !== "move") choose(op);
  }

  function chooseVariant(index: number): void {
    variant = index;
    mode = null;
    fields = {};
    if (!hasFields(shapes[index])) void run(active);
  }

  function chooseMode(name: Mode): void {
    mode = name;
    // What names the target stays typed in; a clause of the previous mode may not belong to this one.
    fields = Object.fromEntries((shape?.positional ?? []).map(([field]) => [field, fields[field]]));
    // A mode with no clauses of its own has nothing left to ask.
    if (shape && inputsOf(shape).length === 0) void run(active, { mode: name });
  }

  function step(direction: string): void {
    void run("move", { direction, ticks: Number(ticks) || 20 });
  }
</script>

<section class="card">
  <div class="card-head">
    <h2>{t("opsTitle")}</h2>
    {#if recentShown.length}
      <div class="recent" role="group" aria-label={t("opsRecent")}>
        <span class="quiet">{t("opsRecent")}</span>
        {#each recentShown as op (op)}
          <button disabled={busy} onclick={() => chooseRecent(op)}>{opLabel(op)}</button>
        {/each}
      </div>
    {/if}
  </div>
  <div class="choices categories" role="group" aria-label={t("opsCategories")}>
    {#each sections as item (item.key)}
      <button aria-pressed={section?.key === item.key} onclick={() => chooseCategory(item.key)}>{t(item.key)}</button>
    {/each}
  </div>

  {#if section?.key === "catMove"}
    <div class="quick">
      <div class="pad" role="group" aria-label={opLabel("move")}>
        <span></span>
        <button disabled={busy} aria-label={t("dirForward")} onclick={() => step("forward")}>↑</button>
        <span></span>
        <button disabled={busy} aria-label={t("dirLeft")} onclick={() => step("left")}>←</button>
        <button disabled={busy} aria-label={t("dirBackward")} onclick={() => step("backward")}>↓</button>
        <button disabled={busy} aria-label={t("dirRight")} onclick={() => step("right")}>→</button>
      </div>
      <label class="ticks">{t("forTicks")}
        <input type="number" min="1" bind:value={ticks} />
        <small class="quiet">{t("ticksHint")}</small>
      </label>
      <button disabled={busy} onclick={() => run("move", { direction: "stop" })}>{t("moveStop")}</button>
    </div>
  {/if}

  {#if section && section.operations.length > 1}
    <div class="choices operations" role="group" aria-label={t(section.key)}>
      {#each section.operations as op (op)}
        <button aria-pressed={active === op} disabled={busy} onclick={() => choose(op)}>{opLabel(op)}</button>
      {/each}
    </div>
  {/if}

  {#if active}
    <div class="op-panel">
      {#if active === "tp"}
        <div class="choices">
          <button disabled={busy} onclick={() => run("tp", { target: "me" })}>{t("tpToMe")}</button>
        </div>
      {/if}
      {#if active === "goto"}
        <div class="choices">
          <button disabled={busy} onclick={() => run("goto", { target: "me" })}>{t("walkToMe")}</button>
        </div>
      {/if}
      {#if toggle}
        <div class="choices" role="group" aria-label={opLabel(active)}>
          <button disabled={busy} onclick={() => run(active, { value: true })}>{t("switchOn")}</button>
          <button disabled={busy} onclick={() => run(active, { value: false })}>{t("switchOff")}</button>
        </div>
      {:else}
        {#if shapes.length > 1}
          <div class="choices" role="group" aria-label={t("opForm")}>
            {#each shapes as item, index}
              <button aria-pressed={shape === item} disabled={busy} onclick={() => chooseVariant(index)}>{variantLabel(item)}</button>
            {/each}
          </div>
        {/if}
        {#if modesOf(shape).length}
          <div class="choices" role="group" aria-label={fieldLabel("mode")}>
            {#each modesOf(shape) as name (name)}
              <button aria-pressed={mode === name} disabled={busy} onclick={() => chooseMode(name)}>{modeLabel(name)}</button>
            {/each}
          </div>
        {/if}
        {#if inputs.length}
          <form onsubmit={(event) => { event.preventDefault(); void run(active, parameters()); }}>
            {#each inputs as field (field.name)}
              <FieldInput {field} required={requiredOf(field)} value={fields[field.name]}
                          onchange={(next) => { fields[field.name] = next; }} />
            {/each}
            {#if inputs.some(({ name }) => TICK_FIELDS.has(name))}<p class="quiet">{t("ticksHint")}</p>{/if}
            {#if paced}<p class="quiet">{t("interactPaceHint")}</p>{/if}
            <button class="primary" disabled={busy}>{t("opRun", { op: opLabel(active) })}</button>
          </form>
        {/if}
      {/if}
    </div>
  {/if}

  {#if equivalent}
    <div class="equivalent">
      <div class="spread">
        <h3>{t("equivalentTitle")}</h3>
        {#if equivalent.luau !== null}
          <button onclick={copyEquivalent}>{copied ? t("copied") : t("copyAsScript")}</button>
        {/if}
      </div>
      <div class="equivalent-lines">
        <code>{equivalent.command}</code>
        <code>{equivalent.luau ?? ""}</code>
      </div>
    </div>
  {/if}
</section>

{#if results.length}
  <section class="card">
    <h2>{t("results")}</h2>
    <ul class="results">
      {#each results as item}<li class:failed={item.failed}>{item.text}</li>{/each}
    </ul>
  </section>
{/if}
