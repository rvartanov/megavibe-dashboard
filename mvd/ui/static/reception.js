// The Reception (docs/design/product.md sections 4 and 5): what waits on you and the first set-up
// while it is not done (the set-up first when nothing waits), then the estate, the
// agents and what happened recently. Composed here from the lists that exist: every block is
// read only with its right (a refused read is recorded), all at once, and fails on its own.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { actorName } from "/static/actor.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { headline, thingsOf } from "/static/monitoring.js";
import { MONITORING_ICONS, stateIcon, stateWord } from "/static/monitoring_parts.js";
import { wakeErrorText } from "/static/access.js";
import { remembered } from "/static/account_menu.js";
import { machineState } from "/static/machines.js";
import { agentsOf, conciergeMissing, expiries, machineTrouble, recentChanges, setupShown, setupSteps } from "/static/reception_model.js";
import { bindUsedRules, usedRulesBlock } from "/static/requests.js";
import { bindWaiting, loadWaiting, waitingCount, waitingSection } from "/static/waiting.js";

const SHOWN = 5;

// One card of the estate: a state with its line, and by name only what is not as it should be.
function card(ctx, { id, href, title, state, line, exceptions = [] }) {
  const { t } = ctx;
  const more = exceptions.length - SHOWN;
  return `<li class="ds-card mvd-estate__card"><h3 id="estate-${id}"><a href="${href}">${esc(title)}</a></h3>
    <p class="mvd-estate__line">${stateIcon(ctx, state, "", true)}<span>${esc(line)}</span></p>
    ${exceptions.length ? `<ul aria-labelledby="estate-${id}">${exceptions.slice(0, SHOWN).map(([name, why]) => `<li><strong>${esc(name)}</strong> <span class="ds-muted">${esc(why)}</span></li>`).join("")}</ul>` : ""}
    ${more > 0 ? `<p class="ds-muted">${esc(t("reception.more", { count: more }))}</p>` : ""}</li>`;
}

function monitoringCard(ctx, report) {
  const { t } = ctx;
  const base = { id: "monitoring", href: "#/monitoring", title: t("domain.monitoring") };
  const things = thingsOf(report.tree || []);
  if (!report.configured || !things.length) return card(ctx, { ...base, state: "never", line: t("reception.monitoring.empty") });
  const head = headline(ctx, report, things);
  const wrong = things.filter((x) => !["healthy", "never"].includes(x.state));
  return card(ctx, {
    ...base,
    state: head.state,
    line: head.state === "healthy" && things.length > 1 ? t("reception.monitoring.ok", { count: things.length }) : head.text,
    exceptions: wrong.map((x) => [x.name, stateWord(ctx, x.state, x.pushOnly)]),
  });
}

function machinesCard(ctx, machines) {
  const { t } = ctx;
  const base = { id: "machines", href: "#/machines", title: t("system.machines.title") };
  if (!machines.length) return card(ctx, { ...base, state: "never", line: t("reception.machines.none") });
  const trouble = machineTrouble(machines, machineState);
  const line = trouble.length
    ? t("reception.machines.some", { ok: machines.length - trouble.length, count: machines.length })
    : t(machines.length === 1 ? "reception.machines.one" : "reception.machines.ok", { count: machines.length });
  return card(ctx, {
    ...base,
    state: trouble.some((m) => m.state !== "waiting") ? "degraded" : trouble.length ? "never" : "healthy",
    line,
    exceptions: trouble.map((m) => [m.name, t(m.state === "paused" ? "system.machine.paused" : `system.machine.state.${m.state}`)]),
  });
}

function certificatesCard(ctx, certificates) {
  const { t } = ctx;
  const { next, soon } = expiries(certificates);
  const until = (c) => t(c.days_left < 0 ? "reception.certificates.expired" : "reception.certificates.until", { date: formatDay(c.expires) });
  return card(ctx, {
    id: "certificates",
    href: "#/domains?tab=certificates",
    title: t("reception.certificates.title"),
    state: !next ? "never" : next.days_left < 0 ? "failed" : soon.length ? "degraded" : "healthy",
    line: !next ? t("reception.certificates.none")
      : soon.length ? t(soon.length === 1 ? "reception.certificates.soon_one" : "reception.certificates.soon", { count: soon.length })
        : t("reception.certificates.next", { domain: next.domain, date: formatDay(next.expires) }),
    exceptions: soon.map((c) => [c.domain, [until(c), c.machine].filter(Boolean).join(" · ")]),
  });
}

// The other parts of MVD, only when one of them is not well; Monitoring has its own card.
function healthRows(ctx, rows) {
  const tone = { warning: "warning", down: "danger" };
  const wrong = rows.filter((r) => r.status !== "ok" && r.domain !== "monitoring");
  if (!wrong.length) return "";
  return `<ul class="mvd-estate__health">${wrong.map((r) => `<li>${esc(ctx.t(r.label))}
    <span class="ds-status ds-status--${Object.hasOwn(tone, r.status) ? tone[r.status] : "info"}">${esc(ctx.t(`status.${r.status}`))}</span></li>`).join("")}</ul>`;
}

function wakeText(ctx, wake) {
  if (!wake) return "";
  if (wake.failures) return ctx.t("agents.wake.failing", { error: wakeErrorText(ctx, wake) });
  return ctx.t(`agents.wake.state.${wake.kind}`, { minutes: wake.every_minutes });
}

function agentsSection(ctx, [principals, wakes]) {
  const { t } = ctx;
  const agents = agentsOf(principals, wakes);
  const row = (a) => {
    const roles = a.roles ? a.roles.map((r) => r.name).join(", ") || t("reception.agents.no_role") : "";
    const seen = a.last_seen_at ? t("reception.agents.seen", { when: formatDateTime(a.last_seen_at) }) : t("reception.agents.never");
    return `<li class="mvd-estate__agent"><a href="#/agents/${esc(a.id)}"><strong>${esc(a.name)}</strong></a>${roles ? ` <span>${esc(roles)}</span>` : ""}
      <span class="ds-muted">${esc([seen, wakeText(ctx, a.wake)].filter(Boolean).join(" · "))}</span></li>`;
  };
  return `${conciergeMissing(principals) ? `<p class="ds-callout ds-callout--info">${esc(t("reception.agents.no_concierge"))}</p>` : ""}
    ${agents.length ? `<ul class="mvd-estate__agents">${agents.map(row).join("")}</ul>` : `<p>${esc(t("reception.agents.none"))}</p>`}`;
}

function recentList(ctx, entries) {
  const { t } = ctx;
  const changes = recentChanges(entries);
  if (!changes.length) return `<p class="ds-muted">${esc(t("reception.recent.none"))}</p>`;
  const what = (action) => (t(`action.${action}`) === `action.${action}` ? action : t(`action.${action}`));
  return `<ol class="mvd-mon-recent">${changes.map((e) => `<li><span class="ds-muted">${esc(formatDateTime(e.time))}</span>
    <span><strong>${esc(actorName(ctx, e.actor))}</strong> ${esc(what(e.action))}</span></li>`).join("")}</ol>`;
}

const HIDDEN_KEY = "mvd.setup.hidden";

function setupSection(ctx, steps) {
  const { t } = ctx;
  const shown = setupShown(steps, {
    hidden: remembered.get(HIDDEN_KEY) === "1",
    asked: new URLSearchParams(location.hash.split("?")[1] || "").has("setup"),
  });
  if (!shown) return "";
  const done = steps.filter((s) => s.done).length;
  const row = (s) => {
    const label = t(s.done ? "setup.done" : s.optional ? "setup.optional" : "setup.open");
    return `<li>${stateIcon(ctx, s.done ? "healthy" : s.optional ? "never" : "degraded", label)}
      <span><a href="${s.href}">${esc(t(`setup.${s.id}`))}</a>${s.done ? "" : ` <span class="ds-muted">${esc(t(`setup.${s.id}.why`))}</span>`}</span></li>`;
  };
  const finished = steps.every((s) => s.done || s.optional);
  // What is left to do shows; what is done folds away behind its count.
  const left = steps.filter((s) => !s.done);
  const ready = steps.filter((s) => s.done);
  return `<section class="ds-card mvd-setup" aria-labelledby="setup-title"><h2 id="setup-title">${esc(t("setup.title"))}</h2>
    <p class="ds-muted">${esc(t("setup.progress", { done, count: steps.length }))}</p>
    ${left.length ? `<ol>${left.map(row).join("")}</ol>` : ""}
    ${ready.length ? `<details class="mvd-mon-more"><summary>${esc(t("setup.done_steps", { count: ready.length }))}</summary><ul>${ready.map(row).join("")}</ul></details>` : ""}
    ${finished ? `<p class="mvd-form-actions"><button class="ds-btn" type="button" data-setup-hide>${esc(t("setup.hide"))}</button>
      <span class="ds-hint">${esc(t("setup.hide.hint"))}</span></p>` : ""}</section>`;
}

const checkCount = (tree) => tree.reduce((sum, node) => sum + node.checks.length + checkCount(node.children), 0);

// Draws the page. ``changed(count)`` hears how much waits, first
// and after every change. Resolves to what keeps the list up to date (live.js).
export async function showReception(ctx, changed) {
  const { main, t, json } = ctx;
  const shown = location.hash;
  const me = await json("/api/core/me");
  const may = (action) => me.actions.includes(action);
  // One list: undefined without its right, null when it cannot be loaded.
  const read = async (action, load) => {
    if (!may(action)) return undefined;
    try {
      return await load();
    } catch (error) {
      if (error.signin) throw error;
      return null;
    }
  };
  const draw = (name, data, html, wrap = (x) => x) => (data === undefined ? ""
    : data === null ? wrap(`<p class="ds-callout ds-callout--warning">${esc(t(`reception.failed.${name}`))}</p>`) : html(ctx, data));
  const item = (html) => `<li>${html}</li>`;
  const maintainer = "core.settings.read";
  await Promise.all(MONITORING_ICONS.map(ctx.loadIcon));
  const [lists, report, machineRows, certificateRows, healthOf, principals, wakes, topics, signIn] = await Promise.all([
    loadWaiting(json, me),
    read("monitoring.status.read", () => json("/api/monitoring/status")),
    read("system.machine.read", () => json("/api/system/machines")),
    read("system.certificate.read", () => json("/api/system/certificates")),
    read("ui.reception.read", () => json("/api/ui/reception")),
    read("core.principal.read", () => json("/api/core/principals")),
    read("core.wake.read", async () => (await json("/api/core/wake")).options),
    read(maintainer, async () => (await json("/api/core/settings/status")).topics),
    read(maintainer, () => json("/api/core/account/sign-in")),
  ]);
  const monitoring = draw("monitoring", report, monitoringCard, item);
  const machines = draw("machines", machineRows, machinesCard, item);
  const certificates = draw("certificates", certificateRows, certificatesCard, item);
  const health = draw("health", healthOf, healthRows);
  const agents = draw("agents", principals, (c, found) => agentsSection(c, [found, wakes || null]));
  const setup = may(maintainer) ? setupSection(ctx, setupSteps({
    signIn: signIn || null,
    topics: topics || null,
    machines: machineRows || null,
    checks: report ? checkCount(report.tree || []) : null,
    principals: principals || null,
  })) : "";
  const [waits, used] = await Promise.all([waitingSection(ctx), usedRulesBlock(ctx)]);
  if (location.hash !== shown) return;
  const estate = `${monitoring}${machines}${certificates}`;
  main.innerHTML = `<h1>${esc(t("reception.title"))}</h1>
    <div class="mvd-reception">${waitingCount(lists) ? `${waits}${used}${setup}` : `${setup}${waits}${used}`}
    ${estate || health ? `<section aria-labelledby="reception-estate"><h2 id="reception-estate">${esc(t("nav.group.estate"))}</h2>
    ${estate ? `<ul class="mvd-estate">${estate}</ul>` : ""}${health}</section>` : ""}
    ${agents ? `<section aria-labelledby="reception-agents"><h2 id="reception-agents">${esc(t("reception.agents.title"))}</h2>${agents}</section>` : ""}
    ${may("core.audit.read") ? `<details class="mvd-mon-more" id="reception-recent"><summary>${esc(t("reception.recent.title"))}</summary><div></div></details>` : ""}</div>`;
  const waiting = bindWaiting(ctx, main, lists, me, changed);
  bindUsedRules(ctx, main);
  main.querySelector("[data-setup-hide]")?.addEventListener("click", () => {
    remembered.set(HIDDEN_KEY, "1");
    main.querySelector(".mvd-setup").remove();
    main.querySelector("#waiting-title").focus({ preventScroll: true });
  });
  // Read when opened: most visits do not need it.
  main.querySelector("#reception-recent")?.addEventListener("toggle", async (event) => {
    if (!event.target.open) return;
    const box = event.target.querySelector("div");
    try {
      box.innerHTML = recentList(ctx, await json("/api/core/audit?limit=200"));
    } catch (error) {
      if (error.signin) return ctx.signin();
      box.innerHTML = `<p class="ds-callout ds-callout--warning">${esc(t("reception.failed.recent"))}</p>`;
    }
  });
  return waiting;
}
