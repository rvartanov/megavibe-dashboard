// The page Who (docs/design/product.md 2.8, ADR 0028 decisions 15 and 19): everybody who can do
// something in MVD in one list. #/who is the list, #/who/<id> one person or agent, #/who/connect
// connects an AI or program and #/who/remove removes paused ones. Plain ES module, no build step.
import { formatDateTime } from "/static/ds/js/i18n.js";
import { esc } from "/static/ds/js/nav.js";
import { ACCESS_ICONS, API, bindOnce, idFromHash, onceBoxes, optional, quietIcon, rights, rolesText, seenText, technicalName } from "/static/access.js";
import { agentShown } from "/static/actor.js";
import { CONCIERGE, loadWakes, showAgent, showConnect, showRemove } from "/static/agents.js";
import { addPersonPart, bindAddPerson, personRow, showPerson } from "/static/people.js";

const PAGE = "#/who";
const UNUSED_DAYS = 90;

// A machine's own agent signs in as machine.<name>; it belongs with its machine.
const isMachine = (a) => a.name.startsWith("machine.") && !(a.roles || []).length;

// Who was not seen for a long time, or never since they were made. Only for who can get in: the
// others are folded away or are told how to get in.
export function unused(who, now = Date.now()) {
  const last = Date.parse(who.last_seen_at || who.created_at || "");
  return Boolean(who.active) && !(who.connects || []).includes("builtin") && now - last > UNUSED_DAYS * 86400000;
}

// One list out of what the server says. Who is off, or has nothing left that works, is folded away.
export function sorted(everyone) {
  const agents = everyone.filter((p) => p.kind === "agent" && !isMachine(p));
  const works = (a) => a.active && (a.connects || []).length > 0;
  const under = (a) => (works(a) ? agents.filter((c) => c.connection_of === a.id && works(c)) : []);
  const folded = new Set(agents.flatMap((a) => under(a).map((c) => c.id)));
  return {
    people: everyone.filter((p) => p.kind === "person" && p.active),
    // Of whom nobody said it yet stands with the AIs, and its row says so.
    ais: agents.filter((a) => works(a) && !folded.has(a.id) && a.sort !== "program"),
    programs: agents.filter((a) => works(a) && !folded.has(a.id) && a.sort === "program"),
    under,
    machines: everyone.filter((p) => p.kind === "agent" && p.active && isMachine(p)),
    off: [
      ...everyone.filter((p) => p.kind === "person" && !p.active),
      ...agents.filter((a) => !works(a)),
      ...everyone.filter((p) => p.kind === "agent" && !p.active && isMachine(p)),
    ],
  };
}

const warning = (ctx, who) => (unused(who) ? `<span>${quietIcon(ctx, "triangle-alert", ctx.t("who.unused"), "degraded")} ${esc(ctx.t("who.unused"))}</span>` : "");

function agentRow(ctx, agent, wakes, connections = []) {
  const { t } = ctx;
  const failing = Boolean(wakes?.get(agent.id)?.failures);
  const [icon, word, tone] = !agent.active
    ? ["clock", "agents.state.paused", "unknown"]
    : failing
      ? ["triangle-alert", "agents.state.wake_failing", "degraded"]
      : (agent.connects || []).length
        ? ["circle-check", "agents.state.connected", "healthy"]
        : ["circle-help", "agents.state.no_connection", "unknown"];
  const own = (agent.connects || []).includes("builtin") ? `<span>${esc(t("agents.via.builtin"))}</span>` : "";
  const state = (tone === "healthy" ? own : `<span>${esc(t(word))}</span>`) + (agent.sort ? "" : `<span>${esc(t("who.sort.ask"))}</span>`);
  return `<li><a class="mvd-mon-row" href="${PAGE}/${esc(agent.id)}">${quietIcon(ctx, icon, t(word), tone)}
    <span class="mvd-mon-row__body"><strong>${esc(agentShown(agent.name))}</strong>${technicalName(ctx, agent)}
    ${agent.roles ? `<span>${esc(rolesText(ctx, agent))}</span>` : ""}${state}
    <span class="ds-muted">${esc(seenText(ctx, agent))}</span>${warning(ctx, agent)}</span></a>
    ${connections.length ? `<details class="mvd-mon-more"><summary>${esc(t("agents.more_connections", { count: connections.length, name: agentShown(agent.name) }))}</summary>
      <ul class="mvd-mon-list">${connections.map((c) => agentRow(ctx, c, wakes)).join("")}</ul></details>` : ""}</li>`;
}

// Who still comes in at the address of the old hub. Nobody there: that entrance can close.
function oldKeys(ctx, old) {
  const { t } = ctx;
  if (!old?.keys.length) return "";
  const used = (key) => (key.last_used_at
    ? t("who.old_keys.used", { when: formatDateTime(key.last_used_at) })
    : t("who.old_keys.unused", { when: formatDateTime(old.since) }));
  return `<details class="mvd-mon-more" data-old-keys><summary>${esc(t("who.old_keys", { count: old.keys.length }))}</summary>
    <p>${esc(t("who.old_keys.about"))}</p>
    <ul class="mvd-mon-list">${old.keys.map((key) => `<li><a class="mvd-mon-row" href="${PAGE}/${esc(key.principal)}">${quietIcon(ctx, "clock", t("who.old_keys.one"), key.last_used_at ? "degraded" : "unknown")}
      <span class="mvd-mon-row__body"><strong>${esc(agentShown(key.name))}</strong><span>${esc(used(key))}</span>
      <span class="ds-muted">${esc(t("who.old_keys.label", { label: key.label }))}</span></span></a></li>`).join("")}</ul></details>`;
}

async function showList(ctx) {
  const { t, main } = ctx;
  const { me, may } = await rights(ctx);
  const [everyone, wakes, old] = await Promise.all([ctx.json(`${API}/principals`), loadWakes(ctx, may), optional(ctx.json("/api/communication/hub-keys"), null)]);
  const { people, ais, programs, under, machines, off } = sorted(everyone);
  const row = (p) => (p.kind === "person" ? personRow(ctx, p, me, may, warning(ctx, p)) : agentRow(ctx, p, wakes, under(p)));
  const rows = (list) => `<ul class="mvd-mon-list">${list.map(row).join("")}</ul>`;
  const nobody = everyone.every((p) => p.roles) && !everyone.some((p) => p.active && p.roles.some((r) => r.name === CONCIERGE));
  const removable = off.some((p) => p.kind === "agent" && !p.active);
  main.innerHTML = `<h1>${esc(t("who.title"))}</h1><p>${esc(t("who.intro"))}</p>
    <p id="people-status" role="status"></p>${onceBoxes(ctx, me)}
    <section class="mvd-mon-section"><h2>${esc(t("who.people"))}</h2>${addPersonPart(ctx, may)}${rows(people)}</section>
    <section class="mvd-mon-section"><h2>${esc(t("who.ais"))}</h2>
      ${may("core.role.manage") ? `<p><a class="ds-btn" href="${PAGE}/connect">${esc(t("agents.connect"))}</a></p>` : ""}
      ${nobody ? `<p class="ds-muted">${esc(t("agents.no_concierge"))}</p>` : ""}
      ${ais.length ? rows(ais) : `<p>${esc(t("agents.empty"))}</p>`}</section>
    ${programs.length ? `<section class="mvd-mon-section"><h2>${esc(t("who.programs"))}</h2>${rows(programs)}</section>` : ""}
    ${machines.length ? `<section class="mvd-mon-section"><h2>${esc(t("who.machines"))}</h2>
      <p>${esc(t("agents.machines_about"))} <a href="#/machines">${esc(t("who.to_machines"))}</a></p>
      <details class="mvd-mon-more"><summary>${esc(t("agents.machines", { count: machines.length }))}</summary>${rows(machines)}</details></section>` : ""}
    ${off.length ? `<details class="mvd-mon-more" data-off><summary>${esc(t("who.off", { count: off.length }))}</summary>
      ${removable && may("core.principal.manage") ? `<p><a class="ds-btn" href="${PAGE}/remove">${esc(t("agents.remove.several"))}</a></p>` : ""}${rows(off)}</details>` : ""}${oldKeys(ctx, old)}`;
  bindOnce(ctx, main);
  bindAddPerson(ctx, me, may);
}

async function showOne(ctx, id) {
  const { t, main } = ctx;
  let who = null;
  let problem = "who.unknown";
  try {
    who = await ctx.json(`${API}/principals/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error.status !== 404 && error.status !== 403) throw error;
    if (error.status === 403) problem = "access.error.forbidden";
  }
  if (who?.kind === "person") return showPerson(ctx, id);
  if (who) return showAgent(ctx, id);
  // A key that was just made is shown once, also to who may not see the agent itself.
  const me = await optional(ctx.json(`${API}/me`), null);
  main.innerHTML = `<p><a href="${PAGE}">${esc(t("who.back"))}</a></p><h1>${esc(t("who.title"))}</h1>${me ? onceBoxes(ctx, me) : ""}<p>${esc(t(problem))}</p>`;
  bindOnce(ctx, main);
}

export async function showWho(ctx) {
  await Promise.all(ACCESS_ICONS.map(ctx.loadIcon));
  if (/^#\/who\/connect(\?|$)/.test(location.hash)) return showConnect(ctx);
  if (/^#\/who\/remove(\?|$)/.test(location.hash)) return showRemove(ctx);
  const id = idFromHash();
  return id ? showOne(ctx, id) : showList(ctx);
}
