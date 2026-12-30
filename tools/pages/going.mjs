// Going from page to page in a real browser, on the MVD of tools/pages/serve.py: a slow page
// never draws over the next one, what was typed survives the end of a session, two tabs keep
// each other's changes, and the keyboard always has a place to go on from.
//
//   node tools/pages/going.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 900, height: 800 } });
  const problems = [];
  const open = async (hash) => {
    const page = await context.newPage();
    page.on("pageerror", (error) => problems.push(error.message));
    await page.goto(`${base}/${hash}`);
    await page.locator("#page-tools [data-updated]").filter({ hasText: /\d\d:\d\d/ }).waitFor();
    return page;
  };
  const go = (page, hash) => page.evaluate((to) => { location.hash = to; }, hash);
  const heading = (page, text) => page.locator("main h1").filter({ hasText: text }).waitFor();
  const page = await open("#/settings");

  // The title says which page this is.
  await heading(page, "Settings");
  assert.equal(await page.title(), "Settings · MegaVibe Dashboard");

  // Only the texts of the language in use were read, and another page does not read again
  // everything that waits; the other language comes when it is picked.
  const asked = [];
  page.on("request", (request) => asked.push(new URL(request.url()).pathname));
  await page.reload();
  await heading(page, "Settings");
  await page.waitForLoadState("networkidle");
  const texts = () => asked.filter((path) => path.includes("/i18n/")).map((path) => path.split("/").pop());
  assert.deepEqual(texts(), ["en.json"]);
  const waiting = () => asked.filter((path) => path === "/api/core/approvals").length;
  assert.equal(waiting(), 1);
  await go(page, "#/push");
  await heading(page, "Notifications");
  await go(page, "#/settings");
  await heading(page, "Settings");
  await page.waitForLoadState("networkidle");
  assert.equal(waiting(), 1);
  await page.locator(".mvd-account__button").click();
  await page.locator('[data-lang="nl"]').click();
  await heading(page, "Instellingen");
  assert.deepEqual(texts(), ["en.json", "nl.json"]);
  await page.locator('[data-lang="en"]').click();
  await heading(page, "Settings");
  // Picked twice while the first one is slow: the last one counts, on the screen and on the account.
  const quick = await open("#/settings");
  let slowText;
  const later = new Promise((resolve) => { slowText = resolve; });
  await quick.route("**/i18n/nl.json", async (route) => { await later; await route.continue(); });
  const saved = [];
  quick.on("request", (request) => { if (request.url().endsWith("/account/language")) saved.push(request.postDataJSON().language); });
  await quick.locator(".mvd-account__button").click();
  await quick.locator('[data-lang="nl"]').click();
  await Promise.all([quick.waitForResponse(/account\/language/), quick.locator('[data-lang="en"]').click()]);
  slowText();
  await quick.waitForLoadState("networkidle");
  await heading(quick, "Settings");
  assert.deepEqual(saved, ["en"]);
  await quick.close();
  await page.keyboard.press("Escape");

  // "Skip to content" goes to the content of this page.
  await page.locator(".ds-skip").focus();
  await page.keyboard.press("Enter");
  assert.equal(new URL(page.url()).hash, "#/settings");
  assert.equal(await page.evaluate(() => document.activeElement.id), "main");

  // A page that answers late does not draw over the page that was opened after it.
  let letGo;
  const held = new Promise((resolve) => { letGo = resolve; });
  let holding = true;
  await page.route(/\/api\/(?!core\/(me|changed|nav)\b)/, async (route) => { if (holding) await held; await route.continue(); });
  for (const slow of ["#/roles", "#/account"]) await Promise.all([page.waitForRequest(/\/api\/(?!core\/(me|changed|nav)\b)/), go(page, slow)]);
  holding = false;
  await go(page, "#/push");
  await heading(page, "Notifications");
  letGo();
  await page.waitForLoadState("networkidle");
  await heading(page, "Notifications");
  assert.equal(await page.title(), "Notifications · MegaVibe Dashboard");
  await page.unrouteAll({ behavior: "wait" });

  // A page that could not load is read again with its button, which keeps the keyboard.
  let broken = true;
  await page.route("**/api/monitoring/status", (route) => (broken ? route.abort() : route.continue()));
  await page.route("**/api/tasks/boards", (route) => (broken ? route.abort() : route.continue()));
  for (const [hash, there] of [["#/tasks", "Tasks"], ["#/monitoring", "Monitoring"]]) {
    broken = true;
    await go(page, hash);
    const again = page.locator("main [data-load-again]");
    await again.waitFor();
    await again.press("Enter");
    await page.waitForFunction(() => document.activeElement.matches("[data-load-again]:not([aria-disabled=true])"));
    broken = false;
    await again.press("Enter");
    await heading(page, there);
    await again.waitFor({ state: "detached" });
  }
  await page.unrouteAll({ behavior: "wait" });

  // A long list comes in parts, stays as long as it was made, and the keyboard goes on in it.
  const made = Array.from({ length: 130 }, (_, n) => ({ path: `made-up-${n}`, title: `Page ${n}`, updated_at: "2026-01-02T03:04:05+00:00", updated_by: "robin" }));
  await page.route(/\/api\/docs\/pages$/, (route) => route.fulfill({ json: { pages: made } }));
  const listed = page.locator("section[aria-labelledby=wiki-pages] .mvd-routes > li");
  await go(page, "#/docs");
  await listed.first().waitFor();
  assert.equal(await listed.count(), 50);
  const more = page.locator("[data-more-rows=pages]");
  assert.equal(await more.innerText(), "Show 50 more (80 left)");
  await more.press("Enter");
  assert.equal(await listed.count(), 100);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Page 50");
  assert.equal(await more.innerText(), "Show 30 more (30 left)");
  await go(page, "#/push");
  await heading(page, "Notifications");
  await page.goBack();
  await listed.first().waitFor();
  assert.equal(await listed.count(), 100);
  await more.click();
  assert.equal(await listed.count(), 130);
  assert.equal(await more.count(), 0);
  await page.unrouteAll({ behavior: "wait" });

  // What a row can do works for the later ones too: close a case, see and put back a version.
  const cases = Array.from({ length: 70 }, (_, n) => ({ id: `made-up-${n}`, kind: "alarm", subject: `check:made-up-${n}`, closed: false, opened_at: "2026-01-02T03:04:05+00:00", last: null }));
  await page.route(/\/api\/concierge\/cases(\?.*)?$/, (route) => route.fulfill({ json: { cases } }));
  const steps = [];
  await page.route(/\/api\/concierge\/cases\/.+\/close$/, (route) => { steps.push(route.request().url()); return route.fulfill({ json: {} }); });
  await go(page, "#/concierge");
  const last = page.locator("#case-made-up-60");
  await page.locator("[data-more-rows=cases]").click();
  await last.locator("summary").click();
  await last.locator("textarea").fill("private words");
  await last.locator("button[type=submit]").click();
  await page.locator("#concierge-status").filter({ hasText: /./ }).waitFor();
  assert.equal(steps.length, 1);
  assert.match(steps[0], /made-up-60\/close$/);
  assert.equal(new URL(page.url()).search, "");
  // A link in a mail leads to one case, also when that one stands further down.
  await go(page, "#/concierge?case=made-up-55");
  await page.locator("#case-made-up-55:focus").waitFor();
  assert.equal(await page.locator("section[aria-labelledby=concierge-cases] .mvd-routes > li").count(), 56);
  assert.match(await page.locator("[data-more-rows=cases]").innerText(), /14 left/);
  const versions = Array.from({ length: 70 }, (_, n) => ({ version: 70 - n, created_at: "2026-01-02T03:04:05+00:00", author_name: "robin" }));
  await page.route(/\/api\/docs\/history\?/, (route) => route.fulfill({ json: { versions } }));
  await page.route(/\/api\/docs\/page\?/, (route) => route.fulfill({ json: { page: { path: "made-up", title: "Made up", version: 70 } } }));
  await page.route(/\/api\/docs\/diff\?/, (route) => route.fulfill({ json: { diff: "+ a made-up line" } }));
  await page.route(/\/api\/docs\/restore$/, (route) => { steps.push(route.request().postDataJSON().version); return route.fulfill({ json: {} }); });
  await go(page, "#/docs?page=made-up&view=history");
  await page.locator("[data-more-rows=versions]").click();
  await page.locator("[data-diff='5'] summary").click();
  await page.locator("[data-diff='5'] pre").filter({ hasText: "a made-up line" }).waitFor();
  await page.locator("[data-restore='5']").click();
  await page.locator("#wiki-status").filter({ hasText: /./ }).waitFor();
  assert.equal(steps[1], 5);
  await page.unrouteAll({ behavior: "wait" });

  // The session ends while somebody writes: signed in again, the text is there and is saved.
  await go(page, "#/docs?view=log");
  await page.locator("main details summary, main [aria-controls=wiki-log-new]").first().click();
  const text = page.locator("form[data-log-add] textarea");
  await text.fill("A line that must not get lost");
  const { cookies } = await context.storageState();
  await context.clearCookies();
  await page.locator("form[data-log-add] button[type=submit]").click();
  await page.locator(".mvd-signin").waitFor();
  assert.equal(await page.locator("main textarea").count(), 0, "nothing of the page is there while signed out");
  await context.addCookies(cookies);
  await page.route("**/api/core/session", (route) => route.fulfill({ json: {} }), { times: 1 });
  await page.locator(".mvd-signin details:has(.mvd-token-signin) > summary").click();
  await page.locator(".mvd-token-signin input").fill("made-up");
  await page.locator(".mvd-token-signin button").click();
  await text.waitFor();
  assert.equal(await text.inputValue(), "A line that must not get lost");
  assert.match(await page.locator("main [data-told]").innerText(), /still here/);
  await page.locator("form[data-log-add] button[type=submit]").click();
  await page.locator("main li").filter({ hasText: "A line that must not get lost" }).first().waitFor();

  // A message to the Concierge is kept when the session ends; words of the page before are not.
  const draft = (on) => on.evaluate(() => JSON.parse(sessionStorage.getItem("mvd-concierge-draft"))?.value ?? null);
  const writing = await open("#/docs?view=log");
  await writing.locator("main details summary, main [aria-controls=wiki-log-new]").first().click();
  await writing.locator("form[data-log-add] textarea").fill("Not for the Concierge");
  await context.clearCookies();
  await go(writing, "#/concierge?view=conversations");
  await writing.locator("dialog [data-leave]").click(); // it asks first: the text is not saved
  await writing.locator(".mvd-signin").waitFor();
  assert.equal(await draft(writing), null);
  await context.addCookies(cookies);
  await writing.reload();
  await writing.locator(".mvd-concierge-new-wrap > summary").click();
  await writing.locator(".mvd-concierge-new textarea").fill("For the Concierge");
  await context.clearCookies();
  await go(writing, "#/concierge?view=conversations&again=1");
  await writing.locator("dialog [data-leave]").click(); // it asks first: the text is not saved
  await writing.locator(".mvd-signin").waitFor();
  assert.equal(await draft(writing), null, "left for another address");
  await context.addCookies(cookies);
  await writing.reload();
  await writing.locator(".mvd-concierge-new-wrap > summary").click();
  await writing.locator(".mvd-concierge-new textarea").fill("For the Concierge");
  await context.clearCookies();
  await writing.locator(".mvd-concierge-open").click();
  await writing.locator(".mvd-signin").waitFor();
  assert.equal(await draft(writing), "For the Concierge");
  await context.addCookies(cookies);
  await writing.reload();
  await writing.locator(".mvd-concierge-new textarea").waitFor();
  assert.equal(await writing.locator(".mvd-concierge-new textarea").inputValue(), "For the Concierge");
  await writing.close();

  // Signing out while a page is still being read: nothing of it is drawn, and no name of
  // something in it stays in the title.
  const leaving = await open("#/settings");
  let answer;
  let read = 0;
  const late = new Promise((resolve) => { answer = resolve; });
  await leaving.route("**/api/core/session", (route) => route.fulfill({ json: {} }));
  await leaving.route(/\/api\/core\/(passkeys|account\/sign-in)/, async (route) => {
    const response = await route.fetch();
    read += 1;
    await late;
    await route.fulfill({ response });
  });
  await Promise.all([leaving.waitForRequest(/\/api\/core\/passkeys/), go(leaving, "#/account")]);
  while (read < 2) await leaving.waitForTimeout(50);
  await context.clearCookies();
  await leaving.locator(".mvd-account__button").click();
  await leaving.locator("[data-signout]").click();
  await leaving.locator(".mvd-signin").waitFor();
  answer();
  await leaving.waitForTimeout(500);
  assert.equal(await leaving.locator("main .mvd-signin").count(), 1);
  assert.equal(await leaving.locator("main .mvd-password-methods").count(), 0);
  assert.equal(await leaving.title(), `${await leaving.locator("main h1").innerText()} · MegaVibe Dashboard`);
  assert.equal(await leaving.locator("#route-status").innerText(), "");
  assert.equal(await leaving.evaluate(() => document.activeElement.tagName), "H1");
  await context.addCookies(cookies);
  await leaving.close();

  // Two tabs with the same check: the second one only changes what was changed in it.
  const check = await page.evaluate(async () => {
    const send = async (path, body) => {
      const answer = await fetch(`/api/monitoring${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!answer.ok) throw new Error(`${path}: ${answer.status} ${await answer.text()}`);
      return (await answer.json()).id;
    };
    const system = await send("/systems", { name: "A made-up site", kind: "service", parent: null });
    return send("/checks", { system, type: "http", settings: { url: "https://site.example.test" }, interval_seconds: 300, severity: 2 });
  });
  const [one, two] = [await open(`#/monitoring/check/${check}`), await open(`#/monitoring/check/${check}`)];
  const save = (tab) => tab.locator("#monitoring-form [type=submit]").click();
  await one.locator("#monitoring-form [name=severity][value='1']").check();
  await save(one);
  const line = one.locator("main [data-told]");
  await line.filter({ hasText: "Saved." }).waitFor();
  await two.locator("#monitoring-form [name=interval_seconds]").selectOption("3600");
  const [sent] = await Promise.all([two.waitForRequest((r) => r.method() === "PUT"), save(two)]);
  assert.deepEqual(sent.postDataJSON(), { interval_seconds: 3600 });
  await one.close();
  await two.close();

  // A task that is saved is not called failed because the list cannot be read again.
  await go(page, "#/tasks");
  await page.locator("[data-add]").click();
  await page.locator("#task-add [name=title]").fill("A made-up task");
  await page.route("**/api/tasks/tasks?*", (route) => route.fulfill({ status: 500, json: {} }));
  await page.locator("#task-add [type=submit]").first().click();
  await page.locator("#task-status").filter({ hasText: "The task is added." }).waitFor();
  assert.equal(await page.locator("#task-add [name=title]").inputValue(), "");
  await page.unrouteAll({ behavior: "wait" });

  // The panel of the Concierge over the page keeps the focus, and Escape closes it.
  await page.locator(".mvd-concierge-open").click();
  for (let i = 0; i < 6; i += 1) {
    await page.keyboard.press("Tab");
    assert.equal(await page.evaluate(() => document.activeElement === document.body || Boolean(document.activeElement.closest("#concierge"))), true, "the focus stays in the panel");
  }
  await page.locator("#concierge textarea").focus();
  await page.keyboard.press("Escape");
  assert.equal(await page.locator("#concierge").isVisible(), false);
  assert.equal(await page.locator("[inert]").count(), 0);

  // On a phone: the number that waits stays on one line, and a long name does not widen the page.
  await page.setViewportSize({ width: 320, height: 640 });
  await page.route("**/api/monitoring/checks*", async (route) => {
    const answer = await (await route.fetch()).json();
    answer.systems[0].name = "photosbackupserver.internal.example.test";
    await route.fulfill({ json: answer });
  });
  await go(page, "#/monitoring?tab=checks");
  await page.getByText("photosbackupserver").first().waitFor();
  const [wide, high] = await page.evaluate(() => {
    const link = document.querySelector('.ds-domains__bar a[data-page="reception"]');
    link.querySelector(".mvd-count")?.remove();
    link.insertAdjacentHTML("beforeend", '<span class="mvd-count"><span>99+</span></span>');
    return [document.documentElement.scrollWidth, link.querySelector(".mvd-count").getBoundingClientRect().height];
  });
  assert.equal(wide, 320);
  assert.ok(high <= 21, `the number is ${high} px high`);

  assert.deepEqual(problems, []);
  console.log(`${name} going from page to page: 0 problems`);
} finally {
  await browser.close();
}
