// The Search page (#155): one field over everything you may read, results per kind, filters
// for kind, person and days. The whole question is in the address, so Back works.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const FIELDS = ["q", "kind", "person", "from", "to"];
// A few per kind, so one kind does not push the others off the screen; one kind shows more.
const FEW = "5";
const MOST = "50";
const ERRORS = ["no_words", "date", "kind"];

// The question in an address like "#/search?q=walnut&kind=task"; only known fields.
export function questionFrom(hash) {
  const query = new URLSearchParams(String(hash).split("?")[1] || "");
  return Object.fromEntries(FIELDS.map((f) => [f, (query.get(f) || "").trim()]).filter(([, v]) => v));
}

export function hrefFor(question) {
  const query = new URLSearchParams(FIELDS.filter((f) => question[f]).map((f) => [f, question[f]]));
  return `#/search${query.size ? `?${query}` : ""}`;
}

// A log line carries a day, everything else a moment.
function when(value) {
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  return day ? `${day[3]}-${day[2]}-${day[1]}` : formatDateTime(value);
}

// Only an address inside MVD becomes a link.
const inside = (link) => (/^#\/[a-z]/.test(link) ? link : "#/search");

function hitHtml(t, h) {
  const about = h.who ? t("search.by", { date: when(h.when), name: h.who }) : when(h.when);
  return `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${esc(inside(h.link))}"><strong>${esc(h.title)}</strong></a>
    ${h.snippet && h.snippet !== h.title ? `<span>${esc(h.snippet)}</span>` : ""}<span class="ds-muted">${esc(about)}</span></span></li>`;
}

function groupHtml(t, group, question) {
  const label = t(group.label);
  const only = question.kind ? "" : ` <a href="${esc(hrefFor({ ...question, kind: group.kind }))}">${esc(t("search.only", { kind: label.toLowerCase() }))}</a>`;
  return `<section aria-labelledby="search-${esc(group.kind)}"><h2 id="search-${esc(group.kind)}">${esc(label)} (${group.hits.length}${group.more ? "+" : ""})</h2>
    <ul class="mvd-routes">${group.hits.map((h) => hitHtml(t, h)).join("")}</ul>
    ${group.more ? `<p class="ds-muted">${esc(t("search.more"))}${only}</p>` : ""}</section>`;
}

function resultsHtml(t, answer, question) {
  const groups = answer.results.filter((g) => g.hits.length);
  const count = groups.reduce((sum, g) => sum + g.hits.length, 0);
  const failed = answer.kinds.filter((k) => answer.failed.includes(k.kind)).map((k) => t(k.label)).join(", ");
  const fault = failed ? `<p class="ds-callout ds-callout--warning" role="alert">${esc(t("search.failed", { kinds: failed }))}</p>` : "";
  if (!count) return fault || `<p role="status">${esc(t("search.none"))}</p>`;
  const more = groups.some((g) => g.more);
  const said = more ? t("search.found.more", { count }) : count === 1 ? t("search.found.one") : t("search.found.many", { count });
  return `${fault}<p role="status">${esc(said)}</p>${groups.map((g) => groupHtml(t, g, question)).join("")}`;
}

const KINDS = ["conversation", "page", "register", "log", "task"];

function formHtml(t, question) {
  const kinds = KINDS.map((k) => `<option value="${k}"${question.kind === k ? " selected" : ""}>${esc(t(`search.kind.${k}`))}</option>`);
  const day = (name) => `<label class="ds-field"><span class="ds-label">${esc(t(`search.${name}`))}</span>
    <input class="ds-input" type="date" name="${name}" value="${esc(question[name] || "")}"></label>`;
  const open = question.kind || question.person || question.from || question.to;
  return `<form role="search" class="mvd-search">
    <div class="mvd-search__row"><label class="ds-field"><span class="ds-label">${esc(t("search.label"))}</span>
    <input class="ds-input" type="search" name="q" maxlength="200" required value="${esc(question.q || "")}"></label>
    <button class="ds-btn ds-btn--primary" type="submit">${esc(t("search.go"))}</button></div>
    <details${open ? " open" : ""}><summary>${esc(t("search.filters"))}</summary><div class="mvd-search__filters">
      <label class="ds-field"><span class="ds-label">${esc(t("search.kind"))}</span>
      <select class="ds-input" name="kind"><option value="">${esc(t("search.kind.all"))}</option>${kinds.join("")}</select></label>
      <label class="ds-field"><span class="ds-label">${esc(t("search.person"))}</span>
      <input class="ds-input" name="person" maxlength="200" autocomplete="off" autocapitalize="none" value="${esc(question.person || "")}">
      <span class="ds-hint">${esc(t("search.person.hint"))}</span></label>
      ${day("from")}${day("to")}</div></details></form>
    <div class="mvd-search__results"></div>`;
}

export async function showSearch(ctx) {
  const { main, t } = ctx;
  const question = questionFrom(location.hash);
  const here = location.hash;
  main.innerHTML = `<h1>${esc(t("search.title"))}</h1><p>${esc(t("search.intro"))} <a href="#/vault">${esc(t("search.vault_link"))}</a></p>${formHtml(t, question)}`;
  const form = main.querySelector("form");
  const box = main.querySelector(".mvd-search__results");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    location.hash = hrefFor(Object.fromEntries(FIELDS.map((f) => [f, String(data.get(f) || "").trim()])));
  });
  if (!question.q) return form.elements.q.focus();
  const query = new URLSearchParams(question);
  query.set("limit", question.kind ? MOST : FEW);
  try {
    const answer = await ctx.json(`/api/core/search?${query}`);
    if (location.hash !== here) return;
    // The filter offers only the kinds you may read.
    const readable = answer.kinds.map((k) => k.kind);
    for (const option of [...form.elements.kind.options]) if (option.value && !readable.includes(option.value)) option.remove();
    box.innerHTML = resultsHtml(t, answer, question);
  } catch (error) {
    if (error.signin) throw error;
    const code = ERRORS.includes(error?.detail?.code) ? error.detail.code : "generic";
    if (location.hash === here) box.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(t(`search.error.${code}`))}</p>`;
  }
}
