// Clearing out the vault on a phone, on the MVD of tools/pages/serve.py: choose several items, see
// who used them last, remove them, undo it, erase one for good, and remove the empty folder.
//
//   node tools/pages/vault.mjs https://localhost:PORT STATE.json [PICTURES]
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state, pictures] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 375, height: 812 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const picture = async (step) => {
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${step}: wider than the phone`);
    if (pictures) await page.screenshot({ path: `${pictures}/vault-${step}.png`, fullPage: true });
  };
  await page.goto(`${base}/#/vault`);
  const folder = page.locator(".mvd-folder[data-folder=old]");
  const row = (item) => folder.locator(`.mvd-item[data-name=${item}]`);
  await folder.locator("summary").first().click();
  await row("test-key").waitFor();

  await folder.locator("[data-pick-start]").click();
  await folder.locator("[data-pick-remove]").click();
  await folder.getByText("Select at least one item.").waitFor();
  await folder.locator("[data-pick-all]").check();
  await folder.locator("[data-pick-remove]").click();
  const plan = folder.locator("[data-pick-plan]");
  await plan.locator("[data-go]").waitFor();
  assert.match(await plan.locator("li").filter({ hasText: "mail-password" }).innerText(), /last read by program-a/);
  assert.match(await plan.locator("li").filter({ hasText: "test-key" }).innerText(), /not read by a program/);
  await picture("plan");
  await plan.locator("[data-go]").click();
  await folder.getByText("3 in the bin.").waitFor();
  assert.equal(await folder.locator(".mvd-item[data-name]").count(), 0);
  await picture("removed");

  // Undone with one tap.
  await folder.locator("[data-undo]").click();
  await row("mail-password").waitFor();
  assert.equal(await folder.locator(".mvd-item[data-name]").count(), 3);

  await folder.locator("[data-pick-start]").click();
  await folder.locator("[data-pick-all]").check();
  await folder.locator("[data-pick-remove]").click();
  await plan.locator("[data-go]").click();
  await folder.getByText("3 in the bin.").waitFor();

  // The bin: one back, one gone for good, and one that stays.
  const bin = page.locator("[data-bin-box]");
  await bin.locator("summary").first().click();
  const binned = (item) => bin.locator(`[data-name=${item}]`);
  await picture("bin");
  await binned("unused-token").locator(".mvd-confirm-step summary").click();
  await bin.getByText("This cannot be undone.").first().waitFor();
  await binned("unused-token").locator("[data-erase]").click();
  await binned("unused-token").waitFor({ state: "detached" });
  await page.locator("#vault-status").filter({ hasText: "erased for good" }).waitFor();

  await folder.locator(".mvd-confirm-step summary").click();
  await folder.locator("[data-drop-folder]").click();
  await folder.waitFor({ state: "detached" });
  // Its folder comes back with it.
  await bin.locator("summary").first().click();
  await binned("mail-password").locator("[data-restore]").click();
  await folder.waitFor();
  await folder.locator("summary").first().click();
  await row("mail-password").waitFor();

  // Several at once to another folder.
  await folder.locator("[data-pick-start]").click();
  await folder.locator("[data-pick-all]").check();
  await folder.locator("[data-pick-move]").click();
  await picture("move");
  await plan.locator("[data-to]").selectOption("demo");
  await plan.locator("[data-go]").click();
  await page.locator("#vault-status").filter({ hasText: "1 moved to demo." }).waitFor();
  assert.deepEqual(problems, []);
  console.log(`${name} vault: cleared out, undone, erased and moved`);
} finally {
  await browser.close();
}
