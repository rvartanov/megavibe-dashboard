// "Watch this" next to a site or certificate: a link to the form for a new check, filled in.
// Only for who may change what is watched. Every text goes through ctx.t, every interpolation
// through esc().
import { esc } from "/static/ds/js/nav.js";

export const WATCH = "monitoring.registry.manage";

// What an agent reports is not checked: only a plain name becomes a link.
export function watchLink(ctx, type, setting, value, host) {
  if (typeof host !== "string" || !host || host.includes("*")) return "";
  return `<a href="#/monitoring/new?${esc(new URLSearchParams({ type, [setting]: value }).toString())}" aria-label="${esc(ctx.t("system.machine.watch_named", { name: host }))}">${esc(ctx.t("system.machine.watch"))}</a>`;
}
