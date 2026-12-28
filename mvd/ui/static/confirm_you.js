// "Confirm that it is you": a sensitive step on a device that stayed signed in, or after a
// while, asks for the passkey right where the person is, instead of signing out and in.
// Plain ES module, no build step. Every text goes through t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";

const CODES = new Set(["strong_sign_in", "sign_in_again"]);
// The refusals of mvd/core/web.py that carry a sentence instead of a code.
const SENTENCES = ["managing passkeys needs a full browser session", "sign in with a passkey, your password"];

/** Whether an answer says that this step needs a new sign-in (and not a missing right). */
export function asksForYou(status, detail) {
  if (status !== 403) return false;
  if (typeof detail === "string") return SENTENCES.some((start) => detail.startsWith(start));
  return CODES.has(detail?.code);
}

/** The text for a passkey that did not confirm: somebody else's, or ``other`` for the rest. */
export const failedText = (error, other) => (error?.detail?.code === "other_person" ? "confirm_you.other_person" : other);

/** t: texts. passkey(remember, who): sign in with a passkey of ``who``. supported: whether this browser can.
 * Returns ask(remember, who), which gives "yes", "other" (another way to sign in) or "no". */
export function bindConfirmYou({ t, passkey, supported }) {
  let open = null; // one question at a time: whoever asks meanwhile gets the same answer
  function ask(remember, who) {
    open ||= question(remember, who).finally(() => { open = null; });
    return open;
  }
  function question(remember, who) {
    const before = document.activeElement;
    const box = document.createElement("dialog");
    box.className = "mvd-confirm-you ds-card";
    box.setAttribute("aria-labelledby", "confirm-you-title");
    box.innerHTML = `<h2 id="confirm-you-title">${esc(t("confirm_you.title"))}</h2>
      <p>${esc(t("confirm_you.why"))}</p><p role="alert"></p>
      <div class="mvd-form-actions">
      ${supported() ? `<button class="ds-btn ds-btn--primary" type="button" data-you="passkey">${esc(t("confirm_you.passkey"))}</button>` : ""}
      <button class="ds-btn" type="button" data-you="other">${esc(t("confirm_you.other"))}</button>
      <button class="ds-btn" type="button" data-you="no">${esc(t("confirm_you.cancel"))}</button></div>`;
    document.body.append(box);
    return new Promise((resolve) => {
      const done = (answer) => {
        box.close();
        box.remove();
        if (before?.isConnected) before.focus();
        resolve(answer);
      };
      // While the browser asks for the passkey the answer is not known yet: no way out then.
      let asking = false;
      const busy = (now) => {
        asking = now;
        for (const b of box.querySelectorAll("button")) b.disabled = now;
      };
      box.addEventListener("cancel", (event) => { event.preventDefault(); if (!asking) done("no"); });
      box.querySelector("[data-you=no]").addEventListener("click", () => done("no"));
      box.querySelector("[data-you=other]").addEventListener("click", () => done("other"));
      box.querySelector("[data-you=passkey]")?.addEventListener("click", async () => {
        busy(true);
        try {
          await passkey(remember, who);
          done("yes");
        } catch (error) {
          busy(false);
          box.querySelector("[role=alert]").textContent = t(failedText(error, "confirm_you.failed"));
        }
      });
      box.showModal();
    });
  }
  return { ask };
}
