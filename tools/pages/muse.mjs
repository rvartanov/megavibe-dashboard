// Signing in at Muse and choosing its side chat, on the card of the Concierge in Settings, in a real
// browser, on the MVD of tools/pages/serve.py. The server in front of Muse is a made-up one.
//
//   node tools/pages/muse.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const now = { "concierge.ai.provider": "muse", "ai.muse.address": "https://muse.example.test/mcp", "concierge.ai.side_chat": "Old chat <b>" };
  let signedIn = false;
  let list = { models: [], why: "no_key", first: "" };
  let sent = null;
  await page.route("**/api/ai/models?*", (route) => route.fulfill({ json: new URL(route.request().url()).searchParams.get("provider") === "muse" ? list : { models: [], why: "no_key", first: "" } }));
  await page.route("**/api/core/settings", async (route) => {
    if (route.request().method() === "PATCH") {
      sent = route.request().postDataJSON().changes;
      Object.assign(now, sent);
      return route.fulfill({ json: { settings: [], cleared: [] } });
    }
    const response = await route.fetch();
    const body = await response.json();
    for (const one of body.settings) {
      if (one.key in now) Object.assign(one, { value: now[one.key], source: "saved", set_by: "maintainer" });
      if (one.key === "ai.muse.sign_in") Object.assign(one, { present: signedIn, source: signedIn ? "saved" : "default", set_by: signedIn ? "maintainer" : null });
    }
    return route.fulfill({ response, json: body });
  });
  const asked = [];
  let finish = { status: 409, json: { detail: { code: "not_asked", message: "x" } } };
  await page.route("**/api/ai/muse/*", (route) => {
    const what = new URL(route.request().url()).pathname.split("/").at(-1);
    asked.push([what, route.request().postDataJSON()]);
    if (what === "start") return route.fulfill({ json: { go: "https://muse.example.test/authorize?state=made-up" } });
    if (what === "end") { signedIn = false; list = { models: [], why: "no_key", first: "" }; return route.fulfill({ json: { ended_there: false } }); }
    return route.fulfill(finish);
  });
  await page.route("https://muse.example.test/**", (route) => route.fulfill({ contentType: "text/html", body: "<h1>Sign in at Muse</h1>" }));

  const card = page.locator('[data-topic="concierge"]');
  const field = (key) => card.locator(`[data-key="${key}"]`);
  const chat = field("concierge.ai.side_chat");
  const sign = field("ai.muse.sign_in");
  await page.goto(`${base}/#/settings?card=concierge`);
  await chat.locator("[data-models]").filter({ hasText: "Sign in at Muse first" }).waitFor();
  // Its model is the chat: no model and no level to choose, and nothing to type for the sign-in.
  for (const key of ["concierge.ai.model", "concierge.ai.level", "ai.openai.key"]) assert.equal(await field(key).isVisible(), false, key);
  assert.equal(await sign.locator("input").count(), 0);
  assert.match(await sign.innerText(), /Not signed in/);
  assert.match(await card.locator("[data-goes]").first().innerText(), /Meta/);
  assert.equal(await chat.locator("select").inputValue(), "Old chat <b>");

  // With an address that is not saved yet there is nothing to sign in at.
  await field("ai.muse.address").locator("input").fill("https://other.example.test/mcp");
  await sign.locator("[data-sign-in]").click();
  await sign.getByText("Save the address first").waitFor();
  assert.deepEqual(asked, []);
  await field("ai.muse.address").locator("input").fill(now["ai.muse.address"]);
  await sign.locator("[data-sign-in]").click();
  await page.getByRole("heading", { name: "Sign in at Muse" }).waitFor();
  assert.deepEqual(asked.shift(), ["start", {}]);

  // Back with a no, and back with something that does not count any more: it says so.
  await page.goto(`${base}/#/settings?card=concierge&muse=no`);
  await sign.getByText("Muse gave no access").waitFor();
  assert.deepEqual(asked, []);
  await page.goto("about:blank");
  await page.goto(`${base}/#/settings?card=concierge&muse=made-up-state&code=made-up-code`);
  await sign.getByText("did not go through").waitFor();
  assert.deepEqual(asked.shift(), ["finish", { state: "made-up-state", code: "made-up-code" }]);
  assert.equal(new URL(page.url()).hash, "#/settings?card=concierge");

  // Signed in: the chats are there by name, and the one that is gone stays until another is chosen.
  finish = { json: { signed_in: true } };
  signedIn = true;
  list = { models: ["For the Concierge", "Garden"].map((id) => ({ id, name: id, levels: [] })), why: "", first: "" };
  await page.goto("about:blank");
  await page.goto(`${base}/#/settings?card=concierge&muse=made-up-state&code=made-up-code`);
  await sign.getByText("Now choose the side chat").waitFor();
  assert.match(await sign.innerText(), /Signed in by maintainer/);
  await chat.locator('option[value="Garden"]').waitFor({ state: "attached" });
  assert.deepEqual(await chat.locator("option").allInnerTexts(), ["Old chat <b> (not available any more)", "For the Concierge", "Garden"]);
  assert.equal(await chat.locator("select").inputValue(), "Old chat <b>");
  await chat.locator("select").selectOption("For the Concierge");
  await card.locator("form[data-save] button[type=submit]").first().click();
  await card.locator(".mvd-settings__save .mvd-settings__said").filter({ hasText: "Side chat" }).waitFor();
  assert.deepEqual(sent, { "concierge.ai.side_chat": "For the Concierge" });
  await chat.locator('option[value="Garden"]').waitFor({ state: "attached" });
  assert.equal(await chat.locator("select").inputValue(), "For the Concierge");

  // Another form that is saved draws the card again: what was picked here stays, and is in the list.
  await chat.locator("select").selectOption("Garden");
  const more = card.locator("details[data-more]").first();
  await more.locator("summary").click();
  await more.locator('[data-key="concierge.ai.dollars_per_month"] input').fill("50");
  await more.locator("button[type=submit]").click();
  await more.locator(".mvd-settings__said").filter({ hasText: /\S/ }).waitFor();
  await chat.locator('option[value="For the Concierge"]').waitFor({ state: "attached" });
  assert.equal(await chat.locator("select").inputValue(), "Garden");
  await chat.locator("select").selectOption("For the Concierge");

  // Another provider and back: the chat is still the one.
  const provider = field("concierge.ai.provider").locator("select");
  await provider.selectOption("anthropic");
  assert.equal(await chat.isVisible(), false);
  assert.equal(await field("concierge.ai.model").isVisible(), true);
  await provider.selectOption("muse");
  assert.equal(await chat.locator("select").inputValue(), "For the Concierge");
  await page.evaluate(() => document.documentElement.scrollWidth > innerWidth).then((wide) => assert.equal(wide, false, "nothing sticks out"));

  // As the fallback: one chat for both, and no model of its own.
  await provider.selectOption("off");
  assert.equal(await chat.isVisible(), false);
  await field("concierge.ai.fallback_provider").locator("select").selectOption("muse");
  assert.equal(await chat.isVisible(), true);
  assert.equal(await field("concierge.ai.fallback_model").isVisible(), false);
  await provider.selectOption("muse");

  await sign.locator("[data-sign-out]").click();
  await sign.getByText("Signed out here").waitFor();
  assert.deepEqual(asked.at(-1), ["end", {}]);
  assert.match(await sign.innerText(), /Not signed in/);

  assert.deepEqual(problems, []);
  console.log(`${name} signing in at Muse: 0 problems`);
} finally {
  await browser.close();
}
