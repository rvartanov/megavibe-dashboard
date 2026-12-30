// The card of the Concierge in Settings, in a real browser, on the MVD of tools/pages/serve.py:
// the fields of the chosen provider only, and its models from its own list (here a made-up one).
//
//   node tools/pages/models.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  const lists = {
    anthropic: { models: [], why: "no_key", first: "claude-opus-5-6" },
    openai: { models: [{ id: "big", name: "Big", levels: [] }, { id: "small", name: "Small", levels: ["low", "high"] }], why: "", first: "" },
    compatible: { models: [], why: "no_list", first: "" },
  };
  let hold = null;
  await page.route("**/api/ai/models?*", async (route) => {
    await hold;
    await route.fulfill({ json: lists[new URL(route.request().url()).searchParams.get("provider")] });
  });
  let sent = null;
  let refused = null;
  await page.route("**/api/core/settings", (route) => {
    if (route.request().method() !== "PATCH") return route.fallback();
    sent = route.request().postDataJSON().changes;
    if (refused) return route.fulfill({ status: 400, json: { detail: { code: "refused", refused } } });
    return route.fulfill({ json: { settings: [], cleared: [] } });
  });

  await page.goto(`${base}/#/settings?card=concierge`);
  const card = page.locator('[data-topic="concierge"]');
  const field = (key) => card.locator(`[data-key="${key}"]`);
  const provider = field("concierge.ai.provider").locator("select");
  const model = field("concierge.ai.model").locator("[name=value]");
  const said = field("concierge.ai.model").locator("[data-models]");
  await provider.waitFor();
  await provider.selectOption("off");
  for (const key of ["concierge.ai.anthropic_key", "ai.openai.key", "ai.compatible.address", "concierge.ai.model", "concierge.ai.level"]) assert.equal(await field(key).isVisible(), false, key);

  const order = await card.locator("form").first().locator("[data-key]").evaluateAll((all) => all.map((el) => el.dataset.key));
  assert.equal(order[0], "concierge.ai.provider");
  assert.ok(order.indexOf("ai.compatible.cents_out") < order.indexOf("concierge.ai.model"));

  await provider.selectOption("anthropic");
  await said.filter({ hasText: "Save first" }).waitFor();
  assert.equal(await field("concierge.ai.anthropic_key").isVisible(), true);
  assert.match(await card.locator("[data-goes]").first().innerText(), /30 days/);

  // Nobody answers at the address: that is said, and an address that is none says how it should be.
  lists.gateway = { models: [], why: "provider_unreachable", first: "" };
  await provider.selectOption("gateway");
  await said.filter({ hasText: "does not answer now" }).waitFor();
  refused = { "ai.gateway.address": "invalid" };
  await field("ai.gateway.address").locator("input").fill("gateway");
  await card.locator('form').first().locator('[type="submit"]').click();
  await field("ai.gateway.address").getByText("beginning with https://").waitFor();
  refused = null;
  await field("ai.gateway.address").locator("input").fill("");
  // What cannot be entered here does not ask to be saved.
  lists.claude_code = { models: [], why: "no_key", first: "" };
  await provider.selectOption("claude_code");
  await said.filter({ hasText: "is not installed" }).waitFor();

  // The model of another provider is no choice here: one is picked from the list.
  await provider.selectOption("openai");
  await card.locator('option[value="small"]').waitFor({ state: "attached" });
  assert.equal(await model.inputValue(), "");
  assert.equal(await field("concierge.ai.anthropic_key").isVisible(), false);
  assert.equal(await field("ai.openai.key").isVisible(), true);
  assert.match(await model.innerText(), /^Choose a model/);
  await model.selectOption("big");
  // Back at the first provider its own model counts again, not the one of the other.
  await provider.selectOption("anthropic");
  await said.filter({ hasText: "Save first" }).waitFor();
  assert.equal(await model.inputValue(), "claude-opus-5-6");
  await provider.selectOption("openai");
  await card.locator('option[value="small"]').waitFor({ state: "attached" });
  await model.selectOption("small");
  const level = field("concierge.ai.level");
  assert.equal(await level.locator('option[value="medium"]').isDisabled(), true);
  assert.equal(await level.locator('option[value="high"]').isDisabled(), false);
  await level.locator("select").selectOption("high");
  await card.locator("form[data-save] button[type=submit]").first().click();
  // Drawn again, with what was saved next to the button. (The made-up answer kept nothing.)
  await card.locator(".mvd-settings__save .mvd-settings__said").filter({ hasText: "How much it thinks" }).waitFor();
  assert.deepEqual(sent, { "concierge.ai.provider": "openai", "concierge.ai.model": "small", "concierge.ai.level": "high" });

  // Saved before the list is there: Save waits, and the model of the other provider does not go along.
  await provider.selectOption("anthropic");
  await said.filter({ hasText: "Save first" }).waitFor();
  await model.fill("claude-made-up");
  let go;
  hold = new Promise((resolve) => { go = resolve; });
  sent = null;
  await provider.selectOption("openai");
  const save = card.locator("form[data-save] button[type=submit]").first();
  await save.click();
  await page.waitForTimeout(300);
  assert.equal(sent, null);
  assert.equal(await save.isDisabled(), true);
  hold = null;
  go();
  await card.locator(".mvd-settings__save .mvd-settings__said").filter({ hasText: /\S/ }).waitFor();
  assert.deepEqual(sent, { "concierge.ai.provider": "openai" });

  // Without a list the name is typed.
  await provider.selectOption("compatible");
  await said.filter({ hasText: "type the name" }).waitFor();
  assert.equal(await field("ai.compatible.address").isVisible(), true);
  await model.fill("made-up:8b");
  assert.equal(await model.inputValue(), "made-up:8b");

  // Saving something else on the card draws it again: what was chosen here still counts.
  const more = card.locator("details[data-more]").first();
  await more.locator("summary").click();
  await more.locator('[data-key="concierge.ai.dollars_per_month"] input').fill("50");
  await more.locator("button[type=submit]").click();
  await more.locator(".mvd-settings__said").filter({ hasText: /\S/ }).waitFor();
  await said.filter({ hasText: "type the name" }).waitFor();
  assert.equal(await provider.inputValue(), "compatible");
  assert.equal(await model.inputValue(), "made-up:8b");
  assert.equal(await field("ai.compatible.address").isVisible(), true);
  assert.equal(await field("concierge.ai.anthropic_key").isVisible(), false);

  await provider.selectOption("off");
  assert.equal(await field("ai.compatible.address").isVisible(), false);
  assert.equal(await card.locator("[data-goes]").first().innerText(), "");

  // The fallback has its own three, and its key shows with the first choice's.
  const second = card.locator("form").last();
  await field("concierge.ai.fallback_provider").locator("select").selectOption("openai");
  await second.locator('option[value="small"]').waitFor({ state: "attached" });
  assert.match(await second.locator("[data-goes]").innerText(), /OpenAI/);
  assert.equal(await field("ai.openai.key").isVisible(), true);
  assert.equal(await provider.inputValue(), "off");

  // Under an answer: who gave it, and why not the first choice. Names are text, never code.
  const other = await context.newPage();
  other.on("pageerror", (error) => problems.push(error.message));
  await other.route("**/api/concierge/threads/*", async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const of = body.messages.find((m) => m.from_concierge);
    of.made_by = "openai/small<img src=x onerror=boom()>";
    of.moved = "anthropic/claude-opus-5-6 provider_down";
    await route.fulfill({ response, json: body });
  });
  const threads = await (await context.request.get(`${base}/api/concierge/threads`)).json();
  const answered = threads.threads.find((x) => x.messages > 1) || threads.threads[0];
  await other.goto(`${base}/#/concierge?thread=${answered.id}`);
  const under = other.locator(".mvd-thread small").filter({ hasText: "Answered by small<img" });
  await under.waitFor();
  assert.match(await under.innerText(), /\(OpenAI.*Anthropic \(Claude\) could not: it had a fault\./);

  assert.deepEqual(problems, []);
  console.log(`${name} choosing a model: 0 problems`);
} finally {
  await browser.close();
}
