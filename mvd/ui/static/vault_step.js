// What the pages of the vault share: the words for an error, the passkey question that a step may
// need, copying, and the fields of an item (mvd/security/details.py). Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatClock, formatDay } from "/static/ds/js/i18n.js";
import { failedText } from "/static/confirm_you.js";
import { WORDS } from "/static/vault_words.js";

export const API = "/api/security";
export const HIDE_AFTER_MS = 60_000;
// How often somebody came to a page of the vault; drawing it again is no visit.
export let visits = 0;
export const newVisit = () => { visits += 1; };
export const KINDS = ["login", "key", "file", "note"];
// The server's reason when the passkey sign-in is too old (mvd/security/web.py CONFIRM_AGAIN).
const CONFIRM_PREFIX = "seeing or changing a value needs a passkey sign-in";
const MOVE_ERRORS = ["same_place", "no_such_folder", "old_address", "moved_meanwhile", "too_many_exceptions", "move_widens", "a_person_accepts", "not_yours_to_give", "still_moving"];

export const needsPasskey = (error) =>
  error?.status === 403 && (error.detail?.code === "strong_sign_in" || (typeof error.detail === "string" && error.detail.startsWith(CONFIRM_PREFIX)));

export function errorText(ctx, error) {
  if (MOVE_ERRORS.includes(error?.detail?.code)) return ctx.t(`vault.move.error.${error.detail.code}`);
  if (["in_bin", "by_old_address", "folder_not_empty", "value_gone"].includes(error?.detail?.code)) return ctx.t(`vault.error.${error.detail.code}`);
  if (error?.detail?.code === "reserved_folder") return ctx.t("vault.reserved.explain");
  if (error?.detail?.code === "nothing_to_export") return ctx.t("vault.take.nothing");
  if (error?.detail?.code === "approval_required") return ctx.t("vault.error.approval_required");
  if (needsPasskey(error)) return ctx.t("vault.confirm.needed");
  return ctx.t(
    {
      400: "vault.error.invalid",
      403: "vault.error.forbidden",
      404: "vault.error.not_found",
      409: "vault.error.exists",
      429: "vault.error.too_many",
      503: "vault.error.unavailable",
    }[error?.status] || "vault.error.generic",
  );
}

// What the next page of the vault says once: not in the address, or a reload would say it again.
export const notice = { text: "" };

/** When a program read something: MVD keeps the hour, so a whole time would say too much. */
export const hourText = (ctx, at) => {
  const from = new Date(at);
  return ctx.t("vault.hour", { day: formatDay(from), from: formatClock(from), to: formatClock(new Date(from.getTime() + 3_600_000)) });
};

export const itemLink = (folder, name) => `#/vault?${new URLSearchParams({ folder, item: name })}`;

/** Where the passkey question stands when no step needs it. */
export const confirmTop = (ctx) => `<div class="mvd-vault-top">
    <div class="ds-callout ds-callout--info mvd-confirm" hidden>${ctx.icons.get("shield") || ""}<div class="ds-callout__body"><p>${esc(ctx.t("vault.confirm.needed"))}</p>
      <button class="ds-btn ds-btn--primary" type="button" data-confirm>${esc(ctx.t("vault.confirm.button"))}</button></div></div></div>`;

/** Run a step; when the passkey sign-in is too old, offer it and repeat the step after.
    `say(row, text)` tells how it went; `under(row)` is the place in a row for the question, so it
    shows where the person tapped and not only at the top of the page. */
export function passkeyStep(ctx, root, { say, under }) {
  const box = root.querySelector(".mvd-confirm");
  // The one step waiting for a confirmation, and the edit form it came from (if any).
  let retry = null;
  let retryForm = null;
  let retryRow = null;
  const visit = visits;
  const at = location.hash;
  let runs = 0;
  // The callout goes back to the top whenever it is not needed or its row is redrawn, so a
  // redraw never takes it out of the page.
  const drop = () => {
    retry = null;
    retryForm = null;
    retryRow = null;
    box.hidden = true;
    root.querySelector(".mvd-vault-top").append(box);
  };
  async function run(step, form = null, row = null) {
    const mine = ++runs;
    drop();
    say(row, "");
    try {
      await step();
      if (mine === runs) box.hidden = true;
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      // Only the last step gets the question: a late answer never puts another one in its place.
      if (needsPasskey(error) && ctx.passkey && mine === runs) {
        retry = step;
        retryForm = form;
        retryRow = row;
        if (row?.isConnected) under(row).append(box);
        box.hidden = false;
        box.querySelector("button").focus();
        say(null, "");  // the callout says it, once
        return;
      }
      say(row, errorText(ctx, error));
    }
  }
  // Something else was filled in: that waits for its own Save, the question for the old text goes.
  root.addEventListener("input", (event) => { if (retryForm?.contains(event.target)) drop(); });
  box.querySelector("[data-confirm]").addEventListener("click", async () => {
    const asked = retry;
    try {
      await ctx.passkey();
    } catch (error) {
      say(retryRow, ctx.t(failedText(error, "vault.confirm.failed")));
      return;
    }
    box.hidden = true;
    const step = retry;
    const form = retryForm;
    const row = retryRow;
    drop();
    // Never repeat a step whose page was left, or a write whose form was closed or emptied since.
    const there = step && step === asked && root.isConnected && visit === visits && location.hash === at && (!form || (form.isConnected && !form.hidden));
    say(row, ctx.t(there ? "vault.confirm.done" : "vault.confirm.stopped"));
    if (there) await run(step, form, row);
  });
  return { run, drop, box, waitsFor: (form) => retryForm === form };
}

/* Put a text that is still on its way on the clipboard. Safari only allows that when the
    clipboard is asked at the tap itself, so it gets the promise. */
async function copyLater(text, still) {
  if (window.ClipboardItem && navigator.clipboard?.write) {
    const blob = text.then((found) => new Blob([found], { type: "text/plain" }));
    blob.catch(() => null);
    try {
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
      return;
    } catch {
      await text;  // its own error says more than the clipboard's
    }
  }
  const found = await text;
  still();
  await navigator.clipboard.writeText(found);
}

// The last tap on a Copy, anywhere in the vault: a slower answer to an earlier one never replaces it.
let copies = 0;

/** Copy a text that the page has. */
export async function copyText(text) {
  copies += 1;
  await navigator.clipboard.writeText(text);
}

/** Copy what ``read`` asks the server for, as a step of the page; ``tell`` says how it went. */
export async function copyStep(ctx, read, tell, failed = "vault.item.copy_failed") {
  const mine = ++copies;
  const still = () => { if (mine !== copies) throw new Error("something else was copied since"); };
  const found = async () => {
    const text = await read();
    still();
    return text;
  };
  try {
    await copyLater(found(), still);
    tell(ctx.t("vault.copied"));
  } catch (error) {
    if (error.status || error.signin) throw error;
    tell(ctx.t(failed));
  }
}

// -- the fields of an item ---------------------------------------------------------------------

export function detailFields(ctx, facts = {}) {
  const { t } = ctx;
  const line = (name, max, type = "text") => `<label class="ds-field"${name === "user" && facts.kind !== "login" ? " hidden" : ""} data-field="${name}"><span class="ds-label">${esc(t(`vault.detail.${name}`))}</span>
    <input class="ds-input" name="${name}" type="${type}" maxlength="${max}" value="${esc(facts[name] || "")}" autocomplete="off" autocapitalize="none" spellcheck="false">${["address", "about"].includes(name) ? `<span class="ds-hint">${esc(t(`vault.detail.${name}_hint`))}</span>` : ""}</label>`;
  return `<label class="ds-field"><span class="ds-label">${esc(t("vault.detail.kind"))}</span>
    <select class="ds-select" name="kind"><option value="">${esc(t("vault.kind_of.none"))}</option>${KINDS.map((k) => `<option value="${k}"${facts.kind === k ? " selected" : ""}>${esc(t(`vault.kind_of.${k}`))}</option>`).join("")}</select></label>
    ${line("user", 256)}${line("address", 512)}${line("about", 500)}${line("expires", 10, "date")}`;
}

export function bindFields(form) {
  const user = form.querySelector("[data-field=user]");
  form.elements.kind.addEventListener("change", () => {
    user.hidden = form.elements.kind.value !== "login";
  });
}

/** What the person changed, as the server wants it; empty when nothing did. */
export function changedFields(form, facts = {}) {
  const found = {};
  for (const name of ["kind", "user", "address", "about", "expires"]) {
    const value = name === "user" && form.elements.kind.value !== "login" ? "" : form.elements[name].value.trim();
    if (value !== (facts[name] || "")) found[name] = value;
  }
  if (found.user) found.kind = "login";  // a user name goes with its kind
  return found;
}

/** Say which field the server refused, and go there. */
export function refused(ctx, form, error) {
  const why = String(error.detail?.message || error.detail || "");
  const name = ["address", "expires", "notes", "about", "user", "kind"].find((one) => why.includes(one));
  for (const field of form.elements) field.removeAttribute("aria-invalid");
  const field = form.elements[name];
  if (!field) return ctx.t("vault.item.invalid");
  field.setAttribute("aria-invalid", "true");
  field.focus();
  return ctx.t(name === "address" ? "vault.item.invalid_address" : "vault.item.invalid_field", { field: ctx.t(`vault.detail.${name}`) });
}

// Without letters and digits that look alike; 24 of these 57 are about 140 bits.
const LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789";
function makePassword(length = 24) {
  const found = [];
  while (found.length < length) {
    for (const byte of crypto.getRandomValues(new Uint8Array(length))) {
      // Bytes past the last whole round would favour the first letters.
      if (byte < 256 - (256 % LETTERS.length) && found.length < length) found.push(LETTERS[byte % LETTERS.length]);
    }
  }
  return found.join("");
}
// For a password that has to be typed: seven of the 2048 words are 77 bits.
function makeWords(count = 7) {
  // 2048 fits a whole number of times in 65536, so no word is favoured.
  return Array.from(crypto.getRandomValues(new Uint16Array(count)), (n) => WORDS[n % WORDS.length]).join("-");
}
/** Fill in a new password, of the kind that the pressed button stands for. */
export function fillPassword(field, button) {
  field.value = button.hasAttribute("data-make-words") ? makeWords() : makePassword();
  field.dispatchEvent(new Event("input", { bubbles: true }));
}
export const MAKES = "[data-make], [data-make-words]";
export const makeButtons = (ctx) => ["make", "make-words"].map((one) => `<button class="ds-btn" type="button" data-${one}>${esc(ctx.t(`vault.${one.replace("-", "_")}`))}</button>`).join("");
