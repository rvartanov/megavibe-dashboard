// Routes per machine on the Machines page (ADR 0006 step 3): what MVD wants the machine's own
// Caddy to serve, whether the agent has applied it, and for people who may change routes a
// Save, Review, Apply flow, a one-step rollback and Resume after a failed apply.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { WATCH, watchLink } from "/static/watch_link.js";

const ACTION = {
  read: "system.route.read",
  preview: "system.route.preview",
  apply: "system.route.apply",
  rollback: "system.route.rollback",
  publish: "system.route.publish",
};
// On a machine a route is local or public; Tailscale routes come later.
const ACCESS = ["local_http", "local_https", "tailnet_https", "public"];
const ACCESS_ICON = { local_http: "house", local_https: "shield", tailnet_https: "server", public: "octagon-alert" };
const STATUS_ICON = { applied: "circle-check", waiting: "clock", paused: "octagon-alert", empty: "circle-help" };
export const MACHINE_ROUTE_ICONS = [...new Set([...Object.values(ACCESS_ICON), ...Object.values(STATUS_ICON)])];
export const READ_ROUTES = ACTION.read;
const POLL_MS = 10_000;

const quietIcon = (ctx, name, label, cls = "") =>
  `<span class="mvd-state ${esc(cls)}" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

function errorText(ctx, error) {
  const code = error?.detail?.code;
  const key = `system.error.${code}`;
  if (code && ctx.t(key) !== key) return ctx.t(key);
  if (error?.detail?.code === "strong_sign_in") return ctx.t("error.strong_sign_in");
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

export function machineRouteStatus(state) {
  if (state.paused) return "paused";
  if (state.revision === 0 && state.routes.length === 0) return "empty";
  return state.applied_revision === state.revision ? "applied" : "waiting";
}

const AGENT_CODES = new Set(["caddy_invalid", "reload_failed", "check_failed", "file_invalid", "managed_foreign", "apply_failed"]);

function statusHtml(ctx, state, can) {
  const t = ctx.t;
  const status = machineRouteStatus(state);
  const code = state.last_error || "apply_failed";
  const error = AGENT_CODES.has(code) ? t(`system.machine_routes.error.${code}`) : code;
  const label = t(`system.machine_routes.status.${status}`, {
    revision: state.revision,
    applied: state.applied_revision ?? "–",
    error,
  });
  if (status === "paused") {
    const resume = can.apply
      ? `<p><button class="ds-btn" type="button" data-mr-resume>${esc(t("system.machine_routes.resume"))}</button></p>`
      : "";
    return `<div class="ds-callout ds-callout--warning" role="status"><div class="ds-callout__body"><p>${esc(label)}</p>${resume}</div></div>`;
  }
  const when = state.applied_at ? ` <span class="ds-muted">· ${esc(t("system.machine_routes.applied_at", { when: formatDateTime(state.applied_at) }))}</span>` : "";
  return `<p role="status">${quietIcon(ctx, STATUS_ICON[status], label)} ${esc(label)}${when}</p>`;
}

function routeRow(ctx, route, canEdit, canWatch) {
  const name = `${route.domain}${route.path === "/" ? "" : route.path}`;
  const access = ctx.t(`system.access.${route.access}`);
  const target = `${route.transport}://127.0.0.1:${route.port}`;
  const remove = canEdit
    ? `<button class="ds-btn" type="button" data-mr-remove="${esc(route.id)}" aria-label="${esc(ctx.t("system.route.remove_named", { name }))}">${esc(ctx.t("system.route.remove"))}</button>`
    : "";
  return `<li>${quietIcon(ctx, ACCESS_ICON[route.access], access, `mvd-access mvd-access--${route.access}`)}
    <strong>${esc(name)}</strong> <span class="ds-muted">${esc(ctx.t("system.route.target", { target }))}</span>
    ${canWatch ? watchLink(ctx, "http", "url", `https://${name}`, route.domain) : ""} ${remove}</li>`;
}

function accessOptions(ctx, can) {
  return ACCESS.map((access) => {
    const name = ctx.t(`system.access.${access}`);
    // An option that does not fit is greyed with its reason, not hidden.
    return access === "public" && !can.publish
      ? `<option value="${esc(access)}" disabled>${esc(ctx.t("system.access.needs_publish", { name }))}</option>`
      : `<option value="${esc(access)}">${esc(name)}</option>`;
  }).join("");
}

function form(ctx, can, machine) {
  const id = (field) => `mr-${esc(machine)}-${field}`;
  const field = (name, label, input) => `<label class="ds-field" for="${id(name)}"><span class="ds-label">${esc(ctx.t(label))}</span>${input}</label>`;
  return `<form class="mvd-route-form" data-mr-form novalidate>
    <p class="ds-hint" data-mr-note role="status"></p>
    ${field("domain", "system.field.domain", `<input class="ds-input" id="${id("domain")}" name="domain" required maxlength="253" autocomplete="off" autocapitalize="none" spellcheck="false">`)}
    ${field("path", "system.field.path", `<input class="ds-input" id="${id("path")}" name="path" value="/" maxlength="255" autocomplete="off" autocapitalize="none" spellcheck="false">`)}
    ${field("port", "system.field.port", `<input class="ds-input" id="${id("port")}" name="port" required inputmode="numeric" autocomplete="off">`)}
    ${field("transport", "system.field.transport", `<select class="ds-select" id="${id("transport")}" name="transport"><option value="http">${esc(ctx.t("system.transport.http"))}</option><option value="https">${esc(ctx.t("system.transport.https"))}</option></select>`)}
    ${field("access", "system.field.access", `<select class="ds-select" id="${id("access")}" name="access">${accessOptions(ctx, can)}</select>`)}
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("system.route.save"))}</button></p>
    <p data-mr-form-error role="alert"></p></form>`;
}

function planCard(ctx, plan, can) {
  const t = ctx.t;
  const publicBlock = plan.public
    ? `<label class="ds-check"><input type="checkbox" data-mr-ack> <span>${esc(t("system.preview.public_confirm"))}</span></label>
       ${can.publish ? "" : `<p class="ds-callout ds-callout--warning" role="status">${esc(t("system.preview.needs_publish"))}</p>`}`
    : "";
  return `<section class="ds-card mvd-plan">
    <h3 tabindex="-1">${esc(t("system.preview.title"))}</h3>
    <p>${esc(t("system.preview.nothing_applied"))}</p>
    <p>${esc(t("system.machine_routes.plan", { revision: plan.next_revision }))}</p>
    <details><summary>${esc(t("system.preview.details"))}</summary><pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(t("system.preview.details"))}">${esc(plan.diff)}</pre></details>
    <details><summary>${esc(t("system.machine_routes.file"))}</summary><pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(t("system.machine_routes.file"))}">${esc(plan.file)}</pre></details>
    ${publicBlock}
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" data-mr-apply${plan.public ? " disabled" : ""}>${esc(t("system.preview.apply"))}</button>
      <button class="ds-btn" type="button" data-mr-discard>${esc(t("system.preview.discard"))}</button></p>
    <p data-mr-plan-error role="alert"></p></section>`;
}

// Draws the routes of one machine into `box`; `has(action)` says what the person may do.
// `stillFree`, given by a background poll, is asked again once the answer is in: the person
// may have started a form or a review while the request ran; then nothing is redrawn.
export async function renderMachineRoutes(ctx, box, machine, has, message = "", stillFree = null) {
  const t = ctx.t;
  const base = `/api/system/machines/${encodeURIComponent(machine)}/routes`;
  let state;
  try {
    state = await ctx.json(base);
  } catch (error) {
    if (error.signin) return ctx.signin();
    if (stillFree && !stillFree()) return "busy";
    box.textContent = errorText(ctx, error);
    return null;
  }
  if (stillFree && !stillFree()) return "busy";
  const can = {
    apply: has(ACTION.apply),
    publish: has(ACTION.publish),
    edit: !state.paused && has(ACTION.preview) && (has(ACTION.apply) || has(ACTION.publish)),
    rollback: !state.paused && state.rollback_available && has(ACTION.preview) && has(ACTION.rollback),
  };
  box.innerHTML = `${message ? `<p class="ds-callout ds-callout--success" role="status">${esc(message)}</p>` : ""}
    ${statusHtml(ctx, state, can)}
    ${state.routes.length ? `<ul class="mvd-machine__list">${state.routes.map((r) => routeRow(ctx, r, can.edit, has(WATCH))).join("")}</ul>` : `<p class="ds-muted">${esc(t("system.machine_routes.none"))}</p>`}
    ${can.rollback ? `<p><button class="ds-btn" type="button" data-mr-rollback>${esc(t("system.machine_routes.rollback"))}</button></p>` : ""}
    ${can.edit ? `<details class="mvd-mon-more"><summary>${esc(t("system.route.form_new"))}</summary>${form(ctx, can, machine)}</details>` : ""}
    <div data-mr-plan></div>`;

  const planBox = box.querySelector("[data-mr-plan]");
  const reload = (text = "") => renderMachineRoutes(ctx, box, machine, has, text);

  async function review(change, errorBox) {
    if (errorBox) errorBox.textContent = "";
    const body = { ...change, revision: state.revision };
    let plan;
    try {
      plan = await ctx.json(`${base}/preview`, { method: "POST", body: JSON.stringify(body) });
    } catch (error) {
      if (error.signin) return ctx.signin();
      const text = errorText(ctx, error);
      if (errorBox) errorBox.textContent = text;
      else planBox.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(text)}</p>`;
      return null;
    }
    planBox.innerHTML = planCard(ctx, plan, can);
    const apply = planBox.querySelector("[data-mr-apply]");
    const ack = planBox.querySelector("[data-mr-ack]");
    ack?.addEventListener("change", () => { apply.disabled = !(ack.checked && can.publish); });
    planBox.querySelector("[data-mr-discard]").addEventListener("click", () => { planBox.innerHTML = ""; });
    apply.addEventListener("click", async () => {
      apply.disabled = true;
      const sent = { ...body, plan_id: plan.plan_id, acknowledge_public: Boolean(ack?.checked) };
      try {
        await ctx.json(`${base}/apply`, { method: "POST", body: JSON.stringify(sent) });
      } catch (error) {
        if (error.signin) return ctx.signin();
        planBox.querySelector("[data-mr-plan-error]").textContent = errorText(ctx, error);
        if (["stale", "plan_changed", "approval_required"].includes(error.detail?.code)) apply.hidden = true;
        else apply.disabled = false;
        return null;
      }
      return reload(t("system.machine_routes.saved"));
    });
    planBox.querySelector("h3").focus?.();
    return null;
  }

  box.querySelector("[data-mr-form]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const f = event.currentTarget;
    const errorBox = f.querySelector("[data-mr-form-error]");
    const raw = f.elements.port.value.trim();
    const port = /^\d{1,5}$/.test(raw) ? Number(raw) : NaN;
    if (!Number.isInteger(port)) {
      errorBox.textContent = t("system.error.port_invalid");
      return;
    }
    const route = {
      domain: f.elements.domain.value.trim().toLowerCase(),
      path: f.elements.path.value.trim() || "/",
      port,
      transport: f.elements.transport.value,
      access: f.elements.access.value,
    };
    review({ action: "save_route", route }, errorBox);
  });
  box.querySelectorAll("[data-mr-remove]").forEach((button) => {
    button.addEventListener("click", () => review({ action: "remove_route", route_id: button.dataset.mrRemove }));
  });
  box.querySelector("[data-mr-rollback]")?.addEventListener("click", () => review({ action: "rollback" }));
  box.querySelector("[data-mr-resume]")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await ctx.json(`${base}/resume`, { method: "POST", body: "{}" });
    } catch (error) {
      if (error.signin) return ctx.signin();
      button.disabled = false;
      planBox.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(errorText(ctx, error))}</p>`;
      return null;
    }
    return reload(t("system.machine_routes.resumed"));
  });
  // While the agent has not answered, look again now and then, but never redraw over a review
  // or a form the person has started to fill in.
  const started = box.querySelector("[data-mr-form]");
  if (started) {
    const mark = () => { started.dataset.edited = "1"; };
    started.addEventListener("input", mark);
    started.addEventListener("change", mark);
  }
  const generation = String(Number(box.dataset.generation || 0) + 1);
  box.dataset.generation = generation;
  if (machineRouteStatus(state) === "waiting") {
    const current = () => box.isConnected && box.dataset.generation === generation;
    const busy = () => {
      const f = box.querySelector("[data-mr-form]");
      return planBox.innerHTML !== "" || Boolean(f && (f.dataset.edited === "1" || f.contains(document.activeElement)));
    };
    const again = async () => {
      // Stop when the page moved on, or a newer drawing took over.
      if (!current()) return;
      if (busy()) return void setTimeout(again, POLL_MS);
      const drawn = await renderMachineRoutes(ctx, box, machine, has, "", () => current() && !busy());
      if (drawn === "busy" && current()) setTimeout(again, POLL_MS);
    };
    setTimeout(again, POLL_MS);
  }
  return null;
}
