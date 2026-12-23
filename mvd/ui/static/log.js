// Log (plan step 11, design 2.11): what happened, by whom, as which role, and proof that the
// audit chain is intact. Tabs Audit (default) · Reports · Approvals.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through
// esc(); actors, actions and targets are data, shown as text only.
import { esc } from "/static/ds/js/nav.js";
import { actorName, agentShown, roleShown } from "/static/actor.js";
import { aboutWords } from "/static/log_about.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const PAGE = 100;
export const LOG_ICONS = ["circle-check", "octagon-alert", "triangle-alert", "circle-help", "clock"];
const OUTCOME_ICON = { ok: "circle-check", denied: "octagon-alert", failed: "triangle-alert", throttled: "clock" };
const OUTCOME_TONE = { ok: "healthy", denied: "failed", failed: "failed", throttled: "degraded" };
const APPROVAL_ICON = { approved: "circle-check", used: "circle-check", rejected: "octagon-alert", expired: "clock" };

function params() {
  return new URLSearchParams(location.hash.split("?")[1] || "");
}

// A translated label when the catalogue has one, else the raw text.
function label(t, key, raw) {
  const text = t(key);
  return text === key ? raw : text;
}

// The names of the ids in a target, as people read them.
const shownNames = (names) =>
  Object.fromEntries(Object.entries(names || {}).map(([id, name]) => [id, id.startsWith("r_") ? roleShown(name) : id.startsWith("p_") ? agentShown(name) : name]));

const quietIcon = (ctx, name, text, tone) =>
  `<span class="mvd-state${tone ? ` mvd-state--${tone}` : ""}" role="img" aria-label="${esc(text)}" title="${esc(text)}">${ctx.icons.get(name) || ctx.icons.get("circle-help") || ""}</span>`;

function tabs(t, current) {
  const tab = (view, key) =>
    `<a href="#/log${view ? `?view=${view}` : ""}"${current === view ? ' aria-current="page"' : ""}>${esc(t(key))}</a>`;
  return `<nav class="ds-tabs" aria-label="${esc(t("domain.log"))}">${tab("", "log.audit")}${tab("reports", "log.reports")}${tab("approvals", "log.approvals")}</nav>`;
}

// "dd-mm-yyyy" → the start of that day and of the next, in the browser's time zone, as UTC.
export function dayBounds(text) {
  const m = /^(\d{2})-(\d{2})-(\d{4})$/.exec(String(text || "").trim());
  if (!m) return null;
  const start = new Date(Number(m[3]), Number(m[2]) - 1, Number(m[1]));
  if (start.getDate() !== Number(m[1]) || start.getMonth() !== Number(m[2]) - 1) return null;
  const end = new Date(start);
  end.setDate(end.getDate() + 1);
  return { from: start.toISOString(), to: end.toISOString() };
}

// The exact text of the record, which the filters take, behind a tap.
function exact(ctx, e) {
  const { t } = ctx;
  return `<details class="mvd-log__exact"><summary class="ds-muted">${esc(t("log.details"))}</summary><dl class="ds-muted">
    <dt>${esc(t("log.details.actor"))}</dt><dd>${esc(e.actor)}</dd>
    <dt>${esc(t("log.details.action"))}</dt><dd>${esc(e.action)}</dd>
    <dt>${esc(t("log.details.target"))}</dt><dd>${esc(e.target)}</dd></dl></details>`;
}

function auditRow(ctx, e) {
  const { t } = ctx;
  const outcome = label(t, `log.outcome.${e.outcome}`, e.outcome);
  return `<tr><td>${quietIcon(ctx, OUTCOME_ICON[e.outcome] || "circle-help", outcome, OUTCOME_TONE[e.outcome])}</td>
    <td class="mvd-nowrap">${esc(formatDateTime(e.time))}</td>
    <td>${esc(actorName(ctx, e.actor))}</td>
    <td>${esc(label(t, `action.${e.action}`, e.action))}</td>
    <td class="mvd-break">${esc(aboutWords(t, e.target, shownNames(e.names)))}${exact(ctx, e)}</td></tr>`;
}

function chainLine(ctx, result) {
  const { t } = ctx;
  if (!result || result.ok === undefined) return esc(t("log.chain.unknown"));
  if (result.ok) return esc(t("log.chain.ok", { count: String(result.count), when: formatDateTime(result.checked_at) }));
  const first = result.problems[0];
  return esc(t("log.chain.broken", { seq: String(first?.seq ?? "?"), when: formatDateTime(result.checked_at) }));
}

async function showAudit(ctx) {
  const { main, t, json } = ctx;
  const q = params();
  const filters = { actor: q.get("actor") || "", action: q.get("action") || "", day: q.get("day") || "" };
  const bounds = filters.day ? dayBounds(filters.day) : null;
  const query = new URLSearchParams({ limit: String(PAGE) });
  if (filters.actor) query.set("actor", filters.actor);
  if (filters.action) query.set("action", filters.action);
  if (bounds) { query.set("from", bounds.from); query.set("to", bounds.to); }
  const [entries, last] = await Promise.all([json(`/api/core/audit?${query}`), json("/api/core/audit/verify")]);
  const filtered = filters.actor || filters.action || filters.day;
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1>${tabs(t, "")}
    <p class="mvd-chain"><span id="log-chain" role="status">${chainLine(ctx, last)}</span>
    <button class="ds-btn" type="button" id="log-verify">${esc(t("log.chain.verify"))}</button></p>
    <details class="mvd-log-filters"${filtered ? " open" : ""}><summary>${esc(t("log.filter"))}</summary>
    <form id="log-filter">
      <label class="ds-field"><span class="ds-label">${esc(t("log.filter.actor"))}</span>
      <input class="ds-input" name="actor" maxlength="200" autocomplete="off" value="${esc(filters.actor)}"></label>
      <label class="ds-field"><span class="ds-label">${esc(t("log.filter.action"))}</span>
      <input class="ds-input" name="action" maxlength="200" autocomplete="off" spellcheck="false" value="${esc(filters.action)}"
        aria-describedby="log-action-hint"><span class="ds-hint" id="log-action-hint">${esc(t("log.filter.action_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("log.filter.day"))}</span>
      <input class="ds-input" name="day" inputmode="numeric" placeholder="${esc(t("log.filter.day_placeholder"))}" maxlength="10" autocomplete="off" value="${esc(filters.day)}"
        aria-describedby="log-day-hint"><span class="ds-hint" id="log-day-hint">${esc(t("log.filter.day_hint"))}</span></label>
      <p id="log-filter-status" role="status">${filters.day && !bounds ? esc(t("log.filter.day_invalid")) : ""}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("log.filter.apply"))}</button>
      ${filtered ? `<a class="ds-btn" href="#/log">${esc(t("log.filter.clear"))}</a>` : ""}</div>
    </form></details>
    ${entries.length ? `<div class="ds-table-wrap" tabindex="0" role="group" aria-label="${esc(t("log.audit"))}"><table class="ds-table mvd-log"><caption class="ds-visually-hidden">${esc(t("log.audit"))}</caption><thead><tr>
      <th scope="col"><span class="ds-visually-hidden">${esc(t("log.col.outcome"))}</span></th>
      <th scope="col">${esc(t("log.col.time"))}</th><th scope="col">${esc(t("log.col.actor"))}</th>
      <th scope="col">${esc(t("log.col.action"))}</th><th scope="col">${esc(t("log.col.target"))}</th></tr></thead>
      <tbody id="log-rows">${entries.map((e) => auditRow(ctx, e)).join("")}</tbody></table></div>
      <p id="log-more-status" role="status"></p>
      ${entries.length === PAGE ? `<button class="ds-btn" type="button" id="log-more">${esc(t("log.more"))}</button>` : ""}`
      : `<p>${esc(t(filtered ? "log.none_filtered" : "log.none"))}</p>`}`;

  document.getElementById("log-verify").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const line = document.getElementById("log-chain");
    button.disabled = true;
    line.textContent = t("log.chain.checking");
    try {
      line.innerHTML = chainLine(ctx, await json("/api/core/audit/verify", { method: "POST" }));
    } catch (error) {
      if (error.signin) throw error;
      line.textContent = t("log.chain.failed");
    } finally {
      button.disabled = false;
    }
  });

  document.getElementById("log-filter").addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const next = new URLSearchParams();
    for (const name of ["actor", "action", "day"]) {
      const value = form.elements[name].value.trim();
      if (value) next.set(name, value);
    }
    if (next.get("day") && !dayBounds(next.get("day"))) {
      document.getElementById("log-filter-status").textContent = t("log.filter.day_invalid");
      form.elements.day.focus();
      return;
    }
    location.hash = `#/log${next.size ? `?${next}` : ""}`;
  });

  let oldest = entries.length ? entries[entries.length - 1].seq : null;
  const more = document.getElementById("log-more");
  more?.addEventListener("click", async () => {
    more.disabled = true;
    query.set("before", String(oldest));
    try {
      const older = await json(`/api/core/audit?${query}`);
      document.getElementById("log-rows").insertAdjacentHTML("beforeend", older.map((e) => auditRow(ctx, e)).join(""));
      document.getElementById("log-more-status").textContent = t("log.more_loaded", { count: String(older.length) });
      if (older.length) oldest = older[older.length - 1].seq;
      if (older.length < PAGE) more.remove();
      else more.disabled = false;
    } catch (error) {
      if (error.signin) throw error;
      more.disabled = false;
      document.getElementById("log-more-status").textContent = t("error.load");
    }
  });
}

async function showReports(ctx) {
  const { main, t, json } = ctx;
  const rows = await json("/api/core/reports?limit=200");
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1>${tabs(t, "reports")}<p>${esc(t("log.reports.intro"))}</p>
    ${rows.length ? `<div class="ds-table-wrap" tabindex="0" role="group" aria-label="${esc(t("log.reports"))}"><table class="ds-table mvd-log"><caption class="ds-visually-hidden">${esc(t("log.reports"))}</caption><thead><tr>
      <th scope="col">${esc(t("log.col.time"))}</th><th scope="col">${esc(t("log.col.actor"))}</th>
      <th scope="col">${esc(t("log.col.action"))}</th><th scope="col">${esc(t("log.col.target"))}</th></tr></thead><tbody>
      ${rows.map((r) => `<tr><td class="mvd-nowrap">${esc(formatDateTime(r.at))}</td><td>${esc(actorName(ctx, r.actor))}</td>
        <td>${esc(label(t, `action.${r.action}`, r.action))}</td><td class="mvd-break">${esc(aboutWords(t, r.target, shownNames(r.names)))}${exact(ctx, r)}</td></tr>`).join("")}
      </tbody></table></div>` : `<p>${esc(t("log.reports.none"))}</p>`}`;
}

async function showApprovalHistory(ctx) {
  const { main, t, json } = ctx;
  const rows = await json("/api/core/approvals/history?limit=200");
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1>${tabs(t, "approvals")}<p>${esc(t("log.approvals.intro"))}</p>
    ${rows.length ? `<ul class="mvd-approvals">${rows.map((a) => {
      const state = label(t, `log.approval.${a.status}`, a.status);
      const withdrawn = a.status === "rejected" && a.reason === "withdrawn";
      return `<li class="ds-card"><p>${quietIcon(ctx, APPROVAL_ICON[a.status] || "circle-help", withdrawn ? t("log.approval.withdrawn") : state)}
        <strong>${esc(label(t, `action.${a.action}`, a.action))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
        <p class="ds-muted">${esc(t("log.approvals.line", { who: actorName(ctx, a.actor), asked: formatDateTime(a.created_at) }))}</p>
        ${a.reason && !withdrawn ? `<p>${esc(t("log.approvals.reason", { reason: a.reason }))}</p>` : ""}</li>`;
    }).join("")}</ul>` : `<p>${esc(t("log.approvals.none"))}</p>`}`;
}

export async function showLog(ctx) {
  await Promise.all(LOG_ICONS.map(ctx.loadIcon));
  const view = params().get("view") || "";
  if (view === "reports") return showReports(ctx);
  if (view === "approvals") return showApprovalHistory(ctx);
  return showAudit(ctx);
}
