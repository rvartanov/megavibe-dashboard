// The Roles page: the estate's roles (ONE, concierge...), their rights and who fills them,
// and connecting an AI service as a role (ADR 0003 decisions 1 to 5 and 9).
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { needsSignIn } from "/static/oauth.js";

const API = "/api/core/estate";
// The same rule as mvd.core.identity.NAME, so the browser says it before the server refuses.
const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
const MODES = ["free", "report", "approve"];
const MODE_ICON = { free: "circle-check", report: "scroll-text", approve: "shield" };
const ICONS = ["circle-check", "clock", "scroll-text", "shield", "bell", "triangle-alert"];
const WAKE_KINDS = ["none", "webhook", "schedule"];

function errorText(ctx, error) {
  if (error?.detail?.code === "approval_required") return ctx.t("roles.error.approval_required");
  if (needsSignIn(error)) return ctx.t("error.strong_sign_in");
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

// How an agent that fills a role is woken (ADR 0009 decision 5): a quiet line, and for whoever
// may set it a small form. A webhook's secret is shown once, after saving.
function wakeText(ctx, option) {
  if (!option) return ctx.t("roles.wake.state.none");
  if (option.kind === "schedule") return ctx.t("roles.wake.state.schedule", { minutes: option.every_minutes });
  return ctx.t("roles.wake.state.webhook");
}

function wakePart(ctx, principal, option, can) {
  const failing = option?.failures
    ? ` ${quietIcon(ctx, "triangle-alert", ctx.t("roles.wake.failing", { error: option.last_error || "" }))}`
    : "";
  const line = `<br><span class="ds-muted">${quietIcon(ctx, "bell", ctx.t("roles.wake.label"))} ${esc(wakeText(ctx, option))}</span>${failing}`;
  if (!can.wake) return line;
  const current = option?.kind || "none";
  const choices = WAKE_KINDS.map((k) => `<option value="${k}"${k === current ? " selected" : ""}>${esc(ctx.t(`roles.wake.${k}`))}</option>`).join("");
  return `${line}<details class="mvd-case-close"><summary>${esc(ctx.t("roles.wake.change"))}</summary>
    <form class="mvd-route-form" data-wake="${esc(principal)}">
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.wake.label"))}</span><select class="ds-select" name="kind">${choices}</select></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.wake.url"))}</span>
    <input class="ds-input" name="url" type="url" maxlength="500" placeholder="https://" value="${esc(option?.url || "")}" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(ctx.t("roles.wake.url_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.wake.minutes"))}</span>
    <input class="ds-input" name="minutes" type="number" min="5" max="1440" value="${esc(String(option?.every_minutes || 30))}"></label>
    <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(ctx.t("roles.save"))}</button></div></form></details>`;
}

function assignmentRow(ctx, assignment, names, can, extra) {
  const who = assignment.principal ? names.get(assignment.principal) || assignment.principal : assignment.group;
  const until = assignment.ends_at ? ` <span class="ds-muted">${esc(ctx.t("roles.assignment.until", { date: formatDay(assignment.ends_at) }))}</span>` : "";
  const end = can.manage
    ? `<button class="ds-btn" type="button" data-end="${esc(assignment.id)}" aria-label="${esc(ctx.t("roles.assignment.end_named", { name: who }))}">${esc(ctx.t("roles.assignment.end"))}</button>`
    : "";
  const wake = assignment.principal && extra.agents.has(assignment.principal) && extra.seeWake
    ? wakePart(ctx, assignment.principal, extra.wakes.get(assignment.principal), can)
    : "";
  return `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(who)}</strong>${until}${wake}</span>${end}</li>`;
}

function modeOptions(ctx) {
  return MODES.map((m) => `<option value="${m}">${esc(ctx.t(`roles.mode.${m}`))}</option>`).join("");
}

function roleCard(ctx, role, names, can, extra) {
  const state = role.active ? ctx.t("roles.active") : ctx.t("roles.paused");
  const open = role.assignments.filter((a) => !a.ended_at);
  const grants = role.grants.length
    ? `<ul class="mvd-role__list">${role.grants.map((g) => grantRow(ctx, g)).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("roles.grants.empty"))}</p>`;
  const filled = open.length
    ? `<ul class="mvd-role__list">${open.map((a) => assignmentRow(ctx, a, names, can, extra)).join("")}</ul>`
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
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("roles.connect.submit"))}</button></div></form></details>`
    : "";
  return `<li class="ds-card mvd-role">
    <h2>${quietIcon(ctx, role.active ? "circle-check" : "clock", state)} ${esc(role.name)}</h2>
    ${role.description ? `<p>${esc(role.description)}</p>` : ""}
    <p class="ds-muted">${esc(state)}</p>
    <h3>${esc(ctx.t("roles.grants"))}</h3>${grants}
    <h3>${esc(ctx.t("roles.assignments"))}</h3>${filled}
    <div class="mvd-form-actions">${toggle}</div>${grantForm}${connectForm}</li>`;
}

// A credential is shown once. Until the person says they copied it, it stays on the page
// through every re-render (in memory only, never in storage), so editing another role
// cannot make it disappear while the connection keeps working.
const unseen = new Map();

function credentialBox(ctx, key, entry) {
  const { answer, role } = entry;
  const rows = answer.via === "url"
    ? `<label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.url"))}</span>
        <input class="ds-input" readonly value="${esc(location.origin + answer.path)}"></label>`
    : `<label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.address"))}</span>
        <input class="ds-input" readonly value="${esc(`${location.origin}/mcp`)}"></label>
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.credential.token"))}</span>
        <input class="ds-input" readonly value="${esc(answer.token)}"></label>`;
  return `<div class="ds-callout ds-callout--success">
    <p><strong>${esc(ctx.t("roles.credential.for", { name: entry.name, role }))}</strong></p>
    <p>${esc(ctx.t("roles.credential.once"))}</p>${rows}
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-copied="${esc(key)}">${esc(ctx.t("roles.credential.copied"))}</button></div></div>`;
}

function secretBox(ctx, key, entry) {
  return `<div class="ds-callout ds-callout--success">
    <p><strong>${esc(ctx.t("roles.wake.secret_for", { name: entry.name }))}</strong></p>
    <p>${esc(ctx.t("roles.wake.secret_once"))}</p>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("roles.wake.secret"))}</span>
    <input class="ds-input" readonly value="${esc(entry.secret)}"></label>
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-copied="${esc(key)}">${esc(ctx.t("roles.credential.copied"))}</button></div></div>`;
}

export async function showRoles(ctx) {
  const { main, t } = ctx;
  await Promise.all(ICONS.map(ctx.loadIcon));
  const me = await ctx.json("/api/core/me");
  const actions = new Set(me.actions);
  const can = {
    manage: actions.has("core.role.manage"),
    grant: actions.has("core.grant.manage"),
    wake: actions.has("core.wake.manage"),
  };
  // Wake options are optional on this page: a grant scoped to one entity cannot list them
  // all, so a refused lookup hides them instead of breaking the page.
  const [roles, people, wakeList] = await Promise.all([
    ctx.json(`${API}/roles`),
    actions.has("core.principal.read") ? ctx.json("/api/core/principals") : Promise.resolve([]),
    actions.has("core.wake.read")
      ? ctx.json("/api/core/wake").then(
          (a) => a.options,
          (e) => {
            if (e.signin) throw e;
            return null;
          },
        )
      : Promise.resolve(null),
  ]);
  const seeWake = wakeList !== null;
  const names = new Map(people.map((p) => [p.id, p.name]));
  const extra = {
    seeWake,
    agents: new Set(people.filter((p) => p.kind === "agent").map((p) => p.id)),
    wakes: new Map((wakeList || []).map((o) => [o.principal, o])),
  };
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
    ? `<ul class="mvd-roles">${roles.map((r) => roleCard(ctx, r, names, can, extra)).join("")}</ul>`
    : `<p>${esc(t("roles.empty"))}</p>`;
  // Only the person who connected sees it again; another sign-in in this tab never does.
  for (const [key, entry] of unseen) if (entry.by !== me.id) unseen.delete(key);
  const credentials = [...unseen].map(([key, entry]) => (entry.secret ? secretBox(ctx, key, entry) : credentialBox(ctx, key, entry))).join("");
  main.innerHTML = `<h1>${esc(t("roles.title"))}</h1><p>${esc(t("roles.intro"))}</p>
    <p id="roles-status" role="status"></p>${credentials}${createForm}${list}`;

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
  for (const button of main.querySelectorAll("button[data-copied]")) {
    button.addEventListener("click", () => {
      unseen.delete(button.dataset.copied);
      button.closest(".ds-callout").remove();
    });
  }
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
  for (const form of main.querySelectorAll("form[data-wake]")) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (form.dataset.busy) return;
      form.dataset.busy = "1";
      const data = new FormData(form);
      const principal = form.dataset.wake;
      const url = `/api/core/wake/${encodeURIComponent(principal)}`;
      const kind = data.get("kind");
      try {
        if (kind === "none") {
          await ctx.json(url, { method: "DELETE" });
        } else {
          const body = kind === "webhook" ? { kind, url: data.get("url").trim() } : { kind, every_minutes: Number(data.get("minutes")) };
          const answer = await send(url, "PUT", body);
          if (answer.secret) unseen.set(`wake:${principal}`, { secret: answer.secret, name: names.get(principal) || principal, by: me.id });
        }
        await again("roles.wake.saved");
      } catch (error) {
        delete form.dataset.busy;
        say(errorText(ctx, error));
      }
    });
  }
  for (const form of main.querySelectorAll("form[data-connect]")) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const data = new FormData(form);
      const role = form.dataset.connect;
      const name = data.get("name").trim();
      try {
        const answer = await send(`${API}/roles/${encodeURIComponent(role)}/connections`, "POST", {
          name, via: data.get("via"), days: Number(data.get("days")),
        });
        const roleName = roles.find((r) => r.id === role)?.name || role;
        unseen.set(answer.assignment, { answer, name, role: roleName, by: me.id });
        await again("roles.connect.done");
        main.querySelector(`[data-copied="${CSS.escape(answer.assignment)}"]`)?.closest(".ds-callout")?.querySelector("input")?.focus();
      } catch (error) {
        say(needsSignIn(error) ? t("roles.connect.sign_in_again") : errorText(ctx, error));
      }
    });
  }
}
