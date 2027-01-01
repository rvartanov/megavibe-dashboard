// MVD shell: sign-in (passkey, password with a second step, token or one-time link), the domain menu from /api/core/nav, the Reception and the Concierge panel.
// Plain ES module, no build step, no eval (AGENTS.md).
import { registerWorker, showPush } from "/static/push.js";
import { asksForYou, bindConfirmYou } from "/static/confirm_you.js";
import { showDevices } from "/static/devices.js";
import { figure, figurePage, notLoaded } from "/static/brand.js";
import { boot, esc, markCurrent, pageFromHash } from "/static/ds/js/nav.js";
import { menuIcons, menuModel } from "/static/menu.js";
import { applyStoredTheme, bindAccountMenu, remembered } from "/static/account_menu.js";
import { loadDisplayNames } from "/static/actor.js";
import { createI18n, formatDateTime, formatDay, resolveLocale } from "/static/ds/js/i18n.js";
import { showMonitoring } from "/static/monitoring.js";
import { showWho } from "/static/who.js";
import { showMachines } from "/static/machines.js";
import { showDomains } from "/static/domains.js";
import { showSearch } from "/static/search.js";
import { showServices } from "/static/services.js";
import { showHomeDevices } from "/static/home_devices.js";
import { showVisitors } from "/static/visitors.js";
import { showRoles } from "/static/roles.js";
import { showOAuth } from "/static/oauth.js";
import { showOidc } from "/static/oidc.js";
import { showSecurity } from "/static/security.js";
import { showSettings } from "/static/settings.js";
import { onlyAsked, showConcierge } from "/static/concierge.js";
import { lookForAnswer } from "/static/concierge_ai.js";
import { bindReading, bindVoice, stopReading, unbindVoice } from "/static/voice.js";
import { showWiki } from "/static/wiki.js";
import { showConversations } from "/static/conversations.js";
import { showDropboxes } from "/static/dropboxes.js";
import { showLog } from "/static/log.js";
import { showTasks } from "/static/tasks.js";
import { conciergeText, madeBy } from "/static/message_text.js";
import { showApprovals } from "/static/approvals.js";
import { showReception } from "/static/reception.js";
import { bindPageTools } from "/static/page_tools.js";
import { inBackground, keepLive } from "/static/live.js";
import { CONCIERGE_DRAFT, endSession, keepDraft, pageFor, personHeader, somebodyElse, startAgain } from "/static/page_person.js";
import { bindLongLists } from "/static/long_list.js";
import { bindLeaving, moveTo } from "/static/leave.js";
import { keepRelease, pageLeft, stepTaken } from "/static/new_release.js";
import { loadWaiting, waitingCount } from "/static/waiting.js";

// Signed-in browsers hold an HttpOnly session cookie; script never sees a secret.
const OLD_TOKEN_KEY = "mvd.token";
sessionStorage.removeItem(OLD_TOKEN_KEY);
const icons = new Map();
applyStoredTheme();

// How often this tab went to another address, also a link that signs somebody in. A step that waits
// for a confirmation is done again only while this stands still: its page and its person are there.
let moves = 0;
window.addEventListener("hashchange", () => { moves += 1; });

let signIns = 0; // an answer to a request of before the last sign-in says nothing about now

async function json(url, options = {}) {
  const from = moves;
  const session = signIns;
  const asker = me?.id;  // a confirmation later on is for whoever asked now
  const step = options.method && options.method !== "GET";
  if (step) stepTaken();
  // The text of the form that sends this is saved once it worked; a file on its way has none.
  const held = options.held || (step && !options.aside && !options.headers?.["MVD-Background"] ? tools.sending() : []);
  const headers = { "Content-Type": "application/json", ...personHeader(), ...(options.headers || {}) };
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401 && !options.keepOn401) {
    // What a page reads by itself leaves the page alone, so nothing changes under your hands.
    if (!options.headers?.["MVD-Background"] && asker && me?.id === asker && session === signIns) expired();
    throw Object.assign(new Error("signin"), { signin: true });
  }
  // Also what waits for an approval, and what is said to have failed, may have changed the lists.
  if (step && !options.aside && !options.headers?.["MVD-Background"] && response.ok && response.status !== 202) tools.saved(held);
  // Opening a thread with the Concierge marks its answers as read.
  if ((options.method && options.method !== "GET") || url.startsWith("/api/concierge/threads/")) steppedAt = performance.now();
  if (response.status === 202) {
    // Accepted but not done: the change waits for a person's approval. Never treat it as
    // success, so pages keep their input and say that it waits.
    const body = await response.json().catch(() => null);
    if (body?.detail?.status === "approval_required") {
      throw Object.assign(new Error("approval_required"), {
        status: 202,
        approval: body.detail.approval,
        detail: { code: "approval_required", approval: body.detail.approval },
      });
    }
    return body;
  }
  if (!response.ok) {
    // A domain may answer with {detail: {code, ...}}; keep it so the page can say why.
    const body = await response.json().catch(() => null);
    if (somebodyElse(response.status, body?.detail)) return startAgain();
    // A step (not a page that only reads) that needs a new sign-in: ask here, then do it again.
    if (options.method && !options.confirmed && asker && asksForYou(response.status, body?.detail)) {
      if (await confirmYou(undefined, asker) && moves === from) return json(url, { ...options, held, confirmed: true });
    }
    throw Object.assign(new Error(String(response.status)), { status: response.status, detail: body?.detail });
  }
  return response.json();
}

// WebAuthn speaks ArrayBuffers; the server speaks base64url.
const fromB64u = (text) => {
  const padded = text.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(text.length / 4) * 4, "=");
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0)).buffer;
};
const toB64u = (buffer) =>
  btoa(String.fromCharCode(...new Uint8Array(buffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

// Not on every address either: a passkey belongs to a name, so a local entrance has none.
const passkeysSupported = () => methods.passkey && Boolean(window.PublicKeyCredential && navigator.credentials);

// Asks the person to confirm with their passkey. True: done, and the session is new. A page
// that hands over a function may ask to have this device remembered at the same time.
// ``who``: whose step it is, from the moment the step was asked for.
async function confirmYou(remember = Boolean(me?.session?.remembered), who = me.id) {
  const answer = await confirmBox.ask(remember, who);
  if (answer === "other") {
    expired(false);
    throw Object.assign(new Error("signin"), { signin: true });
  }
  if (answer !== "yes") return false;
  await samePerson(who);
  return true;
}

// Someone else's passkey, or no answer to whose it is: nothing of the first person may go on
// under the new name, so the page starts again.
async function samePerson(who) {
  const person = await json("/api/core/me").catch(() => null);
  if (person?.id !== who || me?.id !== who) return startAgain();
  me = person;
  return null;
}

async function confirmWithPasskey() {
  // Until it is known whose passkey it was, nothing here takes a tap: it would go under that name.
  const at = document.activeElement;
  const who = me.id;
  const from = moves;
  document.body.inert = true;
  try {
    await confirmPasskey(undefined, who);
    await samePerson(who);
    if (moves !== from) throw new Error("the page was left");
  } finally {
    document.body.inert = false;
    if (at?.isConnected) at.focus();
  }
}

// To confirm a step of the open page: the server takes only the passkey of whom the page is for.
const confirmPasskey = (remember, who) => signInWithPasskey(remember, who);

async function signInWithPasskey(remember = Boolean(me?.session?.remembered), confirms = null) {
  const options = await json("/api/core/session/passkey/options", { method: "POST", keepOn401: true });
  const credential = await navigator.credentials.get({
    publicKey: {
      ...options,
      challenge: fromB64u(options.challenge),
      allowCredentials: (options.allowCredentials || []).map((c) => ({ ...c, id: fromB64u(c.id) })),
    },
  });
  const r = credential.response;
  await json("/api/core/session/passkey", {
    method: "POST",
    keepOn401: true,
    body: JSON.stringify({
      remember,
      confirms,
      credential: {
        id: credential.id,
        rawId: toB64u(credential.rawId),
        type: credential.type,
        response: {
          clientDataJSON: toB64u(r.clientDataJSON),
          authenticatorData: toB64u(r.authenticatorData),
          signature: toB64u(r.signature),
          userHandle: r.userHandle ? toB64u(r.userHandle) : null,
        },
      },
    }),
  });
}

async function addPasskey(name) {
  const options = await json("/api/core/passkeys/options", { method: "POST" });
  const credential = await navigator.credentials.create({
    publicKey: {
      ...options,
      challenge: fromB64u(options.challenge),
      user: { ...options.user, id: fromB64u(options.user.id) },
      excludeCredentials: (options.excludeCredentials || []).map((c) => ({ ...c, id: fromB64u(c.id) })),
    },
  });
  const r = credential.response;
  await json("/api/core/passkeys", {
    method: "POST",
    body: JSON.stringify({
      name,
      credential: {
        id: credential.id,
        rawId: toB64u(credential.rawId),
        type: credential.type,
        response: {
          clientDataJSON: toB64u(r.clientDataJSON),
          attestationObject: toB64u(r.attestationObject),
          transports: r.getTransports ? r.getTransports() : [],
        },
      },
    }),
  });
}

async function loadIcon(name) {
  if (!/^[a-z-]+$/.test(name)) return "";
  if (!icons.has(name)) {
    const response = await fetch(`/static/ds/icons/lucide/${name}.svg`);
    icons.set(name, response.ok ? (await response.text()).replace("<svg", '<svg class="ds-i" focusable="false"') : "");
  }
  return icons.get(name);
}

// The texts of a language, those of the design system included, read when that language is used.
// Both hold the same keys, so a page never needs the other one.
const TEXTS = { en: "/static/i18n/en.json", nl: "/static/i18n/nl.json" };
const catalogs = { en: {}, nl: {} };
const loaded = new Set();

async function loadTexts(lang) {
  if (loaded.has(lang)) return;
  const response = await fetch(TEXTS[lang]);
  if (!response.ok) throw new Error(`no texts: ${response.status}`);
  Object.assign(catalogs[lang], await response.json());
  loaded.add(lang);
}

function keptLanguage() {
  try {
    return localStorage.getItem("lang");
  } catch {
    return null; // private mode
  }
}

await loadTexts(resolveLocale(keptLanguage(), navigator.languages));
const i18n = createI18n({ catalogs });
// The ways to sign in at this address (a public address has no token or link sign-in).
const methods = await fetch("/api/core/session/methods")
  .then((r) => (r.ok ? r.json() : null))
  .catch(() => null) || { passkey: true, password: true, token: true, link: true };
const t = i18n.t;
let me = null; // GET /api/core/me of who is signed in
const main = document.getElementById("main");
// What the open page draws in. Another address gets an element of its own, so a page that was
// slow to load never draws over the next one. Until that is there, the old page stays in sight.
let view = main;

function openView() {
  const next = document.createElement("div");
  next.append(...view.childNodes);
  main.replaceChildren(next);
  view = next;
}

// The page as it was when the session ended, with what was typed in it: { view, who, hash }.
let kept = null;
// Pages whose fields hold a secret are never kept; the Concierge keeps its own draft.
const NOT_KEPT = new Set(["vault", "account", "passkeys", "oauth", "oidc", "concierge"]);

// Nobody is signed in any more: nothing of the page stays in sight, also not in the title, and
// what is still being read for it draws in an element that is gone.
function closePage() {
  view = document.createElement("div");
  main.replaceChildren(view);
  showSignin();
  document.getElementById("route-status").textContent = "";
  const title = view.querySelector("h1");
  title.tabIndex = -1;
  title.focus({ preventScroll: true });
}

// The session ended while a page was open.
function expired(keep = true) {
  if (!me) return;
  // A message that is on its way is kept by the page itself, when it did not arrive. Only what
  // was typed at this address: the page of before can still be in view.
  const message = keep && pageNow() === "concierge" && tools.typed()
    ? view.querySelector(":is(.mvd-concierge-new, .mvd-concierge-reply):not([data-busy]) textarea")?.value.trim() : "";
  if (message) keepDraft(CONCIERGE_DRAFT, message);
  kept = keep && tools.typed() && !NOT_KEPT.has(pageNow()) ? { view, who: me.id, hash: location.hash } : null;
  closePage();
}

// Signed in again as the same person at the same address: the page with what was typed.
function putBack(person) {
  const old = kept;
  kept = null;
  if (!old || old.who !== person.id || old.hash !== location.hash) return false;
  view = old.view;
  main.replaceChildren(view);
  // A step that was under way when the session ended may be done again.
  for (const busy of view.querySelectorAll("[data-busy]")) delete busy.dataset.busy;
  for (const button of view.querySelectorAll("form button[type=submit]")) button.disabled = false;
  drawn = location.hash;
  tools.back();
  live.wake();
  tellAbove(t("signin.kept"));
  titled();
  return true;
}

// A line above the page that says what happened, and takes the focus so that it is read out.
function tellAbove(text) {
  const line = document.createElement("p");
  line.className = "ds-callout ds-callout--success";
  line.tabIndex = -1;
  line.dataset.told = "";
  line.textContent = text;
  view.querySelector("[data-told]")?.remove();
  view.prepend(line);
  line.focus({ preventScroll: true });
  line.scrollIntoView({ block: "nearest" });
}

// What a page says after it was saved, once the next page is there.
let told = "";
const saved = (text) => { told = text; };

const titled = () => {
  const title = view.querySelector("h1")?.textContent.trim();
  document.title = title ? `${title} · MegaVibe Dashboard` : "MegaVibe Dashboard";
};
const confirmBox = bindConfirmYou({ t, passkey: confirmPasskey, supported: passkeysSupported });
// The choice of last time on this device, so a new sign-in here suggests the same.
const REMEMBER_KEY = "mvd.remember";

// person: GET /api/core/me, or null when nobody is signed in. menu: GET /api/core/nav.
function setSignedIn(person, menu = []) {
  const signedIn = Boolean(person);
  account.show(person);
  concierge.allow(signedIn && menu.some((d) => d.items.some((i) => i.path === "/concierge")));
  document.querySelector(".ds-domains").hidden = !signedIn;
  if (!signedIn) tools.hide();
  // The service worker only shows push messages (ADR 0014); registering it again is harmless.
  if (signedIn) registerWorker();
}

// problem: "token", "passkey", "password", "link", "throttled", "server" or "" (nothing failed yet).
// name: what was typed, so a wrong password does not ask for it again.
function showSignin(problem = "", name = "") {
  me = null;
  setSignedIn(null);
  const message = {
    token: "signin.failed", passkey: "signin.passkey_failed", password: "signin.password_failed",
    link: "signin.link_failed", throttled: "signin.too_many", server: "error.step",
  }[problem];
  view.innerHTML = `<section class="mvd-signin ds-card">${figure()}
    <h1>${esc(t("signin.title"))}</h1>
    <p>${esc(t(methods.passkey ? "signin.intro" : "signin.intro_local"))}</p>
    ${message ? `<p class="ds-callout ds-callout--danger" role="alert">${esc(t(message))}</p>` : ""}
    ${methods.remember ? `<label class="ds-check"><input type="checkbox" name="remember" aria-describedby="remember-hint"${remembered.get(REMEMBER_KEY) === "1" ? " checked" : ""}><span>${esc(t("signin.remember"))}</span></label>
    <p id="remember-hint" class="ds-hint">${esc(t("signin.remember_hint"))}</p>` : ""}
    ${passkeysSupported() ? `<button class="ds-btn ds-btn--primary mvd-passkey-signin" type="button">${esc(t("signin.passkey"))}</button>` : ""}
    ${methods.password ? `<form class="mvd-password-signin"><h2>${esc(t("signin.password_title"))}</h2>
    <label class="ds-field"><span class="ds-label">${esc(t("signin.name"))}</span>
    <input class="ds-input" name="name" value="${esc(name)}" autocomplete="username" autocapitalize="none" spellcheck="false" required maxlength="200"></label>
    <label class="ds-field"><span class="ds-label">${esc(t("signin.password"))}</span>
    <input class="ds-input" name="password" type="password" autocomplete="current-password" required maxlength="200"></label>
    <button class="ds-btn" type="submit">${esc(t("signin.next"))}</button></form>
    ${methods.link ? `<details class="mvd-recover"><summary>${esc(t("signin.recover_title"))}</summary>
    <form><p>${esc(t("signin.recover_intro"))}</p><label class="ds-field"><span class="ds-label">${esc(t("signin.name"))}</span>
    <input class="ds-input" name="name" autocomplete="username" autocapitalize="none" spellcheck="false" required maxlength="200"></label>
    <button class="ds-btn" type="submit">${esc(t("signin.recover_send"))}</button><p role="status"></p></form></details>` : ""}` : ""}
    ${methods.token ? `<details><summary>${esc(t("signin.or_token"))}</summary>
    <form class="mvd-token-signin"><label class="ds-field"><span class="ds-label">${esc(t("signin.token"))}</span>
    <input class="ds-input" name="token" type="password" autocomplete="off" required></label>
    <button class="ds-btn" type="submit">${esc(t("signin.submit"))}</button></form></details>` : ""}</section>`;
  titled();
  // No answer, or a fault of the server, says nothing about what was typed. A passkey that was
  // refused by the browser has no status either, so that one keeps its own words.
  const failed = (error, problem, typed = "") => {
    const server = error.status ? error.status >= 500 : problem !== "passkey";
    showSignin(error.status === 429 ? "throttled" : server ? "server" : problem, typed);
    // The page was drawn again: go on where it went wrong.
    const again = { passkey: ".mvd-passkey-signin", password: ".mvd-password-signin [name=password]" }[problem];
    if (again) view.querySelector(again)?.focus({ preventScroll: true });
  };
  const box = view.querySelector("[name=remember]");
  const remember = () => Boolean(box?.checked);
  box?.addEventListener("change", () => remembered.set(REMEMBER_KEY, box.checked ? "1" : "0"));
  view.querySelector(".mvd-passkey-signin")?.addEventListener("click", () => {
    signInWithPasskey(remember()).then(start).catch((error) => failed(error, "passkey"));
  });
  view.querySelector(".mvd-password-signin")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    const body = JSON.stringify({ name: data.get("name").trim(), password: data.get("password") });
    json("/api/core/session/password", { method: "POST", keepOn401: true, body })
      .then((answer) => showSecondStep({ ...answer, remember: remember() }))
      .catch((error) => failed(error, "password", data.get("name").trim()));
  });
  view.querySelector(".mvd-recover form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const body = JSON.stringify({ name: new FormData(form).get("name").trim() });
    const said = (key) => { form.querySelector("[role=status]").textContent = t(key); };
    json("/api/core/session/recover", { method: "POST", keepOn401: true, body })
      .then(() => said("signin.recover_sent"))
      .catch((error) => said(error.status === 429 ? "signin.too_many" : "error.step"));
  });
  view.querySelector(".mvd-token-signin")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const token = new FormData(event.target).get("token").trim();
    json("/api/core/session", { method: "POST", keepOn401: true, body: JSON.stringify({ token }) })
      .then(start)
      .catch((error) => failed(error, "token"));
  });
}

// The second step of a password sign-in (ADR 0010): the code from the authenticator app,
// or a code by mail. methods: what this person has, e.g. ["totp", "mail"].
function showSecondStep(answer, problem = "", method = "") {
  const methods = answer.second_step || [];
  method ||= methods.includes("totp") ? "totp" : "mail";
  const other = method === "totp" && methods.includes("mail");
  view.innerHTML = `<section class="mvd-signin ds-card">${figure()}
    <h1>${esc(t("signin.second_title"))}</h1>
    ${problem ? `<p class="ds-callout ds-callout--danger" role="alert">${esc(t(problem))}</p>` : ""}
    <form><label class="ds-field"><span class="ds-label">${esc(t("signin.code"))}</span>
    <input class="ds-input" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{6,8}" maxlength="8" required>
    ${problem === "signin.mail_not_sent" ? "" : `<span class="ds-hint">${esc(t(method === "totp" ? "signin.code_hint" : "signin.mail_code_hint"))}</span>`}</label>
    <button class="ds-btn ds-btn--primary" type="submit">${esc(t("signin.submit"))}</button></form>
    ${other ? `<button class="ds-btn mvd-signin-mail" type="button">${esc(t("signin.mail_instead"))}</button>` : ""}
    <button class="ds-btn mvd-signin-back" type="button">${esc(t("signin.back"))}</button></section>`;
  view.querySelector("input").focus();
  const form = view.querySelector("form");
  const sendMail = () => json("/api/core/session/second-step/mail", { method: "POST", keepOn401: true })
    .catch(() => { if (form.isConnected) showSecondStep(answer, "signin.mail_not_sent", method); });
  if (method === "mail" && !problem) sendMail();
  // Switching to mail renders the mail form, which sends the one code.
  view.querySelector(".mvd-signin-mail")?.addEventListener("click", () => showSecondStep(answer, "", "mail"));
  view.querySelector(".mvd-signin-back").addEventListener("click", () => showSignin());
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const code = new FormData(event.target).get("code").trim();
    json("/api/core/session/second-step", { method: "POST", keepOn401: true, body: JSON.stringify({ code, method, remember: answer.remember }) })
      .then(start)
      .catch((error) => (error.status === 429 ? showSignin("throttled") : showSecondStep(answer, !error.status || error.status >= 500 ? "error.step" : method === "mail" ? "signin.mail_code_failed" : "signin.code_failed", method)));
  });
}

async function signOut() {
  if (!await endSession()) {
    // Still signed in: never show the sign-in page as if it worked. It is there already when
    // another request found the session ended.
    if (me) view.innerHTML = figurePage(`<p class="ds-callout ds-callout--danger" role="alert">${esc(t("signin.sign_out_failed"))}</p>`);
    return;
  }
  me = null;
  kept = null;
  location.hash = "#/reception";
  closePage();
}

// Several passkeys per person, each added or removed on its own. The last way to sign in
// (the only working passkey, without a password that works) cannot be removed: its button is
// greyed with the reason.
async function showPasskeys() {
  const mine = view;
  let rows;
  let state;
  try {
    [rows, state] = await Promise.all([json("/api/core/passkeys"), json("/api/core/account/sign-in")]);
  } catch (error) {
    if (error.status !== 403) throw error;
    if (view !== mine) return;
    // Only a fresh, full browser session manages passkeys, and a token session no longer once
    // the first method is set: say so and offer a new sign-in.
    view.innerHTML = `<h1>${esc(t("account.page"))}</h1><p id="passkeys-status" role="status"></p><p role="alert">${esc(t("passkeys.sign_in_again"))}</p>
      <button class="ds-btn ds-btn--primary" type="button">${esc(t("passkeys.sign_in_again_button"))}</button>
      <div class="mvd-account-more"></div>`;
    view.querySelector("button").addEventListener("click", () =>
      confirmYou().then((yes) => (yes ? showPasskeys() : null)).catch(() => showSignin()));
    showAccountMore();
    return;
  }
  if (view !== mine) return; // another page is there already
  const last = rows.some((p) => p.last_method);
  const list = rows.length
    ? `<ul class="mvd-passkeys" aria-label="${esc(t("passkeys.list"))}">${rows.map((p) => `<li class="ds-card">
        <span><strong>${esc(p.name)}</strong><br><span class="ds-muted">${esc(p.last_used_at ? t("passkeys.last_used", { date: formatDay(p.last_used_at) }) : t("passkeys.never_used"))}</span></span>
        <button class="ds-btn" type="button" data-id="${esc(p.id)}" aria-label="${esc(t("passkeys.remove_named", { name: p.name }))}"${p.last_method ? ` disabled aria-describedby="passkeys-last"` : ""}>${esc(t("passkeys.remove"))}</button></li>`).join("")}</ul>
      ${last ? `<p id="passkeys-last" class="ds-hint">${esc(t("passkeys.last_method"))}</p>` : ""}`
    : figurePage(`<p>${esc(t("passkeys.empty"))}</p>`);
  view.innerHTML = `<h1>${esc(t("account.page"))}</h1><h2>${esc(t("passkeys.title"))}</h2><p>${esc(t("passkeys.intro"))}</p>
    <p class="ds-muted">${esc(t("passkeys.no_platform"))}</p>
    <p id="passkeys-status" role="status"></p>${list}
    <form class="mvd-passkey-add"><label class="ds-field"><span class="ds-label">${esc(t("passkeys.name"))}</span>
    <input class="ds-input" name="name" maxlength="60" autocomplete="off"><span class="ds-hint">${esc(t("passkeys.name_hint"))}</span></label>
    <button class="ds-btn ds-btn--primary" type="submit"${passkeysSupported() ? "" : " disabled"}${methods.passkey ? "" : ` aria-describedby="passkeys-local"`}>${esc(t("passkeys.add"))}</button>
    ${methods.passkey ? "" : `<p id="passkeys-local" class="ds-hint">${esc(t("passkeys.local"))}</p>`}</form>
    <p class="ds-muted">${esc(t("passkeys.recovery"))}</p>
    <section class="mvd-password-methods" aria-labelledby="password-methods-title"></section>
    <div class="mvd-account-more"></div>`;
  showAccountMore();
  const status = (key) => {
    const line = document.getElementById("passkeys-status");
    if (line) line.textContent = t(key);
  };
  showPasswordMethods(view.querySelector(".mvd-password-methods"), state);
  view.querySelector("form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = new FormData(event.target).get("name").trim();
    try {
      await addPasskey(name);
      if (view !== mine) return;
      await showPasskeys();
      status("passkeys.added");
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      status({ 404: "passkeys.unavailable", 403: "passkeys.sign_in_again" }[error.status] || "passkeys.add_failed");
    }
  });
  for (const button of view.querySelectorAll("button[data-id]")) {
    button.addEventListener("click", async () => {
      try {
        await json(`/api/core/passkeys/${encodeURIComponent(button.dataset.id)}`, { method: "DELETE" });
        if (view !== mine) return;
        await showPasskeys();
        status("passkeys.removed");
      } catch (error) {
        if (error.signin) return; // the sign-in page is there already
        status({ 403: "passkeys.sign_in_again", 409: "passkeys.last_method" }[error.status] || "error.step");
      }
    });
  }
}

// The language of a person (null: follow the browser), used by the shell and every page.
let picks = 0;
let picked = i18n.locale; // also while its texts are still on their way

// False: another one was picked while the texts of this one were read.
async function useLanguage(code) {
  picks += 1;
  const mine = picks;
  const lang = resolveLocale(code, code ? [] : navigator.languages);
  picked = lang;
  try {
    await loadTexts(lang);
  } catch (error) {
    if (mine !== picks) return false;
    picked = i18n.locale;
    throw error;
  }
  if (mine !== picks) return false;
  i18n.setLocale(lang);
  if (code) return true;
  // The design system keeps every choice in this browser; following it means keeping none.
  try {
    localStorage.removeItem("lang");
  } catch {
    /* private mode */
  }
  return true;
}

// Draws the shell and the page in the picked language at once, then keeps it on the account.
async function chooseLanguage(code) {
  if (!await mayLeave()) return void account.draw(); // the page is drawn again in that language
  let said = "account.language.saved";
  try {
    if (!await useLanguage(code)) return;
    account.draw();
    concierge.refresh();
    await json("/api/core/account/language", { method: "PUT", body: JSON.stringify({ language: code }) });
    me.language = code;
  } catch (error) {
    if (error.signin) return; // the sign-in page is there already
    said = "account.language.not_saved";
  }
  await route();
  countNow(); // its words are in the language too
  const status = document.getElementById("language-status");
  if (status) status.textContent = t(said);
}

// The last part of the account page: the language and how you are signed in now.
function showAccountMore() {
  if (!me) return; // the session ended while the page was read
  const picks = [["nl", "Nederlands"], ["en", "English"], ["", t("account.language.browser")]];
  const session = me.session;
  const box = view.querySelector(".mvd-account-more");
  box.innerHTML = `<section aria-labelledby="language-title"><h2 id="language-title">${esc(t("account.language"))}</h2>
      <p>${esc(t("account.language.hint"))}</p>
      <div class="mvd-choices mvd-choices--page" role="group" aria-labelledby="language-title">${picks.map(([code, label]) => `<button type="button" data-pick="${code}"${code ? ` lang="${code}"` : ""} aria-pressed="${(me.language || "") === code}">${esc(label)}</button>`).join("")}</div>
      <p id="language-status" role="status"></p></section>
    ${session ? `<section aria-labelledby="session-title"><h2 id="session-title">${esc(t("account.session"))}</h2>
      <p>${esc(t("account.session.since", { name: me.name, when: formatDateTime(session.started_at) }))}</p>
      <p class="ds-muted">${esc(t(session.strong ? "account.session.strong" : session.lapsed ? "account.session.lapsed" : "account.session.weak"))}</p></section>
      <section class="mvd-devices" aria-labelledby="devices-title"></section>` : ""}`;
  const devices = box.querySelector(".mvd-devices");
  if (devices) {
    // Remembering is access that lasts, so it takes a new sign-in, with the passkey.
    const remember = methods.remember && passkeysSupported() ? async () => {
      const yes = await confirmYou(true);
      if (yes) remembered.set(REMEMBER_KEY, "1");
      return yes;
    } : null;
    showDevices(devices, { t, json, signin: () => {}, remember });
  }
  for (const button of box.querySelectorAll("[data-pick]")) {
    button.addEventListener("click", async () => {
      const code = button.dataset.pick;
      await chooseLanguage(code || null);
      view.querySelector(`[data-pick="${code}"]`)?.focus(); // the page was drawn again
    });
  }
}

// After a change the page was drawn again: with its password section, or asking to sign in.
function sayMethods(key) {
  const line = view.querySelector(".mvd-password-methods [role=status]") || document.getElementById("passkeys-status");
  line.scrollIntoView({ block: "center" });
  line.textContent = t(key);
}

// Mail address, authenticator and password on the account page (ADR 0010). A password
// needs a second step (authenticator or confirmed mail address), so those come first.
// state: GET /api/core/account/sign-in (password_last: there is no working passkey, so the
// password stays until one is added).
function showPasswordMethods(box, state) {
  const mine = view;
  const say = (key) => { box.querySelector("[role=status]").textContent = key ? t(key) : ""; };
  const seconds = (state.totp ? 1 : 0) + (state.mail && state.email ? 1 : 0);
  // While a password is set, its last second step stays (the server refuses it too).
  const canRemoveSecond = !state.password || seconds > 1;
  const email = !state.mail
    ? `<p class="ds-muted">${esc(t("account.email.no_mail"))}</p>`
    : `${state.email ? `<p>${esc(t("account.email.on", { address: state.email }))}</p>` : `<p>${esc(t("account.email.off"))}</p>`}
       ${state.email_pending ? `<form data-act="email-confirm"><p>${esc(t("account.email.pending", { address: state.email_pending }))}</p>
       <label class="ds-field"><span class="ds-label">${esc(t("signin.code"))}</span>
       <input class="ds-input" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{6,8}" maxlength="8" required></label>
       <button class="ds-btn ds-btn--primary" type="submit">${esc(t("account.email.confirm"))}</button></form>` : ""}
       <form data-act="email"><label class="ds-field"><span class="ds-label">${esc(t(state.email ? "account.email.change" : "account.email.new"))}</span>
       <input class="ds-input" name="address" type="email" autocomplete="email" maxlength="254" required></label>
       <button class="ds-btn" type="submit">${esc(t("account.email.send"))}</button></form>
       ${state.email && canRemoveSecond ? `<button class="ds-btn" type="button" data-act="email-remove">${esc(t("account.email.remove"))}</button>` : ""}`;
  // A new authenticator can always be set up, also when it is the password's only second step:
  // the current one works until the first code of the new one is confirmed.
  const totp = state.totp
    ? `<p>${esc(t("account.totp.on"))}</p>${state.totp_setup ? `<p>${esc(t("account.totp.replace_pending"))}</p>` : ""}
       <button class="ds-btn${state.totp_setup ? " ds-btn--primary" : ""}" type="button" data-act="totp-begin">${esc(t(state.totp_setup ? "account.totp.replace_resume" : "account.totp.replace"))}</button>
       ${!canRemoveSecond ? "" : `<button class="ds-btn" type="button" data-act="totp-remove">${esc(t("account.totp.remove"))}</button>`}`
    : `<p>${esc(t("account.totp.off"))}</p><button class="ds-btn ds-btn--primary" type="button" data-act="totp-begin">${esc(t(state.totp_setup ? "account.totp.resume" : "account.totp.begin"))}</button>`;
  const password = seconds
    ? `<form data-act="password"><label class="ds-field"><span class="ds-label">${esc(t(state.password ? "account.password.change" : "account.password.new"))}</span>
       <input class="ds-input" name="password" type="password" autocomplete="new-password" minlength="10" maxlength="200" required>
       <span class="ds-hint">${esc(t("account.password.hint"))}</span></label>
       <button class="ds-btn ds-btn--primary" type="submit">${esc(t("account.password.save"))}</button></form>
       ${!state.password ? "" : !state.password_last
    ? `<button class="ds-btn" type="button" data-act="password-remove">${esc(t("account.password.remove"))}</button>`
    : `<button class="ds-btn" type="button" disabled aria-describedby="password-last">${esc(t("account.password.remove"))}</button>
       <p id="password-last" class="ds-hint">${esc(t("account.password.last_method"))}</p>`}`
    : `<p class="ds-muted">${esc(t("account.password.needs_second"))}</p>`;
  box.innerHTML = `<h2 id="password-methods-title">${esc(t("account.title"))}</h2>
    <p>${esc(t("account.intro"))}</p><p role="status"></p>
    <h3>${esc(t("account.email.title"))}</h3><div>${email}</div>
    <h3>${esc(t("account.totp.title"))}</h3><div class="mvd-totp">${totp}</div>
    <h3>${esc(t("account.password.title"))}</h3><div>${password}</div>`;
  const run = async (call, key, refused = "account.refused") => {
    try {
      await call();
      if (view !== mine) return; // another page is there already
      // The whole page again: a password change decides whether the last passkey may go.
      await showPasskeys();
      sayMethods(key);
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      say(error.status === 403 ? "passkeys.sign_in_again" : error.status === 409 ? refused : "error.step");
    }
  };
  const submit = (act, handler) => box.querySelector(`form[data-act=${act}]`)?.addEventListener("submit", (event) => {
    event.preventDefault();
    handler(new FormData(event.target));
  });
  box.querySelector("[data-act=totp-begin]")?.addEventListener("click", async () => {
    try {
      const setup = await json("/api/core/account/totp", { method: "POST" });
      showTotpSetup(box, setup, state.totp);
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      say(error.status === 403 ? "passkeys.sign_in_again" : "error.step");
    }
  });
  box.querySelector("[data-act=totp-remove]")?.addEventListener("click", () =>
    run(() => json("/api/core/account/totp", { method: "DELETE" }), "account.totp.removed"));
  box.querySelector("[data-act=password-remove]")?.addEventListener("click", () =>
    run(() => json("/api/core/account/password", { method: "DELETE" }), "account.password.removed"));
  box.querySelector("[data-act=email-remove]")?.addEventListener("click", () =>
    run(() => json("/api/core/account/email", { method: "DELETE" }), "account.email.removed"));
  submit("password", (data) =>
    run(() => json("/api/core/account/password", { method: "PUT", body: JSON.stringify({ password: data.get("password") }) }), "account.password.saved"));
  submit("email", (data) =>
    run(() => json("/api/core/account/email", { method: "PUT", body: JSON.stringify({ address: data.get("address").trim() }) }), "account.email.sent", "account.email.refused"));
  submit("email-confirm", (data) =>
    run(() => json("/api/core/account/email/confirm", { method: "POST", body: JSON.stringify({ code: data.get("code").trim() }) }), "account.email.confirmed", "account.email.wrong_code"));
}

// replacing: there is an authenticator now, which keeps working until this one is confirmed.
function showTotpSetup(box, setup, replacing) {
  const mine = view;
  const spaced = setup.secret.replace(/(.{4})/g, "$1 ").trim();
  box.querySelector(".mvd-totp").innerHTML = `${replacing ? `<p>${esc(t("account.totp.replace_pending"))}</p>` : ""}<ol>
      <li>${esc(t("account.totp.step_app"))}</li>
      <li>${esc(t("account.totp.step_key"))}<br><code class="mvd-secret">${esc(spaced)}</code><br>
        <a href="${esc(setup.uri)}">${esc(t("account.totp.open_app"))}</a></li>
      <li>${esc(t("account.totp.step_code"))}</li></ol>
    <form><label class="ds-field"><span class="ds-label">${esc(t("signin.code"))}</span>
    <input class="ds-input" name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]{6,8}" maxlength="8" required></label>
    <p class="mvd-totp-problem" role="alert"></p>
    <button class="ds-btn ds-btn--primary" type="submit">${esc(t("account.totp.confirm"))}</button></form>`;
  box.querySelector(".mvd-totp form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const code = new FormData(event.target).get("code").trim();
    try {
      await json("/api/core/account/totp/confirm", { method: "POST", body: JSON.stringify({ code }) });
      if (view !== mine) return;
      await showPasskeys();
      sayMethods(replacing ? "account.totp.replaced" : "account.totp.added");
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      // Next to the code: the status line at the top of the section can be out of view.
      box.querySelector(".mvd-totp-problem").textContent = t(error.status === 403 ? "passkeys.sign_in_again" : "account.totp.wrong_code");
    }
  });
}

async function renderNav(menu) {
  await Promise.all(menuIcons(menu).map(loadIcon));
  const model = menuModel(menu);
  // A fresh, empty nav element: the design system binds each nav element once, so a second
  // start() (sign in again, or a sign-in link in an open tab) needs a new one to bind.
  const old = document.querySelector(".ds-domains");
  old.replaceWith(old.cloneNode(false));
  boot({ domains: model, t, icon: (name) => icons.get(name) || "" });
}

// How much waits for you, on the Reception entry of the menu (waiting.js says what counts).
// A count that was still being read when a newer one came is dropped.
let counted = 0;
let countedAt = 0;
let steppedAt = 0; // when something was last done here, which can change the count
const COUNT_AGAIN_MS = 30_000;

function showCount(count) {
  counted += 1;
  countedAt = performance.now();
  for (const link of document.querySelectorAll('.ds-domains a[data-page="reception"]')) {
    link.querySelector(".mvd-count")?.remove();
    if (count) link.insertAdjacentHTML("beforeend", `<span class="mvd-count"><span aria-hidden="true">${count > 99 ? "99+" : count}</span><span class="ds-visually-hidden">${esc(t("nav.waiting", { count }))}</span></span>`);
  }
}

// The list on the Reception, while that page is open.
let waiting = null;
// The open conversation: { connected(), refresh(json) }, and the change it has shown.
let thread = null;
let threadMark = null;
let looks = 0; // how often there was a change to look at
function keepThread(shown, looksBefore) {
  [thread, threadMark] = [shown, null];
  // What changed while the page was being read may not be on it yet.
  if (looks !== looksBefore) live.again();
}

async function refreshThread(mark, timed) {
  if (!thread?.connected() || (mark === threadMark && !timed)) return;
  try {
    await thread.refresh(inBackground(json));
  } catch (error) {
    if (error.signin || !error.status) throw error;
    // Refused: this conversation is no longer yours to read, or gone. The page says so when it is used.
  }
  threadMark = mark;
}

const live = keepLive({
  json,
  changed: async (mark, timed) => {
    if (!me) return null; // before the sign-in there is nothing to keep up to date
    looks += 1;
    await refreshThread(mark, timed);
    if (waiting?.connected()) {
      const list = waiting;
      // Left while it was read: nothing was counted then, so that is done at the next look.
      return list.refresh(inBackground(json)).then((done) => (list.connected() ? done : false));
    }
    // On another page only the number is seen, so what others do is counted now and then.
    if (steppedAt < countedAt && performance.now() - countedAt < COUNT_AGAIN_MS) return false;
    return countWaiting(inBackground(json));
  },
  state: (name) => { if (waiting?.connected()) waiting.state(name); },
  released: keepRelease({ t, box: document.getElementById("new-release") }),
});

async function countWaiting(read = json) {
  counted += 1;
  const mine = counted;
  const from = performance.now(); // a step taken while it is read may not be in it
  const lists = await loadWaiting(read, await read("/api/core/me"));
  if (mine !== counted) return;
  showCount(waitingCount(lists));
  countedAt = from;
}

// Right away, unless the Reception has just read the same lists.
function countNow() {
  if (!waiting?.connected()) countWaiting().catch(() => null);
}

function showUnknown() {
  view.innerHTML = `<h1>${esc(t("page.unknown"))}</h1><p><a href="#/reception">${esc(t("page.unknown.back"))}</a></p>`;
}

// The address last drawn: another one starts at its top, the same one drawn again keeps its
// place.
let drawn = null;
const pageNow = () => (pageFromHash(location.hash) === "dashboard" ? "reception" : pageFromHash(location.hash));

// True when the page could be read and drawn.
async function route() {
  // Nobody is known here yet, but another tab may have signed somebody in: first learn who it is.
  if (!me) return begin();
  const another = drawn !== null && location.hash !== drawn;
  if (location.hash !== drawn) {
    window.scrollTo(0, 0);
    pageLeft();
    openView();
  }
  const mine = view;
  const address = location.hash;
  drawn = location.hash;
  // Pages that got another address keep their old one working (docs/design/product.md 2.6).
  // Replace, so Back does not return to the old address; the hashchange draws the page.
  const old = pageFromHash(location.hash);
  const moved = old === "agents" || old === "people"
    ? location.hash.replace(/^#\/?(agents|people)/, "#/who") // also one agent, connecting and removing
    : { system: "#/machines", security: "#/vault" }[old];
  if (moved) {
    moveTo(moved);
    return false;
  }
  const page = pageNow();
  // An answer of before the last sign-in says nothing about the session of now.
  const session = signIns;
  const looksBefore = looks;
  const signin = () => { if (session === signIns) expired(); };
  tools.leave();
  live.wake();
  let read = true;
  markCurrent(document.querySelector(".ds-domains"), page);
  try {
    if (page === "reception") {
      const list = await showReception({ main: view, t, i18n, json, icons, loadIcon, signin }, showCount);
      if (view === mine) waiting = list;
    }
    else if (page === "account" || page === "passkeys") await showPasskeys();
    else if (page === "approvals") await showApprovals({ main: view, t, i18n, json, signin });
    else if (page === "push") await showPush({ main: view, t, json });
    else if (page === "monitoring") await showMonitoring({ main: view, t, i18n, json, icons, loadIcon, confirmYou, saved, fresh: () => tools.fresh() });
    else if (page === "who") await showWho({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "roles") await showRoles({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "machines") await showMachines({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "domains") await showDomains({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "services") await showServices({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "home-devices") await showHomeDevices({ main: view, t, json, signin });
    else if (page === "visitors") await showVisitors({ main: view, t, i18n, json });
    else if (page === "oauth") await showOAuth({ main: view, t, i18n, json, icons, loadIcon });
    else if (page === "oidc") await showOidc({ main: view, t, json, passkey: passkeysSupported() ? signInWithPasskey : null });
    else if (page === "docs") await showWiki({ main: view, t, i18n, json, saved, signin });
    else if (page === "search") await showSearch({ main: view, t, json });
    else if (page === "conversations") {
      const shown = await showConversations({ main: view, t, i18n, json, icons, loadIcon, signin, mayLeave });
      if (view === mine) keepThread(shown, looksBefore);
    }
    else if (page === "tasks") await showTasks({ main: view, t, i18n, json, icons, loadIcon, signin });
    else if (page === "dropboxes") await showDropboxes({ main: view, t, json, signin });
    else if (page === "concierge") {
      const shown = await showConcierge({ main: view, t, i18n, json, icons, loadIcon, signin, stays: () => Boolean(me?.session?.remembered) });
      if (view === mine) keepThread(shown, looksBefore);
    }
    else if (page === "log") await showLog({ main: view, t, i18n, json, icons, loadIcon });
    else if (page === "settings") await showSettings({ main: view, t, json, signin });
    else if (page === "vault") await showSecurity({ main: view, t, i18n, json, icons, loadIcon, passkey: passkeysSupported() ? confirmWithPasskey : null });
    else showUnknown();
  } catch (error) {
    if (error.signin) {
      signin();
      return false;
    }
    if (view !== mine) return false; // the next page is there already
    read = false;
    console.error(error);
    view.innerHTML = notLoaded(t);
  }
  // Another page was asked for while this one was read: that one tells its own time and name.
  if (view !== mine || location.hash !== address) return read;
  if (read) tools.fresh();
  document.getElementById("route-status").textContent = view.querySelector("h1")?.textContent || "";
  titled();
  if (told) tellAbove(told);
  // The link that was followed is gone with its page: go on reading at the new one.
  else if (another && document.activeElement === document.body) main.focus({ preventScroll: true });
  told = "";
  return read;
}

// The panel shows your latest open thread with the Concierge (ADR 0004 decision 4). What you
// write is kept in that thread; without an AI the panel adds today's pointers as a local hint.
function bindConcierge() {
  const panel = document.getElementById("concierge");
  const openButton = document.querySelector(".mvd-concierge-open");
  const log = panel.querySelector(".mvd-concierge__log");
  const API = "/api/concierge/threads";
  let current = null;
  let loading = null;
  loadIcon("concierge-bell").then((svg) => { openButton.querySelector(".mvd-concierge-open__icon").innerHTML = svg; });
  const line = (m) => `<li class="${m.from_concierge ? "" : "mvd-mine"}"><span class="mvd-conv-text"${m.from_concierge ? " data-aloud" : ""}>${m.from_concierge ? conciergeText(m.text) : esc(m.text)}</span>${madeBy(t, m)}</li>`;
  const footer = () => `<li class="ds-muted"><a href="#/concierge${current ? `?thread=${esc(current)}` : ""}">${esc(t("concierge.panel.all"))}</a></li>`;
  // Loads when the panel opens and again before every message, so a message goes into the
  // thread that is open now.
  function load() {
    loading = fill();
    return loading;
  }
  let looking = null; // the look for an answer that counts now
  async function followAnswer(id, had, mine) {
    const now = await lookForAnswer(json, id, had, () => looking === mine && !panel.hidden && current === id);
    if (now !== null && looking === mine) await load();
  }
  async function fill() {
    try {
      const open = (await json(API)).threads.find((th) => !th.closed);
      current = open ? open.id : null;
      const { messages, answering } = open ? await json(`${API}/${encodeURIComponent(open.id)}`) : { messages: [], answering: false };
      stopReading();
      if (panel.hidden) return; // closed or signed out while it loaded
      const working = answering ? `<li class="ds-muted" role="status">${esc(t("concierge.page.ai.answering"))}</li>` : "";
      log.innerHTML = messages.map(line).join("") + working + footer();
      looking = answering ? {} : null;
      if (answering) followAnswer(open.id, messages.length, looking);
      bindReading({ t, json }, log);
    } catch (error) {
      log.innerHTML = `<li role="alert">${esc(t(error.signin ? "signin.failed" : "error.load"))}</li>`;
    }
  }
  // Next to the page on a wide screen, over the page on a narrower one, never on a phone
  // (there Concierge is a tab). Closed until asked for; a wide screen remembers it.
  const wide = matchMedia("(min-width:1101px)");
  const OPEN_KEY = "mvd.concierge.open";
  // Over the page the panel is all there is: what lies behind it takes no focus.
  const coverRest = (covered) => {
    for (const part of document.querySelectorAll(".ds-skip, .ds-top, .ds-domains, .mvd-page, .ds-foot")) part.inert = covered;
  };
  const setOpen = (open) => {
    panel.hidden = !open;
    coverRest(open && !wide.matches);
    panel.parentElement.classList.toggle("mvd-with-concierge", open);
    openButton.setAttribute("aria-expanded", String(open));
    if (!open) {
      stopReading();
      // Whoever signs in next in this tab never finds these answers, or their buttons.
      log.innerHTML = "";
      return unbindVoice(panel.querySelector("form"));
    }
    load();
    bindVoice({ t, json }, panel.querySelector("form"));
  };
  const choose = (open) => {
    setOpen(open);
    remembered.set(OPEN_KEY, open ? "1" : "0");
    (open ? panel.querySelector("textarea") : openButton).focus();
  };
  openButton.addEventListener("click", () => choose(panel.hidden));
  panel.querySelector(".mvd-concierge-close").addEventListener("click", () => choose(false));
  panel.addEventListener("keydown", (event) => { if (event.key === "Escape") choose(false); });
  // Over the page the open panel hides it, so following its link closes the panel first.
  log.addEventListener("click", (event) => {
    if (event.target.closest("a") && !wide.matches) setOpen(false);
  });
  // Another width, another place for the panel: next to the page, over it, or not at all.
  for (const width of [wide, matchMedia("(max-width:600px)")]) {
    width.addEventListener("change", () => {
      if (panel.hidden) return;
      if (wide.matches) coverRest(false);
      else setOpen(false);
    });
  }
  panel.querySelector("form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target;
    const field = form.elements.text;
    const text = field.value.trim();
    // One message at a time: a second tap on Send while the first is on its way does nothing.
    if (!text || form.dataset.busy) return;
    form.dataset.busy = "1";
    const button = form.querySelector("button[type=submit]");
    if (button) button.disabled = true;
    try {
      // Look again first: the open thread may have been closed or started elsewhere.
      if (loading) await loading;
      await load();
      const body = JSON.stringify({ text, language: i18n.locale });
      const sent = await json(current ? `${API}/${encodeURIComponent(current)}/messages` : API, { method: "POST", body });
      if (!current) current = sent.thread.id;
      field.value = "";
      await load();
      if (looking) return; // the AI in MVD works on it
      // The message waits in the thread; until someone answers, point to the right places.
      const answer = await json("/api/concierge/ask", { method: "POST", body: JSON.stringify({ text }) });
      const places = answer.places.map((p) => `<a href="#${esc(p.path)}">${esc(t(p.label))}</a>`).join(", ");
      const question = onlyAsked(sent, me?.session?.remembered) ? `<li class="ds-muted">${esc(t("concierge.page.sent_question"))}</li>` : "";
      log.lastElementChild.insertAdjacentHTML("beforebegin", `${question}<li class="ds-muted">${esc(t("concierge.panel.waiting"))} ${esc(t(answer.reply))} ${places}</li>`);
    } catch (error) {
      const key = error.signin ? "signin.failed" : error.status === 429 ? "concierge.page.error.too_many" : "error.load";
      log.insertAdjacentHTML("beforeend", `<li role="alert">${esc(t(key))}</li>`);
    } finally {
      delete form.dataset.busy;
      if (button) button.disabled = false;
    }
  });
  return {
    /** Whether this person may use the Concierge; false (or signed out) hides button and panel. */
    allow(may) {
      openButton.hidden = !may;
      if (!may) setOpen(false);
      else if (panel.hidden && wide.matches && remembered.get(OPEN_KEY) === "1") setOpen(true);
    },
    /** Draw the open panel again, in the language of now. */
    refresh() { if (!panel.hidden) load(); },
  };
}

async function start() {
  const [person, menu] = await Promise.all([json("/api/core/me"), json("/api/core/nav"), loadDisplayNames(json)]);
  me = person;
  signIns += 1;
  pageFor(person.id);
  // Without them (MVD was updated meanwhile) the page goes on in the language it has.
  await useLanguage(person.language).catch((error) => console.error(error));
  await renderNav(menu);
  setSignedIn(person, menu);
  i18n.apply(document);
  if (!putBack(person)) await route();
  countNow();
}

// A one-time sign-in link carries its secret in the fragment (never sent to a server).
async function redeemLink() {
  const secret = new URLSearchParams(location.hash.slice(1)).get("link");
  if (!secret || !methods.link) return true;
  history.replaceState(history.state, "", location.pathname + location.search);
  try {
    await json("/api/core/session/link", { method: "POST", keepOn401: true, body: JSON.stringify({ secret }) });
    // Replace, not assign: no hashchange, so the caller's start() draws the page once.
    history.replaceState(history.state, "", `${location.pathname}${location.search}#/account`);
    return true;
  } catch (error) {
    showSignin(error.status === 429 ? "throttled" : !error.status || error.status >= 500 ? "server" : "link");
    return false;
  }
}

document.querySelector(".ds-skip").addEventListener("click", (event) => {
  event.preventDefault(); // the part after # is the page here
  main.focus();
});
// The header and the footer are on the sign-in page too, so they get their texts first.
i18n.apply(document);
const concierge = bindConcierge();
const tools = bindPageTools({ box: document.getElementById("page-tools"), main, t, page: pageNow, redraw: route });
const mayLeave = bindLeaving({ t, unsaved: () => Boolean(me) && tools.unsaved(), goesOn: () => tools.goesOn() });
const account = bindAccountMenu({
  i18n,
  onLanguage: (code) => { if (code !== picked) chooseLanguage(code); },
  onSignOut: signOut,
});
bindLongLists(main, t);
// A button that waits for its answer is off, and a browser then takes the focus away from it. When
// it is on again and nothing else took the focus, the keyboard goes on where it was.
let pressed = null;
document.addEventListener("pointerdown", () => { pressed = null; }, { capture: true });
main.addEventListener("focusin", (event) => { pressed = event.target; });
new MutationObserver((changes) => {
  if (document.activeElement !== document.body) return;
  if (changes.some(({ target }) => target === pressed && !target.disabled)) pressed.focus({ preventScroll: true });
}).observe(main, { attributes: true, attributeFilter: ["disabled"], subtree: true });
// A page that could not load is read again, also after the start itself failed.
main.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-load-again]");
  if (!button || button.getAttribute("aria-disabled") === "true") return;
  button.setAttribute("aria-disabled", "true");
  await route();
  // The button went with the old page; when it failed again there is a new one.
  if (document.activeElement !== document.body) return;
  (view.querySelector("[data-load-again]") || main).focus({ preventScroll: true });
});
document.documentElement.dataset.started = "1"; // boot.js: from here the app reports by itself
const begin = () => start().catch((error) => {
  if (error.signin) return drawn === null ? showSignin() : closePage();
  // Never an empty page: say that it failed, and leave the reason in the console.
  console.error(error);
  view.innerHTML = notLoaded(t);
});
// A link opened in a tab where MVD is already open changes only the fragment, so the
// hashchange handler redeems it too before drawing the page.
window.addEventListener("hashchange", async () => {
  if (!new URLSearchParams(location.hash.slice(1)).has("link")) return route();
  if (await redeemLink()) await begin();
});
if (await redeemLink()) begin();
