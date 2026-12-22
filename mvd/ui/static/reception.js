// The Reception (docs/design/product.md section 4): what waits on you, then the estate, the
// agents and what happened recently. Composed here from the lists that exist: every block is
// read only with its right (a refused read is recorded), all at once, and fails on its own.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { MONITORING_ICONS, headline, stateIcon, stateWord, thingsOf } from "/static/monitoring.js";
import { machineState } from "/static/machines.js";
import { agentsOf, conciergeMissing, expiries, machineTrouble, recentChanges } from "/static/reception_model.js";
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
  if (wake.failures) return ctx.t("roles.wake.failing", { error: wake.last_error || "" });
  return ctx.t(`roles.wake.state.${wake.kind}`, { minutes: wake.every_minutes });
}

function agentsSection(ctx, [principals, wakes]) {
  const { t } = ctx;
  const agents = agentsOf(principals, wakes);
  const row = (a) => {
    const roles = a.roles ? a.roles.map((r) => r.name).join(", ") || t("reception.agents.no_role") : "";
    const seen = a.last_seen_at ? t("reception.agents.seen", { when: formatDateTime(a.last_seen_at) }) : t("reception.agents.never");
    return `<li class="mvd-estate__agent"><strong>${esc(a.name)}</strong>${roles ? ` <span>${esc(roles)}</span>` : ""}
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
    <span><strong>${esc(e.actor)}</strong> ${esc(what(e.action))}</span></li>`).join("")}</ol>`;
}

// Draws the page. ``me`` is GET /api/core/me; ``changed(count)`` hears how much waits, first
// and after every decision.
export async function showReception(ctx, me, changed) {
  const { main, t, json } = ctx;
  const shown = location.hash;
  const may = (action) => me.actions.includes(action);
  // One block: nothing without its right, its own message when it cannot be loaded.
  const block = async (action, name, load, draw, wrap = (html) => html) => {
    if (!may(action)) return "";
    try {
      return draw(ctx, await load());
    } catch (error) {
      if (error.signin) throw error;
      return wrap(`<p class="ds-callout ds-callout--warning">${esc(t(`reception.failed.${name}`))}</p>`);
    }
  };
  const item = (html) => `<li>${html}</li>`;
  await Promise.all(MONITORING_ICONS.map(ctx.loadIcon));
  const [lists, monitoring, machines, certificates, health, agents] = await Promise.all([
    loadWaiting(json, me),
    block("monitoring.status.read", "monitoring", () => json("/api/monitoring/status"), monitoringCard, item),
    block("system.machine.read", "machines", () => json("/api/system/machines"), machinesCard, item),
    block("system.certificate.read", "certificates", () => json("/api/system/certificates"), certificatesCard, item),
    block("ui.reception.read", "health", () => json("/api/ui/reception"), healthRows),
    block("core.principal.read", "agents", () => Promise.all([
      json("/api/core/principals"),
      may("core.wake.read") ? json("/api/core/wake").then((w) => w.options) : null,
    ]), agentsSection),
  ]);
  const waits = await waitingSection(ctx, lists, me);
  if (location.hash !== shown) return;
  const estate = `${monitoring}${machines}${certificates}`;
  main.innerHTML = `<h1>${esc(t("reception.title"))}</h1>
    <div class="mvd-reception">${waits}
    ${estate || health ? `<section aria-labelledby="reception-estate"><h2 id="reception-estate">${esc(t("nav.group.estate"))}</h2>
    ${estate ? `<ul class="mvd-estate">${estate}</ul>` : ""}${health}</section>` : ""}
    ${agents ? `<section aria-labelledby="reception-agents"><h2 id="reception-agents">${esc(t("reception.agents.title"))}</h2>${agents}</section>` : ""}
    ${may("core.audit.read") ? `<details class="mvd-mon-more" id="reception-recent"><summary>${esc(t("reception.recent.title"))}</summary><div></div></details>` : ""}</div>`;
  bindWaiting(ctx, main, lists, changed);
  changed(waitingCount(lists));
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
}
