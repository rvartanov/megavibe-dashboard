// Speaks to the Concierge and in a conversation in a real browser, with a made-up microphone, on the MVD of
// tools/pages/serve.py. The provider is answered here, so nothing leaves this machine.
//
//   node tools/pages/voice.mjs http://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { chromium } from "playwright";

const [base, state] = process.argv.slice(2);
const browser = await chromium.launch({
  // A microphone that beeps once a second, and a browser that allows it without asking.
  args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
});
try {
  const context = await browser.newContext({ storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  const page = await context.newPage();
  const problems = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => { if (message.type() === "error") problems.push(message.text()); });
  const heard = [];
  const sent = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && /\/api\/(concierge\/|communication\/.*messages)/.test(request.url())) sent.push(request.url());
  });
  await page.route("**/api/ai/voice/listen?*", async (route) => {
    const request = route.request();
    heard.push({ url: new URL(request.url()), type: request.headers()["content-type"], sound: request.postDataBuffer() });
    await route.fulfill({ json: { text: "is the backup done" } });
  });

  await page.goto(`${base}/#/concierge?view=conversations`);
  await page.locator(".mvd-concierge-new-wrap summary").click();
  const form = page.locator(".mvd-concierge-new");
  await form.locator("textarea").fill("Hello,");
  const speak = form.locator(".mvd-voice__speak");

  // Without a yes nothing is recorded or sent.
  await speak.click();
  const ask = form.locator(".mvd-voice__ask");
  assert.match(await ask.innerText(), /OpenAI/);
  await ask.locator("[data-no]").click();
  assert.equal(await ask.isVisible(), false);
  await speak.click();
  await ask.locator("[data-yes]").click();

  const said = form.locator(".mvd-voice__said");
  await said.filter({ hasText: "I am listening" }).waitFor();
  await page.waitForTimeout(2500);
  assert.equal(heard.length, 0);
  // Who works with the keyboard stays on the button, and a message cannot leave half.
  assert.ok(await speak.evaluate((e) => e === document.activeElement), "the focus is lost");
  assert.equal(await form.locator("button[type=submit]").isDisabled(), true);
  await page.keyboard.press("Enter");
  await said.filter({ hasText: "press Send" }).waitFor();
  assert.equal(await form.locator("textarea").inputValue(), "Hello, is the backup done");
  assert.equal(heard.length, 1);
  assert.equal(heard[0].type, "application/octet-stream");
  assert.equal(heard[0].url.searchParams.get("source"), "openai");
  assert.deepEqual(heard[0].url.searchParams.getAll("language"), ["en", "nl"]);
  const seconds = heard[0].sound.length / 32000;
  assert.ok(seconds > 1.5 && seconds < 6, `${seconds} seconds of sound`);
  let loudest = 0;
  for (let i = 0; i + 1 < heard[0].sound.length; i += 2) loudest = Math.max(loudest, Math.abs(heard[0].sound.readInt16LE(i)));
  assert.ok(loudest > 1000, `the sound is silent (${loudest})`);
  assert.equal(await form.locator("button[type=submit]").isDisabled(), false);
  assert.deepEqual(sent, [], "a spoken turn was sent by itself");

  // The yes is kept in this browser; leaving the page while speaking sends nothing.
  await speak.click();
  await said.filter({ hasText: "I am listening" }).waitFor();
  await page.goto(`${base}/#/account`);
  await page.waitForTimeout(1000);
  assert.equal(heard.length, 1);

  // In a conversation the words land in the answer field; the yes given above holds here too.
  await page.goto(`${base}/#/conversations`);
  await page.locator('main a[href*="conversations?c="]').first().click();
  const reply = page.locator(".mvd-conv-reply");
  await reply.locator(".mvd-voice__speak").click();
  await reply.locator(".mvd-voice__said").filter({ hasText: "I am listening" }).waitFor();
  await page.waitForTimeout(1500);
  await reply.locator(".mvd-voice__speak").click();
  await reply.locator(".mvd-voice__said").filter({ hasText: "press Send" }).waitFor();
  assert.equal(await reply.locator("textarea").inputValue(), "is the backup done");
  assert.equal(heard.length, 2);
  assert.deepEqual(sent, [], "a spoken turn went out as a message by itself");
  assert.equal(await page.locator("main [data-aloud]").count(), 0);
  if (process.env.SHOT) await page.screenshot({ path: process.env.SHOT });

  // Panel and page together: one microphone, and Stop in a form stops that form's turn.
  const live = () => page.evaluate(() => window.tracks.filter((track) => track.readyState === "live").length);
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.addInitScript(() => {
    window.tracks = [];
    if (!navigator.mediaDevices) return; // the empty page in between
    const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async (what) => {
      await new Promise((resolve) => setTimeout(resolve, 600));
      const stream = await real(what);
      window.tracks.push(...stream.getTracks());
      return stream;
    };
  });
  await page.goto("about:blank");
  await page.goto(`${base}/#/concierge?view=conversations`);
  await page.locator(".mvd-concierge-new-wrap summary").click();
  await page.locator(".mvd-concierge-open").click();
  const panel = page.locator("#concierge form");
  await speak.click();
  await panel.locator(".mvd-voice__speak").click();
  await panel.locator(".mvd-voice__said").filter({ hasText: "I am listening" }).waitFor();
  await page.waitForTimeout(800);
  assert.equal(await live(), 1);
  assert.equal(await speak.innerText(), "Speak");

  // Closing the panel turns the microphone off and sends nothing.
  await page.locator(".mvd-concierge-close").click();
  await page.waitForTimeout(500);
  assert.equal(await live(), 0);
  assert.equal(heard.length, 2);

  // Another person in this tab gives their own yes.
  await page.route("**/api/ai/voice", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ json: { ...(await answer.json()), person: "p_0000000000000000" } });
  });
  await page.locator(".mvd-concierge-open").click();
  await panel.locator(".mvd-voice__speak").click();
  assert.equal(await panel.locator(".mvd-voice__ask").isVisible(), true);
  assert.equal(await live(), 0);

  // When sound cannot start after all, the microphone goes off again.
  await page.evaluate(() => { AudioContext.prototype.createMediaStreamSource = () => { throw new DOMException("no", "NotSupportedError"); }; });
  await panel.locator("[data-yes]").click();
  await panel.locator(".mvd-voice__said").filter({ hasText: "did not work" }).waitFor();
  assert.equal(await live(), 0);
  assert.deepEqual(problems, []);
  console.log("voice: 0 problems");
} finally {
  await browser.close();
}
