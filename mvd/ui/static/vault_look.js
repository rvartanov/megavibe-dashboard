// "Look at these" on the Vault page (ADR 0026): what ended or ends soon, what is old, what no
// program reads, and which items hold the same value. It loads when it is opened, and comparing
// values takes a tap and a passkey. Plain ES module; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { API, itemLink } from "/static/vault_step.js";

const GROUPS = ["expired", "soon", "old", "unused"];

export const lookPart = (ctx) => `<details class="mvd-mon-more" data-look><summary>${esc(ctx.t("vault.look.title"))}</summary><div aria-live="polite"></div>
  <div data-same><p>${esc(ctx.t("vault.look.same_text"))}</p><button class="ds-btn" type="button">${esc(ctx.t("vault.look.same"))}</button>
  <span class="mvd-item__status" role="status"></span><div data-found></div></div>${["weak", "leaked"].map((one) => checkPart(ctx, one)).join("")}</details>`;

const checkPart = ({ t }, one) => `<div data-check="${one}"><p>${esc(t(`vault.look.${one}_text`))}</p><button class="ds-btn" type="button">${esc(t(`vault.look.${one}`))}</button>
  <span class="mvd-item__status" role="status"></span><div data-found></div></div>`;

const link = ({ folder, name }) => `<a href="${esc(itemLink(folder, name))}"><span class="ds-muted">${esc(folder)} /</span> <strong>${esc(name)}</strong></a>`;

function fact({ t }, why, one) {
  if (why === "expired") return t("vault.look.ended", { when: formatDay(one.expires) });
  if (why === "soon") return t("vault.look.ends", { when: formatDay(one.expires) });
  return t(one.exact ? "vault.look.since" : "vault.look.at_least", { when: formatDay(one.changed) });
}

function listPart(ctx, { items, days, since }) {
  const { t } = ctx;
  const groups = GROUPS.map((why) => [why, items.filter((one) => one.why.includes(why))]).filter(([, list]) => list.length);
  const parts = groups.map(([why, list]) => `<details class="mvd-mon-more" data-why="${why}"><summary>${esc(t(`vault.look.${why}`, { count: list.length, days }))}</summary>
    ${why === "unused" ? `<p>${esc(t("vault.look.unused_text", { days }))}</p>` : ""}
    <ul class="mvd-routes">${list.map((one) => `<li class="mvd-route" data-name="${esc(one.name)}"><span class="mvd-route__body">${link(one)}<span class="ds-muted">${esc(fact(ctx, why, one))}</span></span></li>`).join("")}</ul></details>`);
  return `<p>${esc(t(groups.length ? "vault.look.intro" : "vault.look.none"))}</p>${parts.join("")}<p class="ds-muted">${esc(t("vault.look.recorded", { when: formatDay(since) }))}</p>`;
}

function samePart({ t }, { groups, compared }) {
  if (!groups.length) return `<p>${esc(t("vault.look.same_none", { count: compared }))}</p>`;
  return `<p>${esc(t("vault.look.same_found", { count: compared }))}</p><ul class="mvd-routes">${groups.map((group) => `<li class="mvd-route"><ul>${group.map((one) => `<li>${link(one)}</li>`).join("")}</ul></li>`).join("")}</ul>`;
}

function foundPart({ t }, one, { items, checked, missed = 0, skipped = 0 }) {
  const list = items.map((item) => `<li class="mvd-route" data-name="${esc(item.name)}"><span class="mvd-route__body">${link(item)}${item.why ? `<span class="ds-muted">${esc(t(`vault.look.why.${item.why}`))}</span>` : ""}</span></li>`);
  // With no answer at all "none is in a leak" would be untrue.
  const said = checked ? t(`vault.look.${one}_${items.length ? "found" : "none"}`, { count: checked }) : missed ? "" : t("vault.look.checked_none");
  return (said ? `<p>${esc(said)}</p>` : "")
    + (list.length ? `<ul class="mvd-routes">${list.join("")}</ul>` : "")
    + (missed ? `<p role="alert">${esc(t("vault.look.leaked_missed", { count: missed }))}</p>` : "")
    + (skipped ? `<p class="ds-muted">${esc(t("vault.look.skipped", { count: skipped }))}</p>` : "");
}

/** ``run`` is the guarded step of the page, which asks for the passkey. */
export function bindLook(ctx, root, { run, errorText }) {
  const box = root.querySelector("[data-look]");
  const list = box.querySelector("div");
  const same = box.querySelector("[data-same]");
  let asked = 0;  // opened again meanwhile: only the last answer counts
  box.addEventListener("toggle", async () => {
    if (!box.open) return;
    const mine = ++asked;
    try {
      const found = await ctx.json(`${API}/look`);
      if (mine === asked) list.innerHTML = listPart(ctx, found);
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      if (mine !== asked) return;
      list.innerHTML = `<p role="alert">${esc(errorText(error))}</p>`;
    }
  });
  same.querySelector("button").addEventListener("click", () => run(async () => {
    const place = same.querySelector("[data-found]");
    place.replaceChildren();  // never an older answer under a new error
    const found = await ctx.json(`${API}/look/same`, { method: "POST" });
    place.innerHTML = samePart(ctx, found);
    same.querySelector("[role=status]").textContent = ctx.t("vault.look.same_done");
  }, same));
  for (const part of box.querySelectorAll("[data-check]")) {
    const one = part.dataset.check;
    part.querySelector("button").addEventListener("click", () => run(async () => {
      const place = part.querySelector("[data-found]");
      const status = part.querySelector("[role=status]");
      place.replaceChildren();
      status.textContent = ctx.t(`vault.look.${one}_busy`);
      try {
        const found = await ctx.json(`${API}/look/${one}`, { method: "POST" });
        place.innerHTML = foundPart(ctx, one, found);
        status.textContent = found.checked ? ctx.t(`vault.look.${one}_done`) : "";
      } catch (error) {
        status.textContent = "";
        if (error.detail?.code !== "already_checking") throw error;
        status.textContent = ctx.t("vault.look.leaked_running");
      }
    }, part));
  }
}
