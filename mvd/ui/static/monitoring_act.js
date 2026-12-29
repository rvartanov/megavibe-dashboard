// What a person can do about a problem on the Monitoring page: see which alerts GitHub has open
// for a repository, see who is on it, and give it to someone as a task (ADR 0015). What comes
// from GitHub or from a task is data: every interpolation goes through esc(), every text through
// ctx.t. Works without AI. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { errorText, loadOwners, ownerOptions, ownerText } from "/static/tasks.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { placed, textOf } from "/static/monitoring_parts.js";

const TASKS = "/api/tasks";
export const TASK_READ = "tasks.task.read";
export const TASK_CREATE = "tasks.task.create";
const SEVERE = new Set(["critical", "high"]);

// -- who is on it --------------------------------------------------------------------------------

// The tasks made for a problem or for its case; undefined for who may not read tasks.
export async function loadProblemTasks(ctx, allowed) {
  if (!allowed) return undefined;
  try {
    const found = await Promise.all(["incident", "case"].map((kind) => ctx.json(`${TASKS}/tasks?link=${kind}`)));
    const byId = new Map(found.flatMap((answer) => answer.tasks).map((task) => [task.id, task]));
    return [...byId.values()];
  } catch (error) {
    if (error.signin) throw error;
    return undefined;
  }
}

export function tasksOf(tasks, incident, found) {
  const about = (link) => (link.kind === "incident" && link.ref === String(incident.id)) || (found && link.kind === "case" && link.ref === found.id);
  return (tasks || []).filter((task) => task.links.some(about));
}

// Who is on it by the open tasks, or nothing when there is no open task.
export function takenText(ctx, tasks) {
  const open = tasks.filter((task) => task.status !== "done");
  const owned = open.filter((task) => task.owner);
  if (owned.length) {
    return owned.map((task) => ctx.t("monitoring.doing.task", { who: ownerText(ctx, task.owner), status: ctx.t(`tasks.status.${task.status}`) })).join(", ");
  }
  return open.length ? ctx.t("monitoring.doing.task_unowned") : "";
}

export function taskList(ctx, tasks) {
  if (!tasks.length) return "";
  const { t } = ctx;
  const row = (task) => {
    const title = task.title_label ? t(task.title_label) : task.title;
    const state = task.status === "done" ? t(`tasks.outcome.${task.outcome || "done"}`) : t(`tasks.status.${task.status}`);
    return `<li><a href="#/tasks?id=${esc(task.id)}">${esc(title)}</a> <span class="ds-muted">${esc(`${ownerText(ctx, task.owner)} · ${state}`)}</span></li>`;
  };
  return `<h2>${esc(t("monitoring.assign.tasks"))}</h2><ul class="mvd-mon-recent">${tasks.map(row).join("")}</ul>`;
}

// -- assign --------------------------------------------------------------------------------------

export const assignButton = (ctx) =>
  `<button class="ds-btn ds-btn--primary" type="button" id="monitoring-assign-open" aria-expanded="false" aria-controls="monitoring-assign">${esc(ctx.t("monitoring.assign.open"))}</button>`;

// The title and the text are shown before they become a task that others read.
export function assignForm(ctx, title, text) {
  const { t } = ctx;
  const field = (label, input) => `<label class="ds-field"><span class="ds-label">${esc(label)}</span>${input}</label>`;
  return `<form class="mvd-route-form" id="monitoring-assign" hidden>
    ${field(t("monitoring.assign.who"), `<select class="ds-input" name="owner" required></select>`)}
    ${field(t("tasks.field.title"), `<input class="ds-input" name="title" maxlength="200" required autocomplete="off" value="${esc(title.slice(0, 200))}">`)}
    ${field(t("monitoring.assign.text"), `<textarea class="ds-textarea" name="text" rows="3" maxlength="8000">${esc(text)}</textarea>`)}
    <p class="ds-muted">${esc(t("monitoring.assign.note"))}</p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit" disabled>${esc(t("monitoring.assign.do"))}</button></div></form>`;
}

// ``problem``: { incident, found (its case, if any) }. ``done`` draws the page again and says so.
export function bindAssign(ctx, problem, { done, say }) {
  const form = ctx.main.querySelector("#monitoring-assign");
  const open = ctx.main.querySelector("#monitoring-assign-open");
  if (!form || !open) return;
  const { t } = ctx;
  const send = form.querySelector("[type=submit]");
  let board = "";
  const fail = (error) => (error.signin ? null : say(errorText(ctx, error)));
  const fill = async () => {
    const boards = (await ctx.json(`${TASKS}/boards`)).boards.filter((b) => !b.archived && b.may.includes("create"));
    board = (boards.find((b) => b.name === "estate") || boards[0])?.name || "";
    if (!board) return say(t("tasks.error.forbidden"));
    const select = form.elements.owner;
    select.innerHTML = ownerOptions(ctx, [{ kind: "me", name: t("tasks.owner.me"), owner: "me" }, ...(await loadOwners(ctx, board))], "", t("monitoring.assign.choose"));
    send.disabled = false;
  };
  open.addEventListener("click", () => {
    form.hidden = !form.hidden;
    open.setAttribute("aria-expanded", String(!form.hidden));
    if (form.hidden) return;
    form.elements.owner.focus();
    if (!board) fill().catch(fail);
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (send.disabled) return;
    send.disabled = true;
    const { incident, found } = problem;
    const { owner, title, text } = form.elements;
    const links = [{ kind: "incident", ref: String(incident.id) }];
    if (found) links.push({ kind: "case", ref: found.id });
    if (incident.link) links.push({ kind: "url", ref: incident.link });
    const body = {
      board, links, owner: owner.value, title: title.value.trim(), text: text.value.replace(/\r\n?/g, "\n").trim(),
      priority: incident.severity === 1 ? "high" : "normal",
    };
    const who = owner.selectedOptions[0].textContent;
    try {
      await ctx.json(`${TASKS}/tasks`, { method: "POST", body: JSON.stringify(body) });
      await done(t("monitoring.assign.done", { who }));
    } catch (error) {
      send.disabled = false;
      fail(error);
    }
  });
}

// -- the alerts at GitHub ------------------------------------------------------------------------

const outside = (href, text, named = "") =>
  `<a href="${esc(href)}" rel="noopener noreferrer" target="_blank"${named ? ` aria-label="${esc(named)}"` : ""}>${esc(text)}</a>`;

function dependencyRow(ctx, alert) {
  const { t } = ctx;
  const severity = t(`monitoring.alerts.severity.${alert.severity || "unknown"}`);
  const name = alert.package || "?";
  const fixed = alert.fixed_in ? t("monitoring.alerts.fixed", { version: alert.fixed_in }) : t("monitoring.alerts.not_fixed");
  const more = [alert.affected ? t("monitoring.alerts.affected", { range: alert.affected }) : "", fixed, alert.file, alert.advisory, alert.accepted_until ? t("monitoring.alerts.accepted", { day: formatDay(alert.accepted_until, "UTC") }) : ""].filter(Boolean);
  return `<li class="mvd-mon-check"><span class="mvd-mon-row__body"><span class="mvd-mon-row__title"><strong>${esc(name)}</strong>
    <span class="ds-status ds-status--${SEVERE.has(alert.severity) ? "danger" : "warning"}">${esc(severity)}</span></span>
    ${alert.summary ? `<span>${esc(alert.summary)}</span>` : ""}
    <span class="ds-muted">${esc(more.join(" · "))}</span>
    ${outside(alert.link, t("monitoring.alerts.see", { name }))}</span></li>`;
}

function secretRow(ctx, alert) {
  const name = alert.name || ctx.t("monitoring.alerts.secret_unknown");
  return `<li class="mvd-mon-check"><span class="mvd-mon-row__body"><strong>${esc(ctx.t("monitoring.alerts.secret", { name }))}</strong>
    ${outside(alert.link, ctx.t("monitoring.alerts.see", { name }))}</span></li>`;
}

export function alertsHtml(ctx, answer) {
  const { t } = ctx;
  if (answer.failed) return `<p>${esc(t("monitoring.alerts.failed"))}</p>`;
  if (!answer.allowed) return `<p>${esc(t("monitoring.alerts.forbidden"))}</p>`;
  if (answer.error) return `<p>${placed(textOf(ctx, answer.error))}</p>`;
  const parts = [[answer.secrets, secretRow], [answer.dependencies, dependencyRow]].filter(([part]) => part.alerts.length);
  // A kind that is off, or that the App may not read, is not the same as none.
  const blind = ["secrets", "dependencies"].filter((kind) => ["off", "no_access"].includes(answer[kind].state))
    .map((kind) => `<p class="ds-muted">${esc(t(`monitoring.alerts.${answer[kind].state}.${kind}`))}</p>`).join("");
  if (!parts.length) return blind || `<p>${esc(t("monitoring.alerts.none"))}</p>`;
  return parts.map(([part, row]) => `<ul class="mvd-mon-list">${part.alerts.map((a) => row(ctx, a)).join("")}</ul>
    ${part.more ? `<p>${outside(part.link, t("monitoring.alerts.more"))}</p>` : ""}`).join("") + blind;
}

export const loadAlerts = async (ctx, id) => {
  try {
    return await ctx.json(`/api/monitoring/incidents/${id}/alerts`);
  } catch (error) {
    if (error.signin) return; // the sign-in page is there already
    return { failed: true };
  }
};
