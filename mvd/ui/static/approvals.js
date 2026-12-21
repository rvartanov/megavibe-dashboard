// Approvals (ADR 0003 decision 7, plan step 0a): what waits for your yes, with the exact
// request as the server recorded it, and your own requests, which you can take back.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const API = "/api/core/approvals";

function wanted() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("id") || "";
  return /^ap_[0-9a-f]{24}$/.test(id) ? id : "";
}

const when = (ctx, iso) => formatDateTime(iso);

function card(ctx, a, focus) {
  const { t } = ctx;
  return `<li class="ds-card mvd-approval${a.id === focus ? " mvd-approval--focus" : ""}" id="${esc(a.id)}" data-approval="${esc(a.id)}">
    <h3>${esc(t("approvals.asks", { who: a.actor }))}</h3>
    <p><strong>${esc(t(`action.${a.action}`))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
    <details ${a.id === focus ? "open" : ""}><summary>${esc(t("approvals.request"))}</summary><pre class="mvd-approval__request">${esc(a.summary)}</pre></details>
    <p class="ds-muted">${esc(t("approvals.times", { asked: when(ctx, a.created_at), ends: when(ctx, a.expires_at) }))}</p>
    <label class="ds-field"><span class="ds-label">${esc(t("approvals.reason"))}</span>
    <input class="ds-input" name="reason" maxlength="500" autocomplete="off"></label>
    <div class="mvd-form-actions">
      <button class="ds-btn ds-btn--primary" type="button" data-decide="approve">${esc(t("approvals.approve"))}</button>
      <button class="ds-btn" type="button" data-decide="reject">${esc(t("approvals.reject"))}</button>
    </div></li>`;
}

function mineRow(ctx, a) {
  const { t } = ctx;
  return `<li class="ds-card" data-mine="${esc(a.id)}">
    <p><strong>${esc(t(`action.${a.action}`))}</strong>${a.scope ? ` <span class="ds-muted">${esc(a.scope)}</span>` : ""}</p>
    <p class="ds-muted">${esc(t("approvals.mine_since", { asked: when(ctx, a.created_at) }))}</p>
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-withdraw>${esc(t("approvals.withdraw"))}</button></div></li>`;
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
    ${toDecide.length ? `<ul class="mvd-approvals">${toDecide.map((a) => card(ctx, a, focus)).join("")}</ul>` : `<p>${esc(t("approvals.none"))}</p>`}</section>
    ${mine.length ? `<section aria-labelledby="approvals-mine"><h2 id="approvals-mine">${esc(t("approvals.mine"))}</h2>
    <ul class="mvd-approvals">${mine.map((a) => mineRow(ctx, a)).join("")}</ul></section>` : ""}`;
  const say = (text) => { document.getElementById("approvals-status").textContent = text; };
  if (focus) document.getElementById(focus)?.scrollIntoView({ block: "start" });

  for (const item of main.querySelectorAll("[data-approval]")) {
    for (const button of item.querySelectorAll("[data-decide]")) {
      button.addEventListener("click", async () => {
        const approve = button.dataset.decide === "approve";
        for (const b of item.querySelectorAll("button")) b.disabled = true;
        try {
          await json(`${API}/${encodeURIComponent(item.dataset.approval)}/decision`, {
            method: "POST",
            body: JSON.stringify({ approve, reason: item.querySelector("[name=reason]").value.trim() }),
          });
          item.remove();
          say(t(approve ? "approvals.approved" : "approvals.rejected"));
        } catch (error) {
          // A listener is not awaited by the router: reload into the sign-in screen.
          if (error.signin) return location.reload();
          for (const b of item.querySelectorAll("button")) b.disabled = false;
          say(t(error.status === 403 ? "approvals.fresh" : "approvals.failed"));
        }
      });
    }
  }
  for (const item of main.querySelectorAll("[data-mine]")) {
    item.querySelector("[data-withdraw]").addEventListener("click", async () => {
      try {
        await json(`${API}/${encodeURIComponent(item.dataset.mine)}/withdraw`, { method: "POST" });
        item.remove();
        say(t("approvals.withdrawn"));
      } catch (error) {
        // A listener is not awaited by the router: reload into the sign-in screen.
        if (error.signin) return location.reload();
        say(t("approvals.failed"));
      }
    });
  }
}

// For the Reception: the open approvals for this person, as a short block with a link.
export async function approvalsBlock(ctx) {
  const { t, json } = ctx;
  let found;
  try {
    found = (await json(API)).to_decide;
  } catch (error) {
    if (error.signin) throw error;
    return "";
  }
  if (!found.length) return "";
  return `<section class="ds-card mvd-waits" aria-labelledby="reception-approvals"><h2 id="reception-approvals">${esc(t("approvals.waiting", { count: found.length }))}</h2>
    <ul>${found.slice(0, 5).map((a) => `<li><a href="#/approvals?id=${esc(a.id)}">${esc(t("approvals.line", { who: a.actor, what: t(`action.${a.action}`) }))}</a></li>`).join("")}</ul>
    <p><a href="#/approvals">${esc(t("approvals.all"))}</a></p></section>`;
}
