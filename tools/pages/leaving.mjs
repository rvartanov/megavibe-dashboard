// Leaving a page with text that is not saved, in a real browser on the MVD of tools/pages/serve.py:
// it asks first for a link, Back and Forward and a closing tab, and not after saving or searching.
//
//   node tools/pages/leaving.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 1200, height: 800 } });
  const problems = [];
  const page = await context.newPage();
  page.on("pageerror", (error) => problems.push(error.message));
  const heading = (text) => page.locator("main h1").filter({ hasText: text }).waitFor();
  const hash = () => new URL(page.url()).hash;
  const go = (to) => page.evaluate((there) => { location.hash = there; }, to);
  const question = page.locator("dialog").filter({ hasText: "not saved" });
  const field = page.locator("form[data-log-add] textarea");
  const write = async (text) => {
    if (!await field.isVisible()) await page.locator("main details summary, main [aria-controls=wiki-log-new]").first().click();
    await field.fill(text);
  };
  const LOG = "#/docs?view=log";

  await page.goto(`${base}/#/settings`);
  await heading("Settings");
  await go(LOG);
  await heading(/./);
  await field.waitFor({ state: "attached" });
  await go("#/push");
  await heading("Notifications");
  await page.goBack();
  await field.waitFor({ state: "attached" });

  // Nothing typed, or typed and taken away again: nothing to ask.
  await write("words");
  await field.fill("");
  await page.locator('.ds-domains a[data-page="reception"]').first().click();
  await heading("Reception");
  assert.equal(await question.count(), 0);
  await page.goBack();
  await field.waitFor({ state: "attached" });

  // A link: stay keeps the text and the address; leave goes on.
  await write("Not saved yet");
  await page.locator('.ds-domains a[data-page="reception"]').first().click();
  await question.waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.hasAttribute("data-stay")), true);
  await page.keyboard.press("Escape");
  assert.equal(await question.count(), 0);
  assert.equal(hash(), LOG);
  assert.equal(await field.inputValue(), "Not saved yet");

  // Back and Forward: the page stays as it is, and the history too.
  await page.goBack();
  await question.waitFor();
  await page.waitForFunction((log) => location.hash === log, LOG);
  await question.locator("[data-stay]").click();
  assert.equal(await field.inputValue(), "Not saved yet");
  await page.goBack();
  await question.locator("[data-leave]").click();
  await heading("Settings");
  assert.equal(hash(), "#/settings");
  await page.goForward();
  await field.waitFor({ state: "attached" });
  assert.equal(await field.inputValue(), "");
  await page.goForward();
  await heading("Reception");
  assert.equal(await question.count(), 0);

  // A tab that loads again asks in the browser's own words.
  await page.goBack();
  await field.waitFor({ state: "attached" });
  await write("Not saved yet");
  const asked = page.waitForEvent("dialog");
  const loading = page.reload().catch(() => null);
  const dialog = await asked;
  assert.equal(dialog.type(), "beforeunload");
  await dialog.dismiss();
  await Promise.race([loading, page.waitForTimeout(500)]);
  assert.equal(await field.inputValue(), "Not saved yet");

  // Saved: nothing to ask.
  await page.locator("form[data-log-add] button[type=submit]").click();
  await page.locator("main li").filter({ hasText: "Not saved yet" }).first().waitFor();
  await page.locator('.ds-domains a[data-page="reception"]').first().click();
  await heading("Reception");
  assert.equal(await question.count(), 0);

  // Refused: the text is still not saved. And a page that goes on by itself asks nothing.
  await go("#/conversations");
  await heading("Conversations");
  await page.locator("[aria-controls=conv-new]").click();
  await page.locator(".mvd-conv-new [name=title]").fill("A made-up subject");
  await page.route("**/api/communication/conversations", (route) => route.fulfill({ status: 400, json: { detail: "no" } }), { times: 1 });
  await page.locator(".mvd-conv-new button[type=submit]").click();
  await page.locator("#conv-status").filter({ hasText: /./ }).waitFor();
  await page.locator('.ds-domains a[data-page="reception"]').first().click();
  await question.locator("[data-stay]").click();
  await page.locator(".mvd-conv-new button[type=submit]").click();
  await heading("A made-up subject");
  assert.equal(await question.count(), 0);

  // Looking something up is no text to lose.
  await go("#/docs");
  await page.locator("form[data-wiki-search] [name=q]").fill("something");
  await page.locator('.ds-domains a[data-page="reception"]').first().click();
  await heading("Reception");
  assert.equal(await question.count(), 0);

  assert.deepEqual(problems, []);
  console.log(`${name} leaving a page: 0 problems`);
} finally {
  await browser.close();
}
