// Proposed changes to wiki pages (docs/design/wiki-proposals.md): the list, one proposal with
// its changed lines first and the decision under them, and the block on the Reception.
// Who may decide is the server's answer. Plain ES module, no build step. Every text goes
// through ctx.t, every interpolation through esc(); a proposal's text is data.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { renderMarkdown } from "/static/markdown.js";
import { pageHref, say } from "/static/wiki.js";

const API = "/api/docs/proposals";
const BADGE = { open: "neutral", changes: "warn", accepted: "ok", rejected: "neutral", withdrawn: "neutral" };

const href = (p) => `#/docs?view=proposals&amp;id=${esc(p.id)}`;
const badge = (t, p) => `<span class="ds-badge ds-badge--${BADGE[p.status]}">${esc(t(`docs.proposal.status.${p.status}`))}</span>${p.outdated ? ` <span class="ds-badge ds-badge--warn">${esc(t("docs.proposal.status.outdated"))}</span>` : ""}`;
const by = (t, p) => esc(t("docs.proposal.by", { name: p.author_name, date: formatDateTime(p.created_at) }));

export async function showProposals(ctx, tabs, { all, path }) {
  const t = ctx.t;
  const query = new URLSearchParams({ status: all ? "all" : "live" });
  if (path) query.set("path", path);
  const { proposals } = await ctx.json(`${API}?${query}`);
  const row = (p) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${href(p)}"><strong>${esc(p.title)}</strong></a> <code>${esc(p.path)}</code>
    <span>${badge(t, p)}</span>
    ${p.reason ? `<span>${esc(p.reason)}</span>` : ""}<span class="ds-muted">${by(t, p)}</span></span></li>`;
  const other = `#/docs?view=proposals${path ? `&amp;path=${esc(path)}` : ""}${all ? "" : "&amp;all=1"}`;
  ctx.main.innerHTML = `<h1>${esc(t("domain.docs"))}</h1>${tabs}
    <p>${esc(t("docs.proposals.intro"))}</p>
    ${path ? `<p><a href="${pageHref(path)}">${esc(t("docs.proposal.page"))}</a> <code>${esc(path)}</code></p>` : ""}
    ${proposals.length ? `<ul class="mvd-routes">${proposals.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t(all ? "docs.proposals.none_decided" : "docs.proposals.none"))}</p>`}
    <p><a href="${other}">${esc(t(all ? "docs.proposals.show_live" : "docs.proposals.show_all"))}</a></p>`;
}

function sayProposal(ctx, box, error) {
  if (error?.status === 409) box.textContent = ctx.t("docs.proposal.conflict");
  else if (error?.status === 403) box.textContent = ctx.t("docs.proposal.forbidden");
  else say(ctx, box, error);
}

export async function showProposal(ctx, id, done = "") {
  const t = ctx.t;
  const back = `<p><a href="#/docs?view=proposals">${esc(t("docs.proposals.back"))}</a></p>`;
  let p;
  try {
    p = (await ctx.json(`${API}/${encodeURIComponent(id)}`)).proposal;
  } catch (error) {
    if (error.signin || error.status !== 404) throw error;
    ctx.main.innerHTML = `${back}<p class="ds-callout ds-callout--info">${esc(t("docs.proposals.none"))}</p>`;
    return;
  }
  const live = p.status === "open" || p.status === "changes";
  const step = (s) => `<li><strong>${esc(t(`docs.proposal.step.${s.kind}`, { name: s.author_name }))}</strong>
    <span class="ds-muted">${esc(formatDateTime(s.created_at))}</span>${s.note ? `<br>${esc(s.note)}` : ""}</li>`;
  const button = (decision, key, primary = false, off = false) =>
    `<button class="ds-btn${primary ? " ds-btn--primary" : ""}" type="submit" name="decision" value="${decision}"${off ? " disabled" : ""}>${esc(t(key))}</button>`;
  const buttons = [
    p.may_decide ? button("accept", "docs.proposal.accept", true, p.outdated) : "",
    p.may_decide ? button("changes", "docs.proposal.ask") + button("reject", "docs.proposal.reject") : "",
    p.may_comment ? button("comment", "docs.proposal.comment") : "",
    p.mine && live ? button("withdraw", "docs.proposal.withdraw") : "",
  ].join("");
  // A revision builds on the page as it is now: when it moved on, the proposer first sees what
  // changed there and says it is taken over, so no newer text is undone unseen.
  const revise = p.mine && live ? `<details><summary>${esc(t("docs.proposal.revise"))}</summary>
    <form class="mvd-route-form" data-revise>
      ${p.outdated ? `<p>${esc(t("docs.proposal.merge"))}</p>
      <pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(t("docs.proposal.merge"))}">${esc(p.page_diff)}</pre>
      <label class="ds-check"><input type="checkbox" required> <span>${esc(t("docs.proposal.merged"))}</span></label>` : ""}
      <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.body"))}</span>
        <textarea class="ds-textarea" name="body" rows="14" required maxlength="200000">${esc(p.body)}</textarea>
        <span class="ds-hint">${esc(t("docs.edit.body_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.edit.reason"))}</span>
        <input class="ds-input" name="reason" maxlength="500" value="${esc(p.reason)}"></label>
      <span class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("docs.proposal.revise_save"))}</button></span>
      <p role="status"></p></form></details>` : "";
  ctx.main.innerHTML = `${back}<h1>${esc(p.title)}</h1>
    <p>${badge(t, p)} <span class="ds-muted">${by(t, p)}</span></p>
    <p>${p.page_version ? `<a href="${pageHref(p.path)}">${esc(t("docs.proposal.page"))}</a> ` : ""}<code>${esc(p.path)}</code></p>
    ${p.reason ? `<p>${esc(t("docs.proposal.reason", { text: p.reason }))}</p>` : ""}
    ${p.outdated ? `<p class="ds-callout ds-callout--warning">${esc(t("docs.proposal.outdated", { base: p.base_version, current: p.page_version }))}</p>` : ""}
    <section aria-labelledby="proposal-changes"><h2 id="proposal-changes">${esc(t("docs.proposal.changes"))}</h2>
      <pre class="mvd-diff" tabindex="0" role="group" aria-labelledby="proposal-changes">${esc(p.diff)}</pre>
      <details><summary>${esc(t("docs.proposal.text"))}</summary><article class="ds-prose">${renderMarkdown(p.body)}</article></details></section>
    ${buttons ? `<form class="mvd-route-form" data-decide>
      <label class="ds-field"><span class="ds-label">${esc(t("docs.proposal.note"))}</span>
        <textarea class="ds-textarea" name="note" rows="2" maxlength="500"></textarea></label>
      <span class="mvd-form-actions">${buttons}</span></form>` : ""}
    <p role="status" id="proposal-status">${esc(done)}</p>
    ${revise}
    <section aria-labelledby="proposal-steps"><h2 id="proposal-steps">${esc(t("docs.proposal.steps"))}</h2>
      <ul>${p.steps.map(step).join("")}</ul></section>`;

  const send = async (form, box, url, body, message) => {
    if (form.dataset.busy) return;
    form.dataset.busy = "1";
    try {
      await ctx.json(url, { method: "POST", body: JSON.stringify(body) });
      await showProposal(ctx, id, t(message));
    } catch (error) {
      if (error.signin) return ctx.signin?.();
      sayProposal(ctx, box, error);
    } finally {
      delete form.dataset.busy;
    }
  };
  ctx.main.querySelector("form[data-decide]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const note = String(new FormData(event.target).get("note") || "").trim();
    return send(event.target, ctx.main.querySelector("#proposal-status"), `${API}/${encodeURIComponent(id)}/decision`,
      { decision: event.submitter.value, note, revision: p.revision }, "docs.proposal.done");
  });
  ctx.main.querySelector("form[data-revise]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    return send(event.target, event.target.querySelector("[role=status]"), `${API}/${encodeURIComponent(id)}/revise`,
      { body: String(data.get("body") || ""), base_version: p.page_version, reason: String(data.get("reason") || "").trim() },
      "docs.proposal.sent");
  });
}

// For the Reception: the open proposals this person may decide on, as a short block.
export async function proposalsBlock({ t, json }) {
  let found;
  try {
    found = (await json(`${API}?to_decide=true`)).proposals;
  } catch (error) {
    if (error.signin) throw error;
    return "";
  }
  if (!found.length) return "";
  return `<section class="ds-card mvd-waits" aria-labelledby="reception-proposals"><h2 id="reception-proposals">${esc(t("docs.proposals.waiting", { count: found.length }))}</h2>
    <ul>${found.slice(0, 5).map((p) => `<li><a href="${href(p)}">${esc(t("docs.proposals.line", { who: p.author_name, title: p.title }))}</a></li>`).join("")}</ul>
    <p><a href="#/docs?view=proposals">${esc(t("docs.proposals.back"))}</a></p></section>`;
}
