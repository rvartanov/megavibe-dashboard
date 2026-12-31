// Until when something lasts: the choice in a form, and the words with it (ADR 0028 part F).
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const CHOICES = [["never", {}], ["hour", { hours: 1 }], ["day", { days: 1 }], ["month", { days: 30 }], ["quarter", { days: 90 }]];

// `start`: what is chosen beforehand; "" asks for a choice. `never`: whether it can also have no end.
export const endField = (ctx, { label = "ends.how_long", name = "end", start = "never", never = true, hint = "" } = {}) => `<label class="ds-field"><span class="ds-label">${esc(ctx.t(label))}</span>
  <select class="ds-select" name="${name}" data-end${start ? "" : " required"}>${start ? "" : `<option value="">${esc(ctx.t("ends.choose"))}</option>`}${[...CHOICES.map(([c]) => c), "date"].map((c) => `<option value="${c}"${c === start ? " selected" : ""}${c === "never" && !never ? " disabled hidden" : ""}>${esc(ctx.t(`ends.${c}`))}</option>`).join("")}</select>${hint ? `<span class="ds-hint">${esc(hint)}</span>` : ""}</label>
  <label class="ds-field" hidden><span class="ds-label">${esc(ctx.t("ends.last_day"))}</span><input class="ds-input" type="date" name="${name}_date"></label>`;

// The day is asked only for "until a day".
export function bindDates(root) {
  for (const el of root.querySelectorAll("select[data-end]")) {
    el.addEventListener("change", () => {
      const day = el.closest("label").nextElementSibling;
      day.hidden = el.value !== "date";
      day.querySelector("input").required = !day.hidden;
    });
  }
}

// What `endField` says, for the server: through the end of the chosen day here.
export function endOf(data, name = "end") {
  if (data.get(name) !== "date") return Object.fromEntries(CHOICES)[data.get(name)] || {};
  return { ends_at: new Date(`${data.get(`${name}_date`)}T23:59:59`).toISOString() };
}

// For a new key, address or sign-in: there no end is said, because saying nothing is the usual time.
export const wayEndOf = (data) => (data.get("end") === "never" ? { no_end: true } : endOf(data));

export const untilText = (ctx, what) => (what.ends_at
  ? ctx.t(what.ended ? "ends.expired" : "ends.until", { date: formatDateTime(what.ends_at) }) : "");

// The form to change the end of one thing; `where`: "grants/ID", "estate/assignments/ID",
// "tokens/ID" or "oauth/connections/ID". For what has an end already, "no end" is never the default.
export const changeEnd = (ctx, where, name, ended, field = {}) => `<details class="mvd-mon-more"><summary aria-label="${esc(ctx.t(ended ? "ends.extend_named" : "ends.change_named", { name }))}">${esc(ctx.t(ended ? "ends.extend" : "ends.change"))}</summary>
  <form class="mvd-route-form" data-end-of="${esc(where)}">${endField(ctx, { ...field, start: "" })}
  <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("ends.save"))}</button></div></form></details>`;
