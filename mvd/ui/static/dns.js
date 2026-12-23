// DNS on the Domains page (ADR 0006 step 4): every record of the zones at the DNS
// provider, read only, each marked as reachable from the internet or private (tailnet, home)
// and whether MVD manages it. A change is a question to the Concierge, filled in for you.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { startMessage } from "/static/concierge.js";

// One shape per reach, so it never rests on colour alone. A public record is normal, so no
// warning tone: the shape and its name carry the difference.
const REACH_ICON = { public: "flag", private: "house" };
export const DNS_ICONS = [...new Set(Object.values(REACH_ICON))];

const quietIcon = (ctx, svg, name, cls) =>
  `<span class="mvd-state ${esc(cls)}" role="img" aria-label="${esc(name)}" title="${esc(name)}">${svg || ""}</span>`;

function errorText(ctx, error) {
  const code = error?.detail?.code;
  const key = `system.error.${code}`;
  if (code && ctx.t(key) !== key) return ctx.t(key);
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

const recordKey = (r) => [r.name, r.type, r.content].join(" ");

function recordRow(ctx, zone, record, managed) {
  const reach = record.reach === "private" ? "private" : "public";
  const reachName = ctx.t(`system.dns.reach.${reach}`);
  const host = record.name === "@" ? zone : `${record.name}.${zone}`;
  const ttl = record.ttl ? ` · ${esc(ctx.t("system.dns.ttl", { seconds: record.ttl }))}` : "";
  return `<li class="mvd-dns__record">${quietIcon(ctx, ctx.icons.get(REACH_ICON[reach]), reachName, `mvd-dns__reach mvd-dns__reach--${reach}`)}
    <span class="mvd-route__body"><strong>${esc(host)}</strong>
    <span><span class="mvd-dns__type">${esc(record.type)}</span> ${esc(record.content)}</span>
    <span class="ds-muted">${esc(reachName)}${ttl}${managed.has(recordKey(record)) ? ` · ${esc(ctx.t("system.machine.managed"))}` : ""}</span></span></li>`;
}

function zoneBlock(ctx, zone, managed, canAsk) {
  const own = new Set((managed[zone.name] || []).map(recordKey));
  const records = zone.records || [];
  const privateCount = records.filter((r) => r.reach === "private").length;
  const summary = ctx.t(records.length === 1 ? "system.dns.zone_summary.one" : "system.dns.zone_summary", { zone: zone.name, count: records.length, private: privateCount });
  const body = records.length
    ? `<ul class="mvd-machine__list mvd-dns__records">${records.map((r) => recordRow(ctx, zone.name, r, own)).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("system.dns.no_records"))}</p>`;
  return `<li class="ds-card"><details class="mvd-machine__details"><summary>${esc(summary)}</summary>${body}</details>
    ${canAsk ? `<p class="mvd-form-actions"><button class="ds-btn" type="button" data-ask="${esc(zone.name)}" aria-label="${esc(ctx.t("system.dns.ask_named", { zone: zone.name }))}">${esc(ctx.t("system.dns.ask"))}</button></p>` : ""}</li>`;
}

function dnsHtml(ctx, answer, managed, canAsk) {
  const t = ctx.t;
  if (!answer.configured) return `<p>${esc(t("system.dns.not_configured"))} <a href="#/settings">${esc(t("settings.set_up_link"))}</a></p>`;
  const zones = answer.zones || [];
  const leftOut = answer.zones_left_out
    ? `<div class="ds-callout ds-callout--warning" role="status"><div class="ds-callout__body"><p>${esc(t("system.dns.left_out", { count: answer.zones_left_out }))}</p></div></div>`
    : "";
  const list = zones.length
    ? `<ul class="mvd-routes" aria-label="${esc(t("system.dns.title"))}">${zones.map((z) => zoneBlock(ctx, z, managed, canAsk)).join("")}</ul>`
    : `<p>${esc(t("system.dns.no_zones"))}</p>`;
  const when = answer.read_at ? `<span class="ds-muted">${esc(t("system.dns.read_at", { when: formatDateTime(answer.read_at) }))}</span>` : "";
  return `${leftOut}${list}<p class="mvd-form-actions">${when}
    <button class="ds-btn" type="button" data-dns-refresh>${esc(t("system.dns.refresh"))}</button></p>`;
}

/** Fill ``box`` with the DNS overview (``has(action)``: what the person may do); ``fresh`` asks the provider again instead of the
 * answer MVD keeps for a minute. */
export async function renderDns(ctx, box, has, fresh = false) {
  await Promise.all(DNS_ICONS.map(ctx.loadIcon));
  const head = `<p>${esc(ctx.t("system.dns.intro"))}</p>`;
  let body;
  try {
    const [answer, managed] = await Promise.all([ctx.json(`/api/system/dns${fresh ? "?fresh=true" : ""}`), ctx.json("/api/system/dns/managed")]);
    body = dnsHtml(ctx, answer, managed.zones, has("concierge.chat.ask"));
  } catch (error) {
    if (error.signin) return ctx.signin();
    body = `<p role="status">${esc(errorText(ctx, error))}</p>
      <p class="mvd-form-actions"><button class="ds-btn" type="button" data-dns-refresh>${esc(ctx.t("system.dns.refresh"))}</button></p>`;
  }
  box.innerHTML = `${head}<div aria-live="polite">${body}</div>`;
  box.querySelector("[data-dns-refresh]")?.addEventListener("click", (event) => {
    event.currentTarget.disabled = true;
    renderDns(ctx, box, has, true);
  });
  for (const button of box.querySelectorAll("[data-ask]")) {
    button.addEventListener("click", () => startMessage(ctx.t("system.dns.ask_text", { zone: button.dataset.ask })));
  }
  return null;
}
