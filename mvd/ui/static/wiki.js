// The Wiki page (ADR 0013 decision 10): the list of pages with a search, one page rendered
// safely (markdown.js escapes every character; no raw HTML), its history with the changed
// lines and restore, and a plain editor with an explicit Save. Who may change a page is the
// server's answer: a refused save says so. Tabs lead to the registers (with their checks and
// the values) and the decision log, where a line can be added.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { longList } from "/static/long_list.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { renderMarkdown } from "/static/markdown.js";
import { showProposal, showProposals } from "/static/wiki_proposals.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const API = "/api/docs";
const PATH = /^[a-z0-9][a-z0-9-]*(?:\/[a-z0-9][a-z0-9-]*){0,5}$/;

function params() {
  return new URLSearchParams(location.hash.split("?")[1] || "");
}

const KINDS = ["note", "change", "incident", "decision"];
const KEY = /^[a-z][a-z0-9-]{0,39}$/;

// "2026-03-04" → "04-03-2026", without a detour through a time zone.
function formatDate(day) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || ""));
  return m ? `${m[3]}-${m[2]}-${m[1]}` : String(day || "");
}

function tabs(ctx, current) {
  const t = ctx.t;
  const tab = (view, key) => `<a href="#/docs${view ? `?view=${view}` : ""}"${current === view ? ' aria-current="page"' : ""}>${esc(t(key))}</a>`;
  return `<nav class="ds-tabs mvd-tabs" aria-label="${esc(t("domain.docs"))}">${tab("", "docs.pages")}${tab("proposals", "docs.proposals")}${tab("registers", "docs.registers")}${tab("log", "docs.log")}</nav>`;
}

export const pageHref = (path, view) => `#/docs?page=${esc(path)}${view ? `&view=${esc(view)}` : ""}`;

function errorKey(error) {
  if (error?.status === 202) return "docs.error.approval";
  if (error?.status === 403) return "docs.error.forbidden";
  if (error?.status === 404) return "docs.error.missing";
  if (error?.status === 409) return "docs.error.conflict";
  if (error?.status === 400 || error?.status === 422) return "docs.error.invalid";
  return "docs.error.generic";
}

// A short status line under a form; a refused text names its reason by code, from the
// catalogues.
const REASONS = [
  "path", "not_text", "too_long", "empty", "private", "no_words", "unchanged", "owner",
  "register_name", "entry_key", "fields", "field", "required", "title", "principal", "kind", "date",
  "note", "revision", "too_many",
];
export function say(ctx, box, error) {
  const detail = error?.status === 400 ? error?.detail : null;
  const code = detail?.code;
  box.textContent = REASONS.includes(code)
    ? ctx.t(`docs.invalid.${code}`, { field: String(detail.field || "") })
    : ctx.t(errorKey(error));
}

// ``propose``: the text goes to whoever may write the page, instead of being saved.
function editorHtml(ctx, { path = "", body = "", base = 0, isNew = false, propose = false }) {
  const t = ctx.t;
  const proposeButton = `<button class="ds-btn${propose ? " ds-btn--primary" : ""}" type="submit" name="propose"${propose ? "" : " hidden"}>${esc(t("docs.edit.propose"))}</button>`;
  return `<form class="mvd-route-form ds-card" data-wiki-save data-base="${esc(String(base))}">
    ${isNew ? `<label class="ds-field"><span class="ds-label">${esc(t("docs.edit.path"))}</span>
      <input class="ds-input" name="path" required maxlength="200" pattern="[a-z0-9][a-z0-9\\-]*(/[a-z0-9][a-z0-9\\-]*){0,5}" autocapitalize="off" spellcheck="false">
      <span class="ds-hint">${esc(t("docs.edit.path_hint"))}</span></label>`
      : `<input type="hidden" name="path" value="${esc(path)}">`}
    <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.body"))}</span>
      <textarea class="ds-textarea" name="body" rows="14" required maxlength="200000">${esc(body)}</textarea>
      <span class="ds-hint">${esc(t("docs.edit.body_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.reason"))}</span>
      <input class="ds-input" name="reason" maxlength="500">
      <span class="ds-hint">${esc(t("docs.edit.reason_hint"))}</span></label>
    ${propose ? "" : `<label class="ds-field"><span class="ds-label">${esc(t("docs.edit.source"))}</span>
      <input class="ds-input" name="source" maxlength="500">
      <span class="ds-hint">${esc(t("docs.edit.source_hint"))}</span></label>`}
    <span class="mvd-form-actions">${propose ? "" : `<button class="ds-btn ds-btn--primary" type="submit">${esc(t("docs.edit.save"))}</button>`}${proposeButton}</span>
    <p role="status"></p></form>`;
}

function bindSave(ctx, root) {
  const form = root.querySelector("form[data-wiki-save]");
  if (!form) return;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (form.dataset.busy) return;
    const data = new FormData(form);
    const path = String(data.get("path") || "").trim();
    const box = form.querySelector("[role=status]");
    if (!PATH.test(path)) {
      box.textContent = ctx.t("docs.edit.path_hint");
      return;
    }
    form.dataset.busy = "1";
    try {
      if (event.submitter?.name === "propose") {
        const made = await ctx.json(`${API}/proposals`, {
          method: "POST",
          body: JSON.stringify({
            path,
            body: String(data.get("body") || ""),
            base_version: Number(form.dataset.base) || 0,
            reason: String(data.get("reason") || "").trim(),
          }),
        });
        location.hash = `#/docs?view=proposals&id=${made.id}`;
        return;
      }
      await ctx.json(`${API}/page`, {
        method: "PUT",
        body: JSON.stringify({
          path,
          body: String(data.get("body") || ""),
          base_version: Number(form.dataset.base) || 0,
          reason: String(data.get("reason") || "").trim(),
          source: String(data.get("source") || "").trim(),
        }),
      });
      ctx.saved(ctx.t("docs.edit.saved"));
      const target = pageHref(path);
      // Saving at the page's own address changes no hash: draw it again by hand, so the
      // editor builds on the version just saved.
      if (location.hash === target) window.dispatchEvent(new HashChangeEvent("hashchange"));
      else location.hash = target;
    } catch (error) {
      // A rejection here never reaches the router (this is an event listener): show the
      // sign-in screen directly, as the history buttons do.
      if (error.signin) return ctx.signin?.();
      // A new page was never read, so it cannot have changed meanwhile: its path is taken.
      if (error.status === 409 && form.dataset.base === "0") box.textContent = ctx.t("docs.error.exists");
      else say(ctx, box, error);
      // Who may not save can still propose the same text.
      if (error.status === 403) form.querySelector("[name=propose]").hidden = false;
    } finally {
      delete form.dataset.busy;
    }
  });
}

async function showList(ctx, query) {
  const t = ctx.t;
  const [list, found] = await Promise.all([
    ctx.json(`${API}/pages`),
    query ? ctx.json(`${API}/search?q=${encodeURIComponent(query)}`) : Promise.resolve(null),
  ]);
  // The path shows quietly, and only for a page inside a folder: there it says where the page lives.
  const where = (path) => (path.includes("/") ? path.split("/").slice(0, -1).join(" / ") : "");
  const row = (p) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${pageHref(p.path)}"><strong>${esc(p.title)}</strong></a>
    <span class="ds-muted">${esc([where(p.path), t("docs.updated", { date: formatDay(p.updated_at), name: p.updated_by })].filter(Boolean).join(" · "))}</span></span></li>`;
  const hit = (h) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${pageHref(h.path)}"><strong>${esc(h.title)}</strong></a>
    <span>${esc(h.snippet)}</span>${where(h.path) ? `<span class="ds-muted">${esc(where(h.path))}</span>` : ""}</span></li>`;
  const results = found
    ? `<section aria-labelledby="wiki-hits"><h2 id="wiki-hits">${esc(t("docs.search.results", { query }))}</h2>
      ${found.hits.length ? longList(t, "hits", found.hits.map(hit)) : `<p class="ds-muted">${esc(t("docs.search.none"))}</p>`}</section>`
    : "";
  ctx.main.innerHTML = `<h1>${esc(t("domain.docs"))}</h1>${tabs(ctx, "")}<p>${esc(t("docs.intro"))}</p>
    <form class="mvd-search__row mvd-vault-search" role="search" data-wiki-search>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.search.label"))}</span>
      <input class="ds-input" type="search" name="q" maxlength="200" value="${esc(query)}"></label>
      <button class="ds-btn" type="submit">${esc(t("docs.search.go"))}</button></form>
    ${results}
    <section aria-labelledby="wiki-pages"><h2 id="wiki-pages">${esc(t("docs.pages"))}</h2>
    ${addPanel({ id: "wiki-new", label: t("docs.new"), body: editorHtml(ctx, { isNew: true }) })}
    ${list.pages.length ? longList(t, "pages", list.pages.map(row)) : `<p class="ds-muted">${esc(t("docs.none"))}</p>`}</section>`;
  bindAddPanels(ctx.main);
  ctx.main.querySelector("form[data-wiki-search]").addEventListener("submit", (event) => {
    event.preventDefault();
    const q = String(new FormData(event.target).get("q") || "").trim();
    location.hash = q ? `#/docs?q=${encodeURIComponent(q)}` : "#/docs";
  });
  bindSave(ctx, ctx.main);
}

// The page shows its title as the h1; a first heading that repeats it is left out of the text.
function withoutTitle(body, title) {
  const first = body.match(/^\s*#\s+(.+?)\s*#*\s*(?:\r?\n|$)/);
  return first && first[1] === title ? body.slice(first[0].length) : body;
}

async function showPage(ctx, path, version) {
  const t = ctx.t;
  const [answer, { proposals }] = await Promise.all([
    ctx.json(`${API}/page?path=${encodeURIComponent(path)}${version ? `&version=${version}` : ""}`),
    ctx.json(`${API}/proposals?path=${encodeURIComponent(path)}`),
  ]);
  const { page, version: shown } = answer;
  const old = shown.version !== page.version;
  const owner = page.owner_name ? t("docs.owner", { name: page.owner_name }) : t("docs.owner.none");
  ctx.main.innerHTML = `<p><a href="#/docs">${esc(t("docs.back"))}</a></p>
    <h1>${esc(shown.title)}</h1>
    <p class="ds-muted"><code>${esc(page.path)}</code> · ${esc(t("docs.version", { version: shown.version }))} ·
      ${esc(t("docs.updated", { date: formatDateTime(shown.created_at), name: shown.author_name }))} · ${esc(owner)}</p>
    ${old ? `<p class="ds-callout ds-callout--info">${esc(t("docs.old_version", { current: page.version }))}
      <a href="${pageHref(page.path)}">${esc(t("docs.to_current"))}</a></p>` : ""}
    <p><a href="${pageHref(page.path, "history")}">${esc(t("docs.history"))}</a></p>
    ${old ? "" : addPanel({ id: "wiki-edit", label: t(answer.may_write ? "docs.edit" : "docs.edit.propose_open"), quiet: true, body: editorHtml(ctx, { path: page.path, body: shown.body, base: page.version, propose: !answer.may_write }) })}
    ${proposals.length ? `<p><a href="#/docs?view=proposals&amp;path=${esc(page.path)}">${esc(t("docs.proposals.on_page", { count: proposals.length }))}</a></p>` : ""}
    <article class="ds-prose">${renderMarkdown(withoutTitle(shown.body, shown.title))}</article>`;
  bindAddPanels(ctx.main);
  bindSave(ctx, ctx.main);
}

async function showHistory(ctx, path) {
  const t = ctx.t;
  const [{ versions }, { page }] = await Promise.all([
    ctx.json(`${API}/history?path=${encodeURIComponent(path)}`),
    ctx.json(`${API}/page?path=${encodeURIComponent(path)}`),
  ]);
  const row = (v) => {
    const notes = [
      v.reason ? t("docs.history.reason", { text: v.reason }) : "",
      v.source ? t("docs.history.source", { text: v.source }) : "",
      v.restored_from ? t("docs.history.restored", { version: v.restored_from }) : "",
    ].filter(Boolean);
    const changes = v.version > 1
      ? `<details data-diff="${esc(String(v.version))}"><summary>${esc(t("docs.history.changes"))}</summary><pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(t("docs.history.changes"))}"></pre></details>`
      : "";
    const restore = v.version !== page.version
      ? `<button class="ds-btn" type="button" data-restore="${esc(String(v.version))}">${esc(t("docs.history.restore"))}</button>`
      : "";
    return `<li class="ds-card mvd-route"><span class="mvd-route__body">
      <a href="${pageHref(path)}&amp;version=${esc(String(v.version))}"><strong>${esc(t("docs.version", { version: v.version }))}</strong></a>
      <span>${esc(t("docs.updated", { date: formatDateTime(v.created_at), name: v.author_name }))}</span>
      ${notes.map((n) => `<span class="ds-muted">${esc(n)}</span>`).join("")}${changes}</span>
      <span class="mvd-route__actions">${restore}</span></li>`;
  };
  ctx.main.innerHTML = `<p><a href="${pageHref(path)}">${esc(t("docs.back_page", { title: page.title }))}</a></p>
    <h1>${esc(t("docs.history.title", { title: page.title }))}</h1>
    ${longList(t, "versions", versions.map(row))}<p role="status" id="wiki-status"></p>`;
  const status = ctx.main.querySelector("#wiki-status");
  for (const details of ctx.main.querySelectorAll("details[data-diff]")) {
    details.addEventListener("toggle", async () => {
      const pre = details.querySelector("pre");
      if (!details.open || pre.textContent) return;
      const to = Number(details.dataset.diff);
      try {
        const answer = await ctx.json(`${API}/diff?path=${encodeURIComponent(path)}&from=${to - 1}&to=${to}`);
        pre.textContent = answer.diff || t("docs.history.no_changes");
      } catch (error) {
        if (error.signin) return ctx.signin?.();
        say(ctx, status, error);
      }
    });
  }
  for (const button of ctx.main.querySelectorAll("button[data-restore]")) {
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      button.disabled = true;
      try {
        await ctx.json(`${API}/restore`, {
          method: "POST",
          body: JSON.stringify({ path, version: Number(button.dataset.restore), base_version: page.version }),
        });
        await showHistory(ctx, path);
        ctx.main.querySelector("#wiki-status").textContent = t("docs.history.restored_done");
      } catch (error) {
        button.disabled = false;
        if (error.signin) return ctx.signin?.();
        say(ctx, status, error);
      }
    });
  }
}

// A register value as text. People are stored by id; `names` has the names the reader may see.
function cell(field, value, names) {
  const one = (typ, v) => (typ === "date" ? formatDate(v) : typ === "participant" ? names[v] || v : String(v));
  if (value == null || value === "") return "";
  return esc(Array.isArray(value) ? value.map((v) => one(field.of, v)).join(", ") : one(field.type, value));
}

// Today on this device; the server only knows the day in UTC.
function today() {
  const now = new Date();
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}

async function showRegisters(ctx) {
  const t = ctx.t;
  const [{ registers }, { checks }, { templates }, { values }] = await Promise.all([
    ctx.json(`${API}/registers`),
    ctx.json(`${API}/registers/checks`),
    ctx.json(`${API}/register-templates`),
    ctx.json(`${API}/values`).catch((error) => {
      if (error.signin) throw error;
      return { values: null };
    }),
  ]);
  const row = (r) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="#/docs?view=register&amp;name=${esc(r.name)}"><strong>${esc(r.title)}</strong></a>
    ${r.about ? `<span>${esc(r.about)}</span>` : ""}
    <span class="ds-muted">${esc(t("docs.registers.count", { count: r.entries }))}</span></span></li>`;
  // Checks and hidden values are worded from the catalogues; ISO days show as dd-mm-yyyy.
  const day = (iso) => String(iso || "").split("-").reverse().join("-");
  const check = (c) => {
    const args = { ...(c.args || {}) };
    if (args.day) args.day = day(args.day);
    return `<li><code>${esc(c.register)}/${esc(c.key)}</code> ${esc(t(`docs.check.${c.code}`, args))}</li>`;
  };
  const hidden = (v) => (v.looks_like_codes || []).map((code) => t(`docs.looks.${code}`)).join(", ");
  const value = (v) => `<tr><td><code>${esc(v.key)}</code></td>
    <td>${v.hidden ? `<span class="ds-muted">${esc(t("docs.values.hidden", { what: hidden(v) }))}</span>` : esc(v.value)}</td>
    <td>${esc(t("docs.updated", { date: formatDateTime(v.updated_at), name: v.author_name }))}</td></tr>`;
  const valuesHtml = values === null ? "" : `<section aria-labelledby="wiki-values"><h2 id="wiki-values">${esc(t("docs.values"))}</h2>
    <p class="ds-muted">${esc(t("docs.values.about"))}</p>
    ${values.length ? `<div class="ds-table-wrap" tabindex="0" role="group" aria-labelledby="wiki-values"><table class="ds-table"><thead><tr>
      <th scope="col">${esc(t("docs.values.key"))}</th><th scope="col">${esc(t("docs.values.value"))}</th><th scope="col">${esc(t("docs.values.updated"))}</th>
      </tr></thead><tbody>${values.map(value).join("")}</tbody></table></div>` : `<p class="ds-muted">${esc(t("docs.values.none"))}</p>`}</section>`;
  // Ready-made registers this person may still create, in the language of the page.
  const offered = templates.filter((x) => !x.exists && x.may_define);
  const words = (text) => text[ctx.i18n.locale] || text.en;
  const offer = (x) => `<li class="ds-card mvd-route"><span class="mvd-route__body"><strong>${esc(words(x.title))}</strong>
    <span>${esc(words(x.about))}</span><span><button class="ds-btn" type="button" data-template="${esc(x.name)}">${esc(t("docs.templates.make"))}</button></span></span></li>`;
  const templatesHtml = offered.length ? `<section aria-labelledby="wiki-templates"><h2 id="wiki-templates">${esc(t("docs.templates"))}</h2>
    <ul class="mvd-routes">${offered.map(offer).join("")}</ul><p role="status"></p></section>` : "";
  ctx.main.innerHTML = `<h1>${esc(t("domain.docs"))}</h1>${tabs(ctx, "registers")}
    <p>${esc(t("docs.registers.intro"))}</p>
    <section aria-labelledby="wiki-checks"><h2 id="wiki-checks">${esc(t("docs.checks"))}</h2>
    ${checks.length ? `<div class="ds-callout ds-callout--warning"><ul>${checks.map(check).join("")}</ul></div>` : `<p class="ds-muted">${esc(t("docs.checks.none"))}</p>`}</section>
    <section aria-labelledby="wiki-registers"><h2 id="wiki-registers">${esc(t("docs.registers"))}</h2>
    ${registers.length ? `<ul class="mvd-routes">${registers.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("docs.registers.none"))}</p>`}</section>
    ${templatesHtml}
    ${valuesHtml}`;
  for (const button of ctx.main.querySelectorAll("button[data-template]")) {
    button.addEventListener("click", async () => {
      const x = offered.find((o) => o.name === button.dataset.template);
      button.disabled = true;
      try {
        await ctx.json(`${API}/registers/${encodeURIComponent(x.name)}`, {
          method: "PUT",
          body: JSON.stringify({ title: words(x.title), about: words(x.about), fields: x.fields }),
        });
        location.hash = `#/docs?view=register&name=${encodeURIComponent(x.name)}`;
      } catch (error) {
        button.disabled = false;
        if (error.signin) return ctx.signin?.();
        say(ctx, ctx.main.querySelector("#wiki-templates").parentElement.querySelector("[role=status]"), error);
      }
    });
  }
}

async function showRegister(ctx, name, retired) {
  const t = ctx.t;
  const reg = await ctx.json(`${API}/registers/${encodeURIComponent(name)}${retired ? "?retired=true" : ""}`);
  const head = reg.fields.map((f) => `<th scope="col">${esc(f.name)}${f.required ? ` <span class="ds-muted">${esc(t("docs.register.required"))}</span>` : ""}</th>`).join("");
  const row = (e) => `<tr><th scope="row"><code>${esc(e.key)}</code>${e.retired ? ` <span class="ds-badge ds-badge--neutral">${esc(t("docs.register.retired"))}</span>` : ""}</th>
    ${reg.fields.map((f) => `<td>${cell(f, e.data[f.name], reg.names || {})}</td>`).join("")}
    <td>${esc(t("docs.version", { version: e.version }))}<br><span class="ds-muted">${esc(t("docs.updated", { date: formatDateTime(e.updated_at), name: e.author_name }))}</span></td></tr>`;
  const toggle = retired
    ? `<a href="#/docs?view=register&amp;name=${esc(name)}">${esc(t("docs.register.hide_retired"))}</a>`
    : `<a href="#/docs?view=register&amp;name=${esc(name)}&amp;retired=1">${esc(t("docs.register.show_retired"))}</a>`;
  ctx.main.innerHTML = `<p><a href="#/docs?view=registers">${esc(t("docs.registers.back"))}</a></p>
    <h1 id="wiki-register">${esc(reg.title)}</h1><p class="ds-muted"><code>${esc(reg.name)}</code></p>
    ${reg.about ? `<p>${esc(reg.about)}</p>` : ""}
    <p>${toggle}</p>
    ${reg.entries.length ? `<div class="ds-table-wrap" tabindex="0" role="group" aria-labelledby="wiki-register"><table class="ds-table"><thead><tr><th scope="col">${esc(t("docs.register.key"))}</th>${head}<th scope="col">${esc(t("docs.values.updated"))}</th></tr></thead>
      <tbody>${reg.entries.map(row).join("")}</tbody></table></div>` : `<p class="ds-muted">${esc(t("docs.register.empty"))}</p>`}
    <p class="ds-hint">${esc(t("docs.register.how"))}</p>`;
}

async function showLog(ctx, kind, before) {
  const t = ctx.t;
  const q = new URLSearchParams({ limit: "50" });
  if (kind) q.set("kind", kind);
  if (before) q.set("before", String(before));
  const { lines } = await ctx.json(`${API}/log?${q}`);
  const line = (l) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <strong>${esc(formatDate(l.date))} · ${esc(t(`docs.log.kind.${l.kind}`))}</strong>
    <span>${esc(l.text)}</span>
    ${l.page ? `<a href="${pageHref(l.page)}"><code>${esc(l.page)}</code></a>` : ""}
    ${l.source ? `<span class="ds-muted">${esc(t("docs.history.source", { text: l.source }))}</span>` : ""}
    <span class="ds-muted">${esc(t("docs.updated", { date: formatDateTime(l.created_at), name: l.author_name }))}</span></span></li>`;
  const option = (k, chosen) => `<option value="${esc(k)}"${k === chosen ? " selected" : ""}>${esc(k ? t(`docs.log.kind.${k}`) : t("docs.log.all"))}</option>`;
  const older = lines.length === 50
    ? `<p><a href="#/docs?view=log${kind ? `&amp;kind=${esc(kind)}` : ""}&amp;before=${esc(String(lines[lines.length - 1].seq))}">${esc(t("docs.log.older"))}</a></p>`
    : "";
  const logForm = `<form class="mvd-route-form ds-card" data-log-add>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.log.kind"))}</span>
        <select class="ds-select" name="kind">${KINDS.map((k) => option(k, "note")).join("")}</select>
        <span class="ds-hint">${esc(t("docs.log.kind_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.log.text"))}</span>
        <textarea class="ds-textarea" name="text" rows="4" required maxlength="4000"></textarea>
        <span class="ds-hint">${esc(t("docs.edit.body_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.log.date"))}</span>
        <input class="ds-input" type="date" name="date"><span class="ds-hint">${esc(t("docs.log.date_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.log.page"))}</span>
        <input class="ds-input" name="page" maxlength="200" autocapitalize="off" spellcheck="false"><span class="ds-hint">${esc(t("docs.log.page_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.source"))}</span>
        <input class="ds-input" name="source" maxlength="500"><span class="ds-hint">${esc(t("docs.log.source_hint"))}</span></label>
      <span class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("docs.log.add"))}</button></span>
      <p role="status"></p></form>`;
  ctx.main.innerHTML = `<h1>${esc(t("domain.docs"))}</h1>${tabs(ctx, "log")}
    <p>${esc(t("docs.log.intro"))}</p><p role="status" id="wiki-log-status"></p>
    ${addPanel({ id: "wiki-log-new", label: t("docs.log.new"), body: logForm })}
    <form class="mvd-search__row mvd-vault-search" data-log-filter data-nothing-lost>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.log.kind"))}</span>
      <select class="ds-select" name="kind">${["", ...KINDS].map((k) => option(k, kind)).join("")}</select></label>
      <button class="ds-btn" type="submit">${esc(t("docs.log.filter"))}</button></form>
    ${lines.length ? longList(t, "lines", lines.map(line)) : `<p class="ds-muted">${esc(t("docs.log.none"))}</p>`}
    ${older}`;
  bindAddPanels(ctx.main);
  ctx.main.querySelector("form[data-log-filter]").addEventListener("submit", (event) => {
    event.preventDefault();
    const k = String(new FormData(event.target).get("kind") || "");
    location.hash = KINDS.includes(k) ? `#/docs?view=log&kind=${k}` : "#/docs?view=log";
  });
  const form = ctx.main.querySelector("form[data-log-add]");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (form.dataset.busy) return;
    const data = new FormData(form);
    const page = String(data.get("page") || "").trim();
    const box = form.querySelector("[role=status]");
    if (page && !PATH.test(page)) {
      box.textContent = ctx.t("docs.edit.path_hint");
      return;
    }
    form.dataset.busy = "1";
    try {
      await ctx.json(`${API}/log`, {
        method: "POST",
        body: JSON.stringify({
          kind: String(data.get("kind") || "note"),
          text: String(data.get("text") || "").trim(),
          date: String(data.get("date") || "") || today(),
          page: page || null,
          source: String(data.get("source") || "").trim(),
        }),
      });
      await showLog(ctx, kind, 0);
      ctx.main.querySelector("#wiki-log-status").textContent = t("docs.log.added");
    } catch (error) {
      if (error.signin) return ctx.signin?.();
      if (error?.status === 403) box.textContent = t("docs.log.forbidden");
      else say(ctx, box, error);
    } finally {
      delete form.dataset.busy;
    }
  });
}

export async function showWiki(ctx) {
  await draw(ctx);
  ctx.main.querySelector(".mvd-tabs [aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
}

async function draw(ctx) {
  const query = params();
  const view = query.get("view") || "";
  if (view === "registers") return showRegisters(ctx);
  if (view === "proposals") {
    const id = query.get("id") || "";
    if (id) return showProposal(ctx, id);
    const path = query.get("path") || "";
    return showProposals(ctx, tabs(ctx, "proposals"), { all: query.get("all") === "1", path: PATH.test(path) ? path : "" });
  }
  if (view === "register" && KEY.test(query.get("name") || "")) {
    try {
      return await showRegister(ctx, query.get("name"), query.get("retired") === "1");
    } catch (error) {
      if (error.signin || error.status !== 404) throw error;
      return showRegisters(ctx);
    }
  }
  if (view === "log") {
    const kind = KINDS.includes(query.get("kind")) ? query.get("kind") : "";
    return showLog(ctx, kind, Number(query.get("before")) || 0);
  }
  const path = query.get("page") || "";
  if (path && PATH.test(path)) {
    try {
      if (query.get("view") === "history") return await showHistory(ctx, path);
      const version = Number(query.get("version")) || 0;
      return await showPage(ctx, path, version > 0 ? version : 0);
    } catch (error) {
      if (error.signin || error.status !== 404) throw error;
      ctx.main.innerHTML = `<h1>${esc(ctx.t("domain.docs"))}</h1>
        <p class="ds-callout ds-callout--info">${esc(ctx.t("docs.error.missing"))}</p>
        <p><a href="#/docs">${esc(ctx.t("docs.back"))}</a></p>`;
      return;
    }
  }
  return showList(ctx, (query.get("q") || "").trim().slice(0, 200));
}
