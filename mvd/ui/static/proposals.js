// Proposals (ADR 0003): what an agent would like to be done, decided by a person or by the one
// filling the Concierge role. Shown on the Concierge page and on the Reception. Plain ES module,
// no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { actorName } from "/static/actor.js";
import { formatDay } from "/static/ds/js/i18n.js";

export function proposalRow(ctx, p, tag = "li") {
  const scope = p.scope ? ` <span class="ds-muted">${esc(p.scope)}</span>` : "";
  return `<${tag} class="ds-card mvd-proposal" data-proposal="${esc(p.id)}">
    <p><strong>${esc(p.summary || p.action)}</strong><br><code>${esc(p.action)}</code>${scope}</p>
    ${p.reason ? `<p>${esc(p.reason)}</p>` : ""}
    <p class="ds-muted">${esc(ctx.t("concierge.page.proposal_by", { who: actorName(ctx, p.actor), date: formatDay(p.created_at) }))}</p>
    <div class="mvd-form-actions">
      <button class="ds-btn ds-btn--primary" type="button" data-decide="approve">${esc(ctx.t("concierge.page.approve"))}</button>
      <button class="ds-btn" type="button" data-decide="reject">${esc(ctx.t("concierge.page.reject"))}</button>
    </div></${tag}>`;
}

// Binds the buttons under ``root``. ``after(said, card)`` runs when a decision is recorded,
// ``failed(error)`` when it is not (an ended session goes to ctx.signin).
export function bindProposals(ctx, root, after, failed) {
  for (const card of root.querySelectorAll("[data-proposal]")) {
    const buttons = [...card.querySelectorAll("[data-decide]")];
    for (const button of buttons) {
      button.addEventListener("click", async () => {
        const decision = button.dataset.decide;
        for (const b of buttons) b.disabled = true;
        try {
          await ctx.json(`/api/core/proposals/${encodeURIComponent(card.dataset.proposal)}/decision`, {
            method: "POST",
            body: JSON.stringify({ decision }),
          });
          await after(ctx.t(decision === "approve" ? "concierge.page.approved" : "concierge.page.rejected"), card);
        } catch (error) {
          if (error.signin) return ctx.signin();
          for (const b of buttons) b.disabled = false;
          failed(error);
        }
      });
    }
  }
}
