// An open page after an update of MVD: it still runs the old scripts, and what those send may no
// longer fit. So it loads itself again, but never while something would be lost: then it says
// so, with a button. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";

const KEY = "mvd.reloaded_for";
// The release these scripts come from: it is in their address (mvd/ui/pages.py).
const MINE = new URL(import.meta.url).pathname.match(/\/v-([0-9a-f]+)\//)?.[1] ?? "";

let steps = false;
/** A step was sent: its outcome (a key shown once, an answer) stays until the next page. */
export const stepTaken = () => { steps = true; };
export const pageLeft = () => { steps = false; };

function changed(field) {
  if (field.type === "checkbox" || field.type === "radio") return field.checked !== field.defaultChecked;
  if (field instanceof HTMLSelectElement) {
    const start = Math.max(0, [...field.options].findIndex((o) => o.defaultSelected));
    return field.selectedIndex >= 0 && field.selectedIndex !== start;
  }
  if (field.type === "file") return field.files.length > 0;
  return !["hidden", "submit", "button"].includes(field.type) && field.value !== field.defaultValue;
}

/** Whether loading the page again would lose something: a field that was changed, a step that
 * is on its way, an open question. */
const inUse = () => steps
  || Boolean(document.querySelector("[data-busy], dialog[open]"))
  || [...document.querySelectorAll("input, textarea, select")].some(changed);

/** Hears at every look which release MVD runs. */
export function keepRelease({ t, box }) {
  let said = "";
  return (running) => {
    if (!running || !MINE || running === MINE) return;
    // Once for a release: a browser that keeps the old page would go round for ever.
    if (sessionStorage.getItem(KEY) !== running && !inUse()) {
      sessionStorage.setItem(KEY, running);
      location.reload();
      return;
    }
    if (said === running) return;
    said = running;
    box.innerHTML = `<div class="ds-callout ds-callout--info"><div class="ds-callout__body"><p>${esc(t("release.updated"))}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button">${esc(t("release.open_again"))}</button></div></div></div>`;
    box.querySelector("button").addEventListener("click", () => location.reload());
  };
}
