// The Monitoring page, in the Argos page design: a summary row, tiles per network > machine >
// service, open incidents and a 7-day timeline, and the history of the chosen system (uptime
// per day over 90 days, a day of response times, the latest measurements). A tile is a link
// (#/monitoring?sel=<id>); without a choice the worst system opens. Plain ES module.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const RUN = "monitoring.check.run";
const PAGE = "#/monitoring";
const REFRESH_MS = 60000;
const ORDER = ["failed", "unknown", "degraded", "healthy"];
const SEL = /^[a-z0-9][a-z0-9._-]{0,62}$/;
// One shape per state, so the state never rests on colour alone.
const ICON = { healthy: "circle-check", degraded: "triangle-alert", failed: "octagon-alert", unknown: "circle-help", stale: "clock" };

const stateOf = (check) => (check.stale ? "stale" : check.status);
const checksText = (ctx, n) => (n === 1 ? ctx.t("monitoring.tile.check_one") : ctx.t("monitoring.tile.checks", { n }));
const total = (counts) => Object.values(counts).reduce((a, b) => a + b, 0);
const notOk = (counts) => total(counts) - (counts.healthy || 0);
const summaryOf = (ctx, item) => item.summary[ctx.i18n.locale] || item.summary.en || item.summary.nl || "";

function selected() {
  const sel = new URLSearchParams(location.hash.split("?")[1] || "").get("sel") || "";
  return SEL.test(sel) ? sel : "";
}

const onPage = () => location.hash === PAGE || location.hash.startsWith(`${PAGE}?`);

// A quiet icon with an accessible name; the name is also the tooltip.
function stateIcon(ctx, state) {
  const name = ctx.t(`monitoring.state.${state}`);
  return `<span class="mvd-state mvd-state--${esc(state)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${ctx.icons.get(ICON[state]) || ""}</span>`;
}

// Icon and word together, for a heading or a tile.
function stateBadge(ctx, state) {
  return `<span class="mvd-badge mvd-badge--${esc(state)}">${ctx.icons.get(ICON[state]) || ""}${esc(ctx.t(`monitoring.state.${state}`))}</span>`;
}

const countText = (ctx, counts) => {
  const bad = notOk(counts);
  return bad === 0 ? ctx.t("monitoring.count.ok", { total: total(counts) }) : ctx.t("monitoring.node.counts", { bad, total: total(counts) });
};

function walk(tree, visit) {
  const go = (node) => { visit(node); node.children.forEach(go); };
  tree.forEach(go);
}

// The system whose own checks are worst, to open when nothing is chosen.
function firstProblem(tree) {
  let best = null;
  walk(tree, (node) => {
    if (!node.checks.some((c) => c.status !== "healthy")) return;
    const key = [ORDER.indexOf(node.status), node.id];
    if (!best || key[0] < best[0] || (key[0] === best[0] && key[1] < best[1])) best = key;
  });
  return best ? best[1] : "";
}

function findNode(tree, id) {
  let found = null;
  walk(tree, (node) => { if (node.id === id) found = node; });
  return found;
}

function tile(ctx, node, sel, label) {
  const current = node.id === sel ? ' aria-current="true"' : "";
  return `<a class="mvd-tile mvd-tile--${esc(node.status)}" href="${PAGE}?sel=${esc(node.id)}"${current}>
    <span class="mvd-tile__name">${esc(label || node.name)}</span>
    <span class="mvd-tile__state">${stateBadge(ctx, node.status)}<span class="ds-muted">${esc(checksText(ctx, total(node.counts)))}</span></span></a>`;
}

function group(ctx, title, counts, status, tiles) {
  return `<div class="mvd-group"><h4 class="mvd-group__head">${stateIcon(ctx, status)}<span class="mvd-group__name">${esc(title)}</span>
    <span class="ds-muted">${esc(countText(ctx, counts))}</span></h4><div class="mvd-tiles">${tiles.join("")}</div></div>`;
}

function network(ctx, net, sel) {
  const groups = [];
  const loose = new Map();
  if (net.checks.length) loose.set("network", [net]);
  for (const child of net.children) {
    if (child.children.length) {
      const tiles = child.checks.length ? [tile(ctx, child, sel, ctx.t("monitoring.group.all_on", { name: child.name }))] : [];
      // Every system below the machine gets a tile, however deep it sits.
      const below = [];
      walk(child.children, (k) => below.push(k));
      tiles.push(...below.map((k) => tile(ctx, k, sel)));
      groups.push(group(ctx, child.name, child.counts, child.status, tiles));
    } else {
      if (!loose.has(child.kind)) loose.set(child.kind, []);
      loose.get(child.kind).push(child);
    }
  }
  for (const [kind, nodes] of loose) {
    const counts = {};
    for (const n of nodes) for (const [s, c] of Object.entries(n.counts)) counts[s] = (counts[s] || 0) + c;
    const worst = nodes.map((n) => n.status).sort((a, b) => ORDER.indexOf(a) - ORDER.indexOf(b))[0];
    groups.push(group(ctx, ctx.t(`monitoring.group.${kind}`), counts, worst, nodes.map((n) => tile(ctx, n, sel))));
  }
  return `<section class="mvd-net ds-card"><h3 class="mvd-net__head">${stateBadge(ctx, net.status)}<span class="mvd-group__name">${esc(net.name)}</span>
    <span class="ds-muted">${esc(countText(ctx, net.counts))}</span></h3>${groups.join("")}</section>`;
}

function incidentRow(ctx, incident) {
  const where = [incident.system_name, incident.check].filter(Boolean).join(" · ");
  return `<li class="mvd-incident">${stateIcon(ctx, incident.status)}
    <span><strong>${esc(ctx.t("monitoring.incident.number", { id: incident.id }))}</strong> ${esc(where)}<br>
    <span class="ds-muted">${esc(ctx.t("monitoring.incident.severity", { level: incident.severity }))} · ${esc(ctx.t("monitoring.incident.since", { when: formatDateTime(incident.opened_at) }))}</span></span></li>`;
}

function timelineText(ctx, e) {
  if (e.event === "opened") return ctx.t("monitoring.timeline.opened", { check: e.check, state: ctx.t(`monitoring.state.${e.status}`).toLowerCase() });
  return ctx.t(e.event === "recovered" ? "monitoring.timeline.recovered" : "monitoring.timeline.closed", { check: e.check });
}

function timeline(ctx, events) {
  if (!events.length) return `<p class="ds-muted">${esc(ctx.t("monitoring.timeline.none"))}</p>`;
  return `<ol class="mvd-timeline">${events.map((e) => {
    // A closing by hand is no recovery and carries no state.
    const icon = e.status ? stateIcon(ctx, e.status) : "";
    return `<li><span class="ds-muted">${esc(formatDateTime(e.at))}</span><span>${icon} ${esc(timelineText(ctx, e))}</span></li>`;
  }).join("")}</ol>`;
}

function checkRow(ctx, check) {
  const state = stateOf(check);
  const when = check.observed_at ? formatDateTime(check.observed_at) : "";
  const meta = !check.measured ? ctx.t("monitoring.check.never") : check.stale ? ctx.t("monitoring.check.stale", { when }) : ctx.t("monitoring.check.observed", { when });
  return `<li class="mvd-check">${stateIcon(ctx, state)}
    <span class="mvd-check__body"><strong>${esc(check.id)}</strong> <span class="ds-muted">${esc(ctx.t(`monitoring.type.${check.type}`))}</span>
    <span class="mvd-check__summary">${esc(summaryOf(ctx, check))}</span>
    <span class="ds-muted">${esc(meta)}</span></span></li>`;
}

const dayText = (ctx, d) => {
  const day = `${d.day.slice(8, 10)}-${d.day.slice(5, 7)}-${d.day.slice(0, 4)}`;
  return d.status === "none" ? ctx.t("monitoring.detail.day_none", { day }) : ctx.t("monitoring.detail.day", { day, failed: d.failed, measured: d.measured });
};

// The bars are a picture; the days with a problem are also a list, for keyboard and screen reader.
function problemDays(ctx, days) {
  const bad = days.filter((d) => d.status === "failed" || d.status === "degraded").reverse();
  if (!bad.length) return `<p class="ds-muted mvd-hint">${esc(ctx.t("monitoring.detail.problem_days_none"))}</p>`;
  return `<details class="mvd-hint"><summary>${esc(ctx.t("monitoring.detail.problem_days", { n: bad.length }))}</summary>
    <ul class="mvd-problem-days">${bad.map((d) => `<li>${stateIcon(ctx, d.status)} ${esc(dayText(ctx, d))}</li>`).join("")}</ul></details>`;
}

function spark(ctx, history) {
  const points = history.response;
  if (!points.length) return `<p class="ds-muted">${esc(ctx.t("monitoring.detail.response_none"))}</p>`;
  const step = Math.max(1, Math.floor(points.length / 96));
  const buckets = [];
  for (let i = 0; i < points.length; i += step) buckets.push(Math.max(...points.slice(i, i + step).map((p) => p.ms)));
  const highest = Math.max(...buckets);
  const top = highest * 1.25 || 1;
  const slow = history.slow_ms;
  const w = 300;
  const h = 60;
  const y = (v) => (h - 2 - ((h - 4) * v) / top).toFixed(1);
  const line = buckets.map((v, i) => `${((w * i) / Math.max(1, buckets.length - 1)).toFixed(1)},${y(v)}`).join(" ");
  const showSlow = slow !== null && slow <= top;
  const label = ctx.t("monitoring.detail.response_label", { ms: Math.round(highest) });
  return `<div class="mvd-metric__head"><span>${esc(ctx.t("monitoring.detail.response", { check: history.response_check }))}</span>
    <strong>${esc(ctx.t("monitoring.detail.response_now", { ms: Math.round(points[points.length - 1].ms) }))}</strong></div>
    <svg class="mvd-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}">
    ${showSlow ? `<line class="mvd-spark__slow" x1="0" x2="${w}" y1="${y(slow)}" y2="${y(slow)}"></line>` : ""}
    <polyline class="mvd-spark__line" points="${line}"></polyline></svg>
    <p class="ds-muted mvd-hint">${esc(ctx.t(showSlow ? "monitoring.detail.slow_line" : "monitoring.detail.slow_far", { ms: slow }))}</p>`;
}

function detail(ctx, history, node, names) {
  const t = ctx.t;
  const uptime = history.uptime === null ? t("monitoring.detail.no_uptime") : `${new Intl.NumberFormat(ctx.i18n.locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(history.uptime)}%`;
  const failedDays = history.days.filter((d) => d.status === "failed").length;
  const bars = history.days.map((d) => `<span class="mvd-day mvd-day--${esc(d.status)}" title="${esc(dayText(ctx, d))}"></span>`).join("");
  const rows = history.latest.map((r) => `<tr><td>${esc(formatDateTime(r.at))}</td><td>${esc(r.check)}</td><td>${stateIcon(ctx, r.status)} ${esc(t(`monitoring.state.${r.status}`))}</td><td>${esc(summaryOf(ctx, r))}</td></tr>`).join("");
  const table = rows
    ? `<div class="mvd-scroll"><table class="mvd-latest"><caption>${esc(t("monitoring.detail.latest"))}</caption>
      <thead><tr><th>${esc(t("monitoring.detail.col.time"))}</th><th>${esc(t("monitoring.detail.col.check"))}</th><th>${esc(t("monitoring.detail.col.status"))}</th><th>${esc(t("monitoring.detail.col.outcome"))}</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`
    : `<p class="ds-muted">${esc(t("monitoring.detail.latest_none"))}</p>`;
  const where = names.get(history.parent || "") || "";
  const checks = node && node.checks.length ? `<h3>${esc(t("monitoring.detail.checks"))}</h3><ul class="mvd-checks">${node.checks.map((c) => checkRow(ctx, c)).join("")}</ul>` : "";
  return `<div class="mvd-detail__head"><h2 id="monitoring-detail-h">${esc(history.name)}</h2>${node ? stateBadge(ctx, node.status) : ""}
    <span class="ds-muted">${esc(checksText(ctx, history.checks.length))}${where ? ` · ${esc(where)}` : ""}</span></div>
    <div class="mvd-metrics"><div class="mvd-metric mvd-metric--wide">
    <div class="mvd-metric__head"><span>${esc(t("monitoring.detail.uptime"))}</span><strong>${esc(uptime)}</strong></div>
    <div class="mvd-days" role="img" aria-label="${esc(t("monitoring.detail.days_label", { failed: failedDays }))}">${bars}</div>
    <div class="mvd-days__axis ds-muted"><span>${esc(t("monitoring.detail.days_back"))}</span><span>${esc(t("monitoring.detail.today"))}</span></div>
    ${problemDays(ctx, history.days)}
    <p class="ds-muted mvd-hint">${esc(t("monitoring.detail.legend"))}</p></div>
    <div class="mvd-metric">${spark(ctx, history)}</div></div>${table}${checks}`;
}

function render(ctx, report, canRun, sel) {
  const { main, t } = ctx;
  if (!report.configured) {
    main.innerHTML = `<h1>${esc(t("domain.monitoring"))}</h1><p>${esc(t("monitoring.intro"))}</p>
      <p class="ds-callout ds-callout--info">${esc(t("monitoring.not_configured"))}</p>`;
    return;
  }
  const c = report.counts;
  const kpis = [["healthy", c.healthy], ["degraded", c.degraded], ["failed", c.failed], ["unknown", c.unknown], ["open", report.incidents.length]]
    .map(([k, n]) => `<div class="mvd-kpi${n ? ` mvd-kpi--${k}` : ""}"><span class="mvd-kpi__label">${esc(t(`monitoring.kpi.${k}`))}</span><span class="mvd-kpi__value">${n}</span></div>`).join("");
  const bad = notOk(c);
  const head = bad === 0 ? t("monitoring.summary.ok", { total: total(c) }) : t("monitoring.summary.problems", { bad, total: total(c) });
  const incidents = report.incidents.length
    ? `<ul class="mvd-incidents">${report.incidents.map((i) => incidentRow(ctx, i)).join("")}</ul>`
    : `<p class="ds-muted">${esc(t("monitoring.incidents.none"))}</p>`;
  main.innerHTML = `<h1>${esc(t("domain.monitoring"))}</h1>
    <p class="mvd-monitoring__status" role="status">${stateBadge(ctx, report.status)} ${esc(head)}</p>
    <p class="mvd-run"><span class="ds-muted">${esc(t("monitoring.updated", { when: formatDateTime(report.generated_at) }))}</span>
    ${canRun ? `<button class="ds-btn" type="button" id="monitoring-run">${esc(t("monitoring.run"))}</button>` : ""}</p>
    <p id="monitoring-status" role="status"></p>
    <section class="mvd-kpis" aria-label="${esc(t("monitoring.kpi.label"))}">${kpis}</section>
    <div class="mvd-cols"><section class="mvd-treecol" aria-labelledby="monitoring-tree-h">
    <h2 id="monitoring-tree-h">${esc(t("monitoring.tree.title"))}</h2>${report.tree.map((n) => network(ctx, n, sel)).join("")}</section>
    <aside class="mvd-side" aria-labelledby="monitoring-incidents-h"><h2 id="monitoring-incidents-h">${esc(t("monitoring.incidents.title"))}</h2>${incidents}
    <div class="ds-card"><h3>${esc(t("monitoring.timeline.title"))}</h3>${timeline(ctx, report.timeline || [])}</div></aside></div>
    <section id="monitoring-detail" class="mvd-detail ds-card" aria-labelledby="monitoring-detail-h"><h2 id="monitoring-detail-h">${esc(t("monitoring.detail.title"))}</h2>
    <p class="ds-muted">${esc(t(sel ? "monitoring.detail.loading" : "monitoring.detail.choose"))}</p></section>`;
  main.querySelector("#monitoring-run")?.addEventListener("click", (event) => runNow(ctx, event.currentTarget, canRun));
}

async function showDetail(ctx, report, sel, chosen) {
  const box = ctx.main.querySelector("#monitoring-detail");
  if (!box || !sel) return;
  try {
    const history = await ctx.json(`/api/monitoring/systems/${encodeURIComponent(sel)}/history`);
    if (!onPage() || !box.isConnected) return;
    const names = new Map();
    walk(report.tree, (n) => names.set(n.id, n.name));
    box.innerHTML = detail(ctx, history, findNode(report.tree, sel), names);
    if (chosen) box.scrollIntoView({ block: "start" });
  } catch (error) {
    if (error.signin) return location.reload();
    if (!box.isConnected) return;
    box.innerHTML = `<h2 id="monitoring-detail-h">${esc(ctx.t("monitoring.detail.title"))}</h2><p class="ds-callout ds-callout--danger" role="alert">${esc(ctx.t(error.status === 404 ? "monitoring.detail.unknown" : "error.load"))}</p>`;
  }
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
  if (!onPage()) return;
  await load(ctx, canRun, false);
  const now = ctx.main.querySelector("#monitoring-status");
  if (now) now.textContent = message;
}

async function load(ctx, canRun, scroll) {
  let report;
  try {
    report = await ctx.json("/api/monitoring/status");
  } catch (error) {
    if (error.signin) throw error;
    const key = error.status === 503 ? "monitoring.registry_invalid" : "error.load";
    ctx.main.innerHTML = `<h1>${esc(ctx.t("domain.monitoring"))}</h1><p class="ds-callout ds-callout--danger" role="alert">${esc(ctx.t(key))}</p>`;
    return;
  }
  if (!onPage()) return;
  const chosen = selected();
  const sel = chosen || (report.configured ? firstProblem(report.tree) : "");
  const focus = focusKey(ctx.main);
  render(ctx, report, canRun, sel);
  restoreFocus(ctx.main, focus);
  if (report.configured) await showDetail(ctx, report, sel, scroll && Boolean(chosen));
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

let timer = null;

// ctx: { main, t, i18n, json, icons (Map name -> svg), loadIcon }
export async function showMonitoring(ctx) {
  await Promise.all(Object.values(ICON).map(ctx.loadIcon));
  const me = await ctx.json("/api/core/me");
  const canRun = me.actions.includes(RUN);
  await load(ctx, canRun, true);
  // Like the Argos page: fresh every minute while the page is open and in view.
  clearInterval(timer);
  const shown = location.hash;
  timer = setInterval(() => {
    if (location.hash !== shown) return clearInterval(timer);
    if (document.visibilityState !== "visible") return;
    load(ctx, canRun, false).catch(() => {});
  }, REFRESH_MS);
}
