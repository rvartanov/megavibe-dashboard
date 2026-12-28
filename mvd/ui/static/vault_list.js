// The items of the vault in one list, the first thing on the Vault page (ADR 0026): it narrows
// while somebody types, and Copy stands on the row. Only names and details are here; a value is
// asked for at the tap and goes to the clipboard, never on the page. Plain ES module; every text
// goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";
import { quietIcon } from "/static/access.js";
import { API, copyStep, itemLink } from "/static/vault_step.js";

const fold = (text) => text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

// What was typed last, so coming back from an item gives the same list: only while MVD is open, and
// only for who typed it.
let typed = { who: "", text: "" };
// The last tap on Copy: a slower answer to an earlier one never replaces what it copied.
let copies = 0;

function itemRow(ctx, one, index) {
  const { t } = ctx;
  const today = new Date().toLocaleDateString("sv");  // YYYY-MM-DD, here
  const ended = one.expires && one.expires < today ? ` <strong>${esc(t("vault.items.ended", { when: formatDay(one.expires, "UTC") }))}</strong>` : "";
  const facts = [one.kind ? t(`vault.kind_of.${one.kind}`) : "", one.user, one.about].filter(Boolean).join(" · ");
  const copy = one.read ? `<span class="mvd-route__actions"><button class="ds-btn" type="button" data-copy-item="${index}" aria-label="${esc(`${t("vault.copy")}: ${one.folder} / ${one.name}`)}">${esc(t("vault.copy"))}</button></span>` : "";
  return `<li class="mvd-route mvd-item" data-folder="${esc(one.folder)}" data-name="${esc(one.name)}">
    <span class="mvd-route__body"><a class="mvd-item__name mvd-item__link" href="${esc(itemLink(one.folder, one.name))}">${quietIcon(ctx, "key-round", t("vault.item"))} <strong>${esc(one.name)}</strong></a>
      ${facts || ended ? `<span>${esc(facts)}${ended}</span>` : ""}<span class="ds-muted">${esc(one.folder.split("/").join(" / "))}</span>
      <span class="mvd-item__status" role="status"></span></span>${copy}</li>`;
}

/** ``add`` is the form for a new item: finding comes first, then adding. */
export function listPart(ctx, items, add, who) {
  const { t } = ctx;
  if (typed.who !== who) typed = { who, text: "" };
  if (!items.length) return `${add}<p class="ds-muted">${esc(t("vault.items.empty"))}</p>`;
  return `<div class="mvd-vault-search" role="search"><label class="ds-field"><span class="ds-label">${esc(t("vault.items.find"))}</span>
      <input class="ds-input" name="q" type="search" maxlength="128" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(typed.text)}"><span class="ds-hint">${esc(t("vault.items.find_hint"))}</span></label></div>${add}
    <p class="ds-muted" role="status" data-list-count></p>
    <ul class="mvd-routes" data-list aria-label="${esc(t("vault.items"))}">${items.map((one, index) => itemRow(ctx, one, index)).join("")}</ul>`;
}

/** ``run`` is the guarded step of the page, which asks for the passkey, and ``clear`` drops that
    question; ``say`` puts a text at a row. */
export function bindList(ctx, root, items, { run, clear, say }) {
  const list = root.querySelector("[data-list]");
  if (!list) return;
  const field = root.querySelector(".mvd-vault-search [name=q]");
  const count = root.querySelector("[data-list-count]");
  const rows = [...list.children];
  const words = items.map((one) => fold([one.name, one.folder, one.user, one.address, one.about, one.kind ? ctx.t(`vault.kind_of.${one.kind}`) : ""].join("\n")));
  const narrow = () => {
    typed.text = field.value;
    const wanted = fold(typed.text).split(/\s+/).filter(Boolean);
    let shown = 0;
    rows.forEach((row, i) => {
      row.hidden = !wanted.every((word) => words[i].includes(word));
      if (!row.hidden) shown += 1;
    });
    count.textContent = shown ? ctx.t("vault.items.count", { shown, count: rows.length }) : ctx.t("vault.items.none");
  };
  field.addEventListener("input", () => {
    clear();  // the passkey question may stand in a row that goes now
    narrow();
  });
  narrow();
  list.addEventListener("click", (event) => {
    const button = event.target.closest("[data-copy-item]");
    if (!button) return;
    const { folder, name } = items[Number(button.dataset.copyItem)];
    const row = button.closest("li");
    const read = async () => {
      const mine = ++copies;
      const { value } = await ctx.json(`${API}/secrets/read`, { method: "POST", body: JSON.stringify({ folder, name }) });
      if (mine !== copies) throw new Error("another item was copied since");
      return value;
    };
    run(() => copyStep(ctx, read, (text) => say(row, text), "vault.items.copy_failed"), row);
  });
}
