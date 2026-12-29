// A long list in parts: the first rows, and a button for the next ones. Everything was read
// already, so the button asks MVD nothing. The later rows are on the page, hidden, so what a page
// binds to its rows holds for them too. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";

const PART = 50;
// How many rows a list showed, by address and name: drawn again or come back to, it is as it was.
const shown = new Map();
const keyOf = (name) => `${location.hash} ${name}`;

const words = (t, left) => t("list.more", { count: Math.min(PART, left), left });

/** rows: the <li> of each row. name: which list of the page this is. A few rows more than one
 * part are shown at once: a button for three rows helps nobody. */
export function longList(t, name, rows) {
  const most = shown.get(keyOf(name)) || PART;
  const open = rows.length <= most + PART / 5 ? rows.length : most;
  const later = rows.slice(open);
  return `<ul class="mvd-routes">${rows.slice(0, open).join("")}</ul>${later.length
    ? `<ul data-later hidden>${later.join("")}</ul><p><button class="ds-btn" type="button" data-more-rows="${esc(name)}">${esc(words(t, later.length))}</button></p>` : ""}`;
}

/** The buttons of every list in ``main``. */
export function bindLongLists(main, t) {
  main.addEventListener("click", (event) => {
    const button = event.target.closest("[data-more-rows]");
    if (!button) return;
    const later = button.parentElement.previousElementSibling;
    const list = later.previousElementSibling;
    const left = later.children.length;
    const next = [...later.children].slice(0, left <= PART + PART / 5 ? left : PART);
    list.append(...next);
    shown.set(keyOf(button.dataset.moreRows), list.children.length);
    // On with the first new row, for the keyboard and for who listens.
    const first = next[0].querySelector("a, button, summary") || next[0];
    if (first === next[0]) first.tabIndex = -1;
    first.focus({ preventScroll: true });
    if (later.children.length) button.textContent = words(t, later.children.length);
    else {
      button.parentElement.remove();
      later.remove();
    }
  });
}
