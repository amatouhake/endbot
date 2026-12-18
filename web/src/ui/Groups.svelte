<script lang="ts">
  import type { Connection } from "./api";
  import { confirmDialog, createDialog } from "./dialogs.svelte";
  import { ownershipLabel, refusalText, t } from "./i18n";
  import { href, leave, navigate } from "./route.svelte";

  const NAME = /^[A-Za-z_][A-Za-z0-9_]{0,15}$/;

  let { connection, status, selected, active = true, onchanged }: {
    connection: Connection;
    status: any;
    selected: string | null;
    active?: boolean;
    onchanged: () => void | Promise<void>;
  } = $props();

  let search = $state("");
  let addition = $state("");
  let busy = $state(false);
  let error = $state("");
  // How each member answered this person's latest operation on the Group, or why there is nothing to show.
  let result = $state<any>(null);
  let resultNote = $state("");

  const groups = $derived<any[]>(status?.groups ?? []);
  const shown = $derived(groups
    .filter((group) => group.name.toLowerCase().includes(search.trim().toLowerCase()))
    .toSorted((a, b) => a.name.localeCompare(b.name)));
  const current = $derived(groups.find((group) => group.name === selected));
  const outside = $derived(((status?.bots ?? []) as any[])
    .map((bot) => bot.name as string)
    .filter((name) => !current?.members.includes(name)));
  // Deleting a Group, or taking out any member, is its owner's; a Group with no owner, or an endbotd that does not say, limits nobody.
  const deletable = $derived(!current || current.own === true || current.owner == null);

  /** Anyone takes a Bot of their own out of a Group, short of emptying it; the rest is the owner's. */
  const own = (name: string): boolean =>
    ((status?.bots ?? []) as any[]).some((bot) => bot.name === name && bot.own === true);

  const exists = $derived(current !== undefined);

  /** A Group is operated on the Bots tab, so this is read again whenever its page is opened. */
  async function loadResult(history = 1): Promise<void> {
    const name = selected;
    if (!name) return;
    const answer = await connection.request("group.result", { name, history });
    if (name !== selected) return;  // the answer belongs to the Group that was open
    result = answer.code === "ok" && Array.isArray(answer.data?.rows) ? answer.data : null;
    // An endbotd from before this request has nothing to say; anything else is said in its own words.
    resultNote = result || answer.code === "unsupported" ? "" : answer.messages?.[0] ?? refusalText(answer.code);
  }

  $effect(() => {
    const open = active && exists && selected;
    result = null;
    resultNote = "";
    if (open) void loadResult();
  });

  async function ask(type: string, fields: Record<string, unknown>): Promise<boolean> {
    busy = true;
    error = "";
    const answer = await connection.request(type, fields);
    busy = false;
    if (answer.code !== "ok") {
      error = answer.messages?.[0] ?? refusalText(answer.code);
      return false;
    }
    await onchanged();
    return true;
  }

  const bare = (text: string): string => text.replace(/^#/, "");

  async function create(): Promise<void> {
    const name = await createDialog(t("groupNewTitle"), t("groupNew"), t("groupCreate"), 17, async (text) => {
      if (!NAME.test(bare(text))) return t("groupNameRule");
      const answer = await connection.request("group.create", { name: bare(text) });
      return answer.code === "ok" ? null : answer.messages?.[0] ?? refusalText(answer.code);
    });
    if (!name) return;
    error = "";
    const from = selected;
    // The new Group is in the status before its page opens, or the page says it no longer exists.
    await onchanged();
    leave("groups", from, bare(name), false);
  }

  async function remove(): Promise<void> {
    const name = selected!;
    if (!(await confirmDialog(t("groupDeleteConfirm", { name }), t("delete"), { danger: true }))) return;
    if (await ask("group.delete", { name })) leave("groups", name);
  }

  /** The Group's own visibility, which only its owner changes; the members' visibility is a Bot operation. */
  async function share(): Promise<void> {
    const visibility = current.visibility === "shared" ? "private" : "shared";
    await ask("group.visibility", { name: selected, visibility });
  }

  async function add(): Promise<void> {
    if (await ask("group.add", { name: selected, bot: addition })) addition = "";
  }
</script>

<div class="split" class:showing={selected !== null}>
  <div class="list-pane">
    <div class="list-tools">
      <div class="row">
        <input class="grow" type="search" bind:value={search} placeholder={t("search")} aria-label={t("search")} />
        <button onclick={create}>{t("new")}</button>
      </div>
    </div>
    <div class="list-scroll">
      {#if groups.length === 0}
        <p class="empty">{t("noGroups")}</p>
      {:else if shown.length === 0}
        <p class="empty">{t("noMatches")}</p>
      {:else}
        {#each shown as group (group.name)}
          <a class="item" class:current={selected === group.name} href={href("groups", group.name)}
             aria-current={selected === group.name ? "true" : undefined}
             onclick={(event) => { event.preventDefault(); error = ""; navigate("groups", group.name); }}>
            <span class="name">#{group.name}
              {#if ownershipLabel(group)}<small>{ownershipLabel(group)}</small>{/if}
            </span>
            <small>{t("members", { count: group.members.length })}</small>
          </a>
        {/each}
      {/if}
    </div>
  </div>

  <div class="detail">
    <button class="back" onclick={() => navigate("groups")}>← {t("back")}</button>
    {#if !selected}
      <p class="empty">{t("groupPick")}</p>
    {:else}
      {#if error}<p class="error" role="alert">{error}</p>{/if}
      <section class="card">
        <div class="spread">
          <h2>#{selected}</h2>
          <div class="row">
            {#if current?.own === true}
              <button disabled={busy}
                      onclick={share}>{current.visibility === "shared" ? t("makePrivate") : t("makeShared")}</button>
            {/if}
            {#if deletable}<button class="danger" disabled={busy} onclick={remove}>{t("groupDelete")}</button>{/if}
          </div>
        </div>
        {#if ownershipLabel(current)}<p class="quiet">{ownershipLabel(current)}</p>{/if}
        {#if status?.bots === null}
          <p class="gap-top quiet">{t("stoppedNoOps")}</p>
        {:else}
          <p class="gap-top">
            <a href={href("bots", `#${selected}`)}
               onclick={(event) => { event.preventDefault(); navigate("bots", `#${selected}`); }}>{t("groupOperate")}</a>
          </p>
        {/if}
      </section>
      <section class="card">
        <h2>{t("groupMembers")}</h2>
        {#if status?.bots === null}
          <p class="quiet">{t("botsUnknown")}</p>
        {:else if !current || current.members.length === 0}
          <p class="quiet">{t("noMembers")}</p>
        {:else}
          <ul class="members">
            {#each current.members as member, index (`${member}:${index}`)}
              <li>
                {#if member === null}
                  <span class="quiet">{t("memberGone")}</span>
                  <!-- It has no name left to remove it by, so the page names its place, as `#group[n]` does. -->
                  {#if deletable}
                    <button disabled={busy} onclick={() => ask("group.remove", { name: selected, index: index + 1 })}>
                      {t("groupRemove")}
                    </button>
                  {/if}
                {:else}
                  <a href={href("bots", member)} onclick={(event) => { event.preventDefault(); navigate("bots", member); }}>{member}</a>
                  {#if deletable || (current.members.length > 1 && own(member))}
                    <button disabled={busy}
                            onclick={() => ask("group.remove", { name: selected, bot: member })}>{t("groupRemove")}</button>
                  {/if}
                {/if}
              </li>
            {/each}
          </ul>
        {/if}
        {#if status?.bots !== null}
          <form class="row gap-top" onsubmit={(event) => { event.preventDefault(); void add(); }}>
            <select bind:value={addition} aria-label={t("groupAddLabel")}>
              <option value="">{t("groupAddLabel")}</option>
              {#each outside as name}<option value={name}>{name}</option>{/each}
            </select>
            <button disabled={busy || !addition}>{t("groupAdd")}</button>
          </form>
        {/if}
      </section>
      {#if result || resultNote}
        <section class="card">
          <div class="spread">
            <h2>{t("groupResult")}</h2>
            {#if result && result.total > 1}
              <div class="row">
                <button disabled={result.history >= result.total}
                        onclick={() => loadResult(result.history + 1)}>{t("groupResultOlder")}</button>
                <button disabled={result.history <= 1}
                        onclick={() => loadResult(result.history - 1)}>{t("groupResultNewer")}</button>
              </div>
            {/if}
          </div>
          {#if result}
            <p class="quiet">{result.target} {result.operation} ({result.history}/{result.total})</p>
            <ul class="members member-results">
              {#each result.rows as row (row.index)}
                <li>
                  <span>{row.name}</span>
                  <span class={row.outcome === "accepted" ? "good" : "bad"}>{row.status}</span>
                  <small class="quiet">{row.detail}</small>
                </li>
              {/each}
            </ul>
          {:else}
            <p class="quiet">{resultNote}</p>
          {/if}
        </section>
      {/if}
    {/if}
  </div>
</div>
