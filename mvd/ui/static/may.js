// What one person or agent may do, in words, and through what (ADR 0028 decision 16). The server
// says it with the same answer as the check at each call. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { API, optional } from "/static/access.js";
import { roleShown } from "/static/actor.js";

const LEVELS = ["look", "work", "manage"];
const SHOWN = 3; // rights beyond the level that are named in the line; the rest is in the details

const known = (ctx, key, args) => {
  const text = ctx.t(key, args);
  return text === key ? "" : text;
};

const plain = (part) => {
  try {
    return decodeURIComponent(part);
  } catch {
    return part;
  }
};
// The last part of the scope of one item in the vault: it has no name there, only a mark.
const ITEM = /\/%2F[0-9a-f]{16}$/;

// "vault:website" in words; a place of a kind without words stays as it is.
export function placeText(ctx, place) {
  if (!place) return "";
  const at = place.indexOf(":");
  const kind = place.slice(0, at);
  const item = kind === "vault" && ITEM.test(place);
  const name = place.slice(at + 1).replace(item ? ITEM : /$^/, "").split("/").map(plain).join("/");
  return known(ctx, `rights.place.${item ? "vault_item" : kind}`, { name }) || place;
}

const modeText = (ctx, mode) => (mode === "free" ? "" : ctx.t(`rights.mode.${mode}`));

// What comes on top of the level: by name always, and the start of a level that is not complete.
const beyond = (line) => {
  const reached = LEVELS.indexOf(line.level);
  return line.actions.filter((a) => !LEVELS.includes(a.level) || LEVELS.indexOf(a.level) > reached);
};

export function levelText(ctx, line) {
  if (line.except) return ctx.t("rights.nothing_here");
  const extra = beyond(line);
  const named = extra.slice(0, SHOWN).map((a) => {
    const mode = modeText(ctx, a.mode);
    return mode ? ctx.t("rights.with_mode", { name: ctx.t(a.label), mode }) : ctx.t(a.label);
  });
  if (extra.length > SHOWN) named.push(ctx.t("rights.more", { count: extra.length - SHOWN }));
  // A level is the same in every mode; how much of it asks first is said once.
  const changes = line.actions.filter((a) => !extra.includes(a) && a.risk !== "read");
  const modes = new Set(changes.map((a) => a.mode));
  const mode = modes.size > 1 ? ctx.t("rights.mode.mixed") : modeText(ctx, [...modes][0] || "free");
  const level = line.level && (known(ctx, `rights.level.${line.part}.${line.level}`) || ctx.t(`rights.level.${line.level}`));
  return [level && (mode ? ctx.t("rights.with_mode", { name: level, mode }) : level), named.join(", ")].filter(Boolean).join(" + ");
}

function throughText(ctx, line) {
  const singles = line.through.filter((w) => w.kind === "single").length;
  const others = line.through.filter((w) => w.kind !== "single").map((w) =>
    w.kind === "role"
      ? `<a href="#/roles/${esc(w.id)}">${esc(roleShown(w.name || w.id))}</a>`
      : esc(ctx.t("rights.through.group", { name: w.name || w.id })));
  if (line.everyone) others.push(esc(ctx.t("rights.through.everyone")));
  if (singles) others.push(esc(ctx.t(singles > 1 ? "rights.through.singles" : "rights.through.single")));
  return others.length ? `<span class="ds-muted">${esc(ctx.t("rights.through"))} ${others.join(", ")}</span>` : "";
}

const partText = (ctx, line) => {
  const place = placeText(ctx, line.place);
  return `<strong>${esc(ctx.t(`rights.part.${line.part}`))}</strong>${place ? ` · ${esc(place)}` : ""}`;
};

const lineRow = (ctx, line) => `<li class="mvd-route"><span class="mvd-route__body"><span>${partText(ctx, line)}</span>
    <span>${esc(levelText(ctx, line))}</span>${throughText(ctx, line)}</span></li>`;

const detailRow = (ctx, line) => `<li class="mvd-route"><span class="mvd-route__body"><span>${partText(ctx, line)}</span>
    ${line.actions.map((a) => `<span>${esc(ctx.t(a.label))} <span class="ds-muted">${esc([a.name, modeText(ctx, a.mode)].filter(Boolean).join(" · "))}</span></span>`).join("") || `<span>${esc(ctx.t("rights.nothing_here"))}</span>`}</span></li>`;

function wayText(ctx, way) {
  const facts = [
    way.label,
    way.limited ? ctx.t("rights.way.limited") : "",
    way.ends_at ? ctx.t("agents.connection.until", { date: formatDay(way.ends_at) }) : "",
  ].filter(Boolean).join(" · ");
  const name = ctx.t(`rights.way.${way.way}`);
  return facts ? `${name} (${facts})` : name;
}

// Given, and still nothing: the machine itself decides too.
const STOP = "system.machine.stop";

function refusedPart(ctx, group) {
  if (!group.refused.length) return "";
  const name = (r) => `${ctx.t(r.label)} · ${placeText(ctx, r.place) || ctx.t("rights.everywhere")}`;
  // Stopping asks for something else than the other rights on a machine.
  const [stop, others] = [true, false].map((is) => group.refused.filter((r) => (r.name === STOP) === is));
  const part = (some, why) => (some.length ? `<p>${esc(ctx.t(why))}</p><ul>${some.map((r) => `<li>${esc(name(r))}</li>`).join("")}</ul>` : "");
  return `<details class="mvd-mon-more"><summary>${esc(ctx.t("rights.refused", { count: group.refused.length }))}</summary>
    ${part(others, "rights.refused.why")}${part(stop, "rights.refused.stop")}</details>`;
}

function groupPart(ctx, group, several) {
  // Everybody has these for themselves; they stand in the details only.
  const lines = group.lines.filter((l) => l.part !== "account");
  const count = group.lines.reduce((n, l) => n + l.actions.length, 0);
  return `${several ? `<h3>${esc(group.ways.map((w) => wayText(ctx, w)).join(", "))}</h3>` : ""}
    ${lines.length ? `<ul class="mvd-role__list">${lines.map((l) => lineRow(ctx, l)).join("")}</ul>` : `<p>${esc(ctx.t("rights.none"))}</p>`}
    ${count ? `<details class="mvd-mon-more"><summary>${esc(ctx.t("rights.details", { count }))}</summary><ul class="mvd-role__list">${group.lines.map((l) => detailRow(ctx, l)).join("")}</ul></details>` : ""}${refusedPart(ctx, group)}`;
}

// What `mayPart` shows, with what sleeps in `asleep` and `roles_asleep`; null for who may not see it.
export const loadMay = (ctx, who) => optional(ctx.json(`${API}/principals/${encodeURIComponent(who.id)}/may`), null);

export function mayPart(ctx, who, found) {
  const { t } = ctx;
  if (!found) return "";
  const notes = [
    found.asleep.length ? t(found.asleep.length > 1 ? "rights.asleep.singles" : "rights.asleep.single", { count: found.asleep.length }) : "",
    found.roles_asleep.length ? t(who.kind === "person" ? "rights.asleep.roles" : "rights.asleep.roles_agent") : "",
  ].filter(Boolean);
  const body = found.may.length
    ? `${found.may.length > 1 ? `<p>${esc(t("rights.per_way"))}</p>` : ""}${found.may.map((g) => groupPart(ctx, g, found.may.length > 1)).join("")}`
    : `<p>${esc(t(who.active ? "rights.no_way_in" : "rights.paused"))}</p>`;
  return `<section class="mvd-mon-section"><h2>${esc(t("rights.may"))}</h2>${body}${notes.map((n) => `<p class="ds-muted">${esc(n)}</p>`).join("")}</section>`;
}

// What a role gives whoever has it, on the page of that role.
export async function roleMayPart(ctx, role) {
  const found = await optional(ctx.json(`${API}/estate/roles/${encodeURIComponent(role)}/may`), null);
  if (!found) return "";
  const body = found.lines.length || found.refused.length ? groupPart(ctx, found, false) : `<p class="ds-muted">${esc(ctx.t("roles.grants.empty"))}</p>`;
  return `<section class="mvd-mon-section"><h2>${esc(ctx.t("rights.may"))}</h2>${body}</section>`;
}

const reachRow = (ctx, one) => `<li class="mvd-route"><span class="mvd-route__body"><a href="#/who/${esc(one.id)}"><strong>${esc(one.display_name || one.name)}</strong></a>
    ${one.lines.map((line) => `<span>${one.lines.length > 1 ? `${esc(ctx.t(`rights.part.${line.part}`))}: ` : ""}${esc(levelText(ctx, line))}</span>${throughText(ctx, line)}`).join("")}</span></li>`;

// Who can do something on one place, such as "machine:server-a": what, and through what. Empty
// for who may not see everybody's rights.
export async function reachList(ctx, place) {
  const found = await optional(ctx.json(`${API}/reach?${new URLSearchParams({ place })}`), null);
  if (!found) return "";
  return `<section class="mvd-mon-section"><h2>${esc(ctx.t("rights.reach"))}</h2>
    ${found.length ? `<ul class="mvd-role__list">${found.map((one) => reachRow(ctx, one)).join("")}</ul>` : `<p>${esc(ctx.t("rights.reach.nobody"))}</p>`}</section>`;
}
