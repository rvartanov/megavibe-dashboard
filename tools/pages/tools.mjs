// The line above every page, in a real browser, on the MVD of tools/pages/serve.py: Refresh
// keeps what was open, warns before typed text is lost, and Compact is remembered per page
// (interface rules 3 and 48).
//
//   node tools/pages/tools.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const tools = page.locator("#page-tools");
  const updated = tools.locator("[data-updated]");
  const warning = tools.locator("[role=status]");
  const refresh = tools.locator("[data-refresh]");
  const compact = tools.locator("[data-compact]");
  const go = async (hash) => {
    await page.goto("about:blank");
    await page.goto(`${base}/${hash}`);
    await updated.filter({ hasText: /\d\d:\d\d/ }).waitFor();
  };
  const open = page.locator("details[data-fold][open]");
  const folds = page.locator("details[data-fold] > summary");
  // Drawn again: the mark on the old page is gone.
  const redrawn = () => page.waitForFunction(() => !document.querySelector("#main [data-old]"));
  const mark = () => page.evaluate(() => { document.querySelector("#main h1").dataset.old = "1"; });

  await go("#/settings");
  assert.equal(await compact.getAttribute("aria-pressed"), "true");
  await folds.nth(0).click();
  await folds.nth(1).click();
  assert.equal(await open.count(), 1, "compact keeps one section open");

  await mark();
  await refresh.click();
  await redrawn();
  await open.waitFor();
  assert.equal(await open.count(), 1, "refresh keeps the open section open");

  // Typed text: the first press warns, the second one refreshes.
  const field = page.locator("details[data-fold] input:not([type=checkbox]):not([readonly])").first();
  await field.evaluate((input) => { input.closest("details").open = true; });
  await field.fill("7");
  await mark();
  await refresh.click();
  assert.notEqual(await warning.innerText(), "");
  assert.equal(await field.inputValue(), "7");
  await refresh.click();
  await redrawn();
  assert.equal(await warning.innerText(), "");

  // All open holds on this page after coming back, and only on this page.
  await compact.click();
  assert.equal(await compact.getAttribute("aria-pressed"), "false");
  await go("#/settings");
  await folds.nth(0).click();
  await folds.nth(1).click();
  assert.equal(await open.count(), 2, "all open lets two sections be open");
  await compact.click();
  assert.equal(await open.count(), 1, "back to compact closes the others");

  // A page without sections next to each other has no toggle.
  await go("#/push");
  assert.equal(await compact.isVisible(), false);
  assert.equal(await refresh.isVisible(), true);

  // Something wrong in the estate is not a failed page: that one has a time too.
  await go("#/monitoring");
  // A page that could not be read claims no time.
  await page.route("**/api/monitoring/status", (route) => route.fulfill({ status: 500, json: {} }));
  await page.goto("about:blank");
  await page.goto(`${base}/#/monitoring`);
  await page.locator(".mvd-figure-page").waitFor();
  assert.equal(await updated.innerText(), "");

  // A new key for an agent: what each place asks for, ready to copy, and the key once.
  const token = `mvd_${"A-b_".repeat(10)}`;
  const principal = await page.evaluate(async () => (await (await fetch("/api/core/principals")).json()).find((p) => p.kind === "agent").id);
  await page.route("**/api/core/estate/roles/*/connections", (route) => route.fulfill({ json: { via: "bearer", assignment: "as_made-up", principal, token } }));
  await go("#/who/connect");
  await page.locator("details:has(form[data-connect]) > summary").first().click();
  await page.locator("form[data-connect] input[name=name]").fill("agent-a");
  await page.locator("form[data-connect] input[name=sort][value=ai]").check();
  await page.locator("form[data-connect] select[name=role]").selectOption({ index: 1 });
  await page.locator("form[data-connect] button[type=submit]").click();
  const once = page.locator("[data-once]");
  await once.waitFor();
  const values = (n) => once.locator("details").nth(n).locator("input").evaluateAll((all) => all.map((i) => i.value));
  const { host } = new URL(base);
  assert.deepEqual(await values(0), [host, token], "Claude in the cloud: its form adds Bearer itself");
  assert.deepEqual(await values(1), [`claude mcp add --scope user --transport http mvd ${base}/mcp --header "Authorization: Bearer ${token}"`]);
  assert.deepEqual(await values(2), [host, "Authorization", `Bearer ${token}`]);

  // The sign-in page of a local entrance (ADR 0013 A.5): the password, and nothing else.
  const ways = { passkey: false, password: true, token: false, link: false, remember: false };
  const home = await browser.newContext({ ...ANSWERED, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const local = await home.newPage();
  local.on("pageerror", (error) => problems.push(error.message));
  await local.route("**/api/core/session/methods", (route) => route.fulfill({ json: ways }));
  await local.goto(`${base}/`);
  await local.locator(".mvd-password-signin").waitFor();
  assert.equal(await local.locator(".mvd-signin button").count(), 1, "one way to sign in");
  assert.match(await local.locator(".mvd-signin").innerText(), /usual address/);

  // A tab that was opened before anybody signed in learns who it is for before it shows a page.
  const early = await browser.newContext({ ...ANSWERED, locale: "en-GB", viewport: { width: 375, height: 812 } });
  const tab = await early.newPage();
  await tab.goto(`${base}/`);
  await tab.locator("main form").first().waitFor();
  await early.addCookies((await context.storageState()).cookies);
  const firstAsk = tab.waitForRequest((r) => r.url().includes("/api/concierge/") && r.headers()["mvd-person"]);
  // What somebody else typed in this tab is not shown to this person; their own text is.
  const draft = (person) => tab.evaluate((who) => sessionStorage.setItem("mvd-concierge-draft", JSON.stringify({ person: who, value: "typed before" })), person);
  const typed = tab.locator(".mvd-concierge-new textarea");
  await draft("p_0000000000000000");
  await tab.evaluate(() => { location.hash = "#/concierge?view=conversations"; });
  const whose = (await firstAsk).headers()["mvd-person"];
  await typed.waitFor({ state: "attached" });
  assert.equal(await typed.inputValue(), "");
  assert.equal(await tab.evaluate(() => sessionStorage.getItem("mvd-concierge-draft")), null);
  await draft(whose);
  await tab.reload();
  await tab.waitForFunction(() => document.querySelector(".mvd-concierge-new textarea")?.value === "typed before");
  // Signing out that fails says so. When it worked, or the session ended, nobody is known any more:
  // signed in again elsewhere, the page comes back with its menu.
  const account = tab.locator(".mvd-account__button");
  const signOut = async () => { await account.click(); await tab.locator("[data-signout]").click(); };
  await tab.route("**/api/core/session", (route) => route.abort(), { times: 1 });
  await signOut();
  await tab.locator("main [role=alert]").filter({ hasText: "still signed in" }).waitFor();
  await early.clearCookies();
  await tab.evaluate(() => { location.hash = "#/tasks"; });
  await tab.locator(".mvd-signin").waitFor();
  await early.addCookies((await context.storageState()).cookies);
  await tab.evaluate(() => { location.hash = "#/settings"; });
  await account.waitFor();
  await early.close();
  assert.deepEqual(problems, []);
  console.log(`${name} page tools: 0 problems`);
} finally {
  await browser.close();
}
