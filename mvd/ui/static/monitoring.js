// The Monitoring page for a person (plan step 1a, docs/design/monitoring.md): one sentence
// that says whether everything works, what does not work now and what is being done, then
// the things grouped as people know them (websites and services, machines, domain names).
// Tabs: Overview, Problems, Checks. Behind a tap: a thing (#/monitoring/thing/<id>) and a
// problem (#/monitoring/problem/<id>). The Checks tab and the pages that change what is watched
// are in monitoring_edit.js. Words for states, never colour alone. Plain ES module.
import { esc } from "/static/ds/js/nav.js";
import { moveTo } from "/static/leave.js";
import { inBackground } from "/static/live.js";
import { figurePage, notLoaded } from "/static/brand.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { EDIT_VIEWS, bindChecksTab, checksTab, editView } from "/static/monitoring_edit.js";
import {
  TASK_CREATE, TASK_READ, alertsHtml, assignButton, assignForm, bindAssign, loadAlerts, loadProblemTasks, takenText, taskList, tasksOf,
} from "/static/monitoring_act.js";
import {
  MONITORING_ICONS, PAGE, PUSH, SECTION, SECTIONS, checkNames, checkState, duration, placed, rank, stateBadge, stateIcon, stateWord, textOf, when, worstOf,
} from "/static/monitoring_parts.js";

const RUN = "monitoring.check.run";
const CLOSE = "monitoring.incident.close";
const CASES = "concierge.case.read";
const REGISTRY = "monitoring.registry.read";
const MANAGE = "monitoring.registry.manage";
const REFRESH_MS = 60000;
const RECENT_DAYS = 7;
const ID = /^[a-z0-9][a-z0-9._-]{0,62}$/;

// -- the tree as things ------------------------------------------------------------------------

// Every node with checks of its own is a thing; where it runs is its nearest machine above it.
export function thingsOf(tree) {
  const things = [];
  const go = (node, machine) => {
    const own = node.checks.map((c) => ({ ...c, state: checkState(c) }));
    if (own.length) {
      things.push({
        id: node.id,
        name: node.name,
        kind: node.kind,
        section: SECTION[node.kind] || "services",
        machine: node.kind === "machine" ? null : machine,
        checks: own.sort((a, b) => rank(a.state) - rank(b.state) || a.id.localeCompare(b.id)),
        state: worstOf(own.map((c) => c.state)),
        pushOnly: own.every((c) => PUSH.has(c.type)),
      });
    }
    const here = node.kind === "machine" ? node : machine;
    node.children.forEach((kid) => go(kid, here));
  };
  tree.forEach((n) => go(n, null));
  return things;
}

const byWorst = (a, b) => rank(a.state) - rank(b.state) || a.name.localeCompare(b.name);

// The machine of each system id, to fold the problems of services under a silent machine.
function machineOf(tree) {
  const map = new Map();
  const go = (node, machine) => {
    const here = node.kind === "machine" ? node.id : machine;
    map.set(node.id, here);
    node.children.forEach((kid) => go(kid, here));
  };
  tree.forEach((n) => go(n, null));
  return map;
}

// -- route -------------------------------------------------------------------------------------

function parseRoute() {
  const [path, query = ""] = location.hash.split("?");
  const params = new URLSearchParams(query);
  const parts = path.split("/").slice(2);
  const sel = params.get("sel") || "";
  if (sel && ID.test(sel)) return { view: "thing", id: sel, redirect: true };
  if (parts[0] === "thing" && ID.test(parts[1] || "")) return { view: "thing", id: parts[1] };
  if (parts[0] === "problem" && /^[1-9][0-9]{0,9}$/.test(parts[1] || "")) return { view: "problem", id: Number(parts[1]) };
  if (EDIT_VIEWS.has(parts[0]) && (parts[0] === "new" || ID.test(parts[1] || ""))) return { view: parts[0], id: parts[1] || "", params };
  const tab = params.get("tab");
  return { view: tab === "problems" || tab === "checks" ? tab : "overview" };
}

const onPage = (shown) => location.hash === shown;

// -- the overview -------------------------------------------------------------------------------

export function headline(ctx, report, things) {
  const t = ctx.t;
  const broken = things.filter((x) => x.state === "failed").length;
  const unknown = things.filter((x) => x.state === "unknown").length;
  const attention = things.filter((x) => x.state === "degraded").length;
  const never = things.filter((x) => x.state === "never").length;
  const parts = [];
  if (broken) parts.push(broken === 1 ? t("monitoring.head.broken_one") : t("monitoring.head.broken", { n: broken }));
  if (unknown) parts.push(unknown === 1 ? t("monitoring.head.unknown_one") : t("monitoring.head.unknown", { n: unknown }));
  if (attention) parts.push(attention === 1 ? t("monitoring.head.attention_one") : t("monitoring.head.attention", { n: attention }));
  const state = broken ? "failed" : unknown ? "unknown" : attention ? "degraded" : null;
  if (state) return { state, text: parts.join(" ") };
  if (things.length && things.every((x) => x.state === "paused")) return { state: "paused", text: pausedText(ctx, things) };
  if (never === things.length) return { state: "never", text: t("monitoring.head.not_yet") };
  if (never) return { state: "never", text: t("monitoring.head.some_not_yet", { n: never }) };
  if (report.runner_stopped) return { state: "unknown", text: t("monitoring.head.stopped") };
  return { state: "healthy", text: t("monitoring.head.ok") };
}

function pausedText(ctx, things) {
  const n = things.reduce((sum, x) => sum + x.checks.filter((c) => c.state === "paused").length, 0);
  return n ? ctx.t(n === 1 ? "monitoring.head.paused_one" : "monitoring.head.paused", { n }) : "";
}

const runButton = (ctx) => `<button class="ds-btn" type="button" id="monitoring-run">${esc(ctx.t("monitoring.run"))}</button>`;

function checkedText(ctx, report) {
  const last = report.last_checked_at || report.last_run_at;
  return last ? ctx.t("monitoring.last_checked", { when: when(ctx, last) }) : ctx.t("monitoring.never_checked");
}

// How fresh the page is, and the button to check by hand.
function runLine(ctx, report, canRun) {
  return `<p class="mvd-run"><span class="ds-muted">${esc(checkedText(ctx, report))}</span> ${canRun ? runButton(ctx) : ""}</p>`;
}

// A stopped automatic check makes everything below it old: it stays an alarm at the top, with
// how old and the button to check by hand in the same box.
function stoppedCallout(ctx, report, canRun) {
  const t = ctx.t;
  const text = report.last_run_at ? t("monitoring.stopped", { at: formatDateTime(report.last_run_at) }) : t("monitoring.stopped_never");
  return `<div class="ds-callout ds-callout--danger" role="alert"><div class="ds-callout__body"><p>${esc(text)}${canRun ? ` ${esc(t("monitoring.stopped_do"))}` : ""}</p>
    <p class="mvd-run"><span>${esc(checkedText(ctx, report))}</span> ${canRun ? runButton(ctx) : ""}</p></div></div>`;
}

// Said once, small: who hears of a problem when mail does not work, and where to change that.
function mailLine(ctx, report) {
  if (!report.mail || report.mail === "configured") return "";
  return `<p class="ds-muted">${esc(ctx.t(`monitoring.mail_page.${report.mail}`))} <a href="#/settings?card=mail">${esc(ctx.t("monitoring.mail_link"))}</a></p>`;
}

function caseFor(cases, incident) {
  if (!cases) return undefined;
  return cases.find((c) => c.kind === "monitoring.incident" && c.subject === `check:${incident.check}` && !c.closed) || null;
}

// Who is on a problem: the owner of its task, else the Concierge's last note, else nobody yet.
// Absent without the right to read cases.
function doingText(ctx, found, tasks) {
  const taken = takenText(ctx, tasks);
  if (taken) return taken;
  if (found === undefined) return "";
  if (found && found.last && found.last.source === "note" && found.last.note) return ctx.t("monitoring.doing.note", { note: found.last.note });
  if (found) return ctx.t("monitoring.doing.case");
  return ctx.t("monitoring.doing.nobody");
}

function problemRow(ctx, incident, folded, page) {
  const t = ctx.t;
  const title = t("monitoring.problem.title", { thing: incident.system_name || incident.system, state: stateWord(ctx, incident.status).toLowerCase() });
  const urgent = incident.severity === 1 ? `<span class="ds-status ds-status--danger">${esc(t("monitoring.urgent"))}</span>` : "";
  const reason = textOf(ctx, incident.summary);
  const found = caseFor(page.cases, incident);
  const doing = doingText(ctx, found, tasksOf(page.tasks, incident, found));
  const since = t("monitoring.since", { when: when(ctx, incident.first_bad_at || incident.opened_at) });
  // Problems of services on this machine stay reachable, each with its own link.
  const more = folded.length
    ? `<details class="mvd-mon-more"><summary>${esc(t("monitoring.problem.also", { n: folded.length }))}</summary>
      <ul class="mvd-mon-list">${folded.map((f) => problemRow(ctx, f, [], page)).join("")}</ul></details>`
    : "";
  return `<li><a class="mvd-mon-row" href="${PAGE}/problem/${incident.id}">${stateIcon(ctx, incident.status, "", true)}
    <span class="mvd-mon-row__body"><span class="mvd-mon-row__title"><strong>${esc(title)}</strong>${urgent}</span>
    ${reason ? `<span>${esc(reason)}</span>` : ""}
    <span class="ds-muted">${esc([since, incident.notified_at || incident.mail === "configured" ? mailText(ctx, incident) : "", doing].filter(Boolean).join(" · "))}</span></span></a>${more}</li>`;
}

// One row per cause: problems of services on a machine that itself has a problem fold under it.
function problemList(ctx, incidents, tree, page) {
  const machines = machineOf(tree);
  const open = [...incidents].sort((a, b) => a.severity - b.severity || a.opened_at.localeCompare(b.opened_at));
  // Only a machine that does not work takes its services' problems under it; a machine
  // that merely needs attention (a full disk) does not hide a broken website.
  const machineProblems = new Map(open.filter((i) => machines.get(i.system) === i.system && i.status === "failed").map((i) => [i.system, i]));
  const folded = new Map();
  const rows = [];
  for (const incident of open) {
    const machine = machines.get(incident.system);
    const host = machine && machine !== incident.system ? machineProblems.get(machine) : undefined;
    if (host) {
      if (!folded.has(host.id)) folded.set(host.id, []);
      folded.get(host.id).push(incident);
    } else rows.push(incident);
  }
  return `<ul class="mvd-mon-list">${rows.map((i) => problemRow(ctx, i, folded.get(i.id) || [], page)).join("")}</ul>`;
}

function thingRow(ctx, thing) {
  const t = ctx.t;
  const where = thing.machine ? t("monitoring.on", { machine: thing.machine.name }) : "";
  const reason = thing.state === "degraded" ? textOf(ctx, thing.checks[0].summary) : "";
  const line = [stateWord(ctx, thing.state, thing.pushOnly), reason, where].filter(Boolean).join(" · ");
  return `<li><a class="mvd-mon-row" href="${PAGE}/thing/${esc(thing.id)}">${stateIcon(ctx, thing.state, "", true)}
    <span class="mvd-mon-row__body"><strong>${esc(thing.name)}</strong><span class="ds-muted">${esc(line)}</span></span></a></li>`;
}

function section(ctx, key, things, collapseHealthy) {
  const t = ctx.t;
  if (!things.length) return "";
  const working = things.filter((x) => x.state === "healthy");
  const rest = things.filter((x) => x.state !== "healthy").sort(byWorst);
  const count = working.length === things.length
    ? t("monitoring.section.all", { n: things.length })
    : t("monitoring.section.some", { ok: working.length, n: things.length });
  const rows = rest.map((x) => thingRow(ctx, x)).join("");
  const healthyRows = working.sort(byWorst).map((x) => thingRow(ctx, x)).join("");
  const healthy = !working.length
    ? ""
    : collapseHealthy
      ? `<details class="mvd-mon-more"><summary>${esc(t("monitoring.section.working", { n: working.length }))}</summary><ul class="mvd-mon-list">${healthyRows}</ul></details>`
      : `<ul class="mvd-mon-list">${healthyRows}</ul>`;
  return `<section class="mvd-mon-section" aria-labelledby="mon-${key}"><h2 id="mon-${key}" class="mvd-mon-section__head">
    <span>${esc(t(`monitoring.section.${key}`))}</span><span class="ds-muted">${esc(count)}</span></h2>
    ${rows ? `<ul class="mvd-mon-list">${rows}</ul>` : ""}${healthy}</section>`;
}

function recentText(ctx, e) {
  const thing = e.system_name || e.system;
  if (e.event === "opened") return ctx.t("monitoring.recent.opened", { thing, state: stateWord(ctx, e.status).toLowerCase() });
  if (e.event === "recovered") return ctx.t("monitoring.recent.recovered", { thing });
  return ctx.t("monitoring.recent.closed", { thing });
}

function recent(ctx, events) {
  const t = ctx.t;
  const body = events.length
    ? `<ol class="mvd-mon-recent">${events.map((e) => `<li><span class="ds-muted">${esc(formatDateTime(e.at))}</span> ${esc(recentText(ctx, e))}</li>`).join("")}</ol>`
    : `<p class="ds-muted">${esc(t("monitoring.recent.none"))}</p>`;
  return `<details class="mvd-mon-more"><summary>${esc(t("monitoring.recent.title"))}</summary>${body}</details>`;
}

function tabs(ctx, view) {
  const t = ctx.t;
  const tab = (key, href) => `<a href="${href}"${view === key ? ' aria-current="page"' : ""}>${esc(t(`monitoring.tab.${key}`))}</a>`;
  return `<nav class="ds-tabs" aria-label="${esc(t("monitoring.tabs"))}">${tab("overview", PAGE)}${tab("problems", `${PAGE}?tab=problems`)}${tab("checks", `${PAGE}?tab=checks`)}</nav>`;
}

function overview(ctx, report, page) {
  const t = ctx.t;
  const things = thingsOf(report.tree);
  const head = headline(ctx, report, things);
  const problems = report.incidents.length
    ? `<section class="mvd-mon-section" aria-labelledby="mon-now"><h2 id="mon-now">${esc(t("monitoring.now"))}</h2>${problemList(ctx, report.incidents, report.tree, page)}</section>`
    : "";
  const sections = SECTIONS.map((key) => section(ctx, key, things.filter((x) => x.section === key), true)).join("");
  const muted = head.state === "healthy" ? `<p class="ds-muted">${esc(t("monitoring.head.ok_more", { checks: things.reduce((n, x) => n + x.checks.length, 0), things: things.length }))}</p>` : "";
  const paused = head.state === "paused" ? "" : pausedText(ctx, things);
  // Right below the button to check by hand, or a phone shows nothing after a tap on it.
  const said = `<p id="monitoring-status" role="status"></p>`;
  return `<p class="mvd-mon-head" role="status">${stateIcon(ctx, head.state, "", true)}<span>${esc(head.text)}</span></p>${muted}
    ${paused ? `<p class="ds-muted">${esc(paused)} <a href="${PAGE}?tab=checks">${esc(t("monitoring.tab.checks"))}</a></p>` : ""}
    ${report.runner_stopped ? `${stoppedCallout(ctx, report, page.canRun)}${said}` : ""}${problems}
    ${report.runner_stopped ? "" : `${runLine(ctx, report, page.canRun)}${said}`}${mailLine(ctx, report)}
    ${sections}${recent(ctx, report.timeline || [])}`;
}

// -- the problems tab ---------------------------------------------------------------------------

async function problemsTab(ctx, report, page) {
  const t = ctx.t;
  const closed = await ctx.json("/api/monitoring/incidents?state=closed&limit=100");
  const cutoff = Date.now() - RECENT_DAYS * 86400000;
  const solved = closed.filter((i) => i.closed_at && new Date(i.closed_at).getTime() >= cutoff);
  const open = report.incidents.length
    ? problemList(ctx, report.incidents, report.tree, page)
    : `<p>${esc(closed.length ? t("monitoring.problems.none_since", { day: formatDateTime(lastClosed(closed)).slice(0, 10) }) : t("monitoring.problems.never"))}</p>`;
  const solvedRows = solved.map((i) => `<li><a class="mvd-mon-row" href="${PAGE}/problem/${i.id}">${stateIcon(ctx, "healthy", t("monitoring.state.solved"))}
    <span class="mvd-mon-row__body"><strong>${esc(i.system_name || i.system)}</strong>
    <span class="ds-muted">${esc(endText(ctx, i))}</span></span></a></li>`).join("");
  return `<section class="mvd-mon-section" aria-labelledby="mon-open"><h2 id="mon-open">${esc(t("monitoring.now"))}</h2>${open}</section>
    ${solved.length ? `<section class="mvd-mon-section" aria-labelledby="mon-solved"><h2 id="mon-solved">${esc(t("monitoring.problems.solved"))}</h2><ul class="mvd-mon-list">${solvedRows}</ul></section>` : ""}`;
}

function lastClosed(closed) {
  return closed.map((i) => i.closed_at || i.opened_at).sort().pop();
}

function closer(who) {
  const plain = /^(?:person|agent|group):(\S+)$/.exec(who || "");
  return plain ? plain[1] : who || "?";
}

function endText(ctx, incident) {
  const after = duration(ctx, incident.opened_at, new Date(incident.closed_at).getTime());
  if (incident.closed_by === "monitoring") return ctx.t("monitoring.problem.solved", { at: formatDateTime(incident.closed_at), after });
  const text = ctx.t("monitoring.problem.closed_by", { at: formatDateTime(incident.closed_at), who: closer(incident.closed_by) });
  return incident.close_reason ? `${text} ${incident.close_reason}` : text;
}

// -- a thing ------------------------------------------------------------------------------------

function findThing(report, id) {
  return thingsOf(report.tree).find((x) => x.id === id) || null;
}

// When a usage limit starts again, if the service says so.
function resetText(ctx, check) {
  const at = check.facts && check.facts.resets_at;
  return typeof at === "string" && Date.parse(at) > Date.now() ? ctx.t("monitoring.check.resets", { at: formatDateTime(at) }) : "";
}

function checkLine(ctx, check, canManage, names, spoken) {
  const t = ctx.t;
  const paused = check.paused_until ? t("monitoring.paused_until", { at: formatDateTime(check.paused_until) }) : "";
  const reading = paused || (!check.measured
    ? t("monitoring.check.never")
    : [textOf(ctx, check.summary), resetText(ctx, check), check.observed_at ? formatDateTime(check.observed_at) : ""].filter(Boolean).map(placed).join(" · "));
  const change = canManage ? ` · <a href="${PAGE}/check/${esc(check.id)}" aria-label="${esc(t("monitoring.edit.change_named", { thing: spoken.get(check.id) }))}">${esc(t("monitoring.edit.change"))}</a>` : "";
  return `<li class="mvd-mon-check">${stateIcon(ctx, check.state)}<span class="mvd-mon-row__body"><strong>${esc(names.get(check.id))}</strong>
    <span class="ds-muted">${paused || !check.measured ? esc(reading) : reading}${change}</span>${check.link ? `
    <a href="${esc(check.link)}" rel="noopener noreferrer" target="_blank">${esc(t("monitoring.check.open", { thing: check.target }))}</a>` : ""}</span></li>`;
}

const dayLabel = (d) => `${d.day.slice(8, 10)}-${d.day.slice(5, 7)}-${d.day.slice(0, 4)}`;

function daysBlock(ctx, history) {
  const t = ctx.t;
  if (!history.first_measured_at) return `<p class="ds-muted">${esc(t("monitoring.history.none"))}</p>`;
  const since = new Date(`${history.first_measured_at}T00:00:00Z`);
  if (Date.now() - since.getTime() < RECENT_DAYS * 86400000) {
    return `<p class="ds-muted">${esc(t("monitoring.history.short", { day: dayLabel({ day: history.first_measured_at }) }))}</p>`;
  }
  // Days with any problem: down, or needing attention (a warning, a missing report).
  const bad = history.days.filter((d) => d.status === "failed" || d.status === "degraded");
  const bars = history.days.map((d) => `<span class="mvd-day mvd-day--${esc(d.status)}" title="${esc(dayLabel(d))}"></span>`).join("");
  const list = bad.length
    ? `<details class="mvd-mon-more"><summary>${esc(t(bad.length === 1 ? "monitoring.history.bad_day" : "monitoring.history.bad_days", { n: bad.length }))}</summary><ul>${[...bad].reverse().map((d) => `<li>${esc(dayLabel(d))}</li>`).join("")}</ul></details>`
    : "";
  return `<p>${esc(bad.length ? t("monitoring.history.days", { n: bad.length }) : t("monitoring.history.no_days"))}</p>
    <div class="mvd-days" role="img" aria-label="${esc(t("monitoring.history.days", { n: bad.length }))}">${bars}</div>${list}`;
}

function spark(ctx, history) {
  const points = history.response;
  if (points.length < 2) return "";
  const step = Math.max(1, Math.floor(points.length / 96));
  const buckets = [];
  for (let i = 0; i < points.length; i += step) buckets.push(Math.max(...points.slice(i, i + step).map((p) => p.ms)));
  const top = Math.max(...buckets) * 1.25 || 1;
  const w = 300;
  const h = 60;
  const y = (v) => (h - 2 - ((h - 4) * v) / top).toFixed(1);
  const line = buckets.map((v, i) => `${((w * i) / Math.max(1, buckets.length - 1)).toFixed(1)},${y(v)}`).join(" ");
  const label = ctx.t("monitoring.history.response", { ms: Math.round(points[points.length - 1].ms) });
  return `<h3>${esc(ctx.t("monitoring.history.response_title"))}</h3><p class="ds-muted">${esc(label)}</p>
    <svg class="mvd-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}"><polyline class="mvd-spark__line" points="${line}"></polyline></svg>`;
}

function allReadings(ctx, history) {
  if (!history.latest.length) return "";
  const rows = history.latest.map((r) => `<li>${stateIcon(ctx, r.status)} <span>${esc(formatDateTime(r.at))} · ${placed(textOf(ctx, r.summary))}</span></li>`).join("");
  return `<details class="mvd-mon-more"><summary>${esc(ctx.t("monitoring.history.all"))}</summary><ul class="mvd-mon-checks">${rows}</ul></details>`;
}

async function thingView(ctx, report, id, canManage) {
  const t = ctx.t;
  const thing = findThing(report, id);
  if (!thing) return `<p><a href="${PAGE}">${esc(t("monitoring.back"))}</a></p><h1>${esc(t("domain.monitoring"))}</h1><p class="ds-callout ds-callout--warning" role="alert">${esc(t("monitoring.unknown_thing"))}</p>`;
  const history = await ctx.json(`/api/monitoring/systems/${encodeURIComponent(id)}/history`);
  const open = report.incidents.find((i) => i.system === id);
  const callout = open
    ? `<div class="ds-callout ds-callout--danger"><div><p>${placed(textOf(ctx, open.summary))}</p><p>${esc(t("monitoring.since", { when: when(ctx, open.opened_at) }))} · <a href="${PAGE}/problem/${open.id}">${esc(t("monitoring.see_problem"))}</a></p></div></div>`
    : "";
  const where = thing.machine ? `<p class="ds-muted">${esc(t("monitoring.on", { machine: thing.machine.name }))}</p>` : "";
  const names = checkNames(ctx, thing.checks);
  const spoken = checkNames(ctx, thing.checks, false);
  return `<p><a href="${PAGE}">${esc(t("monitoring.back"))}</a></p>
    <h1>${esc(thing.name)}</h1><p>${stateBadge(ctx, thing.state, stateWord(ctx, thing.state, thing.pushOnly))}</p>${where}${callout}
    <h2>${esc(t("monitoring.thing.checks"))}</h2><ul class="mvd-mon-list">${thing.checks.map((c) => checkLine(ctx, c, canManage, names, spoken)).join("")}</ul>
    <h2>${esc(t("monitoring.history.title"))}</h2>${daysBlock(ctx, history)}${spark(ctx, history)}${allReadings(ctx, history)}`;
}

// -- a problem ----------------------------------------------------------------------------------

function mailText(ctx, incident) {
  const t = ctx.t;
  if (incident.notified_at) return t("monitoring.mail.sent", { at: formatDateTime(incident.notified_at) });
  // At severity 1 people always hear how it ended, up to half an hour later.
  if (incident.agents_first && incident.closed_at && incident.severity !== 1) return t("monitoring.mail.over_first");
  if (incident.agents_first) return t("monitoring.mail.agents_first");
  if (incident.unwanted) return t("monitoring.mail.unwanted");
  if (incident.mail === "missing") return t("monitoring.mail.missing");
  if (incident.mail === "broken") return t("monitoring.mail.broken");
  if (incident.held_until) return t("monitoring.mail.held", { at: formatDateTime(incident.held_until) });
  return t("monitoring.mail.waiting");
}

// Where to change it, when the alert only went by push because mail is not there.
function mailFix(ctx, incident) {
  if (incident.notified_at || incident.unwanted || !["missing", "broken"].includes(incident.mail)) return "";
  return ` <a href="#/settings?card=mail">${esc(ctx.t("monitoring.mail_link"))}</a>`;
}

function courseText(ctx, e) {
  return `${formatDateTime(e.at)} ${ctx.t(`monitoring.course.${e.event}`)}`;
}

async function problemView(ctx, page, id) {
  const t = ctx.t;
  const incident = await ctx.json(`/api/monitoring/incidents/${id}`);
  const open = !incident.closed_at;
  const thing = incident.system_name || incident.system;
  const title = open
    ? t("monitoring.problem.title", { thing, state: stateWord(ctx, incident.status).toLowerCase() })
    : t("monitoring.problem.title_closed", { thing });
  const urgent = incident.severity === 1 ? `<span class="ds-status ds-status--danger">${esc(t("monitoring.urgent"))}</span>` : "";
  const mailWorks = incident.mail === "configured";
  const urgency = mailWorks ? `<p class="ds-muted">${esc(t(`monitoring.urgency.${incident.severity === 1 ? "urgent" : "normal"}`))}</p>` : "";
  const found = open ? caseFor(page.cases, incident) : undefined;
  const tasks = tasksOf(page.tasks, incident, found);
  const doing = doingText(ctx, found, tasks);
  page.problem = { incident, found };
  // Asked once per visit: every look is a new question to GitHub.
  const atGithub = open && incident.type === "github";
  if (atGithub) page.alerts ||= { answer: null, asked: loadAlerts(ctx, id) };
  const alerts = atGithub
    ? `<h2>${esc(t("monitoring.alerts.title"))}</h2><div id="monitoring-alerts" aria-live="polite">${page.alerts.answer ? alertsHtml(ctx, page.alerts.answer) : `<p class="ds-muted">${esc(t("monitoring.alerts.busy"))}</p>`}</div>`
    : "";
  const link = incident.link
    ? `<p><a href="${esc(incident.link)}" rel="noopener noreferrer" target="_blank">${esc(t("monitoring.check.open", { thing: incident.target }))}</a></p>`
    : "";
  // One open task is enough: who it is for changes on the task itself.
  const assignable = page.canAssign && page.tasks && open && !tasks.some((task) => task.status !== "done");
  const rows = [
    [t("monitoring.problem.what"), placed(textOf(ctx, incident.summary))],
    [t("monitoring.problem.since"), esc(open ? when(ctx, incident.first_bad_at || incident.opened_at) : formatDateTime(incident.first_bad_at || incident.opened_at))],
    [t("monitoring.problem.reported"), `${esc(mailText(ctx, incident))}${mailFix(ctx, incident)}`],
  ];
  if (doing) rows.push([t("monitoring.problem.doing"), esc(doing)]);
  if (!open) rows.push([t("monitoring.problem.end"), esc(endText(ctx, incident))]);
  // Without mail nothing waits to be sent; the line "Reported" says how it went.
  const course = incident.course.filter((e) => e.event !== "mail_waiting" || incident.mail !== "missing");
  const happened = `<ol class="mvd-mon-recent">${course.map((e) => `<li>${esc(courseText(ctx, e))}</li>`).join("")}</ol>`;
  const buttons = [
    assignable ? assignButton(ctx) : "",
    page.canRun && open ? `<button class="ds-btn" type="button" data-check="${esc(incident.check)}" id="monitoring-run-one">${esc(t("monitoring.run_one"))}</button>` : "",
    page.canClose && open ? `<button class="ds-btn" type="button" id="monitoring-close-open" aria-expanded="false" aria-controls="monitoring-close">${esc(t("monitoring.close.open"))}</button>` : "",
  ].join(" ");
  const closeForm = page.canClose && open
    ? `<form class="ds-stack" id="monitoring-close" hidden><label class="ds-field"><span class="ds-label">${esc(t("monitoring.close.why"))}</span>
      <textarea class="ds-input" name="reason" required maxlength="500"></textarea></label>
      <p class="ds-muted">${esc(t("monitoring.close.note"))}</p><button class="ds-btn ds-btn--primary">${esc(t("monitoring.close.do"))}</button></form>`
    : "";
  return `<p><a href="${PAGE}?tab=problems">${esc(t("monitoring.back"))}</a></p>
    <h1>${esc(title)}</h1>${urgent}${urgency}
    <dl class="mvd-mon-facts">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>${link}
    <p class="mvd-run">${buttons}</p><p id="monitoring-status" role="status"></p>
    ${assignable ? assignForm(ctx, title, textOf(ctx, incident.summary)) : ""}${closeForm}${taskList(ctx, tasks)}${alerts}
    <h2>${esc(t("monitoring.problem.course"))}</h2>${happened}`;
}

// -- drawing and actions ------------------------------------------------------------------------

function say(ctx, text) {
  const box = ctx.main.querySelector("#monitoring-status");
  if (box) box.textContent = text;
}

async function runChecks(ctx, page, button, check) {
  button.disabled = true;
  say(ctx, ctx.t("monitoring.run.busy"));
  let message;
  try {
    const result = await ctx.json("/api/monitoring/checks/run", { method: "POST", body: JSON.stringify(check ? { check } : {}) });
    const count = result.outcomes.length;
    const broken = result.outcomes.filter((o) => o.status !== "healthy").length;
    message = !count
      ? ctx.t("monitoring.run.done_none")
      : ctx.t(broken ? "monitoring.run.done" : "monitoring.run.done_ok", { count, broken });
  } catch (error) {
    if (error.signin) return; // the sign-in page is there already
    message = ctx.t(error.status === 409 ? "monitoring.run.running" : error.status === 429 ? "monitoring.run.soon" : "monitoring.run.failed");
  }
  if (!onPage(page.shown)) return;
  page.alerts = null;
  await draw(ctx, page, false);
  say(ctx, message);
}

function bind(ctx, page) {
  const main = ctx.main;
  main.querySelector("#monitoring-run")?.addEventListener("click", (e) => runChecks(ctx, page, e.currentTarget, null));
  main.querySelector("#monitoring-run-one")?.addEventListener("click", (e) => runChecks(ctx, page, e.currentTarget, e.currentTarget.dataset.check));
  if (page.problem) {
    const done = async (text) => {
      if (!onPage(page.shown)) return;
      await draw(ctx, page, false);
      say(ctx, text);
    };
    bindAssign(ctx, page.problem, { done, say: (text) => say(ctx, text) });
  }
  const asked = page.alerts;
  if (asked && !asked.answer) {
    asked.asked.then((answer) => {
      asked.answer = answer;
      const box = onPage(page.shown) && page.alerts === asked && main.querySelector("#monitoring-alerts");
      if (box) box.innerHTML = alertsHtml(ctx, answer);
    });
  }
  const form = main.querySelector("#monitoring-close");
  main.querySelector("#monitoring-close-open")?.addEventListener("click", (e) => {
    form.hidden = !form.hidden;
    e.currentTarget.setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) form.querySelector("textarea").focus();
  });
  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const reason = new FormData(form).get("reason").trim();
    if (!reason) return;
    try {
      await ctx.json(`/api/monitoring/incidents/${page.route.id}/close`, { method: "POST", body: JSON.stringify({ reason }) });
      await draw(ctx, page, false);
      say(ctx, ctx.t("monitoring.close.done"));
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      say(ctx, ctx.t(error.status === 409 ? "monitoring.close.already" : "monitoring.close.failed"));
    }
  });
}

// ``person``: the context for the buttons, when the page itself only reads in the background.
async function draw(ctx, page, first, person = ctx) {
  const t = ctx.t;
  const { view } = page.route;
  // A problem page reads its own incident, which stays readable after its system left the
  // registry: it does not wait on the current status.
  let report = view === "problem" ? { configured: true, tree: [true] } : null;
  try {
    // Cases come fresh with every draw, so "who is on it" follows the Concierge.
    const status = report ? Promise.resolve(report) : ctx.json("/api/monitoring/status");
    [report, page.cases, page.tasks] = await Promise.all([status, loadCases(ctx, page.canCases), loadProblemTasks(ctx, page.canTasks)]);
  } catch (error) {
    if (error.signin) throw error;
    if (!onPage(page.shown)) return; // a form may be open by now
    const key = error.status === 503 ? "monitoring.registry_invalid" : "error.load";
    ctx.main.innerHTML = `<h1>${esc(t("domain.monitoring"))}</h1>${notLoaded(t, t(key))}`;
    return;
  }
  if (!onPage(page.shown)) return;
  const focus = focusKey(ctx.main);
  let body;
  if ((!report.configured || !report.tree.length) && view !== "checks") {
    const add = page.canManage ? `<p><a class="ds-btn ds-btn--primary" href="${PAGE}/new">${esc(t("monitoring.edit.add_first"))}</a></p>` : "";
    body = `<h1>${esc(t("domain.monitoring"))}</h1>${figurePage(`<p>${esc(t("monitoring.nothing"))}</p>${add}`)}`;
  } else if (view === "thing") {
    try {
      body = await thingView(ctx, report, page.route.id, page.canManage);
    } catch (error) {
      if (error.signin) throw error;
      body = `<p><a href="${PAGE}">${esc(t("monitoring.back"))}</a></p>${notLoaded(t)}`;
    }
  } else if (view === "problem") {
    try {
      body = await problemView(ctx, page, page.route.id);
    } catch (error) {
      if (error.signin) throw error;
      body = `<p><a href="${PAGE}">${esc(t("monitoring.back"))}</a></p><h1>${esc(t("domain.monitoring"))}</h1>${error.status === 404
        ? figurePage(`<p class="ds-callout ds-callout--warning" role="alert">${esc(t("monitoring.unknown_problem"))}</p>`) : notLoaded(t)}`;
    }
  } else {
    let inner;
    try {
      inner = view === "problems" ? await problemsTab(ctx, report, page) : view === "checks" ? await checksTab(ctx, report, page.canRegistry) : overview(ctx, report, page);
    } catch (error) {
      if (error.signin) throw error;
      inner = notLoaded(t);
    }
    body = `<h1>${esc(t("domain.monitoring"))}</h1>${tabs(ctx, view)}${inner}`;
  }
  if (!onPage(page.shown)) return;
  // The status sentence is announced only when it changed, not on every refresh.
  const before = ctx.main.querySelector(".mvd-mon-head")?.textContent;
  const opened = openDetails(ctx.main);
  ctx.main.innerHTML = body;
  reopenDetails(ctx.main, opened);
  const head = ctx.main.querySelector(".mvd-mon-head");
  if (head && !first && head.textContent === before) head.removeAttribute("role");
  bind(person, page);
  if (view === "checks") bindChecksTab(person, () => draw(person, page, false));
  restoreFocus(ctx.main, focus);
}

// A refresh redraws the page; folded lists a person opened stay open (by their summary text).
function openDetails(main) {
  return new Set([...main.querySelectorAll("details[open] > summary")].map((x) => x.textContent));
}

function reopenDetails(main, opened) {
  for (const summary of main.querySelectorAll("details > summary")) {
    if (opened.has(summary.textContent)) summary.parentElement.open = true;
  }
}

// A refresh redraws the page; keep a keyboard user on the control they were on.
function focusKey(main) {
  const el = document.activeElement;
  if (!el || el === document.body || !main.contains(el)) return null;
  if (el.id) return `#${CSS.escape(el.id)}`;
  const href = el.getAttribute("href");
  return href ? `a[href="${CSS.escape(href)}"]` : null;
}

function restoreFocus(main, key) {
  if (key) main.querySelector(key)?.focus({ preventScroll: true });
}

async function loadCases(ctx, allowed) {
  if (!allowed) return undefined;
  try {
    return (await ctx.json("/api/concierge/cases")).cases;
  } catch (error) {
    if (error.signin) throw error;
    return undefined;
  }
}

let timer = null;

// ctx: { main, t, i18n, json, icons (Map name -> svg), loadIcon }
export async function showMonitoring(ctx) {
  const route = parseRoute();
  if (route.redirect) {
    moveTo(`${PAGE}/thing/${route.id}`);
    return;
  }
  await Promise.all(MONITORING_ICONS.map(ctx.loadIcon));
  if (EDIT_VIEWS.has(route.view)) {
    clearInterval(timer);
    await editView(ctx, route, location.hash);
    return;
  }
  const me = await ctx.json("/api/core/me");
  const page = {
    route,
    shown: location.hash,
    canRun: me.actions.includes(RUN),
    canClose: me.actions.includes(CLOSE),
    canCases: me.actions.includes(CASES),
    canRegistry: me.actions.includes(REGISTRY),
    canManage: me.actions.includes(MANAGE),
    canTasks: me.actions.includes(TASK_READ),
    canAssign: me.actions.includes(TASK_CREATE) && me.actions.includes(TASK_READ),
    cases: undefined,
    tasks: undefined,
    problem: null,
    alerts: null,
  };
  await draw(ctx, page, true);
  // Fresh every minute while the page is open and in view; not while a form is open.
  clearInterval(timer);
  timer = setInterval(() => {
    if (location.hash !== page.shown) return clearInterval(timer);
    if (document.visibilityState !== "visible") return;
    if (ctx.main.querySelector("#monitoring-close:not([hidden]), #monitoring-assign:not([hidden])")) return;
    // Nor over what an import just said.
    if (ctx.main.querySelector("#monitoring-import-said:not([hidden])")) return;
    draw({ ...ctx, json: inBackground(ctx.json) }, page, false, ctx).then(() => { if (location.hash === page.shown) ctx.fresh(); }).catch(() => {});
  }, REFRESH_MS);
}
