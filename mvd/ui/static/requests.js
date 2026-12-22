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

export const loadRequest = async (json, id) => (await json(`${API}/requests/${encodeURIComponent(id)}`)).request;

function stateLine(ctx, r) {
  const { t } = ctx;
  const icon = { pending: "clock", approved: "circle-check" }[r.status] || "octagon-alert";
  const text = r.status === "pending"
    ? t("communication.request.pending", { who: r.person_name, when: formatDateTime(r.expires_at) })
    : r.status === "expired"
      ? t("communication.request.expired_on", { when: formatDateTime(r.expires_at) })
      : t("communication.request.decided", { status: t(`communication.request.${r.status}`), who: r.person_name, when: formatDateTime(r.decided_at) });
  return `<p class="ds-muted mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get(icon) || ""}</span> <span>${esc(text)}</span></p>`;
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
  const buttons = mine ? `<div class="mvd-form-actions">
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
    ${stateLine(ctx, r)}${r.note ? `<p class="mvd-conv-text">${esc(r.note)}</p>` : ""}
    ${buttons}<p role="status" data-said></p></div>`;
}

// Binds the buttons of every card under ``root``; ``after`` draws the page again.
export function bindRequests(ctx, root, after) {
  const { t, json } = ctx;
  for (const card of root.querySelectorAll("[data-request]")) {
    const buttons = [...card.querySelectorAll("[data-approve]")];
    for (const button of buttons) {
      button.addEventListener("click", async () => {
        const approve = button.dataset.approve === "1";
        for (const b of buttons) b.disabled = true;
        try {
          await json(`${API}/requests/${encodeURIComponent(card.dataset.request)}/decision`, {
            method: "POST",
            body: JSON.stringify({ approve, note: card.querySelector("[name=note]").value.trim() }),
          });
        } catch (error) {
          if (error.signin) return ctx.signin();
          for (const b of buttons) b.disabled = false;
          card.querySelector("[data-said]").textContent = t(error?.detail?.code === "strong_sign_in" ? "communication.request.strong"
            : error?.status === 202 ? "communication.error.waits" : "communication.request.failed");
          return;
        }
        // The answer is recorded; a page that does not redraw must not read as a failure.
        const said = t(approve ? "communication.request.approved" : "communication.request.refused");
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
