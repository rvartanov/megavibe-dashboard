// Who did something, as a person reads it. The server names an actor for the record
// ("role:concierge via agent:helper"); a page shows "helper (role concierge)" and, where the
// record itself matters, the full name in a title. An unknown form stays as it is.
// Plain ES module, no build step. The texts are plain text: escape them like any other.

// What people read instead of the name of an agent or a role (ADR 0003 decision 20), by that
// name. Empty until it is loaded, and for who may not read those lists: then the name shows.
let displayNames = { agents: {}, roles: {} };
const shownAs = (names, name) => (names && Object.hasOwn(names, name) ? names[name] : name);
export const agentShown = (name) => shownAs(displayNames.agents, name);
export const roleShown = (name) => shownAs(displayNames.roles, name);

export async function loadDisplayNames(json) {
  displayNames = await json("/api/core/display-names").catch(() => ({}));
}

const OF = /^(?:person|agent):(.+)$/;
const ROLE = /^role:(\S+) via (?:person|agent):(\S+)(?: with (\S+))?(?: \+\d+ more)?$/;
const ORDER = /^(.+) for person:(\S+) order=\S+$/;
const BEHALF = /^(.+) on behalf of (?:person|agent):(\S+)$/;
const OWN = /^(?:system|concierge|monitoring|security|core):?[a-z-]*$/;

export function actorName({ t }, actor) {
  const raw = String(actor ?? "");
  let m = ORDER.exec(raw);
  if (m) return t("actor.order", { who: actorName({ t }, m[1]), name: agentShown(m[2]) });
  m = BEHALF.exec(raw);
  if (m) return t("actor.behalf", { who: actorName({ t }, m[1]), name: agentShown(m[2]) });
  m = ROLE.exec(raw);
  if (m) {
    const roles = [m[1], ...(m[3] ? m[3].split(",").map((r) => r.replace(/^role:/, "")) : [])];
    return t("actor.role", { name: agentShown(m[2]), role: roles.map(roleShown).join(", ") });
  }
  m = OF.exec(raw);
  if (m) return agentShown(m[1]);
  if (raw === "operator:cli") return t("actor.operator");
  return OWN.test(raw) ? t("actor.system") : raw;
}
