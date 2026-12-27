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

const groupPart = (ctx, group, index) => `<details class="mvd-mon-more" data-group="${index}"><summary>${esc(groupTitle(ctx, group))}</summary><form class="mvd-route-form">
    <fieldset class="mvd-arrange__fields"><legend class="ds-visually-hidden">${esc(groupTitle(ctx, group))}</legend><ul class="mvd-arrange"></ul>
    <div class="mvd-form-actions" data-more hidden><button class="ds-btn" type="button">${esc(ctx.t("vault.arrange.next"))}</button><span class="ds-muted"></span></div>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.move.folder"))}</span>
    <input class="ds-input" name="to" required maxlength="128" value="${esc(group.to || "")}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(ctx.t("vault.arrange.hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.arrange.go"))}</button></div></fieldset>
    <div class="mvd-route__body"><span class="mvd-item__status" role="status"></span></div></form></details>`;

// The name there can be changed where it has to: when it differs, and after a move that was refused.
function itemRow(ctx, group, one, at) {
  const { t } = ctx;
  const several = one.roles.length > 1 ? ` <span class="ds-muted">${esc(t("vault.arrange.for", { roles: one.roles.join(", ") }))}</span>` : "";
  return `<li data-at="${at}"><label class="ds-check"><input type="checkbox"${group.to ? " checked" : ""}> <span><span class="ds-muted">${esc(one.folder)} /</span> <strong>${esc(one.name)}</strong>${several}</span></label>
    <a href="${esc(itemLink(one.folder, one.name))}" aria-label="${esc(`${t("vault.arrange.open")}: ${one.name}`)}">${esc(t("vault.arrange.open"))}</a>
    <label class="ds-field" data-rename${one.to_name === one.name ? " hidden" : ""}><span class="ds-label">${esc(t("vault.move.name"))}</span>
    <input class="ds-input" name="to_name" required maxlength="128" value="${esc(one.to_name)}" autocomplete="off" autocapitalize="none" spellcheck="false" aria-label="${esc(`${t("vault.move.name")}: ${one.name}`)}"></label></li>`;
}

/** ``page`` as for choosing items (vault_bin.js). */
export function bindArrange(ctx, root, page) {
  const { t } = ctx;
  const box = root.querySelector("[data-arrange]");
  if (!box) return;
  const body = box.querySelector("div");
  const fields = () => body.querySelectorAll(".mvd-arrange__fields");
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
    const list = form.querySelector("ul");
    const more = form.querySelector("[data-more]");
    const status = form.querySelector("[role=status]");
    const left = [...group.items];
    let from = 0;
    let round = null; // goes on where the passkey question stopped it

    const draw = () => {
      if (from >= left.length) from = 0;
      list.innerHTML = left.slice(from, from + AT_ONCE).map((one, i) => itemRow(ctx, group, one, from + i)).join("");
      more.hidden = left.length <= AT_ONCE;
      more.querySelector("span").textContent = t("vault.arrange.shown", { from: from + 1, to: Math.min(left.length, from + AT_ONCE), count: left.length });
    };
    const changed = () => { round = null; page.clear(); status.textContent = ""; };
    draw();
    more.querySelector("button").addEventListener("click", () => {
      changed();
      from += AT_ONCE;
      draw();
      list.querySelector("input").focus();
    });
    form.addEventListener("input", changed);

    form.addEventListener("submit", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const to = form.elements.to.value.trim();
      const rows = [...list.children].filter((row) => row.querySelector("[type=checkbox]").checked);
      if (!rows.length) {
        status.textContent = t("vault.select.none");
        return;
      }
      const chosen = rows.map((row) => ({ row, ...left[Number(row.dataset.at)], to_name: row.querySelector("[name=to_name]").value.trim() }));
      const doing = eachOf(chosen, async ({ row, folder, name, to_name }) => {
        await send(ctx, `${API}/secrets/move`, "POST", { folder, name, to_folder: to, to_name, keep_out: true, still_here: true });
        row.remove(); // what moved is never sent again
      }, page.stops);
      round = doing;
      page.run(async () => {
        if (round !== doing) return; // something else was chosen since
        // Nothing can be changed or started while this runs, so what moves is what is shown.
        for (const one of fields()) one.disabled = true;
        try {
          if (!page.folders.includes(to)) {
            try {
              await send(ctx, `${API}/folders`, "POST", { name: to });
            } catch (error) {
              if (error.detail !== "the folder exists") throw error;
            }
            page.folders.push(to);
          }
          const { done, failed } = await doing();
          round = null;
          const moved = done.length ? t("vault.select.moved", { count: done.length, folder: to }) : "";
          if (failed.length) {
            // These stay, with the name to change.
            for (const { item } of failed) item.row.querySelector("[data-rename]").hidden = false;
            status.textContent = [moved, t("vault.select.some_failed", { count: failed.length, names: failed.map((f) => f.item.name).join(", "), why: page.errorText(failed[0].error) })].filter(Boolean).join(" ");
            return;
          }
          await page.redraw(moved);
          // On to the next group.
          const again = document.querySelector("[data-arrange]");
          if (again) again.open = true;
        } finally {
          for (const one of fields()) one.disabled = false;
        }
      }, form);
    });
  }
}
