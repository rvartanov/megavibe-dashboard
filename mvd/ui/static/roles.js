// The Roles page: the estate's roles (ONE, concierge...), their rights and who fills them,
// and connecting an AI service as a role (ADR 0003 decisions 1 to 5 and 9).
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";

const API = "/api/core/estate";
// The same rule as mvd.core.identity.NAME, so the browser says it before the server refuses.
const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
const MODES = ["free", "report", "approve"];
const MODE_ICON = { free: "circle-check", report: "scroll-text", approve: "shield" };
const ICONS = ["circle-check", "clock", "scroll-text", "shield"];

function errorText(ctx, error) {
  if (error?.detail?.code === "approval_required") return ctx.t("roles.error.approval_required");
  if (error?.status === 403) return ctx.t("roles.error.forbidden");
  if (error?.status === 400 && typeof error.detail === "string") return ctx.t("roles.error.refused", { reason: error.detail });
  return ctx.t("roles.error.generic");
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

function grantText(ctx, grant) {
  const what = grant.role ? ctx.t("roles.grant.template", { name: grant.role }) : grant.pattern;
  return grant.scope ? ctx.t("roles.grant.scoped", { what, scope: grant.scope }) : what;
}

function grantRow(ctx, grant) {
  const mode = ctx.t(`roles.mode.${grant.mode}`);
  return `<li>${quietIcon(ctx, MODE_ICON[grant.mode] || "shield", mode)} <span>${esc(grantText(ctx, grant))}</span>
    <span class="ds-muted">${esc(mode)}</span></li>`;
}

function assignmentRow(ctx, assignment, names, can) {
  const who = assignment.principal ? names.get(assignment.principal) || assignment.principal : assignment.group;
  const until = assignment.ends_at ? ` <span class="ds-muted">${esc(ctx.t("roles.assignment.until", { date: formatDay(assignment.ends_at) }))}</span>` : "";
  const end = can.manage
    ? `<button class="ds-btn" type="button" data-end="${esc(assignment.id)}" aria-label="${esc(ctx.t("roles.assignment.end_named", { name: who }))}">${esc(ctx.t("roles.assignment.end"))}</button>`
    : "";
  return `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(who)}</strong>${until}</span>${end}</li>`;
}

function modeOptions(ctx) {
  return MODES.map((m) => `<option value="${m}">${esc(ctx.t(`roles.mode.${m}`))}</option>`).join("");
}

function roleCard(ctx, role, names, can) {
  const state = role.active ? ctx.t("roles.active") : ctx.t("roles.paused");
  const open = role.assignments.filter((a) => !a.ended_at);
  const grants = role.grants.length
    ? `<ul class="mvd-role__list">${role.grants.map((g) => grantRow(ctx, g)).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("roles.grants.empty"))}</p>`;
  const filled = open.length
    ? `<ul class="mvd-role__list">${open.map((a) => assignmentRow(ctx, a, names, can)).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("roles.assignments.empty"))}</p>`;
  const toggle = can.manage
    ? `<button class="ds-btn" type="button" data-active="${role.active ? "0" : "1"}" data-role="${esc(role.id)}">${esc(ctx.t(role.active ? "roles.pause" : "roles.resume"))}</button>`
    : "";
  const grantForm = can.grant
    ? `<details><summary>${esc(ctx.t("roles.grant.add"))}</summary>
        <form class="mvd-route-form" data-grant="${esc(role.id)}">
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.grant.pattern"))}</span>
        <input class="ds-input" name="pattern" required maxlength="200" autocomplete="off"><span class="ds-hint">${esc(ctx.t("roles.grant.pattern_hint"))}</span></label>
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.grant.mode"))}</span>
        <select class="ds-select" name="mode">${modeOptions(ctx)}</select></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("roles.save"))}</button></div></form></details>`
    : "";
  const connectForm = can.manage
    ? `<details><summary>${esc(ctx.t("roles.connect.title"))}</summary>
        <p class="ds-muted">${esc(ctx.t("roles.connect.intro"))}</p>
        <form class="mvd-route-form" data-connect="${esc(role.id)}">
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.connect.name"))}</span>
        <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(ctx.t("roles.connect.name_hint"))}</span></label>
        <fieldset class="ds-field"><legend class="ds-label">${esc(ctx.t("roles.connect.via"))}</legend>
        <label class="ds-check"><input type="radio" name="via" value="bearer" checked> ${esc(ctx.t("roles.connect.via_bearer"))}</label>
        <label class="ds-check"><input type="radio" name="via" value="url"> ${esc(ctx.t("roles.connect.via_url"))}</label></fieldset>
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.connect.days"))}</span>
        <input class="ds-input" name="days" type="number" min="1" max="365" value="90" required></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("roles.connect.submit"))}</button></div></form>
        <div data-credential="${esc(role.id)}"></div></details>`
    : "";
  return `<li class="ds-card mvd-role">
    <h2>${quietIcon(ctx, role.active ? "circle-check" : "clock", state)} ${esc(role.name)}</h2>
    ${role.description ? `<p>${esc(role.description)}</p>` : ""}
    <p class="ds-muted">${esc(state)}</p>
    <h3>${esc(ctx.t("roles.grants"))}</h3>${grants}
    <h3>${esc(ctx.t("roles.assignments"))}</h3>${filled}
    <div class="mvd-form-actions">${toggle}</div>${grantForm}${connectForm}</li>`;
}

// The credential is shown once: the full MCP address plus, for a bearer token, the token.
function showCredential(ctx, box, answer) {
  const base = `${location.origin}/mcp`;
  const rows = answer.via === "url"
    ? `<label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.url"))}</span>
        <input class="ds-input" readonly value="${esc(location.origin + answer.path)}"></label>`
    : `<label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.address"))}</span>
        <input class="ds-input" readonly value="${esc(base)}"></label>
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.token"))}</span>
        <input class="ds-input" readonly value="${esc(answer.token)}"></label>`;
  box.innerHTML = `<div class="ds-callout ds-callout--success" role="status">
    <p>${esc(ctx.t("roles.credential.once"))}</p>${rows}</div>`;
  box.querySelector("input")?.focus();
}

export async function showRoles(ctx) {
  const { main, t } = ctx;
  await Promise.all(ICONS.map(ctx.loadIcon));
  const me = await ctx.json("/api/core/me");
  const actions = new Set(me.actions);
  const can = { manage: actions.has("core.role.manage"), grant: actions.has("core.grant.manage") };
  const [roles, people] = await Promise.all([
    ctx.json(`${API}/roles`),
    actions.has("core.principal.read") ? ctx.json("/api/core/principals") : Promise.resolve([]),
  ]);
  const names = new Map(people.map((p) => [p.id, p.name]));
  const createForm = can.manage
    ? `<details><summary>${esc(t("roles.create"))}</summary>
        <form class="mvd-route-form" data-create>
        <label class="ds-field"><span class="ds-label">${esc(t("roles.name"))}</span>
        <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("roles.name_hint"))}</span></label>
        <label class="ds-field"><span class="ds-label">${esc(t("roles.description"))}</span>
        <input class="ds-input" name="description" maxlength="500" autocomplete="off"></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("roles.save"))}</button></div></form></details>`
    : "";
  const list = roles.length
    ? `<ul class="mvd-roles">${roles.map((r) => roleCard(ctx, r, names, can)).join("")}</ul>`
    : `<p>${esc(t("roles.empty"))}</p>`;
  main.innerHTML = `<h1>${esc(t("roles.title"))}</h1><p>${esc(t("roles.intro"))}</p>
    <p id="roles-status" role="status"></p>${createForm}${list}`;

  const say = (text) => { document.getElementById("roles-status").textContent = text; };
  const again = async (key) => { await showRoles(ctx); if (key) say(t(key)); };
  const send = (url, method, body) => ctx.json(url, { method, body: JSON.stringify(body) });

  main.querySelector("form[data-create]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    try {
      await send(`${API}/roles`, "POST", { name: data.get("name").trim(), description: data.get("description").trim() });
      await again("roles.created");
    } catch (error) { say(errorText(ctx, error)); }
  });
  for (const button of main.querySelectorAll("button[data-role]")) {
    button.addEventListener("click", async () => {
      try {
        await send(`${API}/roles/${encodeURIComponent(button.dataset.role)}/active`, "PUT", { active: button.dataset.active === "1" });
        await again("roles.saved");
      } catch (error) { say(errorText(ctx, error)); }
    });
  }
  for (const button of main.querySelectorAll("button[data-end]")) {
    button.addEventListener("click", async () => {
      try {
        await ctx.json(`${API}/assignments/${encodeURIComponent(button.dataset.end)}`, { method: "DELETE" });
        await again("roles.assignment.ended");
      } catch (error) { say(errorText(ctx, error)); }
    });
  }
  for (const form of main.querySelectorAll("form[data-grant]")) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new FormData(form);
      try {
        await send(`${API}/roles/${encodeURIComponent(form.dataset.grant)}/grants`, "POST", { pattern: data.get("pattern").trim(), mode: data.get("mode") });
        await again("roles.saved");
      } catch (error) { say(errorText(ctx, error)); }
    });
  }
  for (const form of main.querySelectorAll("form[data-connect]")) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new FormData(form);
      const role = form.dataset.connect;
      try {
        const answer = await send(`${API}/roles/${encodeURIComponent(role)}/connections`, "POST", {
          name: data.get("name").trim(), via: data.get("via"), days: Number(data.get("days")),
        });
        // Keep the page as it is: a re-render would lose the one-time credential.
        form.hidden = true;
        showCredential(ctx, main.querySelector(`[data-credential="${CSS.escape(role)}"]`), answer);
        say(t("roles.connect.done"));
      } catch (error) {
        say(error?.status === 403 && !error.detail?.code ? t("roles.connect.sign_in_again") : errorText(ctx, error));
      }
    });
  }
}
