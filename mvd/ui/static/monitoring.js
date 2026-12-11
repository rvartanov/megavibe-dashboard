// The Monitoring page: the status tree (network > machine > service), open incidents and a
// "run now" button for people who may run checks. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const RUN = "monitoring.check.run";
// One shape per state, so the state never rests on colour alone.
const ICON = { healthy: "circle-check", degraded: "triangle-alert", failed: "octagon-alert", unknown: "circle-help", stale: "clock" };

const stateOf = (check) => (check.stale ? "stale" : check.status);

// A quiet icon with an accessible name; the name is also the tooltip.
function stateIcon(ctx, state) {
  const name = ctx.t(`monitoring.state.${state}`);
  return `<span class="mvd-state mvd-state--${esc(state)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${ctx.icons.get(ICON[state]) || ""}</span>`;
}

const summaryOf = (ctx, check) => check.summary[ctx.i18n.locale] || check.summary.en || check.summary.nl || "";

function checkRow(ctx, check) {
  const state = stateOf(check);
  const when = check.observed_at ? formatDateTime(check.observed_at) : "";
  const meta = !check.measured
    ? ctx.t("monitoring.check.never")
    : check.stale
      ? ctx.t("monitoring.check.stale", { when })
      : ctx.t("monitoring.check.observed", { when });
  return `<li class="mvd-check">${stateIcon(ctx, state)}
    <span class="mvd-check__body"><strong>${esc(check.id)}</strong> <span class="ds-muted">${esc(ctx.t(`monitoring.type.${check.type}`))}</span>
    <span class="mvd-check__summary">${esc(summaryOf(ctx, check))}</span>
    <span class="ds-muted">${esc(meta)}</span></span></li>`;
}

// Problems are never inside a closed group: a node that is not healthy starts open.
function nodeRow(ctx, node) {
  const total = Object.values(node.counts).reduce((a, b) => a + b, 0);
  const bad = total - node.counts.healthy;
  const checks = node.checks.length ? `<ul class="mvd-checks">${node.checks.map((c) => checkRow(ctx, c)).join("")}</ul>` : "";
  const kids = node.children.length ? `<ul class="mvd-tree">${node.children.map((c) => nodeRow(ctx, c)).join("")}</ul>` : "";
  return `<li><details${node.status === "healthy" ? "" : " open"}>
    <summary>${stateIcon(ctx, node.status)}<strong>${esc(node.name)}</strong>
    <span class="ds-muted">${esc(ctx.t(`monitoring.kind.${node.kind}`))}</span>
    <span class="ds-muted">${esc(ctx.t("monitoring.node.counts", { bad, total }))}</span></summary>${checks}${kids}</details></li>`;
}

function incidentRow(ctx, incident) {
  const where = [incident.system_name, incident.check].filter(Boolean).join(" · ");
  return `<li class="ds-card mvd-incident">${stateIcon(ctx, incident.status)}
    <span><strong>${esc(ctx.t("monitoring.incident.number", { id: incident.id }))}</strong> ${esc(where)}<br>
    <span class="ds-muted">${esc(ctx.t("monitoring.incident.severity", { level: incident.severity }))} · ${esc(ctx.t("monitoring.incident.since", { when: formatDateTime(incident.opened_at) }))}</span></span></li>`;
}

function summaryCallout(ctx, report) {
  const total = Object.values(report.counts).reduce((a, b) => a + b, 0);
  const bad = total - report.counts.healthy;
  const tone = bad === 0 ? "success" : report.counts.failed ? "danger" : "warning";
  const state = report.status;
  const text = bad === 0 ? ctx.t("monitoring.summary.ok", { total }) : ctx.t("monitoring.summary.problems", { bad, total });
  return `<div class="ds-callout ds-callout--${tone}" role="status">${ctx.icons.get(ICON[state]) || ""}<div class="ds-callout__body"><p>${esc(text)}</p></div></div>`;
}

function render(ctx, report, canRun) {
  const { main, t } = ctx;
  if (!report.configured) {
    main.innerHTML = `<h1>${esc(t("domain.monitoring"))}</h1><p>${esc(t("monitoring.intro"))}</p>
      <p class="ds-callout ds-callout--info">${esc(t("monitoring.not_configured"))}</p>`;
    return;
  }
  const incidents = report.incidents.length
    ? `<ul class="mvd-incidents">${report.incidents.map((i) => incidentRow(ctx, i)).join("")}</ul>`
    : `<p>${esc(t("monitoring.incidents.none"))}</p>`;
  main.innerHTML = `<h1>${esc(t("domain.monitoring"))}</h1><p>${esc(t("monitoring.intro"))}</p>
    ${summaryCallout(ctx, report)}
    <p class="mvd-run"><span class="ds-muted">${esc(t("monitoring.updated", { when: formatDateTime(report.generated_at) }))}</span>
    ${canRun ? `<button class="ds-btn" type="button" id="monitoring-run">${esc(t("monitoring.run"))}</button>` : ""}</p>
    <p id="monitoring-status" role="status"></p>
    <h2>${esc(t("monitoring.incidents.title"))}</h2>${incidents}
    <h2>${esc(t("monitoring.tree"))}</h2><ul class="mvd-tree mvd-tree--root" aria-label="${esc(t("monitoring.tree"))}">${report.tree.map((n) => nodeRow(ctx, n)).join("")}</ul>`;
  main.querySelector("#monitoring-run")?.addEventListener("click", (event) => runNow(ctx, event.currentTarget, canRun));
}

async function runNow(ctx, button, canRun) {
  const status = ctx.main.querySelector("#monitoring-status");
  button.disabled = true;
  status.textContent = ctx.t("monitoring.run.busy");
  let message;
  try {
    const result = await ctx.json("/api/monitoring/checks/run", { method: "POST", body: "{}" });
    message = ctx.t("monitoring.run.done", { count: result.outcomes.length });
  } catch (error) {
    if (error.signin) return location.reload();
    message = ctx.t(error.status === 409 ? "monitoring.run.running" : "monitoring.run.failed");
  }
  await load(ctx, canRun);
  ctx.main.querySelector("#monitoring-status").textContent = message;
}

async function load(ctx, canRun) {
  try {
    render(ctx, await ctx.json("/api/monitoring/status"), canRun);
  } catch (error) {
    if (error.signin) throw error;
    const key = error.status === 503 ? "monitoring.registry_invalid" : "error.load";
    ctx.main.innerHTML = `<h1>${esc(ctx.t("domain.monitoring"))}</h1><p class="ds-callout ds-callout--danger" role="alert">${esc(ctx.t(key))}</p>`;
  }
}

// ctx: { main, t, i18n, json, icons (Map name -> svg), loadIcon }
export async function showMonitoring(ctx) {
  await Promise.all(Object.values(ICON).map(ctx.loadIcon));
  const me = await ctx.json("/api/core/me");
  await load(ctx, me.actions.includes(RUN));
}
