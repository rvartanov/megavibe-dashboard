// The page where a person connects an AI service, on the MVD of tools/pages/serve.py with the
// request and the roles made up here: a choice MVD refuses says so next to the button, in sight,
// because on a phone the top of this page is far away.
//
//   node tools/pages/oauth.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const request = `oar_${"0".repeat(24)}`;
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 664 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const sent = [];
  let detail = "made up";
  await page.route(`**/api/core/oauth/requests/${request}`, (route) => route.fulfill({ json: {
    id: request, client: { name: "Claude", host: "client.example", registered: false },
    redirect_host: "client.example", access_minutes: 15, suggested_name: "claude-2",
    existing: [{ id: "p_1", name: "claude", roles: ["role-0"], same_app: true }],
  } }));
  await page.route("**/decision", (route) => { sent.push(route.request().postDataJSON()); return route.fulfill({ status: 400, json: { detail } }); });
  await page.route("**/api/core/estate/roles", (route) => route.fulfill({ json: Array.from({ length: 8 }, (_, n) => ({ id: `r_${n}`, name: `role-${n}`, active: true })) }));
  await page.goto(`${base}/#/oauth?request=${request}`);

  const roles = page.locator("input[name=role]");
  const status = page.locator("#oauth-status");
  const allow = page.locator("main button[type=submit]");
  const refused = async (words) => {
    await allow.click();
    await status.filter({ hasText: words }).waitFor();
    const inSight = await status.evaluate((el) => { const at = el.getBoundingClientRect(); return at.top >= 0 && at.bottom <= innerHeight; });
    assert.equal(inSight, true, `"${words}" is out of sight`);
  };

  await roles.first().waitFor();
  for (const role of await roles.all()) await role.check();
  await refused("at most 5 roles");
  for (const role of await roles.all()) await role.uncheck();
  await refused("at least one role or one single right");
  assert.equal(sent.length, 0, "nothing goes out for a choice that cannot be");

  // What the server refuses shows in the same place.
  await roles.first().check();
  await refused("made up");
  assert.equal(sent.length, 1);
  assert.equal(sent[0].name, "claude-2", "the name is one that is free");
  detail = { code: "name_taken", name: "claude-2", message: "made up" };
  await refused("The name claude-2 is taken");
  detail = { code: "not_held", kind: "role", name: "role-0", rights: ["security.secret.read", "made.up.right"], message: "made up" };
  await refused("made.up.right");
  assert.equal((await status.textContent()).includes("security.secret.read"), false, "a right has its own words");

  // Single rights without a role, and what the person does not hold cannot be ticked.
  await roles.first().uncheck();
  detail = "made up";
  await page.locator("[data-rights] > summary").click();
  await page.locator("[data-rights] .mvd-rights > summary").first().click();
  const right = page.locator("[data-rights] input[name=action]:not([disabled])").first();
  await right.check();
  await refused("made up");
  assert.deepEqual(sent.at(-1).grants, [{ pattern: await right.inputValue(), mode: "free" }]);
  assert.equal("role" in sent.at(-1), false);

  // What it sees: everything, unless the person picks; then only tools that the chosen rights give.
  assert.equal(sent.at(-1).places, null);
  const sees = page.locator("[data-sees]");
  await right.uncheck();
  await sees.getByLabel("Only what I pick").check();
  await sees.getByText("First pick a role or a right above").waitFor();
  const part = sees.locator("[data-part]").filter({ has: page.locator("input[value='part:tasks']") });
  assert.equal(await part.isVisible(), false, "no right opens it yet");
  const before = await sees.locator("[data-part]:visible").count(); // what everybody may do
  const reads = page.locator("[data-rights] input[name=action][value='tasks.task.read']");
  await page.locator("[data-rights] .mvd-rights").filter({ has: page.locator("input[value='tasks.task.read']") }).locator("summary").click();
  await reads.check();
  assert.equal(await sees.locator("[data-part]:visible").count(), before + 1, "only the part the right opens");
  await part.locator("summary").click();
  assert.equal(await part.locator("input[value='part:tasks/task_create']").isVisible(), false);
  await part.locator("input[value='part:tasks/task_list']").check();
  await refused("made up");
  assert.deepEqual(sent.at(-1).places, ["part:tasks/task_list"]);
  await part.locator("input[value='part:tasks']").check();
  await refused("made up");
  assert.deepEqual(sent.at(-1).places, ["part:tasks"]);
  if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}/sees.png`, fullPage: true });

  // As one that exists: nothing else to choose, and nothing else goes out.
  await page.locator("input[name=who][value=existing]").check();
  assert.equal(await page.locator("input[name=name]").isVisible(), false);
  detail = "made up";
  await refused("made up");
  assert.deepEqual(sent.at(-1), { approve: true, replaces: "p_1", days: 90 });
  assert.deepEqual(problems, []);
  console.log(`${name}: what the connect page refuses is in sight.`);
} finally {
  await browser.close();
}
