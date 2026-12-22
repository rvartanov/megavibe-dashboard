// This server's own Caddy (a single-machine install, MVD_SYSTEM_CADDY): its routes with a Save,
// Preview, Apply flow, one step back, and a new check after a failure. Shown on the Machines
// page as "This server" (machines.js), only when that Caddy is set up.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";

const ACTION = {
  preview: "system.route.preview",
  publish: "system.route.publish",
  rollback: "system.route.rollback",
  recheck: "system.route.recheck",
  apply: "system.route.apply",
};
const ACCESS = ["local_http", "local_https", "tailnet", "funnel", "public"];
const ON_EDGE = new Set(["tailnet", "funnel"]);
const IS_PUBLIC = new Set(["funnel", "public"]);
const DEFAULT_EDGE_PORT = { tailnet: 8445, funnel: 8443 };
// One shape per access type, so the type never rests on colour alone.
const ACCESS_ICON = { local_http: "house", local_https: "shield", tailnet: "server", funnel: "triangle-alert", public: "octagon-alert" };
const ICONS = Object.values(ACCESS_ICON);
const DRAFT_KEY = "mvd.system.draft";

const quietIcon = (ctx, svg, name, cls) =>
  `<span class="mvd-state ${esc(cls)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${svg || ""}</span>`;
const accessName = (ctx, access) => ctx.t(`system.access.${access}`);
const accessIcon = (ctx, access) => quietIcon(ctx, ctx.icons.get(ACCESS_ICON[access]), accessName(ctx, access), `mvd-access mvd-access--${access}`);

function errorText(ctx, error) {
  const code = error?.detail?.code;
  const key = `system.error.${code}`;
  if (code && ctx.t(key) !== key) return ctx.t(key);
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

function routeRow(ctx, route, canEdit) {
  const name = `${route.domain}${route.path === "/" ? "" : route.path}`;
  const target = `${route.transport}://127.0.0.1:${route.port}`;
  const buttons = canEdit
    ? `<span class="mvd-route__actions">
        <button class="ds-btn" type="button" data-edit="${esc(route.id)}" aria-label="${esc(ctx.t("system.route.edit_named", { name }))}">${esc(ctx.t("system.route.edit"))}</button>
        <button class="ds-btn" type="button" data-remove="${esc(route.id)}" aria-label="${esc(ctx.t("system.route.remove_named", { name }))}">${esc(ctx.t("system.route.remove"))}</button></span>`
    : "";
  return `<li class="ds-card mvd-route">${accessIcon(ctx, route.access)}
    <span class="mvd-route__body"><strong>${esc(name)}</strong>
    <span class="ds-muted">${esc(ctx.t("system.route.address", { address: route.address }))}</span>
    <span class="ds-muted">${esc(ctx.t("system.route.target", { target }))}</span></span>${buttons}</li>`;
}

function accessOptions(ctx, can) {
  return ACCESS.map((access) => {
    const name = accessName(ctx, access);
    let reason = "";
    if (IS_PUBLIC.has(access) && !can.publish) reason = "system.access.needs_publish";
    else if (ON_EDGE.has(access) && !can.tailscale) reason = "system.access.needs_tailscale";
    else if (access === "public" && !can.publicPorts) reason = "system.access.needs_public";
    // An option that does not fit is greyed with its reason, not hidden.
    return reason
      ? `<option value="${esc(access)}" disabled>${esc(ctx.t(reason, { name }))}</option>`
      : `<option value="${esc(access)}">${esc(name)}</option>`;
  }).join("");
}

function routeForm(ctx, can, listeners) {
  const ports = listeners
    .filter((l) => l.loopback)
    .map((l) => `<option value="${esc(l.port)}">${esc(l.process ? ctx.t("system.discovery.option", { process: l.process }) : "")}</option>`)
    .join("");
  const unavailable = listeners.length === 0 ? `<p class="ds-hint">${esc(ctx.t("system.discovery.unavailable"))}</p>` : "";
  return `<form class="ds-card mvd-route-form" id="system-form" novalidate>
    <h3 id="system-form-title">${esc(ctx.t("system.route.form_new"))}</h3>
    <input type="hidden" name="id">
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.field.domain"))}</span>
      <input class="ds-input" name="domain" required maxlength="253" autocomplete="off" autocapitalize="none" spellcheck="false">
      <span class="ds-hint">${esc(ctx.t("system.field.domain.hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.field.path"))}</span>
      <input class="ds-input" name="path" value="/" maxlength="255" autocomplete="off" autocapitalize="none" spellcheck="false">
      <span class="ds-hint">${esc(ctx.t("system.field.path.hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.field.port"))}</span>
      <input class="ds-input" name="port" required inputmode="numeric" list="system-ports" autocomplete="off">
      <datalist id="system-ports">${ports}</datalist>
      <span class="ds-hint">${esc(ctx.t("system.field.port.hint"))}</span>${unavailable}</label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.field.transport"))}</span>
      <select class="ds-select" name="transport"><option value="http">${esc(ctx.t("system.transport.http"))}</option>
      <option value="https">${esc(ctx.t("system.transport.https"))}</option></select></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("system.field.access"))}</span>
      <select class="ds-select" name="access" aria-describedby="system-access-about">${accessOptions(ctx, can)}</select>
      <span class="ds-hint" id="system-access-about"></span></label>
    <label class="ds-field" id="system-edge-field" hidden><span class="ds-label">${esc(ctx.t("system.field.edge_port"))}</span>
      <input class="ds-input" name="edge_port" inputmode="numeric" autocomplete="off">
      <span class="ds-hint">${esc(ctx.t("system.field.edge_port.hint"))}</span></label>
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("system.route.save"))}</button>
      <button class="ds-btn" type="button" id="system-cancel">${esc(ctx.t("system.route.cancel"))}</button></p>
    <p id="system-form-error" role="alert"></p></form>`;
}

function planRoutes(ctx, routes) {
  return routes.length
    ? `<ul class="mvd-plan__routes">${routes.map((r) => `<li>${accessIcon(ctx, r.access)} <span>${esc(r.domain)}${esc(r.path === "/" ? "" : r.path)}</span> <span class="ds-muted">${esc(accessName(ctx, r.access))}</span></li>`).join("")}</ul>`
    : "";
}

function planCard(ctx, plan, can) {
  const notes = plan.notes.map((n) => `<li>${esc(ctx.t(`system.note.${n}`))}</li>`).join("");
  const publicBlock = plan.public
    ? `<label class="ds-check"><input type="checkbox" id="system-ack"> <span>${esc(ctx.t("system.preview.public_confirm"))}</span></label>
       ${can.publish ? "" : `<p class="ds-callout ds-callout--warning" role="status">${esc(ctx.t("system.preview.needs_publish"))}</p>`}`
    : "";
  return `<section class="ds-card mvd-plan" aria-labelledby="system-plan-title">
    <h3 id="system-plan-title">${esc(ctx.t("system.preview.title"))}</h3>
    <p>${esc(ctx.t("system.preview.nothing_applied"))}</p>
    <p>${esc(ctx.t("system.preview.summary", { changed: plan.changed.length, removed: plan.removed.length }))}</p>
    ${planRoutes(ctx, [...plan.changed, ...plan.removed])}
    <ul class="mvd-plan__notes">${notes}</ul>
    <details><summary>${esc(ctx.t("system.preview.details"))}</summary><pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(ctx.t("system.preview.details"))}">${esc(plan.diff)}</pre></details>
    ${publicBlock}
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" id="system-apply"${plan.public ? " disabled" : ""}>${esc(ctx.t("system.preview.apply"))}</button>
      <button class="ds-btn" type="button" id="system-discard">${esc(ctx.t("system.preview.discard"))}</button></p>
    <p id="system-plan-error" role="alert"></p></section>`;
}

function banner(ctx, status) {
  const runtime = status.runtime;
  const tone = runtime === "up" ? "success" : runtime === "down" ? "danger" : "info";
  const lines = [`<p>${esc(ctx.t(`system.runtime.${runtime}`))}</p>`];
  // A missing server setting points to Settings, never to an environment variable (product.md 0.4).
  if (runtime === "not_configured") lines.push(`<p><a href="#/settings">${esc(ctx.t("settings.set_up_link"))}</a></p>`);
  if (status.last_apply.frozen) lines.push(`<p>${esc(ctx.t("system.frozen"))}</p>`);
  else if (status.last_apply.last_ok === false) lines.push(`<p>${esc(ctx.t("system.last_failed"))}</p>`);
  return `<div class="ds-callout ds-callout--${tone}" role="status"><div class="ds-callout__body">${lines.join("")}</div></div>`;
}

const readDraft = () => {
  try {
    return JSON.parse(sessionStorage.getItem(DRAFT_KEY) || "null");
  } catch {
    return null;
  }
};

// Draws into ``box``; ``has(action)`` says what the person may do.
export async function renderOwnCaddy(ctx, box, has, message = "") {
  const { t } = ctx;
  const [status, routes] = await Promise.all([ctx.json("/api/system/status"), ctx.json("/api/system/routes"), ...ICONS.map(ctx.loadIcon)]);
  const live = status.configured && !status.last_apply.frozen;
  const can = {
    edit: live && has(ACTION.preview) && (has(ACTION.apply) || has(ACTION.publish)),
    publish: has(ACTION.publish),
    rollback: live && has(ACTION.preview) && has(ACTION.rollback),
    recheck: status.configured && status.last_apply.frozen && has(ACTION.recheck),
    tailscale: status.capabilities.tailscale,
    publicPorts: status.capabilities.public,
  };
  const discovery = can.edit ? await ctx.json("/api/system/discovery") : { listeners: [] };
  const rollbackNote = status.rollback_available ? "" : `<span class="ds-hint">${esc(t("system.rollback.none"))}</span>`;
  box.innerHTML = `${banner(ctx, status)}
    <p id="system-message" role="status">${esc(message)}</p>
    ${can.recheck ? `<p class="mvd-form-actions"><button class="ds-btn" type="button" id="system-recheck">${esc(t("system.recheck.button"))}</button></p>` : ""}
    <h2>${esc(t("system.routes.title"))}</h2>
    ${routes.routes.length ? `<ul class="mvd-routes" aria-label="${esc(t("system.routes.title"))}">${routes.routes.map((r) => routeRow(ctx, r, can.edit)).join("")}</ul>` : `<p>${esc(t("system.routes.none"))}</p>`}
    <p class="mvd-form-actions">
      ${can.edit ? `<button class="ds-btn ds-btn--primary" type="button" id="system-add">${esc(t("system.routes.add"))}</button>` : ""}
      ${can.rollback ? `<button class="ds-btn" type="button" id="system-rollback"${status.rollback_available ? "" : " disabled"}>${esc(t("system.rollback.button"))}</button>${rollbackNote}` : ""}</p>
    <div id="system-editor">${can.edit ? routeForm(ctx, can, discovery.listeners) : ""}</div>
    <div id="system-plan"></div>`;
  const reload = (said) => renderOwnCaddy(ctx, box, has, said);
  const page = { ctx, box, can, reload, revision: routes.revision, routes: routes.routes };
  if (can.edit) bindEditor(page);
  box.querySelector("#system-rollback")?.addEventListener("click", () => review(page, { action: "rollback" }, "/api/system/routes/rollback"));
  box.querySelector("#system-recheck")?.addEventListener("click", async () => {
    try {
      await ctx.json("/api/system/recheck", { method: "POST", body: "{}" });
    } catch (error) {
      if (error.signin) return ctx.signin();
      box.querySelector("#system-message").textContent = errorText(ctx, error);
      return null;
    }
    return reload(t("system.recheck.done"));
  });
}

// -- the route form -------------------------------------------------------------------------

function bindEditor(page) {
  const { ctx, box } = page;
  const form = box.querySelector("#system-form");
  const plan = box.querySelector("#system-plan");
  form.hidden = true;
  const edgeField = form.querySelector("#system-edge-field");
  const about = form.querySelector("#system-access-about");
  const syncAccess = () => {
    const access = form.elements.access.value;
    edgeField.hidden = !ON_EDGE.has(access);
    about.textContent = ctx.t(`system.access.${access}.about`);
    if (ON_EDGE.has(access) && !form.elements.edge_port.value) form.elements.edge_port.value = DEFAULT_EDGE_PORT[access];
  };
  const saveDraft = () => sessionStorage.setItem(DRAFT_KEY, JSON.stringify(Object.fromEntries(new FormData(form))));
  const close = () => {
    sessionStorage.removeItem(DRAFT_KEY);
    form.hidden = true;
    plan.innerHTML = "";
  };
  const open = (values = {}) => {
    form.reset();
    for (const [name, value] of Object.entries(values)) if (form.elements[name] && value != null) form.elements[name].value = value;
    if (!form.elements.access.value || form.elements.access.selectedOptions[0]?.disabled) form.elements.access.selectedIndex = 0;
    form.querySelector("#system-form-title").textContent = ctx.t(values.id ? "system.route.form_edit" : "system.route.form_new");
    form.hidden = false;
    syncAccess();
    plan.innerHTML = "";
    form.elements.domain.focus();
  };
  form.elements.access.addEventListener("change", syncAccess);
  form.addEventListener("input", saveDraft);
  form.addEventListener("change", saveDraft);
  box.querySelector("#system-add").addEventListener("click", () => open());
  form.querySelector("#system-cancel").addEventListener("click", close);
  for (const button of box.querySelectorAll("button[data-edit]")) {
    button.addEventListener("click", () => {
      const route = page.routes.find((r) => r.id === button.dataset.edit);
      if (route) open({ ...route, edge_port: route.edge_port ?? "" });
    });
  }
  for (const button of box.querySelectorAll("button[data-remove]")) {
    button.addEventListener("click", () => review(page, { action: "remove_route", route_id: button.dataset.remove }, "/api/system/routes/apply"));
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const access = String(data.get("access"));
    const route = {
      domain: String(data.get("domain")).trim(),
      path: String(data.get("path")).trim() || "/",
      port: Number(String(data.get("port")).trim()),
      transport: String(data.get("transport")),
      access,
      edge_port: ON_EDGE.has(access) && String(data.get("edge_port")).trim() ? Number(String(data.get("edge_port")).trim()) : null,
    };
    if (data.get("id")) route.id = String(data.get("id"));
    review(page, { action: "save_route", route }, "/api/system/routes/apply", form.querySelector("#system-form-error"));
  });
  const draft = readDraft();
  if (draft) open(draft);
}

// Save, then Preview: nothing is applied until the person presses Apply.
async function review(page, change, applyUrl, errorBox) {
  const { ctx, box, can } = page;
  const plan = box.querySelector("#system-plan");
  const show = (text) => {
    if (errorBox) errorBox.textContent = text;
    else plan.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(text)}</p>`;
  };
  if (errorBox) errorBox.textContent = "";
  let preview;
  try {
    preview = await ctx.json("/api/system/routes/preview", { method: "POST", body: JSON.stringify({ ...change, revision: page.revision }) });
  } catch (error) {
    if (error.signin) return ctx.signin();
    return show(errorText(ctx, error));
  }
  plan.innerHTML = planCard(ctx, preview, can);
  const apply = plan.querySelector("#system-apply");
  const ack = plan.querySelector("#system-ack");
  ack?.addEventListener("change", () => { apply.disabled = !(ack.checked && can.publish); });
  plan.querySelector("#system-discard").addEventListener("click", () => { plan.innerHTML = ""; });
  apply.addEventListener("click", async () => {
    apply.disabled = true;
    const body = { ...change, revision: page.revision, plan_id: preview.plan_id, acknowledge_public: Boolean(ack?.checked) };
    if (change.action === "rollback") delete body.action;
    try {
      await ctx.json(applyUrl, { method: "POST", body: JSON.stringify(body) });
    } catch (error) {
      if (error.signin) return ctx.signin();
      plan.querySelector("#system-plan-error").textContent = errorText(ctx, error);
      if (["stale", "plan_changed"].includes(error.detail?.code)) apply.hidden = true;
      else apply.disabled = false;
      return null;
    }
    sessionStorage.removeItem(DRAFT_KEY);
    return page.reload(ctx.t("system.applied"));
  });
  plan.querySelector("h3").scrollIntoView?.({ block: "nearest" });
}
