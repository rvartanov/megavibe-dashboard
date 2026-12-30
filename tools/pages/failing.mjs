// What a page says when a step does not work, in a real browser on the MVD of tools/pages/serve.py:
// the reason in sight and true, what was typed still there, and the keyboard where it was.
//
//   node tools/pages/failing.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
const problems = [];
const phone = { ...ANSWERED, locale: "en-GB", viewport: { width: 390, height: 844 } };
const open = async (hash, more = {}) => {
  const page = await (await browser.newContext({ ...phone, ...more })).newPage();
  page.on("pageerror", (error) => problems.push(error.message));
  await page.goto(`${base}/${hash}`);
  return page;
};
const signedIn = { storageState: state };
try {
  // Signing in: a wrong password keeps the name, and a server that does not answer is no wrong
  // password. A code by mail has nothing to do with the clock of a phone.
  let page = await open("");
  const form = page.locator(".mvd-password-signin");
  const says = (text) => page.locator("main [role=alert]").filter({ hasText: text }).waitFor();
  const send = async () => {
    await form.locator("[name=password]").fill("made-up");
    await form.locator("button").click();
  };
  await form.locator("[name=name]").fill("person-a");
  await send();
  await says("did not work");
  assert.equal(await form.locator("[name=name]").inputValue(), "person-a");
  assert.equal(await page.evaluate(() => document.activeElement.name), "password");
  await page.route("**/session/password", (route) => route.abort());
  await send();
  await says("That did not work. Try again.");
  await page.unroute("**/session/password");
  await page.route("**/session/password", (route) => route.fulfill({ json: { second_step: ["mail"] } }));
  await send();
  await page.locator("main [name=code]").fill("123456");
  await page.locator("main form button").click();
  await says("latest mail");
  await page.context().close();

  // Quiet hours: the answer stands below the form, not at the top of the page.
  page = await open("#/push", signedIn);
  const quiet = page.locator("#push-quiet-form");
  await quiet.locator("[name=time_zone]").fill("Nowhere/None");
  await quiet.locator("button").click();
  await quiet.locator("[role=status]").filter({ hasText: "Not saved" }).waitFor();
  await page.context().close();

  // A name that is taken: said in the words of the page, and the button keeps the focus.
  page = await open("#/services", signedIn);
  await page.locator("main [aria-expanded=false]").first().click();
  await page.locator("main form [name=name]").first().fill("photos");
  await page.locator("main form button[type=submit]").first().click();
  await page.locator("main [role=alert], main [role=status]").filter({ hasText: "this short name already" }).waitFor();
  await page.context().close();
  page = await open("#/conversations", signedIn);
  await page.locator("main [aria-expanded=false]").first().click();
  await page.locator("main form [name=title]").fill("Talk");
  await page.locator("main form [name=members]").fill("nobody-here");
  await page.locator("main form button[type=submit]").first().focus();
  await page.keyboard.press("Enter");
  await page.locator("#conv-status").filter({ hasText: "check the names" }).waitFor();
  await page.waitForFunction(() => document.activeElement.matches("main form button[type=submit]"));
  assert.deepEqual(problems, []);
} finally {
  await browser.close();
}
console.log("a step that fails says why, in sight, and keeps what was typed");
