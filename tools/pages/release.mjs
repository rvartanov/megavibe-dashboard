// A page that is open while MVD gets a new release, in a browser that keeps old scripts whatever
// the headers ask, as Safari on a phone did: after the update it must work, never be empty.
//
//   node tools/pages/release.mjs https://localhost:PORT STATE.json
//
// serve.py has two releases that do not fit together: one script of the first next to those of
// the second does not even load. /__release/second puts the second in place, at the same address.
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const VERSION = /\/static\/v-([0-9a-f]+)\//;
const put = async (which) => assert.equal((await fetch(`${base}/__release/${which}`, { method: "POST" })).status, 204);

const browser = await launch();
try {
  await put("first");
  const context = await browser.newContext({
    ...ANSWERED,
    storageState: state,
    locale: "en-GB",
    viewport: { width: 390, height: 844 },
  });
  const problems = [];
  // The stubborn browser: what it once got from an address it never asks for again.
  const kept = new Map();
  let asked = [];
  await context.route("**/static/**", async (route) => {
    const url = route.request().url();
    asked.push(url);
    if (!kept.has(url)) {
      const answer = await route.fetch();
      kept.set(url, { status: answer.status(), headers: answer.headers(), body: await answer.body() });
    }
    await route.fulfill(kept.get(url));
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => problems.push(error.message));
  const title = () => page.locator("main h1").first();
  const versions = () => new Set(asked.map((url) => url.match(VERSION)?.[1]).filter(Boolean));

  await page.goto(`${base}/#/tasks`);
  await title().waitFor();
  const [first, ...more] = versions();
  assert.ok(first && !more.length, "the page names its scripts by one release");

  // The new release comes while the page is open: going on in it still works.
  await put("second");
  asked = [];
  await page.evaluate(() => { location.hash = "#/account"; });
  await page.waitForFunction(() => location.hash === "#/account" && document.querySelector("main h1"));
  assert.deepEqual(problems, []);

  // Loaded again it is the new release, with no script of the old one.
  asked = [];
  await page.goto("about:blank");
  await page.goto(`${base}/#/tasks`);
  await title().waitFor();
  const now = versions();
  assert.equal(now.size, 1, "scripts of two releases in one page");
  assert.ok(!now.has(first), "still the old release");
  assert.deepEqual(problems, []);

  // And when an old script comes in after all, the page says so instead of staying empty. This
  // also proves that the two releases really do not fit together.
  const [old] = [...kept].find(([url]) => url.includes(first) && url.endsWith("/push.js"));
  await context.route(`**/static/v-${[...now][0]}/push.js`, (route) => route.fulfill(kept.get(old)));
  await page.goto("about:blank");
  await page.goto(`${base}/#/tasks`);
  await page.locator('main [role="alert"] [data-boot-again]').waitFor();
  assert.match(await page.locator("main").innerText(), /MVD did not start/);
  assert.ok(problems.length, "an old script next to new ones went unnoticed");

  // A page that stays open takes the update by itself, but not while something is not saved.
  await put("first");
  const phone = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const open = await phone.newPage();
  const wrong = [];
  open.on("pageerror", (error) => wrong.push(error.message));
  const runs = () => open.evaluate(() => document.querySelector('script[type="module"]').src.match(/v-([0-9a-f]+)/)[1]);
  const becomes = (version) => open.waitForFunction((v) => document.querySelector('script[type="module"]')?.src.includes(v) && document.querySelector("main h1"), version, { timeout: 15_000 });
  await open.goto(`${base}/#/reception`);
  await open.locator("#waiting-fresh").filter({ hasText: /\d\d:\d\d/ }).waitFor();
  assert.equal(await runs(), first);
  await put("second");
  await becomes([...now][0]);
  assert.equal(await open.evaluate(() => location.hash), "#/reception");

  await open.evaluate(() => { location.hash = "#/vault"; });
  const field = open.locator("main input[type=search], main input").first();
  await field.waitFor();
  await field.fill("half a word");
  await put("first");
  const told = open.locator("#new-release");
  await told.getByText("MVD has been updated.").waitFor({ timeout: 15_000 });
  await open.waitForTimeout(3500); // one more look
  assert.equal(await field.inputValue(), "half a word", "what was typed is gone");
  assert.equal(await runs(), [...now][0]);
  assert.equal(await open.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await told.locator("button").click();
  await becomes(first);
  assert.deepEqual(wrong, []);
  console.log(`${name} release: 0 problems`);
} finally {
  await browser.close();
}
