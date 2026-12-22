// The Conversations page (ADR 0013 decision 8): your conversations with people and agents,
// unread first marked by a quiet icon, one conversation with its messages, a reply form,
// tasks given to you with Done, and adding a member. Message text is someone else's data:
// every interpolation goes through esc(), every text through ctx.t.
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { REQUEST_ICONS, bindRequests, loadRequest, requestCard, requestFromHash } from "/static/requests.js";

const API = "/api/communication";
const CONVERSATION_ID = /^cv_[0-9a-f]{16}$/;

function conversationFromHash() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("c") || "";
  return CONVERSATION_ID.test(id) ? id : "";
}

// The conversation page opens on the newest messages; ``before`` in the address pages back.
const PAGE = 200;
const NEWEST = Number.MAX_SAFE_INTEGER;
function beforeFromHash() {
  const value = Number(new URLSearchParams(location.hash.split("?")[1] || "").get("before"));
  return Number.isSafeInteger(value) && value > 0 ? value : 0;
}

// Whether the page still shows this view; a late answer must not draw over another page.
function onView(id) {
  return /^#\/conversations(\?|$)/.test(location.hash) && conversationFromHash() === id;
}

function errorText(ctx, error) {
  if (error?.status === 429) return ctx.t("communication.error.too_many");
  if (error?.status === 404) return ctx.t("communication.error.not_found");
  if (error?.status === 403) return ctx.t("communication.error.forbidden");
  if (error?.status === 202) return ctx.t("communication.error.waits");
  if (error?.status === 400 || error?.status === 409) return ctx.t("communication.error.refused");
  return ctx.t("communication.error.generic");
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

function conversationRow(ctx, c) {
  const state = c.direct > 0
    ? quietIcon(ctx, "flag", ctx.t("communication.for_you", { count: c.direct }))
    : c.unread > 0
      ? quietIcon(ctx, "bell", ctx.t("communication.unread", { count: c.unread }))
      : quietIcon(ctx, "circle-check", ctx.t("communication.all_read"));
  const lock = c.private ? ` · ${esc(ctx.t("communication.private"))}` : "";
  const names = c.members.map((m) => m.name).join(", ");
  return `<li class="mvd-route">${state}<span class="mvd-route__body"><a href="#/conversations?c=${esc(c.id)}">${esc(c.title)}</a>
    <span class="ds-muted">${esc(c.space)}${lock} · ${esc(names)}</span></span></li>`;
}

function taskLine(ctx, m, me) {
  if (m.kind !== "task") return "";
  const icon = m.status === "done" ? "circle-check" : m.status === "refused" ? "octagon-alert" : "clock";
  const label = ctx.t(`communication.task.${m.status}`);
  const mine = m.assignee === me && (m.status === "open" || m.status === "accepted");
  const done = mine ? ` <button class="ds-btn" type="button" data-done="${esc(m.id)}">${esc(ctx.t("communication.task.mark_done"))}</button>` : "";
  return `<br>${quietIcon(ctx, icon, label)} ${esc(ctx.t("communication.task.label", { status: label }))}${done}`;
}

function messageRow(ctx, m, me, names, request, focus) {
  const to = m.assignee ? ` → ${esc(names.get(m.assignee) || m.assignee)}` : "";
  return `<li class="${m.author === me ? "mvd-mine" : ""}"><span class="ds-muted">${esc(m.author_name)}${to} · ${esc(formatDateTime(m.created_at))}</span>
    ${request ? requestCard(ctx, request, { me, focus, level: 2 }) : `<br><span class="mvd-conv-text">${esc(m.text)}</span>${taskLine(ctx, m, me)}`}</li>`;
}

// One action at a time: while a request is on its way its form or button is busy.
async function oneAtATime(el, work) {
  if (el.dataset.busy) return;
  el.dataset.busy = "1";
  const buttons = el.matches("button") ? [el] : [...el.querySelectorAll("button")];
  for (const b of buttons) b.disabled = true;
  try {
    await work();
  } finally {
    delete el.dataset.busy;
    for (const b of buttons) b.disabled = false;
  }
}

async function showList(ctx) {
  const { main, t, json } = ctx;
  const { conversations } = await json(`${API}/conversations`);
  if (!onView("")) return;
  main.innerHTML = `<h1>${esc(t("communication.title"))}</h1><p>${esc(t("communication.intro"))}</p>
    <p id="conv-status" role="status"></p>
    ${conversations.length ? `<ul class="mvd-routes">${conversations.map((c) => conversationRow(ctx, c)).join("")}</ul>` : `<p class="ds-muted">${esc(t("communication.empty"))}</p>`}
    <section aria-labelledby="conv-new"><h2 id="conv-new">${esc(t("communication.new"))}</h2>
    <form class="mvd-route-form mvd-conv-new">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.new.title"))}</span>
      <input class="ds-input" name="title" maxlength="200" required></label>
      <label class="ds-field"><span class="ds-label">${esc(t("communication.new.members"))}</span>
      <input class="ds-input" name="members" maxlength="2000" aria-describedby="conv-members-hint">
      <span class="ds-muted" id="conv-members-hint">${esc(t("communication.new.members_hint"))}</span></label>
      <label class="ds-check"><input type="checkbox" name="private"> ${esc(t("communication.new.private"))}</label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("communication.new.start"))}</button></div>
    </form></section>`;
  const status = (text) => { if (onView("")) main.querySelector("#conv-status").textContent = text; };
  main.querySelector(".mvd-conv-new").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const members = String(form.get("members") || "").split(/[\s,]+/).filter(Boolean);
    const body = { title: String(form.get("title") || "").trim(), members, private: form.get("private") === "on" };
    try {
      await oneAtATime(event.target, async () => {
        const made = await json(`${API}/conversations`, { method: "POST", body: JSON.stringify(body) });
        location.hash = `#/conversations?c=${made.conversation.id}`;
      });
    } catch (error) {
      if (error.signin) return ctx.signin();
      status(errorText(ctx, error));
    }
  });
}

async function showConversation(ctx, id) {
  const { main, t, json } = ctx;
  const before = beforeFromHash();
  const [me, read] = await Promise.all([json("/api/core/me"), json(`${API}/conversations/${encodeURIComponent(id)}?limit=${PAGE}&before=${before || NEWEST}`)]);
  if (!onView(id)) return;
  const { conversation, messages } = read;
  const requests = new Map(read.requests.map((r) => [r.message, r]));
  // A link from a ping names one request; an older one that is not on this page goes on top.
  const focus = requestFromHash();
  let apart = "";
  if (focus && !read.requests.some((r) => r.id === focus)) {
    const found = await loadRequest(json, focus).catch((error) => { if (error.signin) throw error; return null; });
    if (!onView(id)) return;
    if (found?.conversation === id) apart = requestCard(ctx, found, { me: me.id, focus, level: 2 });
  }
  const here = `#/conversations?c=${encodeURIComponent(id)}`;
  const earlier = messages.length === PAGE ? `<p><a href="${here}&amp;before=${messages[0].seq}">${esc(t("communication.earlier"))}</a></p>` : "";
  const newest = before ? `<p><a href="${here}">${esc(t("communication.newest"))}</a></p>` : "";
  const names = new Map(conversation.members.map((m) => [m.id, m.name]));
  const addForm = conversation.private ? "" : `<form class="mvd-route-form mvd-conv-member">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.member.add"))}</span>
      <input class="ds-input" name="member" maxlength="60" required></label>
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("communication.member.add_button"))}</button></div></form>`;
  main.innerHTML = `<p><a href="#/conversations">${esc(t("communication.back"))}</a></p>
    <h1>${esc(conversation.title)}</h1>
    <p class="ds-muted">${esc(t("communication.members", { names: conversation.members.map((m) => m.name).join(", ") }))}</p>
    ${apart}${earlier}${messages.length ? `<ol class="mvd-concierge__log mvd-thread" aria-label="${esc(t("communication.messages"))}">${messages.map((m) => messageRow(ctx, m, me.id, names, requests.get(m.id), focus)).join("")}</ol>` : `<p class="ds-muted">${esc(t("communication.no_messages"))}</p>`}${newest}
    <p id="conv-status" role="status"></p>
    <form class="mvd-conv-reply">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.reply"))}</span>
      <textarea class="ds-textarea" name="text" rows="3" maxlength="16000" required aria-describedby="conv-reply-hint"></textarea>
      <span class="ds-muted" id="conv-reply-hint">${esc(t("communication.reply_hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("communication.send"))}</button></div>
    </form>${addForm}`;
  const status = (text) => { if (onView(id)) main.querySelector("#conv-status").textContent = text; };
  bindRequests(ctx, main, async (said) => { await showConversation(ctx, id); status(said); });
  if (focus) main.querySelector(`[data-request="${focus}"]`)?.scrollIntoView({ block: "center" });
  // Opening a conversation on its newest messages marks what it showed as read.
  if (messages.length && !before) {
    json(`${API}/conversations/${encodeURIComponent(id)}/read`, { method: "POST", body: JSON.stringify({ up_to: messages[messages.length - 1].seq }) }).catch(() => {});
  }
  const act = async (el, work, done) => {
    try {
      await oneAtATime(el, work);
      // After an action, show the newest messages, where a reply lands.
      if (before) location.hash = here;
      else await showConversation(ctx, id);
      status(done);
    } catch (error) {
      if (error.signin) return ctx.signin();
      status(errorText(ctx, error));
    }
  };
  main.querySelector(".mvd-conv-reply").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = String(new FormData(event.target).get("text") || "").trim();
    if (!text) return;
    act(event.target, () => json(`${API}/conversations/${encodeURIComponent(id)}/messages`, { method: "POST", body: JSON.stringify({ text }) }), t("communication.sent"));
  });
  main.querySelector(".mvd-conv-member")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const member = String(new FormData(event.target).get("member") || "").trim();
    if (!member) return;
    act(event.target, () => json(`${API}/conversations/${encodeURIComponent(id)}/members`, { method: "POST", body: JSON.stringify({ member }) }), t("communication.member.added"));
  });
  for (const button of main.querySelectorAll("[data-done]")) {
    button.addEventListener("click", () => act(button, () => json(`${API}/messages/${encodeURIComponent(button.dataset.done)}/status`, { method: "POST", body: JSON.stringify({ status: "done" }) }), t("communication.task.marked_done")));
  }
}

export async function showConversations(ctx) {
  await Promise.all(["bell", "flag", ...REQUEST_ICONS].map(ctx.loadIcon));
  const id = conversationFromHash();
  if (id) return showConversation(ctx, id);
  return showList(ctx);
}
