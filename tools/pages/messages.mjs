// New messages in an open conversation, in two tabs on the MVD of tools/pages/serve.py: they
// show by themselves, the answer that is being written stays with the keyboard in it, and they
// count as read only once the person does something.
//
//   node tools/pages/messages.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);
const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 900, height: 800 } });
  const problems = [];
  const open = async (hash) => {
    const page = await context.newPage();
    page.on("pageerror", (error) => problems.push(error.message));
    await page.goto(`${base}/${hash}`);
    await page.locator("main h1").waitFor();
    return page;
  };
  const say = async (page, form, text) => {
    await page.locator(`${form} textarea`).fill(text);
    await page.locator(`${form} button[type=submit]`).click();
    await page.locator(".mvd-thread li").filter({ hasText: text }).waitFor();
  };
  const row = (page, text) => page.locator(".mvd-thread > li").filter({ hasText: text });

  const there = await open("#/conversations");
  await there.locator("main a").filter({ hasText: "Moving the photos" }).click();
  await there.locator(".mvd-conv-reply").waitFor();
  const here = await open(new URL(there.url()).hash);
  // On this page the newest message looks as if an assistant wrote it.
  await here.route(/\/api\/communication\/conversations\/cv_[0-9a-f]+\?/, async (route) => {
    const response = await route.fetch();
    const found = await response.json();
    for (const m of found.messages) if (m.text.startsWith("As an assistant")) Object.assign(m, { author: "p_made_up", author_name: "assistant-a" });
    await route.fulfill({ response, json: found });
  });
  // Opening it already told what was read; that can still be on its way.
  const last = await here.evaluate(async () => {
    const id = new URLSearchParams(location.hash.split("?")[1]).get("c");
    const { messages } = await (await fetch(`/api/communication/conversations/${id}?limit=200&before=1000000`)).json();
    return messages.at(-1).seq;
  });
  const read = [];
  here.on("request", (request) => { if (request.url().endsWith("/read") && request.postDataJSON().up_to > last) read.push(request.postDataJSON().up_to); });

  // WebKit tells by itself of the pointer that lies where it clicked: that is what "still" is here.
  await here.evaluate(() => {
    window.lay = [];
    window.addEventListener("pointermove", (event) => { if (event.isTrusted) window.lay.push([event.screenX, event.screenY]); }, { capture: true });
  });
  const reply = here.locator(".mvd-conv-reply textarea");
  await reply.click();
  await reply.pressSequentially("Half an answer");
  const note = here.locator(".mvd-thread [name=note]").first();
  await note.evaluate((field) => { field.closest("details")?.setAttribute("open", ""); });
  await note.fill("Half a note");
  await reply.focus();
  // WebKit scrolls to what gets the focus a little later: wait until the page lies still.
  const topOf = (field) => field.evaluate(async (el) => {
    let before;
    for (let same = 0; same < 5; before = el.getBoundingClientRect().top) {
      await new Promise((done) => { setTimeout(done, 50); });
      same = el.getBoundingClientRect().top === before ? same + 1 : 0;
    }
    return before;
  });
  const place = await topOf(reply);
  await say(there, ".mvd-conv-reply", "As an assistant: the photos are moved");
  await row(here, "the photos are moved").waitFor({ timeout: 15_000 });
  assert.equal(await reply.inputValue(), "Half an answer");
  assert.equal(await note.inputValue(), "Half a note");
  assert.equal(await reply.evaluate((field) => field === document.activeElement), true);
  const placeNow = await topOf(reply);
  assert.ok(Math.abs(placeNow - place) < 3, `the answer stays in its place: ${place} and now ${placeNow}`);
  assert.equal(await here.locator("#conv-status").innerText(), "New from assistant-a");
  // A pointer that lies still is nobody either, also when the page moves under it.
  const move = (by) => here.evaluate((more) => {
    const [x, y] = window.lay.at(-1) || [0, 0];
    window.dispatchEvent(new PointerEvent("pointermove", { screenX: x + more, screenY: y }));
  }, by);
  await move(0);
  await move(0);
  assert.deepEqual(read, [], `nobody was here yet; the pointer lay at ${JSON.stringify(await here.evaluate(() => window.lay))}`);
  await Promise.all([here.waitForRequest(/\/read$/), here.keyboard.type("!")]);
  assert.equal(read.length, 1);
  await say(there, ".mvd-conv-reply", "And a line after that");
  await row(here, "And a line after that").waitFor({ timeout: 15_000 });
  await move(0);
  await Promise.all([here.waitForRequest(/\/read$/), move(1)]);

  // Once more: every message once, in its order.
  await say(there, ".mvd-conv-reply", "One more line");
  await row(here, "One more line").waitFor({ timeout: 15_000 });
  const texts = await here.locator(".mvd-thread .mvd-conv-text").allInnerTexts();
  assert.deepEqual(texts.slice(-3), ["As an assistant: the photos are moved", "And a line after that", "One more line"]);
  await here.locator(".mvd-conv-reply button[type=submit]").click();
  await row(here, "Half an answer!").waitFor();
  assert.equal(await row(here, "Half an answer!").count(), 1);

  // A new conversation without messages gets its first one too.
  await there.evaluate(() => { location.hash = "#/conversations"; });
  await there.locator("[aria-controls=conv-new]").click();
  await there.locator(".mvd-conv-new [name=title]").fill("Nothing said yet");
  await there.locator(".mvd-conv-new button[type=submit]").click();
  await there.locator("[data-no-messages]").waitFor();
  const empty = await open(new URL(there.url()).hash);
  await empty.locator("[data-no-messages]").waitFor();
  assert.equal(await empty.locator(".mvd-thread").isVisible(), false);
  await say(there, ".mvd-conv-reply", "The first words");
  await row(empty, "The first words").waitFor({ timeout: 15_000 });
  assert.equal(await empty.locator("[data-no-messages]").count(), 0);

  // The same for a thread with the Concierge.
  await there.evaluate(() => { location.hash = "#/concierge?view=conversations"; });
  await there.locator('main a[href*="thread="]').first().click();
  await there.locator(".mvd-concierge-reply").waitFor();
  const asked = await open(new URL(there.url()).hash);
  await asked.locator(".mvd-concierge-reply textarea").fill("Half a question");
  await say(there, ".mvd-concierge-reply", "And the one after that?");
  await asked.bringToFront();
  await row(asked, "And the one after that?").waitFor({ timeout: 15_000 });
  assert.equal(await asked.locator(".mvd-concierge-reply textarea").inputValue(), "Half a question");
  assert.equal(await asked.locator(".mvd-aloud").count(), await asked.locator("[data-aloud]").count());

  // Closed in the other tab: what is being written stays. What the page reads by itself says so,
  // so it does not keep the session going.
  const byHand = [];
  asked.on("request", (request) => { if (request.url().includes("/api/") && !request.headers()["mvd-background"]) byHand.push(request.url()); });
  await say(there, ".mvd-concierge-reply", "The last one");
  await asked.bringToFront();
  await row(asked, "The last one").waitFor({ timeout: 15_000 });
  await there.locator(".mvd-concierge-close-thread").click();
  await there.locator(".mvd-concierge-reply").waitFor({ state: "detached" });
  await asked.bringToFront();
  await asked.locator("#concierge-status").filter({ hasText: "is closed" }).waitFor({ timeout: 15_000 });
  assert.equal(await asked.locator(".mvd-concierge-reply textarea").inputValue(), "Half a question");
  assert.equal(await asked.locator(".mvd-concierge-reply button[type=submit]").isDisabled(), true);
  assert.deepEqual(byHand, []);

  // Nothing written yet: the form goes at once, so nothing typed after it can get lost.
  await there.goto(`${base}/#/concierge?view=conversations`);
  await there.locator(".mvd-concierge-new-wrap > summary").click();
  await there.locator(".mvd-concierge-new textarea").fill("Something else");
  await there.locator(".mvd-concierge-new button[type=submit]").click();
  await there.locator(".mvd-concierge-reply").waitFor();
  const blank = await open(new URL(there.url()).hash);
  await blank.locator(".mvd-concierge-reply").waitFor();
  const forms = [];
  await blank.route(/\/api\/concierge\/threads\/[^/]+$/, async (route) => {
    forms.push(await blank.locator(".mvd-concierge-reply").count());
    await route.continue();
  });
  await there.locator(".mvd-concierge-close-thread").click();
  await there.locator(".mvd-concierge-reply").waitFor({ state: "detached" });
  await blank.bringToFront();
  await blank.locator(".mvd-concierge-reply").waitFor({ state: "detached", timeout: 15_000 });
  await blank.locator("main").filter({ hasText: "is closed" }).waitFor();
  assert.deepEqual(forms.slice(0, 2), [1, 0], "no form while the page is read again");
  await blank.close();

  // Away for more messages than one page holds: the earlier ones are a link away.
  await there.goto(`${base}/#/conversations`);
  await there.locator("main a").filter({ hasText: "Nothing said yet" }).click();
  await there.locator(".mvd-conv-reply").waitFor();
  const away = await open(new URL(there.url()).hash);
  await row(away, "The first words").waitFor();
  assert.equal(await away.locator("[data-earlier]").count(), 0);
  await away.route(/\/api\/communication\/conversations\/cv_[0-9a-f]+\?/, async (route) => {
    const response = await route.fetch();
    const found = await response.json();
    const last = found.messages[found.messages.length - 1];
    found.messages = Array.from({ length: 200 }, (_, at) => ({ ...last, id: `m_made_up_${at}`, seq: 1000 + at, text: `Line ${at}` }));
    await route.fulfill({ response, json: found });
  });
  await say(there, ".mvd-conv-reply", "One of many");
  await away.locator("[data-earlier] a").waitFor({ timeout: 15_000 });
  assert.match(await away.locator("[data-earlier] a").getAttribute("href"), /before=1000$/);

  // A row that goes takes no focus and no half-written note with it.
  const kept = await there.evaluate(async () => {
    const { keepRows, updateRows } = await import("/static/thread_rows.js");
    const list = document.createElement("ul");
    const one = { key: "one", html: '<li><a href="#/made-up">A file</a></li>' };
    const note = { key: "note", html: "<li><input></li>" };
    list.innerHTML = one.html + note.html;
    document.body.append(list);
    keepRows(list, [one, note]);
    list.querySelector("input").value = "Half a note";
    list.querySelector("a").focus();
    updateRows(list, [{ key: "run one", html: `<li><details><summary>Two</summary><ol>${one.html}<li>More</li></ol></details></li>` }], () => {});
    const now = { focus: document.activeElement.textContent, open: list.querySelector("details").open, note: list.querySelector("input")?.value, links: list.querySelectorAll("a").length };
    list.remove();
    return now;
  });
  assert.deepEqual(kept, { focus: "A file", open: true, note: "Half a note", links: 1 });

  assert.deepEqual(problems, []);
  console.log(`${name} new messages: 0 problems`);
} finally {
  await browser.close();
}
