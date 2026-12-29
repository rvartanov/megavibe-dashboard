// The vault on a phone, on the MVD of tools/pages/serve.py: add an item with its details, see it on its
// own page, copy, change, move and remove it. Then clearing out: choose several items, see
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
  await page.goto(`${base}/#/vault?view=folders`);
  const folder = page.locator(".mvd-folder[data-folder=old]");
  const row = (one) => folder.locator(`.mvd-item[data-name=${one}]`);
  const said = (text) => page.locator("#vault-status").filter({ hasText: text }).waitFor();

  const upkeep = () => page.goto(`${base}/#/vault?view=upkeep`);
  const folders = () => page.goto(`${base}/#/vault?view=folders`);

  // A new item, with its details and a password that MVD makes.
  await folder.locator("summary").first().click();
  await folder.locator("[data-add-panel]").click();
  const add = folder.locator("[data-add]");
  assert.equal(await add.locator("[name=user]").isVisible(), false);
  await add.locator("[name=name]").fill("shop");
  await add.locator("[data-make-words]").click();
  const words = await add.locator("[name=secret]").inputValue();
  assert.match(words, /^[a-z]{4,8}(-[a-z]{4,8}){6}$/);
  await add.locator("[data-make-words]").click();
  assert.notEqual(await add.locator("[name=secret]").inputValue(), words);
  await add.locator("[data-make]").click();
  const made = await add.locator("[name=secret]").inputValue();
  assert.match(made, /^[A-Za-z2-9]{24}$/);
  await add.locator("[name=kind]").selectOption("login");
  await add.locator("[name=user]").fill("person-b");
  await add.locator("[name=address]").fill("https://shop.example.test/?a=b");
  await add.locator("[name=notes]").fill("made-up code");
  await picture("add");
  await add.locator("[type=submit]").click();
  // Refused details keep all that was typed; the item itself is not made twice.
  await add.getByText("shop is added. Its details are not saved yet: Address").waitFor();
  assert.equal(await add.locator("[name=address]").getAttribute("aria-invalid"), "true");
  assert.equal(await add.locator("[name=notes]").inputValue(), "made-up code");
  await add.locator("[name=address]").fill("https://shop.example.test");
  await add.locator("[type=submit]").click();
  await said("shop added.");

  // From the list of all items: the folder of a role is proposed, and made on the way.
  await page.goto(`${base}/#/vault`);
  await page.locator("[data-list]").waitFor();
  await page.getByRole("button", { name: "Add an item" }).first().click();
  const any = page.locator("[data-add-any]");
  await any.locator("[name=to]").selectOption({ label: "Wiki writer" });
  assert.equal(await any.locator("[name=to]").inputValue(), "roles/writer");
  await any.locator("[name=name]").fill("site-key");
  await any.locator("[data-make]").click();
  await any.locator("[name=about]").fill("Puts pages on the site");
  await picture("add-role");
  // What changes while the folder is made does not go along.
  let anySent = "";
  await page.route("**/api/security/folders", async (route) => {
    await any.locator("[name=secret]").fill("typed too late");
    await route.continue();
  });
  await page.route("**/api/security/secrets", (route) => {
    anySent = route.request().postDataJSON().secret;
    return route.continue();
  });
  const anyTyped = await any.locator("[name=secret]").inputValue();
  await any.locator("[type=submit]").click();
  await said("site-key added.");
  await page.unroute("**/api/security/folders");
  await page.unroute("**/api/security/secrets");
  assert.equal(anySent, anyTyped);
  assert.match(page.url(), /folder=roles%2Fwriter&item=site-key$/);
  await page.locator(".mvd-facts").getByText("Puts pages on the site").waitFor();
  await page.goto(`${base}/#/vault?folder=old`);
  await row("shop").waitFor();

  // The page opens on all items, and typing narrows them: here by user name, and by folder.
  await page.goto(`${base}/#/vault`);
  const find = page.locator(".mvd-vault-search [name=q]");
  const listed = page.locator("[data-list] .mvd-item:visible");
  const names = () => listed.evaluateAll((all) => all.map((one) => one.dataset.name));
  await find.waitFor();
  assert.ok((await names()).length > 5);
  await picture("list");
  await find.fill("OLD kéy");
  assert.deepEqual(await names(), ["test-key"]);
  await page.locator("[data-list-count]").getByText("1 of ").waitFor();
  await find.fill("nothing like this");
  await page.getByText("No item matches.").waitFor();
  await find.fill("person-b");
  assert.deepEqual(await names(), ["shop"]);
  // Copy on the row. An old sign-in is asked for the passkey there, and typing on drops that question.
  const old403 = { status: 403, json: { detail: "seeing or changing a value needs a passkey sign-in" } };
  await page.route("**/api/security/secrets/read", (route) => route.fulfill(old403), { times: 1 });
  await listed.locator("[data-copy-item]").click();
  await listed.getByText("Confirm with your passkey").first().waitFor();
  await find.fill("shop person-b");
  await page.locator(".mvd-vault .mvd-confirm").waitFor({ state: "hidden" });
  if (name === "chromium") { // the others do not let a test read the clipboard
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await listed.locator("[data-copy-item]").click();
    await listed.getByText("Copied.").waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), made);
    assert.ok(!(await page.locator(".mvd-vault").innerHTML()).includes(made), "the value is not on the page");
  }
  if (name === "chromium") { // the others have no passkeys here
    // Passkeys are made up here: every answer is accepted, and /me says whose it was.
    await page.evaluate(() => {
      const raw = new Uint8Array([1]).buffer;
      const response = { clientDataJSON: raw, authenticatorData: raw, signature: raw, userHandle: null };
      navigator.credentials.get = () => new Promise((resolve) => { window.confirmNow = () => resolve({ id: "x", rawId: raw, type: "public-key", response }); });
    });
    const options = { status: 200, json: { challenge: "AQ", allowCredentials: [] } };
    await page.route("**/api/core/session/passkey/options", (route) => route.fulfill(options));
    await page.route("**/api/core/session/passkey", (route) => route.fulfill({ status: 200, json: {} }));
    const pressed = () => page.waitForFunction(() => window.confirmNow).then(() => page.evaluate(() => { window.confirmNow(); window.confirmNow = null; }));
    const copy = (one) => page.locator(`[data-list] .mvd-item[data-name=${one}]`);
    await find.fill("old");
    // Two taps, and the refusal of the first comes last: the passkey copies the second.
    const asked = [];
    let slow;
    const held = new Promise((resolve) => { slow = resolve; });
    await page.route("**/api/security/secrets/read", async (route) => {
      const one = route.request().postDataJSON().name;
      asked.push(one);
      if (asked.length > 2) return route.continue();
      if (one === "test-key") await held;
      return route.fulfill(old403);
    });
    await copy("test-key").locator("[data-copy-item]").click();
    await copy("shop").locator("[data-copy-item]").click();
    await copy("shop").locator("[data-confirm]").click();
    assert.equal(await page.evaluate(() => document.body.inert), true); // no other tap meanwhile
    slow();
    await copy("test-key").getByText("Confirm with your passkey").waitFor();
    await pressed();
    await copy("shop").getByText("Copied.").waitFor();
    assert.deepEqual(asked, ["test-key", "shop", "shop"]);
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), made);
    // Somebody else's passkey: MVD refuses it, the page says so and stays, and nothing is read.
    asked.length = 0;
    const sent = [];
    await page.route("**/api/core/session/passkey", (route) => {
      sent.push(route.request().postDataJSON().confirms);
      return route.fulfill({ status: 409, json: { detail: { code: "other_person" } } });
    }, { times: 1 });
    await page.unroute("**/api/security/secrets/read");
    await page.route("**/api/security/secrets/read", (route) => { asked.push("shop"); return route.fulfill(old403); });
    await copy("shop").locator("[data-copy-item]").click();
    await copy("shop").locator("[data-confirm]").click();
    await pressed();
    await page.getByText("belongs to another account").first().waitFor();
    assert.deepEqual(asked, ["shop"]);
    assert.equal(sent[0], (await page.evaluate(() => fetch("/api/core/me").then((r) => r.json()))).id);
    assert.equal(await page.evaluate(() => document.body.inert), false);
    // The question in a dialog, for every other page: once the person went elsewhere, their yes
    // does not do the step again.
    const tried = [];
    await page.route("**/services/photos/disable", (route) => { tried.push(1); return route.fulfill({ status: 403, json: { detail: { code: "strong_sign_in" } } }); });
    const vaultAt = page.url();
    for (const leaves of [false, true]) {
      await page.evaluate(() => { location.hash = "#/services"; });
      const photos = page.locator("[data-service=photos]");
      await photos.locator("details").first().evaluate((one) => { one.open = true; });
      await photos.locator("[data-toggle=disable]").click();
      await page.locator("[data-you=passkey]").click();
      if (leaves) await page.evaluate(() => { location.hash = "#/account"; });
      await pressed();
      await page.locator(".mvd-confirm-you").waitFor({ state: "detached" });
      await page.waitForTimeout(300);
      assert.equal(tried.length, leaves ? 3 : 2);
    }
    await page.unroute("**/services/photos/disable");
    await page.evaluate((at) => { location.hash = new URL(at).hash; }, vaultAt);
    await find.fill("old");
    // If it is somebody else after all, the page starts again.
    asked.length = 0;
    await copy("shop").locator("[data-copy-item]").click();
    await copy("shop").locator("[data-confirm]").click();
    await page.route("**/api/core/me", (route) => route.fulfill({ status: 200, json: { id: "p_other", actions: [] } }), { times: 1 });
    const again = page.waitForEvent("load");
    await pressed();
    await again;
    await find.waitFor();
    assert.deepEqual(asked, ["shop"]);
    assert.equal(await find.inputValue(), "");
    await page.unroute("**/api/security/secrets/read");
    await page.unroute("**/api/core/session/passkey");
    await page.unroute("**/api/core/session/passkey/options");
    // Somebody else signed in in another tab: every request says whose page it is, the server
    // refuses it, and the page starts again as theirs.
    const mine = (await page.evaluate(() => fetch("/api/core/me").then((r) => r.json()))).id;
    const answers = [];
    await page.route("**/api/security/secrets/read", async (route) => {
      assert.equal(route.request().headers()["mvd-person"], mine);
      const answer = await route.fetch({ headers: { ...route.request().headers(), "mvd-person": "p_0000000000000000" } });
      answers.push([answer.status(), (await answer.json()).detail.code]);
      return route.fulfill({ response: answer });
    }, { times: 1 });
    await find.fill("shop");
    const anew = page.waitForEvent("load");
    await copy("shop").locator("[data-copy-item]").click();
    await anew;
    await find.waitFor();
    assert.deepEqual(answers, [[409, "other_session"]]);
    await find.fill("shop person-b");
  }
  // Back from the item: what was typed is still there.
  await listed.locator("a").click();
  await page.locator(".mvd-vault-item").waitFor();
  await page.goto(`${base}/#/vault`);
  await find.waitFor();
  assert.equal(await find.inputValue(), "shop person-b");
  await listed.locator("a").click();
  const item = page.locator(".mvd-vault-item");
  const value = item.locator("[data-part=value]");
  await item.getByText("person-b").waitFor();
  assert.equal(await value.locator("textarea").isVisible(), false);
  await picture("item");
  await value.locator("[data-show]").click();
  await value.locator("textarea").waitFor();
  assert.equal(await value.locator("textarea").inputValue(), made);
  await value.locator("[data-show]").click();
  assert.equal(await value.locator("textarea").inputValue(), "");
  if (name === "chromium") { // the others do not let a test read the clipboard
    await value.locator("[data-copy]").click();
    await value.getByText("Copied.").waitFor();
    assert.equal(await page.evaluate(() => navigator.clipboard.readText()), made);
    assert.equal(await value.locator("textarea").isVisible(), false);
  }
  await item.locator("[data-part=notes] [data-show]").click();
  await item.locator("[data-part=notes] textarea").waitFor();
  assert.equal(await item.locator("[data-part=notes] textarea").inputValue(), "made-up code");

  await item.locator("[data-open=details]").click();
  const details = item.locator("[data-form=details]");
  await details.locator("[name=address]").fill("https://person:code@shop.example.test");
  await details.locator("[type=submit]").click();
  await details.getByText("Address: without a user name").waitFor();
  await details.locator("[name=address]").fill("");
  await details.locator("[name=about]").fill("Orders for the office");
  await picture("change");
  await details.locator("[type=submit]").click();
  await said("shop saved.");
  await item.locator(".mvd-facts").getByText("Orders for the office").waitFor();
  assert.equal(await item.getByText("https://shop.example.test").count(), 0);
  assert.equal(await item.locator("[data-part=notes]").count(), 1); // not sent, so kept
  await item.locator("[data-open=new-value]").click();
  const change = item.locator("[data-form=new-value]");
  await change.locator("[name=secret]").fill("the first text");
  // The passkey question goes when something else is filled in: the first text is never saved.
  // A browser without passkeys (WebKit on Linux) only says it, without a button.
  const old = { status: 403, json: { detail: "seeing or changing a value needs a passkey sign-in" } };
  await page.route("**/api/security/secrets", (route) => route.fulfill(old), { times: 1 });
  await change.locator("[type=submit]").click();
  await change.getByText("Confirm with your passkey").first().waitFor();
  await change.locator("[data-make]").click();
  await item.locator("[data-confirm]").waitFor({ state: "hidden" });
  const latest = await change.locator("[name=secret]").inputValue();
  await change.locator("[type=submit]").click();
  await change.waitFor({ state: "hidden" }); // drawn again
  await said("shop saved.");
  await item.locator("[data-used]").getByText("Replaced on").waitFor();
  const today = await page.evaluate(() => new Date().toLocaleDateString("en-GB").replaceAll("/", "-"));
  assert.equal(await item.locator("[data-since] dd").innerText(), today);

  // The value it replaced: seen, and put back.
  await item.locator("[data-versions] summary").first().click();
  const earlier = item.locator("[data-version]");
  await earlier.first().waitFor();
  assert.equal(await earlier.count(), 1);
  await earlier.locator("[data-show]").click();
  await earlier.locator("textarea").waitFor();
  assert.equal(await earlier.locator("textarea").inputValue(), made);
  await picture("versions");
  await earlier.locator(".mvd-confirm-step summary").click();
  await earlier.locator("[data-restore]").click();
  await said("The earlier value is back.");
  await item.locator("[data-versions] summary").first().click();
  await earlier.locator("[data-show]").click();
  await earlier.locator("textarea").waitFor();
  assert.equal(await earlier.locator("textarea").inputValue(), latest);

  // Details that cannot be read leave the value within reach.
  await page.route("**/api/security/secrets/details", (route) => route.fulfill({ status: 503, json: { detail: "made up" } }), { times: 1 });
  await page.goto("about:blank");
  await page.goto(`${base}/#/vault?folder=old&item=shop`);
  await item.getByText("The details of this item cannot be read.").waitFor();
  await value.locator("[data-show]").click();
  await value.getByText("Shown for one minute.").waitFor();
  assert.equal(await value.locator("textarea").inputValue(), made);

  // An answer that comes late does not draw over the page the person went to.
  let answer;
  const asked = new Promise((resolve) => {
    page.route("**/api/security/secrets/details", async (route) => {
      resolve();
      await new Promise((go) => { answer = go; });
      await route.continue();
    }, { times: 1 });
  });
  await page.goto("about:blank");
  await page.goto(`${base}/#/vault?folder=old&item=shop`);
  await asked;
  await page.evaluate(() => { location.hash = "#/vault"; });
  await find.waitFor();
  const late = page.waitForResponse("**/api/security/secrets/details");
  answer();
  await late;
  await page.waitForTimeout(300);
  assert.equal(await item.count(), 0);
  await page.goto(`${base}/#/vault?folder=old&item=shop`);

  await item.locator("[data-used] summary").click();
  await item.getByText("Not read by a program").waitFor();
  await item.locator("[data-reach] summary").click();
  await item.locator("[data-reach] li").first().waitFor();
  // A role gets access to this one item, and to nothing next to it.
  const give = item.locator("[data-reach-add]");
  await item.locator("[data-reach] details summary").click();
  await give.locator("[name=role]").selectOption({ label: "Wiki writer" });
  // Refused halfway: what was given already is taken back.
  const gone = [];
  await page.route("**/api/core/grants/*", (route) => { gone.push(route.request().method()); return route.continue(); });
  let asks = 0;
  await page.route("**/api/core/estate/roles/*/grants", (route) => (++asks === 2 ? route.fulfill({ status: 400, json: { detail: "made up" } }) : route.continue()));
  await give.locator("[type=submit]").click();
  await give.getByText("made up").waitFor();
  assert.deepEqual(gone, ["DELETE"]);
  // Taking it back refused as well: the page says what is left, and the rest can be given after.
  await page.unroute("**/api/core/grants/*");
  asks = 0;
  await page.route("**/api/core/grants/*", (route) => route.fulfill({ status: 403, json: { detail: "made up" } }));
  await give.locator("[type=submit]").click();
  await item.getByText("Wiki writer did not get all of it.").waitFor();
  await page.unroute("**/api/core/estate/roles/*/grants");
  await page.unroute("**/api/core/grants/*");
  await item.locator("[data-reach] details summary").click();
  await give.locator("[name=role]").selectOption({ label: "Wiki writer" });
  await picture("reach-add");
  await give.locator("[type=submit]").click();
  await item.getByText("Wiki writer can reach this now.").waitFor();
  await item.locator("[data-reach] li").filter({ hasText: "Wiki writer" }).getByText("Read", { exact: false }).waitFor();
  const reached = (name) => page.evaluate((one) => fetch(`/api/security/reach?${new URLSearchParams({ folder: "old", name: one })}`).then((r) => r.json()), name);
  assert.deepEqual((await reached("shop")).holders.find((one) => one.name === "writer")?.can, ["names", "read"]);
  assert.equal((await reached("test-key")).holders.some((one) => one.name === "writer"), false);
  await picture("reach");
  await item.locator("[data-move-box] summary").click();
  await item.locator("[name=to_name]").fill("web-shop");
  await item.locator("[data-move] [type=submit]").click();
  await picture("item-move");
  await item.locator("[data-go]").first().click();
  await said("shop is now at old / web-shop.");
  assert.match(page.url(), /item=web-shop$/);
  // The old address opens the item where it is now.
  await page.goto("about:blank");
  await page.goto(`${base}/#/vault?folder=old&item=shop`);
  await page.waitForURL(/item=web-shop$/);
  await item.locator("[data-open=details]").waitFor();
  await item.locator(".mvd-confirm-step summary").click();
  await item.locator("[data-remove]").click();
  await said("web-shop is in the bin.");
  await page.locator("[data-list] .mvd-item[data-name=test-key]").waitFor(); // on the list again
  assert.equal(await page.locator("[data-list] .mvd-item[data-name=web-shop]").count(), 0);
  await page.goto("about:blank");
  await folders();
  await folder.locator("summary").first().click();
  await row("test-key").waitFor();

  // The page of that program says what it read, and what it can read but did not.
  const program = await page.evaluate(() => fetch("/api/core/principals").then((r) => r.json()).then((all) => all.find((one) => one.name === "program-a").id));
  await page.goto(`${base}/#/who/${program}`);
  const reader = page.locator("[data-reader]");
  await reader.locator("[data-read] summary").click();
  await reader.locator("[data-read] a").filter({ hasText: "mail-password" }).waitFor();
  await reader.locator("[data-unread] summary").click();
  await reader.locator("[data-unread] a").filter({ hasText: "test-key" }).waitFor();
  assert.equal(await reader.locator("[data-unread] a").filter({ hasText: "mail-password" }).count(), 0);
  await picture("reader");

  // Replacing what a program uses: that program still has the old value.
  await page.goto(`${base}/#/vault?folder=old&item=mail-password`);
  await item.locator("[data-last]").getByText("program-a on").waitFor(); // in use: said without a tap
  await item.locator("[data-open=new-value]").click();
  await change.locator("[data-who]").getByText("program-a").waitFor();
  await change.locator("[data-copy-new]").click();
  await change.getByText("There is no new value yet.").waitFor();
  await change.locator("[data-make]").click();
  await picture("replace");
  await change.locator("[type=submit]").click();
  await item.locator("[data-used]").getByText("program-a has not read the new value yet").waitFor();
  await picture("replaced");
  await page.goto(`${base}/#/vault?folder=old`);
  await row("mail-password").waitFor();

  // What to look at: the one that ended, and the two that hold the same value.
  assert.equal(await page.locator("[data-look]").count(), 0); // a tab of its own
  await page.locator(".mvd-vault .ds-tabs a").filter({ hasText: "Upkeep" }).click();
  const look = page.locator("[data-look]");
  await look.locator("summary").first().click();
  await look.locator("[data-why=expired] summary").click();
  await look.locator("[data-why=expired] [data-name=mail-password]").waitFor();
  assert.equal(await look.locator("[data-why=old], [data-why=unused]").count(), 0);
  await look.locator("[data-same] button").click();
  await look.getByText("These items hold the same value:").waitFor();
  assert.equal(await look.locator("[data-same] a").filter({ hasText: "unused-token" }).count(), 1);
  // Which passwords are weak or were in a leak: by name, never the value.
  await look.locator("[data-check=weak] button").click();
  await look.locator("[data-check=weak] [data-name=unused-token]").getByText("Shorter than 12 characters.").waitFor();
  await look.locator("[data-check=leaked] button").click();
  await look.locator("[data-check=leaked] [data-name=unused-token]").waitFor();
  assert.equal(await look.getByText("made-up", { exact: true }).count(), 0);
  await picture("look");
  await folders();
  await folder.locator("summary").first().click();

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
  await upkeep();
  await bin.locator("summary").first().click();
  const binned = (item) => bin.locator(`[data-name=${item}]`);
  await picture("bin");
  await binned("unused-token").locator(".mvd-confirm-step summary").click();
  await bin.getByText("This cannot be undone.").first().waitFor();
  await binned("unused-token").locator("[data-erase]").click();
  await binned("unused-token").waitFor({ state: "detached" });
  await page.locator("#vault-status").filter({ hasText: "erased for good" }).waitFor();

  await folders();
  await folder.locator("summary").first().click();
  await folder.locator(".mvd-confirm-step summary").click();
  await folder.locator("[data-drop-folder]").click();
  await folder.waitFor({ state: "detached" });
  // Its folder comes back with it.
  await upkeep();
  await bin.locator("summary").first().click();
  await binned("mail-password").locator("[data-restore]").click();
  await said("mail-password is back in old.");
  await bin.waitFor({ state: "attached" }); // still on this tab
  await folders();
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

  // Arranged by who reads it: the program has no role, so a person says where it goes.
  await upkeep();
  const arrange = page.locator("[data-arrange]");
  // Twelve made-up items first: one is refused, and closing the block halfway changes nothing.
  const many = Array.from({ length: 12 }, (_, i) => ({ folder: "made/up", name: `i${i}`, to_name: `i${i}`, roles: [] }));
  await page.route("**/api/security/arrange", (route) => route.fulfill({ json: { groups: [{ to: "demo", readers: [], items: many }], arranged: 0, days: 30 } }));
  const sent = [];
  let letGo;
  const held = new Promise((resolve) => { letGo = resolve; });
  await page.route("**/api/security/secrets/move", async (route) => {
    const { name } = route.request().postDataJSON();
    sent.push(name);
    await held;
    await route.fulfill(name === "i3" ? { status: 409, json: { detail: "the item exists" } } : { json: { done: true } });
  });
  await arrange.locator("summary").first().click();
  const twelve = arrange.locator("[data-group]");
  await twelve.locator("summary").click();
  await twelve.locator("[type=submit]").click();
  await arrange.locator("summary").first().click();
  await arrange.locator("summary").first().click();
  assert.equal(await twelve.locator("[type=submit]").isDisabled(), true);
  letGo();
  await twelve.getByText("That name exists already.").waitFor();
  assert.deepEqual(sent, many.slice(0, 10).map((one) => one.name));
  assert.equal(await twelve.locator("li").count(), 1);
  await twelve.getByRole("button", { name: "Show the next ten" }).click();
  assert.deepEqual(await twelve.locator("li strong").allTextContents(), ["i10", "i11"]);
  await twelve.getByRole("button", { name: "Show the next ten" }).click();
  assert.deepEqual(await twelve.locator("li strong").allTextContents(), ["i3", "i10", "i11"]);
  assert.equal(await twelve.locator("[name=to_name]").first().isVisible(), true);
  await page.unroute("**/api/security/arrange");
  await page.unroute("**/api/security/secrets/move");
  await arrange.locator("summary").first().click();
  await arrange.locator("summary").first().click();
  const group = arrange.locator("[data-group]").filter({ hasText: "read by program-a (1)" });
  await group.locator("summary").click();
  await group.locator("[type=checkbox]").check();
  await group.locator("[name=to]").fill("shared/mail");
  await picture("arrange");
  // Changed while the passkey is asked for: nothing moves until it is sent again.
  const ask = { status: 403, json: { detail: "seeing or changing a value needs a passkey sign-in" } };
  await page.route("**/api/security/secrets/move", (route) => route.fulfill(ask), { times: 1 });
  await group.locator("[type=submit]").click();
  await group.getByText("Confirm with your passkey").first().waitFor();
  await group.locator("[name=to]").fill("shared/mails");
  await page.locator("[data-confirm]").waitFor({ state: "hidden" });
  // A name that is taken: it stays, with the name to change.
  await page.route("**/api/security/secrets/move", (route) => route.fulfill({ status: 409, json: { detail: "the item exists" } }), { times: 1 });
  await group.locator("[name=to]").fill("shared/mail");
  await group.locator("[type=submit]").click();
  await group.getByText("That name exists already.").waitFor();
  await group.locator("[name=to_name]").fill("mail-login");
  await picture("arrange-again");
  await group.locator("[type=submit]").click();
  await page.locator("#vault-status").filter({ hasText: "1 moved to shared/mail." }).waitFor();
  await arrange.getByText("In place already: 2").waitFor();
  assert.equal(await arrange.locator("[data-group]").filter({ hasText: "program-a" }).count(), 0);

  // Items of another password manager: only what is ticked goes to the vault.
  const bring = page.locator("[data-bring]");
  await bring.locator("summary").click();
  const csv = [
    "folder,favorite,type,name,notes,fields,login_uri,login_username,login_password,login_totp",
    'Home,1,login,Shop,"two\nlines, and a ""quote""",,https://me:pw@shop.example.test/in?token=x,person-a,"made,up",otpauth://totp/a',
    "Home,,login,Shop,,,,person-b,made-up-2,",
    "Home,,note,Wifi,the note,,,,,",
    "Home,,login,Empty,,,,,,",
  ].join("\n");
  await bring.locator("[data-file]").setInputFiles({ name: "x.csv", mimeType: "text/csv", buffer: Buffer.from("no such file") });
  await bring.getByText("This is not a CSV file").waitFor();
  await bring.locator("[data-file]").setInputFiles({ name: "old.csv", mimeType: "text/csv", buffer: Buffer.from("name,password\na,caf\u00e9", "latin1") });
  await bring.getByText("characters that cannot be read here").waitFor();
  const parsed = await page.evaluate(async () => {
    const { itemsFrom } = await import("/static/vault_csv.js");
    const head = "name,url,email,username,password,note,totp";
    const one = (row) => itemsFrom(`${head}\n${row}`);
    const many = itemsFrom(`name,password\n${"same,x\n".repeat(20000)}`).items;
    return {
      comma: one("a,,,,pa,ss,,").broken, short: one("a,,,,longpa").broken, after: one('a,,,,"x"y,,').broken,
      spaces: one('a,,,, "p,w" ,,').items[0].value, kept: one('a,,,," p ",,').items[0].value,
      two: one('a,"https://a.test,https://b.test/x",e@x.test,,pw,,').items[0],
      both: one("a,,e@x.test,person-a,pw,,").items[0],
      note: one("a,,,person-a,,signs in elsewhere,").items[0],
      hidden: [one("a,me:pw@host.test,,,pw,,").items[0], one("a,https://me:p/w@host.test,,,pw,,").items[0]],
      odd: ["https://me:p?w@h.test", "https://me:p#w@h.test/x", "me:p?w@h.test", "me:p@ss@h.test", "https://me:p@ss@h.test"].map((a) => one(`a,${a},,,pw,,`).items[0]).map((i) => [i.address, i.notes.includes("me:p")]),
      plain: ["https://h.test/@me", "https://me@h.test/x?y", "https://h.test:8080/in", "mailto:a@b.test", "h.test/x#y"].map((a) => one(`a,${a},,,pw,,`).items[0].address),
      blank: one("a,,,,  ,a note,").items[0], lines: itemsFrom(`${head}\r\na,,,,"x\r\ny",,\r\n\r\nshort,row\r\n`).broken,
      ends: ["name,password\na,longp", "name,password\na,long\n", 'name,password\na,"long"'].map((x) => itemsFrom(x).cut),
      cut: itemsFrom(`${head}\na,,,,"cut`), names: new Set(many.map((i) => i.name)).size,
    };
  });
  assert.deepEqual([parsed.comma, parsed.short, parsed.after], [[2], [2], [2]]);
  assert.deepEqual([parsed.spaces, parsed.kept, parsed.cut, parsed.names], ["p,w", " p ", null, 20000]);
  assert.deepEqual([parsed.two.address, parsed.two.user, parsed.two.notes], ["https://a.test", "e@x.test", "https://b.test/x"]);
  assert.deepEqual([parsed.both.user, parsed.both.notes], ["person-a", "e@x.test"]);
  assert.deepEqual([parsed.note.kind, parsed.note.value, parsed.note.user, parsed.note.notes], ["note", "signs in elsewhere", "", "person-a"]);
  assert.deepEqual(parsed.odd, Array(5).fill(["", true]));
  assert.deepEqual(parsed.plain, ["https://h.test/@me", "https://h.test/x", "https://h.test:8080/in", "a@b.test", "h.test/x"]);
  assert.deepEqual([parsed.blank.value, parsed.blank.notes, parsed.lines, parsed.ends], ["  ", "a note", [5], [true, false, false]]);
  assert.deepEqual([parsed.hidden[0].address, parsed.hidden[1].address], ["host.test", ""]);
  await bring.locator("[data-file]").setInputFiles({ name: "items.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
  await bring.getByText("Found: 3.").waitFor();
  assert.match(await bring.locator("[data-said]").textContent(), /Rows without a value: 1\..*columns favorite, type\./);
  assert.ok(!(await bring.innerHTML()).includes("made"), "no value is shown");
  await bring.locator("[name=all]").selectOption("infra");
  const brought = bring.locator("[name=name]");
  assert.deepEqual(await brought.evaluateAll((all) => all.map((one) => one.value)), ["Shop", "Shop (person-b)", "Wifi"]);
  await bring.locator("li [type=checkbox]").nth(1).uncheck();
  await picture("bring");
  // Thirty more: what is not on the page yet is never added, also not after a question halfway.
  const thirty = ["name,password", ...Array.from({ length: 30 }, (_, i) => `n${i},made-up`)].join("\n");
  const put = [];
  await page.route("**/api/security/secrets", (route) => {
    put.push(route.request().postDataJSON().name);
    return put.length === 3 ? route.fulfill(ask) : route.fulfill(put.at(-1) === "n5" ? { status: 409, json: { detail: "the item exists" } } : { json: { saved: true } });
  });
  await page.route("**/api/security/secrets/details", (route) => route.fulfill({ json: { saved: true } }));
  await bring.locator("[data-file]").setInputFiles({ name: "thirty.csv", mimeType: "text/csv", buffer: Buffer.from(thirty) });
  await bring.getByText("25 of 30 left").waitFor();
  await bring.locator("[type=submit]").click();
  await bring.getByText("Confirm with your passkey").first().waitFor();
  assert.equal(await bring.locator("li").count(), 23);
  await bring.locator("[type=submit]").click();
  await bring.getByText("Added: 22.").waitFor();
  await bring.getByText("6 of 6 left").waitFor();
  assert.deepEqual(await brought.evaluateAll((all) => all.map((one) => one.value)), ["n5", "n25", "n26", "n27", "n28", "n29"]);
  assert.equal(put.filter((one) => /n2[5-9]/.test(one)).length, 0);
  // The vault is away for a moment: the details wait. Then it refuses the notes: only those are lost.
  await page.unroute("**/api/security/secrets/details");
  let away = true;
  await page.route("**/api/security/secrets/details", (route) => {
    const sent = route.request().postDataJSON();
    if (away) return route.fulfill({ status: 503, json: { detail: "made up" } });
    return route.fulfill("secret_notes" in sent ? { status: 400, json: { detail: "the notes are too long" } } : { json: { saved: true } });
  });
  await bring.locator("[data-file]").setInputFiles({ name: "one.csv", mimeType: "text/csv", buffer: Buffer.from("name,url,password,notes\nlong,https://a.test,made-up,too long") });
  await bring.getByText("Found: 1.").waitFor();
  await bring.locator("[type=submit]").click();
  await bring.getByText("1 of 1 left").waitFor();
  await bring.locator("[role=status]").filter({ hasText: "long" }).waitFor();
  assert.equal(await brought.first().isDisabled(), true);
  const before = put.length;
  away = false;
  await bring.locator("[type=submit]").click();
  await page.locator("#vault-status").filter({ hasText: "copy it yourself: long: Notes." }).waitFor();
  assert.equal(put.length, before);
  await page.unroute("**/api/security/secrets");
  await page.unroute("**/api/security/secrets/details");
  await bring.locator("summary").click();
  await bring.locator("[data-file]").setInputFiles({ name: "items.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
  await bring.getByText("Found: 3.").waitFor();
  await bring.locator("[name=all]").selectOption("demo");
  await bring.locator("[name=all]").selectOption("infra");
  await bring.locator("li [type=checkbox]").nth(1).uncheck();

  // The passkey is asked for after the value was stored: the details follow, the value is not sent twice.
  await page.route("**/api/security/secrets/details", (route) => route.fulfill(ask), { times: 1 });
  await bring.locator("[type=submit]").click();
  await bring.getByText("Confirm with your passkey").first().waitFor();
  assert.equal(await brought.first().isDisabled(), true);
  await bring.locator("[type=submit]").click();
  await page.locator("#vault-status").filter({ hasText: "Import finished, added: 2. When you have everything, delete the CSV file" }).waitFor();
  const kept = await page.evaluate(async () => {
    const ask = (path, body) => fetch(`/api/security/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then((r) => r.json());
    const shop = { folder: "infra", name: "Shop" };
    return [await ask("secrets/read", shop), await ask("secrets/details", shop), await ask("secrets/notes", shop), await ask("secrets/read", { folder: "infra", name: "Wifi" })];
  });
  assert.equal(kept[0].value, "made,up");
  assert.deepEqual([kept[1].user, kept[1].address, kept[1].kind], ["person-a", "https://shop.example.test/in", "login"]);
  assert.equal(kept[2].notes, 'two\nlines, and a "quote"\n\notpauth://totp/a');
  assert.equal(kept[3].value, "the note");

  // The vault as an encrypted file.
  const take = page.locator("[data-take]");
  await take.locator("summary").click();
  await take.locator("[data-make]").click();
  await take.locator("[type=checkbox]").check();
  await take.locator("[data-make-words]").click();
  assert.equal(await take.locator("[type=checkbox]").isChecked(), false); // a new one is not kept yet
  assert.match(await take.locator("[name=secret]").inputValue(), /^([a-z]+-){6}[a-z]+$/);
  await take.locator("[type=checkbox]").check();
  await take.locator("[type=submit]").click();
  const save = take.locator("a[download]");
  await save.waitFor();
  await picture("take");
  const colour = (one) => one.evaluate((el) => getComputedStyle(el).color);
  assert.equal(await colour(save), await colour(take.locator("[type=submit]")));
  const [file] = await Promise.all([page.waitForEvent("download"), save.click()]);
  assert.match(file.suggestedFilename(), /^vault-\d{4}-\d\d-\d\d\.kdbx$/);

  // A tab that was opened before anybody signed in learns who it is for before it shows a page.
  const early = await browser.newContext({ ...ANSWERED, locale: "en-GB", viewport: { width: 375, height: 812 } });
  const tab = await early.newPage();
  await tab.goto(`${base}/`);
  await tab.locator("main form").first().waitFor();
  await early.addCookies((await context.storageState()).cookies);
  const firstAsk = tab.waitForRequest((r) => r.url().includes("/api/concierge/") && r.headers()["mvd-person"]);
  // What somebody else typed in this tab is not shown to this person; their own text is.
  const draft = (person) => tab.evaluate((who) => sessionStorage.setItem("mvd-concierge-draft", JSON.stringify({ person: who, value: "typed before" })), person);
  const typed = tab.locator(".mvd-concierge-new textarea");
  await draft("p_0000000000000000");
  await tab.evaluate(() => { location.hash = "#/concierge?view=conversations"; });
  const whose = (await firstAsk).headers()["mvd-person"];
  await typed.waitFor({ state: "attached" });
  assert.equal(await typed.inputValue(), "");
  assert.equal(await tab.evaluate(() => sessionStorage.getItem("mvd-concierge-draft")), null);
  await draft(whose);
  await tab.reload();
  await tab.waitForFunction(() => document.querySelector(".mvd-concierge-new textarea")?.value === "typed before");
  // Signing out that fails says so. When it worked, or the session ended, nobody is known any more:
  // signed in again elsewhere, the page comes back with its menu.
  const account = tab.locator(".mvd-account__button");
  const signOut = async () => { await account.click(); await tab.locator("[data-signout]").click(); };
  await tab.route("**/api/core/session", (route) => route.abort(), { times: 1 });
  await signOut();
  await tab.locator("main [role=alert]").filter({ hasText: "still signed in" }).waitFor();
  await early.clearCookies();
  await tab.evaluate(() => { location.hash = "#/tasks"; });
  await tab.locator(".mvd-signin").waitFor();
  await early.addCookies((await context.storageState()).cookies);
  await tab.evaluate(() => { location.hash = "#/settings"; });
  await account.waitFor();
  await early.close();
  assert.deepEqual(problems, []);
  console.log(`${name} vault: cleared out, undone, erased and moved`);
} finally {
  await browser.close();
}
