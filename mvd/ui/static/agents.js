// One agent, connecting an AI or program, and removing paused ones: the parts of the page Who
// (who.js, docs/design/product.md 2.8) that are about agents. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import {
  API, agentsOrigin, bindEnds, bindOnce, bindRights, bindSleeping, changer, confirmPart, credentialEntry, errorText, keepOnce, onceBoxes, onEach,
  bindDisplayName, displayNamePart, loadRights, optional, quietIcon, recentPart, rights, rightsPart, seenText, roleRows, send, technicalName, wakeErrorText,
} from "/static/access.js";
import { agentShown, roleShown } from "/static/actor.js";
import { chosen, nameField, rightsField, rolesField, withoutRisky } from "/static/connect.js";
import { bindDates, changeEnd, endField, endOf, keyUsed, untilText, wayEndOf } from "/static/ends.js";
import { loadMay, mayPart } from "/static/may.js";
import { bindChoices, choicePart, loadChoices, loadModules, modulesField } from "/static/modules.js";
import { bindSees, bindSeesParts, loadPlaces, loadSees, picked, placesOf, seesField, seesPart } from "/static/sees.js";
import { readerPart } from "/static/vault_reader.js";

const PAGE = "#/who";
const MANAGE = "core.role.manage";
const WAKE_KINDS = ["none", "claude", "webhook", "schedule"];
export const CONCIERGE = "concierge";

export const loadWakes = async (ctx, may) => {
  if (!may("core.wake.read")) return null;
  // A grant scoped to one agent cannot list them all: leave waking out instead of failing.
  const answer = await optional(ctx.json(`${API}/wake`), null);
  return answer && new Map(answer.options.map((o) => [o.principal, o]));
};

function wakeText(ctx, option) {
  if (!option) return ctx.t("agents.wake.state.none");
  if (option.kind === "schedule") return ctx.t("agents.wake.state.schedule", { minutes: option.every_minutes });
  return ctx.t(option.kind === "claude" ? "agents.wake.state.claude" : "agents.wake.state.webhook");
}

// -- connecting a service --------------------------------------------------------------------

export async function showConnect(ctx) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  if (!may(MANAGE)) {
    main.innerHTML = `<p><a href="${PAGE}">${esc(t("who.back"))}</a></p><h1>${esc(t("agents.connect"))}</h1><p>${esc(t("access.error.forbidden"))}</p>`;
    return;
  }
  const roles = (await ctx.json(`${API}/estate/roles`)).filter((r) => r.active);
  const [actions, packages, all, modules] = await Promise.all([ctx.json(`${API}/actions`), ctx.json(`${API}/packages`), loadPlaces(ctx), loadModules(ctx, may)]);
  const wanted = new URLSearchParams(location.hash.split("?")[1] || "").get("role");
  const address = `${agentsOrigin(me)}/mcp`;
  main.innerHTML = `<p><a href="${PAGE}">${esc(t("who.back"))}</a></p><h1>${esc(t("agents.connect"))}</h1>
    <p id="agents-status" role="status"></p>${onceBoxes(ctx, me)}
    <section class="ds-card mvd-step"><h2>${esc(t("agents.oauth.title"))}</h2>
      <ol><li>${esc(t("agents.oauth.step_add"))}</li><li>${esc(t("agents.oauth.step_sign_in"))}</li><li>${esc(t("agents.oauth.step_choose"))}</li></ol>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.credential.address"))}</span><input class="ds-input" readonly value="${esc(address)}"></label>
      <button class="ds-btn" type="button" data-copy>${esc(t("access.copy"))}</button></section>
    <details class="mvd-mon-more"${wanted ? " open" : ""}><summary>${esc(t("agents.key.title"))}</summary>
    <form class="mvd-route-form" data-connect>
      ${nameField(t)}
      ${rolesField(t, roles, wanted)}
      ${rightsField(t, actions, packages)}
      ${all ? `${seesField(t, all)}<p class="ds-hint">${esc(t("sees.key_hint"))}</p>` : ""}${modulesField(t, modules)}
      <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("who.sort"))}</legend>
      ${["ai", "program"].map((s) => `<label class="ds-check"><input type="radio" name="sort" value="${s}" required> ${esc(t(`who.sort.${s}`))}</label>`).join("")}</fieldset>
      <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("agents.key.via"))}</legend>
      <label class="ds-check"><input type="radio" name="via" value="bearer" checked> ${esc(t("agents.key.via_bearer"))}</label>
      <label class="ds-check"><input type="radio" name="via" value="url"> ${esc(t("agents.key.via_url"))}</label>
      <span class="ds-hint" data-address hidden>${esc(t("agents.key.via_url_hint"))}</span></fieldset>
      ${endField(ctx, { label: "ends.key", start: "quarter" })}
      ${endField(ctx, { label: "ends.gets", name: "gets" })}
      <p id="connect-status" role="status"></p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.key.submit"))}</button></div></form></details>`;
  bindOnce(ctx, main);
  // Right above the button: on a phone the top of this page is far out of sight.
  const say = (text) => { document.getElementById("connect-status").textContent = text; };
  const fail = (error) => (error.signin ? ctx.signin() : say(errorText(ctx, error)));
  // A secret address: nothing risky, and shorter unless somebody says otherwise.
  const form = main.querySelector("form[data-connect]");
  bindDates(form);
  if (all) bindSees(form, () => picked(form, all, packages));
  for (const way of form.querySelectorAll("input[name=via]")) {
    way.addEventListener("change", () => {
      const secret = way.value === "url";
      form.querySelector("[data-address]").hidden = !secret;
      withoutRisky(form, secret);
      const end = form.elements.end;
      const never = end.querySelector('option[value="never"]');
      never.disabled = never.hidden = secret;
      if (end.value === (secret ? "quarter" : "month") || (secret && end.value === "never")) end.value = secret ? "month" : "quarter";
    });
  }
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.target.querySelector("button[type=submit]");
    const data = new FormData(event.target);
    const name = data.get("name").trim();
    const { gets, wrong } = chosen(t, data);
    if (wrong) return say(wrong);
    button.disabled = true;
    try {
      const answer = await send(ctx, `${API}/estate/connections`, "POST", { name, ...gets, sort: data.get("sort"), via: data.get("via"), ...wayEndOf(data), gets_end: endOf(data, "gets"), ...placesOf(data), modules: data.getAll("module") });
      const role = roles.find((r) => r.id === gets.role)?.name || "";
      keepOnce(answer.assignment || answer.principal, credentialEntry(ctx, answer, name, role, me));
      // Without the right to see agents there is no page to go to: show the key here.
      if (may("core.principal.read")) location.hash = `${PAGE}/${answer.principal}`;
      else await showConnect(ctx);
    } catch (error) {
      button.disabled = false;
      fail(error);
    }
  });
}

// -- removing paused agents ------------------------------------------------------------------

// What goes and what stays, per agent, before anything happens. One agent (?only=<id>, from its
// own page) or all paused ones to choose from.
export async function showRemove(ctx, said = "", chosen = null) {
  const { t, main } = ctx;
  const { may } = await rights(ctx);
  const only = new URLSearchParams(location.hash.split("?")[1] || "").get("only");
  const title = t(only ? "agents.remove" : "agents.remove.several");
  const top = `<p><a href="${PAGE}">${esc(t("who.back"))}</a></p><h1>${esc(title)}</h1><p id="agents-status" role="status" tabindex="-1">${esc(said)}</p>`;
  if (!may("core.principal.manage")) {
    main.innerHTML = `${top}<p>${esc(t("access.error.forbidden"))}</p>`;
    return;
  }
  const people = await ctx.json(`${API}/principals`);
  const paused = people.filter((p) => p.kind === "agent" && !p.active && (!only || p.id === only));
  const seen = (await Promise.all(paused.map((p) => optional(ctx.json(`${API}/principals/${encodeURIComponent(p.id)}/removal`), null)))).filter(Boolean);
  if (!seen.length) {
    main.innerHTML = `${top}${said ? "" : `<p>${esc(t(only ? "agents.remove.not_paused" : "agents.remove.none"))}</p>`}`;
    return;
  }
  const counts = (kind, found) => Object.entries(found).map(([key, n]) => `${t(`removal.${kind}.${key}`)}: ${n}`).join(" · ");
  const row = (a) => {
    const ticked = !a.refused && (only || chosen?.has(a.id));
    const goes = counts("goes", a.goes);
    const stays = counts("stays", a.stays);
    return `<li class="mvd-route"><span class="mvd-route__body"><label class="ds-check"><input type="checkbox" name="agent" value="${esc(a.id)}"${ticked ? " checked" : ""}${a.refused ? " disabled" : ""}> <strong>${esc(agentShown(a.name))}</strong></label>${technicalName(ctx, a)}
      ${a.refused ? `<span>${esc(t(`removal.refused.${a.refused}`))}</span>` : `<span>${esc(t("agents.remove.goes", { what: goes || t("agents.remove.nothing") }))}</span>
      ${stays ? `<span class="ds-muted">${esc(t("agents.remove.stays", { what: stays }))}</span>` : ""}`}</span></li>`;
  };
  const free = seen.filter((a) => !a.refused);
  main.innerHTML = `${top}<p>${esc(t("agents.remove.about"))}</p><p>${esc(t("agents.remove.kept"))}</p>
    <form data-remove>${free.length > 1 ? `<p><button class="ds-btn" type="button" data-every>${esc(t("agents.remove.every", { count: free.length }))}</button></p>` : ""}
    <ul class="mvd-role__list">${seen.map(row).join("")}</ul>
    ${free.length ? `<details class="mvd-confirm-step"><summary>${esc(t("agents.remove"))}</summary><p id="agents-remove-count"></p>
      <button class="ds-btn" type="button" data-remove-now>${esc(t("agents.remove.now"))}</button></details>` : ""}</form>`;
  const form = main.querySelector("form[data-remove]");
  const ticks = () => [...form.querySelectorAll("input[name=agent]:checked")].map((el) => el.value);
  const button = form.querySelector("[data-remove-now]");
  const count = () => {
    if (!button) return;
    const names = seen.filter((a) => ticks().includes(a.id)).map((a) => agentShown(a.name));
    button.disabled = !names.length;
    document.getElementById("agents-remove-count").textContent = names.length ? t("agents.remove.sure", { count: names.length, names: names.join(", ") }) : t("agents.remove.choose");
  };
  form.addEventListener("change", count);
  form.querySelector("[data-every]")?.addEventListener("click", () => {
    for (const el of form.querySelectorAll("input[name=agent]:not(:disabled)")) el.checked = true;
    count();
  });
  count();
  // Enter in a tick box submits a form, also past a step that is still closed: only the button removes.
  form.addEventListener("submit", (event) => event.preventDefault());
  button?.addEventListener("click", async () => {
    const wanted = ticks();
    if (!wanted.length || button.disabled) return;
    for (const el of form.elements) el.disabled = true;
    const left = new Set(wanted);
    const failed = [];
    for (const id of wanted) {
      const name = agentShown(seen.find((a) => a.id === id).name);
      document.getElementById("agents-status").textContent = t("agents.remove.busy", { name });
      try {
        await send(ctx, `${API}/principals/${encodeURIComponent(id)}`, "DELETE");
        left.delete(id);
      } catch (error) {
        if (error.signin) return void ctx.signin();
        const code = error?.detail?.code;
        const known = code ? t(`removal.refused.${code}`) : "";
        failed.push(`${name}: ${known && known !== `removal.refused.${code}` ? known : errorText(ctx, error)}`);
        // The sign-in is too old: the others would all fail in the same way.
        if (error.status === 403) break;
      }
    }
    const done = wanted.length - left.size;
    await showRemove(ctx, [t("agents.remove.done", { count: done }), ...failed].join(" "), left);
    document.getElementById("agents-status")?.focus();
  });
}

// -- one agent -------------------------------------------------------------------------------

function rolesPart(ctx, agent, roles, may, asleep = []) {
  const { t } = ctx;
  if (!agent.roles) return "";
  const rows = roleRows(ctx, agent, { can: may(MANAGE), asleep, endText: "agents.role.end_text" });
  const free = roles.filter((r) => r.active && ![...agent.roles, ...(agent.expired_roles || [])].some((own) => own.id === r.id));
  const add = may(MANAGE) && agent.active && free.length
    ? `<details class="mvd-mon-more"><summary>${esc(t("agents.role.add"))}</summary><form class="mvd-route-form" data-add-role>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.role"))}</span>
      <select class="ds-select" name="role">${free.map((r) => `<option value="${esc(r.id)}">${esc(roleShown(r.name))}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("agents.role.add_hint"))}</span></label>
      ${endField(ctx)}<div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.role.give"))}</button></div></form></details>`
    : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.roles"))}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("access.no_role"))}</p>`}${add}</section>`;
}

function connectionsPart(ctx, agent, clients, tokens, may, me, modules, sees) {
  const { t } = ctx;
  const now = Date.now();
  // Only the person who connected an agent renews its key; others connect it again.
  const mine = !agent.created_by || agent.created_by === me.name;
  const roleOf = (assignment) => agent.roles?.find((r) => r.assignment === assignment)?.name;
  // A key made for a role that ended stops with it, so it is not a way in any more.
  const ended = (k) => Boolean(k.assignment && agent.roles && !roleOf(k.assignment));
  const past = (k) => Boolean(k.expires_at && Date.parse(k.expires_at) <= now);
  // What ran out stays here to extend, unless another one took its place.
  const shown = tokens.filter((k) => !k.revoked_at && !ended(k) && !(past(k) && k.replaced_by));
  const line = (title, facts, buttons) => `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(title)}</strong>
    <span class="ds-muted">${esc(facts.filter(Boolean).join(" · "))}</span></span><span class="mvd-route__actions">${buttons}</span></li>`;
  const made = (d) => t("agents.connection.made", { date: formatDay(d) });
  const until = (k) => untilText(ctx, { ...k, ends_at: k.expires_at, ended: past(k) }) || t("ends.never");
  const see = (id, name) => (agent.sort === "machine" ? "" : choicePart(ctx, modules, id, name || t("agents.connection.unknown_client")));
  // What it sees of MVD itself: by the same people who may change until when it lasts.
  const own = (id, path, name, can, key) => (agent.sort === "machine" ? "" : seesPart(ctx, sees, { id, path: `${path}/${encodeURIComponent(id)}`, name: name || t("agents.connection.unknown_client"), can: Boolean(can), key }));
  const clientRows = clients.map((c) => line(
    t("agents.connection.oauth", { client: c.client || t("agents.connection.unknown_client") }),
    [c.host, c.role ? t("agents.connection.as", { role: roleShown(c.role) }) : "", made(c.created_at), until(c), c.used ? "" : t("agents.connection.never_used"), c.live || c.ended ? "" : t("agents.connection.not_live")],
    (agent.active && may(MANAGE) && mine ? changeEnd(ctx, `oauth/connections/${encodeURIComponent(c.id)}`, c.client || t("agents.connection.unknown_client"), c.ended, { start: "quarter", unused: c.unused_days }) : "") + own(c.id, "oauth/connections", c.client, agent.active && may(MANAGE) && mine, false) + see(c.id, c.client) + (may("core.token.revoke")
      ? confirmPart(ctx, { label: t("agents.connection.end"), named: t("agents.connection.end_named", { name: c.client }), text: t("agents.connection.end_text"), attr: `data-end-client="${esc(c.id)}"` })
      : ""),
  ));
  const keyRows = shown.map((k) => {
    const role = roleOf(k.assignment);
    const mayGive = agent.active && agent.sort !== "machine" && !k.replaced_by && (role ? may(MANAGE) && mine : !k.assignment && may("core.token.issue"));
    const end = mayGive
      ? changeEnd(ctx, `tokens/${encodeURIComponent(k.id)}`, role ? roleShown(role) : k.label, past(k), { start: k.via === "url" ? "month" : "quarter", never: k.via !== "url", unused: k.unused_days })
      : "";
    const renew = mayGive && !past(k)
      ? `<details class="mvd-confirm-step"><summary aria-label="${esc(role ? t("agents.connection.renew_named", { role: roleShown(role) }) : t("agents.connection.replace_named", { name: k.label }))}">${esc(t("agents.connection.renew"))}</summary><form class="mvd-route-form" data-renew="${esc(role ? `estate/assignments/${encodeURIComponent(k.assignment)}/token` : `tokens/${encodeURIComponent(k.id)}/replace`)}" data-role="${esc(role || "")}">
        ${endField(ctx, { label: "ends.key", start: k.via === "url" ? "month" : "quarter", never: k.via !== "url", unused: k.unused_days })}
        <label class="ds-field"><span class="ds-label">${esc(t("agents.connection.grace"))}</span><select class="ds-select" name="grace"><option value="24">${esc(t("agents.connection.grace_day"))}</option><option value="0">${esc(t("agents.connection.grace_now"))}</option></select></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.connection.renew"))}</button></div></form></details>`
      : "";
    const revoke = may("core.token.revoke")
      ? confirmPart(ctx, { label: t("agents.connection.revoke"), named: t("agents.connection.revoke_named", { name: k.label }), text: t("agents.connection.revoke_text"), attr: `data-revoke="${esc(k.id)}"` })
      : "";
    return line(t(`agents.via.${k.via}`), [role ? t("agents.connection.as", { role: roleShown(role) }) : k.label, k.replaced_by ? t("agents.connection.old") : "", made(k.created_at), until(k), keyUsed(ctx, k)], renew + end + own(k.id, "tokens", role ? roleShown(role) : k.label, mayGive, true) + see(k.id, role ? roleShown(role) : k.label) + revoke);
  });
  const rows = [...clientRows, ...keyRows];
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.connections"))}</h2>
    ${rows.length ? `<ul class="mvd-role__list">${rows.join("")}</ul>` : `<p class="ds-muted">${esc(t("agents.connections.empty"))}</p>`}</section>`;
}

// AI or program: where it stands on the page Who. It gives no right.
const sortPart = (ctx, agent) => `<details class="mvd-mon-more"><summary>${esc(ctx.t("who.sort.change"))}</summary><form class="mvd-route-form" data-sort>
    <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(ctx.t("who.sort"))}</legend>
    ${["ai", "program"].map((s) => `<label class="ds-check"><input type="radio" name="sort" value="${s}" required${agent.sort === s ? " checked" : ""}> ${esc(ctx.t(`who.sort.${s}`))}</label>`).join("")}
    <span class="ds-hint">${esc(ctx.t("who.sort.hint"))}</span></fieldset>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("access.save"))}</button></div></form></details>`;

// How an agent is woken (ADR 0009 decision 5): a quiet line, and for whoever may set it a
// small form. A webhook's secret is shown once, after saving; the key of a Claude task goes
// the other way: into the vault, and never back to this page.
function wakePart(ctx, option, may) {
  const { t } = ctx;
  const failing = option?.failures
    ? `<p>${quietIcon(ctx, "triangle-alert", t("agents.state.wake_failing"), "degraded")} ${esc(t("agents.wake.failing", { error: wakeErrorText(ctx, option) }))}</p>`
    : "";
  const current = option?.kind || "none";
  const form = may("core.wake.manage")
    ? `<details class="mvd-mon-more"><summary>${esc(t("agents.wake.change"))}</summary><form class="mvd-route-form" data-wake>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.wake.title"))}</span><select class="ds-select" name="kind">
      ${WAKE_KINDS.map((k) => `<option value="${k}"${k === current ? " selected" : ""}>${esc(t(`agents.wake.${k}`))}</option>`).join("")}</select></label>
      <label class="ds-field" data-for="webhook"><span class="ds-label">${esc(t("agents.wake.url"))}</span>
      <input class="ds-input" name="url" type="url" maxlength="500" placeholder="https://" value="${esc(current === "webhook" ? option.url : "")}" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(t("agents.wake.url_hint"))}</span></label>
      <div data-for="claude"><p>${esc(t("agents.wake.claude.about"))} <a href="https://claude.ai/code/routines" target="_blank" rel="noopener noreferrer">${esc(t("agents.wake.claude.open"))}</a></p>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.wake.claude.url"))}</span>
      <input class="ds-input" name="claude_url" type="url" maxlength="500" placeholder="https://api.anthropic.com/…/fire" value="${esc(current === "claude" ? option.url : "")}" autocomplete="off" spellcheck="false"></label>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.wake.claude.key"))}</span>
      <input class="ds-input" name="claude_key" type="password" maxlength="600" autocomplete="new-password" spellcheck="false"><span class="ds-hint">${esc(t("agents.wake.claude.key_hint"))}</span></label></div>
      <label class="ds-field" data-for="schedule"><span class="ds-label">${esc(t("agents.wake.minutes"))}</span>
      <input class="ds-input" name="minutes" type="number" min="5" max="1440" value="${esc(String(option?.every_minutes || 30))}"></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.save"))}</button></div></form></details>`
    : "";
  const test = ["claude", "webhook"].includes(option?.kind) && may("core.wake.manage")
    ? `${option.kind === "claude" ? `<p class="ds-hint">${esc(t("agents.wake.claude.test_hint"))}</p>` : ""}<div class="mvd-form-actions"><button class="ds-btn" type="button" data-wake-test>${esc(t("agents.wake.test"))}</button><span role="status" id="agents-wake-said"></span></div>`
    : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.wake.title"))}</h2><p>${esc(wakeText(ctx, option))}</p>${failing}${test}${form}</section>`;
}

export async function showAgent(ctx, id) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const back = `<p><a href="${PAGE}">${esc(t("who.back"))}</a></p>`;
  let agent;
  try {
    agent = await ctx.json(`${API}/principals/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error.status !== 404 && error.status !== 403) throw error;
    if (error.status === 403) {
      main.innerHTML = `${back}<h1>${esc(t("who.title"))}</h1>${onceBoxes(ctx, me)}<p>${esc(t("access.error.forbidden"))}</p>`;
      bindOnce(ctx, main);
      return;
    }
  }
  if (agent?.kind !== "agent") {
    main.innerHTML = `${back}<h1>${esc(t("who.title"))}</h1><p>${esc(t("agents.unknown"))}</p>`;
    return;
  }
  const at = encodeURIComponent(id);
  const [clients, tokens, grants, choice, wakes, roles, recent, allowed, vault, modules, sees] = await Promise.all([
    ctx.json(`${API}/oauth/connections?principal=${at}`),
    ctx.json(`${API}/principals/${at}/tokens`),
    ctx.json(`${API}/principals/${at}/grants`),
    loadRights(ctx, may),
    loadWakes(ctx, may),
    may(MANAGE) && may("core.role.read") ? optional(ctx.json(`${API}/estate/roles`), []) : [],
    may("core.audit.read") ? recentPart(ctx, "agent", agent.name) : "",
    loadMay(ctx, agent),
    may("core.role.read") ? readerPart(ctx, id) : "",
    loadChoices(ctx, may, id),
    loadSees(ctx, may, id),
  ]);
  const made = agent.created_by
    ? t("access.made_by", { date: formatDay(agent.created_at), name: agentShown(agent.created_by) })
    : t("access.made", { date: formatDay(agent.created_at) });
  const pause = !may("core.principal.manage")
    ? ""
    : agent.active
      ? confirmPart(ctx, { label: t("agents.pause"), text: t("agents.pause_text"), attr: 'data-active="0"' })
      : `<button class="ds-btn" type="button" data-active="1">${esc(t("agents.resume"))}</button>
        ${agent.name.startsWith("machine.") ? "" : `<a class="ds-btn" href="${PAGE}/remove?only=${at}">${esc(t("agents.remove"))}</a>`}`;
  main.innerHTML = `${back}<h1>${esc(agentShown(agent.name))}</h1>${agent.display_name ? `<p>${technicalName(ctx, agent)}</p>` : ""}<p id="agents-status" role="status"></p>${onceBoxes(ctx, me)}
    <p class="mvd-mon-head">${quietIcon(ctx, agent.active ? "circle-check" : "clock", t(agent.active ? "agents.state.active" : "agents.state.paused"), agent.active ? "healthy" : "unknown")} ${esc(t(agent.active ? "agents.state.active" : "agents.state.paused"))}</p>
    <p>${esc(seenText(ctx, agent))}<br><span class="ds-muted">${esc(made)}</span></p>
    ${agent.sort === "machine" ? "" : `<p>${esc(t(agent.sort ? `who.sort.${agent.sort}` : "who.sort.ask"))}</p>`}
    ${mayPart(ctx, agent, allowed)}${vault}${rolesPart(ctx, agent, roles, may, allowed?.roles_asleep)}
    ${rightsPart(ctx, { title: t("people.rights"), grants, rights: choice, asleep: allowed?.asleep, ends: true, can: may("core.grant.manage") && agent.sort !== "machine", empty: t("agents.rights.empty") })}${connectionsPart(ctx, agent, clients, tokens, may, me, modules, sees)}
    ${may("core.principal.manage") && !agent.name.startsWith("machine.") ? displayNamePart(ctx, agent) + sortPart(ctx, agent) : ""}
    ${wakes ? wakePart(ctx, wakes.get(id), may) : ""}${recent}
    ${pause ? `<section class="mvd-mon-section">${pause}</section>` : ""}`;
  bindOnce(ctx, main);

  const change = changer(ctx, me, "agents-status", () => showAgent(ctx, id));
  const on = onEach(main);
  bindDisplayName(ctx, change, `${API}/principals/${at}`);
  bindSleeping(ctx, change);
  bindEnds(ctx, change);
  bindChoices(ctx, change, id);
  bindSeesParts(ctx, change, sees);
  bindRights(ctx, change, `${API}/principals/${at}/grants`, choice);
  on("[data-end-role]", "click", (el) =>
    change(() => send(ctx, `${API}/estate/assignments/${encodeURIComponent(el.dataset.endRole)}`, "DELETE"), "agents.role.ended"));
  on("form[data-sort]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/principals/${at}/sort`, "PUT", { sort: data.get("sort") }), "access.saved"));
  on("form[data-add-role]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/estate/roles/${encodeURIComponent(data.get("role"))}/assignments`, "POST", { principal: id, ...endOf(data) }), "agents.role.given"));
  on("[data-end-client]", "click", (el) =>
    change(() => send(ctx, `${API}/oauth/connections/${encodeURIComponent(el.dataset.endClient)}`, "DELETE"), "agents.connection.ended"));
  on("[data-revoke]", "click", (el) =>
    change(() => send(ctx, `${API}/tokens/${encodeURIComponent(el.dataset.revoke)}`, "DELETE"), "agents.connection.revoked"));
  on("form[data-renew]", "submit", (el, data) =>
    change(async () => {
      const answer = await send(ctx, `${API}/${el.dataset.renew}`, "POST", { ...wayEndOf(data), grace_hours: Number(data.get("grace")) });
      // Who is signed in now, in case another tab changed that since this page was drawn.
      const now = await ctx.json(`${API}/me`).catch(() => me);
      keepOnce(`renew:${el.dataset.renew}`, credentialEntry(ctx, answer, agent.name, el.dataset.role, now));
    }, "agents.connection.renewed"));
  on("[data-active]", "click", (el) =>
    change(() => send(ctx, `${API}/principals/${at}/active`, "PUT", { active: el.dataset.active === "1" }), "access.saved"));
  const wakeForm = main.querySelector("form[data-wake]");
  if (wakeForm) {
    const fit = () => {
      for (const part of wakeForm.querySelectorAll("[data-for]")) {
        part.hidden = part.dataset.for !== wakeForm.elements.kind.value;
        // What is not shown is not checked and not sent; what is shown is needed.
        for (const input of part.querySelectorAll("input")) {
          input.disabled = part.hidden;
          input.required = !part.hidden;
        }
      }
    };
    wakeForm.elements.kind.addEventListener("change", fit);
    fit();
  }
  // Nothing changes, so the page is not drawn again: the answer appears next to the button.
  on("[data-wake-test]", "click", async (el) => {
    const say = (text) => { const box = document.getElementById("agents-wake-said"); if (box) box.textContent = text; };
    el.disabled = true;
    say(t("agents.wake.test.busy"));
    try {
      const answer = await send(ctx, `${API}/wake/${at}/test`, "POST");
      say(answer.sent ? t("agents.wake.test.sent") : t("agents.wake.test.failed", { error: wakeErrorText(ctx, wakes?.get(id), answer.error) }));
    } catch (error) {
      if (error.signin) return ctx.signin();
      say(error.status === 429 ? t(wakes?.get(id)?.kind === "claude" ? "agents.wake.claude.soon" : "agents.wake.test.soon") : errorText(ctx, error));
    } finally {
      el.disabled = false;
    }
  });
  on("form[data-wake]", "submit", (el, data) =>
    change(async () => {
      const url = `${API}/wake/${at}`;
      const kind = data.get("kind");
      if (kind === "none") return void (await send(ctx, url, "DELETE"));
      const answer = await send(ctx, url, "PUT", kind === "webhook" ? { kind, url: data.get("url").trim() }
        : kind === "claude" ? { kind, url: data.get("claude_url").trim(), key: data.get("claude_key").trim() } : { kind, every_minutes: Number(data.get("minutes")) });
      if (answer.secret) {
        keepOnce(`wake:${id}`, { by: me.id, title: t("agents.wake.secret_for", { name: agentShown(agent.name) }), text: t("agents.wake.secret_once"), fields: [{ label: t("agents.wake.secret"), value: answer.secret }] });
      }
    }, "agents.wake.saved"));
}
