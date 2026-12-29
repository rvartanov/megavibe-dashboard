// The messages of an open conversation, kept up to date in place: a row that did not change
// stays the element it is, with its focus and what was typed in it, and so does the rest of
// the page. Plain ES module, no build step.
const drawn = new WeakMap(); // the list → key → { html, node }

/** Tells that ``list`` shows ``rows`` ([{ key, html }], each one <li>), in this order. */
export function keepRows(list, rows) {
  drawn.set(list, new Map(rows.map((row, at) => [row.key, { html: row.html, node: list.children[at] }])));
}

// A row somebody is working in is left alone; a folded run that only has the focus is not.
const inUse = (node) => Boolean(node.querySelector("[data-busy]")) || node.matches("[data-busy]")
  || (node.contains(document.activeElement) && !document.activeElement.matches("summary"))
  || [...node.querySelectorAll("input, textarea")].some((field) =>
    (["checkbox", "radio"].includes(field.type) ? field.checked !== field.defaultChecked : field.value !== field.defaultValue));

// More messages in a run that somebody is reading: only the new ones are added, and its line.
function grow(run, now, bind) {
  const [shown, all] = [run, now].map((node) => node.querySelector("details > ol"));
  if (!shown || !all) return;
  for (const row of [...all.children].slice(shown.children.length)) {
    shown.append(row);
    bind(row);
  }
  run.querySelector("summary").innerHTML = now.querySelector("summary").innerHTML;
}

function make(html) {
  const holder = document.createElement("template");
  holder.innerHTML = html;
  return holder.content.firstElementChild;
}

/** Draws only what changed; ``bind(node)`` for every new row. */
export function updateRows(list, rows, bind) {
  const before = drawn.get(list);
  const now = new Map();
  let last = null;
  for (const { key, html } of rows) {
    const old = before.get(key);
    let row = old;
    if (!old || (old.html !== html && !inUse(old.node))) {
      row = { html, node: make(html) };
      if (old) {
        const [was, is] = [old.node, row.node].map((node) => node.querySelector("details"));
        if (was && is) is.open = was.open;
        const focused = old.node.contains(document.activeElement);
        old.node.replaceWith(row.node);
        if (focused) is?.querySelector("summary")?.focus({ preventScroll: true });
      }
      bind(row.node);
    } else if (old.html !== html) grow(old.node, make(html), bind);
    if ((last ? last.nextElementSibling : list.firstElementChild) !== row.node) {
      if (last) last.after(row.node); else list.prepend(row.node);
    }
    now.set(key, row);
    last = row.node;
  }
  for (const [key, { node }] of before) if (!now.has(key)) node.remove();
  drawn.set(list, now);
}

/** Does ``work``, which adds something above ``element``: that stays where it is on the screen.
 * Not every browser does so by itself. */
export function inPlace(element, work) {
  const top = element?.getBoundingClientRect().top;
  work();
  if (element?.isConnected && top >= 0 && top < innerHeight) scrollBy(0, element.getBoundingClientRect().top - top);
}

/** Runs ``work`` when the person does something here: until then, what came in is not read. */
export function whenHere(work) {
  const signs = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"];
  const once = () => {
    for (const sign of signs) window.removeEventListener(sign, once);
    work();
  };
  for (const sign of signs) window.addEventListener(sign, once, { passive: true });
}

/** Runs ``work`` now when this window is the one in front, else when it is again. */
export function whenInFront(work) {
  if (document.hasFocus()) return work();
  window.addEventListener("focus", () => { Promise.resolve(work()).catch(() => {}); }, { once: true });
  return null;
}
