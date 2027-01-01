// What waits for you on the Reception, in two open screens of one person, on the MVD of
// tools/pages/serve.py: an answer can be taken back, goes by itself after that, leaves the
// other screen without a tap, and an idle screen asks for little more than the mark. What is
// set aside leaves both screens and the number, and comes back when the person says so.
//
//   node tools/pages/waiting.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const problems = [];
  const open = async (hash = "#/reception") => {
    const page = await context.newPage();
    page.on("pageerror", (error) => problems.push(error.message));
    await page.goto(`${base}/${hash}`);
    await page.locator("#waiting-fresh").filter({ hasText: /\d\d:\d\d/ }).waitFor();
    return page;
  };
  const card = (page, words) => page.locator("[data-list=waits] [data-item]").filter({ hasText: words });
  const here = await open();
  const there = await open();

  // One row for one question: its message is not an unread mention as well.
  assert.equal(await card(here, "When can the photos move?").count(), 1);
  assert.equal(await card(here, "May the old copy go?").locator("[data-choice]").count(), 0, "answered at its source only");

  // A step that waits for a yes shows the whole request, without a tap.
  const step = card(here, "acme/app").locator(".mvd-approval__request");
  assert.equal(await step.isVisible(), true, "the request of an approval is open");
  assert.match(await step.innerText(), /repository\.visibility[^]*"public"|"public"[^]*repository\.visibility/);

  // Set aside until tomorrow: gone from the list and the number in both screens, and kept apart.
  const waiting = async (page) => Number((await page.locator("#waiting-title").innerText()).match(/\d+/)[0]);
  const all = await waiting(here);
  const day = "Which day suits the restart?";
  // What is being typed on the other screen goes along with the card.
  const typed = (list) => there.locator(`[data-list=${list}] [data-item]`).filter({ hasText: day }).locator("[name=note]");
  await typed("waits").evaluate((field) => { field.value = "Half a thought"; });
  await card(here, day).locator("summary", { hasText: /^Later$/ }).click();
  await card(here, day).locator("[data-later=tomorrow]").click();
  await card(here, day).waitFor({ state: "detached", timeout: 10_000 });
  await card(there, day).waitFor({ state: "detached", timeout: 10_000 });
  assert.equal(await waiting(here), all - 1);
  const aside = here.locator("[data-block=aside]");
  await aside.locator("summary").first().click();
  await aside.locator("[data-item]").filter({ hasText: day }).getByText(/Back on \d\d-\d\d-\d{4} \d\d:\d\d/).waitFor();
  assert.equal(await typed("aside").inputValue(), "Half a thought");
  assert.equal(await there.locator("[data-item]").filter({ hasText: day }).count(), 1);
  await aside.locator("[data-later-back]").click();
  await card(here, day).waitFor();
  await card(there, day).waitFor({ timeout: 10_000 });
  assert.equal(await waiting(here), all);
  assert.equal(await typed("waits").inputValue(), "Half a thought");
  await typed("waits").evaluate((field) => { field.value = ""; });

  // Taken back: nothing went, and the card is as it was.
  const question = card(here, "When can the photos move?");
  await question.locator("[data-choice='1']").click();
  await question.locator("[data-undo]").click();
  assert.equal(await question.locator("[data-choice='1']").isEnabled(), true);
  assert.equal(await card(there, "When can the photos move?").count(), 1);

  // A note being typed on another card stays while the list changes.
  const other = card(there, "Which day suits the restart?");
  await other.locator("summary").click();
  await other.locator("[name=note]").fill("Not on a Monday");

  // A list that cannot be read for a moment leaves its cards where they are.
  await there.route(/requests\?state=pending/, (route) => route.fulfill({ status: 500, json: {} }));

  const before = Number((await here.locator("#waiting-title").innerText()).match(/\d+/)[0]);
  await question.locator("[data-choice='0']").click();
  await question.waitFor({ state: "detached", timeout: 10_000 });
  await there.locator("[data-failed] p").waitFor({ timeout: 10_000 });
  assert.equal(await other.locator("[name=note]").inputValue(), "Not on a Monday");
  await there.unroute(/requests\?state=pending/);
  const gone = Date.now();
  await card(there, "When can the photos move?").waitFor({ state: "detached", timeout: 10_000 });
  console.log(`${name} waiting: read again after a failure within ${Date.now() - gone} ms`);
  assert.equal(await other.locator("[name=note]").inputValue(), "Not on a Monday");
  assert.match(await there.locator("#waiting-title").innerText(), new RegExp(`\\(${before - 1}\\)`));
  const handled = here.locator("[data-block=handled]");
  await handled.locator("summary").click();
  await handled.getByText("Chosen: Tonight").waitFor();

  // Leaving the page within the time to take it back sends the answer.
  await other.locator("[data-choice='1']").click();
  await there.evaluate(() => { location.hash = "#/push"; });
  await card(here, "Which day suits the restart?").waitFor({ state: "detached", timeout: 10_000 });

  // What the asker took off the list comes back when the person says so.
  await handled.locator("[data-back]").click();
  await card(here, "Which album goes first?").waitFor();

  // An idle screen reads the mark and leaves the lists alone.
  await there.close();
  await here.waitForTimeout(4000);
  const asked = [];
  here.on("request", (request) => asked.push(new URL(request.url()).pathname));
  await here.waitForTimeout(10_000);
  const times = (path) => asked.filter((one) => one === path).length;
  assert.ok(times("/api/core/changed") >= 3);
  // Once a minute it reads the lists anyway, and that minute may end here.
  assert.ok(times("/api/communication/requests") <= 1, `an idle screen read the lists: ${asked.join(" ")}`);

  assert.deepEqual(problems, []);
  console.log(`${name} waiting: 0 problems`);
} finally {
  await browser.close();
}
