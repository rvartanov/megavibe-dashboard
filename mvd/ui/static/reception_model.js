// What the Reception makes of the lists it reads (docs/design/product.md section 4). No
// imports and no DOM, so it runs in the tests as it is.

export const EXPIRY_DAYS = 30;
const RECENT = 10;

// The machines that do not simply report, with why. ``stateOf`` is machineState of machines.js.
export function machineTrouble(machines, stateOf) {
  return machines
    .map((m) => ({ name: m.name, state: stateOf(m) === "online" && m.paused ? "paused" : stateOf(m) }))
    .filter((m) => m.state !== "online");
}

// ``next`` is the certificate that ends first; ``soon`` is all that ends within 30 days.
export function expiries(certificates) {
  const dated = certificates
    .filter((c) => c.expires && Number.isFinite(c.days_left))
    .sort((a, b) => a.days_left - b.days_left);
  return { next: dated[0] || null, soon: dated.filter((c) => c.days_left <= EXPIRY_DAYS) };
}

// The connected AI services: agents that are on, without the machines' own agents. ``wakes`` is
// null for someone who may not read how agents are woken.
export function agentsOf(principals, wakes) {
  const options = new Map((wakes || []).map((w) => [w.principal, w]));
  return principals
    .filter((p) => p.kind === "agent" && p.active && !p.name.startsWith("machine."))
    .map((p) => ({ ...p, wake: wakes ? options.get(p.id) || { kind: "none" } : null }))
    .sort((a, b) => a.name.localeCompare(b.name));
}

// Whether nobody at all fills the Concierge role; false when the roles are not yours to see.
export function conciergeMissing(principals) {
  const seen = principals.filter((p) => p.active && Array.isArray(p.roles));
  return seen.length > 0 && !seen.some((p) => p.roles.some((r) => r.name === "concierge"));
}

// The last changes: what was done, without signing in and without the agents' own traffic.
export function recentChanges(entries) {
  return entries
    .filter((e) => e.outcome === "ok" && !/^(core\.session\.|system\.agent\.)/.test(e.action))
    .slice(0, RECENT);
}

// The first set-up of an install (product.md section 5), each step with whether it is done. A
// list that is null was not yours to read, or could not be read: its step is left out.
export function setupSteps({ signIn, topics, machines, checks, principals }) {
  const works = (topic, also = []) => {
    const line = (topics || []).find((x) => x.topic === topic);
    return line ? ["works", ...also].includes(line.state) : null;
  };
  const roles = principals && principals.some((p) => Array.isArray(p.roles));
  return [
    { id: "passkey", href: "#/account", done: signIn && signIn.passkeys > 0 },
    { id: "mail", href: "#/settings?card=mail", done: works("mail") },
    { id: "address", href: "#/account", done: signIn && Boolean(signIn.email) },
    { id: "vault", href: "#/settings?card=vault", done: works("vault") },
    { id: "machine", href: "#/machines", done: machines && machines.some((m) => m.reported_at) },
    { id: "checks", href: "#/monitoring", done: checks === null ? null : checks > 0 },
    { id: "background", href: "#/settings?card=background", done: works("background", ["not_used"]) },
    { id: "concierge", href: "#/settings?card=concierge", optional: true, done: roles ? !conciergeMissing(principals) : null },
    { id: "dns", href: "#/settings?card=dns", optional: true, done: works("dns") },
  ].filter((step) => step.done !== null && step.done !== undefined);
}

// Shown while a required step is open; once those are done it can be hidden, and it goes by
// itself when nothing is left. ``asked``: opened on purpose, from the settings.
export function setupShown(steps, { hidden, asked }) {
  if (asked) return steps.length > 0;
  const open = steps.filter((s) => !s.done);
  return open.some((s) => !s.optional) || (open.length > 0 && !hidden);
}
