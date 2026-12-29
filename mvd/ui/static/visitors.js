// The Visitors page (issue #63): how many people come to every public site, where from and what
// they read. Only totals per day; MVD knows nothing about one visitor.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { formatClock, formatDay, formatNumber } from "/static/ds/js/i18n.js";
import { esc } from "/static/ds/js/nav.js";

const API = "/api/monitoring/visitors";
const PAGE = "#/visitors";
const PERIODS = [7, 30, 90, 365];
// Longer than this a line per day says nothing any more, so it shows weeks.
const MOST_POINTS = 120;
const SHOWN = 8;
const MAIN_LISTS = ["page", "download", "source", "country", "device", "browser"];
const DAY = /^\d{4}-\d{2}-\d{2}$/;

const number = (ctx, n) => formatNumber(ctx.i18n.locale, n);
// A day has no time zone; noon keeps it the same day everywhere.
const dayText = (day) => formatDay(new Date(`${day}T12:00:00`));
const count = (ctx, key, n) => ctx.t(`${key}.${n === 1 ? "one" : "many"}`, { count: number(ctx, n) });

/** Points of a line in a box of w by h, from zero up. Exported for the tests. */
export function linePoints(values, w, h) {
  const top = Math.max(1, ...values);
  const step = w / Math.max(1, values.length - 1);
  return values.map((v, i) => `${(i * step).toFixed(1)},${(h - 2 - ((h - 4) * v) / top).toFixed(1)}`).join(" ");
}

/** The days, or whole weeks from the end back when there are many. Exported for the tests. */
export function pointsOf(days) {
  if (days.length <= MOST_POINTS) return days;
  const weeks = [];
  for (let end = days.length; end >= 7; end -= 7) {
    const week = days.slice(end - 7, end);
    const sum = (name) => week.reduce((total, d) => total + d[name], 0);
    weeks.unshift({ day: week[0].day, visitors: sum("visitors"), views: sum("views"), downloads: sum("downloads") });
  }
  return weeks;
}

/** What the address asks for: a site, and a number of days or a first and last day. */
export function wanted(hash) {
  const [path, query = ""] = hash.replace(/^#\/visitors\/?/, "").split("?");
  const params = new URLSearchParams(query);
  const start = params.get("from") || "";
  const end = params.get("to") || "";
  const days = PERIODS.includes(Number(params.get("days"))) ? Number(params.get("days")) : 30;
  let site = "";
  try { site = decodeURIComponent(path); } catch { /* not an address of ours */ }
  return { site, days, ...(DAY.test(start) && DAY.test(end) && start <= end ? { start, end } : {}) };
}

const svgLine = (values, label, w, h) => `<svg class="mvd-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="${esc(label)}">
  <polyline class="mvd-spark__line" points="${linePoints(values, w, h)}"></polyline></svg>`;

const figures = (ctx, list) => `<dl class="mvd-visits__figures">${list.map(([key, n]) =>
  `<div><dt>${esc(ctx.t(key))}</dt><dd>${esc(number(ctx, n))}</dd></div>`).join("")}</dl>`;

// The three numbers are visitors; said once above them, so the labels stay short.
const periodFigures = (ctx, found) => `<p class="ds-muted mvd-visits__what">${esc(ctx.t("visitors.visitors"))}</p>` + figures(ctx, [
  ["visitors.today", found.today], ["visitors.week", found.week], ["visitors.month", found.month],
]);

const ARROW = { up: "↑", down: "↓", same: "→" };
const trendText = (ctx, trend) => (trend
  ? `<p class="ds-muted mvd-visits__trend"><span aria-hidden="true">${ARROW[trend]}</span> ${esc(ctx.t(`visitors.trend.${trend}`))}</p>` : "");

function siteCard(ctx, found, days) {
  const quiet = found.month === 0 && found.downloads === 0;
  // Before the first count there is no zero, there is nothing.
  const first = Math.max(0, days.findIndex((day) => day >= found.since));
  const label = ctx.t("visitors.line", { site: found.site, start: dayText(days[first]), end: dayText(days[days.length - 1]) });
  return `<li class="ds-card mvd-visits__site${quiet ? " mvd-visits__site--quiet" : ""}"><h2><a href="${PAGE}/${encodeURIComponent(found.site)}">${esc(found.site)}</a></h2>
    ${quiet ? `<p class="ds-muted">${esc(ctx.t("visitors.quiet"))}</p>` : `${periodFigures(ctx, found)}
    ${svgLine(found.series.slice(first), label, 300, 60)}${trendText(ctx, found.trend)}
    ${found.downloads ? `<p class="ds-muted">${esc(count(ctx, "visitors.downloads", found.downloads))}</p>` : ""}`}</li>`;
}

async function overview(ctx) {
  const { t } = ctx;
  const found = await ctx.json(API);
  const head = `<h1>${esc(t("visitors.title"))}</h1>`;
  const machines = `<a href="#/machines">${esc(t("domain.machines"))}</a>`;
  if (!found.sites.length) return `${head}<p>${esc(t("visitors.empty"))} ${machines}</p>`;
  const sites = [...found.sites].sort((a, b) => b.month - a.month || b.downloads - a.downloads || a.site.localeCompare(b.site));
  // The counts come from a machine: say so when they stopped coming.
  const at = new Date(found.updated_at);
  const old = Date.now() - at.getTime() > 26 * 3600 * 1000;
  return `${head}${old ? `<p class="ds-callout ds-callout--warning">${esc(t("visitors.stale", { day: formatDay(at), time: formatClock(at) }))} ${machines}</p>` : ""}
    <section class="ds-card mvd-visits__total" aria-label="${esc(t("visitors.total"))}"><h2>${esc(t("visitors.total"))}</h2>
    ${periodFigures(ctx, found.total)}${trendText(ctx, found.total.trend)}</section>
    <ul class="mvd-visits">${sites.map((s) => siteCard(ctx, s, found.days)).join("")}</ul>
    <details class="mvd-mon-more"><summary>${esc(t("visitors.how"))}</summary><p>${esc(t("visitors.how_text"))}</p><p>${esc(t("visitors.privacy"))}</p></details>`;
}

// What the lists show instead of the bare name.
function nameIn(ctx, kind, name) {
  if (kind === "country") {
    if (name === "??") return ctx.t("visitors.country.unknown");
    try { return new Intl.DisplayNames([ctx.i18n.locale], { type: "region" }).of(name) || name; } catch { return name; }
  }
  if (kind === "device") return ctx.t(`visitors.device.${["phone", "tablet", "computer"].includes(name) ? name : "computer"}`);
  if (kind === "browser" && name === "other") return ctx.t("visitors.browser.other");
  return name;
}

const rows = (ctx, kind, names) => `<ol class="mvd-visits__list">${names.map(([name, n]) =>
  `<li><span>${esc(nameIn(ctx, kind, name))}</span><span class="mvd-visits__n">${esc(number(ctx, n))}</span></li>`).join("")}</ol>`;

function listOf(ctx, kind, names) {
  if (!names.length) return "";
  const rest = names.slice(SHOWN);
  return `<section class="ds-card"><h2>${esc(ctx.t(`visitors.list.${kind}`))}</h2>${rows(ctx, kind, names.slice(0, SHOWN))}
    ${rest.length ? `<details class="mvd-mon-more"><summary aria-label="${esc(ctx.t("visitors.more_named", { count: rest.length, list: ctx.t(`visitors.list.${kind}`) }))}">${esc(ctx.t("visitors.more", { count: rest.length }))}</summary>${rows(ctx, kind, rest)}</details>` : ""}
    ${kind === "country" ? `<p class="ds-hint"><a href="https://db-ip.com" target="_blank" rel="noopener noreferrer">IP Geolocation by DB-IP</a></p>` : ""}</section>`;
}

function dayTable(ctx, points, weeks) {
  const { t } = ctx;
  const heads = [weeks ? "visitors.week_from" : "visitors.day", "visitors.visitors", "visitors.views", "visitors.downloads"];
  return `<details class="mvd-mon-more"><summary>${esc(t(weeks ? "visitors.per_week" : "visitors.per_day"))}</summary>
    <table class="mvd-visits__table"><thead><tr>${heads.map((h) => `<th scope="col">${esc(t(h))}</th>`).join("")}</tr></thead>
    <tbody>${[...points].reverse().map((d) => `<tr><th scope="row">${esc(dayText(d.day))}</th>${["visitors", "views", "downloads"].map((n) => `<td>${esc(number(ctx, d[n]))}</td>`).join("")}</tr>`).join("")}</tbody></table></details>`;
}

async function sitePage(ctx, ask) {
  const { t } = ctx;
  const address = `${PAGE}/${encodeURIComponent(ask.site)}`;
  let { start, end } = ask;
  let found;
  try {
    const query = start ? `?start=${start}&end=${end}` : `?days=${ask.days}`;
    found = await ctx.json(`${API}/${encodeURIComponent(ask.site)}${query}`);
  } catch (error) {
    if (error.status !== 404) throw error;
    return `<p><a href="${PAGE}">${esc(t("visitors.back"))}</a></p><h1>${esc(t("visitors.title"))}</h1><p>${esc(t("visitors.unknown"))}</p>`;
  }
  const own = Boolean(start);
  ({ start, end } = found);
  const days = found.days.filter((d) => d.day >= found.since);
  const points = pointsOf(days);
  const weeks = points !== days;
  const { tops, totals } = found;
  const source = [...tops.search, ...tops.referrer].sort((a, b) => b[1] - a[1]);
  const lists = { ...tops, source };
  const chart = (name) => {
    const values = points.map((p) => p[name]);
    const label = t(weeks ? "visitors.chart_weeks" : "visitors.chart", { what: t(`visitors.${name}`), most: number(ctx, Math.max(0, ...values)) });
    return `<p class="ds-muted">${esc(label)}</p>${svgLine(values, label, 600, 60)}`;
  };
  const nothing = !totals.visitors && !totals.downloads;
  return `<p><a href="${PAGE}">${esc(t("visitors.back"))}</a></p><h1>${esc(found.site)}</h1>
    <nav class="ds-tabs" aria-label="${esc(t("visitors.period"))}">${PERIODS.map((n) =>
      `<a href="${address}?days=${n}"${!own && n === ask.days ? ' aria-current="page"' : ""}>${esc(t("visitors.days", { count: n }))}</a>`).join("")}</nav>
    <details class="mvd-mon-more"${own ? " open" : ""}><summary>${esc(t("visitors.own_period"))}</summary>
    <form class="mvd-visits__period" data-period data-nothing-lost><label class="ds-field"><span class="ds-label">${esc(t("visitors.from"))}</span><input class="ds-input" type="date" name="from" required value="${esc(start)}"></label>
    <label class="ds-field"><span class="ds-label">${esc(t("visitors.to"))}</span><input class="ds-input" type="date" name="to" required value="${esc(end)}"></label>
    <button class="ds-btn" type="submit">${esc(t("visitors.show"))}</button><p class="mvd-settings__said" role="status"></p></form></details>
    ${found.since > start ? `<p class="ds-muted">${esc(t("visitors.since", { day: dayText(found.since) }))}</p>` : ""}
    ${nothing ? `<p>${esc(t("visitors.none"))}</p>` : `<section class="ds-card">${figures(ctx, [["visitors.visitors", totals.visitors], ["visitors.views", totals.views], ...(totals.downloads ? [["visitors.downloads", totals.downloads]] : [])])}
    ${chart("visitors")}${chart("views")}${dayTable(ctx, points, weeks)}</section>
    <div class="mvd-visits">${MAIN_LISTS.map((kind) => listOf(ctx, kind, lists[kind])).join("")}</div>`}
    <details class="mvd-mon-more"><summary>${esc(t("visitors.details"))}</summary>${figures(ctx, [["visitors.bots", totals.bots], ["visitors.own", totals.own]])}
    <p class="ds-muted">${esc(t("visitors.apart"))}</p>${tops.error.length ? `<h2>${esc(t("visitors.list.error"))}</h2>${rows(ctx, "error", tops.error)}` : ""}</details>`;
}

export async function showVisitors(ctx) {
  const ask = wanted(location.hash);
  ctx.main.innerHTML = ask.site ? await sitePage(ctx, ask) : await overview(ctx);
  ctx.main.querySelector("[data-period]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const { from, to } = Object.fromEntries(new FormData(event.target));
    if (from > to) event.target.querySelector("[role=status]").textContent = ctx.t("visitors.wrong_order");
    else location.hash = `${PAGE}/${encodeURIComponent(ask.site)}?from=${from}&to=${to}`;
  });
}
