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

const CLOSED_TEXT = { elsewhere: "communication.request.closed.elsewhere", withdrawn: "communication.request.closed.withdrawn" };

// How a request ended, in one line; of a question also what the person answered.
export function outcomeText(ctx, r) {
  const { t } = ctx;
  if (r.status in CLOSED_TEXT) {
    return t(CLOSED_TEXT[r.status], { who: r.asker_name, when: formatDateTime(r.closed_at), note: r.closed_note });
  }
  if (r.status === "expired") return t("communication.request.expired_on", { when: formatDateTime(r.expires_at) });
  const status = r.status !== "answered" ? t(`communication.request.${r.status}`)
    : r.choice === null ? t("communication.request.answered") : t("communication.request.chose", { label: r.options[r.choice].label });
  return t("communication.request.decided", { status, who: r.person_name, when: formatDateTime(r.decided_at) });
}

// Where the question was asked as well. The server takes only https addresses.
function sourceLink(ctx, r, main) {
  if (!r.source?.startsWith("https://")) return "";
  if (!URL.canParse(r.source)) return "";
  const host = new URL(r.source).hostname;
  return `<a class="ds-btn${main ? " ds-btn--primary" : ""}" href="${esc(r.source)}" target="_blank" rel="noopener noreferrer">${esc(ctx.t(main ? "communication.request.answer_at" : "communication.request.open_at", { host }))}</a>`;
}

function optionButtons(ctx, r) {
  return `<div class="mvd-options">${r.options.map((o, i) => `<button class="mvd-option${i === r.recommended ? " mvd-option--advised" : ""}" type="button" data-choice="${i}">
      <span><strong data-label>${esc(o.label)}</strong>${i === r.recommended ? ` <span class="ds-status ds-status--info">${esc(ctx.t("communication.request.advised"))}</span>` : ""}</span>
      ${o.effect ? `<span class="ds-muted">${esc(o.effect)}</span>` : ""}</button>`).join("")}</div>`;
}

const optionList = (r) => `<ul>${r.options.map((o) => `<li><strong>${esc(o.label)}</strong>${o.effect ? ` <span class="ds-muted">${esc(o.effect)}</span>` : ""}</li>`).join("")}</ul>`;

function stateLine(ctx, r) {
  const { t } = ctx;
  if (r.rule && !r.returned_at) {
    return `<p class="ds-muted mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("circle-check") || ""}</span> <span>${esc(t("communication.request.by_rule", { who: r.person_name, when: formatDateTime(r.decided_at) }))}</span></p>`;
  }
  const icon = { pending: "clock", approved: "circle-check", answered: "circle-check", elsewhere: "circle-check" }[r.status] || "octagon-alert";
  const text = r.status in CLOSED_TEXT || r.status === "answered" ? outcomeText(ctx, r) : r.status === "pending"
    ? t("communication.request.pending", { who: r.person_name, when: formatDateTime(r.expires_at) })
    : r.status === "expired"
      ? t("communication.request.expired_on", { when: formatDateTime(r.expires_at) })
      : t("communication.request.decided", { status: t(`communication.request.${r.status}`), who: r.person_name, when: formatDateTime(r.decided_at) });
  return `<p class="ds-muted mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get(icon) || ""}</span> <span>${esc(text)}</span></p>`;
}

// "Do not ask again": goes with Approve, for exactly this text, asker, worker and kind. A request
// with a reason or a source is always asked, so there is nothing to choose.
function standingChoice(ctx, r) {
  const { t } = ctx;
  if (!COVERED.includes(r.kind) || r.reason || r.source) return "";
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
  const conversation = open ? `<a class="ds-btn" href="#/conversations?c=${esc(r.conversation)}&amp;r=${esc(r.id)}">${esc(t("communication.request.open"))}</a>` : "";
  const link = `${r.answer_at_source ? "" : sourceLink(ctx, r, false)}${conversation}`;
  const field = (label, hint) => `<label class="ds-field"><span class="ds-label">${esc(t(label))}</span>
      <textarea class="ds-textarea" name="note" rows="2" maxlength="2000" aria-describedby="${esc(r.id)}-hint"></textarea>
      <span class="ds-hint" id="${esc(r.id)}-hint">${esc(t(hint))}</span></label>`;
  const row = (html) => (html ? `<div class="mvd-form-actions">${html}</div>` : "");
  let buttons = row(link);
  if (mine && r.answer_at_source) buttons = `${r.options ? optionList(r) : ""}<p>${esc(t("communication.request.only_there"))}</p>${row(`${sourceLink(ctx, r, true)}${link}`)}`;
  else if (mine && r.options) {
    buttons = `${optionButtons(ctx, r)}<details><summary>${esc(t("communication.request.own"))}</summary>${field("communication.request.own_label", "communication.request.own_hint")}
      <button class="ds-btn" type="button" data-own>${esc(t("communication.request.own_send"))}</button></details>${row(link)}`;
  } else if (mine) {
    buttons = `${standingChoice(ctx, r)}${row(`
      <button class="ds-btn ds-btn--primary" type="button" data-approve="1" aria-describedby="${esc(r.id)}-title">${esc(t("communication.request.approve"))}</button>
      <button class="ds-btn" type="button" data-approve="0" aria-describedby="${esc(r.id)}-title">${esc(t("communication.request.refuse"))}</button>${link}`)}
    <details><summary>${esc(t("communication.request.note_add"))}</summary>${field("communication.request.note", "communication.request.note_hint")}</details>`;
  }
  return `<div class="ds-card mvd-request${r.id === focus ? " mvd-approval--focus" : ""}" role="group" aria-labelledby="${esc(r.id)}-title" data-request="${esc(r.id)}">
    ${title}
    ${r.reason ? `<p>${esc(t("communication.request.reason", { why: r.reason }))}</p>` : ""}
    <p class="mvd-conv-text">${esc(r.action)}</p>
    <p class="mvd-request__line">${mark}<span>${kind} · ${esc(t("communication.request.done_by", { who: r.worker_name }))}</span></p>
    ${r.returned_at ? `<p class="mvd-request__line"><span class="mvd-state" aria-hidden="true">${ctx.icons.get("triangle-alert") || ""}</span> <span>${esc(t("communication.request.returned_by", { who: r.worker_name, why: r.returned_note }))}</span></p>` : ""}
    ${stateLine(ctx, r)}${r.note ? `<p class="mvd-conv-text">${esc(r.note)}</p>` : ""}
    ${buttons}<p role="status" data-said></p></div>`;
}

// Answers that wait a moment before they go, so a slip can be taken back; ``send`` makes one go
// now. Leaving the page or the app sends them.
const held = new Set();
const sendHeld = () => { for (const one of [...held]) one.send(); };
window.addEventListener("pagehide", sendHeld);
window.addEventListener("hashchange", sendHeld);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") sendHeld(); });

// Whether an answer on this card is on its way; then the card stays as it is.
export const answering = (card) => Boolean(card.querySelector("[data-request][data-busy]") || card.matches("[data-busy]"));

// Shows what was answered with Undo for ``ms``; resolves to false when it is taken back.
function hold(ctx, card, said, ms) {
  const { t } = ctx;
  const line = card.querySelector("[data-said]");
  return new Promise((resolve) => {
    const one = { send: () => end(true) };
    const timer = setTimeout(() => end(true), ms);
    function end(goes) {
      clearTimeout(timer);
      if (!held.delete(one)) return;
      line.textContent = goes ? t("communication.request.sending") : "";
      resolve(goes);
    }
    held.add(one);
    line.innerHTML = `${esc(said)} <button class="ds-btn" type="button" data-undo>${esc(t("communication.request.undo"))}</button>`;
    line.querySelector("[data-undo]").addEventListener("click", () => end(false));
    line.querySelector("[data-undo]").focus({ preventScroll: true });
  });
}

// Binds the buttons of every card under ``root``; ``after(said, card)`` follows a decision.
// ``wait()``: how long an answer can be taken back before it goes, asked at the tap.
export function bindRequests(ctx, root, after, { wait = () => 0 } = {}) {
  const { t, json } = ctx;
  for (const card of root.querySelectorAll("[data-request]")) {
    const buttons = [...card.querySelectorAll("[data-approve], [data-choice], [data-own]")];
    const note = () => card.querySelector("[name=note]")?.value.trim() || "";
    // The button says it too, so a tick in a closed section never goes along unseen.
    const tick = card.querySelector("[data-standing]");
    const yes = buttons.find((b) => b.dataset.approve === "1");
    tick?.addEventListener("change", () => {
      yes.textContent = t(tick.checked ? "communication.rule.approve" : "communication.request.approve");
    });
    const answer = async (body, said, button) => {
      const free = (on) => {
        for (const b of buttons) b.disabled = !on;
        if (on) delete card.dataset.busy;
        else card.dataset.busy = "1";
      };
      free(false);
      const ms = wait();
      if (ms && !(await hold(ctx, card, said, ms))) {
        free(true);
        button.focus({ preventScroll: true });
        return;
      }
      try {
        await json(`${API}/requests/${encodeURIComponent(card.dataset.request)}/decision`, {
          method: "POST",
          body: JSON.stringify(body),
          keepalive: true,
        });
      } catch (error) {
        free(true);
        if (error.signin) {
          card.querySelector("[data-said]").textContent = "";
          return ctx.signin();
        }
        button.focus({ preventScroll: true });
        const code = error?.detail?.code;
        card.querySelector("[data-said]").textContent = t(code === "strong_sign_in" ? "communication.request.strong"
          : error?.status === 202 ? "communication.error.waits"
            : code === "old_page" ? "communication.request.old_page"
              : error?.status === 409 ? "communication.request.done_already" : "communication.request.failed");
        return;
      }
      // The answer is recorded; a page that does not redraw must not read as a failure.
      card.querySelector("[data-said]").textContent = said;
      await after(said, card).catch((error) => { if (error.signin) ctx.signin(); });
    };
    for (const button of buttons) {
      button.addEventListener("click", () => {
        if (button.dataset.choice !== undefined) {
          const label = button.querySelector("[data-label]").textContent;
          return answer({ choice: Number(button.dataset.choice), note: note() }, t("communication.request.chose", { label }), button);
        }
        if (button.dataset.own !== undefined) {
          const field = card.querySelector("[name=note]");
          field.required = true;
          if (!note()) field.value = "";
          if (!field.reportValidity()) return undefined;
          return answer({ note: note() }, t("communication.request.answered"), button);
        }
        const approve = button.dataset.approve === "1";
        const standing = approve && card.querySelector("[name=standing]")?.checked;
        const perDay = card.querySelector("[name=per_day]");
        if (standing) {
          // What goes with the yes is in view when the yes is given.
          perDay.closest("details").open = true;
          if (!perDay.reportValidity()) return undefined;
        }
        const body = { approve, note: note() };
        if (standing) {
          body.standing = {
            days: Number(card.querySelector("[name=days]").value),
            per_day: Number(perDay.value),
          };
        }
        return answer(body, t(standing ? "communication.rule.given" : approve ? "communication.request.approved" : "communication.request.refused"), button);
      });
    }
  }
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
    <details><summary>${esc(t("communication.rule.more"))}</summary><p>${esc(t("communication.rule.more_text"))}</p></details>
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
        if (error.signin) return; // the sign-in page is there already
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
