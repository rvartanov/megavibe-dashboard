// The machines part of the System page (ADR 0006): each machine with its agent's state, and on
// request what its own Caddy serves and the routes MVD manages there (machine_routes.js). People with system.machine.manage add a machine (the
// one-time enrolment code is shown once), hand out a new code or remove a machine.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { MACHINE_ROUTE_ICONS, READ_ROUTES, renderMachineRoutes } from "/static/machine_routes.js";

const MANAGE = "system.machine.manage";
const CHECKS = "monitoring.status.read";
const EXPECT = "system.inventory.expect";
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

// What the agent saw running (services, timers, containers, own apps), and on top what is new
// there, with a button for who may say that it belongs.
function newHtml(ctx, items, canExpect) {
  const t = ctx.t;
  if (!items?.length) return "";
  const row = (item) => {
    const name = `${t(`system.inventory.kind.${item.kind}`)} ${item.name}`;
    // A jump ends by itself; there is nothing to say about it.
    const [label, named] = item.kind === "error" ? ["system.errors.known", "system.errors.known_named"] : ["system.inventory.expect", "system.inventory.expect_named"];
    const button = canExpect && item.kind !== "jump"
      ? ` <button class="ds-btn" type="button" data-expect-kind="${esc(item.kind)}" data-expect-name="${esc(item.name)}" aria-label="${esc(t(named, { name }))}">${esc(t(label))}</button>`
      : "";
    return `<li><strong>${esc(name)}</strong> <span class="ds-muted">· ${esc(formatDateTime(item.first_seen))}${item.gone ? ` · ${esc(t("system.inventory.gone"))}` : ""}</span>${button}</li>`;
  };
  return `<h4>${esc(t("system.inventory.new"))}</h4><ul class="mvd-machine__list">${items.map(row).join("")}</ul>`;
}

function inventoryHtml(ctx, inventory) {
  if (!inventory) return "";
  const t = ctx.t;
  const extra = {
    services: (i) => (i.state === "failed" ? t("system.inventory.failed") : ""),
    timers: (i) => (i.state === "failed" ? t("system.inventory.failed") : ""),
    containers: (i) => `${i.image} · ${i.state}`,
    apps: (i) => i.version || t("system.machine.unknown"),
  };
  const part = (key) => {
    const items = inventory[key];
    if (key === "apps" && !items.length) return "";
    const note = (i) => (extra[key](i) ? ` <span class="ds-muted">· ${esc(extra[key](i))}</span>` : "");
    const body = !items
      ? `<p class="ds-muted">${esc(t("system.inventory.unread"))}</p>`
      : items.length
        ? `<ul class="mvd-machine__list">${items.map((i) => `<li>${esc(i.name)}${note(i)}</li>`).join("")}</ul>`
        : `<p class="ds-muted">${esc(t("system.machine.none"))}</p>`;
    return `<details><summary>${esc(t(`system.inventory.${key}`))}${items ? ` (${items.length})` : ""}</summary>${body}</details>`;
  };
  return `<h4>${esc(t("system.inventory.title"))}</h4>${["apps", "containers", "services", "timers"].map(part).join("")}`;
}

// Counts and fingerprints per service; the lines themselves stay on the machine.
function errorsHtml(ctx, errors) {
  if (!errors) return "";
  const t = ctx.t;
  const busy = errors.filter((e) => e.week || e.jump_at);
  const row = (e) => `<li>${esc(e.service)} <span class="ds-muted">· ${esc(t("system.errors.line", { day: e.day, week: e.week }))}${e.jump_at ? ` · ${esc(t("system.errors.jump"))}` : ""}</span></li>`;
  return `<h4>${esc(t("system.errors.title"))}</h4>${busy.length ? `<ul class="mvd-machine__list">${busy.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("system.errors.none"))}</p>`}`;
}

// The checks its own agent measures: one line per topic, with per jail the blocked addresses.
// Only numbers; which addresses never leaves the machine.
const HEALTH_ICON = { healthy: "circle-check", degraded: "triangle-alert", failed: "octagon-alert", unknown: "circle-help" };
const HEALTH_ORDER = ["failed", "unknown", "degraded", "healthy"];

function healthHtml(ctx, checks) {
  if (!checks.length) return "";
  const t = ctx.t;
  const state = (c) => (c.measured && !c.stale ? c.status : "unknown");
  const jails = (c) => Object.keys(c.metrics)
    .filter((key) => key.endsWith(".bans_7d"))
    .map((key) => key.slice(0, -".bans_7d".length))
    .map((name) => `<li>${esc(t("system.machine.jail", { name, now: c.metrics[`${name}.banned`] ?? 0, week: c.metrics[`${name}.bans_7d`] }))}</li>`)
    .join("");
  const row = (c) => {
    const word = t(`monitoring.state.${state(c)}`);
    const lines = c.type === "fail2ban" ? jails(c) : "";
    return `<li><span class="mvd-state mvd-state--${esc(state(c))}" role="img" aria-label="${esc(word)}" title="${esc(word)}">${ctx.icons.get(HEALTH_ICON[state(c)])}</span>
      <strong>${esc(t(`monitoring.type.${c.type}`))}</strong> <span class="ds-muted">· ${esc((state(c) === c.status && c.measured && !c.stale && (c.summary[ctx.i18n.locale] || c.summary.en)) || word)}</span>${lines ? `<ul class="mvd-machine__list">${lines}</ul>` : ""}</li>`;
  };
  const sorted = [...checks].sort((a, b) => HEALTH_ORDER.indexOf(state(a)) - HEALTH_ORDER.indexOf(state(b)));
  return `<h4>${esc(t("system.machine.health"))}</h4><ul class="mvd-machine__list mvd-machine__health">${sorted.map(row).join("")}</ul>`;
}

// Extra on this page, so a refusal or a fault leaves the rest of the machine as it is.
async function ownChecks(ctx, name) {
  try {
    const { tree } = await ctx.json("/api/monitoring/status");
    const all = (nodes) => nodes.flatMap((n) => [...n.checks, ...all(n.children)]);
    return all(tree).filter((c) => c.via === name);
  } catch (error) {
    if (error.signin) throw error;
    return [];
  }
}

function reportHtml(ctx, report) {
  const t = ctx.t;
  const sites = report.caddy?.sites || [];
  const certs = report.certificates || [];
  const serve = report.tailscale || [];
  const list = (items, render) => (items.length ? `<ul class="mvd-machine__list">${items.map(render).join("")}</ul>` : `<p class="ds-muted">${esc(t("system.machine.none"))}</p>`);
  const site = (s) => `<li><strong>${esc(s.host)}</strong> ${s.upstreams.length ? `→ ${esc(s.upstreams.join(", "))}` : ""}
    <span class="ds-muted">· ${esc(t(s.managed ? "system.machine.managed" : "system.machine.unmanaged"))}</span></li>`;
  const cert = (c) => `<li><strong>${esc(c.host)}</strong> <span class="ds-muted">· ${esc(c.issuer || t("system.machine.unknown"))}${c.not_after ? ` · ${esc(t("system.certificate.expires", { date: formatDateTime(c.not_after) }))}` : ""}</span></li>`;
  const entry = (e) => `<li>${esc(String(e.port))} · ${esc(e.target)}${e.funnel ? ` <span class="ds-muted">· ${esc(t("system.access.funnel"))}</span>` : ""}</li>`;
  return `${errorsHtml(ctx, report.errors)}
    ${inventoryHtml(ctx, report.inventory)}
    <h4>${esc(t("system.machine.sites"))}</h4>${list(sites, site)}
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
    const url = `/api/system/machines/${encodeURIComponent(details.dataset.machine)}`;
    details.addEventListener("click", async (event) => {
      const button = event.target.closest("button[data-expect-kind]");
      if (!button) return;
      button.disabled = true;
      const item = { kind: button.dataset.expectKind, name: button.dataset.expectName };
      const notice = details.closest("[data-machine-row]").querySelector(".mvd-machine__notice");
      try {
        await ctx.json(`${url}/expected`, { method: "POST", body: JSON.stringify({ items: [item] }) });
        const list = button.closest("ul");
        button.closest("li").remove();
        if (!list.children.length) {
          list.previousElementSibling.remove();
          list.remove();
        }
        notice.textContent = "";
        details.querySelector("summary").focus();
      } catch (error) {
        if (error.signin) return location.reload();
        button.disabled = false;
        notice.textContent = errorText(ctx, error);
      }
      return null;
    });
    details.addEventListener("toggle", async () => {
      const target = details.querySelector(".mvd-machine__report");
      if (!details.open || target.dataset.loaded) return;
      try {
        const [machine, checks] = await Promise.all([ctx.json(url), has(CHECKS) ? ownChecks(ctx, details.dataset.machine) : []]);
        target.innerHTML = machine.report ? healthHtml(ctx, checks) + newHtml(ctx, machine.new, has(EXPECT)) + reportHtml(ctx, machine.report) : `<p>${esc(t("system.machine.no_report"))}</p>`;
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
