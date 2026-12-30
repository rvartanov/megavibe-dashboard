// Voice at the Concierge (ADR 0022): speaking is another way to type, and an answer can be read
// aloud. What you say comes into the text field; you read it and press Send yourself.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { remembered } from "/static/account_menu.js";
import { personHeader, somebodyElse, startAgain } from "/static/page_person.js";
import { follow, loudness, pcm16, putIn } from "/static/voice_sound.js";

const API = "/api/ai/voice";
const LANGUAGES = ["nl", "en"];
// Each person's own yes, in this browser, per provider (decision 6).
const agreedKey = (person) => `mvd.voice.agreed.${person}`;

const canRecord = () => Boolean(navigator.mediaDevices?.getUserMedia && window.AudioWorkletNode && window.OfflineAudioContext);
const language = () => document.documentElement.lang.slice(0, 2);
// The page's language first: the provider hears it as a hint, never as a must.
const spoken = () => [...new Set([language(), ...LANGUAGES])].filter((l) => LANGUAGES.includes(l));

const CODES = ["too_short", "too_long", "source_changed", "no_key", "busy", "hour_limit", "day_limit", "key_refused", "provider_limit", "provider_unreachable"];
function errorText(t, error) {
  if (error?.signin) return t("signin.failed");
  if (error?.name === "NotAllowedError" || error?.name === "SecurityError") return t("voice.error.not_allowed");
  if (error?.name === "NotFoundError" || error?.name === "NotReadableError") return t("voice.error.no_microphone");
  const code = error?.detail?.code;
  return CODES.includes(code) ? t(`voice.error.${code}`) : t("voice.error.generic");
}

// -- recording -------------------------------------------------------------------------------

/** Starts the microphone. ``onEnd(why)`` comes once; then ``sound()`` gives the samples. */
async function record(longest, onEnd) {
  // First, while the tap still counts: a browser may keep a later context silent.
  const context = new AudioContext();
  let stream = null;
  const pieces = [];
  let ended = false;
  const close = () => {
    stream?.getTracks().forEach((track) => track.stop());
    if (context.state !== "closed") context.close().catch(() => null);
  };
  const end = (why) => {
    if (ended) return;
    ended = true;
    document.removeEventListener("visibilitychange", hidden);
    close();
    onEnd(why);
  };
  const hidden = () => { if (document.hidden) end("hidden"); };
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
    await context.audioWorklet.addModule("/static/voice_worklet.js");
    await context.resume();
    const source = context.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(context, "mvd-pieces", { numberOfOutputs: 1, channelCount: 1, channelCountMode: "explicit" });
    const next = follow(longest);
    node.port.onmessage = ({ data }) => {
      if (ended) return;
      pieces.push(data);
      const why = next(loudness(data), data.length / context.sampleRate);
      if (why) end(why);
    };
    // Some browsers run a node only when it leads somewhere; this one gives silence.
    source.connect(node).connect(context.destination);
    stream.getAudioTracks()[0].addEventListener("ended", () => end("stopped"));
  } catch (error) {
    // Whatever went wrong: the microphone never stays on.
    close();
    throw error;
  }
  document.addEventListener("visibilitychange", hidden);
  return { stop: () => end("stopped"), drop: () => end("dropped"), rate: context.sampleRate, pieces };
}

/** The pieces as one turn in the form MVD wants. */
async function toTurn({ pieces, rate }, wanted, longest) {
  const length = pieces.reduce((n, p) => n + p.length, 0);
  if (!length) return new ArrayBuffer(0);
  const size = Math.min(Math.floor((length / rate) * wanted), wanted * longest);
  const offline = new OfflineAudioContext(1, Math.max(size, 1), wanted);
  const buffer = offline.createBuffer(1, length, rate);
  let at = 0;
  for (const piece of pieces) {
    buffer.copyToChannel(piece, 0, at);
    at += piece.length;
  }
  const source = offline.createBufferSource();
  source.buffer = buffer;
  source.connect(offline.destination);
  source.start();
  return pcm16((await offline.startRendering()).getChannelData(0));
}

// -- the button --------------------------------------------------------------------------------

// One microphone for the whole page: starting it in one form drops the turn of another, also
// one that still waits for the browser's permission.
let active = null;
// The button that each form has now, so an older one never comes back.
const bound = new WeakMap();

/** Takes the button out of a form (signed out, or drawn again) and drops its turn. */
export function unbindVoice(form) {
  bound.get(form)?.();
  bound.delete(form);
}

/** Puts "Speak" in a form with one text field, for who may use it here; otherwise nothing. */
export async function bindVoice({ t, json }, form) {
  const field = form?.querySelector("textarea");
  const send = form?.querySelector("button[type=submit]");
  if (!field || !send || !canRecord()) return;
  // Asked again each time: another person may have signed in since.
  unbindVoice(form);
  let off = () => null;
  const mine = () => off();
  bound.set(form, mine);
  let state = await json(API).catch(() => null);
  if (!state?.listen || bound.get(form) !== mine) return;
  const box = document.createElement("div");
  box.className = "mvd-voice";
  box.innerHTML = `<div class="mvd-form-actions"><button class="ds-btn mvd-voice__speak" type="button">${esc(t("voice.speak"))}</button>
      <span class="mvd-voice__time" aria-hidden="true"></span></div>
    <p class="ds-muted mvd-voice__said" role="status"></p>
    <div class="mvd-voice__ask" role="group" tabindex="-1" hidden></div>`;
  (send.closest(".mvd-form-actions") || send).before(box);
  const [button, time, said, ask] = ["__speak", "__time", "__said", "__ask"].map((c) => box.querySelector(`.mvd-voice${c}`));
  let turn = null;
  off = () => {
    turn?.drop();
    box.remove();
    show("idle");
  };
  let step = "idle";
  let clock = 0;
  const show = (now, text = "") => {
    step = now;
    // Speaking and working it out: nothing may take the page away meanwhile.
    if (now === "idle") delete button.dataset.busy;
    else button.dataset.busy = "1";
    button.textContent = t(now === "recording" ? "voice.stop" : "voice.speak");
    // Not "disabled": that would take the focus away from who works with the keyboard.
    button.setAttribute("aria-disabled", String(now === "starting" || now === "working"));
    // Sending now would leave the words that are still on their way behind.
    send.disabled = now !== "idle";
    said.textContent = text;
    if (now !== "recording") {
      clearInterval(clock);
      time.textContent = "";
    }
  };
  // The person left this form (another page, a closed panel): nothing more is recorded or sent.
  const gone = () => !box.isConnected || !box.getClientRects().length;

  async function speak() {
    stopReading();
    active?.drop();
    let recording = null;
    let dropped = false;
    const own = { stop: () => recording?.stop(), drop() { dropped = true; recording?.drop(); } };
    active = own;
    turn = own;
    show("starting", t("voice.starting"));
    try {
      const why = await new Promise((resolve, reject) => {
        record(state.max_seconds, resolve).then((made) => {
          recording = made;
          if (dropped || gone() || document.hidden) return made.drop();
          const start = Date.now();
          show("recording", t("voice.recording"));
          clock = setInterval(() => {
            if (gone()) return made.drop();
            const seconds = Math.floor((Date.now() - start) / 1000);
            time.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
          }, 250);
        }, reject);
      });
      if (why === "dropped" || dropped || gone()) return show("idle");
      if (why === "nothing") return show("idle", t("voice.nothing"));
      show("working", t("voice.working", { name: state.listen.name }));
      const body = await toTurn(recording, state.rate, state.max_seconds);
      if (dropped || gone()) return show("idle");
      const query = new URLSearchParams({ source: state.listen.source });
      for (const l of spoken()) query.append("language", l);
      const { text } = await json(`${API}/listen?${query}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body,
      });
      if (!box.isConnected) return show("idle");
      if (!text) return show("idle", t("voice.nothing"));
      const made = putIn(field.value, field.selectionStart, field.selectionEnd, text);
      field.value = made.value;
      field.dispatchEvent(new Event("input", { bubbles: true }));
      show("idle", t(why === "full" ? "voice.done_full" : "voice.done", { seconds: state.max_seconds }));
      if (gone()) return;
      field.focus();
      field.setSelectionRange(made.cursor, made.cursor);
    } catch (error) {
      show("idle", errorText(t, error));
      // Another provider needs another yes; off means no button.
      if (["source_changed", "no_key"].includes(error?.detail?.code)) {
        const fresh = await json(API).catch(() => null);
        if (fresh?.listen) state = fresh;
        else {
          field.focus();
          button.hidden = true;
        }
      }
    } finally {
      if (active === own) active = null;
      if (turn === own) turn = null;
    }
  }

  function askFirst() {
    const { name } = state.listen;
    ask.setAttribute("aria-label", t("voice.ask.title", { name }));
    ask.innerHTML = `<p>${esc(t("voice.ask", { name }))}</p><div class="mvd-form-actions">
      <button class="ds-btn ds-btn--primary" type="button" data-yes>${esc(t("voice.ask.yes"))}</button>
      <button class="ds-btn" type="button" data-no>${esc(t("voice.ask.no"))}</button></div>`;
    ask.hidden = false;
    button.hidden = true;
    said.textContent = "";
    ask.focus();
    const close = () => { ask.hidden = true; button.hidden = false; button.focus(); };
    ask.querySelector("[data-no]").addEventListener("click", close);
    ask.querySelector("[data-yes]").addEventListener("click", () => {
      remembered.set(agreedKey(state.person), state.listen.source);
      close();
      speak();
    });
  }

  button.addEventListener("click", () => {
    if (step === "recording") return turn?.stop();
    if (step !== "idle" || form.dataset.busy) return;
    if (remembered.get(agreedKey(state.person)) === state.listen.source) speak();
    else askFirst();
  });
}

// -- reading aloud -----------------------------------------------------------------------------

const DEVICE = "device";
// Each person's own choice of a voice, in this browser: the device, or a provider they said yes to.
const voiceKey = (person) => `mvd.voice.aloud.${person}`;

// What is read now: its button, and how to end it.
let reading = null;
export function stopReading() {
  if (!reading) return;
  const { button, end, label, said } = reading;
  reading = null;
  end();
  button.textContent = label;
  said.textContent = "";
}
window.addEventListener("hashchange", stopReading);
window.addEventListener("pagehide", stopReading);

// Only a voice the browser reports as on this device: the text goes nowhere (decision 6).
function localVoice() {
  const found = (window.speechSynthesis?.getVoices() || [])
    .filter((v) => v.localService && v.lang.toLowerCase().startsWith(language()));
  return found.find((v) => v.default) || found[0] || null;
}

function sayHere(text, done) {
  const speech = window.speechSynthesis;
  const saying = new SpeechSynthesisUtterance(text);
  saying.voice = localVoice();
  saying.lang = saying.voice.lang;
  saying.onend = done;
  saying.onerror = done;
  speech.speak(saying);
  return () => speech.cancel();
}

/** Lets the provider make the sound and plays it. ``then`` hears "playing", "done" or an error. */
function sayThere(text, source, then) {
  // Made within the tap: a phone lets no sound start later by itself.
  const context = new AudioContext();
  const stop = new AbortController();
  // An iPhone with its sound switch off plays only what says that it is playback.
  const session = navigator.audioSession;
  if (session) session.type = "playback";
  context.resume();
  const ask = async (again) => {
    const response = await fetch(`${API}/aloud?${new URLSearchParams({ source })}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...personHeader() },
      body: JSON.stringify({ text }),
      signal: stop.signal,
    });
    if (response.ok) return response;
    const body = await response.json().catch(() => null);
    if (somebodyElse(response.status, body?.detail)) return startAgain();
    // A turn that was just stopped is still at the provider for a moment: wait for it.
    if (again && body?.detail?.code === "busy") {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      if (!stop.signal.aborted) return ask(again - 1);
    }
    throw Object.assign(new Error(String(response.status)), { signin: response.status === 401, detail: body?.detail });
  };
  const run = async () => {
    const response = await ask(8);
    const sound = await context.decodeAudioData(await response.arrayBuffer());
    if (stop.signal.aborted) return;
    const player = context.createBufferSource();
    player.buffer = sound;
    player.connect(context.destination);
    player.onended = () => then("done");
    player.start();
    then("playing");
    // A phone that locks or takes a call pauses the sound for good: then it is over.
    context.onstatechange = () => { if (context.state !== "running") then("done"); };
  };
  run().catch((error) => { if (!stop.signal.aborted) then("failed", error); });
  return () => {
    stop.abort();
    context.onstatechange = null;
    context.close().catch(() => {});
    if (session) session.type = "auto"; // a microphone does not go with playback
  };
}

function aloudError(t, error, name) {
  if (error?.signin) return t("signin.failed");
  const code = error?.detail?.code;
  if (code === "hour_limit" || code === "day_limit") return t("voice.aloud.error.limit");
  if (code === "text_too_long") return t("voice.aloud.error.text_too_long", { name });
  if (code === "voice_unknown") return t("voice.aloud.error.voice_unknown", { name });
  return ["source_changed", "no_key", "busy", "key_refused", "provider_limit"].includes(code) ? t(`voice.error.${code}`) : t("voice.aloud.error.generic");
}

/** Gives each answer in ``list`` (an element with ``data-aloud``) a button that reads it, with a
 * voice on the device or, for who may and after a yes, with the provider from Settings. ``look``
 * reads whether there is one: another reader when the page does this by itself. */
export async function bindReading({ t, json }, list, look = json) {
  // Drawn again while reading: the button that stops it is gone, so it stops here.
  if (reading && !reading.button.isConnected) stopReading();
  if (!list) return;
  const state = await look(API).catch(() => null);
  let there = window.AudioContext ? state?.aloud || null : null;
  const bind = (words) => {
    words.dataset.bound = "1";
    const box = document.createElement("div");
    box.className = "mvd-aloud";
    box.innerHTML = `<div class="mvd-form-actions"><button class="ds-btn mvd-aloud__read" type="button">${esc(t("voice.read"))}</button>
      <button class="ds-btn mvd-aloud__other" type="button" hidden>${esc(t("voice.aloud.other"))}</button></div>
      <p class="mvd-aloud__said ds-muted" role="status"></p>
      <div class="mvd-voice__ask" role="group" tabindex="-1" hidden></div>`;
    words.after(box);
    const [button, other, said, ask] = [".mvd-aloud__read", ".mvd-aloud__other", ".mvd-aloud__said", ".mvd-voice__ask"].map((c) => box.querySelector(c));

    const read = (which) => {
      stopReading();
      active?.drop();
      const mine = { button, said, label: t("voice.read"), end: () => {} };
      const still = () => reading === mine;
      const done = () => { if (still()) stopReading(); };
      reading = mine;
      button.textContent = t("voice.read_stop");
      other.hidden = !there;
      if (which === DEVICE) {
        said.textContent = "";
        mine.end = sayHere(words.textContent, done);
        return;
      }
      const { name, source } = there;
      said.textContent = t("voice.aloud.loading", { name });
      mine.end = sayThere(words.textContent, source, (how, error) => {
        if (!still()) return;
        if (how === "playing") said.textContent = "";
        else stopReading();
        if (how !== "failed") return;
        said.textContent = aloudError(t, error, name);
        // Settings changed since the page was drawn: the next tap goes by what is on now.
        if (["source_changed", "no_key"].includes(error?.detail?.code)) {
          json(API).then((fresh) => { there = fresh.aloud; other.hidden = !there; }, () => {});
        }
      });
    };

    const choose = () => {
      const here = Boolean(localVoice());
      ask.setAttribute("aria-label", t("voice.aloud.title"));
      ask.innerHTML = `<p>${esc(t(here ? "voice.aloud.ask" : "voice.aloud.ask_only", { name: there.name }))}</p>
        <div class="mvd-form-actions">${here ? `<button class="ds-btn" type="button" data-with="${DEVICE}">${esc(t("voice.aloud.device"))}</button>` : ""}
        <button class="ds-btn" type="button" data-with="${esc(there.source)}">${esc(there.name)}</button>
        <button class="ds-btn" type="button" data-with="">${esc(t("voice.aloud.no"))}</button></div>`;
      ask.hidden = false;
      ask.focus();
      for (const pick of ask.querySelectorAll("[data-with]")) {
        pick.addEventListener("click", () => {
          const which = pick.dataset.with;
          ask.hidden = true;
          ask.innerHTML = "";
          button.focus();
          // "Do not read aloud" also takes an earlier yes back.
          remembered.set(voiceKey(state.person), which);
          if (which) read(which);
        });
      }
    };

    button.addEventListener("click", () => {
      const mine = reading?.button === button;
      stopReading();
      if (mine || !ask.hidden) return;
      if (!there) {
        if (localVoice()) return read(DEVICE);
        said.textContent = t("voice.aloud.error.no_voice");
        return;
      }
      const chosen = remembered.get(voiceKey(state.person));
      if (chosen === there.source || (chosen === DEVICE && localVoice())) read(chosen);
      else choose();
    });
    other.addEventListener("click", () => {
      stopReading();
      if (ask.hidden) choose();
    });
  };
  const put = () => {
    if (!there && !localVoice()) return false;
    for (const words of list.querySelectorAll("[data-aloud]:not([data-bound])")) bind(words);
    return true;
  };
  // Some browsers know their voices only a moment later.
  if (!put()) window.speechSynthesis?.addEventListener("voiceschanged", put, { once: true });
}
