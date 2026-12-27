// Removing paused agents: what goes is shown first, several go at once, and the rest stays.
//
//   node tools/pages/agents.mjs https://localhost:PORT STATE.json
//
// tools/pages/serve.py made three paused agents; this leaves one for the walk.
import assert from "node:assert/strict";
import { TRUST, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...TRUST, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  // The old addresses lead to the one list, with everybody under a heading.
  await page.goto(`${base}/#/agents`);
  await page.getByRole("heading", { name: "Who", exact: true, level: 1 }).waitFor();
  assert.equal(new URL(page.url()).hash, "#/who");
  for (const heading of ["People", "AIs and programs", "Machines"]) await page.getByRole("heading", { name: heading, exact: true }).waitFor();
  await page.goto(`${base}/#/people`);
  await page.waitForURL(/#\/who$/);
  // One fresh drawing: the one of the old address may still be on its way.
  await page.reload();
  await page.locator("details:has(a[href='#/who/remove']) > summary").click();
  await page.locator("a[href='#/who/remove']").click();
  const form = page.locator("form[data-remove]");
  await form.waitFor();
  assert.equal(await form.locator("input[name=agent]").count(), 3);
  assert.equal(await form.locator("input[name=agent]:checked").count(), 0, "nothing is chosen for you");
  assert.match(await form.innerText(), /Goes: keys: 1 · roles: 1/);
  const last = form.locator("details [data-remove-now]");
  await form.locator("details > summary").click();
  assert.equal(await last.isDisabled(), true);
  await page.getByLabel("retired-a").check();
  await page.getByLabel("retired-b").check();
  assert.match(await form.innerText(), /2 will be removed for good: retired-a, retired-b\./);
  await last.click();
  const status = page.locator("#agents-status");
  await status.getByText("Removed: 2.").waitFor();
  assert.equal(await page.locator("form[data-remove] input[name=agent]").count(), 1);
  // An agent's page says in words what it may do, with the exact rights under details.
  await page.goto(`${base}/#/who`);
  await page.getByRole("link", { name: /assistant-b/ }).first().click();
  const may = page.locator("section", { has: page.getByRole("heading", { name: "May do", exact: true }) });
  await may.getByText("through:").first().waitFor();
  assert.match(await may.innerText(), /Conversations\s+Work/);
  await may.locator("details > summary").click();
  await may.getByText("communication.message.write").waitFor();
  // The page of its role says the same, and a machine says who can reach it.
  await may.getByRole("link", { name: "Wiki writer" }).first().click();
  await page.getByRole("heading", { name: "Wiki writer", level: 1 }).waitFor();
  assert.match(await may.innerText(), /Conversations\s+Work/);
  await page.goto(`${base}/#/machines/server-a?tab=access`);
  const reach = page.locator("[data-reach]");
  await reach.getByRole("link", { name: "machine.server-a" }).waitFor();
  assert.match(await reach.innerText(), /robin\s+Machines: Manage/);
  // An agent's own page leads to the same step, for that one only.
  await page.goto(`${base}/#/who`);
  await page.locator("details:has(a[href='#/who/remove']) > summary").click();
  await page.getByRole("link", { name: /retired-c/ }).click();
  await page.getByRole("link", { name: "Remove agent" }).click();
  await page.locator("form[data-remove]").waitFor();
  assert.equal(await page.locator("form[data-remove] input[name=agent]:checked").count(), 1);
  // Enter on the tick box is no yes.
  let asked = 0;
  page.on("request", (request) => { if (request.method() === "DELETE") asked += 1; });
  await page.locator("form[data-remove] input[name=agent]").press("Enter");
  await page.waitForTimeout(300);
  assert.equal(asked, 0, "Enter must not skip the confirmation");
  assert.deepEqual(problems, []);
  console.log(`${name} removing agents: 0 problems`);
} finally {
  await browser.close();
}
