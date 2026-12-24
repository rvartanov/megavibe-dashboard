// Rights and roles given on the server under this person's name (mvd.core.given): shown in
// "Waiting for you" until they say that they gave them. The yes gives nothing new; what an agent
// reads about its right then says that a person decided it. Plain ES module, no build step. Every
// text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { rightRows } from "/static/access.js";
import { agentShown, roleShown } from "/static/actor.js";

const PAGES = { role: "#/roles", principal: "#/agents", group: "#/people" };

export function givenCard(ctx, g) {
  const { t } = ctx;
  const name = g.kind === "role" ? roleShown(g.name) : agentShown(g.name);
  const joined = g.filled.filter((f) => f.new).map((f) => agentShown(f.name));
  const holds = g.filled.map((f) => agentShown(f.name));
  const page = g.kind === "group" ? PAGES.group : `${PAGES[g.kind]}/${g.id}`;
  return `<div class="ds-card" data-given="${esc(g.holder)}" data-state="${esc(g.state)}">
    <p><strong>${esc(t(`waiting.given.${g.kind}`, { name }))}</strong></p>
    ${g.rights.length ? `<ul class="mvd-role__list">${rightRows(ctx, g.rights)}</ul>` : ""}
    ${joined.length ? `<p>${esc(t("waiting.given.joined", { names: joined.join(", ") }))}</p>` : ""}
    ${holds.length > joined.length ? `<p class="ds-muted">${esc(t("waiting.given.filled", { names: holds.join(", ") }))}</p>` : ""}
    <p class="ds-muted">${esc(t("waiting.given.hint"))} <a href="${esc(page)}">${esc(t("waiting.given.open", { name }))}</a></p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" data-given-yes>${esc(t("waiting.given.yes"))}</button></div></div>`;
}

export function bindGiven(ctx, root, after, failed) {
  for (const card of root.querySelectorAll("[data-given]")) {
    const button = card.querySelector("[data-given-yes]");
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await ctx.json("/api/core/given/confirm", {
          method: "POST",
          body: JSON.stringify({ holder: card.dataset.given, state: card.dataset.state }),
        });
        await after(ctx.t("waiting.given.done"));
      } catch (error) {
        if (error.signin) return ctx.signin();
        // What it says now is another thing to say yes to: read it again.
        if (error?.detail?.code === "given_changed") return after(ctx.t("waiting.given.changed"));
        button.disabled = false;
        failed(error);
      }
    });
  }
}
