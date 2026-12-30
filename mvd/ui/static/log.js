// Log (plan step 11, design 2.11): what happened, by whom, as which role, and proof that the
// audit chain is intact. Tabs: everything (default) · done without asking · decisions.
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

// Narrows the list to one actor or action and keeps the filters already set. The log stores an
// actor's roles with spaces between them, so the link asks for it that way.
function filterLink(t, name, value) {
  const query = params();
  query.set(name, name === "actor" ? String(value).replaceAll(",", " ") : value);
  return ` <a href="#/log?${esc(query.toString())}">${esc(t("log.details.only"))}</a>`;
}

// One entry: who did what to what on a line or two, the time quiet. The line itself opens the
// exact text of the record, which the filters take. ``outcome`` is absent for a report.
function entry(ctx, e, { time, outcome = "", filter = false }) {
  const { t } = ctx;
  const word = outcome ? label(t, `log.outcome.${outcome}`, outcome) : "";
  const about = aboutWords(t, e.target, shownNames(e.names));
  return `<li><details class="mvd-entry"><summary>
    ${outcome ? quietIcon(ctx, OUTCOME_ICON[outcome] || "circle-help", word, OUTCOME_TONE[outcome]) : ""}
    <span class="mvd-entry__what"><strong>${esc(actorName(ctx, e.actor))}</strong> <span>${esc(label(t, `action.${e.action}`, e.action))}</span></span>
    <span class="mvd-entry__about">${esc(about)}</span>
    <span class="mvd-entry__time ds-muted">${esc(formatDateTime(time))}</span></summary>
    <dl class="mvd-entry__exact">
    ${word ? `<dt>${esc(t("log.col.outcome"))}</dt><dd>${esc(word)}</dd>` : ""}
    <dt>${esc(t("log.details.actor"))}</dt><dd>${esc(e.actor)}${filter ? filterLink(t, "actor", e.actor) : ""}</dd>
    <dt>${esc(t("log.details.action"))}</dt><dd>${esc(e.action)}${filter ? filterLink(t, "action", e.action) : ""}</dd>
    <dt>${esc(t("log.details.target"))}</dt><dd>${esc(e.target)}</dd></dl></details></li>`;
}

const auditRow = (ctx, e) => entry(ctx, e, { time: e.time, outcome: e.outcome, filter: true });

// The column names above the lines, for a wide screen; a narrow one reads each line as a sentence.
const head = (t, outcome) => `<div class="mvd-entry-head${outcome ? "" : " mvd-entry-head--plain"} ds-muted" aria-hidden="true">
  <span>${esc(t("log.col.time"))}</span><span>${esc(t("log.col.actor"))}</span><span>${esc(t("log.col.action"))}</span><span>${esc(t("log.col.target"))}</span></div>`;

const broken = (result) => Boolean(result && result.ok === false);

function chainLine(ctx, result) {
  const { t } = ctx;
  if (!result || result.ok === undefined) return esc(t("log.chain.unknown"));
  if (result.ok) return esc(t("log.chain.ok", { count: String(result.count), when: formatDateTime(result.checked_at) }));
  const first = result.problems[0];
  return esc(t("log.chain.broken", { seq: String(first?.seq ?? "?"), when: formatDateTime(result.checked_at) }));
}

// The tamper check: a quiet line after the list, and a warning before everything when the
// chain is broken.
function chainBlock(ctx, result) {
  const { t } = ctx;
  const button = `<button class="ds-btn" type="button" id="log-verify">${esc(t("log.chain.verify"))}</button>`;
  if (broken(result)) {
    return `<div class="ds-callout ds-callout--danger">${ctx.icons.get("octagon-alert") || ""}<div class="ds-callout__body">
      <p id="log-chain" role="status" tabindex="-1">${chainLine(ctx, result)}</p>${button}</div></div>`;
  }
  return `<p class="mvd-chain ds-muted"><span id="log-chain" role="status">${chainLine(ctx, result)}</span>${button}</p>`;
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
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1><div id="log-chain-first"></div>${tabs(t, "")}
    <details class="mvd-log-filters"${filtered ? " open" : ""}><summary>${esc(t("log.filter"))}</summary>
    <form id="log-filter" data-nothing-lost>
      <label class="ds-field"><span class="ds-label">${esc(t("log.filter.actor"))}</span>
      <input class="ds-input" name="actor" maxlength="200" autocomplete="off" value="${esc(filters.actor)}"
        aria-describedby="log-actor-hint"><span class="ds-hint" id="log-actor-hint">${esc(t("log.filter.actor_hint"))}</span></label>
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
    ${entries.length ? `${head(t, true)}<ul class="mvd-entries" id="log-rows" aria-label="${esc(t("log.audit"))}">${entries.map((e) => auditRow(ctx, e)).join("")}</ul>
      <p id="log-more-status" role="status"></p>
      ${entries.length === PAGE ? `<button class="ds-btn" type="button" id="log-more">${esc(t("log.more"))}</button>` : ""}`
      : `<p>${esc(t(filtered ? "log.none_filtered" : "log.none"))}</p>`}
    <div id="log-chain-last"></div>`;

  // Where the check stands follows its result: first when the chain is broken, else last.
  const showChain = (result, focus = false) => {
    document.getElementById("log-chain-first").innerHTML = broken(result) ? chainBlock(ctx, result) : "";
    document.getElementById("log-chain-last").innerHTML = broken(result) ? "" : chainBlock(ctx, result);
    const line = document.getElementById("log-chain");
    if (focus) {
      // A line that arrives filled is not always read out: fill it once it stands on the page.
      const said = line.innerHTML;
      line.textContent = "";
      setTimeout(() => { line.innerHTML = said; }, 0);
      if (broken(result)) line.focus();
    }
    document.getElementById("log-verify").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      line.textContent = t("log.chain.checking");
      try {
        const result = await json("/api/core/audit/verify", { method: "POST" });
        showChain(result, true);
        if (!broken(result)) document.getElementById("log-verify").focus();
      } catch (error) {
        if (error.signin) return; // the sign-in page is there already
        line.textContent = t("log.chain.failed");
        button.disabled = false;
      }
    });
  };
  showChain(last);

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
      if (error.signin) return; // the sign-in page is there already
      more.disabled = false;
      document.getElementById("log-more-status").textContent = t("error.step");
    }
  });
}

async function showReports(ctx) {
  const { main, t, json } = ctx;
  const rows = await json("/api/core/reports?limit=200");
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1>${tabs(t, "reports")}<p class="ds-muted">${esc(t("log.reports.intro"))}</p>
    ${rows.length ? `${head(t, false)}<ul class="mvd-entries mvd-entries--plain" aria-label="${esc(t("log.reports"))}">${rows.map((r) => entry(ctx, r, { time: r.at })).join("")}</ul>`
      : `<p>${esc(t("log.reports.none"))} <a href="#/approvals">${esc(t("log.reports.where"))}</a></p>`}`;
}

async function showApprovalHistory(ctx) {
  const { main, t, json } = ctx;
  const rows = await json("/api/core/approvals/history?limit=200");
  main.innerHTML = `<h1>${esc(t("domain.log"))}</h1>${tabs(t, "approvals")}<p class="ds-muted">${esc(t("log.approvals.intro"))}</p>
    ${rows.length ? `<ul class="mvd-entries mvd-decided">${rows.map((a) => {
      const state = label(t, `log.approval.${a.status}`, a.status);
      const withdrawn = a.status === "rejected" && a.reason === "withdrawn";
      const said = withdrawn ? t("log.approval.withdrawn") : state;
      return `<li>${quietIcon(ctx, APPROVAL_ICON[a.status] || "circle-help", said)}
        <div><p><strong>${esc(label(t, `action.${a.action}`, a.action))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
        <p class="ds-muted">${esc(said)} · ${esc(t("log.approvals.line", { who: actorName(ctx, a.actor), asked: formatDateTime(a.created_at) }))}</p>
        ${a.reason && !withdrawn ? `<p>${esc(t("log.approvals.reason", { reason: a.reason }))}</p>` : ""}</div></li>`;
    }).join("")}</ul>` : `<p>${esc(t("log.approvals.none"))} <a href="#/approvals">${esc(t("log.approvals.open"))}</a></p>`}`;
}

export async function showLog(ctx) {
  await Promise.all(LOG_ICONS.map(ctx.loadIcon));
  const view = params().get("view") || "";
  if (view === "reports") return showReports(ctx);
  if (view === "approvals") return showApprovalHistory(ctx);
  return showAudit(ctx);
}
