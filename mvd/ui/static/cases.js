// Cases the Concierge watches (ADR 0009): open cases first, each with its last signal or note,
// and a way to close one, or open it again, with a note. Shown on the Concierge page and on the Reception.
// Works without AI. Plain ES module, no build step. Every text goes through ctx.t, every
// interpolation through esc(); signal texts are data, shown as text only.
import { esc } from "/static/ds/js/nav.js";
import { longList } from "/static/long_list.js";
import { agentShown } from "/static/actor.js";
import { conciergeText } from "/static/message_text.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";

const API = "/api/concierge/cases";
export const CASE_ICONS = ["bell", "circle-check"];

// The open cases, or null when the caller may not see cases.
export async function loadCases(json, { closed = false } = {}) {
  try {
    return (await json(closed ? `${API}?closed=true` : API)).cases;
  } catch (error) {
    if (error.signin || error.status !== 403) throw error;
    return null;
  }
}

// Signal data fields that hold a timestamp; shown as dd-mm-yyyy and 24-hour time.
const TIME_FIELDS = ["last_seen", "not_after"];

// An agent's own date may be one the browser cannot read; then it shows as it came.
function readable(value) {
  try {
    return formatDateTime(value);
  } catch {
    return value;
  }
}

export function signalVars(data) {
  const vars = { ...(data || {}) };
  for (const field of TIME_FIELDS) {
    if (typeof vars[field] === "string" && vars[field]) vars[field] = readable(vars[field]);
  }
  // A calendar day has no time zone: only its order changes.
  if (typeof vars.day === "string") vars.day = vars.day.split("-").reverse().join("-");
  return vars;
}

// As HTML. A note can be of several lines and name a page of MVD.
function lastText(ctx, entry) {
  if (!entry) return "";
  if (entry.note) return `<span class="mvd-conv-text">${conciergeText(entry.note)}</span>`;
  const own = entry.text && (entry.text[ctx.i18n?.locale] || entry.text.en);
  return esc(own || ctx.t(entry.key, signalVars(entry.data)));
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

// What a case is about, as a name: the kind of case already says whether it is a check or a
// machine, so the code in front of the name ("check:", "machine:") is left out. Nothing for a
// case about everything. The same as subject_name on the server.
export function subjectName(subject) {
  const [, kind, name] = /^([a-z_]+):(.+)$/.exec(subject) || [null, "", String(subject)];
  if (subject === "estate:all") return "";
  if (kind === "host") return name.replace(/^(.+)@([^@]*)$/, "$1 ($2)");
  if (kind === "register") return name.replaceAll(".", " / ");
  return kind === "agent" ? agentShown(name) : name;
}

// The name of a case as text: what is wrong with what.
export const caseTitle = (ctx, c) => [ctx.t(`case.kind.${c.kind}`), subjectName(c.subject)].filter(Boolean).join(": ");

export function caseRow(ctx, c, { closable, taskable = false, tag = "li" }) {
  const state = c.closed
    ? quietIcon(ctx, "circle-check", ctx.t("cases.closed"))
    : quietIcon(ctx, "bell", ctx.t("cases.open"));
  const close = closable
    ? `<details class="mvd-case-close"><summary>${esc(ctx.t(c.closed ? "cases.reopen" : "cases.close"))}</summary>
      <form data-case="${esc(c.id)}" data-step="${c.closed ? "reopen" : "close"}"><label class="ds-field"><span class="ds-label">${esc(ctx.t("cases.note"))}</span>
      <textarea class="ds-textarea" name="note" rows="2" maxlength="4000" required></textarea></label>
      <button class="ds-btn" type="submit">${esc(ctx.t(c.closed ? "cases.reopen_now" : "cases.close_now"))}</button></form></details>`
    : "";
  const problem = c.incident && !c.closed
    ? `<br><a href="#/monitoring/problem/${Number(c.incident)}" aria-label="${esc(ctx.t("cases.see_problem_named", { name: caseTitle(ctx, c) }))}">${esc(ctx.t("cases.see_problem"))}</a>`
    : "";
  // The person sees and changes the title before it becomes a task others read.
  const task = taskable && !c.closed
    ? `<br><a href="#/tasks?case=${esc(c.id)}" aria-label="${esc(ctx.t("cases.make_task_named", { name: caseTitle(ctx, c) }))}">${esc(ctx.t("cases.make_task"))}</a>`
    : "";
  return `<${tag} class="mvd-route" id="case-${esc(c.id)}" tabindex="-1">${state}<span class="mvd-route__body"><strong>${esc(ctx.t(`case.kind.${c.kind}`))}</strong>
    <span>${esc(subjectName(c.subject))}</span><br>${lastText(ctx, c.last)}
    <span class="ds-muted">${esc(ctx.t("cases.since", { date: formatDay(c.opened_at) }))}</span>${problem}${task}${close}</span></${tag}>`;
}

// The section for a list of cases; empty text when there are none to show.
export function casesSection(ctx, cases, { closable = false, taskable = false, id = "cases" } = {}) {
  if (cases === null) return "";
  const body = cases.length
    ? longList(ctx.t, "cases", cases.map((c) => caseRow(ctx, c, { closable, taskable })))
    : `<p class="ds-muted">${esc(ctx.t("cases.none"))}</p>`;
  return `<section aria-labelledby="${esc(id)}"><h2 id="${esc(id)}">${esc(ctx.t("cases.title"))}</h2>${body}</section>`;
}

// Forms to close or reopen: one request at a time; ``redraw`` draws the page again on success.
export function bindCaseClose(ctx, root, { redraw, status }) {
  for (const form of root.querySelectorAll("form[data-case]")) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (form.dataset.busy) return;
      const note = new FormData(form).get("note").trim();
      if (!note) return;
      const reopen = form.dataset.step === "reopen";
      form.dataset.busy = "1";
      try {
        await ctx.json(`${API}/${encodeURIComponent(form.dataset.case)}/${form.dataset.step}`, {
          method: "POST",
          body: JSON.stringify({ note }),
        });
        await redraw();
        status(ctx.t(reopen ? "cases.reopened" : "cases.closed_done"));
      } catch (error) {
        delete form.dataset.busy;
        if (error.signin) return ctx.signin?.();
        status(ctx.t(error.status !== 409 ? "cases.error.generic" : reopen ? "cases.error.reopen" : "cases.error.closed"));
      }
    });
  }
}
