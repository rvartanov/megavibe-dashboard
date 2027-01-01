// The Roles page (docs/design/product.md 2.10): the jobs in the estate (director, concierge...) and
// exactly what each may do (ADR 0003). #/roles is the list, #/roles/<id> one role. Connecting
// an AI service and waking it are on the page Who. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { formatDay } from "/static/ds/js/i18n.js";
import {
  ACCESS_ICONS, API, NAME_PATTERN, bindRights, changer, confirmPart, errorText, idFromHash, loadRights, onEach, optional, quietIcon, rights,
  rightsPart, bindDisplayName, displayNamePart, send, technicalName,
} from "/static/access.js";
import { agentShown, loadDisplayNames, roleShown } from "/static/actor.js";
import { roleMayPart } from "/static/may.js";
import { bindRoleVault, loadRoleVault, outsideVault, roleVaultPart } from "/static/vault_reach.js";

const PAGE = "#/roles";
const MANAGE = "core.role.manage";
const PRESETS = ["", "viewer"];

const open = (role) => role.assignments.filter((a) => !a.ended_at && (!a.ends_at || Date.parse(a.ends_at) > Date.now()));
const holderName = (a) => (a.principal_name && agentShown(a.principal_name)) || a.group_name || a.group || a.principal;

function roleRow(ctx, role) {
  const { t } = ctx;
  const names = open(role).map(holderName);
  const facts = [names.length ? t("roles.filled", { names: names.join(", ") }) : t("roles.assignments.empty"), t("roles.count", { count: role.grants.length })];
  return `<li><a class="mvd-mon-row" href="${PAGE}/${esc(role.id)}">${quietIcon(ctx, role.active ? "circle-check" : "clock", t(role.active ? "roles.active" : "roles.paused"), role.active ? "healthy" : "unknown")}
    <span class="mvd-mon-row__body"><strong>${esc(roleShown(role.name))}</strong>${technicalName(ctx, role)}${role.alias ? `<span>${esc(t("roles.also", { name: role.alias }))}</span>` : ""}${role.description ? `<span>${esc(role.description)}</span>` : ""}
    <span class="ds-muted">${esc(facts.join(" · "))}</span></span></a></li>`;
}

async function showList(ctx) {
  const { t, main } = ctx;
  const { may } = await rights(ctx);
  const roles = await ctx.json(`${API}/estate/roles`);
  const presets = PRESETS.filter((p) => !p || may("core.grant.manage"));
  main.innerHTML = `<h1>${esc(t("roles.title"))}</h1><p>${esc(t("roles.intro"))}</p><p id="roles-status" role="status"></p>
    ${may(MANAGE) ? `<details class="mvd-mon-more"><summary>${esc(t("roles.create"))}</summary><form class="mvd-route-form" data-create>
      <label class="ds-field"><span class="ds-label">${esc(t("roles.name"))}</span>
      <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("roles.name_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("roles.description"))}</span>
      <input class="ds-input" name="description" maxlength="500" autocomplete="off"></label>
      ${presets.length > 1 ? `<fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("roles.preset"))}</legend>
        ${presets.map((p) => `<label class="ds-check"><input type="radio" name="preset" value="${p}"${p ? "" : " checked"}> ${esc(t(`roles.preset.${p || "empty"}`))}</label>`).join("")}</fieldset>` : ""}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("roles.create_submit"))}</button></div></form></details>` : ""}
    ${roles.length ? `<ul class="mvd-mon-list">${roles.map((r) => roleRow(ctx, r)).join("")}</ul>` : figurePage(`<p>${esc(t("roles.empty"))}</p>`)}`;
  onEach(main)("form[data-create]", "submit", async (form, data) => {
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    try {
      const preset = data.get("preset");
      const made = await send(ctx, `${API}/estate/roles`, "POST", { name: data.get("name").trim(), description: data.get("description").trim(), ...(preset ? { preset } : {}) });
      location.hash = `${PAGE}/${made.id}`;
    } catch (error) {
      if (error.signin) return ctx.signin();
      button.disabled = false;
      document.getElementById("roles-status").textContent = errorText(ctx, error);
    }
  });
}

function filledPart(ctx, role, people, may, me) {
  const { t } = ctx;
  const page = { agent: "#/who", person: "#/who" }; // a machine or group has no page there
  const filled = open(role);
  const rows = filled.map((a) => {
    const name = `<strong>${esc(holderName(a))}</strong>`;
    const linked = page[a.principal_kind] && may("core.principal.read") ? `<a href="${page[a.principal_kind]}/${esc(a.principal)}">${name}</a>` : name;
    const until = a.ends_at ? `<span class="ds-muted">${esc(t("roles.assignment.until", { date: formatDay(a.ends_at) }))}</span>` : "";
    const end = may(MANAGE)
      ? confirmPart(ctx, { label: t("roles.assignment.end"), named: t("roles.assignment.end_named", { name: holderName(a) }), text: t("roles.assignment.end_text", { name: holderName(a) }), attr: `data-end="${esc(a.id)}"` })
      : "";
    return `<li class="mvd-route"><span class="mvd-route__body">${linked}${until}</span>${end}</li>`;
  }).join("");
  // Nobody gives a role to themselves or to a person they added, so those are not in the list.
  const free = people.filter((p) => p.kind === "person" && p.active && p.id !== me.id && !p.added_by_you && !filled.some((a) => a.principal === p.id));
  const add = may(MANAGE) && role.active
    ? `${free.length ? `<details class="mvd-mon-more"><summary>${esc(t("roles.assign"))}</summary><form class="mvd-route-form" data-assign>
      <label class="ds-field"><span class="ds-label">${esc(t("roles.assign.person"))}</span>
      <select class="ds-select" name="principal">${free.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join("")}</select></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.role.give"))}</button></div></form></details>` : ""}
      <p><a href="#/who/connect?role=${esc(role.id)}">${esc(t("agents.connect"))}</a></p>`
    : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("roles.assignments"))}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("roles.assignments.empty"))}</p>`}${add}</section>`;
}

// What the role is called: the name says what it is, the alias who people know it as.
function namesPart(ctx, role) {
  const { t } = ctx;
  const input = (name, label, value, hint, more) => `<label class="ds-field"><span class="ds-label">${esc(t(label))}</span>
    <input class="ds-input" name="${name}" value="${esc(value)}" autocomplete="off" ${more}>${hint ? `<span class="ds-hint">${esc(t(hint))}</span>` : ""}</label>`;
  const slug = `maxlength="48" pattern="${NAME_PATTERN}" autocapitalize="none" spellcheck="false"`;
  return `<details class="mvd-mon-more"><summary>${esc(t("roles.rename"))}</summary><form class="mvd-route-form" data-names>
    ${input("name", "roles.name", role.name, "roles.name_hint", `required ${slug}`)}
    ${input("alias", "roles.alias", role.alias || "", "roles.alias_hint", slug)}
    ${input("description", "roles.description", role.description, "", 'maxlength="500"')}
    <p class="ds-hint">${esc(t("roles.rename_hint"))}</p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.save"))}</button></div></form></details>`;
}

// MVD itself tells this role how to work (FIXED in mvd/core/roles.py).
const FIXED = "concierge";

// What the role is told: how to work in it. Whoever fills the role reads it when it connects.
function briefingPart(ctx, role) {
  const { t } = ctx;
  return `<details class="mvd-mon-more"${role.briefing ? " open" : ""}><summary>${esc(t("roles.briefing"))}</summary><form class="mvd-route-form" data-briefing>
    <label class="ds-field"><span class="ds-label">${esc(t("roles.briefing.label"))}</span>
    <textarea class="ds-textarea" name="briefing" rows="8" maxlength="8000">${esc(role.briefing || "")}</textarea>
    <span class="ds-hint">${esc(t("roles.briefing.hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.save"))}</button></div></form></details>`;
}

async function showRole(ctx, id) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const [roles, choice, people] = await Promise.all([
    ctx.json(`${API}/estate/roles`),
    loadRights(ctx, may),
    may(MANAGE) && may("core.principal.read") ? optional(ctx.json(`${API}/principals`), []) : [],
  ]);
  const role = roles.find((r) => r.id === id);
  const back = `<p><a href="${PAGE}">${esc(t("roles.back"))}</a></p>`;
  if (!role) {
    main.innerHTML = `${back}<h1>${esc(t("roles.title"))}</h1><p>${esc(t("roles.unknown"))}</p>`;
    return;
  }
  // Nobody changes the rights of a role they fill.
  const mine = open(role).some((a) => a.principal === me.id);
  const can = may("core.grant.manage") && !mine;
  const [vault, allowed] = await Promise.all([loadRoleVault(ctx, id, can), roleMayPart(ctx, id)]);
  const state = t(role.active ? "roles.active" : "roles.paused");
  const toggle = !may(MANAGE)
    ? ""
    : role.active
      ? confirmPart(ctx, { label: t("roles.pause"), text: t("roles.pause_text"), attr: 'data-active="0"' })
      : `<button class="ds-btn" type="button" data-active="1">${esc(t("roles.resume"))}</button>`;
  main.innerHTML = `${back}<h1>${esc(roleShown(role.name))}</h1>${role.display_name ? `<p>${technicalName(ctx, role)}</p>` : ""}<p id="roles-status" role="status"></p>
    <p class="mvd-mon-head">${quietIcon(ctx, role.active ? "circle-check" : "clock", state, role.active ? "healthy" : "unknown")} ${esc(state)}</p>
    ${role.alias ? `<p>${esc(t("roles.also", { name: role.alias }))}</p>` : ""}${role.description ? `<p>${esc(role.description)}</p>` : ""}
    ${allowed}${filledPart(ctx, role, people, may, me)}
    ${rightsPart(ctx, { title: t("roles.grants"), grants: outsideVault(role.grants, vault), rights: choice, can, empty: t("roles.grants.empty") })}
    ${roleVaultPart(ctx, role, vault, can)}
    ${mine && may("core.grant.manage") ? `<p class="ds-muted">${esc(t("roles.own"))}</p>` : ""}
    ${may(MANAGE) && !mine ? `${displayNamePart(ctx, role)}${namesPart(ctx, role)}` : ""}${may(MANAGE) && role.name !== FIXED ? briefingPart(ctx, role) : ""}
    ${toggle ? `<section class="mvd-mon-section">${toggle}</section>` : ""}`;

  const at = encodeURIComponent(id);
  const change = changer(ctx, me, "roles-status", () => showRole(ctx, id));
  const on = onEach(main);
  bindRights(ctx, change, `${API}/estate/roles/${at}/grants`, choice);
  bindDisplayName(ctx, change, `${API}/estate/roles/${at}`);
  bindRoleVault(ctx, change, `${API}/estate/roles/${at}/grants`);
  on("form[data-names]", "submit", (el, data) =>
    change(async () => {
      await send(ctx, `${API}/estate/roles/${at}`, "PUT", { name: data.get("name").trim(), alias: data.get("alias").trim() || null, description: data.get("description").trim() });
      // The display names are kept by name.
      await loadDisplayNames(ctx.json);
    }, "access.saved"));
  on("form[data-briefing]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/estate/roles/${at}/briefing`, "PUT", { briefing: data.get("briefing") }), "access.saved"));
  on("[data-end]", "click", (el) =>
    change(() => send(ctx, `${API}/estate/assignments/${encodeURIComponent(el.dataset.end)}`, "DELETE"), "roles.assignment.ended"));
  on("form[data-assign]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/estate/roles/${at}/assignments`, "POST", { principal: data.get("principal") }), "agents.role.given"));
  on("[data-active]", "click", (el) =>
    change(() => send(ctx, `${API}/estate/roles/${at}/active`, "PUT", { active: el.dataset.active === "1" }), "access.saved"));
}

export async function showRoles(ctx) {
  await Promise.all(ACCESS_ICONS.map(ctx.loadIcon));
  const id = idFromHash();
  return id ? showRole(ctx, id) : showList(ctx);
}
