// The Conversations page (ADR 0013 decision 8): your conversations with people and agents,
// what needs you first, then unread, then the rest; one conversation with its messages (runs
// between agents folded), a reply form, tasks given to you with Done, and adding a member. Message text is someone else's data:
// every interpolation goes through esc(), every text through ctx.t.
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { longList } from "/static/long_list.js";
import { figurePage } from "/static/brand.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { firstWaiting, foldRuns, groupConversations } from "/static/conversations_view.js";
import { bindFiles, bindPicker, fileErrorText, fileList, filePicker, loadLimits } from "/static/files.js";
import { REQUEST_ICONS, bindRequests, loadRequest, requestCard, requestFromHash } from "/static/requests.js";
import { bindVoice } from "/static/voice.js";
import { inPlace, keepRows, updateRows, whenHere } from "/static/thread_rows.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";
import { typeAgain } from "/static/leave.js";
import { refusalReason } from "/static/refusals.js";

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
  const aboutFile = fileErrorText(ctx, error);
  if (aboutFile) return aboutFile;
  if (error?.status === 429) return ctx.t("communication.error.too_many");
  if (error?.status === 404) return ctx.t("communication.error.not_found");
  if (error?.detail?.code === "other_readers") return ctx.t("communication.of_group.changed");
  if (error?.detail?.code === "needs_right") return ctx.t("communication.error.needs_right");
  if (error?.detail?.code === "stopped") return ctx.t("communication.error.stopped");
  if (error?.detail?.code === "strong_sign_in") return ctx.t("error.strong_sign_in");
  if (error?.status === 403) return ctx.t("communication.error.forbidden");
  if (error?.status === 202) return ctx.t("communication.error.waits");
  if (error?.status === 400 || error?.status === 409) return ctx.t("communication.error.refused");
  return ctx.t("communication.error.generic");
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

// Who is in a conversation; one that is there because it oversees the space says so.
const memberNames = (ctx, members) =>
  members.map((m) => (m.by_group ? ctx.t("communication.member.by_group", { name: m.name })
    : m.oversees ? ctx.t("communication.member.oversees", { name: m.name }) : m.name)).join(", ");

// For who may give rights: make a conversation one of its group, after seeing who then reads it.
function groupPart(ctx, conversation, group) {
  const { t } = ctx;
  if (!group.may_mark) return "";
  const on = conversation.group;
  const who = group.readers.length
    ? t("communication.of_group.readers", { names: group.readers.join(", ") })
    : t("communication.of_group.nobody", { group: conversation.space });
  return `<details class="mvd-mon-more"><summary>${esc(t("communication.of_group.title"))}</summary>
    <p>${esc(t(on ? "communication.of_group.is" : "communication.of_group.text", { group: conversation.space }))}</p>
    <p data-readers>${esc(who)}</p>
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-group="${!on}">${esc(t(on ? "communication.of_group.off" : "communication.of_group.on"))}</button></div></details>`;
}

// Whom I do not want to hear, and for who may pause an account, whom nobody hears.
function quietPart(ctx, members, me, quiet) {
  const { t } = ctx;
  const others = members.filter((m) => m.id !== me);
  if (!others.length) return "";
  const has = (list, m) => list.some((x) => x.id === m.id);
  const button = (m, what, on) => {
    const key = `communication.${what === "muted" ? "mute" : "stop"}.${on ? "do" : "undo"}`;
    return `<button class="ds-btn" type="button" data-quiet="${what}" data-who="${esc(m.id)}" data-on="${on}" data-name="${esc(m.name)}" aria-label="${esc(t(`${key}_named`, { name: m.name }))}">${esc(t(key))}</button>`;
  };
  const rows = others.map((m) => `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(m.name)}</strong></span>
    <span class="mvd-route__actions">${button(m, "muted", !has(quiet.muted, m))}${quiet.may_stop ? button(m, "stopped", !has(quiet.stopped, m)) : ""}</span></li>`);
  return `<details class="mvd-mon-more"><summary>${esc(t("communication.mute.title"))}</summary>
    <p class="ds-muted">${esc(t("communication.mute.hint"))}${quiet.may_stop ? ` ${esc(t("communication.stop.hint"))}` : ""}</p><ul class="mvd-role__list">${rows.join("")}</ul></details>`;
}

function conversationRow(ctx, c) {
  const state = c.waiting > 0
    ? quietIcon(ctx, "flag", ctx.t("communication.for_you", { count: c.waiting }))
    : c.unread > 0
      ? quietIcon(ctx, "bell", ctx.t("communication.unread", { count: c.unread }))
      : quietIcon(ctx, "circle-check", ctx.t("communication.all_read"));
  const lock = c.private ? ` · ${esc(ctx.t("communication.private"))}`
    : c.group ? ` · ${esc(ctx.t("communication.of_group"))}` : "";
  const names = memberNames(ctx, c.members);
  return `<li class="mvd-route">${state}<span class="mvd-route__body"><a href="#/conversations?c=${esc(c.id)}">${esc(c.title)}</a>
    <span class="ds-muted">${c.space === "general" ? "" : `${esc(c.space)} · `}${esc(names)}${lock}</span></span></li>`;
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
  return `<li id="${esc(m.id)}" class="${m.author === me ? "mvd-mine" : ""}"><span class="ds-muted">${esc(m.author_name)}${to} · ${esc(formatDateTime(m.created_at))}</span>
    ${request ? requestCard(ctx, request, { me, focus, level: 2 }) : `<br><span class="mvd-conv-text">${esc(m.text)}</span>${taskLine(ctx, m, me)}`}${fileList(ctx, m.files)}</li>`;
}

// A run of messages between agents: one line with who and how many, open on a tap.
function runRow(ctx, messages, me, names) {
  const who = [...new Set(messages.map((m) => m.author_name))].join(", ");
  const line = ctx.t("communication.between_agents", { count: messages.length, names: who });
  const at = formatDateTime(messages[messages.length - 1].created_at);
  return `<li class="mvd-run"><details class="ds-collapsible" data-run="${esc(messages[0].id)}"><summary><span>${esc(line)} <span class="ds-muted">· ${esc(at)}</span></span></summary>
    <ol class="mvd-concierge__log" aria-label="${esc(line)}">${messages.map((m) => messageRow(ctx, m, me, names)).join("")}</ol></details></li>`;
}

// What waits on me; without an answer the page still shows, on the conversations' own counts.
const attentionItems = (json) =>
  json(`${API}/attention`).then((a) => a.items, (error) => { if (error.signin) throw error; return []; });

function listGroups(ctx, groups) {
  return groups.map(({ key, conversations }) => `<section aria-labelledby="conv-${key}"><h2 id="conv-${key}">${esc(ctx.t(`communication.group.${key}`))}</h2>
    ${longList(ctx.t, key, conversations.map((c) => conversationRow(ctx, c)))}</section>`).join("");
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
  const [{ conversations }, items, { groups }] = await Promise.all([json(`${API}/conversations`), attentionItems(json), json(`${API}/groups`)]);
  if (!onView("")) return;
  // Starting a conversation is a button on top; the rule about what a message is stays one tap away.
  main.innerHTML = `<h1>${esc(t("communication.title"))}</h1><p>${esc(t("communication.intro"))}</p>
    <p id="conv-status" role="status"></p>
    ${addPanel({ id: "conv-new", label: t("communication.new"), open: !conversations.length, body: `<form class="mvd-route-form ds-card mvd-conv-new">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.new.title"))}</span>
      <input class="ds-input" name="title" maxlength="200" required><span class="ds-hint">${esc(t("communication.new.title_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("communication.new.members"))}</span>
      <input class="ds-input" name="members" maxlength="2000" autocapitalize="none" autocomplete="off" spellcheck="false" aria-describedby="conv-members-hint">
      <span class="ds-hint" id="conv-members-hint">${esc(t("communication.new.members_hint"))}</span></label>
      <label class="ds-check"><input type="checkbox" name="private"> ${esc(t("communication.new.private"))}</label>
      ${groups.length ? `<label class="ds-field"><span class="ds-label">${esc(t("communication.new.group"))}</span>
      <select class="ds-select" name="group" aria-describedby="conv-group-hint"><option value="">${esc(t("communication.new.group_none"))}</option>${groups.map((g) => `<option>${esc(g)}</option>`).join("")}</select>
      <span class="ds-hint" id="conv-group-hint">${esc(t("communication.new.group_hint"))}</span></label>` : ""}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("communication.new.start"))}</button></div>
    </form>` })}
    ${conversations.length ? listGroups(ctx, groupConversations(conversations, items)) : figurePage(`<p class="ds-muted">${esc(t("communication.empty"))}</p>`)}
    <details class="mvd-mon-more"><summary>${esc(t("communication.rule_title"))}</summary><p>${esc(t("communication.rule_text"))}</p></details>`;
  bindAddPanels(main);
  const status = (text) => { if (onView("")) main.querySelector("#conv-status").textContent = text; };
  main.querySelector(".mvd-conv-new").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const members = String(form.get("members") || "").split(/[\s,]+/).filter(Boolean);
    const body = { title: String(form.get("title") || "").trim(), members, private: form.get("private") === "on" };
    const inGroup = String(form.get("group") || "");
    if (inGroup) Object.assign(body, { space: inGroup, group: true });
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

// What is picked for the answer of the conversation on the page, by its form.
const pickers = new WeakMap();

// The conversation on the page: { list, refresh(json) }.
let open = null;

// What somebody misses here becomes a task for them: said to everyone, set by who may.
function missedPart(ctx, missed) {
  const { t } = ctx;
  const now = missed.hours ? t("communication.missed.is", { count: missed.hours }) : "";
  if (!missed.may) return now ? `<p class="ds-muted">${esc(now)}</p>` : "";
  const option = (value, text) => `<option value="${value}"${value === (missed.hours || 0) ? " selected" : ""}>${esc(text)}</option>`;
  return `<details class="mvd-mon-more"><summary>${esc(t("communication.missed.title"))}</summary>
    <form class="mvd-route-form" data-missed><p>${esc(now || t("communication.missed.text"))}</p>
    <label class="ds-field"><span class="ds-label">${esc(t("communication.missed.title"))}</span><select class="ds-select" name="hours">${option(0, t("communication.missed.off"))}${missed.choices.map((h) => option(h, t("communication.missed.hours", { count: h }))).join("")}</select></label>
    <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("access.save"))}</button></div></form></details>`;
}

async function showConversation(ctx, id, again = false) {
  const { main, t, json } = ctx;
  const before = beforeFromHash();
  const reading = json(`${API}/conversations/${encodeURIComponent(id)}?limit=${PAGE}&before=${before || NEWEST}`);
  const [me, read, items, limits, quiet, group, missed] = await Promise.all([
    json("/api/core/me"),
    reading,
    attentionItems(json),
    loadLimits(ctx),
    json(`${API}/muted`),
    // After it: reading puts who takes part by a right in the conversation, once.
    reading.then(() => json(`${API}/conversations/${encodeURIComponent(id)}/group`)),
    reading.then(() => json(`${API}/conversations/${encodeURIComponent(id)}/missed`)),
  ]);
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
  const earlierThan = (seq) => `<p data-earlier><a href="${here}&amp;before=${seq}">${esc(t("communication.earlier"))}</a></p>`;
  const earlier = messages.length === PAGE ? earlierThan(messages[0].seq) : "";
  const newest = before ? `<p><a href="${here}">${esc(t("communication.newest"))}</a></p>` : "";
  const names = new Map(conversation.members.map((m) => [m.id, m.name]));
  // A redraw after an action keeps the runs open that were open.
  const opened = new Set(again ? [...main.querySelectorAll("[data-run][open]")].map((el) => el.dataset.run) : []);
  const rowsOf = (all, talk, members) => foldRuns(all, talk, me.id, [...requests.keys()]).map(({ folded, messages: part }) => ({
    key: folded ? `run ${part[0].id}` : part[0].id,
    html: folded ? runRow(ctx, part, me.id, members) : messageRow(ctx, part[0], me.id, members, requests.get(part[0].id), focus),
  }));
  const rows = rowsOf(messages, conversation, names);
  // Who is in it through a right invites nobody, and is out when that right ends.
  const mine = conversation.members.find((m) => m.id === me.id);
  const byRight = Boolean(mine?.oversees || mine?.by_group);
  const addForm = conversation.private || byRight ? "" : `<form class="mvd-route-form ds-card mvd-conv-member">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.member.name"))}</span>
      <input class="ds-input" name="member" maxlength="60" required autocapitalize="none" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(t("communication.member.hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("communication.member.add_button"))}</button></div></form>`;
  // It also keeps an answer that was being written, with its files.
  const writing = again ? main.querySelector(".mvd-conv-reply") : null;
  const typedSoFar = writing?.elements.text.value || "";
  const pickedSoFar = pickers.get(writing) || null;
  main.innerHTML = `<p><a href="#/conversations">${esc(t("communication.back"))}</a></p>
    <h1>${esc(conversation.title)}</h1>
    <p class="ds-muted">${esc(t("communication.members", { names: memberNames(ctx, conversation.members) }))}</p>
    ${apart}${earlier}${messages.length ? "" : `<p class="ds-muted" data-no-messages>${esc(t("communication.no_messages"))}</p>`}
    <ol class="mvd-concierge__log mvd-thread" aria-label="${esc(t("communication.messages"))}"${messages.length ? "" : " hidden"}>${rows.map((row) => row.html).join("")}</ol>${newest}
    <p id="conv-status" role="status"></p>
    <form class="mvd-conv-reply">
      <label class="ds-field"><span class="ds-label">${esc(t("communication.reply"))}</span>
      <textarea class="ds-textarea" name="text" rows="3" maxlength="16000" aria-describedby="conv-reply-hint"></textarea>
      <span class="ds-hint" id="conv-reply-hint">${esc(t("communication.reply_hint"))}</span></label>
      ${filePicker(ctx, limits)}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("communication.send"))}</button></div>
    </form>${addForm ? addPanel({ id: "conv-member", label: t("communication.member.add"), quiet: true, body: addForm }) : ""}${quietPart(ctx, conversation.members, me.id, quiet)}
    ${groupPart(ctx, conversation, group)}${missedPart(ctx, missed)}
    ${byRight ? "" : `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-leave>${esc(t("communication.leave"))}</button></div>
    <p class="ds-muted">${esc(t(conversation.private ? "communication.leave.hint_private" : "communication.leave.hint"))}</p>`}`;
  bindAddPanels(main);
  for (const run of main.querySelectorAll("[data-run]")) run.open = opened.has(run.dataset.run);
  // Open on what waits on me, so it is in view without scrolling.
  const unread = items.find((i) => i.kind === "mention" && i.conversation === id)?.count || 0;
  const waiting = again || before ? "" : firstWaiting(messages, conversation, me.id, unread);
  if (waiting) document.getElementById(waiting)?.scrollIntoView({ block: "center" });
  const status = (text) => { if (onView(id)) main.querySelector("#conv-status").textContent = text; };
  const answered = async (said) => { await showConversation(ctx, id, true); status(said); };
  bindRequests(ctx, main, answered);
  if (focus) main.querySelector(`[data-request="${focus}"]`)?.scrollIntoView({ block: "center" });
  // Opening a conversation on its newest messages marks what it showed as read.
  const markRead = (all) => json(`${API}/conversations/${encodeURIComponent(id)}/read`, { method: "POST", body: JSON.stringify({ up_to: all[all.length - 1].seq }), aside: true }).catch(() => {});
  if (messages.length && !before) markRead(messages);
  const act = async (el, work, done) => {
    try {
      await oneAtATime(el, work);
      // After an action, show the newest messages, where a reply lands.
      if (before) location.hash = here;
      else await showConversation(ctx, id, true);
      status(done);
    } catch (error) {
      if (error.signin) return ctx.signin();
      status(errorText(ctx, error));
    }
  };
  bindFiles(ctx, main, status);
  const reply = main.querySelector(".mvd-conv-reply");
  const picker = bindPicker(ctx, reply, limits, reply.elements.text, pickedSoFar);
  pickers.set(reply, picker.kept);
  typeAgain(reply.elements.text, typedSoFar);
  // A redraw after an action drops a turn that still runs; what was typed stays.
  bindVoice(ctx, reply);
  reply.addEventListener("submit", (event) => {
    event.preventDefault();
    const typed = reply.elements.text.value.trim();
    act(reply, async () => {
      const files = await picker.ids();
      if (!typed && !files.length) throw Object.assign(new Error("empty"), { status: 400 });
      // A message always has words, also for who reads it in a push or a list.
      await json(`${API}/conversations/${encodeURIComponent(id)}/messages`, { method: "POST", body: JSON.stringify({ text: typed || t("files.only_text"), files }) });
      reply.elements.text.value = "";
      picker.clear();
    }, t("communication.sent"));
  });
  main.querySelector(".mvd-conv-member")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const member = String(new FormData(event.target).get("member") || "").trim();
    if (!member) return;
    act(event.target, () => json(`${API}/conversations/${encodeURIComponent(id)}/members`, { method: "POST", body: JSON.stringify({ member }) }), t("communication.member.added"));
  });
  const groupButton = main.querySelector("[data-group]");
  groupButton?.addEventListener("click", () => {
    const on = groupButton.dataset.group === "true";
    act(groupButton, () => json(`${API}/conversations/${encodeURIComponent(id)}/group`, { method: "PUT", body: JSON.stringify({ on, readers: on ? group.readers : [] }) }), t(on ? "communication.of_group.on_done" : "communication.of_group.off_done"));
  });
  const leave = main.querySelector("[data-leave]");
  leave?.addEventListener("click", async () => {
    // Coming back takes an invitation, so it asks once more.
    if (!leave.dataset.sure) {
      leave.dataset.sure = "1";
      leave.textContent = t("communication.leave.sure");
      return;
    }
    // An answer that is not sent yet cannot be sent any more afterwards.
    if (!await ctx.mayLeave()) return;
    try {
      await oneAtATime(leave, () => json(`${API}/conversations/${encodeURIComponent(id)}/members/me`, { method: "DELETE" }));
      location.hash = "#/conversations";
    } catch (error) {
      if (error.signin) return ctx.signin();
      // There is nothing to correct here: the server says what to do first.
      const why = error.status === 400 && typeof error.detail === "string";
      status(why ? refusalReason(ctx, error.detail) : errorText(ctx, error));
    }
  });
  for (const button of main.querySelectorAll("[data-quiet]")) {
    const { quiet: what, who, on, name } = button.dataset;
    const said = `communication.${what === "muted" ? "mute" : "stop"}.${on === "true" ? "done" : "undone"}`;
    button.addEventListener("click", () => act(button, () => json(`${API}/${what}/${encodeURIComponent(who)}`, { method: "PUT", body: JSON.stringify({ on: on === "true" }) }), t(said, { name })));
  }
  const late = main.querySelector("form[data-missed]");
  late?.addEventListener("submit", (event) => {
    event.preventDefault();
    act(late, () => json(`${API}/conversations/${encodeURIComponent(id)}/missed`, { method: "PUT", body: JSON.stringify({ hours: Number(late.elements.hours.value) || null }) }), t("communication.missed.saved"));
  });
  const bindDone = (root) => {
    for (const button of root.querySelectorAll("[data-done]")) {
      button.addEventListener("click", () => act(button, () => json(`${API}/messages/${encodeURIComponent(button.dataset.done)}/status`, { method: "POST", body: JSON.stringify({ status: "done" }) }), t("communication.task.marked_done")));
    }
  };
  bindDone(main);

  const list = main.querySelector(".mvd-thread");
  keepRows(list, rows);
  let shown = messages;
  let unseen = false; // something came in, and nobody was here since
  // What came in since: only the rows that changed are drawn, so an answer being written stays.
  const refresh = async (quietly) => {
    if (before) return; // an older page does not change
    const now = await quietly(`${API}/conversations/${encodeURIComponent(id)}?limit=${PAGE}&before=${NEWEST}`);
    if (!list.isConnected) return;
    const last = shown.length ? shown[shown.length - 1].seq : 0;
    const fresh = now.messages.filter((m) => m.seq > last);
    // More than one page at once: what lies between is on the earlier pages.
    const missed = fresh.length === PAGE;
    const newer = new Map(now.messages.map((m) => [m.id, m]));
    shown = missed ? now.messages : [...shown.map((m) => newer.get(m.id) || m), ...fresh];
    for (const r of now.requests) requests.set(r.message, r);
    const members = new Map(now.conversation.members.map((m) => [m.id, m.name]));
    inPlace(reply, () => {
      updateRows(list, rowsOf(shown, now.conversation, members), (node) => {
        bindRequests(ctx, node, answered);
        bindFiles(ctx, node, status);
        bindDone(node);
      });
      if (!fresh.length) return;
      if (missed) {
        main.querySelector("[data-earlier]")?.remove();
        list.insertAdjacentHTML("beforebegin", earlierThan(shown[0].seq));
      }
      list.hidden = false;
      main.querySelector("[data-no-messages]")?.remove();
      const others = [...new Set(fresh.filter((m) => m.author !== me.id).map((m) => m.author_name))];
      if (others.length) status(t("communication.came_in", { names: others.join(", ") }));
    });
    if (!fresh.length) return;
    if (unseen) return;
    unseen = true;
    whenHere(() => { unseen = false; if (list.isConnected) markRead(shown); });
  };
  open = { list, refresh };
}

/** Resolves to what keeps an open conversation up to date (app.js), or null for the list. */
export async function showConversations(ctx) {
  await Promise.all(["bell", "flag", ...REQUEST_ICONS].map(ctx.loadIcon));
  const id = conversationFromHash();
  if (!id) {
    await showList(ctx);
    return null;
  }
  await showConversation(ctx, id);
  // An answer draws the page again, so always the newest one.
  return { connected: () => Boolean(open?.list.isConnected), refresh: (quietly) => open.refresh(quietly) };
}
