// The Machines page (docs/design/product.md section 2.3): every machine with what its agent says,
// and per machine the tabs Overview, Routes (machine_routes.js) and Certificates. "This server"
// is MVD's own Caddy (own_caddy.js), only when that is set up. People with system.machine.manage
// add a machine (the one-time enrolment code is shown once), hand out a new code or remove one.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { MACHINE_ROUTE_ICONS, READ_ROUTES, renderMachineRoutes } from "/static/machine_routes.js";
import { CERT_ICONS, certificateList } from "/static/certificates.js";
import { ACCESS_ICONS, renderMachineAccess } from "/static/machine_access.js";
import { REPORT_ICONS, renderReport } from "/static/machine_report.js";
import { renderOwnCaddy } from "/static/own_caddy.js";
import { WATCH, watchLink } from "/static/watch_link.js";
import { needsSignIn } from "/static/oauth.js";
import { reachList } from "/static/may.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const PAGE = "#/machines";
const API = "/api/system/machines";
const READ = "system.machine.read";
const SEES_ALL = ["core.principal.read", "core.role.read"];
const MANAGE = "system.machine.manage";
// MVD's own Caddy in the address; a machine's name never has an underscore.
const OWN = "_server";
const NAME = /^[a-z0-9][a-z0-9-]{0,30}$/;
const TABS = ["overview", "routes", "certificates", "access"];
const STALE_MS = 5 * 60 * 1000;
const DAY_MS = 24 * 3600 * 1000;
const STATE_ICON = { online: "circle-check", stale: "triangle-alert", away: "clock", paused: "triangle-alert", waiting: "clock" };
const STATE_TONE = { online: "mvd-cert--valid", stale: "mvd-cert--expiring", paused: "mvd-cert--expiring", away: "", waiting: "" };
const ICONS = [...new Set([...Object.values(STATE_ICON), ...MACHINE_ROUTE_ICONS, ...CERT_ICONS, ...REPORT_ICONS, ...ACCESS_ICONS])];

export function machineState(machine, now = Date.now()) {
  if (!machine.enrolled) return "waiting";
  const seen = machine.last_seen ? Date.parse(machine.last_seen) : NaN;
  if (!Number.isFinite(seen)) return "stale";
  if (now - seen <= STALE_MS) return "online";
  return now - seen <= (machine.away_days || 0) * DAY_MS ? "away" : "stale";
}

function parseRoute() {
  const [path, query = ""] = location.hash.split("?");
  const name = path.split("/")[2] || "";
  const tab = new URLSearchParams(query).get("tab");
  if (name !== OWN && !NAME.test(name)) return { name: "", tab: "" };
  return { name, tab: TABS.includes(tab) ? tab : TABS[0] };
}

function errorText(ctx, error) {
  const code = error?.detail?.code;
  const key = `system.error.${code}`;
  if (code && ctx.t(key) !== key) return ctx.t(key);
  if (needsSignIn(error)) return ctx.t("error.strong_sign_in");
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

// The state in words with its icon: a paused machine that reports says that it is paused.
function stateOf(ctx, machine) {
  const base = machineState(machine);
  const state = base === "online" && machine.paused ? "paused" : base;
  const label = ctx.t(state === "paused" ? "system.machine.paused" : `system.machine.state.${state}`);
  return { label, icon: `<span class="mvd-state ${STATE_TONE[state]}" aria-hidden="true">${ctx.icons.get(STATE_ICON[state]) || ""}</span>` };
}

const joined = (parts) => parts.filter(Boolean).map(esc).join(" · ");
const seenText = (ctx, m) => (m.last_seen ? ctx.t("system.machine.seen", { when: formatDateTime(m.last_seen) }) : "");
const versionText = (ctx, m) => (m.agent_version ? ctx.t("system.machine.version", { version: m.agent_version }) : "");

function machineRow(ctx, machine) {
  const { t } = ctx;
  const { label, icon } = stateOf(ctx, machine);
  const sites = machine.counts?.sites;
  const counts = machine.counts
    ? [t(sites === 1 ? "system.machine.sites.one" : "system.machine.sites", { count: sites }), machine.unmanaged ? t("system.machine.row_unmanaged", { count: machine.unmanaged }) : ""].filter(Boolean).join(", ")
    : machine.enrolled ? t("system.machine.no_report") : "";
  const expiry = machine.next_expiry ? t("system.machine.next_expiry", { date: formatDay(machine.next_expiry) }) : "";
  return `<li class="ds-card mvd-route">${icon}
    <span class="mvd-route__body"><a href="${PAGE}/${esc(machine.name)}"><strong>${esc(machine.name)}</strong></a>
    <span>${joined([label, counts, expiry])}</span>
    <span class="ds-muted">${joined([seenText(ctx, machine), versionText(ctx, machine)])}</span></span></li>`;
}

function ownRow(ctx) {
  const { t } = ctx;
  return `<li class="ds-card mvd-route"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("house") || ""}</span>
    <span class="mvd-route__body"><a href="${PAGE}/${OWN}"><strong>${esc(t("system.machines.own"))}</strong></a>
    <span class="ds-muted">${esc(t("system.machines.own_about"))}</span></span></li>`;
}

function codeCallout(ctx, made) {
  return `<div class="ds-callout ds-callout--info" role="status" id="system-machine-code"><div class="ds-callout__body">
    <p>${esc(ctx.t("system.machine.code_intro", { name: made.machine, when: formatDateTime(made.expires) }))}</p>
    <p><code class="mvd-code">${esc(made.code)}</code></p>
    <p class="ds-muted">${esc(ctx.t("system.machine.code_hint"))}</p>
    <pre class="ds-pre">mvd-agent enrol --url ${esc(location.origin)} --machine ${esc(made.machine)} --token-file /var/lib/mvd-agent/token</pre></div></div>`;
}

function addForm(ctx) {
  return `<form class="ds-card mvd-route-form" id="system-machine-form" novalidate>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.machine.field"))}</span>
      <input class="ds-input" name="name" required maxlength="31" pattern="[a-z0-9][a-z0-9\\-]{0,30}" autocomplete="off" autocapitalize="none" spellcheck="false">
      <span class="ds-hint">${esc(ctx.t("system.machine.field_hint"))}</span></label>
    <p class="ds-hint">${esc(ctx.t("system.machine.add_next"))}</p>
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("system.machine.add_now"))}</button></p>
    <p id="system-machine-error" role="alert"></p></form>`;
}

const list = (items, render, none) => (items.length ? `<ul class="mvd-machine__list">${items.map(render).join("")}</ul>` : `<p class="ds-muted">${esc(none)}</p>`);

async function showList(ctx, has, shown) {
  const { main, t, json } = ctx;
  const [machines, own] = await Promise.all([
    has(READ) ? json(API) : [],
    has(READ_ROUTES) ? json("/api/system/status").then((s) => s.configured) : false,
  ]);
  if (location.hash !== shown) return;
  const rows = `${own ? ownRow(ctx) : ""}${machines.map((m) => machineRow(ctx, m)).join("")}`;
  main.innerHTML = `<h1>${esc(t("domain.machines"))}</h1><p>${esc(t("system.machines.intro"))}</p>
    <div data-code></div>
    ${has(MANAGE) ? addPanel({ id: "system-machine-add", label: t("system.machine.add"), body: addForm(ctx), open: !machines.length }) : ""}
    ${rows ? `<ul class="mvd-routes">${rows}</ul>` : `<p>${esc(t(has(READ) ? "system.machines.none" : "system.machines.no_read"))}</p>`}`;
  bindAddPanels(main);
  const form = main.querySelector("#system-machine-form");
  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const problem = form.querySelector("#system-machine-error");
    const input = form.elements.name;
    problem.textContent = "";
    if (!input.checkValidity()) {
      problem.textContent = t("system.error.machine_name_invalid");
      return input.focus();
    }
    try {
      const made = await json(API, { method: "POST", body: JSON.stringify({ name: input.value }) });
      await showList(ctx, has, shown);
      // The code is shown this once; it stays until the person leaves the page.
      if (location.hash === shown) showCode(ctx, main.querySelector("[data-code]"), made);
    } catch (error) {
      if (error.signin) return ctx.signin();
      problem.textContent = errorText(ctx, error);
    }
    return null;
  });
}

function showCode(ctx, box, made) {
  box.innerHTML = codeCallout(ctx, made);
  const callout = box.firstElementChild;
  callout.tabIndex = -1;
  callout.focus();
}

function tabs(ctx, name, current) {
  const { t } = ctx;
  return `<nav class="ds-tabs mvd-tabs" aria-label="${esc(t("system.machine.tabs"))}">${TABS.map((tab) =>
    `<a href="${PAGE}/${esc(name)}${tab === TABS[0] ? "" : `?tab=${tab}`}"${tab === current ? ' aria-current="page"' : ""}>${esc(t(`system.machine.tab.${tab}`))}</a>`).join("")}</nav>`;
}

function overview(ctx, box, machine, has) {
  const { t } = ctx;
  const { label, icon } = stateOf(ctx, machine);
  const serve = machine.report?.tailscale || [];
  const line = (key, at) => (at ? `<p class="ds-muted">${esc(t(key, { when: formatDateTime(at) }))}</p>` : "");
  box.innerHTML = `<p class="mvd-estate__line">${icon}<span>${joined([label, seenText(ctx, machine), versionText(ctx, machine)])}</span></p>
    ${line("system.machine.enrolled", machine.enrolled_at)}${line("system.machine.reported", machine.reported_at)}
    ${machine.report ? `<div class="mvd-machine__report" data-report></div><h2>${esc(t("system.machine.tailscale"))}</h2>${list(serve, (e) => `<li>${esc(String(e.port))} · ${esc(e.target)}${e.funnel ? ` <span class="ds-muted">· ${esc(t("system.access.funnel"))}</span>` : ""}</li>`, t("system.machine.none"))}` : ""}
    ${machine.enrolled && has(WATCH) ? `<p><a class="ds-btn" href="#/monitoring/new?via=${esc(machine.name)}">${esc(t("system.machine.watch_machine"))}</a></p>` : ""}
    ${has(MANAGE) ? `<form class="mvd-form-actions" data-away><label>${esc(t("system.machine.away.label"))}
      <input class="ds-input" name="days" type="number" min="0" max="365" step="1" required value="${esc(String(machine.away_days || 0))}"></label>
      <button class="ds-btn" type="submit">${esc(t("system.machine.away.save"))}</button></form>
    <p class="ds-muted">${esc(t("system.machine.away.hint"))}</p>
    <p class="mvd-form-actions"><button class="ds-btn" type="button" data-new-code>${esc(t("system.machine.new_code"))}</button>
      <button class="ds-btn" type="button" data-remove>${esc(t("system.machine.remove"))}</button></p>` : ""}
    <div data-code></div><p data-notice role="status"></p>`;
  const notice = box.querySelector("[data-notice]");
  const failed = (error) => (error.signin ? ctx.signin() : (notice.textContent = errorText(ctx, error)));
  // Extra on this page: a fault there leaves the rest of the machine as it is.
  if (machine.report) renderReport(ctx, box.querySelector("[data-report]"), machine, has, failed).catch(failed);
  const attempt = async (button, work) => {
    button.disabled = true;
    try {
      await work();
    } catch (error) {
      if (error.signin) return ctx.signin();
      notice.textContent = errorText(ctx, error);
    }
    button.disabled = false;
    return null;
  };
  const path = `${API}/${encodeURIComponent(machine.name)}`;
  box.querySelector("[data-new-code]")?.addEventListener("click", (event) => attempt(event.currentTarget, async () => {
    showCode(ctx, box.querySelector("[data-code]"), await ctx.json(`${path}/code`, { method: "POST", body: "{}" }));
  }));
  box.querySelector("[data-away]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    attempt(form.querySelector("button"), async () => {
      const days = Number(form.elements.days.value);
      machine.away_days = (await ctx.json(`${path}/away`, { method: "PUT", body: JSON.stringify({ days }) })).away_days;
      overview(ctx, box, machine, has); // its state may read differently now
      box.querySelector("[data-notice]").textContent = t("system.machine.away.saved");
      box.querySelector("[data-away] button").focus();
    });
  });
  // Removing cuts the agent off for good: the first press asks, the second removes.
  box.querySelector("[data-remove]")?.addEventListener("click", (event) => {
    const button = event.currentTarget;
    if (!button.dataset.armed) {
      button.dataset.armed = "1";
      button.textContent = t("system.machine.remove_confirm");
      notice.textContent = t("system.machine.remove_warning", { name: machine.name });
      return;
    }
    attempt(button, async () => {
      await ctx.json(path, { method: "DELETE" });
      location.hash = PAGE;
    });
  });
}

async function routesTab(ctx, box, machine, has) {
  const { t } = ctx;
  const sites = (machine.report?.caddy?.sites || []).filter((s) => !s.managed);
  // The sites come with the machine; the routes MVD manages have their own right.
  const mayRead = has(READ_ROUTES);
  box.innerHTML = `<section aria-labelledby="machine-managed"${mayRead ? "" : " hidden"}><h2 id="machine-managed">${esc(t("system.machine.managed_title"))}</h2><div data-managed></div></section>
    <section aria-labelledby="machine-unmanaged"><h2 id="machine-unmanaged">${esc(t("system.machine.unmanaged_title"))}</h2>
    <p class="ds-muted">${esc(t("system.machine.unmanaged_intro"))}</p><div data-unmanaged></div></section>`;
  const managed = box.querySelector("[data-managed]");
  if (!machine.enrolled) managed.innerHTML = `<p>${esc(t("system.machine.state.waiting"))}</p>`;
  else if (mayRead) await renderMachineRoutes(ctx, managed, machine.name, has);
  // Whoever may change the routes has these sites there, each with a button to take it over.
  if (managed.querySelector("[data-mr-hand]")) return box.querySelector("[aria-labelledby=machine-unmanaged]").remove();
  const row = (s) => `<li><strong>${esc(s.host)}</strong> ${s.upstreams.length ? `→ ${esc(s.upstreams.join(", "))}` : ""}
    ${has(WATCH) ? watchLink(ctx, "http", "url", `https://${s.host}`, s.host) : ""}</li>`;
  box.querySelector("[data-unmanaged]").innerHTML = list(sites, row, t("system.machine.none"));
}

async function showMachine(ctx, has, { name, tab }, shown) {
  const { main, t, json } = ctx;
  const own = name === OWN;
  let machine = null;
  if (!has(own ? READ_ROUTES : READ)) {
    main.innerHTML = `<p><a href="${PAGE}">${esc(t("system.machines.back"))}</a></p><p class="ds-callout ds-callout--warning" role="alert">${esc(t("system.error.forbidden"))}</p>`;
    return;
  }
  if (!own) {
    try {
      machine = await json(`${API}/${encodeURIComponent(name)}`);
    } catch (error) {
      if (error.signin) throw error;
      if (location.hash === shown) main.innerHTML = `<p><a href="${PAGE}">${esc(t("system.machines.back"))}</a></p><h1>${esc(name)}</h1><p class="ds-callout ds-callout--warning" role="alert">${esc(errorText(ctx, error))}</p>`;
      return;
    }
  }
  if (location.hash !== shown) return;
  main.innerHTML = `<p><a href="${PAGE}">${esc(t("system.machines.back"))}</a></p><h1>${esc(own ? t("system.machines.own") : name)}</h1>
    ${own ? "" : tabs(ctx, name, tab)}<div data-body></div>`;
  main.querySelector(".mvd-tabs [aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  const box = main.querySelector("[data-body]");
  if (own) await renderOwnCaddy(ctx, box, has);
  else if (tab === "routes") await routesTab(ctx, box, machine, has);
  else if (tab === "access") {
    box.innerHTML = "<div data-reach></div><div data-access></div>";
    await Promise.all([
      // Asked only by who may see it: a refusal is recorded.
      SEES_ALL.every(has) && reachList(ctx, `machine:${name}`).then((html) => { box.querySelector("[data-reach]").innerHTML = html; }),
      renderMachineAccess(ctx, box.querySelector("[data-access]"), name, has),
    ]);
  }
  else if (tab === "certificates") box.innerHTML = certificateList(ctx, machine.certificates, { machine: false, watch: has(WATCH) });
  else overview(ctx, box, machine, has);
}

// ctx: { main, t, json, icons (Map name -> svg), loadIcon, signin }
export async function showMachines(ctx) {
  const shown = location.hash;
  const route = parseRoute();
  const [me] = await Promise.all([ctx.json("/api/core/me"), ...ICONS.map(ctx.loadIcon)]);
  const has = (action) => me.actions.includes(action);
  if (route.name) return showMachine(ctx, has, route, shown);
  return showList(ctx, has, shown);
}
