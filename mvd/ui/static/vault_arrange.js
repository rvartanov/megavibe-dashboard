// Arranging the vault by role on the Vault page (ADR 0012, ADR 0026): MVD proposes a place per group
// of items, a person confirms at most ten at a time. It can stop at any moment: what moved has its
// place, and the rest is proposed again. Plain ES module; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { send } from "/static/access.js";
import { eachOf } from "/static/vault_bin.js";
import { API, itemLink } from "/static/vault_step.js";

const AT_ONCE = 10;
const NEEDS = ["security.secret.move", "core.role.read"];

export const arrangePart = (ctx, may) => NEEDS.every(may)
  ? `<details class="mvd-mon-more" data-arrange><summary>${esc(ctx.t("vault.arrange.title"))}</summary><div aria-live="polite"></div></details>` : "";

function groupTitle({ t }, { to, readers, items }) {
  const count = items.length;
  if (to) return t("vault.arrange.to", { place: to.split("/").join(" / "), count });
  if (!readers.length) return t("vault.arrange.unread", { count });
  const some = readers.filter(Boolean);
  return t("vault.arrange.read_by", { names: [...some, ...(some.length < readers.length ? [t("vault.select.somebody")] : [])].join(", "), count });
}

function groupPart(ctx, group, index) {
  const { t } = ctx;
  const now = group.items.slice(0, AT_ONCE);
  const more = group.items.length - now.length;
  const row = (one, at) => `<li><label class="ds-check"><input type="checkbox" data-at="${at}"${group.to ? " checked" : ""}> <span><span class="ds-muted">${esc(one.folder)} /</span> <strong>${esc(one.name)}</strong>${one.to_name === one.name ? "" : ` <span class="ds-muted">${esc(t("vault.arrange.renamed", { name: one.to_name }))}</span>`}</span></label>
    <a href="${esc(itemLink(one.folder, one.name))}" aria-label="${esc(`${t("vault.arrange.open")}: ${one.name}`)}">${esc(t("vault.arrange.open"))}</a></li>`;
  return `<details class="mvd-mon-more" data-group="${index}"><summary>${esc(groupTitle(ctx, group))}</summary><form class="mvd-route-form">
    <ul class="mvd-arrange">${now.map(row).join("")}</ul>${more ? `<p class="ds-muted">${esc(t("vault.arrange.more", { count: more }))}</p>` : ""}
    <label class="ds-field"><span class="ds-label">${esc(t("vault.move.folder"))}</span>
    <input class="ds-input" name="to" required maxlength="128" value="${esc(group.to || "")}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("vault.arrange.hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.arrange.go"))}</button></div>
    <div class="mvd-route__body"><span class="mvd-item__status" role="status"></span></div></form></details>`;
}

/** ``page`` as for choosing items (vault_bin.js). */
export function bindArrange(ctx, root, page) {
  const { t } = ctx;
  const box = root.querySelector("[data-arrange]");
  if (!box) return;
  const body = box.querySelector("div");
  let asked = 0; // opened again meanwhile: only the last answer counts
  box.addEventListener("toggle", async (event) => {
    if (!box.open || event.target !== box) return;
    const mine = ++asked;
    let found;
    try {
      found = await ctx.json(`${API}/arrange`);
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      if (mine === asked) body.innerHTML = `<p role="alert">${esc(page.errorText(error))}</p>`;
      return;
    }
    if (mine !== asked) return;
    page.clear(); // the passkey question may stand in what goes now
    const { groups, arranged, days } = found;
    body.innerHTML = groups.length
      ? `<p>${esc(t("vault.arrange.intro", { days }))}</p><p class="ds-muted">${esc(t("vault.arrange.arranged", { count: arranged }))}</p>${groups.map((g, i) => groupPart(ctx, g, i)).join("")}`
      : `<p>${esc(t("vault.arrange.done"))}</p>`;
    for (const part of body.querySelectorAll("[data-group]")) bindGroup(part, groups[Number(part.dataset.group)]);
  });

  function bindGroup(part, group) {
    const form = part.querySelector("form");
    const go = form.querySelector("[type=submit]");
    const status = form.querySelector("[role=status]");
    let round = null; // goes on where the passkey question stopped it
    form.addEventListener("input", () => { round = null; page.clear(); status.textContent = ""; });
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const to = form.elements.to.value.trim();
      const items = [...form.querySelectorAll("[data-at]:checked")].map((one) => group.items[Number(one.dataset.at)]);
      if (!items.length) {
        status.textContent = t("vault.select.none");
        return;
      }
      const doing = round ||= eachOf(items, ({ folder, name, to_name }) => send(ctx, `${API}/secrets/move`, "POST", { folder, name, to_folder: to, to_name, keep_out: true }), page.stops);
      go.disabled = true;
      page.run(async () => {
        if (!page.folders.includes(to)) {
          await send(ctx, `${API}/folders`, "POST", { name: to });
          page.folders.push(to);
        }
        const { done, failed } = await doing();
        round = null;
        const text = [
          done.length ? t("vault.select.moved", { count: done.length, folder: to }) : "",
          failed.length ? t("vault.select.some_failed", { count: failed.length, names: failed.map((f) => f.item.name).join(", "), why: page.errorText(failed[0].error) }) : "",
        ].filter(Boolean).join(" ");
        await page.redraw(text);
        // On to the next group.
        const again = document.querySelector("[data-arrange]");
        if (again) again.open = true;
      }, form).finally(() => { go.disabled = false; });
    });
  }
}
