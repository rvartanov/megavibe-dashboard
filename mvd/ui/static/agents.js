// The Agents page (docs/design/product.md 2.8): which AI services are connected, as which role,
// how, and whether they are alive. #/agents is the list, #/agents/<id> one agent,
// #/agents/connect the steps to connect a service and #/agents/remove what goes when paused agents
// are removed. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { formatDay } from "/static/ds/js/i18n.js";
import {
  ACCESS_ICONS, API, NAME_PATTERN, agentChoice, agentsOrigin, bindOnce, changer, confirmPart, credentialEntry, errorText, idFromHash, keepOnce, onceBoxes, onEach,
  bindDisplayName, displayNamePart, optional, quietIcon, recentPart, rights, rolesText, seenText, send, technicalName, wakeErrorText,
} from "/static/access.js";
import { agentShown, roleShown } from "/static/actor.js";
import { mayPart } from "/static/may.js";

const PAGE = "#/agents";
const MANAGE = "core.role.manage";
const WAKE_KINDS = ["none", "claude", "webhook", "schedule"];
const CONCIERGE = "concierge";

const loadWakes = async (ctx, may) => {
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

function connectsText(ctx, agent) {
  const ways = agent.connects || [];
  return ways.length ? ways.map((w) => ctx.t(`agents.via.${w}`)).join(", ") : ctx.t("agents.via.none");
}

// -- the list --------------------------------------------------------------------------------

function agentRow(ctx, agent, wakes, connections = []) {
  const wake = wakes?.get(agent.id);
  const failing = Boolean(wake?.failures);
  const [icon, word, tone] = !agent.active
    ? ["clock", "agents.state.paused", "unknown"]
    : failing
      ? ["triangle-alert", "agents.state.wake_failing", "degraded"]
      : (agent.connects || []).length
        ? ["circle-check", "agents.state.connected", "healthy"]
        : ["circle-help", "agents.state.no_connection", "unknown"];
  const facts = [connectsText(ctx, agent), seenText(ctx, agent), wake ? wakeText(ctx, wake) : ""].filter(Boolean);
  return `<li><a class="mvd-mon-row" href="${PAGE}/${esc(agent.id)}">${quietIcon(ctx, icon, ctx.t(word), tone)}
    <span class="mvd-mon-row__body"><strong>${esc(agentShown(agent.name))}</strong>${technicalName(ctx, agent)}
    ${agent.roles ? `<span>${esc(rolesText(ctx, agent))}</span>` : ""}
    <span class="ds-muted">${esc(facts.join(" · "))}</span></span></a>
    ${connections.length ? `<details class="mvd-mon-more"><summary>${esc(ctx.t("agents.more_connections", { count: connections.length, name: agentShown(agent.name) }))}</summary>
      <ul class="mvd-mon-list">${connections.map((c) => agentRow(ctx, c, wakes)).join("")}</ul></details>` : ""}</li>`;
}

async function showList(ctx) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const [people, wakes] = await Promise.all([ctx.json(`${API}/principals`), loadWakes(ctx, may)]);
  const all = people.filter((p) => p.kind === "agent");
  // A machine's own agent signs in as machine.<name>; it belongs with its machine.
  const isMachine = (a) => a.name.startsWith("machine.") && !(a.roles || []).length;
  const machines = all.filter((a) => a.active && isMachine(a));
  const agents = all.filter((a) => !isMachine(a));
  // An agent is there once, with its connections under it; those of a paused agent stand alone.
  const heads = agents.filter((a) => !agents.some((other) => other.active && other.id === a.connection_of));
  const active = heads.filter((a) => a.active);
  const paused = heads.filter((a) => !a.active);
  const rows = (list) => `<ul class="mvd-mon-list">${list.map((a) => agentRow(ctx, a, wakes, a.active ? agents.filter((c) => c.connection_of === a.id) : [])).join("")}</ul>`;
  const nobody = people.every((p) => p.roles) && !people.some((p) => p.active && p.roles.some((r) => r.name === CONCIERGE));
  main.innerHTML = `<h1>${esc(t("agents.title"))}</h1><p>${esc(t("agents.intro"))}</p>
    ${onceBoxes(ctx, me)}
    ${may(MANAGE) ? `<p><a class="ds-btn ds-btn--primary" href="${PAGE}/connect">${esc(t("agents.connect"))}</a></p>` : ""}
    ${agents.length ? "" : figurePage(`<p>${esc(t("agents.empty"))}</p>`)}
    ${nobody ? `<p class="ds-muted">${esc(t("agents.no_concierge"))}</p>` : ""}
    ${active.length ? rows(active) : ""}
    ${paused.length ? `<details class="mvd-mon-more"><summary>${esc(t("agents.paused", { count: paused.length }))}</summary>${may("core.principal.manage") ? `<p><a class="ds-btn" href="${PAGE}/remove">${esc(t("agents.remove.several"))}</a></p>` : ""}${rows(paused)}</details>` : ""}
    ${machines.length ? `<details class="mvd-mon-more"><summary>${esc(t("agents.machines", { count: machines.length }))}</summary>
      <p>${esc(t("agents.machines_about"))} <a href="#/machines">${esc(t("domain.machines"))}</a></p>${rows(machines)}</details>` : ""}`;
  bindOnce(ctx, main);
}

// -- connecting a service --------------------------------------------------------------------

async function showConnect(ctx) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  if (!may(MANAGE)) {
    main.innerHTML = `<p><a href="${PAGE}">${esc(t("agents.back"))}</a></p><h1>${esc(t("agents.connect"))}</h1><p>${esc(t("access.error.forbidden"))}</p>`;
    return;
  }
  const [every, people] = await Promise.all([
    ctx.json(`${API}/estate/roles`),
    may("core.principal.read") ? optional(ctx.json(`${API}/principals`), []) : [],
  ]);
  const roles = every.filter((r) => r.active);
  const wanted = new URLSearchParams(location.hash.split("?")[1] || "").get("role");
  const address = `${agentsOrigin(me)}/mcp`;
  main.innerHTML = `<p><a href="${PAGE}">${esc(t("agents.back"))}</a></p><h1>${esc(t("agents.connect"))}</h1>
    <p id="agents-status" role="status"></p>${onceBoxes(ctx, me)}
    <section class="ds-card mvd-step"><h2>${esc(t("agents.oauth.title"))}</h2>
      <ol><li>${esc(t("agents.oauth.step_add"))}</li><li>${esc(t("agents.oauth.step_sign_in"))}</li><li>${esc(t("agents.oauth.step_choose"))}</li></ol>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.credential.address"))}</span><input class="ds-input" readonly value="${esc(address)}"></label>
      <button class="ds-btn" type="button" data-copy>${esc(t("access.copy"))}</button></section>
    <details class="mvd-mon-more"${wanted ? " open" : ""}><summary>${esc(t("agents.key.title"))}</summary>
    ${roles.length ? `<form class="mvd-route-form" data-connect>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.name"))}</span>
      <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("agents.key.name_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.role"))}</span>
      <select class="ds-select" name="role">${roles.map((r) => `<option value="${esc(r.id)}"${r.id === wanted ? " selected" : ""}>${esc(roleShown(r.name))}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("agents.key.role_hint"))}</span></label>
      ${agentChoice(ctx, people)}
      <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("agents.key.via"))}</legend>
      <label class="ds-check"><input type="radio" name="via" value="bearer" checked> ${esc(t("agents.key.via_bearer"))}</label>
      <label class="ds-check"><input type="radio" name="via" value="url"> ${esc(t("agents.key.via_url"))}</label></fieldset>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.days"))}</span>
      <input class="ds-input" name="days" type="number" min="1" max="365" value="90" required></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.key.submit"))}</button></div></form>`
    : `<p>${esc(t("agents.key.no_roles"))} <a href="#/roles">${esc(t("roles.title"))}</a></p>`}</details>`;
  bindOnce(ctx, main);
  const say = (text) => { document.getElementById("agents-status").textContent = text; };
  const fail = (error) => (error.signin ? ctx.signin() : say(errorText(ctx, error)));
  main.querySelector("form[data-connect]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.target.querySelector("button[type=submit]");
    const data = new FormData(event.target);
    const name = data.get("name").trim();
    button.disabled = true;
    try {
      const answer = await send(ctx, `${API}/estate/roles/${encodeURIComponent(data.get("role"))}/connections`, "POST", { name, via: data.get("via"), days: Number(data.get("days")), ...(data.get("agent") ? { agent: data.get("agent") } : {}) });
      const role = roles.find((r) => r.id === data.get("role"))?.name || "";
      keepOnce(answer.assignment, credentialEntry(ctx, answer, name, role, me));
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
async function showRemove(ctx, said = "", chosen = null) {
  const { t, main } = ctx;
  const { may } = await rights(ctx);
  const only = new URLSearchParams(location.hash.split("?")[1] || "").get("only");
  const title = t(only ? "agents.remove" : "agents.remove.several");
  const top = `<p><a href="${PAGE}">${esc(t("agents.back"))}</a></p><h1>${esc(title)}</h1><p id="agents-status" role="status" tabindex="-1">${esc(said)}</p>`;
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

function rolesPart(ctx, agent, roles, may) {
  const { t } = ctx;
  if (!agent.roles) return "";
  const rows = agent.roles.map((r) => {
    const facts = [r.group ? t("access.role.through_group") : "", r.ends_at ? t("access.role.until", { date: formatDay(r.ends_at) }) : ""].filter(Boolean).join(" · ");
    const end = may(MANAGE) && !r.group
      ? confirmPart(ctx, { label: t("agents.role.end"), named: t("agents.role.end_named", { name: roleShown(r.name) }), text: t("agents.role.end_text", { name: roleShown(r.name) }), attr: `data-end-role="${esc(r.assignment)}"` })
      : "";
    return `<li class="mvd-route"><span class="mvd-route__body"><a href="#/roles/${esc(r.id)}"><strong>${esc(roleShown(r.name))}</strong></a>${facts ? `<span class="ds-muted">${esc(facts)}</span>` : ""}</span>${end}</li>`;
  }).join("");
  const free = roles.filter((r) => r.active && !agent.roles.some((own) => own.id === r.id));
  const add = may(MANAGE) && agent.active && free.length
    ? `<details class="mvd-mon-more"><summary>${esc(t("agents.role.add"))}</summary><form class="mvd-route-form" data-add-role>
      <label class="ds-field"><span class="ds-label">${esc(t("agents.key.role"))}</span>
      <select class="ds-select" name="role">${free.map((r) => `<option value="${esc(r.id)}">${esc(roleShown(r.name))}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("agents.role.add_hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.role.give"))}</button></div></form></details>`
    : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.roles"))}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("access.no_role"))}</p>`}${add}</section>`;
}

function connectionsPart(ctx, agent, clients, tokens, may, me) {
  const { t } = ctx;
  const now = Date.now();
  // Only the person who connected an agent renews its key; others connect it again.
  const mine = !agent.created_by || agent.created_by === me.name;
  const roleOf = (assignment) => agent.roles?.find((r) => r.assignment === assignment)?.name;
  // A key made for a role that ended stops with it, so it is not a way in any more.
  const ended = (k) => Boolean(k.assignment && agent.roles && !roleOf(k.assignment));
  const live = tokens.filter((k) => !k.revoked_at && !ended(k) && (!k.expires_at || Date.parse(k.expires_at) > now));
  const line = (title, facts, buttons) => `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(title)}</strong>
    <span class="ds-muted">${esc(facts.filter(Boolean).join(" · "))}</span></span><span class="mvd-route__actions">${buttons}</span></li>`;
  const made = (d) => t("agents.connection.made", { date: formatDay(d) });
  const until = (d) => (d ? t("agents.connection.until", { date: formatDay(d) }) : "");
  const clientRows = clients.map((c) => line(
    t("agents.connection.oauth", { client: c.client || t("agents.connection.unknown_client") }),
    [c.host, c.role ? t("agents.connection.as", { role: roleShown(c.role) }) : "", made(c.created_at), until(c.expires_at), c.used ? "" : t("agents.connection.never_used"), c.live ? "" : t("agents.connection.not_live")],
    may("core.token.revoke")
      ? confirmPart(ctx, { label: t("agents.connection.end"), named: t("agents.connection.end_named", { name: c.client }), text: t("agents.connection.end_text"), attr: `data-end-client="${esc(c.id)}"` })
      : "",
  ));
  const keyRows = live.map((k) => {
    const role = roleOf(k.assignment);
    const renew = may(MANAGE) && mine && role && agent.active && !k.replaced_by
      ? `<details class="mvd-confirm-step"><summary aria-label="${esc(t("agents.connection.renew_named", { role: roleShown(role) }))}">${esc(t("agents.connection.renew"))}</summary><form class="mvd-route-form" data-renew="${esc(k.assignment)}">
        <label class="ds-field"><span class="ds-label">${esc(t("agents.key.days"))}</span><input class="ds-input" name="days" type="number" min="1" max="365" value="90" required></label>
        <label class="ds-field"><span class="ds-label">${esc(t("agents.connection.grace"))}</span><select class="ds-select" name="grace"><option value="24">${esc(t("agents.connection.grace_day"))}</option><option value="0">${esc(t("agents.connection.grace_now"))}</option></select></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("agents.connection.renew"))}</button></div></form></details>`
      : "";
    const revoke = may("core.token.revoke")
      ? confirmPart(ctx, { label: t("agents.connection.revoke"), named: t("agents.connection.revoke_named", { name: k.label }), text: t("agents.connection.revoke_text"), attr: `data-revoke="${esc(k.id)}"` })
      : "";
    return line(t(`agents.via.${k.via}`), [role ? t("agents.connection.as", { role: roleShown(role) }) : k.label, k.replaced_by ? t("agents.connection.old") : "", made(k.created_at), until(k.expires_at)], renew + revoke);
  });
  const rows = [...clientRows, ...keyRows];
  return `<section class="mvd-mon-section"><h2>${esc(t("agents.connections"))}</h2>
    ${rows.length ? `<ul class="mvd-role__list">${rows.join("")}</ul>` : `<p class="ds-muted">${esc(t("agents.connections.empty"))}</p>`}</section>`;
}

// The agent this one is a connection of, or the connections it has itself.
function belongsPart(ctx, agent, people, may) {
  const { t } = ctx;
  const link = (a) => `<a href="${PAGE}/${esc(a.id)}">${esc(agentShown(a.name))}</a>`;
  const own = people.filter((p) => p.connection_of === agent.id);
  const head = people.find((p) => p.id === agent.connection_of);
  const choice = !own.length && may("core.principal.manage") ? agentChoice(ctx, people, { but: agent.id, chosen: agent.connection_of || "" }) : "";
  if (!own.length && !head && !choice) return "";
  return `<section class="mvd-mon-section"><h2>${esc(t(own.length ? "agents.own_connections" : "agents.connection_of"))}</h2>
    ${own.length ? `<ul class="mvd-role__list">${own.map((a) => `<li class="mvd-route">${link(a)}</li>`).join("")}</ul>` : `<p>${head ? link(head) : esc(t("agents.connection_of.none"))}</p>`}
    ${choice ? `<details class="mvd-mon-more"><summary>${esc(t("agents.connection_of.change"))}</summary><form class="mvd-route-form" data-belongs>${choice}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.save"))}</button></div></form></details>` : ""}</section>`;
}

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

async function showAgent(ctx, id) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const back = `<p><a href="${PAGE}">${esc(t("agents.back"))}</a></p>`;
  let agent;
  try {
    agent = await ctx.json(`${API}/principals/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error.status !== 404 && error.status !== 403) throw error;
    if (error.status === 403) {
      main.innerHTML = `${back}<h1>${esc(t("agents.title"))}</h1>${onceBoxes(ctx, me)}<p>${esc(t("access.error.forbidden"))}</p>`;
      bindOnce(ctx, main);
      return;
    }
  }
  if (agent?.kind !== "agent") {
    main.innerHTML = `${back}<h1>${esc(t("agents.title"))}</h1><p>${esc(t("agents.unknown"))}</p>`;
    return;
  }
  const at = encodeURIComponent(id);
  const [clients, tokens, wakes, roles, recent, people, allowed] = await Promise.all([
    ctx.json(`${API}/oauth/connections?principal=${at}`),
    ctx.json(`${API}/principals/${at}/tokens`),
    loadWakes(ctx, may),
    may(MANAGE) && may("core.role.read") ? optional(ctx.json(`${API}/estate/roles`), []) : [],
    may("core.audit.read") ? recentPart(ctx, "agent", agent.name) : "",
    optional(ctx.json(`${API}/principals`), []),
    mayPart(ctx, agent),
  ]);
  const made = agent.created_by
    ? t("access.made_by", { date: formatDay(agent.created_at), name: agentShown(agent.created_by) })
    : t("access.made", { date: formatDay(agent.created_at) });
  // Pausing the agent people see stops all of it; each connection is resumed on its own page.
  const own = people.filter((p) => p.connection_of === id && p.active);
  const pause = !may("core.principal.manage")
    ? ""
    : agent.active
      ? confirmPart(ctx, { label: t("agents.pause"), text: t(own.length ? "agents.pause_all_text" : "agents.pause_text", { count: own.length }), attr: 'data-active="0"' })
      : `<button class="ds-btn" type="button" data-active="1">${esc(t("agents.resume"))}</button>
        ${agent.name.startsWith("machine.") ? "" : `<a class="ds-btn" href="${PAGE}/remove?only=${at}">${esc(t("agents.remove"))}</a>`}`;
  main.innerHTML = `${back}<h1>${esc(agentShown(agent.name))}</h1>${agent.display_name ? `<p>${technicalName(ctx, agent)}</p>` : ""}<p id="agents-status" role="status"></p>${onceBoxes(ctx, me)}
    <p class="mvd-mon-head">${quietIcon(ctx, agent.active ? "circle-check" : "clock", t(agent.active ? "agents.state.active" : "agents.state.paused"), agent.active ? "healthy" : "unknown")} ${esc(t(agent.active ? "agents.state.active" : "agents.state.paused"))}</p>
    <p>${esc(seenText(ctx, agent))}<br><span class="ds-muted">${esc(made)}</span></p>
    ${allowed}${rolesPart(ctx, agent, roles, may)}${connectionsPart(ctx, agent, clients, tokens, may, me)}${belongsPart(ctx, agent, people, may)}
    ${may("core.principal.manage") && !agent.name.startsWith("machine.") ? displayNamePart(ctx, agent) : ""}
    ${wakes ? wakePart(ctx, wakes.get(id), may) : ""}${recent}
    ${pause ? `<section class="mvd-mon-section">${pause}</section>` : ""}`;
  bindOnce(ctx, main);

  const change = changer(ctx, me, "agents-status", () => showAgent(ctx, id));
  const on = onEach(main);
  bindDisplayName(ctx, change, `${API}/principals/${at}`);
  on("[data-end-role]", "click", (el) =>
    change(() => send(ctx, `${API}/estate/assignments/${encodeURIComponent(el.dataset.endRole)}`, "DELETE"), "agents.role.ended"));
  on("form[data-belongs]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/principals/${at}/connection-of`, "PUT", { agent: data.get("agent") || null }), "access.saved"));
  on("form[data-add-role]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/estate/roles/${encodeURIComponent(data.get("role"))}/assignments`, "POST", { principal: id }), "agents.role.given"));
  on("[data-end-client]", "click", (el) =>
    change(() => send(ctx, `${API}/oauth/connections/${encodeURIComponent(el.dataset.endClient)}`, "DELETE"), "agents.connection.ended"));
  on("[data-revoke]", "click", (el) =>
    change(() => send(ctx, `${API}/tokens/${encodeURIComponent(el.dataset.revoke)}`, "DELETE"), "agents.connection.revoked"));
  on("form[data-renew]", "submit", (el, data) =>
    change(async () => {
      const answer = await send(ctx, `${API}/estate/assignments/${encodeURIComponent(el.dataset.renew)}/token`, "POST", { days: Number(data.get("days")), grace_hours: Number(data.get("grace")) });
      // Who is signed in now, in case another tab changed that since this page was drawn.
      const now = await ctx.json(`${API}/me`).catch(() => me);
      keepOnce(`renew:${el.dataset.renew}`, credentialEntry(ctx, answer, agent.name, agent.roles?.find((r) => r.assignment === el.dataset.renew)?.name || "", now));
    }, "agents.connection.renewed"));
  on("[data-active]", "click", (el) => {
    const active = el.dataset.active === "1";
    const set = (one) => send(ctx, `${API}/principals/${encodeURIComponent(one)}/active`, "PUT", { active });
    const left = [];
    change(async () => {
      await set(id);
      // One that cannot be paused does not keep the others going.
      for (const one of active ? [] : own) await set(one.id).catch(() => left.push(agentShown(one.name)));
    }, "access.saved").then(() => {
      const said = document.getElementById("agents-status");
      if (left.length && said) said.textContent = t("agents.pause_left", { names: left.join(", ") });
    });
  });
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

export async function showAgents(ctx) {
  await Promise.all(ACCESS_ICONS.map(ctx.loadIcon));
  if (/^#\/agents\/connect(\?|$)/.test(location.hash)) return showConnect(ctx);
  if (/^#\/agents\/remove(\?|$)/.test(location.hash)) return showRemove(ctx);
  const id = idFromHash();
  return id ? showAgent(ctx, id) : showList(ctx);
}
