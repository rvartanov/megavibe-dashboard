// Before somebody leaves a page with text that is not saved: one question, stay or go. For links
// and for Back and Forward; a tab that closes or loads again gets the browser's own question.
// A page that goes on by itself (after saving) is never asked. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";

let freely = false; // the page starts again whatever is on it
export const leaveFreely = () => { freely = true; };

// Every entry of this tab's history gets a number, so that a step back or forward is known by it
// and can be undone. An address put in the place of another keeps its number.
let here = 0;
let address = ""; // of the page that stands there
let replacing = false;
/** Goes to another address without leaving this one in the history. */
export function moveTo(address) {
  replacing = true;
  location.replace(address);
}

function number() {
  const known = history.state?.mvd;
  if (Number.isInteger(known)) here = known;
  else {
    if (!replacing) here += 1;
    history.replaceState({ mvd: here }, "");
  }
  replacing = false;
  address = location.hash;
}

function question(t) {
  const before = document.activeElement;
  const box = document.createElement("dialog");
  box.className = "mvd-confirm-you ds-card";
  box.setAttribute("aria-labelledby", "leave-title");
  box.setAttribute("aria-describedby", "leave-why");
  box.innerHTML = `<h2 id="leave-title">${esc(t("leave.title"))}</h2><p id="leave-why">${esc(t("leave.why"))}</p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" data-stay>${esc(t("leave.stay"))}</button>
    <button class="ds-btn" type="button" data-leave>${esc(t("leave.go"))}</button></div>`;
  document.body.append(box);
  return new Promise((resolve) => {
    const done = (go) => {
      box.remove();
      if (!go && before?.isConnected) before.focus();
      resolve(go);
    };
    box.addEventListener("cancel", (event) => { event.preventDefault(); done(false); });
    box.querySelector("[data-stay]").addEventListener("click", () => done(false));
    box.querySelector("[data-leave]").addEventListener("click", () => done(true));
    box.showModal();
  });
}

/** Text that is put back in a field after a new drawing counts as typed, like before it. */
export function typeAgain(field, text) {
  field.value = text;
  if (text) field.dispatchEvent(new Event("input", { bubbles: true }));
}

/** t: texts. unsaved(): whether the page holds text that would be gone. goesOn(): whether the page
    itself goes on now, after a step that worked. Returns a function that asks the question for
    something else that loses the text: resolves to whether that may go on. */
export function bindLeaving({ t, unsaved, goesOn }) {
  number();
  let asking = false;
  let undone = null; // called when the step that was not wanted yet is undone
  let allowed = false;

  // A step that ends at the same address changes no address, so undoing goes by the step itself.
  window.addEventListener("popstate", () => {
    if (!undone) return;
    // More steps were on their way: back again until this page is the one in the history.
    const to = history.state?.mvd;
    if (to === here) undone(); else history.go(Number.isInteger(to) ? here - to : -1);
  });

  // First of all listeners, so nothing on the page hears of a step that is undone.
  window.addEventListener("hashchange", (event) => {
    const to = history.state?.mvd;
    const known = Number.isInteger(to);
    if (undone) {
      event.stopImmediatePropagation();
      return;
    }
    // Left over from quick steps that are undone already: this page stands there as it was.
    // (Another address with the same number was put in its place: Safari keeps the number then.)
    if (event.isTrusted && to === here && location.hash === address) {
      event.stopImmediatePropagation();
      return;
    }
    // An entry without a number is new: a typed address, or the page that goes to another one.
    if (allowed || to === here || (!known && (replacing || goesOn())) || !unsaved()) {
      allowed = false;
      number();
      return;
    }
    event.stopImmediatePropagation();
    const back = new Promise((resolve) => { undone = resolve; }).then(() => { undone = null; });
    const wanted = location.hash;
    // Quick steps that end at this same address: a yes goes one step, so to another page.
    const steps = !known ? 1 : wanted === address ? Math.sign(to - here) : to - here;
    history.go(known ? here - to : -1);
    if (asking) return;
    asking = true;
    question(t).then(async (go) => {
      asking = false;
      await back;
      if (!go) return;
      allowed = true;
      // Several quick steps can end at the address where this page is: then nothing changes, and
      // the yes does not count for a later step.
      window.addEventListener("popstate", () => setTimeout(() => { allowed = false; }, 200), { once: true });
      if (known) history.go(steps); else location.hash = wanted;
    });
  }, { capture: true });

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest?.("a[href]");
    if (!link || link.target || link.hasAttribute("download")) return;
    const to = new URL(link.href);
    if (to.origin + to.pathname !== location.origin + location.pathname || !to.hash || to.hash === location.hash) return;
    if (!unsaved()) return;
    event.preventDefault();
    if (asking) return;
    asking = true;
    question(t).then((go) => {
      asking = false;
      if (!go) return;
      allowed = true;
      location.hash = to.hash;
    });
  });

  window.addEventListener("beforeunload", (event) => { if (!freely && unsaved()) event.preventDefault(); });

  return async () => {
    if (!unsaved()) return true;
    if (asking) return false;
    asking = true;
    const go = await question(t);
    asking = false;
    return go;
  };
}
