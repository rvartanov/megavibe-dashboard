// Speaks to the Concierge and in a conversation in a real browser, with a made-up microphone, on the MVD of
// tools/pages/serve.py. The provider is answered here, so nothing leaves this machine.
//
//   node tools/pages/voice.mjs https://localhost:PORT STATE.json
import assert from "node:assert/strict";
import { ANSWERED, giveMicrophone, launch, name } from "./browser.mjs";

const [base, state] = process.argv.slice(2);

// A WAV of so many seconds; a browser decodes it the way it decodes an MP3.
function tone(seconds) {
  const samples = 8000 * seconds;
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write("WAVEfmt ", 8);
  [[16, 4], [1, 2], [1, 2], [8000, 4], [16000, 4], [2, 2], [16, 2]].reduce((at, [value, size]) => wav.writeUIntLE(value, at, size), 16);
  wav.write("data", 36);
  wav.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < samples; i += 1) wav.writeInt16LE(Math.round(8000 * Math.sin(i / 3)), 44 + i * 2);
  return wav;
}

const browser = await launch();
try {
  const context = await browser.newContext({ ...ANSWERED, storageState: state, locale: "en-GB", viewport: { width: 390, height: 844 } });
  await giveMicrophone(context);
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
  const leave = page.locator("dialog [data-leave]");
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
  await leave.click(); // the words are not sent yet, so it asks first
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

  // Reading aloud with the provider: only after a yes, with a stop, and it ends with the page.
  const read = [];
  let refuse = null;
  await page.route("**/api/ai/voice/aloud?*", async (route) => {
    read.push(route.request().postDataJSON().text);
    if (refuse) return route.fulfill({ status: 502, json: { detail: { code: refuse } } });
    await route.fulfill({ contentType: "audio/mpeg", body: tone(4) });
  });
  await page.goto(`${base}/#/concierge?view=conversations`);
  await leave.click(); // the words are not sent yet, so it asks first
  await page.locator('main a[href*="thread="]').first().click();
  const answer = page.locator(".mvd-thread .mvd-aloud").first();
  const button = answer.locator(".mvd-aloud__read");
  await button.click();
  assert.match(await answer.locator(".mvd-voice__ask").innerText(), /ElevenLabs/);
  if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-ask.png` });
  await answer.locator('[data-with=""]').click();
  assert.deepEqual(read, []);
  await button.click();
  await answer.locator('[data-with="elevenlabs"]').click();
  await page.waitForTimeout(1000);
  assert.equal(await button.innerText(), "Stop reading");
  assert.ok(await button.evaluate((e) => e === document.activeElement), "the focus is lost");
  assert.equal(read.length, 1);
  assert.equal(read[0], await page.locator(".mvd-thread [data-aloud]").first().innerText());
  if (process.env.SHOT) await page.screenshot({ path: `${process.env.SHOT}-read.png` });
  await button.click();
  assert.equal(await button.innerText(), "Read aloud");
  // The yes is kept; the sound ends by itself, and a refusal says why.
  await button.click();
  await page.waitForTimeout(500);
  assert.equal(await button.innerText(), "Stop reading");
  await page.waitForTimeout(4500);
  assert.equal(await button.innerText(), "Read aloud");
  refuse = "voice_unknown";
  await button.click();
  await answer.locator(".mvd-aloud__said").filter({ hasText: "does not know this voice" }).waitFor();
  assert.equal(read.length, 3);

  // Stopped and read again: the first turn may still be busy, so the page waits for it. When
  // Settings changed, the next tap goes by what is on now.
  refuse = "busy";
  await button.click();
  await page.waitForTimeout(300);
  refuse = null;
  await page.waitForTimeout(2500);
  assert.equal(await button.innerText(), "Stop reading");
  await button.click();
  refuse = "source_changed";
  const none = async (route) => route.fulfill({ json: { person: "p_0000000000000000", listen: null, aloud: null } });
  await page.route("**/api/ai/voice", none);
  await button.click();
  await answer.locator(".mvd-aloud__said").filter({ hasText: "just changed" }).waitFor();
  await page.waitForTimeout(300);
  await button.click();
  await answer.locator(".mvd-aloud__said").filter({ hasText: "no voice for this language" }).waitFor();
  assert.equal(read.length, 6);
  await page.unroute("**/api/ai/voice", none);
  problems.splice(0, problems.length, ...problems.filter((p) => !p.includes("502")));

  // Panel and page together: one microphone, and Stop in a form stops that form's turn.
  const live = () => page.evaluate(() => window.tracks.filter((track) => track.readyState === "live").length);
  await page.setViewportSize({ width: 1400, height: 900 });
  await page.addInitScript(() => {
    window.tracks = [];
    if (!window.MediaDevices) return; // the empty page in between
    const real = MediaDevices.prototype.getUserMedia;
    MediaDevices.prototype.getUserMedia = async function slowly(what) {
      await new Promise((resolve) => setTimeout(resolve, 600));
      const stream = await real.call(this, what);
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
  assert.equal(await page.locator("#concierge [data-aloud]").count(), 0);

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
  console.log(`${name} voice: 0 problems`);
} finally {
  await browser.close();
}
