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

/** Shows the next ``count`` rows, or all when only a few more would stay behind, and says which. */
function showRows(t, later, count) {
  const list = later.previousElementSibling;
  const under = later.nextElementSibling;
  const button = under.querySelector("[data-more-rows]");
  const left = later.children.length;
  const next = [...later.children].slice(0, left <= count + PART / 5 ? left : count);
  list.append(...next);
  shown.set(keyOf(button.dataset.moreRows), list.children.length);
  if (later.children.length) button.textContent = words(t, later.children.length);
  else {
    under.remove();
    later.remove();
  }
  return next;
}

/** A link can lead to one row: that one is shown, with all before it. */
export function showRow(t, row) {
  const later = row?.closest("[data-later]");
  if (later) showRows(t, later, [...later.children].findIndex((x) => x.contains(row)) + 1);
}

/** The buttons of every list in ``main``. */
export function bindLongLists(main, t) {
  main.addEventListener("click", (event) => {
    const button = event.target.closest("[data-more-rows]");
    if (!button) return;
    const next = showRows(t, button.parentElement.previousElementSibling, PART);
    // On with the first new row, for the keyboard and for who listens.
    const first = next[0].querySelector("a, button, summary") || next[0];
    if (first === next[0]) first.tabIndex = -1;
    first.focus({ preventScroll: true });
  });
}
