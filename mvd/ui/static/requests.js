// Requests on a person's behalf (ADR 0019): the card in a conversation and on the Reception,
// with Approve, Refuse and a note. Only the person a request is for sees the buttons, and the
// server decides who that is. What an agent wrote is data: every interpolation goes through
// esc(), every text through ctx.t. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const API = "/api/communication";
const REQUEST_ID = /^rq_[0-9a-f]{16}$/;
export const REQUEST_ICONS = ["clock", "circle-check", "octagon-alert", "triangle-alert"];

export function requestFromHash() {
  const id = new URLSearchParams(location.hash.split("?")[1] || "").get("r") || "";
  return REQUEST_ID.test(id) ? id : "";
}

// What a standing permission may cover (the server and the store check it too).
const COVERED = ["work", "publish", "on_name"];

export const loadRequest = async (json, id) => (await json(`${API}/requests/${encodeURIComponent(id)}`)).request;

function stateLine(ctx, r) {
  const { t } = ctx;
  if (r.rule && !r.returned_at) {
    return `<p class="ds-muted mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("circle-check") || ""}</span> <span>${esc(t("communication.request.by_rule", { who: r.person_name, when: formatDateTime(r.decided_at) }))}</span></p>`;
  }
  const icon = { pending: "clock", approved: "circle-check" }[r.status] || "octagon-alert";
  const text = r.status === "pending"
    ? t("communication.request.pending", { who: r.person_name, when: formatDateTime(r.expires_at) })
    : r.status === "expired"
      ? t("communication.request.expired_on", { when: formatDateTime(r.expires_at) })
      : t("communication.request.decided", { status: t(`communication.request.${r.status}`), who: r.person_name, when: formatDateTime(r.decided_at) });
  return `<p class="ds-muted mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get(icon) || ""}</span> <span>${esc(text)}</span></p>`;
}

// "Do not ask again": goes with Approve, for exactly this text, asker, worker and kind.
function standingChoice(ctx, r) {
  const { t } = ctx;
  if (!COVERED.includes(r.kind)) return "";
  const id = esc(r.id);
  return `<details><summary>${esc(t("communication.rule.add"))}</summary>
      <label class="ds-check"><input type="checkbox" name="standing" data-standing aria-describedby="${id}-rule"> <span>${esc(t("communication.rule.tick"))}</span></label>
      <p class="ds-hint" id="${id}-rule">${esc(t("communication.rule.hint"))}</p>
      <label class="ds-field"><span class="ds-label">${esc(t("communication.rule.days"))}</span>
        <select class="ds-select" name="days">${[30, 90, 365].map((n) => `<option value="${n}"${n === 90 ? " selected" : ""}>${esc(t("communication.rule.days_n", { count: n }))}</option>`).join("")}</select></label>
      <label class="ds-field"><span class="ds-label">${esc(t("communication.rule.per_day"))}</span>
        <input class="ds-input" type="number" name="per_day" required min="1" max="100" value="10" inputmode="numeric"></label></details>`;
}

// ``me``: the signed-in person's id. ``open``: also a link to the conversation (Reception).
export function requestCard(ctx, r, { me, focus = "", open = false, level = 3 }) {
  const { t } = ctx;
  const mine = r.person === me && r.status === "pending";
  const asker = r.asker_role ? `${r.asker_name} (${r.asker_role})` : r.asker_name;
  const kind = esc(t(`communication.request.kind.${r.kind}`));
  const mark = r.kind === "work" ? "" : `<span class="mvd-state" aria-hidden="true">${ctx.icons.get("triangle-alert") || ""}</span> `;
  const title = `<h${level} id="${esc(r.id)}-title">${esc(t("communication.request.asks", { who: asker, summary: r.summary }))}</h${level}>`;
  const link = open ? `<a class="ds-btn" href="#/conversations?c=${esc(r.conversation)}&amp;r=${esc(r.id)}">${esc(t("communication.request.open"))}</a>` : "";
  const buttons = mine ? `${standingChoice(ctx, r)}<div class="mvd-form-actions">
      <button class="ds-btn ds-btn--primary" type="button" data-approve="1" aria-describedby="${esc(r.id)}-title">${esc(t("communication.request.approve"))}</button>
      <button class="ds-btn" type="button" data-approve="0" aria-describedby="${esc(r.id)}-title">${esc(t("communication.request.refuse"))}</button>${link}</div>
    <details><summary>${esc(t("communication.request.note_add"))}</summary>
      <label class="ds-field"><span class="ds-label">${esc(t("communication.request.note"))}</span>
      <textarea class="ds-textarea" name="note" rows="2" maxlength="2000" aria-describedby="${esc(r.id)}-hint"></textarea>
      <span class="ds-hint" id="${esc(r.id)}-hint">${esc(t("communication.request.note_hint"))}</span></label></details>` : link;
  return `<div class="ds-card mvd-request${r.id === focus ? " mvd-approval--focus" : ""}" role="group" aria-labelledby="${esc(r.id)}-title" data-request="${esc(r.id)}">
    ${title}
    <p class="mvd-conv-text">${esc(r.action)}</p>
    <p class="mvd-request__line">${mark}<span>${kind} · ${esc(t("communication.request.done_by", { who: r.worker_name }))}</span></p>
    ${r.returned_at ? `<p class="mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("triangle-alert") || ""}</span> <span>${esc(t("communication.request.returned_by", { who: r.worker_name, why: r.returned_note }))}</span></p>` : ""}
    ${stateLine(ctx, r)}${r.note ? `<p class="mvd-conv-text">${esc(r.note)}</p>` : ""}
    ${buttons}<p role="status" data-said></p></div>`;
}

// Binds the buttons of every card under ``root``; ``after`` draws the page again.
export function bindRequests(ctx, root, after) {
  const { t, json } = ctx;
  for (const card of root.querySelectorAll("[data-request]")) {
    const buttons = [...card.querySelectorAll("[data-approve]")];
    // The button says it too, so a tick in a closed section never goes along unseen.
    const tick = card.querySelector("[data-standing]");
    const yes = buttons.find((b) => b.dataset.approve === "1");
    tick?.addEventListener("change", () => {
      yes.textContent = t(tick.checked ? "communication.rule.approve" : "communication.request.approve");
    });
    for (const button of buttons) {
      button.addEventListener("click", async () => {
        const approve = button.dataset.approve === "1";
        const standing = approve && card.querySelector("[name=standing]")?.checked;
        const perDay = card.querySelector("[name=per_day]");
        if (standing) {
          // What goes with the yes is in view when the yes is given.
          perDay.closest("details").open = true;
          if (!perDay.reportValidity()) return;
        }
        const answer = { approve, note: card.querySelector("[name=note]").value.trim() };
        if (standing) {
          answer.standing = {
            days: Number(card.querySelector("[name=days]").value),
            per_day: Number(perDay.value),
          };
        }
        for (const b of buttons) b.disabled = true;
        try {
          await json(`${API}/requests/${encodeURIComponent(card.dataset.request)}/decision`, {
            method: "POST",
            body: JSON.stringify(answer),
          });
        } catch (error) {
          if (error.signin) return ctx.signin();
          for (const b of buttons) b.disabled = false;
          card.querySelector("[data-said]").textContent = t(error?.detail?.code === "strong_sign_in" ? "communication.request.strong"
            : error?.status === 202 ? "communication.error.waits" : "communication.request.failed");
          return;
        }
        // The answer is recorded; a page that does not redraw must not read as a failure.
        const said = t(standing ? "communication.rule.given" : approve ? "communication.request.approved" : "communication.request.refused");
        card.querySelector("[data-said]").textContent = said;
        await after(said).catch((error) => { if (error.signin) ctx.signin(); });
      });
    }
  }
}

// For the Reception: what waits for this person, decided right there in one tap.
export async function requestsBlock(ctx) {
  const { t, json } = ctx;
  let found;
  let me;
  try {
    [me, { requests: found }] = await Promise.all([json("/api/core/me"), json(`${API}/requests?state=pending&for_me=true`)]);
  } catch (error) {
    if (error.signin) throw error;
    return "";
  }
  if (!found.length) return "";
  await Promise.all(REQUEST_ICONS.map(ctx.loadIcon));
  return `<section class="mvd-waits" aria-labelledby="reception-requests"><h2 id="reception-requests">${esc(t("communication.request.waiting", { count: found.length }))}</h2>
    <div class="mvd-approvals">${found.slice(0, 5).map((r) => requestCard(ctx, r, { me: me.id, open: true })).join("")}</div>
    ${found.length > 5 ? `<p><a href="#/conversations">${esc(t("communication.back"))}</a></p>` : ""}</section>`;
}

// For the Approvals page: the person's standing permissions, with Pause and End.
export async function showRequestRules(ctx, box) {
  const { t, json } = ctx;
  let rules;
  try {
    ({ rules } = await json(`${API}/request-rules`));
  } catch (error) {
    if (error.signin) throw error;
    box.innerHTML = `<h2>${esc(t("communication.rule.title"))}</h2><p role="status">${esc(t("communication.rule.failed"))}</p>`;
    return;
  }
  const row = (r) => `<li class="ds-card" data-rule="${esc(r.id)}">
    <p><strong>${esc(t("communication.rule.what", { asker: r.asker_name, worker: r.worker_name, summary: r.summary }))}</strong></p>
    <p class="mvd-conv-text">${esc(r.action)}</p>
    <p>${esc(t(`communication.request.kind.${r.kind}`))}</p>
    <p class="ds-muted">${esc(t("communication.rule.in", { title: r.title }))} · ${esc(t("communication.rule.until", { when: formatDateTime(r.ends_at), count: r.per_day }))}</p>
    <p class="ds-muted">${esc(r.used ? t("communication.rule.used", { count: r.used, when: formatDateTime(r.last_used_at) }) : t("communication.rule.unused"))}${r.paused_at ? ` · ${esc(t("communication.rule.paused"))}` : ""}</p>
    <div class="mvd-form-actions"><button type="button" class="ds-btn" data-change="${r.paused_at ? "resume" : "pause"}">${esc(t(r.paused_at ? "communication.rule.resume" : "communication.rule.pause"))}</button>
    <button type="button" class="ds-btn" data-change="end">${esc(t("communication.rule.end"))}</button></div></li>`;
  box.innerHTML = `<h2>${esc(t("communication.rule.title"))}</h2>
    <p>${esc(t("communication.rule.about"))}</p>
    ${rules.length ? `<ul class="mvd-approvals">${rules.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("communication.rule.none"))}</p>`}
    <p role="status" tabindex="-1" data-rules-said></p>`;
  for (const button of box.querySelectorAll("[data-change]")) {
    button.addEventListener("click", async () => {
      const change = button.dataset.change;
      button.disabled = true;
      let said = t(`communication.rule.said.${change}`);
      try {
        await json(`${API}/request-rules/${encodeURIComponent(button.closest("[data-rule]").dataset.rule)}/${change}`, { method: "POST" });
        await showRequestRules(ctx, box);
      } catch (error) {
        if (error.signin) return location.reload();
        button.disabled = false;
        said = t(error?.detail?.code === "strong_sign_in" ? "communication.request.strong" : "communication.request.failed");
      }
      const line = box.querySelector("[data-rules-said]");
      if (line) {
        line.textContent = said;
        line.focus();
      }
    });
  }
}

// For the Reception: what the person's standing permissions approved since they last looked.
// It comes from the requests themselves and stays until the person says so.
export async function usedRulesBlock(ctx) {
  const { t, json } = ctx;
  let unseen;
  try {
    ({ unseen } = await json(`${API}/request-rules`));
  } catch (error) {
    if (error.signin) throw error;
    // Say so: an empty place would read as "nothing happened".
    return `<p role="status">${esc(t("communication.rule.failed"))}</p>`;
  }
  if (!unseen.length) return "";
  // One line per permission, so a busy one does not push another out of view.
  const row = (r) => `<li><a href="#/conversations?c=${esc(r.conversation)}&amp;r=${esc(r.id)}">${esc(r.asker_name)}: ${esc(r.summary)}</a>
    <span class="ds-muted">${esc(formatDateTime(r.created_at))}${r.uses > 1 ? ` · ${esc(t("communication.rule.times", { count: r.uses }))}` : ""}</span></li>`;
  const count = unseen.reduce((sum, r) => sum + r.uses, 0);
  return `<section class="mvd-waits" aria-labelledby="reception-used" data-used-rules="${esc(unseen[0].created_at)}"><h2 id="reception-used">${esc(t("communication.rule.unseen", { count }))}</h2>
    <ul>${unseen.map(row).join("")}</ul>
    <div class="mvd-form-actions"><button type="button" class="ds-btn" data-rules-seen>${esc(t("communication.rule.seen"))}</button><a class="ds-btn" href="#/approvals">${esc(t("communication.rule.manage"))}</a></div>
    <p role="status" data-used-said></p></section>`;
}

export function bindUsedRules(ctx, root) {
  const { t, json } = ctx;
  const block = root.querySelector("[data-used-rules]");
  block?.querySelector("[data-rules-seen]").addEventListener("click", async () => {
    try {
      await json(`${API}/request-rules/seen`, { method: "POST", body: JSON.stringify({ upto: block.dataset.usedRules }) });
      block.remove();
    } catch (error) {
      if (error.signin) return ctx.signin();
      block.querySelector("[data-used-said]").textContent = t(error?.detail?.code === "strong_sign_in" ? "communication.request.strong" : "communication.request.failed");
    }
  });
}
