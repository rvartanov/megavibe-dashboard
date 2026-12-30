// What the Monitoring page and its editor (monitoring_edit.js) share: the words and icons for
// states, times and checks. Plain ES module.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

// The kinds that report by themselves; MVD never measures these.
export const PUSH = new Set(["push", "usage_push"]);
export const PAGE = "#/monitoring";
export const ORDER = ["failed", "unknown", "degraded", "healthy"];
// One shape per state, so the state never rests on colour alone.
export const ICON = { healthy: "circle-check", degraded: "triangle-alert", failed: "octagon-alert", unknown: "circle-help", never: "clock", paused: "clock" };
export const MONITORING_ICONS = [...new Set(Object.values(ICON))];
// The three groups a person recognises; networks are no level of their own.
export const SECTION = { service: "services", external: "services", machine: "machines", network: "machines", domain: "domains" };
export const SECTIONS = ["services", "machines", "domains"];

export const lang = (ctx) => ctx.i18n.locale;
export const textOf = (ctx, pair) => (pair ? pair[lang(ctx)] || pair.en || pair.nl || "" : "");
export const rank = (state) => ORDER.indexOf(state === "never" ? "unknown" : state === "paused" ? "healthy" : state);

// A check's state as a person reads it: a stale reading is no reading.
export function checkState(check) {
  if (check.paused_until) return "paused";
  if (!check.measured) return "never";
  if (check.stale) return "unknown";
  return check.status;
}

export function worstOf(states) {
  if (!states.length) return "never";
  // What is paused says nothing about the rest; only when all is paused the thing is.
  const counted = states.filter((x) => x !== "paused");
  if (!counted.length) return "paused";
  return counted.sort((a, b) => rank(a) - rank(b))[0];
}

// The word for a state; a thing that reports by itself "does not report" instead of "no reading".
export function stateWord(ctx, state, pushOnly = false) {
  if (state === "unknown" && pushOnly) return ctx.t("monitoring.state.not_reporting");
  return ctx.t(`monitoring.state.${state}`);
}

export function stateIcon(ctx, state, label, hidden = false) {
  const name = label || stateWord(ctx, state);
  const tone = state === "never" || state === "paused" ? "unknown" : state;
  const named = hidden ? 'aria-hidden="true"' : `role="img" aria-label="${esc(name)}" title="${esc(name)}"`;
  return `<span class="mvd-state mvd-state--${esc(tone)}" ${named}>${ctx.icons.get(ICON[state]) || ""}</span>`;
}

export function stateBadge(ctx, state, word) {
  const tone = state === "never" || state === "paused" ? "unknown" : state;
  return `<span class="mvd-badge mvd-badge--${esc(tone)}">${ctx.icons.get(ICON[state]) || ""}${esc(word || stateWord(ctx, state))}</span>`;
}

// "2 min", "3 uur", "4 dagen": how long, for the brackets after an absolute time.
export function duration(ctx, from, to = Date.now()) {
  const minutes = Math.max(0, Math.round((to - new Date(from).getTime()) / 60000));
  if (minutes < 60) return ctx.t("monitoring.dur.minutes", { n: minutes });
  const hours = Math.round(minutes / 60);
  if (hours === 1) return ctx.t("monitoring.dur.hour");
  if (hours < 48) return ctx.t("monitoring.dur.hours", { n: hours });
  return ctx.t("monitoring.dur.days", { n: Math.round(hours / 24) });
}

export const when = (ctx, at) => ctx.t("monitoring.when", { at: formatDateTime(at), ago: duration(ctx, at) });

export function everyText(ctx, seconds) {
  if (!seconds) return "";
  if (seconds < 3600) return ctx.t(Math.round(seconds / 60) === 1 ? "monitoring.every.minute" : "monitoring.every.minutes", { n: Math.round(seconds / 60) });
  if (seconds < 86400) return ctx.t(Math.round(seconds / 3600) === 1 ? "monitoring.every.hour" : "monitoring.every.hours", { n: Math.round(seconds / 3600) });
  return ctx.t(Math.round(seconds / 86400) === 1 ? "monitoring.every.day" : "monitoring.every.days", { n: Math.round(seconds / 86400) });
}

// "Website bereikbaar · app.example.test · elke minuut"
export function checkName(ctx, check, withEvery = true) {
  const parts = [ctx.t(`monitoring.type.${check.type}`)];
  if (check.target) parts.push(check.target);
  if (withEvery && check.interval_seconds) parts.push(everyText(ctx, check.interval_seconds));
  return parts.join(" · ");
}

// Two checks of one thing that would read the same (two jobs that report by themselves) get the
// last part of their id, which is what tells them apart: "Meldt zich · backup · elk uur".
export function checkNames(ctx, checks, withEvery = true) {
  const plain = new Map(checks.map((c) => [c.id, checkName(ctx, c, false)]));
  const seen = new Map();
  for (const name of plain.values()) seen.set(name, (seen.get(name) || 0) + 1);
  return new Map(checks.map((c) => {
    const own = seen.get(plain.get(c.id)) > 1 && !c.target ? c.id.split(".").pop() : "";
    return [c.id, checkName(ctx, own ? { ...c, target: own } : c, withEvery)];
  }));
}

// A sentence of the server that ends by naming a place in words ("...: Settings, GitHub.") gets
// that place as a link. Any other sentence stays as it is. Returns HTML.
const PLACES = [
  [/(?:Settings|Instellingen), GitHub\.?$/, "#/settings?card=github"],
  [/(?:Settings, AI services|Instellingen, AI-diensten)\.?$/, "#/settings?card=ai"],
];

export function placed(text) {
  for (const [tail, href] of PLACES) {
    const found = tail.exec(text);
    if (found) return `${esc(text.slice(0, found.index))}<a href="${href}">${esc(found[0].replace(/\.$/, ""))}</a>${found[0].endsWith(".") ? "." : ""}`;
  }
  return esc(text);
}
