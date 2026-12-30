// The Concierge page (ADR 0004 decision 4): your own threads with the Concierge, and for the
// one filling the Concierge role the queue of open threads (unread first) and the proposals
// waiting for a decision. Works without AI: a person filling the role answers from here.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { conciergeText, madeBy } from "/static/message_text.js";
import { esc } from "/static/ds/js/nav.js";
import { longList, showRow } from "/static/long_list.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { aiBlock, bindAi, loadAi, lookForAnswer } from "/static/concierge_ai.js";
import { bindCaseClose, casesSection, loadCases } from "/static/cases.js";
import { bindProposals, proposalRow } from "/static/proposals.js";
import { inPlace, keepRows, updateRows, whenInFront } from "/static/thread_rows.js";
import { bindReading, bindVoice } from "/static/voice.js";
import { CONCIERGE_DRAFT, draftOf, dropDraft, keepDraft } from "/static/page_person.js";

const API = "/api/concierge/threads";
const THREAD_ID = /^th_[0-9a-f]{16}$/;

function threadFromHash() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("thread") || "";
  return THREAD_ID.test(id) ? id : "";
}

// Whether the page still shows this view: the list ("") or one thread. A request that ends
// after the person went elsewhere must not draw over the page they went to.
function onView(id) {
  return /^#\/concierge(\?|$)/.test(location.hash) && threadFromHash() === id;
}

function errorText(ctx, error) {
  if (error?.status === 429) return ctx.t("concierge.page.error.too_many");
  if (error?.status === 404) return ctx.t("concierge.page.error.not_found");
  if (error?.detail?.code === "strong_sign_in") return ctx.t("approvals.strong");
  if (error?.status === 403) return ctx.t("concierge.page.error.forbidden");
  return ctx.t("concierge.page.error.generic");
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

function threadRow(ctx, thread, { showWho }) {
  const unread = thread.unread_by_concierge > 0;
  const state = thread.closed
    ? quietIcon(ctx, "circle-check", ctx.t("concierge.page.closed"))
    : unread
      ? quietIcon(ctx, "bell", ctx.t("concierge.page.unread", { count: thread.unread_by_concierge }))
      : quietIcon(ctx, "clock", ctx.t("concierge.page.read"));
  const who = showWho ? `<strong>${esc(thread.principal_name)}</strong> · ` : "";
  return `<li class="mvd-route">${state}<span class="mvd-route__body">${who}<a href="#/concierge?thread=${esc(thread.id)}">${esc(ctx.t("concierge.page.thread_from", { date: formatDay(thread.updated_at) }))}</a>
    <span class="ds-muted">${esc(ctx.t("concierge.page.messages", { count: thread.messages }))}</span></span></li>`;
}

function viewFromHash() {
  const query = new URLSearchParams(location.hash.split("?")[1] || "");
  const view = query.get("view") || "";
  return { view: ["conversations", "proposals"].includes(view) ? view : "",
    // A mail links to one case, which may be closed by now.
    closed: query.get("closed") === "1" || query.has("case"), one: query.get("case") };
}

// A read that the caller may not do gives null; anything else that fails is thrown.
async function maybe(json, url, pick) {
  try {
    return pick(await json(url));
  } catch (error) {
    if (error.signin || error.status !== 403) throw error;
    return null;
  }
}

// Who fills the Concierge role now, in one line, with a link to the roles.
function holderLine(ctx, holders) {
  if (holders === null) return "";
  const { t } = ctx;
  const text = holders.length
    ? t("concierge.page.held_by", { names: holders.map((h) => h.name).join(", ") })
    : t("concierge.page.held_by_nobody");
  return `<p class="mvd-concierge-holder">${esc(text)} <a href="#/roles">${esc(t("concierge.page.held_by_link"))}</a></p>`;
}

function tabsHtml(ctx, current, { unread, proposals, showProposals }) {
  const { t } = ctx;
  const count = (n) => (n ? ` <span class="ds-badge ds-badge--neutral">${esc(String(n))}</span>` : "");
  const tab = (view, key, n) =>
    `<a href="#/concierge${view ? `?view=${view}` : ""}"${current === view ? ' aria-current="page"' : ""}>${esc(t(key))}${count(n)}</a>`;
  return `<nav class="ds-tabs" aria-label="${esc(t("concierge.page.title"))}">${tab("", "concierge.page.tab.cases", 0)}${tab("conversations", "concierge.page.tab.conversations", unread)}${showProposals ? tab("proposals", "concierge.page.tab.proposals", proposals) : ""}</nav>`;
}

async function showList(ctx) {
  const { main, t, json } = ctx;
  const { view, closed, one } = viewFromHash();
  // Every block is optional: a caller sees the tabs and blocks its rights allow.
  const me = await json("/api/core/me");
  const [holders, mine, queue, proposals, cases, ai] = await Promise.all([
    maybe(json, "/api/concierge/holders", (r) => r.holders),
    maybe(json, API, (r) => r.threads),
    // The queue is the Concierge's own; nobody else asks for it.
    me.concierge ? maybe(json, `${API}?queue=true`, (r) => r.threads) : null,
    maybe(json, "/api/core/proposals", (r) => r.to_decide),
    view === "" ? loadCases(json, { closed }) : Promise.resolve(null),
    loadAi(json),
  ]);
  if (!onView("") || viewFromHash().view !== view) return false;
  const unread = (queue || []).filter((th) => th.unread_by_concierge > 0).length;
  const head = `<h1>${esc(t("concierge.page.title"))}</h1>${holderLine(ctx, holders)}
    ${tabsHtml(ctx, view, { unread, proposals: proposals?.length || 0, showProposals: proposals !== null })}
    <p id="concierge-status" role="status"></p>${view === "proposals" ? "" : aiBlock(ctx, ai, me.actions)}`;
  let body = "";
  if (view === "proposals") {
    body = proposals === null ? `<p>${esc(t("concierge.page.error.forbidden"))}</p>` : proposals.length
      ? `<ul class="mvd-proposals" aria-label="${esc(t("concierge.page.proposals"))}">${proposals.map((p) => proposalRow(ctx, p)).join("")}</ul>`
      : `<p class="ds-muted">${esc(t("concierge.page.proposals_none"))}</p>`;
  } else if (view === "conversations") {
    // The Concierge's queue (unread first) above the caller's own threads and a new one.
    const sorted = (queue || []).slice().sort((a, b) => (b.unread_by_concierge > 0) - (a.unread_by_concierge > 0));
    const queueBlock = queue === null ? "" : `<section aria-labelledby="concierge-queue"><h2 id="concierge-queue">${esc(t("concierge.page.queue"))}</h2>
      ${sorted.length ? longList(t, "queue", sorted.map((th) => threadRow(ctx, th, { showWho: true }))) : `<p class="ds-muted">${esc(t("concierge.page.queue_empty"))}</p>`}</section>`;
    body = `<p>${esc(t("concierge.page.intro"))}</p>${queueBlock}
      ${mine === null ? "" : `<section aria-labelledby="concierge-mine"><h2 id="concierge-mine">${esc(t("concierge.page.mine"))}</h2>
      ${mine.length ? longList(t, "mine", mine.map((th) => threadRow(ctx, th, { showWho: false }))) : `<p class="ds-muted">${esc(t("concierge.page.mine_empty"))}</p>`}
      <details class="mvd-concierge-new-wrap"${draftOf(DRAFT) ? " open" : ""}><summary class="ds-btn">${esc(t("concierge.page.new_button"))}</summary>
      <form class="mvd-concierge-new"><label class="ds-field"><span class="ds-label">${esc(t("concierge.page.new"))}</span>
      <textarea class="ds-textarea" name="text" rows="3" maxlength="16000" required></textarea></label>
      <button class="ds-btn ds-btn--primary" type="submit">${esc(t("concierge.send"))}</button></form></details></section>`}`;
  } else {
    const toggle = cases === null ? "" : `<p><a href="#/concierge${closed ? "" : "?closed=1"}">${esc(t(closed ? "concierge.page.cases_open_only" : "concierge.page.cases_with_closed"))}</a></p>`;
    body = cases === null ? `<p>${esc(t("concierge.page.cases_forbidden"))}</p>` : `${casesSection(ctx, cases, { closable: true, taskable: me.actions.includes("tasks.task.create"), id: "concierge-cases" })}${toggle}`;
  }
  main.innerHTML = head + body;
  if (one) {
    const row = document.getElementById(`case-${one}`);
    showRow(t, row);
    row?.focus();
  }
  keptDraft(main, ".mvd-concierge-new");
  bindVoice(ctx, main.querySelector(".mvd-concierge-new"));
  const status = (text) => { if (onView("")) main.querySelector("#concierge-status").textContent = text; };
  main.querySelector(".mvd-concierge-new")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = new FormData(event.target).get("text").trim();
    if (!text) return;
    try {
      await oneAtATime(event.target, async () => {
        const made = await json(API, { method: "POST", body: JSON.stringify({ text, language: ctx.i18n.locale }) });
        if (onlyAsked(made, ctx.stays())) askedIn = made.thread.id;
        location.hash = `#/concierge?thread=${made.thread.id}`;
      });
    } catch (error) {
      if (error.signin) return signInAgain(ctx, text);
      status(errorText(ctx, error));
    }
  });
  bindAi(ctx, main, {
    done: async (said) => { await showList(ctx); status(said); },
    signin: () => signInAgain(ctx),
    why: (error) => errorText(ctx, error),
  });
  bindCaseClose(ctx, main, { redraw: () => showList(ctx), status });
  bindProposals({ ...ctx, signin: () => signInAgain(ctx) }, main, async (said) => {
    await showList(ctx);
    status(said);
  }, (error) => status(errorText(ctx, error)));
}

const DRAFT = CONCIERGE_DRAFT;
let askedIn = ""; // the thread just started whose first message is no instruction

/** On a device that only stayed signed in, a message in your own thread is a question: the
 * Concierge does not act on it with your rights. sent: the answer to sending it. */
export function onlyAsked(sent, stays) {
  return Boolean(stays) && sent?.message?.instruction === false;
}

// A handler runs outside the page's load, so an expired session is handled here: what was
// typed is kept for this tab and put back in the form after signing in again.
function signInAgain(ctx, text = "") {
  if (text) keepDraft(DRAFT, text);
  ctx.signin();
}

// From another page: open the Concierge with a first sentence filled in. Nothing is sent until
// the person presses Send.
export function startMessage(text) {
  keepDraft(DRAFT, text);
  location.hash = "#/concierge?view=conversations";
}

function keptDraft(main, selector) {
  const text = draftOf(DRAFT);
  const field = main.querySelector(`${selector} textarea`);
  if (!text || !field) return;
  field.value = text;
  field.focus();
  field.setSelectionRange(text.length, text.length);
  field.dispatchEvent(new Event("input", { bubbles: true })); // it counts as typed, so it is kept again
  dropDraft(DRAFT);
}

// One action at a time: while a send or decision is on its way, its form or button is busy and
// another tap does nothing. On success the view is drawn again, so only a failure frees it.
async function oneAtATime(el, work) {
  if (el.dataset.busy) return;
  el.dataset.busy = "1";
  const buttons = el.matches("button") ? [el] : [...el.querySelectorAll("button")];
  for (const b of buttons) b.disabled = true;
  try {
    await work();
  } catch (error) {
    delete el.dataset.busy;
    for (const b of buttons) b.disabled = false;
    throw error;
  }
}

function messageRow(ctx, thread, m) {
    const who = m.from_concierge ? ctx.t("concierge.title") : m.author === thread.principal ? thread.principal_name : m.author;
  // A person's own instruction (written with a passkey): a quiet key icon with its name.
  const mark = m.instruction ? `${quietIcon(ctx, "key-round", ctx.t("concierge.page.instruction"))} ` : "";
  return `<li class="${m.from_concierge ? "" : "mvd-mine"}"><span class="ds-muted">${mark}${esc(who)} · ${esc(formatDay(m.created_at))}</span><br><span class="mvd-conv-text"${m.from_concierge ? " data-aloud" : ""}>${m.from_concierge ? conciergeText(m.text) : esc(m.text)}</span>${madeBy(ctx.t, m)}</li>`;
}

const rowsOf = (ctx, thread, messages) => messages.map((m, at) => ({ key: m.id ?? at, html: messageRow(ctx, thread, m) }));

function drawMessages(ctx, now, read = ctx.json) {
  updateRows(ctx.main.querySelector(".mvd-thread"), rowsOf(ctx, now.thread, now.messages), (node) => bindReading(ctx, node, read));
}

// Closed (or opened again) elsewhere. What somebody is writing stays to be copied, and cannot be
// sent. An empty form goes at once: nothing can be typed in it while the page is read again.
async function turned(ctx, now, read = ctx.json) {
  const form = ctx.main.querySelector(".mvd-concierge-reply");
  if (!form) return showThread(ctx, now.thread.id, read);
  drawMessages(ctx, now, read);
  if (!form.elements.text.value.trim()) {
    form.remove();
    return showThread(ctx, now.thread.id, read);
  }
  for (const button of form.querySelectorAll(".mvd-form-actions button")) button.disabled = true;
  ctx.main.querySelector("#concierge-status").textContent = ctx.t("concierge.page.closed_typed");
  return null;
}

// The thread on the page: { list, refresh(json) }.
let open = null;

// The AI works on it: once there is an answer, only the messages are drawn again, so what the
// person is typing or saying meanwhile stays. One look at a time per page view.
let waitingFor = null;
async function waitForAnswer(ctx, id, had) {
  const me = (waitingFor = {});
  const now = await lookForAnswer(ctx.json, id, had, () => waitingFor === me && onView(id));
  if (now === null || waitingFor !== me) return;
  if (now.thread.closed) return turned(ctx, now);
  drawMessages(ctx, now);
  const line = ctx.main.querySelector("[data-answering]");
  if (line) line.textContent = ctx.t(now.messages.length > had ? "concierge.page.ai.answered" : "concierge.page.waiting");
}

// read: another reader when the page draws itself again, so that does not count as the person.
async function showThread(ctx, id, read = ctx.json) {
  const { main, t, json } = ctx;
  const [{ thread, messages, answering }, me] = await Promise.all([read(`${API}/${encodeURIComponent(id)}`), read("/api/core/me")]);
  if (!onView(id)) return false;
  const waiting = answering
    ? `<p class="ds-callout ds-callout--info" role="status" data-answering>${esc(t("concierge.page.ai.answering"))}</p>`
    : !thread.closed && thread.unread_by_concierge > 0
    ? `<p class="ds-callout ds-callout--info" data-waits>${esc(t("concierge.page.waiting"))}</p>` : "";
  const form = thread.closed ? `<p class="ds-muted">${esc(t("concierge.page.closed"))}</p>` : `<form class="mvd-concierge-reply">
      <label class="ds-field"><span class="ds-label">${esc(t("concierge.page.reply"))}</span>
      <textarea class="ds-textarea" name="text" rows="3" maxlength="16000" required></textarea></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("concierge.send"))}</button>
      <button class="ds-btn mvd-concierge-close-thread" type="button">${esc(t("concierge.page.close"))}</button></div></form>`;
  main.innerHTML = `<p><a href="#/concierge?view=conversations">${esc(t("concierge.page.back"))}</a></p>
    <h1>${esc(t("concierge.page.thread_title", { name: thread.principal_name }))}</h1>
    <ol class="mvd-concierge__log mvd-thread" aria-label="${esc(t("concierge.page.messages_label"))}">${messages.map((m) => messageRow(ctx, thread, m)).join("")}</ol>
    ${waiting}<p id="concierge-status" role="status"></p>${form}`;
  keptDraft(main, ".mvd-concierge-reply");
  bindVoice(ctx, main.querySelector(".mvd-concierge-reply"));
  bindReading(ctx, main.querySelector(".mvd-thread"), read);
  const status = (text) => { if (onView(id)) main.querySelector("#concierge-status").textContent = text; };
  const list = main.querySelector(".mvd-thread");
  keepRows(list, rowsOf(ctx, thread, messages));
  let had = messages.length;
  // Reading it counts as seen, so it is read once this window is in front.
  let later = false; // it waits for this window
  const refresh = (quietly) => {
    if (later) return null;
    later = !document.hasFocus();
    return whenInFront(() => { later = false; return look(quietly); });
  };
  const look = async (quietly) => {
    if (!list.isConnected) return;
    const now = await quietly(`${API}/${encodeURIComponent(id)}`);
    if (!list.isConnected) return;
    if (now.thread.closed !== thread.closed) {
      await turned(ctx, now, quietly);
      return;
    }
    inPlace(main.querySelector(".mvd-concierge-reply"), () => {
      drawMessages(ctx, now, quietly);
      const others = [...new Set(now.messages.slice(had).filter((m) => m.from_concierge || m.author !== me.id)
        .map((m) => (m.from_concierge ? t("concierge.title") : thread.principal_name)))];
      had = now.messages.length;
      if (others.length) status(t("communication.came_in", { names: others.join(", ") }));
      if (!now.thread.unread_by_concierge) main.querySelector("[data-waits]")?.remove();
    });
  };
  open = { list, refresh };
  if (answering) waitForAnswer(ctx, id, messages.length);
  if (askedIn === id) status(t("concierge.page.sent_question"));
  askedIn = "";
  main.querySelector(".mvd-concierge-reply")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = new FormData(event.target).get("text").trim();
    if (!text) return;
    try {
      let sent;
      await oneAtATime(event.target, async () => {
        sent = await json(`${API}/${encodeURIComponent(id)}/messages`, { method: "POST", body: JSON.stringify({ text, language: ctx.i18n.locale }) });
      });
      await showThread(ctx, id);
      status(t(onlyAsked(sent, ctx.stays()) ? "concierge.page.sent_question" : "concierge.page.sent"));
    } catch (error) {
      if (error.signin) return signInAgain(ctx, text);
      status(errorText(ctx, error));
    }
  });
  main.querySelector(".mvd-concierge-close-thread")?.addEventListener("click", async (event) => {
    try {
      await oneAtATime(event.currentTarget, () => json(`${API}/${encodeURIComponent(id)}/close`, { method: "POST" }));
      await showThread(ctx, id);
    } catch (error) {
      if (error.signin) return signInAgain(ctx);
      status(errorText(ctx, error));
    }
  });
}

/** Resolves to what keeps an open thread up to date (app.js), or null for the lists. */
export async function showConcierge(ctx) {
  await Promise.all(["bell", "clock", "circle-check", "key-round"].map(ctx.loadIcon));
  const id = threadFromHash();
  if (!id) {
    await showList(ctx);
    return null;
  }
  await showThread(ctx, id);
  return { connected: () => Boolean(open?.list.isConnected), refresh: (quietly) => open.refresh(quietly) };
}
