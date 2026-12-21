// The Wiki page (ADR 0013 decision 10): the list of pages with a search, one page rendered
// safely (markdown.js escapes every character; no raw HTML), its history with the changed
// lines and restore, and a plain editor with an explicit Save. Who may change a page is the
// server's answer: a refused save says so.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { renderMarkdown } from "/static/markdown.js";

const API = "/api/docs";
const PATH = /^[a-z0-9][a-z0-9-]*(?:\/[a-z0-9][a-z0-9-]*){0,5}$/;

function params() {
  return new URLSearchParams(location.hash.split("?")[1] || "");
}

const pageHref = (path, view) => `#/docs?page=${esc(path)}${view ? `&view=${esc(view)}` : ""}`;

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
const REASONS = ["path", "not_text", "too_long", "empty", "private", "no_words", "unchanged", "owner"];
function say(ctx, box, error) {
  const code = error?.status === 400 ? error?.detail?.code : null;
  box.textContent = REASONS.includes(code) ? ctx.t(`docs.invalid.${code}`) : ctx.t(errorKey(error));
}

function editorHtml(ctx, { path = "", body = "", base = 0, isNew = false }) {
  const t = ctx.t;
  return `<form class="mvd-route-form" data-wiki-save data-base="${esc(String(base))}">
    ${isNew ? `<label class="ds-field"><span class="ds-label">${esc(t("docs.edit.path"))}</span>
      <input class="ds-input" name="path" required maxlength="200" pattern="[a-z0-9][a-z0-9\\-]*(/[a-z0-9][a-z0-9\\-]*){0,5}" autocapitalize="off" spellcheck="false">
      <span class="ds-hint">${esc(t("docs.edit.path_hint"))}</span></label>`
      : `<input type="hidden" name="path" value="${esc(path)}">`}
    <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.body"))}</span>
      <textarea class="ds-textarea" name="body" rows="14" required maxlength="200000">${esc(body)}</textarea>
      <span class="ds-hint">${esc(t("docs.edit.body_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.reason"))}</span>
      <input class="ds-input" name="reason" maxlength="500"></label>
    <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.source"))}</span>
      <input class="ds-input" name="source" maxlength="500">
      <span class="ds-hint">${esc(t("docs.edit.source_hint"))}</span></label>
    <span class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("docs.edit.save"))}</button></span>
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
      const target = pageHref(path);
      // Saving at the page's own address changes no hash: draw it again by hand, so the
      // editor builds on the version just saved.
      if (location.hash === target) window.dispatchEvent(new HashChangeEvent("hashchange"));
      else location.hash = target;
    } catch (error) {
      // A rejection here never reaches the router (this is an event listener): show the
      // sign-in screen directly, as the history buttons do.
      if (error.signin) return ctx.signin?.();
      say(ctx, box, error);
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
  const row = (p) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${pageHref(p.path)}"><strong>${esc(p.title)}</strong></a> <code>${esc(p.path)}</code>
    <span class="ds-muted">${esc(t("docs.updated", { date: formatDay(p.updated_at), name: p.updated_by }))}</span></span></li>`;
  const hit = (h) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${pageHref(h.path)}"><strong>${esc(h.title)}</strong></a> <code>${esc(h.path)}</code>
    <span>${esc(h.snippet)}</span></span></li>`;
  const results = found
    ? `<section aria-labelledby="wiki-hits"><h2 id="wiki-hits">${esc(t("docs.search.results", { query }))}</h2>
      ${found.hits.length ? `<ul class="mvd-routes">${found.hits.map(hit).join("")}</ul>` : `<p class="ds-muted">${esc(t("docs.search.none"))}</p>`}</section>`
    : "";
  ctx.main.innerHTML = `<h1>${esc(t("domain.docs"))}</h1><p>${esc(t("docs.intro"))}</p>
    <form class="ds-search mvd-vault-search" role="search" data-wiki-search>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.search.label"))}</span>
      <input class="ds-input" type="search" name="q" maxlength="200" value="${esc(query)}"></label>
      <button class="ds-btn" type="submit">${esc(t("docs.search.go"))}</button></form>
    ${results}
    <section aria-labelledby="wiki-pages"><h2 id="wiki-pages">${esc(t("docs.pages"))}</h2>
    ${list.pages.length ? `<ul class="mvd-routes">${list.pages.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("docs.none"))}</p>`}</section>
    <details><summary>${esc(t("docs.new"))}</summary>${editorHtml(ctx, { isNew: true })}</details>`;
  ctx.main.querySelector("form[data-wiki-search]").addEventListener("submit", (event) => {
    event.preventDefault();
    const q = String(new FormData(event.target).get("q") || "").trim();
    location.hash = q ? `#/docs?q=${encodeURIComponent(q)}` : "#/docs";
  });
  bindSave(ctx, ctx.main);
}

async function showPage(ctx, path, version) {
  const t = ctx.t;
  const answer = await ctx.json(`${API}/page?path=${encodeURIComponent(path)}${version ? `&version=${version}` : ""}`);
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
    <article class="ds-prose">${renderMarkdown(shown.body)}</article>
    ${old ? "" : `<details><summary>${esc(t("docs.edit"))}</summary>${editorHtml(ctx, { path: page.path, body: shown.body, base: page.version })}</details>`}`;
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
      ? `<details data-diff="${esc(String(v.version))}"><summary>${esc(t("docs.history.changes"))}</summary><pre class="mvd-diff"></pre></details>`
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
    <ul class="mvd-routes">${versions.map(row).join("")}</ul><p role="status" id="wiki-status"></p>`;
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

export async function showWiki(ctx) {
  const query = params();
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
