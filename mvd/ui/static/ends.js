// Until when something lasts: the choice in a form, and the words with it (ADR 0028 part F).
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const CHOICES = [["never", {}], ["hour", { hours: 1 }], ["day", { days: 1 }], ["month", { days: 30 }], ["quarter", { days: 90 }]];

// With `ask` nothing is chosen yet: for what has an end already, "no end" is never the default.
export const endField = (ctx, label = "ends.how_long", ask = false) => `<label class="ds-field"><span class="ds-label">${esc(ctx.t(label))}</span>
  <select class="ds-select" name="end"${ask ? " required" : ""}>${ask ? `<option value="">${esc(ctx.t("ends.choose"))}</option>` : ""}${[...CHOICES.map(([name]) => name), "date"].map((c) => `<option value="${c}">${esc(ctx.t(`ends.${c}`))}</option>`).join("")}</select></label>
  <label class="ds-field" data-end-date hidden><span class="ds-label">${esc(ctx.t("ends.last_day"))}</span><input class="ds-input" type="date" name="end_date"></label>`;

// What `endField` says, for the server: through the end of the chosen day here.
export function endOf(data) {
  if (data.get("end") !== "date") return Object.fromEntries(CHOICES)[data.get("end")] || {};
  return { ends_at: new Date(`${data.get("end_date")}T23:59:59`).toISOString() };
}

export const untilText = (ctx, what) => (what.ends_at
  ? ctx.t(what.ended ? "ends.expired" : "ends.until", { date: formatDateTime(what.ends_at) }) : "");

// The form to change the end of one thing; `where` is "grants/ID" or "estate/assignments/ID".
export const changeEnd = (ctx, where, name, ended) => `<details class="mvd-mon-more"><summary aria-label="${esc(ctx.t(ended ? "ends.extend_named" : "ends.change_named", { name }))}">${esc(ctx.t(ended ? "ends.extend" : "ends.change"))}</summary>
  <form class="mvd-route-form" data-end-of="${esc(where)}">${endField(ctx, "ends.how_long", true)}
  <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("ends.save"))}</button></div></form></details>`;
