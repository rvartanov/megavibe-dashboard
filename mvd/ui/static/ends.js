// Until when something lasts: the choice in a form, and the words with it (ADR 0028 part F).
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const CHOICES = [["never", {}], ["hour", { hours: 1 }], ["day", { days: 1 }], ["month", { days: 30 }], ["quarter", { days: 90 }]];

// `start`: what is chosen beforehand; "" asks for a choice. `never`: whether it can also have no end.
export const endField = (ctx, { label = "ends.how_long", name = "end", start = "never", never = true, hint = "", unused = 0 } = {}) => `<label class="ds-field"><span class="ds-label">${esc(ctx.t(label))}</span>
  <select class="ds-select" name="${name}" data-end${start ? "" : " required"}>${start ? "" : `<option value="">${esc(ctx.t("ends.choose"))}</option>`}${[...CHOICES.map(([c]) => c), "date"].map((c) => `<option value="${c}"${c === start ? " selected" : ""}${c === "never" && !never ? " disabled hidden" : ""}>${esc(ctx.t(`ends.${c}`))}</option>`).join("")}</select>${hint ? `<span class="ds-hint">${esc(hint)}</span>` : ""}</label>
  <label class="ds-field" hidden><span class="ds-label">${esc(ctx.t("ends.last_day"))}</span><input class="ds-input" type="date" name="${name}_date"></label>
  <label class="ds-field"><span class="ds-label">${esc(ctx.t("ends.unused"))}</span>
  <select class="ds-select" name="${name}_unused"><option value="">${esc(ctx.t("ends.unused.no"))}</option>${[...new Set([7, 30, 90, ...(unused ? [unused] : [])])].sort((a, b) => a - b).map((d) => `<option value="${d}"${d === unused ? " selected" : ""}>${esc(ctx.t("ends.unused.days", { days: d }))}</option>`).join("")}</select>
  <span class="ds-hint">${esc(ctx.t("ends.unused_hint"))}</span></label>`;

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

// When a key was last used, or since when it was not: what came before MVD kept it, nobody knows.
export const keyUsed = (ctx, k) => (k.last_used_at
  ? ctx.t("ends.key_used", { when: formatDateTime(k.last_used_at) }) : ctx.t("ends.key_not_used", { when: formatDateTime(k.uses_since) }));

// What `endField` says, for the server: through the end of the chosen day here.
export function endOf(data, name = "end") {
  const days = Number(data.get(`${name}_unused`));
  const unused = days ? { unused_days: days } : {};
  if (data.get(name) === "") return { ends_at: "" }; // nothing chosen: refused, never "no end"
  if (data.get(name) !== "date") return { ...Object.fromEntries(CHOICES)[data.get(name)], ...unused };
  return { ends_at: new Date(`${data.get(`${name}_date`)}T23:59:59`).toISOString(), ...unused };
}

// For a new key, address or sign-in: there no end is said, because saying nothing is the usual time.
export const wayEndOf = (data) => ({ ...endOf(data), ...(data.get("end") === "never" ? { no_end: true } : {}) });

export function untilText(ctx, what) {
  const { t } = ctx;
  if (!what.ends_at) return "";
  const date = formatDateTime(what.ends_at);
  if (what.ended) return t("ends.expired", { date });
  if (!what.unused_days) return t("ends.until", { date });
  const last = what.last_end ? `${t("ends.until", { date: formatDateTime(what.last_end) })} · ` : "";
  return last + t("ends.if_unused", { days: what.unused_days, date });
}

// The form to change the end of one thing; `where`: "grants/ID", "estate/assignments/ID",
// "tokens/ID" or "oauth/connections/ID". For what has an end already, "no end" is never the default.
export const changeEnd = (ctx, where, name, ended, field = {}) => `<details class="mvd-mon-more"><summary aria-label="${esc(ctx.t(ended ? "ends.extend_named" : "ends.change_named", { name }))}">${esc(ctx.t(ended ? "ends.extend" : "ends.change"))}</summary>
  <form class="mvd-route-form" data-end-of="${esc(where)}">${endField(ctx, { ...field, start: "" })}
  <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("ends.save"))}</button></div></form></details>`;
