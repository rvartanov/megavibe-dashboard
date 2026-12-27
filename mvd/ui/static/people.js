// The People page (docs/design/product.md 2.9): who can sign in, how, and what they may do.
// #/people is the list, #/people/<id> one person. It never shows or sets another person's
// password. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import {
  ACCESS_ICONS, API, NAME_PATTERN, bindOnce, bindRights, changer, confirmPart, errorText, idFromHash, keepOnce, loadRights, onEach, onceBoxes,
  optional, quietIcon, recentPart, rights, rightsPart, seenText, send,
} from "/static/access.js";
import { roleShown } from "/static/actor.js";
import { mayPart } from "/static/may.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const PAGE = "#/people";
const MANAGE = "core.principal.manage";
const LINK = "core.principal.link";

// Why the sign-in link of a person who was just added could not be made; shown once on their page.
let linkProblem = "";

function methodsText(ctx, methods) {
  const { t } = ctx;
  return [
    methods.passkeys ? t("people.method.passkeys", { count: methods.passkeys }) : "",
    methods.password ? t(methods.totp ? "people.method.password_step" : "people.method.password") : methods.totp ? t("people.method.totp") : "",
    methods.email_confirmed ? t("people.method.mail") : "",
  ].filter(Boolean).join(", ");
}

// A row says in words how the person signs in and which roles they have, and what is still
// to do: a person who cannot sign in yet leads to where that is set up.
function personRow(ctx, person, me, may) {
  const { t } = ctx;
  const ways = methodsText(ctx, person.methods);
  const own = person.id === me.id;
  const [icon, word, tone] = !person.active
    ? ["clock", "people.state.paused", "unknown"]
    : ways ? ["circle-check", "people.state.active", "healthy"] : ["circle-help", "people.state.no_way_in", "unknown"];
  const names = (person.roles || []).map((r) => roleShown(r.name));
  const roles = !person.roles ? "" : names.length ? t(names.length === 1 ? "people.row.role" : "people.row.roles", { names: names.join(", ") }) : t("people.row.no_role");
  const state = [person.active ? "" : t("people.state.paused"), ways ? t("people.row.signs_in", { ways }) : t("people.state.no_way_in"), roles].filter(Boolean).join(" · ");
  const todo = ways || !person.active
    ? ""
    : own ? `<a href="#/account">${esc(t("people.own_methods"))}</a>`
      : may(LINK) && person.has_sign_in !== true ? `<a href="${PAGE}/${esc(person.id)}" aria-label="${esc(t("people.row.fix_named", { name: person.name }))}">${esc(t("people.row.fix"))}</a>` : "";
  return `<li class="mvd-mon-row">${quietIcon(ctx, icon, t(word), tone)}
    <span class="mvd-mon-row__body"><a href="${PAGE}/${esc(person.id)}"><strong>${esc(own ? t("people.you", { name: person.name }) : person.name)}</strong></a>
    <span>${esc(state)}</span>
    <span class="ds-muted">${esc(seenText(ctx, person))}</span>${todo}</span></li>`;
}

const linkUrl = (id) => `${API}/principals/${encodeURIComponent(id)}/link`;

async function makeLink(ctx, person, me) {
  const answer = await send(ctx, linkUrl(person.id), "POST");
  keepOnce(`link:${person.id}`, {
    by: me.id,
    title: ctx.t("people.link.for", { name: person.name }),
    text: ctx.t("people.link.once", { minutes: answer.minutes }),
    fields: [{ label: ctx.t("people.link.label"), value: location.origin + answer.path }],
  });
}

async function showList(ctx) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const people = (await ctx.json(`${API}/principals`)).filter((p) => p.kind === "person");
  const active = people.filter((p) => p.active);
  const paused = people.filter((p) => !p.active);
  const rows = (list) => `<ul class="mvd-mon-list">${list.map((p) => personRow(ctx, p, me, may)).join("")}</ul>`;
  main.innerHTML = `<h1>${esc(t("people.title"))}</h1><p>${esc(t("people.intro"))}</p><p id="people-status" role="status"></p>${onceBoxes(ctx, me)}
    ${may(MANAGE) ? addPanel({ id: "people-add", label: t("people.add"), body: `<form class="mvd-route-form ds-card" data-add>
      <label class="ds-field"><span class="ds-label">${esc(t("people.name"))}</span>
      <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("people.name_hint"))}</span></label>
      <p class="ds-hint">${esc(t(may(LINK) ? "people.add_next" : "people.add_next_other"))}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("people.add_now"))}</button></div></form>` }) : ""}
    ${rows(active)}
    ${paused.length ? `<details class="mvd-mon-more"><summary>${esc(t("people.paused", { count: paused.length }))}</summary>${rows(paused)}</details>` : ""}`;
  bindOnce(ctx, main);
  bindAddPanels(main);
  onEach(main)("form[data-add]", "submit", async (form, data) => {
    const button = form.querySelector("button[type=submit]");
    button.disabled = true;
    let person;
    try {
      person = await send(ctx, `${API}/principals`, "POST", { name: data.get("name").trim(), kind: "person" });
      if (may(LINK)) await makeLink(ctx, person, me);
    } catch (error) {
      if (error.signin) return ctx.signin();
      if (!person) {
        button.disabled = false;
        document.getElementById("people-status").textContent = errorText(ctx, error);
        return;
      }
      linkProblem = errorText(ctx, error);
    }
    location.hash = `${PAGE}/${person.id}`;
  });
}

function rolesPart(ctx, person, roles, may, me) {
  const { t } = ctx;
  if (!person.roles) return "";
  const rows = person.roles.map((r) => {
    const facts = [r.group ? t("access.role.through_group") : "", r.ends_at ? t("access.role.until", { date: formatDay(r.ends_at) }) : ""].filter(Boolean).join(" · ");
    const end = may("core.role.manage") && !r.group
      ? confirmPart(ctx, { label: t("agents.role.end"), named: t("agents.role.end_named", { name: roleShown(r.name) }), text: t("people.role.end_text", { name: roleShown(r.name) }), attr: `data-end-role="${esc(r.assignment)}"` })
      : "";
    return `<li class="mvd-route"><span class="mvd-route__body"><a href="#/roles/${esc(r.id)}"><strong>${esc(roleShown(r.name))}</strong></a>${facts ? `<span class="ds-muted">${esc(facts)}</span>` : ""}</span>${end}</li>`;
  }).join("");
  const free = roles.filter((r) => r.active && !person.roles.some((own) => own.id === r.id));
  // Nobody fills a role by their own hand, also not through a person they added.
  let add = "";
  if (may("core.role.manage") && person.active && person.id !== me.id) {
    if (person.created_by === me.name) add = `<p class="ds-muted">${esc(t("people.role.not_yours"))}</p>`;
    else if (free.length) {
      add = `<details class="mvd-mon-more"><summary>${esc(t("people.role.add"))}</summary><form class="mvd-route-form" data-add-role>
        <label class="ds-field"><span class="ds-label">${esc(t("agents.key.role"))}</span>
        <select class="ds-select" name="role">${free.map((r) => `<option value="${esc(r.id)}">${esc(roleShown(r.name))}</option>`).join("")}</select></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.role.give"))}</button></div></form></details>`;
    }
  }
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.roles"))}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("access.no_role"))}</p>`}${add}</section>`;
}

function signInPart(ctx, person, may, me) {
  const { t } = ctx;
  const ways = methodsText(ctx, person.methods);
  const own = person.id === me.id;
  const link = !own && person.active && !person.has_sign_in && may(LINK)
    ? `<p>${esc(t("people.link.text"))}</p><button class="ds-btn" type="button" data-link>${esc(t("people.link.make"))}</button>`
    : "";
  const stuck = !ways && person.has_sign_in ? `<p>${esc(t("access.error.has_sign_in"))}</p>` : "";
  const change = own ? `<p><a href="#/account">${esc(t("people.own_methods"))}</a></p>` : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("people.sign_in"))}</h2><p>${esc(ways || t("people.method.none"))}</p>${stuck}${link}${change}</section>`;
}

function tokensPart(ctx, tokens, may, own) {
  const { t } = ctx;
  // The token behind a passkey goes with that passkey, so it is not a separate thing to show.
  const live = tokens.filter((k) => !k.passkey && !k.revoked_at && (!k.expires_at || Date.parse(k.expires_at) > Date.now()));
  // A token acts as its person, so people only make them for themselves.
  const add = own && may("core.token.issue")
    ? `<details class="mvd-mon-more"><summary>${esc(t("people.token.add"))}</summary><form class="mvd-route-form" data-token>
      <label class="ds-field"><span class="ds-label">${esc(t("people.token.name"))}</span>
      <input class="ds-input" name="label" required maxlength="100" autocomplete="off"><span class="ds-hint">${esc(t("people.token.name_hint"))}</span></label>
      <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("people.token.may"))}</legend>
      <label class="ds-check"><input type="radio" name="reach" value="read" checked> ${esc(t("people.token.may_read"))}</label>
      <label class="ds-check"><input type="radio" name="reach" value="all"> ${esc(t("people.token.may_all"))}</label></fieldset>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.days"))}</span>
      <input class="ds-input" name="days" type="number" min="1" max="365" value="90" required></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("people.token.make"))}</button></div></form></details>`
    : "";
  if (!live.length && !add) return "";
  const rows = live.map((k) => {
    const facts = [t("agents.connection.made", { date: formatDay(k.created_at) }), k.expires_at ? t("agents.connection.until", { date: formatDay(k.expires_at) }) : t("people.token.no_end")];
    const revoke = may("core.token.revoke")
      ? confirmPart(ctx, { label: t("people.token.revoke"), named: t("people.token.revoke_named", { name: k.label }), text: t("people.token.revoke_text"), attr: `data-revoke="${esc(k.id)}"` })
      : "";
    return `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(k.label)}</strong><span class="ds-muted">${esc(facts.join(" · "))}</span></span>${revoke}</li>`;
  }).join("");
  return `<section class="mvd-mon-section"><h2>${esc(t("people.tokens"))}</h2><p class="ds-muted">${esc(t("people.tokens.about"))}</p>${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("people.tokens.empty"))}</p>`}${add}</section>`;
}

async function showPerson(ctx, id) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const back = `<p><a href="${PAGE}">${esc(t("people.back"))}</a></p>`;
  const at = encodeURIComponent(id);
  let person;
  let problem = "people.unknown";
  try {
    person = await ctx.json(`${API}/principals/${at}`);
  } catch (error) {
    if (error.status !== 404 && error.status !== 403) throw error;
    if (error.status === 403) problem = "access.error.forbidden";
  }
  if (person?.kind !== "person") {
    main.innerHTML = `${back}<h1>${esc(t("people.title"))}</h1><p>${esc(t(problem))}</p>`;
    return;
  }
  const [grants, tokens, roles, choice, recent, allowed] = await Promise.all([
    ctx.json(`${API}/principals/${at}/grants`),
    ctx.json(`${API}/principals/${at}/tokens`),
    may("core.role.manage") && may("core.role.read") ? optional(ctx.json(`${API}/estate/roles`), []) : [],
    loadRights(ctx, may),
    may("core.audit.read") ? recentPart(ctx, "person", person.name) : "",
    mayPart(ctx, person),
  ]);
  const own = person.id === me.id;
  const made = person.created_by
    ? t("access.made_by", { date: formatDay(person.created_at), name: person.created_by })
    : t("access.made", { date: formatDay(person.created_at) });
  const pause = !may(MANAGE) || own
    ? ""
    : person.active
      ? confirmPart(ctx, { label: t("people.pause"), text: t("people.pause_text"), attr: 'data-active="0"' })
      : `<button class="ds-btn" type="button" data-active="1">${esc(t("people.resume"))}</button>`;
  const state = t(person.active ? "people.state.active" : "people.state.paused");
  main.innerHTML = `${back}<h1>${esc(own ? t("people.you", { name: person.name }) : person.name)}</h1><p id="people-status" role="status"></p>${onceBoxes(ctx, me)}
    <p class="mvd-mon-head">${quietIcon(ctx, person.active ? "circle-check" : "clock", state, person.active ? "healthy" : "unknown")} ${esc(state)}</p>
    <p>${esc(seenText(ctx, person))}<br><span class="ds-muted">${esc(made)}</span></p>
    ${allowed}${signInPart(ctx, person, may, me)}${rolesPart(ctx, person, roles, may, me)}
    ${rightsPart(ctx, { title: t("people.rights"), grants, rights: choice, can: may("core.grant.manage") && !own, empty: t("people.rights.empty") })}
    ${tokensPart(ctx, tokens, may, own)}${recent}
    ${pause ? `<section class="mvd-mon-section">${pause}</section>` : ""}`;
  bindOnce(ctx, main);
  if (linkProblem) {
    document.getElementById("people-status").textContent = t("people.link.failed", { reason: linkProblem });
    linkProblem = "";
  }

  const change = changer(ctx, me, "people-status", () => showPerson(ctx, id));
  const on = onEach(main);
  bindRights(ctx, change, `${API}/principals/${at}/grants`);
  on("[data-link]", "click", () => change(() => makeLink(ctx, person, me), "people.link.made"));
  on("[data-end-role]", "click", (el) =>
    change(() => send(ctx, `${API}/estate/assignments/${encodeURIComponent(el.dataset.endRole)}`, "DELETE"), "agents.role.ended"));
  on("form[data-add-role]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/estate/roles/${encodeURIComponent(data.get("role"))}/assignments`, "POST", { principal: id }), "agents.role.given"));
  on("form[data-token]", "submit", (el, data) =>
    change(async () => {
      const label = data.get("label").trim();
      const answer = await send(ctx, `${API}/principals/${at}/tokens`, "POST", { label, days: Number(data.get("days")), ...(data.get("reach") === "read" ? { patterns: ["*.read"] } : {}) });
      keepOnce(`token:${answer.id}`, { by: me.id, title: t("people.token.for", { name: label }), text: t("people.token.once"), fields: [{ label: t("agents.credential.token"), value: answer.token }] });
    }, "people.token.made"));
  on("[data-revoke]", "click", (el) =>
    change(() => send(ctx, `${API}/tokens/${encodeURIComponent(el.dataset.revoke)}`, "DELETE"), "people.token.revoked"));
  on("[data-active]", "click", (el) =>
    change(() => send(ctx, `${API}/principals/${at}/active`, "PUT", { active: el.dataset.active === "1" }), "access.saved"));
}

export async function showPeople(ctx) {
  await Promise.all(ACCESS_ICONS.map(ctx.loadIcon));
  const id = idFromHash();
  return id ? showPerson(ctx, id) : showList(ctx);
}
