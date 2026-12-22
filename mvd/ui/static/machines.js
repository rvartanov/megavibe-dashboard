// The machines part of the System page (ADR 0006): each machine with its agent's state, and on
// request what its own Caddy serves and the routes MVD manages there (machine_routes.js). People with system.machine.manage add a machine (the
// one-time enrolment code is shown once), hand out a new code or remove a machine.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { MACHINE_ROUTE_ICONS, READ_ROUTES, renderMachineRoutes } from "/static/machine_routes.js";
import { needsSignIn } from "/static/oauth.js";

const MANAGE = "system.machine.manage";
const WATCH = "monitoring.registry.manage";
const STALE_MS = 5 * 60 * 1000;
const STATE_ICON = { online: "circle-check", stale: "triangle-alert", waiting: "clock" };
const STATE_TONE = { online: "mvd-cert--valid", stale: "mvd-cert--expiring", waiting: "" };
export const MACHINE_ICONS = [...new Set([...Object.values(STATE_ICON), ...MACHINE_ROUTE_ICONS])];

const quietIcon = (ctx, svg, name, cls) =>
  `<span class="mvd-state ${esc(cls)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${svg || ""}</span>`;

export function machineState(machine, now = Date.now()) {
  if (!machine.enrolled) return "waiting";
  const seen = machine.last_seen ? Date.parse(machine.last_seen) : NaN;
  return Number.isFinite(seen) && now - seen <= STALE_MS ? "online" : "stale";
}

function errorText(ctx, error) {
  const code = error?.detail?.code;
  const key = `system.error.${code}`;
  if (code && ctx.t(key) !== key) return ctx.t(key);
  if (needsSignIn(error)) return ctx.t("error.strong_sign_in");
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

function countsText(ctx, counts) {
  if (!counts) return ctx.t("system.machine.no_report");
  return ctx.t("system.machine.counts", counts);
}

function machineRow(ctx, machine, canManage, canRoutes) {
  const state = machineState(machine);
  const stateName = ctx.t(`system.machine.state.${state}`);
  const seen = machine.last_seen ? ctx.t("system.machine.seen", { when: formatDateTime(machine.last_seen) }) : "";
  const version = machine.agent_version ? ctx.t("system.machine.version", { version: machine.agent_version }) : "";
  const meta = [seen, version].filter(Boolean).map(esc).join(" · ");
  const actions = canManage
    ? `<span class="mvd-route__actions">
        <button class="ds-btn" type="button" data-machine-code="${esc(machine.name)}">${esc(ctx.t("system.machine.new_code"))}</button>
        <button class="ds-btn" type="button" data-machine-remove="${esc(machine.name)}" aria-label="${esc(ctx.t("system.machine.remove_named", { name: machine.name }))}">${esc(ctx.t("system.machine.remove"))}</button></span>`
    : "";
  const details = machine.counts
    ? `<details class="mvd-machine__details" data-machine="${esc(machine.name)}"><summary>${esc(ctx.t("system.machine.show"))}</summary><div class="mvd-machine__report"></div></details>`
    : "";
  const routes = canRoutes && machine.enrolled
    ? `<details class="mvd-machine__details" data-machine-routes="${esc(machine.name)}"><summary>${esc(ctx.t("system.machine_routes.show"))}</summary><div class="mvd-machine__routes"></div></details>`
    : "";
  return `<li class="ds-card mvd-route" data-machine-row="${esc(machine.name)}">${quietIcon(ctx, ctx.icons.get(STATE_ICON[state]), stateName, STATE_TONE[state])}
    <span class="mvd-route__body"><strong>${esc(machine.name)}</strong>
    <span>${esc(stateName)} · ${esc(countsText(ctx, machine.counts))}</span>
    ${meta ? `<span class="ds-muted">${meta}</span>` : ""}
    ${details}${routes}<span class="mvd-machine__notice" role="status"></span></span>${actions}</li>`;
}

// What an agent reports is not checked: only a plain name becomes a link.
const watchable = (host) => typeof host === "string" && host !== "" && !host.includes("*");
// A link to the form for a new check, filled in; for who may change what is watched.
const watchLink = (ctx, type, setting, value, host) =>
  ` · <a href="#/monitoring/new?${esc(new URLSearchParams({ type, [setting]: value }).toString())}" aria-label="${esc(ctx.t("system.machine.watch_named", { name: host }))}">${esc(ctx.t("system.machine.watch"))}</a>`;

function reportHtml(ctx, report, canWatch) {
  const t = ctx.t;
  const sites = report.caddy?.sites || [];
  const certs = report.certificates || [];
  const serve = report.tailscale || [];
  const list = (items, render) => (items.length ? `<ul class="mvd-machine__list">${items.map(render).join("")}</ul>` : `<p class="ds-muted">${esc(t("system.machine.none"))}</p>`);
  const site = (s) => `<li><strong>${esc(s.host)}</strong> ${s.upstreams.length ? `→ ${esc(s.upstreams.join(", "))}` : ""}
    <span class="ds-muted">· ${esc(t(s.managed ? "system.machine.managed" : "system.machine.unmanaged"))}</span>${canWatch && watchable(s.host) ? watchLink(ctx, "http", "url", `https://${s.host}`, s.host) : ""}</li>`;
  const cert = (c) => `<li><strong>${esc(c.host)}</strong> <span class="ds-muted">· ${esc(c.issuer || t("system.machine.unknown"))}${c.not_after ? ` · ${esc(t("system.certificate.expires", { date: formatDateTime(c.not_after) }))}` : ""}${c.verified === false ? ` · ${esc(t("system.machine.unverified"))}` : ""}</span>${canWatch && watchable(c.host) ? watchLink(ctx, "tls", "host", c.host, c.host) : ""}</li>`;
  const entry = (e) => `<li>${esc(String(e.port))} · ${esc(e.target)}${e.funnel ? ` <span class="ds-muted">· ${esc(t("system.access.funnel"))}</span>` : ""}</li>`;
  return `<h4>${esc(t("system.machine.sites"))}</h4>${list(sites, site)}
    <h4>${esc(t("system.machine.certificates"))}</h4>${list(certs, cert)}
    <h4>${esc(t("system.machine.tailscale"))}</h4>${list(serve, entry)}`;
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
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("system.machine.add"))}</button></p>
    <p id="system-machine-error" role="alert"></p></form>`;
}

// Renders into `box`; `has(action)` says what the person may do. `shown` keeps a fresh code
// visible after the list is drawn again.
export async function renderMachines(ctx, box, has, shown = null) {
  const canManage = has(MANAGE);
  const machines = await ctx.json("/api/system/machines");
  const t = ctx.t;
  box.innerHTML = `<h2>${esc(t("system.machines.title"))}</h2><p>${esc(t("system.machines.intro"))}</p>
    ${shown ? codeCallout(ctx, shown) : ""}
    ${machines.length ? `<ul class="mvd-routes" aria-label="${esc(t("system.machines.title"))}">${machines.map((m) => machineRow(ctx, m, canManage, has(READ_ROUTES))).join("")}</ul>` : `<p>${esc(t("system.machines.none"))}</p>`}
    ${canManage ? addForm(ctx) : ""}`;

  box.querySelectorAll("details[data-machine]").forEach((details) => {
    details.addEventListener("toggle", async () => {
      const target = details.querySelector(".mvd-machine__report");
      if (!details.open || target.dataset.loaded) return;
      try {
        const machine = await ctx.json(`/api/system/machines/${encodeURIComponent(details.dataset.machine)}`);
        target.innerHTML = machine.report ? reportHtml(ctx, machine.report, has(WATCH)) : `<p>${esc(t("system.machine.no_report"))}</p>`;
        target.dataset.loaded = "1";
      } catch (error) {
        if (error.signin) return location.reload();
        target.textContent = errorText(ctx, error);
      }
      return null;
    });
  });

  box.querySelectorAll("details[data-machine-routes]").forEach((details) => {
    details.addEventListener("toggle", () => {
      // Fetched again on every open: the agent applies changes in its own time.
      if (!details.open) return;
      renderMachineRoutes(ctx, details.querySelector(".mvd-machine__routes"), details.dataset.machineRoutes, has);
    });
  });

  const form = box.querySelector("#system-machine-form");
  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorBox = form.querySelector("#system-machine-error");
    errorBox.textContent = "";
    const input = form.elements.name;
    if (!input.checkValidity()) {
      errorBox.textContent = t("system.error.machine_name_invalid");
      input.focus();
      return null;
    }
    try {
      const made = await ctx.json("/api/system/machines", { method: "POST", body: JSON.stringify({ name: input.value }) });
      await renderMachines(ctx, box, has, made);
      box.querySelector("#system-machine-code")?.focus?.();
    } catch (error) {
      if (error.signin) return location.reload();
      errorBox.textContent = errorText(ctx, error);
    }
    return null;
  });

  box.querySelectorAll("[data-machine-code]").forEach((button) => {
    button.addEventListener("click", async () => {
      const name = button.dataset.machineCode;
      try {
        const made = await ctx.json(`/api/system/machines/${encodeURIComponent(name)}/code`, { method: "POST", body: "{}" });
        await renderMachines(ctx, box, has, made);
      } catch (error) {
        if (error.signin) return location.reload();
        button.closest("li").querySelector(".mvd-machine__notice").textContent = errorText(ctx, error);
      }
      return null;
    });
  });

  // Removing cuts the agent off for good: the first press asks, the second removes.
  box.querySelectorAll("[data-machine-remove]").forEach((button) => {
    button.addEventListener("click", async () => {
      const name = button.dataset.machineRemove;
      const notice = button.closest("li").querySelector(".mvd-machine__notice");
      if (!button.dataset.armed) {
        button.dataset.armed = "1";
        button.textContent = t("system.machine.remove_confirm");
        notice.textContent = t("system.machine.remove_warning", { name });
        return null;
      }
      try {
        await ctx.json(`/api/system/machines/${encodeURIComponent(name)}`, { method: "DELETE" });
        await renderMachines(ctx, box, has);
      } catch (error) {
        if (error.signin) return location.reload();
        notice.textContent = errorText(ctx, error);
      }
      return null;
    });
  });
}
