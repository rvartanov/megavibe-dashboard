// Approvals (ADR 0003 decision 7, plan step 0a): what waits for your yes, with the exact
// request as the server recorded it, and your own requests, which you can take back.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { actorName, agentShown, roleShown } from "/static/actor.js";
import { figurePage } from "/static/brand.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { showRequestRules } from "/static/requests.js";

const API = "/api/core/approvals";

function wanted() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("id") || "";
  return /^ap_[0-9a-f]{24}$/.test(id) ? id : "";
}

const when = (ctx, iso) => formatDateTime(iso);

// A request that fits on a few lines is open at once, and one for GitHub always: nobody should say yes to what they did not see.
const SHORT = 600;
const opened = (a, focus) => a.id === focus || a.summary.length <= SHORT || a.action.startsWith("security.github.");

// ``level``: the heading level; the Reception puts the cards one deeper.
export function approvalCard(ctx, a, { focus = "", level = 3, tag = "li" } = {}) {
  const { t } = ctx;
  return `<${tag} class="ds-card mvd-approval${a.id === focus ? " mvd-approval--focus" : ""}" id="${esc(a.id)}" data-approval="${esc(a.id)}">
    <h${level}>${esc(t("approvals.asks", { who: actorName(ctx, a.actor) }))}</h${level}>
    <p><strong>${esc(t(`action.${a.action}`))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
    <details ${opened(a, focus) ? "open" : ""}><summary>${esc(t("approvals.request"))}</summary><pre class="mvd-approval__request">${esc(a.summary)}</pre></details>
    <p class="ds-muted">${esc(t("approvals.times", { asked: when(ctx, a.created_at), ends: when(ctx, a.expires_at) }))}</p>
    <label class="ds-field"><span class="ds-label">${esc(t("approvals.reason"))}</span>
    <input class="ds-input" name="reason" maxlength="500" autocomplete="off"></label>
    <div class="mvd-form-actions">
      <button class="ds-btn ds-btn--primary" type="button" data-decide="approve">${esc(t("approvals.approve"))}</button>
      <button class="ds-btn" type="button" data-decide="reject">${esc(t("approvals.reject"))}</button>
    </div></${tag}>`;
}

function mineRow(ctx, a) {
  const { t } = ctx;
  return `<li class="ds-card" data-mine="${esc(a.id)}">
    <p><strong>${esc(t(`action.${a.action}`))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
    <p class="ds-muted">${esc(t("approvals.mine_since", { asked: when(ctx, a.created_at) }))}</p>
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-withdraw>${esc(t("approvals.withdraw"))}</button></div></li>`;
}

// The text for a decision that was not recorded; ``forbidden`` is what a plain 403 means here.
export function refusal(error, forbidden) {
  if (error?.detail?.code === "strong_sign_in") return "approvals.strong";
  return error.status === 403 ? forbidden : "approvals.failed";
}

// Binds the buttons under ``root``. ``after(said, card)`` runs when a decision is recorded,
// ``failed(error)`` when it is not (an ended session goes to ctx.signin).
export function bindApprovals(ctx, root, after, failed) {
  const { t, json } = ctx;
  for (const item of root.querySelectorAll("[data-approval]")) {
    for (const button of item.querySelectorAll("[data-decide]")) {
      button.addEventListener("click", async () => {
        const approve = button.dataset.decide === "approve";
        for (const b of item.querySelectorAll("button")) b.disabled = true;
        try {
          await json(`${API}/${encodeURIComponent(item.dataset.approval)}/decision`, {
            method: "POST",
            body: JSON.stringify({ approve, reason: item.querySelector("[name=reason]").value.trim() }),
          });
          await after(t(approve ? "approvals.approved" : "approvals.rejected"), item);
        } catch (error) {
          if (error.signin) return ctx.signin();
          for (const b of item.querySelectorAll("button")) b.disabled = false;
          failed(error);
        }
      });
    }
  }
}

export async function showApprovals(ctx) {
  const { main, t, json } = ctx;
  const focus = wanted();
  const found = await json(API);
  const toDecide = found.to_decide;
  const mine = found.mine.filter((a) => a.status === "pending");
  const missing = focus && !toDecide.some((a) => a.id === focus) && !mine.some((a) => a.id === focus);
  main.innerHTML = `<h1>${esc(t("approvals.title"))}</h1>
    <p id="approvals-status" role="status"></p>
    ${missing ? `<p class="ds-callout ds-callout--info">${esc(t("approvals.gone"))}</p>` : ""}
    <section aria-labelledby="approvals-decide"><h2 id="approvals-decide">${esc(t("approvals.to_decide"))}</h2>
    ${toDecide.length ? `<ul class="mvd-approvals">${toDecide.map((a) => approvalCard(ctx, a, { focus })).join("")}</ul>` : figurePage(`<p>${esc(t("approvals.none"))}</p>`)}</section>
    ${mine.length ? `<section aria-labelledby="approvals-mine"><h2 id="approvals-mine">${esc(t("approvals.mine"))}</h2>
    <ul class="mvd-approvals">${mine.map((a) => mineRow(ctx, a)).join("")}</ul></section>` : ""}
    <section aria-labelledby="standing-title" id="standing"></section>
    <section id="request-rules"></section>`;
  const say = (text) => { document.getElementById("approvals-status").textContent = text; };
  if (focus) document.getElementById(focus)?.scrollIntoView({ block: "start" });

  bindApprovals(ctx, main, async (said, item) => {
    item.remove();
    say(said);
  }, (error) => say(t(refusal(error, "approvals.fresh"))));
  for (const item of main.querySelectorAll("[data-mine]")) {
    item.querySelector("[data-withdraw]").addEventListener("click", async () => {
      try {
        await json(`${API}/${encodeURIComponent(item.dataset.mine)}/withdraw`, { method: "POST" });
        item.remove();
        say(t("approvals.withdrawn"));
      } catch (error) {
        if (error.signin) return; // the sign-in page is there already
        say(t("approvals.failed"));
      }
    });
  }
  await showStanding(ctx);
  await showRequestRules(ctx, document.getElementById("request-rules"));
}

// Standing orders (plan step 0b): a role may change roles and grants for you, reported
// afterwards. Given only in a fresh browser session; ended at any time.
const ORDERABLE = ["core.role.manage", "core.grant.manage"];

async function showStanding(ctx) {
  const { t, json } = ctx;
  const box = document.getElementById("standing");
  if (!box) return;
  let orders = [];
  let roles = [];
  let me = {};
  try {
    orders = await json("/api/core/standing-orders");
  } catch (error) {
    if (error.signin) throw error;
    box.remove();
    return;
  }
  // Without the role list nobody can pick a role for a new order, but the orders that are
  // live still show, each with its End button.
  try {
    [roles, me] = await Promise.all([json("/api/core/estate/roles"), json("/api/core/me")]);
  } catch (error) {
    if (error.signin) throw error;
  }
  const live = orders.filter((o) => o.live);
  const row = (o) => `<li class="ds-card" data-order="${esc(o.id)}">
    <p><strong>${esc(t("standing.agent_in_role", { agent: agentShown(o.agent_name), role: roleShown(o.role_name) }))}</strong>: ${esc(o.actions.map((a) => t(`action.${a}`)).join(", "))}</p>
    <p class="ds-muted">${esc(t("standing.until", { when: when(ctx, o.ends_at) }))}</p>
    <button type="button" class="ds-btn" data-end>${esc(t("standing.end"))}</button></li>`;
  // An order is pinned to one agent in one role: list each agent you connected that fills
  // a role now.
  const options = roles
    .filter((r) => r.active)
    .flatMap((r) => r.assignments
      .filter((a) => a.principal_kind === "agent" && a.connected_by === me.id && !a.ended_at
        && (!a.ends_at || new Date(a.ends_at) > new Date()))
      .map((a) => `<option value="${esc(a.id)}">${esc(t("standing.agent_in_role", { agent: agentShown(a.principal_name), role: roleShown(r.name) }))}</option>`))
    .join("");
  // What a person can do comes first; the limits stand in the form, where the order is given.
  box.innerHTML = `<h2 id="standing-title">${esc(t("standing.title"))}</h2>
    <p>${esc(t("standing.intro"))}</p>
    ${live.length ? `<ul class="mvd-approvals">${live.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("standing.none"))}</p>`}
    ${options ? `<button type="button" class="ds-btn" data-standing-open aria-expanded="false" aria-controls="standing-form">${esc(t("standing.new"))}</button>
    <form class="ds-stack" id="standing-form" data-standing hidden>
      <p class="ds-hint">${esc(t("standing.limits"))}</p>
      <label class="ds-field"><span class="ds-label">${esc(t("standing.role"))}</span><select class="ds-input" name="assignment" required>${options}</select></label>
      <fieldset><legend>${esc(t("standing.actions"))}</legend>
      ${ORDERABLE.map((a) => `<label class="ds-check"><input type="checkbox" name="action" value="${esc(a)}" checked> <span>${esc(t(`action.${a}`))}</span></label>`).join("")}
      </fieldset>
      <label class="ds-field"><span class="ds-label">${esc(t("standing.days"))}</span><input class="ds-input" name="days" type="number" min="1" max="90" value="30" required></label>
      <button class="ds-btn ds-btn--primary">${esc(t("standing.give"))}</button>
    </form>` : `<p class="ds-muted">${esc(t("standing.no_agent"))} <a href="#/who">${esc(t("standing.to_agents"))}</a></p>`}`;
  const open = box.querySelector("[data-standing-open]");
  open?.addEventListener("click", () => {
    const form = box.querySelector("[data-standing]");
    form.hidden = !form.hidden;
    open.setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) form.elements.assignment.focus();
  });
  const say = (text) => { document.getElementById("approvals-status").textContent = text; };
  for (const item of box.querySelectorAll("[data-order]")) {
    item.querySelector("[data-end]").addEventListener("click", async () => {
      try {
        await json(`/api/core/standing-orders/${encodeURIComponent(item.dataset.order)}/end`, { method: "POST" });
        say(t("standing.ended"));
        await showStanding(ctx);
      } catch (error) {
        if (error.signin) return; // the sign-in page is there already
        say(t("approvals.failed"));
      }
    });
  }
  box.querySelector("[data-standing]")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    const actions = data.getAll("action");
    if (!actions.length) return say(t("standing.pick"));
    try {
      await json("/api/core/standing-orders", {
        method: "POST",
        body: JSON.stringify({ assignment: data.get("assignment"), actions, days: Number(data.get("days")) }),
      });
      say(t("standing.given"));
      await showStanding(ctx);
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      if (error?.detail?.code === "strong_sign_in") return say(t("standing.strong"));
      say(t(error.status === 403 ? "approvals.fresh" : "standing.refused"));
    }
  });
}
