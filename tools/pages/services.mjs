// Connecting an app to MVD, on the MVD of tools/pages/serve.py: the details of a service say what
// the app needs and who may sign in. That MVD has no address of its own (docs/sign-in.md), so the
// answer with one is made up here; tests/test_services_page.py has the real one.
//
//   node tools/pages/services.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 800 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  await page.goto(`${base}/#/services`);
  const service = page.locator("[data-service=photos]");
  await service.locator("summary").first().click();
  await service.getByText("Open MVD at its own https address").waitFor();
  const mvd = "https://mvd.example.test";
  await page.route("**/services/photos/connect", (route) => route.fulfill({ json: { issuer: mvd, discovery: "", people: ["robin"] } }));
  await page.reload();
  await service.locator("summary").first().click();
  await service.locator("[data-issuer]").getByText(mvd, { exact: true }).waitFor();
  await service.locator("[data-people]").getByText("robin").waitFor();
  if (name === "chromium") { // the others do not let a test read the clipboard
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    for (const [label, value] of [["Copy: Address of MVD", mvd], ["Copy: Client ID", /^mvdsvc_/]]) {
      await service.getByRole("button", { name: label }).click();
      await service.locator("[role=status]").getByText("Copied.").waitFor();
      const copied = await page.evaluate(() => navigator.clipboard.readText());
      assert.ok(typeof value === "string" ? copied === value : value.test(copied), label);
    }
  }
  // An old secret that still works next to a new one: until when.
  assert.equal(await service.getByText("Old secret", { exact: true }).count(), 0);
  await page.route("**/api/core/services", async (route) => {
    const response = await route.fetch();
    const list = await response.json();
    list.find((one) => one.name === "photos").old_secret_until = "2030-01-31T12:00:00+00:00";
    return route.fulfill({ response, json: list });
  });
  await page.reload();
  await service.locator("summary").first().click();
  await service.getByText(/Still works until .*2030/).waitFor();
  if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}/services.png`, fullPage: true });

  // Why the server refused, in the language of the page; a sentence that is new here stays as it is.
  const said = await page.evaluate(async () => {
    const { refusalReason } = await import("/static/refusals.js");
    const nl = await (await fetch("/static/i18n/nl.json")).json();
    const t = (key, values = {}) => Object.entries(values).reduce((text, [name, value]) => text.replaceAll(`{${name}}`, value), nl[key]);
    return ["unknown role", "invalid name: 'My Name'", "you cannot grant what you do not hold: tasks.*", "something (new)"].map((one) => refusalReason({ t }, one));
  });
  assert.equal(said[0], "deze rol bestaat niet meer.");
  assert.ok(said[1].startsWith("de naam My Name kan niet."), said[1]);
  assert.equal(said[2], "je hebt dit recht zelf niet, of niet voor dit hele deel: tasks.*.");
  assert.equal(said[3], "something (new)");

  assert.deepEqual(problems, []);
  console.log(`${name}: a service says what an app needs.`);
} finally {
  await browser.close();
}
