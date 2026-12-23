// Adding on a list page, the same everywhere: a button that opens its form in place, as on
// Tasks. The button says what it adds and whether the form is open; opening puts the cursor
// in the first field. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";

/** The button and its panel. `label` is the button's text, `body` the form's html. `quiet`
    is for a page where adding is not what most people come for. */
export const addPanel = ({ id, label, body, open = false, quiet = false }) =>
  `<p class="mvd-add"><button class="ds-btn${quiet ? "" : " ds-btn--primary"}" type="button" data-add-panel aria-expanded="${open ? "true" : "false"}" aria-controls="${esc(id)}">${esc(label)}</button></p>
  <div class="mvd-add__panel" id="${esc(id)}"${open ? "" : " hidden"}>${body}</div>`;

/** Open the panel `id` under `root` without moving the cursor, for a form that is filled in for the person. */
export function openAddPanel(root, id) {
  const panel = root.querySelector(`#${CSS.escape(id)}`);
  if (!panel) return;
  panel.hidden = false;
  root.querySelector(`[data-add-panel][aria-controls="${CSS.escape(id)}"]`)?.setAttribute("aria-expanded", "true");
}

/** Make every add button under `root` open and close its panel. */
export function bindAddPanels(root) {
  for (const button of root.querySelectorAll("[data-add-panel]")) {
    const panel = root.querySelector(`#${CSS.escape(button.getAttribute("aria-controls"))}`);
    if (!panel) continue;
    button.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
      if (!panel.hidden) panel.querySelector("input:not([type=hidden]):not([type=file]), select, textarea")?.focus();
    });
  }
}
