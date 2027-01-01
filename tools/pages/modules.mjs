// Looking at a module, saying yes to it, and choosing which connection sees it, in a real browser,
// on the MVD of tools/pages/serve.py. The module and the answers about it are made up;
// tests/test_modules.py has the real ones.
//
//   node tools/pages/modules.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const may = (route) => route.fetch().then(async (response) => {
    const me = await response.json();
    return route.fulfill({ response, json: { ...me, actions: [...me.actions, "modules.module.manage"] } });
  });
  await page.route("**/api/core/me", may);

  const input = { type: "object", properties: { day: { type: "string" } } };
  const action = (one, said, text) => ({ name: one, risk: said, said, label: "own", text, input });
  const actions = [action("usage_read", "read", "The use of one day <b>."), action("limit_set", "write", "Set a limit.")];
  const module = { name: "sample", version: "1.0", sha256: "a".repeat(64), actions, asks: {}, unknown: ["colour"], address: "https://sample.example.test" };
  let list = [];
  const sent = [];
  let choices = {};
  await page.route("**/api/modules**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/modules", "");
    if (request.method() !== "GET") sent.push([request.method(), path, request.postDataJSON()]);
    if (path === "/look") return route.fulfill({ json: { ...module, known: false, changed: false, before: null, raised: {} } });
    if (path.startsWith("/choices/")) {
      if (request.method() === "PUT") choices = { [path.split("/").at(-1)]: request.postDataJSON().places };
      return route.fulfill({ json: choices });
    }
    if (request.method() === "POST" && path === "") list = [{ ...module, on: true, disabled: false, role: null, approved_by: "maintainer", approved_at: "2027-01-01T10:00:00+00:00" }];
    if (path === "/sample/disable") list = [{ ...list[0], on: false, disabled: true }];
    return route.fulfill({ status: path === "" && request.method() === "POST" ? 201 : 200, json: path === "" && request.method() === "GET" ? list : list[0] });
  });

  await page.goto(`${base}/#/services`);
  const part = page.locator("[data-modules]");
  await part.getByRole("button", { name: "Add a module" }).click();
  await part.getByLabel("Address of the module").fill("https://sample.example.test");
  await part.getByRole("button", { name: "Look", exact: true }).click();
  const yes = part.locator("form[data-module-yes]");
  await yes.getByText("The use of one day <b>.").waitFor();
  await yes.getByText("colour").waitFor();
  const risks = yes.locator("select[name=risk]");
  assert.deepEqual(await risks.nth(1).locator("option").allTextContents(), ["Changes something", "Risky"]);
  await risks.nth(1).selectOption("risky");
  await yes.getByRole("button", { name: "Approve" }).click();
  await part.getByText("Approved. Now choose").waitFor();
  assert.deepEqual(sent.at(-1), ["POST", "", { address: module.address, sha256: module.sha256, raised: { usage_read: "read", limit_set: "risky" } }]);
  if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}/modules.png`, fullPage: true });

  // Which connection of an agent sees it: only what reads can be chosen.
  const agents = await page.evaluate(async () => (await fetch("/api/core/principals")).json());
  let chosen = null;
  for (const agent of agents.filter((one) => one.kind === "agent" && one.sort !== "machine")) {
    await page.goto(`${base}/#/who/${encodeURIComponent(agent.id)}`);
    await page.locator("#agents-status").waitFor({ state: "attached" });
    chosen = page.locator("form[data-module-choice]").first();
    if (await chosen.count()) break;
  }
  await page.getByText("Modules (0)").first().click();
  assert.equal(await chosen.locator("input[value='module:sample/limit_set']").count(), 0);
  await chosen.locator("input[value='module:sample/usage_read']").check();
  await chosen.getByRole("button", { name: "Save" }).click();
  await page.getByText("Modules (1)").first().waitFor();
  assert.deepEqual(sent.at(-1)[2], { places: ["module:sample/usage_read"] });

  // And what it sees of MVD itself.
  const put = [];
  await page.route("**/api/core/*/*/choice", (route) => { put.push(route.request().postDataJSON()); return route.fulfill({ json: { places: [] } }); });
  await page.route("**/api/core/oauth/connections/*/choice", (route) => { put.push(route.request().postDataJSON()); return route.fulfill({ json: { places: [] } }); });
  const own = page.locator("form[data-sees-form]").first();
  await page.getByText("Sees: everything").first().click();
  await own.getByLabel("Only what I pick").check();
  const first = own.locator("[data-part]:visible").first();
  await first.locator("summary").click();
  await first.locator("[data-whole]").check();
  assert.equal(await first.locator("[data-tool] input:not([disabled])").count(), 0, "the whole part covers its tools");
  await own.getByRole("button", { name: "Save" }).click();
  await page.locator("#agents-status").filter({ hasText: "Saved" }).waitFor();
  assert.equal(put.length, 1);
  assert.equal(put[0].places.length, 1);
  assert.match(put[0].places[0], /^part:[a-z]+$/);

  // The same while connecting with a key.
  await page.route("**/api/core/estate/connections", (route) => { put.push(route.request().postDataJSON()); return route.fulfill({ status: 400, json: { detail: "made up" } }); });
  await page.goto(`${base}/#/who/connect`);
  const connect = page.locator("form[data-connect]");
  await page.getByText("Use a key").click();
  await connect.locator("input[name=name]").fill("made-up");
  await connect.locator("input[name=role]").first().check();
  await connect.locator("input[name=sort][value=ai]").check();
  await connect.locator("[data-modules-field] summary").click();
  await connect.locator("input[value='module:sample']").check();
  await connect.locator("button[type=submit]").click();
  await page.locator("#connect-status").filter({ hasText: "made up" }).waitFor();
  assert.deepEqual([put.at(-1).modules, put.at(-1).places], [["module:sample"], null]);

  await page.goto(`${base}/#/services`);
  // Refused, so the form still holds what was filled in.
  await page.locator("dialog").filter({ hasText: "not saved" }).locator("[data-leave]").click();
  await part.locator("[data-module=sample] summary").first().click();
  await part.getByRole("button", { name: "Turn off" }).click();
  await part.getByText("Turned off. It stopped at once.").waitFor();

  assert.deepEqual(problems, []);
  console.log(`${name}: a module is looked at, approved, chosen and turned off.`);
} finally {
  await browser.close();
}
