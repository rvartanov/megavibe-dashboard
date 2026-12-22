/* Semantic colour and symbol language (Vitality #80). Lucide icons (ISC licence, see
   icons/lucide/LICENSE), inline SVG, no CDN. Every icon is aria-hidden: the text label next
   to it carries the meaning, and the colour is a third, extra signal (WCAG 1.4.1).
   The same shapes are in icons/lucide/<name>.svg for server-rendered apps. */

export const ICONS = {
  "info": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 16v-4M12 8h.01\"/>",
  "lightbulb": "<path d=\"M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5M9 18h6M10 22h4\"/>",
  "circle-check": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"m16 9-5.5 5.5L8 12\"/>",
  "triangle-alert": "<path d=\"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3M12 9v4M12 17h.01\"/>",
  "octagon-alert": "<path d=\"M12 16h.01M12 8v4M15.312 2a2 2 0 0 1 1.414.586l4.688 4.688A2 2 0 0 1 22 8.688v6.624a2 2 0 0 1-.586 1.414l-4.688 4.688a2 2 0 0 1-1.414.586H8.688a2 2 0 0 1-1.414-.586l-4.688-4.688A2 2 0 0 1 2 15.312V8.688a2 2 0 0 1 .586-1.414l4.688-4.688A2 2 0 0 1 8.688 2z\"/>",
  "calendar-clock": "<path d=\"M16 14v2.2l1.6 1M16 2v3M21 7.338V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h2.338M3 9h5.859M8 2v3\"/><circle cx=\"16\" cy=\"16\" r=\"6\"/>",
  "battery-charging": "<path d=\"m11 7-3 5h4l-3 5M14.856 6H16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.935M22 14v-4M5.14 18H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h2.936\"/>",
  "flag": "<path d=\"M4 22V4a1 1 0 0 1 .4-.8A6 6 0 0 1 8 2c3 0 5 2 7.333 2q2 0 3.067-.8A1 1 0 0 1 20 4v10a1 1 0 0 1-.4.8A6 6 0 0 1 16 16c-3 0-5-2-8-2a6 6 0 0 0-4 1.528\"/>",
  "waves": "<path d=\"M2 12q2.5 2 5 0t5 0 5 0 5 0M2 19q2.5 2 5 0t5 0 5 0 5 0M2 5q2.5 2 5 0t5 0 5 0 5 0\"/>",
  "bike": "<circle cx=\"18.5\" cy=\"17.5\" r=\"3.5\"/><circle cx=\"5.5\" cy=\"17.5\" r=\"3.5\"/><circle cx=\"15\" cy=\"5\" r=\"1\"/><path d=\"M12 17.5V14l-3-3 4-3 2 3h2\"/>",
  "sport-shoe": "<path d=\"m15 10.42 4.8-5.07M19 18h3M9.5 22 21.414 9.415A2 2 0 0 0 21.2 6.4l-5.61-4.208A1 1 0 0 0 14 3v2a2 2 0 0 1-1.394 1.906L8.677 8.053A1 1 0 0 0 8 9c-.155 6.393-2.082 9-4 9a2 2 0 0 0 0 4h14\"/>",
  "dumbbell": "<path d=\"M17.596 12.768a2 2 0 1 0 2.829-2.829l-1.768-1.767a2 2 0 0 0 2.828-2.829l-2.828-2.828a2 2 0 0 0-2.829 2.828l-1.767-1.768a2 2 0 1 0-2.829 2.829zM2.5 21.5l1.4-1.4M20.1 3.9l1.4-1.4M5.343 21.485a2 2 0 1 0 2.829-2.828l1.767 1.768a2 2 0 1 0 2.829-2.829l-6.364-6.364a2 2 0 1 0-2.829 2.829l1.768 1.767a2 2 0 0 0-2.828 2.829zM9.6 14.4l4.8-4.8\"/>",
  "person-standing": "<circle cx=\"12\" cy=\"5\" r=\"1\"/><path d=\"m9 20 3-6 3 6M6 8l6 2 6-2M12 10v4\"/>",
  "repeat": "<path d=\"m17 2 4 4-4 4\"/><path d=\"M3 11v-1a4 4 0 0 1 4-4h14M7 22l-4-4 4-4\"/><path d=\"M21 13v1a4 4 0 0 1-4 4H3\"/>",
  "footprints": "<path d=\"M4 16v-2.38C4 11.5 2.97 10.5 3 8c.03-2.72 1.49-6 4.5-6C9.37 2 10 3.8 10 5.5c0 3.11-2 5.66-2 8.68V16a2 2 0 1 1-4 0M20 20v-2.38c0-2.12 1.03-3.12 1-5.62-.03-2.72-1.49-6-4.5-6C14.63 6 14 7.8 14 9.5c0 3.11 2 5.66 2 8.68V20a2 2 0 1 0 4 0M16 17h4M4 13h4\"/>",
  "activity": "<path d=\"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2\"/>",
  "circle-help": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3M12 17h.01\"/>",
  "clock": "<circle cx=\"12\" cy=\"12\" r=\"10\"/><path d=\"M12 6v6l4 2\"/>",
  "split": "<path d=\"M16 3h5v5M8 3H3v5M12 22v-8.3a4 4 0 0 0-1.172-2.872L3 3M15 9l6-6\"/>",
  "bell": "<path d=\"M10.268 21a2 2 0 0 0 3.464 0M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326\"/>",
  "search": "<circle cx=\"11\" cy=\"11\" r=\"8\"/><path d=\"m21 21-4.34-4.34\"/>",
  "concierge-bell": "<path d=\"M3 20a1 1 0 0 1-1-1v-1a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v1a1 1 0 0 1-1 1zM20 16a8 8 0 1 0-16 0M12 4v4M10 4h4\"/>",
  "server": "<rect width=\"20\" height=\"8\" x=\"2\" y=\"2\" rx=\"2\" ry=\"2\"/><rect width=\"20\" height=\"8\" x=\"2\" y=\"14\" rx=\"2\" ry=\"2\"/><path d=\"M6 6h.01M6 18h.01\"/>",
  "bot": "<path d=\"M12 8V4H8\"/><rect width=\"16\" height=\"12\" x=\"4\" y=\"8\" rx=\"2\"/><path d=\"M2 14h2M20 14h2M15 13v2M9 13v2\"/>",
  "palette": "<path d=\"M12 22a1 1 0 0 1 0-20 10 9 0 0 1 10 9 5 5 0 0 1-5 5h-2.25a1.75 1.75 0 0 0-1.4 2.8l.3.4a1.75 1.75 0 0 1-1.4 2.8z\"/><circle cx=\"13.5\" cy=\"6.5\" r=\".5\" fill=\"currentColor\"/><circle cx=\"17.5\" cy=\"10.5\" r=\".5\" fill=\"currentColor\"/><circle cx=\"6.5\" cy=\"12.5\" r=\".5\" fill=\"currentColor\"/><circle cx=\"8.5\" cy=\"7.5\" r=\".5\" fill=\"currentColor\"/>",
  "shield": "<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\"/>",
  "book-open": "<path d=\"M12 7v14M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z\"/>",
  "user-round": "<circle cx=\"12\" cy=\"8\" r=\"5\"/><path d=\"M20 21a8 8 0 0 0-16 0\"/>",
  "house": "<path d=\"M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z\"/>",
  "armchair": "<path d=\"M19 9V6a2 2 0 0 0-2-2H7a2 2 0 0 0-2 2v3M3 16a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5a2 2 0 0 0-4 0v1.5a.5.5 0 0 1-.5.5h-9a.5.5 0 0 1-.5-.5V11a2 2 0 0 0-4 0zM5 18v2M19 18v2\"/>",
  "layout-grid": "<rect width=\"7\" height=\"7\" x=\"3\" y=\"3\" rx=\"1\"/><rect width=\"7\" height=\"7\" x=\"14\" y=\"3\" rx=\"1\"/><rect width=\"7\" height=\"7\" x=\"14\" y=\"14\" rx=\"1\"/><rect width=\"7\" height=\"7\" x=\"3\" y=\"14\" rx=\"1\"/>",
  "ellipsis": "<circle cx=\"12\" cy=\"12\" r=\"1\"/><circle cx=\"19\" cy=\"12\" r=\"1\"/><circle cx=\"5\" cy=\"12\" r=\"1\"/>",
  "key-round": "<path d=\"M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z\"/><circle cx=\"16.5\" cy=\"7.5\" r=\".5\" fill=\"currentColor\"/>",
  "scroll-text": "<path d=\"M15 12h-5M15 8h-5M19 17V5a2 2 0 0 0-2-2H4\"/><path d=\"M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3\"/>",
  "settings": "<path d=\"M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915\"/><circle cx=\"12\" cy=\"12\" r=\"3\"/>",
  "rotate-cw": "<path d=\"M21 12a9 9 0 1 1-9-9c2.52 0 4.93 1 6.74 2.74L21 8\"/><path d=\"M21 3v5h-5\"/>",
  "chevrons-down-up": "<path d=\"m7 20 5-5 5 5M7 4l5 5 5-5\"/>",
  "chevrons-up-down": "<path d=\"m7 15 5 5 5-5M7 9l5-5 5 5\"/>",
};

/** Message types: class suffix → Lucide icon and i18n key. */
export const MESSAGE_TYPES = {
  info: { icon: "info", label: "msg.info" },
  advice: { icon: "lightbulb", label: "msg.advice" },
  success: { icon: "circle-check", label: "msg.success" },
  warning: { icon: "triangle-alert", label: "msg.warning" },
  danger: { icon: "octagon-alert", label: "msg.danger" },
  planned: { icon: "calendar-clock", label: "msg.planned" },
  recovery: { icon: "battery-charging", label: "msg.recovery" },
  race: { icon: "flag", label: "msg.race" },
};

/** Sport identities: class suffix → Lucide icon and i18n key. */
export const SPORTS = {
  swim: { icon: "waves", label: "sport.swim" },
  bike: { icon: "bike", label: "sport.bike" },
  run: { icon: "sport-shoe", label: "sport.run" },
  strength: { icon: "dumbbell", label: "sport.strength" },
  mobility: { icon: "person-standing", label: "sport.mobility" },
  brick: { icon: "repeat", label: "sport.brick" },
  walk: { icon: "footprints", label: "sport.walk" },
  other: { icon: "activity", label: "sport.other" },
};

const SPORT_ALIASES = {
  swim: ["swim", "swimming", "poolswim", "lapswimming", "openwaterswim", "openwaterswimming"],
  bike: ["bike", "ride", "cycling", "virtualride", "virtualcycling", "indoorcycling", "roadbiking", "roadcycling",
    "mountainbiking", "mountainbikeride", "gravelride", "gravelcycling", "ebikeride", "ebikemountainbikeride"],
  run: ["run", "running", "trailrun", "trailrunning", "virtualrun", "treadmillrunning", "indoorrunning", "trackrunning"],
  strength: ["strength", "strengthtraining", "weighttraining", "crossfit"],
  mobility: ["mobility", "pilates", "yoga", "stretching", "flexibility", "breathwork"],
  brick: ["brick", "multisport", "triathlon", "duathlon", "transition"],
  walk: ["walk", "walking", "hike", "hiking"],
};
const SPORT_BY_ALIAS = new Map(Object.entries(SPORT_ALIASES).flatMap(([sport, names]) => names.map((n) => [n, sport])));

/** Garmin, Strava or intervals.icu sport type ("TrailRun", "virtual_ride") → a SPORTS key. */
export function sportOf(type) {
  const key = String(type ?? "").toLowerCase().replace(/[^a-z]/g, "");
  return SPORT_BY_ALIAS.get(key) ?? "other";
}

/** Inline SVG markup for a Lucide icon. Decorative by design: always aria-hidden. */
export function iconSvg(name, { size = 20, className = "ds-i" } = {}) {
  const body = ICONS[name];
  if (!body) throw new Error(`unknown icon: ${name}`);
  return `<svg class="${className}" xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${body}</svg>`;
}

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);

/** Status chip: icon + label. `t` is the catalog lookup (createI18n().t); `text` overrides the label. */
export function statusChipHtml(type, t, text) {
  const def = MESSAGE_TYPES[type];
  if (!def) throw new Error(`unknown message type: ${type}`);
  return `<span class="ds-status ds-status--${type}">${iconSvg(def.icon, { size: 16 })}${esc(text ?? t(def.label))}</span>`;
}

/** Sport chip: icon + sport name. Accepts a SPORTS key or a source type ("TrailRun"). */
export function sportChipHtml(type, t, text) {
  const sport = SPORTS[type] ? type : sportOf(type);
  const def = SPORTS[sport];
  return `<span class="ds-sport ds-sport--${sport}">${iconSvg(def.icon, { size: 16 })}${esc(text ?? t(def.label))}</span>`;
}

/** Health states (LED status vocabulary): class suffix → Lucide icon and i18n key.
    Never colour alone: each state has its own icon and word. Unknown is neutral and always
    carries a reason; Stale always says since when; disagreeing sources name what differs. */
export const STATES = {
  healthy: { icon: "circle-check", label: "state.healthy" },
  degraded: { icon: "triangle-alert", label: "state.degraded" },
  failed: { icon: "octagon-alert", label: "state.failed" },
  unknown: { icon: "circle-help", label: "state.unknown", needs: "reason" },
  stale: { icon: "clock", label: "state.stale", needs: "since" },
  disagree: { icon: "split", label: "state.disagree", needs: "reason" },
};

/** State chip, plus the note the state requires: `{ reason }` for unknown and disagree,
    `{ since }` (a formatted time such as "09:12") for stale. Throws when the note is missing,
    so an Unknown without a reason or a Stale without an age cannot be rendered. */
export function stateChipHtml(state, t, { reason, since, text } = {}) {
  if (!Object.hasOwn(STATES, state)) throw new Error(`unknown state: ${state}`);
  const def = STATES[state];
  const chip = `<span class="ds-status ds-status--${state}">${iconSvg(def.icon, { size: 16 })}${esc(text ?? t(def.label))}</span>`;
  if (def.needs === "reason") {
    if (!String(reason ?? "").trim()) throw new Error(`state ${state} needs a reason`);
    return `${chip} <span class="ds-status-note">${esc(reason)}</span>`;
  }
  if (def.needs === "since") {
    if (!String(since ?? "").trim()) throw new Error(`state ${state} needs a time`);
    return `${chip} <span class="ds-status-note">${esc(t("state.stale.since", { time: since }))}</span>`;
  }
  return chip;
}
