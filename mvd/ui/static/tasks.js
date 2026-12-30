// The Tasks page (ADR 0015 section F): Mine (you, your roles and your groups), the board with
// its four columns, everything you may read, and one task with its links, comments and history.
// Dragging a card works on a wide screen; the buttons on the task do the same everywhere.
// Task text is someone else's data: every interpolation goes through esc(), every text
// through ctx.t. Plain ES module, no build step.
import { conciergeText } from "/static/message_text.js";
import { bindFiles, fileErrorText, fileList, filePicker, loadLimits, uploadFile } from "/static/files.js";
import { esc } from "/static/ds/js/nav.js";
import { longList } from "/static/long_list.js";
import { actorName, agentShown, roleShown } from "/static/actor.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { CASE_ICONS, caseTitle, casesSection, loadCases } from "/static/cases.js";
import { typeAgain } from "/static/leave.js";

const API = "/api/tasks";
const PAGE = "#/tasks";
const TASK_ID = /^T-[1-9][0-9]{0,11}$/;
const BOARD_NAME = /^[a-z0-9][a-z0-9_-]{0,39}$/;
const CASE_ID = /^cs_[0-9a-f]{16}$/;
const STATUSES = ["todo", "doing", "waiting", "done"];
// The most tasks one answer holds.
const LIST_LIMIT = 500;
const OUTCOMES = ["done", "refused", "dropped"];
const STATUS_ICONS = { todo: "flag", doing: "activity", waiting: "clock", done: "circle-check" };
export const TASK_ICONS = [...Object.values(STATUS_ICONS), "triangle-alert"];

const params = () => new URLSearchParams(location.hash.split("?")[1] || "");

function parseRoute() {
  const query = params();
  const pick = (name, ok) => (ok(query.get(name) || "") ? query.get(name) : "");
  const id = pick("id", (v) => TASK_ID.test(v));
  if (id) return { view: "task", id };
  const board = pick("board", (v) => BOARD_NAME.test(v));
  const status = pick("status", (v) => STATUSES.includes(v));
  if (query.get("view") === "board") return { view: "board", board, status };
  if (query.get("view") === "all") {
    return { view: "all", board, status, query: (query.get("q") || "").slice(0, 200), old: query.get("old") === "1" };
  }
  return { view: "mine", case: pick("case", (v) => CASE_ID.test(v)) };
}

// Whether the page still shows this address; a late answer must not draw over another page.
const still = (shown) => location.hash === shown;

export function errorText(ctx, error) {
  const aboutFile = fileErrorText(ctx, error);
  if (aboutFile) return aboutFile;
  if (error?.detail?.code === "full") return ctx.t("tasks.error.full");
  const key = { 202: "waits", 400: "refused", 403: "forbidden", 404: "not_found", 409: "changed", 422: "refused" }[error?.status];
  return ctx.t(`tasks.error.${key || "generic"}`);
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

// Today as YYYY-MM-DD on this device; due dates have no time of day.
function today() {
  const now = new Date();
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}
const dayText = (due) => due.split("-").reverse().join("-");
const isDue = (task) => Boolean(task.due) && task.status !== "done" && task.due <= today();

function dueText(ctx, task) {
  if (!task.due) return "";
  if (task.status !== "done" && task.due < today()) return ctx.t("tasks.due_late", { date: dayText(task.due) });
  if (task.status !== "done" && task.due === today()) return ctx.t("tasks.due_today");
  return ctx.t("tasks.due_on", { date: dayText(task.due) });
}

const shownOwner = (kind, name) => (kind === "role" ? roleShown(name) : kind === "group" ? name : agentShown(name));

export function ownerText(ctx, owner) {
  if (!owner) return ctx.t("tasks.unowned");
  const shown = shownOwner(owner.kind, owner.name);
  const name = owner.kind === "principal" ? shown : ctx.t(`tasks.owner.${owner.kind}`, { name: shown });
  return owner.can_read ? name : `${name} (${ctx.t("tasks.owner.cannot_read")})`;
}

// A board may give its columns names of its own.
const columnName = (ctx, board, status) => board?.labels?.[status] || ctx.t(`tasks.status.${status}`);

function statusIcon(ctx, task) {
  const closed = task.status === "done" ? ctx.t(`tasks.outcome.${task.outcome || "done"}`) : ctx.t(`tasks.status.${task.status}`);
  return quietIcon(ctx, STATUS_ICONS[task.status], closed);
}

function taskRow(ctx, task, { drag = false } = {}) {
  const meta = [
    task.priority === "high" ? ctx.t("tasks.priority.high") : "",
    dueText(ctx, task),
    ownerText(ctx, task.owner),
    task.status === "waiting" && task.waiting_on ? ctx.t("tasks.waiting_on", { what: task.waiting_on }) : "",
    ...task.labels,
  ].filter(Boolean);
  const late = isDue(task) ? quietIcon(ctx, "triangle-alert", dueText(ctx, task)) : "";
  return `<li class="mvd-route mvd-task"${drag ? ` draggable="true" data-task="${esc(task.id)}"` : ""}>${statusIcon(ctx, task)}
    <span class="mvd-route__body"><a href="${PAGE}?id=${esc(task.id)}">${esc(task.title)}</a>
    <span class="ds-muted">${meta.map(esc).join(" · ")}</span></span>${late}</li>`;
}

const rows = (ctx, tasks, options) => longList(ctx.t, options?.name || "tasks", tasks.map((x) => taskRow(ctx, x, options)));

// Overdue and due first, then what is being done, to do and waiting.
export function sortMine(tasks) {
  const rank = (task) => (isDue(task) ? 0 : { doing: 1, todo: 2, waiting: 3 }[task.status]);
  return tasks
    .filter((task) => task.status !== "done")
    .map((task, at) => ({ task, at }))
    .sort((a, b) => rank(a.task) - rank(b.task)
      || (a.task.due || "9999").localeCompare(b.task.due || "9999")
      || Number(b.task.priority === "high") - Number(a.task.priority === "high")
      || a.at - b.at)
    .map(({ task }) => task);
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

// A task without a title of its own (from a conversation the reader is not in) names itself.
const named = ({ t }, task) => (task.title_label ? { ...task, title: t(task.title_label) } : task);
const post = (ctx, path, body, method = "POST") => ctx.json(`${API}${path}`, { method, body: JSON.stringify(body) });
const taskPath = (id) => `/tasks/${encodeURIComponent(id)}`;

// ``focus``: after the page was drawn again the button that was used is gone, so the focus
// goes to the line that says what happened.
function say(ctx, text, focus = false) {
  const line = ctx.main.querySelector("#task-status");
  if (!line) return;
  line.textContent = text;
  if (focus) line.focus({ preventScroll: true });
}

// Text as typed: a form may hand out line ends as CRLF.
const typed = (data, name) => String(data.get(name) || "").replace(/\r\n?/g, "\n").trim();

// What was typed and not yet sent, per form (``data-form``), except in the form just sent.
function drafts(main, sent) {
  const out = [];
  for (const form of main.querySelectorAll("form[data-form]")) {
    if (form === sent) continue;
    for (const el of form.querySelectorAll("input, textarea")) {
      const box = el.type === "checkbox";
      if (box ? el.checked !== el.defaultChecked : el.value !== el.defaultValue) {
        out.push({ form: form.dataset.form, name: el.name, box, value: box ? el.checked : el.value });
      }
    }
  }
  return out;
}

function putBack(main, kept) {
  for (const { form, name, box, value } of kept) {
    const found = [...main.querySelectorAll("form[data-form]")].find((f) => f.dataset.form === form);
    const el = found?.elements[name];
    if (!el) continue;
    if (box) el.checked = value;
    else typeAgain(el, value);
    const fold = found.closest("details");
    if (fold) fold.open = true;
    if (found.hidden) main.querySelector("[data-add]").click();
  }
}

// Runs a change, shows the page again and says what happened. What is typed in other forms
// stays. When the task changed meanwhile the page shows it as it is now, with everything
// typed still there, so sending again works. Any other refusal leaves the page as it is.
async function change(ctx, el, work, done) {
  const shown = location.hash;
  const again = async (sent, text) => {
    if (!still(shown)) return;
    const kept = drafts(ctx.main, sent);
    await showTasks(ctx);
    if (!still(shown)) return;
    putBack(ctx.main, kept);
    say(ctx, text, true);
  };
  try {
    await oneAtATime(el, work);
    try {
      await again(el, done);
    } catch (error) {
      if (error.signin) return ctx.signin();
      // It is done; only reading the page again failed. Nothing to send a second time.
      if (el instanceof HTMLFormElement) el.reset();
      if (still(shown)) say(ctx, `${done} ${ctx.t("tasks.not_read_again")}`);
    }
  } catch (error) {
    if (error.signin) return ctx.signin();
    if (error.status !== 409 || fileErrorText(ctx, error)) return still(shown) ? say(ctx, errorText(ctx, error)) : undefined;
    await again(null, errorText(ctx, error)).catch(() => say(ctx, errorText(ctx, error)));
  }
}

function tabs(ctx, view) {
  const tab = (name, href) => `<a href="${href}"${view === name ? ' aria-current="page"' : ""}>${esc(ctx.t(`tasks.view.${name}`))}</a>`;
  return `<nav class="ds-tabs" aria-label="${esc(ctx.t("tasks.views"))}">${tab("mine", PAGE)}${tab("board", `${PAGE}?view=board`)}${tab("all", `${PAGE}?view=all`)}</nav>`;
}

const options = (list, chosen) =>
  list.map(([value, text]) => `<option value="${esc(value)}"${value === chosen ? " selected" : ""}>${esc(text)}</option>`).join("");

const field = (label, input, hint = "") =>
  `<label class="ds-field"><span class="ds-label">${esc(label)}</span>${input}${hint ? `<span class="ds-hint">${esc(hint)}</span>` : ""}</label>`;

export const ownerOptions = (ctx, owners, chosen, nobody = ctx.t("tasks.unowned")) =>
  options([["", nobody], ...owners.map((o) => [o.owner, o.kind === "role" || o.kind === "group" ? ctx.t(`tasks.owner.${o.kind}`, { name: shownOwner(o.kind, o.name) }) : shownOwner(o.kind, o.name)])], chosen);

// A connection is in the list as its agent.
const listed = (owners, ref) => owners.find((o) => o.connections?.includes(ref))?.owner || ref;

const ownerRef = (owner) => (!owner ? "" : owner.kind === "principal" ? owner.id : `${owner.kind}:${owner.name}`);

// "Add a task": only the title; the rest sits behind "More".
// Added from Mine it is yours, or it would vanish from the list it was added to.
function addForm(ctx, boards, board, mine) {
  const open = boards.filter((b) => !b.archived && b.may.includes("create"));
  if (!open.length) return "";
  const { t } = ctx;
  const chosen = open.some((b) => b.name === board) ? board : (open.find((b) => b.name === "estate") || open[0]).name;
  return `<p><button class="ds-btn ds-btn--primary" type="button" data-add aria-expanded="false" aria-controls="task-add">${esc(t("tasks.add"))}</button></p>
    <form class="mvd-route-form ds-card" id="task-add" data-form="add" hidden>
      ${field(t("tasks.field.title"), `<input class="ds-input" name="title" maxlength="200" required autocomplete="off">`)}
      <details class="mvd-mon-more"><summary>${esc(t("tasks.more"))}</summary><div class="mvd-route-form">
      ${field(t("tasks.field.text"), `<textarea class="ds-textarea" name="text" rows="3" maxlength="8000"></textarea>`)}
      ${field(t("tasks.field.owner"), `<select class="ds-input" name="owner">${options([["", t("tasks.unowned")], ["me", t("tasks.owner.me")]], mine ? "me" : "")}</select>`)}
      ${field(t("tasks.field.due"), `<input class="ds-input" name="due" type="date">`)}
      ${field(t("tasks.field.board"), `<select class="ds-input" name="board">${options(open.map((b) => [b.name, b.title]), chosen)}</select>`)}
      <label class="ds-check"><input type="checkbox" name="high"> ${esc(t("tasks.priority.high"))}</label></div></details>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("tasks.add_now"))}</button></div>
    </form>`;
}

export const loadOwners = async (ctx, board) => (await ctx.json(`${API}/boards/${encodeURIComponent(board)}/owners`)).owners;

function bindAdd(ctx) {
  const { main, t } = ctx;
  const button = main.querySelector("[data-add]");
  if (!button) return;
  const form = main.querySelector("#task-add");
  // The people who can own a task depend on the board.
  const fillOwners = async () => {
    const select = form.elements.owner;
    try {
      const owners = await loadOwners(ctx, form.elements.board.value);
      select.innerHTML = ownerOptions(ctx, [{ kind: "me", name: t("tasks.owner.me"), owner: "me" }, ...owners], select.value);
    } catch (error) {
      if (error.signin) return ctx.signin();
      say(ctx, errorText(ctx, error));
    }
  };
  button.addEventListener("click", () => {
    form.hidden = !form.hidden;
    button.setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) form.elements.title.focus();
  });
  form.querySelector("details").addEventListener("toggle", (event) => { if (event.target.open) fillOwners(); });
  form.elements.board.addEventListener("change", fillOwners);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const body = {
      title: typed(data, "title"),
      text: typed(data, "text"),
      owner: String(data.get("owner") || "") || null,
      due: String(data.get("due") || "") || null,
      board: String(data.get("board")),
      priority: data.get("high") ? "high" : "normal",
    };
    if (form.dataset.case) {
      // Made of a case: show the new task, which holds the link to it.
      body.links = [{ kind: "case", ref: form.dataset.case }];
      return change(ctx, form, async () => {
        const { task } = await post(ctx, "/tasks", body);
        if (task) location.hash = `${PAGE}?id=${task.id}`;
      }, ctx.t("tasks.added"));
    }
    change(ctx, form, () => post(ctx, "/tasks", body), ctx.t("tasks.added"));
  });
}

function frame(ctx, view, boards, board, body) {
  ctx.main.innerHTML = `<h1>${esc(ctx.t("domain.tasks"))}</h1>${tabs(ctx, view)}
    <p id="task-status" role="status" tabindex="-1"></p>${addForm(ctx, boards, board, view === "mine")}${body}`;
  bindAdd(ctx);
}

// What waits on this person but is not a task (ADR 0015 decision 10): open cases, and the
// approvals and proposals to decide, each from its own list. Folded; empty text without any.
async function elsewhere(ctx, taskable) {
  const { t, json } = ctx;
  const toDecide = async (path) => {
    try {
      return (await json(path)).to_decide;
    } catch (error) {
      if (error.signin) throw error;
      return [];
    }
  };
  const [cases, approvals, proposals] = await Promise.all([
    loadCases(json), toDecide("/api/core/approvals"), toDecide("/api/core/proposals"), ...CASE_ICONS.map(ctx.loadIcon),
  ]);
  const count = (cases?.length || 0) + approvals.length + proposals.length;
  if (!count) return "";
  const line = (a, href) => `<li><a href="${esc(href)}">${esc(t("approvals.line", { who: actorName(ctx, a.actor), what: t(`action.${a.action}`) }))}</a></li>`;
  const list = (title, items) => (items.length ? `<h2>${esc(title)}</h2><ul>${items.join("")}</ul>` : "");
  return `<details class="mvd-mon-more" id="task-elsewhere"><summary>${esc(t("tasks.elsewhere", { count }))}</summary>
    ${list(t("tasks.elsewhere.approvals"), approvals.map((a) => line(a, `#/approvals?id=${a.id}`)))}
    ${list(t("concierge.page.proposals"), proposals.map((p) => line(p, "#/concierge")))}
    ${cases?.length ? casesSection(ctx, cases, { taskable, id: "task-cases" }) : ""}</details>`;
}

// Opens the add form for a case, with its name as a title to change before it is saved.
async function fromCase(ctx, id) {
  const form = ctx.main.querySelector("#task-add");
  if (!form) return say(ctx, ctx.t("tasks.error.forbidden"));
  const shown = location.hash;
  try {
    const found = await ctx.json(`/api/concierge/cases/${id}`);
    if (!still(shown)) return;
    form.dataset.case = id;
    form.elements.title.value = caseTitle(ctx, found.case).slice(0, 200);
    if (form.hidden) ctx.main.querySelector("[data-add]").click();
    say(ctx, ctx.t("tasks.from_case"));
  } catch (error) {
    if (error.signin) return ctx.signin();
    say(ctx, ctx.t("tasks.case_missing"));
  }
}

async function showMine(ctx, boards, route) {
  const shown = location.hash;
  const taskable = boards.some((b) => !b.archived && b.may.includes("create"));
  const [answer, other] = await Promise.all([ctx.json(`${API}/tasks?owner=me`), elsewhere(ctx, taskable)]);
  if (!still(shown)) return;
  const mine = sortMine(answer.tasks.map((x) => named(ctx, x)));
  frame(ctx, "mine", boards, "", (mine.length ? rows(ctx, mine) : `<p class="ds-muted">${esc(ctx.t("tasks.none_mine"))}</p>`) + other);
  // With no task of your own, what waits elsewhere is what there is to do: show it.
  if (!mine.length) ctx.main.querySelector("#task-elsewhere")?.setAttribute("open", "");
  if (route.case) await fromCase(ctx, route.case);
}

async function showBoard(ctx, boards, route) {
  const { main, t } = ctx;
  const shown = location.hash;
  const board = boards.find((b) => b.name === route.board) || boards.find((b) => b.name === "estate") || boards[0];
  if (!board) return frame(ctx, "board", boards, "", `<p class="ds-muted">${esc(t("tasks.no_boards"))}</p>`);
  // Per column, so a long one never pushes another off the board.
  const answers = await Promise.all(STATUSES.map((s) => ctx.json(`${API}/tasks?board=${encodeURIComponent(board.name)}&status=${s}`)));
  if (!still(shown)) return;
  const tasks = answers.flatMap((answer) => answer.tasks.map((x) => named(ctx, x)));
  const count = (s) => (of(s).length < LIST_LIMIT ? of(s).length : `${LIST_LIMIT}+`);
  const here = `${PAGE}?view=board&amp;board=${esc(board.name)}`;
  const current = route.status || "todo";
  const of = (status) => tasks.filter((task) => task.status === status);
  const chooser = boards.length > 1
    ? `<form class="mvd-route-form" data-board data-nothing-lost>${field(t("tasks.field.board"), `<select class="ds-input" name="board">${options(boards.map((b) => [b.name, b.title]), board.name)}</select>`)}</form>`
    : "";
  const drag = board.may.includes("move");
  // On a phone one column at a time: these tabs choose it. Wide screens show all four.
  const columns = `<nav class="ds-tabs mvd-tabs mvd-board-tabs" aria-label="${esc(t("tasks.columns"))}">${STATUSES.map((s) =>
    `<a href="${here}&amp;status=${s}"${s === current ? ' aria-current="true"' : ""}>${esc(columnName(ctx, board, s))} (${count(s)})</a>`).join("")}</nav>
    <div class="mvd-board">${STATUSES.map((s) => `<section class="mvd-column${s === current ? " mvd-column--current" : ""}" data-column="${s}" aria-labelledby="column-${s}">
      <h2 id="column-${s}">${esc(columnName(ctx, board, s))} <span class="ds-muted">${count(s)}</span></h2>
      ${of(s).length ? rows(ctx, of(s), { drag: drag && s !== "done", name: s }) : `<p class="ds-muted">${esc(t("tasks.none_column"))}</p>`}</section>`).join("")}</div>
    <p class="ds-muted">${esc(t("tasks.closed_hint"))}</p>`;
  frame(ctx, "board", boards, board.name, chooser + columns);
  main.querySelector(".mvd-board-tabs [aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  main.querySelector("[data-board] select")?.addEventListener("change", (event) => {
    location.hash = `${PAGE}?view=board&board=${encodeURIComponent(event.target.value)}`;
  });
  if (drag) bindDrag(ctx, tasks);
}

// Dragging moves a card to another column, or above another card. Done is not a place to
// drop: closing asks for an outcome, on the task itself.
function bindDrag(ctx, tasks) {
  let held = null;
  for (const card of ctx.main.querySelectorAll("[data-task]")) {
    card.addEventListener("dragstart", (event) => {
      held = tasks.find((task) => task.id === card.dataset.task);
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", card.dataset.task);
    });
    card.addEventListener("dragend", () => { held = null; });
  }
  for (const column of ctx.main.querySelectorAll("[data-column]")) {
    const status = column.dataset.column;
    if (status === "done") continue;
    column.addEventListener("dragover", (event) => {
      if (!held) return;
      event.preventDefault();
      column.classList.add("mvd-column--over");
    });
    column.addEventListener("dragleave", () => column.classList.remove("mvd-column--over"));
    column.addEventListener("drop", (event) => {
      column.classList.remove("mvd-column--over");
      if (!held) return;
      event.preventDefault();
      const before = event.target.closest("[data-task]")?.dataset.task || null;
      if (before === held.id) return;
      const task = held;
      const body = { status, version: task.version };
      if (before) body.before = before;
      change(ctx, column, () => post(ctx, `${taskPath(task.id)}/move`, body), ctx.t("tasks.moved", { title: task.title, column: ctx.t(`tasks.status.${status}`) }));
    });
  }
}

const MOST = 500; // what the server gives at once (LIST_LIMIT)

async function showAll(ctx, boards, route) {
  const { main, t } = ctx;
  const shown = location.hash;
  const query = new URLSearchParams();
  if (route.board) query.set("board", route.board);
  if (route.status) query.set("status", route.status);
  if (route.query) query.set("query", route.query);
  if (route.old) query.set("old", "true");
  const tasks = (await ctx.json(`${API}/tasks?${query}`)).tasks.map((x) => named(ctx, x));
  if (!still(shown)) return;
  // The search field and its button on one line; the narrower choices behind Filters, open when one is set.
  const narrowed = route.status || route.board || route.old;
  const filters = `<form class="mvd-search" data-filter role="search">
    <div class="mvd-search__row">${field(t("tasks.search"), `<input class="ds-input" name="q" type="search" maxlength="200" value="${esc(route.query)}">`)}
    <button class="ds-btn" type="submit">${esc(t("tasks.filter"))}</button></div>
    <details${narrowed ? " open" : ""}><summary>${esc(t("tasks.filters"))}</summary><div class="mvd-search__filters">
    ${field(t("tasks.field.status"), `<select class="ds-input" name="status">${options([["", t("tasks.any")], ...STATUSES.map((s) => [s, t(`tasks.status.${s}`)])], route.status)}</select>`)}
    ${field(t("tasks.field.board"), `<select class="ds-input" name="board">${options([["", t("tasks.any")], ...boards.map((b) => [b.name, b.title])], route.board)}</select>`)}
    <label class="ds-check"><input type="checkbox" name="old"${route.old ? " checked" : ""}> ${esc(t("tasks.with_old"))}</label></div></details></form>`;
  frame(ctx, "all", boards, route.board, filters + (tasks.length >= MOST ? `<p class="ds-callout ds-callout--info">${esc(t("tasks.first_only", { count: MOST }))}</p>` : "") + (tasks.length ? rows(ctx, tasks) : `<p class="ds-muted">${esc(t("tasks.none_found"))}</p>`));
  main.querySelector("[data-filter]").addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    const next = new URLSearchParams({ view: "all" });
    for (const name of ["q", "status", "board"]) if (String(data.get(name) || "").trim()) next.set(name, String(data.get(name)).trim());
    if (data.get("old")) next.set("old", "1");
    location.hash = `${PAGE}?${next}`;
  });
}

// -- one task ----------------------------------------------------------------------------------

function linkRow(ctx, link, at, editable) {
  const { t } = ctx;
  const remove = editable ? `<button class="ds-btn" type="button" data-unlink="${at}" aria-label="${esc(t("tasks.link.remove_named", { name: link.title || link.ref }))}">${esc(t("tasks.link.remove"))}</button>` : "";
  if (!link.available) return `<li class="mvd-route"><span class="mvd-route__body ds-muted">${esc(t("tasks.link.unavailable"))}</span>${remove}</li>`;
  const outside = link.kind === "url" ? ' target="_blank" rel="noopener noreferrer"' : "";
  const state = link.state ? ` · ${t(`tasks.link.${link.state}`)}` : "";
  // The server only gives a page of MVD or a web address; anything else is not made a link.
  const safe = /^(#\/|https?:\/\/)/.test(link.href);
  const title = link.title || t(link.label);
  return `<li class="mvd-route"><span class="mvd-route__body">${safe ? `<a href="${esc(link.href)}"${outside}>${esc(title)}</a>` : esc(title)}
    ${link.label ? `<span class="ds-muted">${esc(t(link.label))}${esc(state)}</span>` : ""}</span>${remove}</li>`;
}

function versionRow(ctx, version, task, canUndo) {
  const { t } = ctx;
  const who = version.via ? t("tasks.history.via", { who: agentShown(version.author_name), agent: actorName(ctx, version.via) }) : agentShown(version.author_name);
  const undone = /^undo to ([0-9]+)$/.exec(version.change);
  const what = undone ? t("tasks.change.undo", { version: undone[1] }) : t(`tasks.change.${version.change}`);
  const named = version.fields.filter((f) => f !== "owner_kind" || !version.fields.includes("owner"));
  const fields = named.length ? `: ${named.map((f) => t(`tasks.field.${f === "owner_kind" ? "owner" : f}`)).join(", ")}` : "";
  const undo = canUndo && version.task && version.version !== task.version
    ? `<button class="ds-btn" type="button" data-undo="${version.version}" aria-label="${esc(t("tasks.history.undo_named", { version: version.version }))}">${esc(t("tasks.history.undo"))}</button>` : "";
  return `<li class="mvd-route"><span class="mvd-route__body">${esc(what)}${esc(fields)}
    <span class="ds-muted">${esc(who)} · ${esc(formatDateTime(version.at))}</span></span>${undo}</li>`;
}

function commentRow(ctx, comment) {
  const who = comment.via ? ctx.t("tasks.history.via", { who: agentShown(comment.author_name), agent: actorName(ctx, comment.via) }) : agentShown(comment.author_name);
  const text = comment.text === null ? `<span class="ds-muted">${esc(ctx.t("tasks.comment.hidden"))}</span>` : `<span class="mvd-conv-text">${conciergeText(comment.text)}</span>`;
  return `<li><span class="ds-muted">${esc(who)} · ${esc(formatDateTime(comment.at))}</span><br>${text}</li>`;
}

function moveButtons(ctx, task, board, may) {
  const { t } = ctx;
  if (task.status === "done") {
    return may.has("close") ? `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-reopen>${esc(t("tasks.reopen"))}</button></div>` : "";
  }
  const to = (s) => `<button class="ds-btn" type="button" data-move="${s}">${esc(t("tasks.move_to", { column: columnName(ctx, board, s) }))}</button>`;
  const move = may.has("move")
    ? `<div class="mvd-form-actions">${["todo", "doing"].filter((s) => s !== task.status).map(to).join("")}
      <button class="ds-btn" type="button" data-top>${esc(t("tasks.to_top"))}</button></div>
      <details class="mvd-mon-more"><summary>${esc(t(task.status === "waiting" ? "tasks.wait_change" : "tasks.move_to", { column: columnName(ctx, board, "waiting") }))}</summary>
      <form class="mvd-route-form" data-form="wait">${field(t("tasks.field.waiting_on"), `<input class="ds-input" name="waiting_on" maxlength="200" value="${esc(task.waiting_on)}">`)}
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("tasks.save"))}</button></div></form></details>`
    : "";
  const close = may.has("close")
    ? `<details class="mvd-mon-more"><summary>${esc(t("tasks.close"))}</summary>
      <form class="mvd-route-form" data-form="close">${field(t("tasks.field.outcome"), `<select class="ds-input" name="outcome">${options(OUTCOMES.map((o) => [o, t(`tasks.outcome.${o}`)]), "done")}</select>`)}
      ${field(t("tasks.field.note"), `<textarea class="ds-textarea" name="note" rows="2" maxlength="1000"></textarea>`)}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("tasks.close_now"))}</button></div></form></details>`
    : "";
  return move + close;
}

function editForms(ctx, task, boards) {
  const { t } = ctx;
  const to = boards.filter((b) => b.name === task.board || (!b.archived && b.may.includes("update")));
  return `<details class="mvd-mon-more" data-assign-box><summary>${esc(t("tasks.assign"))}</summary>
    <form class="mvd-route-form" data-form="assign">${field(t("tasks.field.owner"), `<select class="ds-input" name="owner"></select>`)}
    <div class="mvd-form-actions"><button class="ds-btn" type="submit" disabled>${esc(t("tasks.save"))}</button></div></form></details>
    <details class="mvd-mon-more"><summary>${esc(t("tasks.edit"))}</summary>
    <form class="mvd-route-form" data-form="edit">
      ${field(t("tasks.field.title"), `<input class="ds-input" name="title" maxlength="200" required value="${esc(task.title)}">`)}
      ${field(t("tasks.field.text"), `<textarea class="ds-textarea" name="text" rows="6" maxlength="8000">${esc(task.text)}</textarea>`)}
      ${field(t("tasks.field.due"), `<input class="ds-input" name="due" type="date" value="${esc(task.due || "")}">`)}
      ${field(t("tasks.field.labels"), `<input class="ds-input" name="labels" maxlength="500" value="${esc(task.labels.join(", "))}">`, t("tasks.labels_hint"))}
      ${to.length > 1 ? field(t("tasks.field.board"), `<select class="ds-input" name="board">${options(to.map((b) => [b.name, b.title]), task.board)}</select>`) : ""}
      <label class="ds-check"><input type="checkbox" name="high"${task.priority === "high" ? " checked" : ""}> ${esc(t("tasks.priority.high"))}</label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("tasks.save"))}</button></div></form></details>`;
}

async function showTask(ctx, boards, id) {
  const { main, t } = ctx;
  const shown = location.hash;
  let read;
  let limits;
  try {
    [read, limits] = await Promise.all([ctx.json(`${API}${taskPath(id)}`), loadLimits(ctx)]);
  } catch (error) {
    if (error.status !== 404) throw error;
    if (still(shown)) main.innerHTML = `<p><a href="${PAGE}">${esc(t("tasks.back"))}</a></p><h1>${esc(id)}</h1><p>${esc(t("tasks.error.not_found"))}</p>`;
    return;
  }
  if (!still(shown)) return;
  const { links, comments, versions, files } = read;
  const task = named(ctx, read.task);
  const may = new Set(read.may);
  const board = boards.find((b) => b.name === task.board);
  const fact = (label, value) => (value ? `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>` : "");
  const status = task.status === "done" ? t("tasks.closed_as", { outcome: t(`tasks.outcome.${task.outcome}`), date: formatDay(task.closed_at) }) : columnName(ctx, board, task.status);
  const update = may.has("update");
  main.innerHTML = `<p><a href="${PAGE}">${esc(t("tasks.back"))}</a></p>
    <h1>${esc(task.title)}</h1>
    <p class="mvd-mon-row__title">${statusIcon(ctx, task)} ${esc(status)} <span class="ds-muted">${esc(task.id)} · ${esc(board?.title || task.board)}</span></p>
    <p id="task-status" role="status" tabindex="-1"></p>
    ${task.text ? `<p class="mvd-conv-text">${esc(task.text)}</p>` : ""}
    <dl class="mvd-mon-facts">${fact(t("tasks.field.owner"), ownerText(ctx, task.owner))}${fact(t("tasks.field.due"), dueText(ctx, task))}
      ${fact(t("tasks.field.waiting_on"), task.status === "waiting" ? task.waiting_on : "")}${fact(t("tasks.field.priority"), task.priority === "high" ? t("tasks.priority.high") : "")}
      ${fact(t("tasks.field.labels"), task.labels.join(", "))}${fact(t("tasks.field.note"), task.note)}
      ${fact(t("tasks.made"), `${agentShown(task.created_by.name)} · ${formatDay(task.created_at)}`)}</dl>
    ${moveButtons(ctx, task, board, may)}${update ? editForms(ctx, task, boards) : ""}
    ${links.length || update ? `<section class="mvd-mon-section" aria-labelledby="task-links"><h2 id="task-links">${esc(t("tasks.field.links"))}</h2>
      ${links.length ? `<ul class="mvd-routes">${links.map((l, at) => linkRow(ctx, l, at, update)).join("")}</ul>` : ""}
      ${update ? `<form class="mvd-route-form" data-form="link">${field(t("tasks.link.add"), `<input class="ds-input" name="url" type="url" maxlength="500" placeholder="https://" required>`)}
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("tasks.link.add_now"))}</button></div></form>` : ""}</section>` : ""}
    ${files.length || (update && limits) ? `<section class="mvd-mon-section" aria-labelledby="task-files"><h2 id="task-files">${esc(t("files.title"))}</h2>
      ${fileList(ctx, files)}${update ? filePicker(ctx, limits, "files.add_hint_task") : ""}</section>` : ""}
    <section class="mvd-mon-section" aria-labelledby="task-comments"><h2 id="task-comments">${esc(t("tasks.comments"))}</h2>
      ${comments.length ? `<ol class="mvd-concierge__log mvd-thread">${comments.map((c) => commentRow(ctx, c)).join("")}</ol>` : `<p class="ds-muted">${esc(t("tasks.no_comments"))}</p>`}
      ${may.has("comment") ? `<form class="mvd-route-form" data-form="comment">${field(t("tasks.comment.add"), `<textarea class="ds-textarea" name="text" rows="3" maxlength="4000" required></textarea>`)}
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("tasks.comment.send"))}</button></div></form>` : ""}</section>
    <details class="mvd-mon-more"><summary>${esc(t("tasks.history"))}</summary><ul class="mvd-routes">${versions.map((v) => versionRow(ctx, v, task, update || may.has("move") || may.has("close"))).join("")}</ul></details>`;
  bindTask(ctx, task);
  bindFiles(ctx, main, (text) => say(ctx, text));
  bindTaskFiles(ctx, task, limits);
}

// On a task there is no message to send along: what is picked is added at once.
function bindTaskFiles(ctx, task, limits) {
  const input = ctx.main.querySelector("[data-picker] input");
  input?.addEventListener("change", () => {
    const picked = [...input.files];
    if (!picked.length) return;
    input.disabled = true;
    change(ctx, input, async () => {
      say(ctx, ctx.t("files.uploading"));
      const ids = [];
      for (const file of picked) ids.push((await uploadFile(ctx, file, limits)).id);
      await post(ctx, `${taskPath(task.id)}/files`, { files: ids });
    }, ctx.t("files.added")).finally(() => {
      input.disabled = false;
      input.value = "";
    });
  });
}

function bindTask(ctx, task) {
  const { main, t } = ctx;
  const path = taskPath(task.id);
  const version = task.version;
  const run = (el, sub, body, done, method) => change(ctx, el, () => post(ctx, path + sub, body, method), t(done));
  const update = (el, given, done = "tasks.saved") => run(el, "", { version, ...given }, done, "PATCH");
  const click = (selector, handler) => {
    for (const el of main.querySelectorAll(selector)) el.addEventListener("click", () => handler(el));
  };
  const submit = (selector, handler) => main.querySelector(selector)?.addEventListener("submit", (event) => {
    event.preventDefault();
    handler(event.target, new FormData(event.target));
  });

  click("[data-move]", (el) => run(el, "/move", { status: el.dataset.move, version }, "tasks.saved"));
  click("[data-reopen]", (el) => run(el, "/reopen", { version }, "tasks.reopened"));
  click("[data-undo]", (el) => run(el, "/undo", { to_version: Number(el.dataset.undo) }, "tasks.undone"));
  click("[data-unlink]", (el) => update(el, { links: task.links.filter((_, at) => at !== Number(el.dataset.unlink)) }));
  click("[data-top]", (el) => change(ctx, el, async () => {
    const { tasks } = await ctx.json(`${API}/tasks?board=${encodeURIComponent(task.board)}&status=${task.status}&limit=1`);
    if (tasks.length && tasks[0].id !== task.id) await post(ctx, `${path}/move`, { status: task.status, before: tasks[0].id, version });
  }, t("tasks.topped")));
  submit("[data-form=wait]", (el, data) => run(el, "/move", { status: "waiting", waiting_on: typed(data, "waiting_on"), version }, "tasks.saved"));
  submit("[data-form=close]", (el, data) => run(el, "/close", { outcome: data.get("outcome"), note: typed(data, "note"), version }, "tasks.closed"));
  submit("[data-form=assign]", (el, data) => update(el, { owner: typed(data, "owner") || null }));
  submit("[data-form=link]", (el, data) => update(el, { links: [...task.links, { kind: "url", ref: typed(data, "url") }] }));
  submit("[data-form=edit]", (el, data) => {
    // Only what changed goes along: the history names the fields, and a new board needs its own right.
    const wanted = {
      title: typed(data, "title"),
      text: typed(data, "text"),
      due: typed(data, "due") || null,
      labels: typed(data, "labels").split(",").map((l) => l.trim()).filter(Boolean),
      priority: data.get("high") ? "high" : "normal",
      board: data.get("board") || task.board,
    };
    const given = Object.fromEntries(Object.entries(wanted).filter(([name, value]) => JSON.stringify(value) !== JSON.stringify(task[name])));
    if (!Object.keys(given).length) return say(ctx, t("tasks.nothing_changed"));
    update(el, given);
  });
  submit("[data-form=comment]", (el, data) => {
    if (typed(data, "text")) run(el, "/comments", { text: typed(data, "text") }, "tasks.commented");
  });
  main.querySelector("[data-assign-box]")?.addEventListener("toggle", async (event) => {
    if (!event.target.open) return;
    const select = event.target.querySelector("select");
    try {
      const owners = await loadOwners(ctx, task.board);
      const chosen = listed(owners, ownerRef(task.owner));
      // A role or a group that owns the task already stays a choice here.
      if (chosen && !owners.some((o) => o.owner === chosen)) owners.unshift({ kind: task.owner.kind, name: task.owner.name, owner: chosen });
      select.innerHTML = ownerOptions(ctx, owners, chosen);
      // Only now is there a choice to save; an empty list would take the owner away.
      event.target.querySelector("button").disabled = false;
    } catch (error) {
      if (error.signin) return ctx.signin();
      say(ctx, errorText(ctx, error));
    }
  });
}

export async function showTasks(ctx) {
  const shown = location.hash;
  const [{ boards }] = await Promise.all([ctx.json(`${API}/boards`), ...TASK_ICONS.map(ctx.loadIcon)]);
  if (!still(shown)) return;
  const route = parseRoute();
  if (route.view === "task") return showTask(ctx, boards, route.id);
  if (route.view === "board") return showBoard(ctx, boards, route);
  if (route.view === "all") return showAll(ctx, boards, route);
  return showMine(ctx, boards, route);
}

// For the Reception: what waits on this person, new, due today or overdue, as a short block.
export async function waitingTasks(json) {
  const { tasks } = await json(`${API}/tasks?owner=me`);
  return sortMine(tasks).filter((task) => task.status === "todo" || isDue(task));
}

export const waitingTaskCard = (ctx, task) => rows(ctx, [named(ctx, task)]);
