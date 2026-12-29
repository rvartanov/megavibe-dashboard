// Before somebody leaves a page with text that is not saved: one question, stay or go. For links
// and for Back and Forward; a tab that closes or loads again gets the browser's own question.
// A page that goes on by itself (after saving) is never asked. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";

let freely = false; // the page starts again whatever is on it
export const leaveFreely = () => { freely = true; };

// Every entry of this tab's history gets a number, so that a step back or forward is known by it
// and can be undone. An address put in the place of another keeps its number.
let here = 0;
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

/** t: texts. unsaved(): whether the page holds text that would be gone. */
export function bindLeaving({ t, unsaved }) {
  number();
  let asking = false;
  let undone = null; // called when the step that was not wanted yet is undone
  let allowed = false;

  // First of all listeners, so nothing on the page hears of a step that is undone.
  window.addEventListener("hashchange", (event) => {
    if (undone) {
      event.stopImmediatePropagation();
      undone();
      return;
    }
    const to = history.state?.mvd;
    if (allowed || !Number.isInteger(to) || to === here || !unsaved()) {
      allowed = false;
      number();
      return;
    }
    event.stopImmediatePropagation();
    const back = new Promise((resolve) => { undone = resolve; }).then(() => { undone = null; });
    history.go(here - to);
    if (asking) return;
    asking = true;
    const steps = to - here;
    question(t).then(async (go) => {
      asking = false;
      await back;
      if (!go) return;
      allowed = true;
      history.go(steps);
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
      if (go) location.hash = to.hash;
    });
  });

  window.addEventListener("beforeunload", (event) => { if (!freely && unsaved()) event.preventDefault(); });
}
