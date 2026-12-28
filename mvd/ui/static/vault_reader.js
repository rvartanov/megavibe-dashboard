// What one agent or program does with the vault (#344), on its page under Who: what it read in the
// last 30 days, and what it can read and did not. Plain ES module; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { optional } from "/static/access.js";
import { API, hourText, itemLink } from "/static/vault_step.js";

function row(ctx, one) {
  const { t } = ctx;
  const facts = [one.last ? t("vault.reader.last", { when: hourText(ctx, one.last) }) : "", one.may ? "" : t("vault.reader.ended")].filter(Boolean).join(" · ");
  return `<li class="mvd-route"><span class="mvd-route__body"><a href="${esc(itemLink(one.folder, one.name))}"><span class="ds-muted">${esc(one.folder)} /</span> <strong>${esc(one.name)}</strong></a>${facts ? `<span class="ds-muted">${esc(facts)}</span>` : ""}</span></li>`;
}

/** Empty for who may not see it, without a vault, and for an agent that has nothing to do with it. */
export async function readerPart(ctx, id) {
  const { t } = ctx;
  const found = await optional(ctx.json(`${API}/readers/${encodeURIComponent(id)}`), null);
  if (!found || !(found.items.length || found.hidden)) return "";
  const { days, hidden } = found;
  const read = found.items.filter((one) => one.last).sort((a, b) => b.last.localeCompare(a.last));
  const rest = found.items.filter((one) => !one.last);
  const list = (some) => `<ul class="mvd-role__list">${some.map((one) => row(ctx, one)).join("")}</ul>`;
  const fold = (key, some) => (some.length ? `<details class="mvd-mon-more" data-${key}><summary>${esc(t(`vault.reader.${key}`, { count: some.length, days }))}</summary>${list(some)}</details>` : "");
  return `<section class="mvd-mon-section" data-reader><h2>${esc(t("vault.title"))}</h2>
    ${read.length || hidden ? "" : `<p>${esc(t("vault.reader.none", { days }))}</p>`}${fold("read", read)}${fold("unread", rest)}
    ${hidden ? `<p class="ds-muted">${esc(t("vault.reader.hidden", { count: hidden }))}</p>` : ""}</section>`;
}
