// Browser → real Worker and Durable Object in workerd → real endbotd, with a virtual authenticator (docs/WEB.md step 5).
import { type ChildProcessWithoutNullStreams, spawn, spawnSync } from "node:child_process";
import { createHash, createPrivateKey, createPublicKey, createSign, generateKeyPairSync, type KeyObject } from "node:crypto";
import { createServer, type Server } from "node:http";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createInterface } from "node:readline";
import { type BrowserContext, expect, type Page, test } from "@playwright/test";
import { WEB_PROTOCOL } from "../src/generated/protocol-version";

const PORT = 8787;
const ORIGIN = `http://localhost:${PORT}`;
const SHOTS = process.env.E2E_SCREENSHOTS;
const PYTHON = process.env.E2E_PYTHON ?? "python";
// The operator's own site: another site to the browser, as 127.0.0.1 and localhost are, so the real cross-site rules apply.
const SITE_PORT = PORT + 1;
const SITE = `http://127.0.0.1:${SITE_PORT}`;
const siteKey = generateKeyPairSync("ec", { namedCurve: "secp384r1" });
const site: { key: KeyObject; sub: string; lastAssertion: string; server?: Server } = {
  key: siteKey.privateKey, sub: "2535412345678901", lastAssertion: "",
};

function siteAssertion(nonce: string): string {
  const part = (value: object) => Buffer.from(JSON.stringify(value)).toString("base64url");
  const now = Math.floor(Date.now() / 1000);
  const signed = `${part({ alg: "ES384", kid: "k1", typ: "endbot-site+jwt" })}.${part({
    iss: SITE, aud: ORIGIN, sub: site.sub, gtg: "Alice", nonce, iat: now, exp: now + 60,
  })}`;
  const signature = createSign("SHA384").update(signed).sign({ key: site.key, dsaEncoding: "ieee-p1363" });
  return `${signed}.${signature.toString("base64url")}`;
}

/** What docs/WEB_DEPLOY.md asks of a site: check `return`, then serve a form that submits itself. */
function startSite(): void {
  site.server = createServer((request, response) => {
    const url = new URL(request.url ?? "/", SITE);
    if (url.pathname !== "/endbot/start" || url.searchParams.get("return") !== `${ORIGIN}/auth/site/return`) {
      response.writeHead(400).end();
      return;
    }
    site.lastAssertion = siteAssertion(url.searchParams.get("nonce") ?? "");
    response.writeHead(200, { "Content-Type": "text/html" }).end(`<!doctype html>
      <form method="post" action="${url.searchParams.get("return")}">
        <input type="hidden" name="assertion" value="${site.lastAssertion}"></form>
      <script>document.forms[0].submit();</script>`);
  }).listen(SITE_PORT, "127.0.0.1");
}

let worker: ChildProcessWithoutNullStreams;
let endbotd: ChildProcessWithoutNullStreams;
let answers: AsyncIterableIterator<string>;

async function ask(command: string): Promise<any> {
  endbotd.stdin.write(`${command}\n`);
  const { value } = await answers.next();
  return JSON.parse(value);
}

function publicKeySecret(): string {
  // The server script's fixed test key: raw public key and the same id endbotd derives.
  const der = Buffer.concat([Buffer.from("302e020100300506032b657004220420", "hex"), Buffer.from([...Array(32).keys()])]);
  const key = createPublicKey(createPrivateKey({ key: der, format: "der", type: "pkcs8" }));
  const raw = key.export({ format: "der", type: "spki" }).subarray(-32);
  return JSON.stringify({ key: raw.toString("base64url"), keyId: createHash("sha256").update(raw).digest("hex").slice(0, 16) });
}

async function waitFor(url: string): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    try {
      if ((await fetch(url)).ok) return;
    } catch { /* not up yet */ }
    await new Promise((done) => setTimeout(done, 250));
  }
  throw new Error(`${url} did not come up`);
}

test.beforeAll(async () => {
  test.setTimeout(120_000);
  const state = mkdtempSync(join(tmpdir(), "endbot-e2e-"));
  const devVars = join(state, ".dev.vars");
  writeFileSync(devVars, `ENDBOT_ORIGIN=${ORIGIN}\nENDBOTD_LINK_KEY='${publicKeySecret()}'\nAUTH_BUCKET_PER_MINUTE=1000\n`);
  worker = spawn("npx", ["wrangler", "dev", "--config", "wrangler.e2e.jsonc", "--port", String(PORT), "--env-file", devVars,
    "--persist-to", join(state, "wrangler"), "--show-interactive-dev-session=false"],
  { cwd: resolve("."), shell: true, env: { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "true" } });
  worker.stderr.on("data", (data) => process.stderr.write(data));
  await waitFor(`${ORIGIN}/api/display`);
  startSite();
  const sitePublicKey = join(state, "site.pem");
  writeFileSync(sitePublicKey, siteKey.publicKey.export({ type: "spki", format: "pem" }));
  endbotd = spawn(PYTHON, ["e2e/server.py", ORIGIN, join(state, "web-link.key"), SITE, sitePublicKey], { cwd: resolve(".") });
  endbotd.stderr.on("data", (data) => process.stderr.write(data));
  answers = createInterface({ input: endbotd.stdout })[Symbol.asyncIterator]();
  expect(JSON.parse((await answers.next()).value).ready).toBe(true);
  // The display cache arrives with the link.
  await expect.poll(async () => (await (await fetch(`${ORIGIN}/api/display`)).json()).displayName, { timeout: 30_000 })
    .toBe("E2E server");
});

test.afterAll(() => {
  site.server?.close();
  endbotd?.stdin.end();
  endbotd?.kill();
  if (worker?.pid) {
    // A leftover Worker or endbotd would answer the next run, so wait for them to go.
    if (process.platform === "win32") spawnSync("taskkill", ["/PID", String(worker.pid), "/T", "/F"]);
    else worker.kill();
  }
});

async function withAuthenticator(context: BrowserContext, page: Page): Promise<string> {
  const session = await context.newCDPSession(page);
  await session.send("WebAuthn.enable");
  const { authenticatorId } = await session.send("WebAuthn.addVirtualAuthenticator", {
    options: { protocol: "ctap2", transport: "internal", hasResidentKey: true, hasUserVerification: true,
      isUserVerified: true, automaticPresenceSimulation: true },
  });
  return authenticatorId;
}

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: join(SHOTS, `${name}.png`) });
}

function signedIn(page: Page) {
  return page.locator(".account summary");
}

async function link(page: Page): Promise<void> {
  const { code } = await ask("code");
  await page.getByLabel(/Link code|リンクコード/).fill(code);
  await page.getByRole("button", { name: /Continue|次へ/ }).click();
  await expect(signedIn(page)).toBeVisible();
}

async function start(page: Page, context: BrowserContext): Promise<void> {
  await withAuthenticator(context, page);
  await page.goto("/");
  await link(page);
}

async function tab(page: Page, name: string): Promise<void> {
  await page.getByRole("navigation").getByRole("link", { name, exact: true }).click();
}

async function devices(page: Page): Promise<void> {
  await signedIn(page).click();
  await page.getByRole("link", { name: "Devices" }).click();
  await expect(page.getByRole("heading", { name: "Passkeys" })).toBeVisible();
}

async function fitsTheScreen(page: Page): Promise<void> {
  expect(await page.evaluate(() => {
    const root = document.documentElement;
    return root.scrollWidth <= window.innerWidth && root.scrollHeight <= window.innerHeight;
  })).toBe(true);
}

test.describe.configure({ mode: "serial" });

// One player for the whole file: without this they would reach the passkey limit.
test.beforeEach(async () => {
  await ask("reset");
});

test("a code links a passkey, the session survives a reload, and a passkey signs in again", async ({ page, context }) => {
  await withAuthenticator(context, page);
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "E2E server" })).toBeVisible();
  await shot(page, "01-sign-in");
  await link(page);
  await expect(signedIn(page)).toContainText("Alice");
  await expect(page.getByRole("link", { name: /Miner_01/ })).toBeVisible();
  await shot(page, "02-bots");

  const cookies = await context.cookies();
  const session = cookies.find((cookie) => cookie.name === "__Host-endbot_session")!;
  expect(session.httpOnly).toBe(true);
  expect(session.secure).toBe(true);
  expect(session.sameSite).toBe("Strict");
  expect(await page.evaluate(() => document.cookie)).not.toContain("endbot_session");

  await page.reload();
  await expect(signedIn(page)).toContainText("Alice");

  await ask("log");
  await tab(page, "History");
  await expect(page.getByText("layer 3 done, moving down")).toBeVisible();
  await shot(page, "03-history");

  await devices(page);
  await expect(page.getByText("Type /botweb link in the game")).toBeVisible();
  await shot(page, "04-devices");

  await signedIn(page).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in with a passkey" })).toBeVisible();
  expect((await context.cookies()).find((cookie) => cookie.name === "__Host-endbot_session")).toBeUndefined();

  await page.getByRole("button", { name: "Sign in with a passkey" }).click();
  await expect(signedIn(page)).toContainText("Alice");
});

test("a second device joins with a code from the game, and the first page hears about it", async ({ browser, page, context }) => {
  await start(page, context);
  const { code } = await ask("code");

  const other = await browser.newContext({ baseURL: ORIGIN, locale: "en-US" });
  const second = await other.newPage();
  await withAuthenticator(other, second);
  await second.goto("/");
  await second.getByLabel("Link code").fill(code);
  await second.getByRole("button", { name: "Continue" }).click();
  await expect(signedIn(second)).toContainText("Alice");
  await expect(page.getByRole("alert")).toContainText("passkey was just added");
  await other.close();
});

test("a session ended elsewhere leaves nothing of the account on the page", async ({ browser, page, context }) => {
  await start(page, context);
  await devices(page);

  const other = await browser.newContext({ baseURL: ORIGIN, locale: "en-US" });
  const second = await other.newPage();
  await start(second, other);
  await devices(second);
  const row = second.getByRole("listitem").filter({ has: second.getByRole("button", { name: "Remove" }) }).last();
  await row.getByRole("button", { name: "Remove" }).click();
  // Asked on the page itself, and the page's own dialog is what carries it out.
  await second.getByRole("dialog").getByRole("button", { name: "Remove" }).click();
  await expect(page.getByRole("button", { name: "Sign in with a passkey" })).toBeVisible({ timeout: 15_000 });
  await other.close();

  await page.getByRole("button", { name: "Sign in with a passkey" }).click();
  await expect(signedIn(page)).toContainText("Alice");
  // Back on the first tab, with the earlier account's device list gone until asked for again.
  await expect(page).toHaveURL(/\/bots$/);
  await expect(page.getByRole("heading", { name: "Passkeys" })).toHaveCount(0);
});

test("a code needs no hyphen, and editing one keeps the cursor where it was", async ({ page, context }) => {
  await withAuthenticator(context, page);
  await page.goto("/");
  const field = page.getByLabel("Link code");
  const continueButton = page.getByRole("button", { name: "Continue" });
  await field.pressSequentially("k7q");
  // The hyphen is there as soon as the third symbol is.
  await expect(field).toHaveValue("K7Q-");
  await page.keyboard.press("Backspace");
  await expect(field).toHaveValue("K7Q");
  await expect(continueButton).toBeDisabled();
  await field.pressSequentially("4m2");
  await expect(field).toHaveValue("K7Q-4M2");
  await expect(continueButton).toBeEnabled();
  await field.evaluate((input: HTMLInputElement) => input.setSelectionRange(1, 1));
  await page.keyboard.press("Delete");
  await expect(field).toHaveValue("KQ4-M2");
  expect(await field.evaluate((input: HTMLInputElement) => input.selectionStart)).toBe(1);
  await page.keyboard.type("7");
  await expect(field).toHaveValue("K7Q-4M2");
  expect(await field.evaluate((input: HTMLInputElement) => input.selectionStart)).toBe(2);
  await field.fill(" k7q 4m2 extra ");
  await expect(field).toHaveValue("K7Q-4M2");
  const { code } = await ask("code");
  await field.fill(code.replace("-", ""));
  await continueButton.click();
  await expect(signedIn(page)).toBeVisible();
});

test("the page has its icon, choosing a tab moves nothing, and the page itself never scrolls", async ({ page, context }) => {
  await withAuthenticator(context, page);
  await page.goto("/");
  const icon = await page.request.get(await page.locator('link[rel="icon"]').evaluate((link: HTMLLinkElement) => link.href));
  expect(icon.headers()["content-type"]).toContain("image/png");
  await link(page);
  // The chosen tab differs by colour and underline only: the weight of its letters stays, so nothing looks shifted.
  const positions = async () => page.getByRole("navigation").getByRole("link").evaluateAll(
    (links) => links.map((link) => { const box = link.getBoundingClientRect(); return [box.left, box.width, getComputedStyle(link).fontWeight]; }));
  const first = await positions();
  for (const name of ["Scripts", "Groups", "History", "Bots"]) {
    await tab(page, name);
    expect(await positions()).toEqual(first);
    await fitsTheScreen(page);
  }
});

test("the address keeps what was chosen, through a reload and the browser's Back", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  await expect(page).toHaveURL(/\/bots\/Miner_01$/);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Miner_01" })).toBeVisible();
  await tab(page, "Groups");
  await expect(page).toHaveURL(/\/groups$/);
  await page.goBack();
  await expect(page).toHaveURL(/\/bots\/Miner_01$/);
  await expect(page.getByRole("heading", { name: "Miner_01" })).toBeVisible();
  // A tab comes back to what it showed.
  await tab(page, "History");
  await tab(page, "Bots");
  await expect(page).toHaveURL(/\/bots\/Miner_01$/);
  await page.goto("/history");
  await expect(page.getByRole("navigation").getByRole("link", { name: "History" })).toHaveAttribute("aria-current", "page");
});

test("every operation in the registry is reachable from its category", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  const categories = page.getByRole("group", { name: "Categories" }).getByRole("button");
  const reached = new Set<string>(["stop", "move"]);
  for (let index = 0; index < await categories.count(); index += 1) {
    await categories.nth(index).click();
    await expect(categories.nth(index)).toHaveAttribute("aria-pressed", "true");
    for (const name of await page.locator(".choices.operations button").allTextContents()) reached.add(name.trim());
    if (await page.locator(".choices.operations").count() === 0) reached.add((await categories.nth(index).textContent())!.trim().toLowerCase());
  }
  // Look is a category of one operation, whose panel opens by itself.
  await page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Teleport", exact: true }).click();
  await page.locator(".choices.operations").getByRole("button", { name: "goto", exact: true }).click();
  await expect(page.getByRole("button", { name: "Walk to me" })).toBeVisible();
  const registry = JSON.parse(readFileSync(resolve("../core/src/endbot_core/operations.json"), "utf-8"));
  const left = Object.keys(registry.operations).filter((name) => !reached.has(name));
  expect(left.sort()).toEqual(["help", "list", "menu", "owner", "ping"]);
});

test("an operation shows its command and Luau equivalent and offers a script copy", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  const category = (name: string) => page.getByRole("group", { name: "Categories" }).getByRole("button", { name, exact: true });
  const operations = page.locator(".choices.operations");
  const panel = page.locator(".op-panel");
  const equivalent = page.locator(".equivalent");

  await category("Act").click();
  await operations.getByRole("button", { name: "attack" }).click();
  await panel.getByRole("button", { name: "At intervals" }).click();
  await panel.getByLabel(/^interval/).fill("40");
  await panel.getByLabel(/^ticks/).fill("80");
  await panel.getByRole("button", { name: "Run attack" }).click();
  await expect(equivalent.getByRole("heading", { name: "Equivalent" })).toBeVisible();
  await expect(equivalent.locator("code").nth(0)).toHaveText(/^\/bot Miner_01 attack .*interval 40/);
  await expect(equivalent.locator("code").nth(1)).toHaveText(/^bot\("Miner_01"\):attack\(.*interval = 40/);
  // endbotd allows a session 20 requests a second (docs/WEB.md P7).
  await page.waitForTimeout(1100);

  await category("Move").click();
  await page.getByRole("button", { name: "forward" }).click();
  await expect(equivalent.locator("code").nth(0)).toHaveText("/bot Miner_01 move forward for 20");
  await expect(equivalent.locator("code").nth(1)).toHaveText('bot("Miner_01"):move("forward", {ticks = 20})');
  await expect(equivalent.getByRole("button", { name: "Copy as script" })).toBeVisible();
});

test("a Bot's state is laid out, and operations ask only what the command needs", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  await expect(page.getByText("12.5, 64, -3")).toBeVisible();
  await expect(page.getByText("18 / 20")).toBeVisible();
  const category = (name: string) => page.getByRole("group", { name: "Categories" }).getByRole("button", { name, exact: true });
  const operations = page.locator(".choices.operations");
  const panel = page.locator(".op-panel");
  // This test is far quicker than a person: each operation also reads the status twice, and endbotd allows a session
  // 20 requests a second (docs/WEB.md P7), so it pauses between groups of operations.
  const pace = () => page.waitForTimeout(1100);
  await page.getByRole("button", { name: "Stop moving" }).click();
  await expect.poll(async () => JSON.stringify(await ask("calls"))).toContain("stop");
  await page.getByRole("button", { name: "forward" }).click();
  await expect(page.getByRole("heading", { name: "Results" })).toBeVisible();
  await expect.poll(async () => JSON.stringify(await ask("calls"))).toContain("forward");
  await shot(page, "11-bot");

  // Modes are buttons: one with nothing to ask runs at once, as on the in-game menu.
  await pace();
  await category("Act").click();
  await operations.getByRole("button", { name: "attack" }).click();
  await panel.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.locator(".results")).not.toBeEmpty();
  // A mode with clauses asks only for its own: `once` has no duration, and `interval` must have its ticks.
  await panel.getByRole("button", { name: "At intervals" }).click();
  await expect(panel.getByLabel(/^interval/)).toHaveAttribute("required");
  await panel.getByLabel(/^interval/).fill("40");
  await panel.getByLabel(/^ticks/).fill("80");
  // A repeat ends after a time, a number of clicks, or both, whichever way it repeats.
  await panel.getByLabel(/^count/).fill("3");
  await shot(page, "12-bot-form");
  // Run stays on screen with the fields filled in.
  await expect(panel.getByRole("button", { name: "Run attack" })).toBeInViewport({ ratio: 1 });
  await panel.getByRole("button", { name: "Run attack" }).click();
  await expect(page.locator(".results li").first()).not.toHaveClass(/failed/);
  await tab(page, "History");
  await expect(page.getByText("attack interval 40 for 80 count 3").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  // With a target the modes are the same buttons, and the target stays typed when the mode changes.
  await pace();
  await panel.getByRole("button", { name: "target", exact: true }).click();
  await panel.getByLabel(/^target/).fill("@nearest");
  await panel.getByRole("button", { name: "At intervals" }).click();
  await expect(panel.getByLabel(/^target/)).toHaveValue("@nearest");
  await panel.getByLabel(/^interval/).fill("30");
  await panel.getByRole("button", { name: "Run attack" }).click();
  await tab(page, "History");
  await expect(page.getByText("attack @nearest interval 30").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  // An area is offered only where the grammar takes one.
  await pace();
  await operations.getByRole("button", { name: "destroy" }).click();
  await expect(panel.getByLabel(/^area/)).toHaveCount(0);
  await panel.getByRole("button", { name: "Continuously" }).click();
  await panel.getByLabel(/^area/).fill("within 6 except ~ ~-1 ~");
  await panel.getByRole("button", { name: "Run destroy" }).click();
  await tab(page, "History");
  await expect(page.getByText("destroy continuous within 6 except").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  // Interact repeats on every target, the crosshair first; only a block type takes an area, and stopping takes none.
  await pace();
  await operations.getByRole("button", { name: "interact" }).click();
  await expect(panel.getByRole("button", { name: "Continuously" })).toBeVisible();
  await panel.getByRole("button", { name: "x y z", exact: true }).click();
  await expect(panel.getByRole("button", { name: "At intervals" })).toBeVisible();
  await panel.getByRole("button", { name: "target", exact: true }).click();
  await panel.getByLabel(/^target/).fill("stone");
  await expect(panel.getByLabel(/^area/)).toBeVisible();
  await expect(panel.getByLabel(/^ticks/)).toHaveCount(0);
  await panel.getByRole("button", { name: "At intervals" }).click();
  await expect(panel.getByLabel(/^target/)).toHaveValue("stone");
  await panel.getByLabel(/^interval/).fill("40");
  await panel.getByLabel(/^count/).fill("3");
  await panel.getByLabel(/^area/).fill("within 6");
  await expect(panel.getByText("at most once every 4 ticks")).toBeVisible();
  await panel.getByRole("button", { name: "Run interact" }).click();
  await tab(page, "History");
  await expect(page.getByText("interact stone interval 40 count 3 within 6").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");
  await panel.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(panel.getByLabel(/^target/)).toHaveValue("stone");
  await expect(panel.getByLabel(/^area/)).toHaveCount(0);
  await panel.getByRole("button", { name: "Continuously" }).click();
  await expect(panel.getByLabel(/^area/)).toBeVisible();
  await panel.getByLabel(/^target/).fill("@nearest");
  await expect(panel.getByLabel(/^area/)).toHaveCount(0);
  await expect(panel.getByLabel(/^count/)).toBeVisible();
  await expect(panel.getByText("at most once every 4 ticks")).toHaveCount(0);

  // What sent nothing but a form with a free-text box before.
  await pace();
  await category("Move").click();
  await operations.getByRole("button", { name: "sprint" }).click();
  await panel.getByRole("button", { name: "On", exact: true }).click();
  await tab(page, "History");
  await expect(page.getByText("sprint on").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  await category("Teleport").click();
  await operations.getByRole("button", { name: "tp", exact: true }).click();
  await expect(panel.getByRole("button", { name: "To my position" })).toBeVisible();
  await panel.getByRole("button", { name: "x y z" }).click();
  await expect(panel.getByLabel(/^dimension/).locator("option")).toHaveText(["—", "overworld", "nether", "end"]);
  // The in-game forms leave facing to the typed command.
  await expect(panel.getByLabel(/^facing/)).toHaveCount(0);
  // The grammar takes yaw and pitch together, so filling one asks for the other.
  await expect(panel.getByLabel(/^pitch/)).not.toHaveAttribute("required");
  await panel.getByLabel(/^yaw/).fill("90");
  await expect(panel.getByLabel(/^pitch/)).toHaveAttribute("required");
  await pace();
  await panel.getByRole("button", { name: "To my position" }).click();
  await tab(page, "History");
  await expect(page.getByText("tp me").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  // A GamerTag may hold a space.
  await pace();
  await panel.getByRole("button", { name: "target", exact: true }).click();
  await panel.getByLabel(/^target/).fill("Major Nelson");
  await panel.getByRole("button", { name: "Run tp" }).click();
  await tab(page, "History");
  await expect(page.getByText("tp 'Major Nelson'").locator("visible=true").first()).toBeVisible();
  await tab(page, "Bots");

  // Forget and despawn ask first, as the in-game menu does: declining sends nothing.
  await category("Bot").click();
  await operations.getByRole("button", { name: "forget" }).click();
  await expect(page.getByRole("dialog")).toContainText("This cannot be undone here.");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  expect(JSON.stringify(await ask("calls"))).not.toContain('"forget"');

  // Despawn says what it does, which can be undone. The Log out button above the panel asks the same.
  const offline = "Take Miner_01 offline? It stays registered; resume or spawn brings it back.";
  await operations.getByRole("button", { name: "despawn" }).click();
  await expect(page.getByRole("dialog")).toContainText(offline);
  await expect(page.getByRole("dialog")).not.toContainText("cannot be undone");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await page.getByRole("button", { name: "Log out" }).locator("visible=true").first().click();
  await expect(page.getByRole("dialog")).toContainText(offline);
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  expect(JSON.stringify(await ask("calls"))).not.toContain('"despawn"');
  await page.getByRole("button", { name: "Log out" }).locator("visible=true").first().click();
  await page.getByRole("dialog").getByRole("button", { name: "despawn" }).click();
  await expect.poll(async () => JSON.stringify(await ask("calls"))).toContain('"despawn"');
  await ask("state Miner_01 online");
});

test("the entity list is one click, and its type and limit are a form under it", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  const panel = page.locator(".op-panel");
  // What the runtime was asked to list: the type and the limit of each `entities` request, in order.
  const listed = async (): Promise<unknown[]> => ((await ask("calls")) as [string, Record<string, unknown>][])
    .filter(([method]) => method === "entities")
    .map(([, params]) => [params.type ?? null, params.limit ?? null]);
  const before = (await listed()).length;
  await page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Info", exact: true }).click();
  // The plain list needs nothing typed, so its button runs it, as it did before it gained a type and a limit.
  await page.locator(".choices.operations").getByRole("button", { name: "entities", exact: true }).click();
  await expect(page.locator(".results li").first()).toContainText("no entities nearby");
  expect((await listed()).slice(before)).toEqual([[null, null]]);
  // The type and the limit stay on screen for a narrower list, sent only when they are run.
  await expect(panel.getByLabel(/^type/)).not.toHaveAttribute("required");
  await expect(panel.getByLabel(/^limit/)).not.toHaveAttribute("required");
  await panel.getByLabel(/^type/).fill("@zombie");
  await panel.getByLabel(/^limit/).fill("5");
  await panel.getByRole("button", { name: "Run entities" }).click();
  await expect.poll(async () => (await listed()).slice(before)).toEqual([[null, null], ["minecraft:zombie", 5]]);
  // It comes back under Recent like any other, and from there it is one click too.
  await page.getByRole("group", { name: "Recent" }).getByRole("button", { name: "entities", exact: true }).click();
  await expect.poll(async () => (await listed()).slice(before))
    .toEqual([[null, null], ["minecraft:zombie", 5], [null, null]]);
});

test("what was used comes back under Recent, the category is remembered, and an offline Bot offers what it can do", async ({ page, context }) => {
  await start(page, context);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  const recent = page.getByRole("group", { name: "Recent" });
  await expect(recent).toHaveCount(0);
  await page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Info", exact: true }).click();
  await page.locator(".choices.operations").getByRole("button", { name: "status" }).click();
  await expect(recent.getByRole("button", { name: "status" })).toBeVisible();
  await shot(page, "19-recent");
  await page.reload();
  await expect(recent.getByRole("button", { name: "status" })).toBeVisible();
  await expect(page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Info", exact: true }))
    .toHaveAttribute("aria-pressed", "true");
  await page.evaluate(() => localStorage.setItem("endbot.opCategory", "not a category"));
  await page.evaluate(() => localStorage.setItem("endbot.recentOps", "{broken"));
  await page.reload();
  await expect(page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Move", exact: true }))
    .toHaveAttribute("aria-pressed", "true");
  await expect(recent).toHaveCount(0);
  // Offline, only the Bot section has anything to offer, as in the in-game menu.
  await page.getByRole("link", { name: /Farmer/ }).click();
  await expect(page.getByRole("group", { name: "Categories" }).getByRole("button")).toHaveText(["Bot"]);
  await expect(page.locator(".choices.operations").getByRole("button", { name: "reconnect" })).toHaveCount(0);
  await shot(page, "20-offline");
  // On its way in, it can still be taken out, as in the in-game menu.
  await ask("state Farmer connecting");
  const categories = page.getByRole("group", { name: "Categories" });
  await expect(categories.getByRole("button", { name: "Info", exact: true })).toBeVisible({ timeout: 10_000 });
  await categories.getByRole("button", { name: "Bot", exact: true }).click();
  await expect(page.locator(".choices.operations").getByRole("button", { name: "despawn" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Log out" })).toBeVisible();
  await ask("state Farmer offline");
});

test("the list can be searched and filtered, and follows what happens elsewhere by itself", async ({ page, context }) => {
  await start(page, context);
  const list = page.locator(".list-scroll");
  await expect(list.getByRole("link")).toHaveText([/Miner_01/, /Farmer/]);
  await page.getByLabel("Sort").selectOption("name");
  await expect(list.getByRole("link")).toHaveText([/Farmer/, /Miner_01/]);
  await page.getByLabel("Search").fill("min");
  await expect(list.getByRole("link")).toHaveText([/Miner_01/]);
  await page.getByLabel("Search").fill("");
  await page.getByLabel("State").selectOption("online");
  await expect(list.getByRole("link")).toHaveText([/Miner_01/]);
  // Nobody touches this page: the Bot simply comes online.
  await ask("online Farmer");
  await expect(list.getByRole("link")).toHaveText([/Farmer/, /Miner_01/], { timeout: 10_000 });
});

test("someone else's private Bot is listed as the game lists it, and offers nothing", async ({ page, context }) => {
  await ask("private Farmer");
  await start(page, context);
  const list = page.locator(".list-scroll");
  await expect(list.getByRole("link")).toHaveText([/Miner_01/]);
  const locked = list.locator(".item.locked");
  await expect(locked).toContainText("Farmer");
  await expect(locked).toContainText("Bob · private");
  await expect(locked).toHaveAttribute("aria-disabled", "true");
  // Its address says whose it is, with no operation to try.
  await page.goto("/bots/Farmer");
  await expect(page.getByText("This Bot is private to Bob. You cannot operate it.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Operations" })).toHaveCount(0);
  await ask("unown Farmer");
  await expect(list.getByRole("link", { name: /Farmer/ })).toBeVisible({ timeout: 10_000 });
  await expect(page.getByRole("heading", { name: "Operations" })).toBeVisible();
});

test("a Bot whose name starts with a digit can be operated, and a refusal is in words", async ({ page, context }) => {
  await start(page, context);
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true").click();
  await page.getByRole("dialog").getByLabel("New Bot name").fill("2b");
  await page.getByRole("dialog").getByRole("button", { name: "Spawn" }).click();
  await expect(page).toHaveURL(/\/bots\/2b$/);
  await expect(page.getByRole("heading", { name: "2b" })).toBeVisible();
  await expect.poll(async () => JSON.stringify(await ask("calls"))).toContain('"name":"2b"');
  // An address can name what no command accepts, and the answer says so in words.
  await page.goto("/bots/a-b");
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.locator(".results li").first()).toContainText("Invalid Bot or Group name");
  // An answer with no words of its own: another connection of this session keeps using up its requests per second.
  await page.evaluate((version) => new Promise<void>((resolve) => {
    const socket = new WebSocket(`${location.origin.replace(/^http/, "ws")}/ws`);
    let id = 1;
    socket.onmessage = (message) => {
      if (JSON.parse(message.data).code === "rate_limited") resolve();
    };
    socket.onopen = () => {
      const timer = setInterval(() => socket.send(JSON.stringify({ v: version, id: id++, type: "query", what: "status" })), 5);
      (window as any).stopBurst = () => { clearInterval(timer); socket.close(); };
    };
  }), WEB_PROTOCOL);
  await expect(async () => {
    await page.getByRole("button", { name: "Start" }).click();
    await expect(page.locator(".results li").first()).toContainText("Too many attempts", { timeout: 500 });
  }).toPass({ timeout: 15_000 });
  await expect(page.locator(".results li").first()).not.toContainText("rate_limited");
  await page.evaluate(() => (window as any).stopBurst());
  await page.waitForTimeout(1100);
  await ask("remove 2b");
});

test("Groups follow the Bots in the list and offer only what a Group can do", async ({ page, context }) => {
  await start(page, context);
  await tab(page, "Groups");
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true").click();
  await page.getByRole("dialog").getByLabel("New Group name").fill("crew");
  await page.getByRole("dialog").getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { name: "#crew" })).toBeVisible();
  await tab(page, "Bots");
  const list = page.locator(".list-scroll").locator("visible=true");
  // Bots first, then Groups, whatever the earlier tests left online.
  await expect(list.getByRole("link")).toHaveText([/Farmer/, /Miner_01/, /#crew/]);
  await page.getByLabel("State").selectOption("groups");
  await expect(list.getByRole("link")).toHaveText([/#crew/]);
  await page.getByLabel("State").selectOption("online");
  await expect(list.getByRole("link")).toHaveText([/Farmer/, /Miner_01/]);
  await page.getByLabel("State").selectOption("all");
  await page.getByLabel("Search").locator("visible=true").fill("#cr");
  await expect(list.getByRole("link")).toHaveText([/#crew/]);
  await list.getByRole("link").click();
  await page.getByRole("group", { name: "Categories" }).getByRole("button", { name: "Bot", exact: true }).click();
  const offered = page.locator(".choices.operations");
  await expect(offered.getByRole("button", { name: "visibility" })).toBeVisible();
  await expect(offered.getByRole("button", { name: "forget" })).toHaveCount(0);
  await expect(offered.getByRole("button", { name: "rename" })).toHaveCount(0);
  await page.getByRole("link", { name: "Manage this Group" }).click();
  await page.getByRole("button", { name: "Delete Group" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await expect(page.getByRole("heading", { name: "#crew" })).toBeHidden();
  await tab(page, "Bots");
  await expect(page.getByText("This Group no longer exists")).toBeVisible();
});

test("a tab chosen while a Group is being deleted stays chosen", async ({ page, context }) => {
  // #285: the answer to the delete used to pull the page back to the Groups list.
  let release = () => {};
  const held = new Promise<void>((resolve) => { release = resolve; });
  let deleting: unknown = null;
  // The page asks for the status once the delete has answered; its answer arriving means the page has acted on both.
  let released = false;
  let refresh: unknown = null;
  let settled = false;
  await page.routeWebSocket("**/ws", (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => {
      const sent = typeof message === "string" ? JSON.parse(message) : null;
      if (sent?.type === "group.delete") deleting = sent.id;
      if (released && refresh === null && sent?.type === "query" && sent.what === "status") refresh = sent.id;
      server.send(message);
    });
    server.onMessage((message) => {
      const answer = typeof message === "string" ? JSON.parse(message) : null;
      if (deleting !== null && answer?.id === deleting) {
        void held.then(() => socket.send(message));
      } else {
        socket.send(message);
        if (refresh !== null && answer?.id === refresh) settled = true;
      }
    });
  });
  await start(page, context);
  await tab(page, "Groups");
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true").click();
  await page.getByRole("dialog").getByLabel("New Group name").fill("held");
  await page.getByRole("dialog").getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { name: "#held" })).toBeVisible();
  await page.getByRole("button", { name: "Delete Group" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await expect.poll(() => deleting).not.toBeNull();
  await tab(page, "Bots");
  released = true;
  release();
  await expect.poll(() => settled).toBe(true);
  await expect(page.locator(".list-scroll").locator("visible=true").getByText("#held")).toHaveCount(0);
  await expect(page).toHaveURL(/\/bots$/);
  await expect(page.getByRole("navigation").getByRole("link", { name: "Bots", exact: true }))
    .toHaveAttribute("aria-current", "page");
  // Back on Groups, the list is shown, not the deleted Group.
  await tab(page, "Groups");
  await expect(page).toHaveURL(/\/groups$/);
});

test("New is in one place on all three lists, and a refused name stays in its dialog", async ({ page, context }) => {
  await start(page, context);
  const search = page.getByLabel("Search").locator("visible=true");
  const button = page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true");
  const place = async () => [(await search.boundingBox())!.y, (await button.boundingBox())!.y, (await button.boundingBox())!.x];
  const bots = await place();
  await tab(page, "Groups");
  expect(await place()).toEqual(bots);
  await tab(page, "Scripts");
  expect(await place()).toEqual(bots);

  await tab(page, "Groups");
  await button.click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("New Group name").fill("1 bad");
  await dialog.getByRole("button", { name: "Create" }).click();
  await expect(dialog.getByRole("alert")).toContainText("Use up to 16");
  await expect(dialog.getByLabel("New Group name")).toHaveValue("1 bad");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(await page.locator(".list-scroll").locator("visible=true").getByRole("link").count()).toBe(0);

  // A script is not created until it is saved, and the list and the button both say so.
  await tab(page, "Scripts");
  await button.click();
  await expect(page.getByText("New script (not saved)")).toBeVisible();
  await expect(page.locator(".script-bar").getByRole("button", { name: "Create" })).toBeVisible();
  await expect(page).toHaveURL(/\/scripts$/);
  await shot(page, "17-script-draft");
  await page.locator(".script-bar").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("New script (not saved)")).toHaveCount(0);
});

test("a Group is created, filled, operated as a whole and deleted, and all of it is in the history", async ({ page, context }) => {
  await start(page, context);
  await tab(page, "Groups");
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true").click();
  await page.getByRole("dialog").getByLabel("New Group name").fill("miners");
  await page.getByRole("dialog").getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("heading", { name: "#miners" })).toBeVisible();
  await expect(page).toHaveURL(/\/groups\/miners$/);
  await page.getByLabel("Bot to add").selectOption("Miner_01");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByRole("button", { name: "Take out" })).toBeVisible();
  await expect(page.getByRole("link", { name: /#miners/ })).toContainText("Members: 1");
  await shot(page, "16-group");

  // Its owner sets the Group's own visibility here; the list and the page say whose it is.
  const detail = page.locator(".detail").locator("visible=true");
  await expect(detail.getByText("yours · shared")).toBeVisible();
  await detail.getByRole("button", { name: "Make private" }).click();
  await expect(detail.getByText("yours · private")).toBeVisible();
  await expect(page.getByRole("link", { name: /#miners/ })).toContainText("yours · private");
  await detail.getByRole("button", { name: "Share", exact: true }).click();
  await expect(detail.getByText("yours · shared")).toBeVisible();

  // A member whose Bot was forgotten elsewhere has no name left: it is taken out by its place in the list.
  await page.getByLabel("Bot to add").selectOption("Farmer");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  await expect(page.getByRole("link", { name: /#miners/ })).toContainText("Members: 2");
  await ask("remove Farmer");
  const gone = detail.locator(".members li").filter({ hasText: "(Bot no longer exists)" });
  await expect(gone).toBeVisible({ timeout: 10_000 });
  await gone.getByRole("button", { name: "Take out" }).click();
  await expect(page.getByRole("link", { name: /#miners/ })).toContainText("Members: 1");
  await expect(detail.locator(".members")).toContainText("Miner_01");
  await ask("state Farmer offline");

  // A Group is operated where Bots are, as in the game; managing it stays on its own tab.
  await page.getByRole("link", { name: "Operate this Group" }).click();
  await expect(page).toHaveURL(/\/bots\/%23miners$/);
  await expect(page.getByRole("heading", { name: "#miners" })).toBeVisible();
  await expect(page.locator(".members").locator("visible=true")).toContainText("Miner_01");
  await expect(page.getByRole("link", { name: /#miners/ })).toHaveAttribute("aria-current", "true");
  await shot(page, "18-group-target");
  await page.reload();
  await expect(page.getByRole("heading", { name: "#miners" })).toBeVisible();
  await page.locator(".choices.operations").getByRole("button", { name: "jump" }).click();
  await page.locator(".op-panel").getByRole("button", { name: "Once" }).click();
  await expect.poll(async () => JSON.stringify(await ask("calls"))).toContain("jump");
  await expect(page.locator(".results li").locator("visible=true").first()).toContainText("jump once: accepted 1");
  await page.getByRole("link", { name: "Manage this Group" }).click();
  await expect(page).toHaveURL(/\/groups\/miners$/);
  // The Group's page says how each member answered, which the summary on the Bots tab does not.
  const answered = detail.locator(".card").filter({ hasText: "Last operation" });
  await expect(answered).toContainText("#miners jump once");
  await expect(answered.locator(".member-results li")).toHaveText([/Miner_01\s*accepted/]);
  await shot(page, "18b-group-result");
  await page.getByRole("button", { name: "Take out" }).click();
  await expect(page.getByText("No Bots in this Group yet.").locator("visible=true")).toBeVisible();
  await page.getByRole("button", { name: "Delete Group" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("No Groups")).toBeVisible();
  await tab(page, "History");
  await expect(page.getByText("/botgroup create #miners")).toBeVisible();
  await page.getByLabel(/^Show/).selectOption("scripts");
  await expect(page.getByText("/botgroup create #miners")).toHaveCount(0);
});

test("a script is written, checked, saved, compared and run on one screen", async ({ page, context }) => {
  test.skip(!process.env.E2E_RUNNER, "needs a built Luau runner in E2E_RUNNER");
  await start(page, context);
  await tab(page, "Scripts");
  await page.getByRole("button", { name: "New", exact: true }).click();
  // The name rule is the script store's: the page says it before anything is sent.
  await expect(page.getByPlaceholder("my_script")).toHaveAttribute("maxlength", "16");
  await page.getByPlaceholder("my_script").fill("e2e-script");
  await page.locator(".script-bar").getByRole("button", { name: "Create" }).click();
  await expect(page.locator(".script-status").getByRole("alert"))
    .toContainText("Use 1 to 16 letters, digits or _ for the name, not starting with a digit.");
  await page.getByPlaceholder("my_script").fill("e2e_script");
  const editor = page.getByRole("textbox", { name: "Script source" });
  const place = async () => page.locator(".editor").boundingBox();
  await editor.click();
  await page.keyboard.press("Control+A");
  await page.keyboard.type('params {\n\n"not valid"');
  const before = await place();
  await page.getByRole("button", { name: "Check" }).click();
  await expect(page.locator(".script-status").getByRole("alert")).toBeVisible();
  // A result has its own place: the editor stays where it was.
  expect(await place()).toEqual(before);
  await shot(page, "13-script-error");
  await editor.click();
  await page.keyboard.press("Control+A");
  await page.keyboard.insertText('local a = params { param.number("count", 2) }\nlog("count " .. a.count)\n');
  await page.getByRole("button", { name: "Check" }).click();
  await expect(page.getByRole("status")).toContainText("No problems");
  await page.getByRole("button", { name: "Create" }).click();
  await expect(page.getByRole("status")).toContainText("Saved");
  await expect(page.getByRole("link", { name: /e2e_script/ })).toBeVisible();
  await expect(page).toHaveURL(/\/scripts\/e2e_script$/);

  // However long the script, only the editor scrolls.
  await editor.click();
  await page.keyboard.press("Control+End");
  await page.keyboard.insertText(Array.from({ length: 300 }, (_, line) => `-- line ${line}`).join("\n"));
  await page.keyboard.insertText('\nlog("second")\n');
  await expect(page.getByText("unsaved changes")).toBeVisible();
  await fitsTheScreen(page);
  await expect(page.getByRole("navigation")).toBeInViewport();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("status")).toContainText("Saved");

  // An action that reloads the script asks first, because what is typed would go with it.
  await editor.click();
  await page.keyboard.press("Control+End");
  await page.keyboard.insertText("-- kept\n");
  await page.getByText("More ▾").click();
  await page.getByRole("button", { name: /^(Share|Make\ private)$/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByText("unsaved changes")).toBeVisible();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("unsaved changes")).toHaveCount(0);

  // What is typed survives looking elsewhere.
  await editor.click();
  await page.keyboard.press("Control+End");
  await page.keyboard.insertText("-- draft\n");
  await tab(page, "Bots");
  await tab(page, "Scripts");
  await expect(page).toHaveURL(/\/scripts\/e2e_script$/);
  await expect(page.getByText("unsaved changes")).toBeVisible();
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("unsaved changes")).toHaveCount(0);

  await page.getByText("More ▾").click();
  await page.getByRole("button", { name: "Earlier revisions..." }).click();
  await page.getByRole("button", { name: "Compare" }).first().click();
  await expect(page.locator(".diff .added").last()).toContainText("-- draft");
  await shot(page, "14-script-history");
  await page.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "Run..." }).click();
  await expect(page.getByRole("dialog").getByLabel("count")).toHaveValue("2");
  await page.getByRole("dialog").getByLabel("count").fill("7");
  await page.getByRole("button", { name: "Start" }).click();
  await expect(page.locator(".output")).toContainText("count 7", { timeout: 15_000 });
  await shot(page, "15-script-output");

  // Renaming asks on the page, as everything else does.
  await page.getByText("More ▾").click();
  await page.getByRole("button", { name: "Rename..." }).click();
  await page.getByRole("dialog").getByRole("textbox").fill("e2e_renamed");
  await page.getByRole("dialog").getByRole("button", { name: "OK" }).click();
  await expect(page).toHaveURL(/\/scripts\/e2e_renamed$/);
  await page.getByText("More ▾").click();
  await page.getByRole("button", { name: "Remove" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete" }).click();
  await expect(page).toHaveURL(/\/scripts$/);
});

test("a trigger is created and armed after its declaration, then disabled and removed, and a shared one stays read-only", async ({ page, context }) => {
  await start(page, context);
  await ask("trigger-seed");
  await tab(page, "Scripts");
  await page.getByRole("link", { name: "Triggers", exact: true }).click();
  await expect(page).toHaveURL(/\/triggers$/);
  const list = page.locator(".list-scroll").locator("visible=true");
  await expect(list.getByRole("link", { name: /shared_bob/ })).toBeVisible();

  // Someone else's shared trigger: seen, with its state and stats, but nothing to change.
  await list.getByRole("link", { name: /shared_bob/ }).click();
  await expect(page.getByRole("heading", { name: "shared_bob" })).toBeVisible();
  await expect(page.getByText("Shared by Bob")).toBeVisible();
  await expect(page.locator(".detail").getByText("Disabled", { exact: true })).toBeVisible();
  await expect(page.locator(".detail").getByText("disabled by its owner")).toBeVisible();
  await expect(page.getByRole("button", { name: /^(Enable|Disable|Remove trigger)$/ })).toHaveCount(0);
  await page.goBack();
  await expect(page).toHaveURL(/\/triggers$/);

  // New: a script the user may run, a kind, then the generated filter and the script's parameters.
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).click();
  await expect(page).toHaveURL(/\/triggers\/new$/);
  // A select inside its label is named by the label and its chosen option ("Script —"): match the label's start.
  await page.getByRole("combobox", { name: /^Script/ }).selectOption("guard");
  await expect(page.getByText("This script asks for: observe.chat")).toBeVisible();
  await page.getByRole("combobox", { name: /^Event kind/ }).selectOption("block.change");
  await page.getByLabel(/^area/).fill("0 64 0 2 65 2");
  await page.getByLabel(/^except/).fill("1 64 1");
  await expect(page.getByLabel(/^dimension/).locator("option")).toHaveText(["—", "overworld", "nether", "end"]);
  await expect(page.getByLabel(/^from/)).toBeVisible();
  await page.getByLabel(/^count/).fill("7");
  // The page is quicker than a person: pace the requests as the other tests do (docs/WEB.md P7).
  await page.waitForTimeout(1100);
  await page.getByRole("button", { name: "Arm", exact: true }).click();
  const confirmation = page.getByRole("dialog");
  await expect(confirmation).toContainText("This script asks for: observe.chat");
  await confirmation.getByRole("button", { name: "Arm", exact: true }).click();
  await expect(page).toHaveURL(/\/triggers\/.+/);
  await expect(page.getByRole("heading", { name: "guard" })).toBeVisible();
  await expect(page.locator(".detail").getByText("Armed", { exact: true })).toBeVisible();
  await expect(list.getByRole("link", { name: /^guard/ })).toBeVisible();

  // Disable and remove it: the shared one stays.
  await page.waitForTimeout(1100);
  await page.getByRole("button", { name: "Disable", exact: true }).click();
  await expect(page.locator(".detail").getByText("Disabled", { exact: true })).toBeVisible();
  await page.waitForTimeout(1100);
  await page.getByRole("button", { name: "Remove trigger", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page).toHaveURL(/\/triggers$/);
  await expect(list.getByRole("link", { name: /^guard/ })).toHaveCount(0);
  await expect(list.getByRole("link", { name: /shared_bob/ })).toBeVisible();
});

test.describe("the trusted site", () => {
  test.beforeEach(() => {
    site.key = siteKey.privateKey;
    site.sub = "2535412345678901";
  });

  const button = (page: Page) => page.getByRole("link", { name: /Test site/ });

  test("in sign-in mode it signs a player in through a real cross-site form, with no passkey", async ({ page, context }) => {
    await ask("site sign-in");
    await page.goto("/");
    await button(page).click();
    await expect(signedIn(page)).toContainText("Alice");
    await expect(page).not.toHaveURL(/site_/);
    const cookies = await context.cookies();
    const session = cookies.find((cookie) => cookie.name === "__Host-endbot_session")!;
    expect([session.httpOnly, session.secure, session.sameSite]).toEqual([true, true, "Strict"]);
    await page.reload();
    await expect(signedIn(page)).toContainText("Alice");
    await devices(page);
    await expect(page.getByText("through the site")).toBeVisible();
    await shot(page, "21-site-sign-in");
  });

  test("in link mode it replaces the code, and the passkey it registers signs in afterwards", async ({ page, context }) => {
    await ask("site link");
    await withAuthenticator(context, page);
    await page.goto("/");
    await button(page).click();
    await expect(signedIn(page)).toContainText("Alice");
    await signedIn(page).click();
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.getByRole("button", { name: "Sign in with a passkey" }).click();
    await expect(signedIn(page)).toContainText("Alice");
  });

  test("an assertion works once, in the browser that started the flow", async ({ browser, page, context }) => {
    await ask("site sign-in");
    await page.goto("/");
    await button(page).click();
    await expect(signedIn(page)).toContainText("Alice");
    const copied = site.lastAssertion;
    const send = (request: typeof page.request) => request.post(`${ORIGIN}/auth/site/return`, {
      headers: { Origin: SITE }, form: { assertion: copied }, maxRedirects: 0,
    });
    expect((await send(context.request)).headers().location).toBe("/?site_error=site_expired");
    const other = await browser.newContext({ baseURL: ORIGIN });
    expect((await send(other.request)).headers().location).toBe("/?site_error=site_expired");
    await other.close();
  });

  test("it can never vouch for an XUID with no grant, and its key and Origin are checked", async ({ page, context }) => {
    await ask("site sign-in");
    site.sub = "2535412345670000";
    await page.goto("/");
    await button(page).click();
    await expect(page.getByRole("alert")).toContainText("no Endbot access");
    expect(await context.cookies()).not.toContainEqual(expect.objectContaining({ name: "__Host-endbot_session" }));

    site.sub = "2535412345678901";
    site.key = generateKeyPairSync("ec", { namedCurve: "secp384r1" }).privateKey;
    await button(page).click();
    await expect(page.getByRole("alert")).toContainText("sign-in was refused");
    site.key = siteKey.privateKey;

    // The right cookie and a good assertion, from a page that is not the site.
    const started = await context.request.get(`${ORIGIN}/auth/site/start`, { maxRedirects: 0 });
    const nonce = new URL(started.headers().location).searchParams.get("nonce")!;
    const refused = await context.request.post(`${ORIGIN}/auth/site/return`, {
      headers: { Origin: "https://elsewhere.example" }, form: { assertion: siteAssertion(nonce) }, maxRedirects: 0,
    });
    expect(refused.headers().location).toBe("/?site_error=site_refused");
    expect(await context.cookies()).not.toContainEqual(expect.objectContaining({ name: "__Host-endbot_session" }));
  });
});

test("a wrong code says so", async ({ page, context }) => {
  await withAuthenticator(context, page);
  await page.goto("/");
  await page.getByLabel("Link code").fill("AAAAAA");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("alert")).toContainText("not right");
  await shot(page, "05-wrong-code");
});

test("on a phone a list and its detail are two screens, with a way back", async ({ page, context }) => {
  await page.setViewportSize({ width: 375, height: 700 });
  await withAuthenticator(context, page);
  await page.goto("/");
  await shot(page, "06-phone-sign-in");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await link(page);
  const item = page.getByRole("link", { name: /Miner_01/ });
  await expect(item).toBeVisible();
  await shot(page, "07-phone-list");
  await fitsTheScreen(page);
  await item.click();
  await expect(page.getByRole("heading", { name: "Miner_01" })).toBeVisible();
  await expect(item).toBeHidden();
  await shot(page, "08-phone-detail");
  await fitsTheScreen(page);
  await page.getByRole("button", { name: /Back$/ }).click();
  await expect(item).toBeVisible();
  await devices(page);
  await fitsTheScreen(page);
});

test("Japanese follows the browser", async ({ browser }) => {
  const context = await browser.newContext({ baseURL: ORIGIN, locale: "ja-JP" });
  const page = await context.newPage();
  await withAuthenticator(context, page);
  await page.goto("/");
  await expect(page.getByRole("button", { name: "パスキーでサインイン" })).toBeVisible();
  await shot(page, "09-ja-sign-in");
  await link(page);
  await expect(page.getByRole("navigation").getByRole("link", { name: "スクリプト" })).toBeVisible();
  await expect(page.getByText("オンライン", { exact: true }).first()).toBeVisible();
  await shot(page, "10-ja-bots");
  await context.close();
});

test("the page keeps to its Content-Security-Policy", async ({ page, context }) => {
  const violations: string[] = [];
  page.on("console", (message) => {
    if (/Content Security Policy/i.test(message.text())) violations.push(message.text());
  });
  await withAuthenticator(context, page);
  const response = await page.goto("/");
  expect(response!.headers()["content-security-policy"]).toContain("default-src 'self'");
  await expect(page.getByRole("heading", { name: "E2E server" })).toBeVisible();
  await link(page);
  await page.getByRole("link", { name: /Miner_01/ }).click();
  await expect(page.getByRole("heading", { name: "Miner_01" })).toBeVisible();
  for (const name of ["Groups", "History", "Bots"]) await tab(page, name);
  await devices(page);
  await tab(page, "Scripts");
  await page.getByRole("button", { name: "New", exact: true }).click();
  await expect(page.getByRole("textbox", { name: "Script source" })).toBeVisible();
  expect(violations).toEqual([]);
});

test("a broken address still opens the page", async ({ page, context }) => {
  await withAuthenticator(context, page);
  await page.goto("/bots/%E0%A4%A");
  await expect(page.getByRole("heading", { name: "E2E server" })).toBeVisible();
});

test("revoking the grant ends an open page at once, and takes an open question with it", async ({ page, context }) => {
  await start(page, context);
  await tab(page, "Groups");
  await page.locator(".list-tools").getByRole("button", { name: "New", exact: true }).locator("visible=true").click();
  await page.getByRole("dialog").getByLabel("New Group name").fill("secret_group");
  await page.getByRole("dialog").getByRole("button", { name: "Create" }).click();
  await page.getByRole("button", { name: "Delete Group" }).click();
  await expect(page.getByRole("dialog")).toContainText("secret_group");
  await ask("revoke");
  await expect(page.getByRole("button", { name: "Sign in with a passkey" })).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("secret_group")).toHaveCount(0);
  await page.getByRole("button", { name: "Sign in with a passkey" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
});
