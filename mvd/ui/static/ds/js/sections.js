/* Compact or All open (interface rule 48). Compact, the default: one collapsible section of a
   group open at a time. All open: any number. The choice is remembered per screen on this device.
   A group is a set of <details class="ds-collapsible" name="…"> with the same name; the page
   itself puts `open` on the one section it is for. The browser closes the others of a named
   group, so All open takes the name off (kept in data-ds-group) and Compact puts it back.
   No script: the sections stay one at a time and the toggle stays hidden.
   Menus with sections (such as More) sit in an element with data-one-open: always one at a time. */
import { iconSvg } from "./icons.js";
import { esc } from "./nav.js";

const KEY = "ds.compact.";
const FIXED = "[data-one-open]";
const chosen = new Map(); // This visit's choices, also when storage is blocked or full.
const bound = new WeakMap();

/** True (Compact) unless this screen was set to All open. `prefix` is the app's storage prefix. */
export function compactFor(page, prefix = KEY) {
  const key = prefix + page;
  if (chosen.has(key)) return chosen.get(key);
  try {
    return globalThis.localStorage?.getItem(key) !== "all";
  } catch {
    return true;
  }
}

export function rememberCompact(page, on, prefix = KEY) {
  const key = prefix + page;
  chosen.set(key, on);
  try {
    if (on) globalThis.localStorage?.removeItem(key);
    else globalThis.localStorage?.setItem(key, "all");
  } catch {
    // Storage blocked: the choice holds for this visit.
  }
}

/** The group attribute for a <details> an app draws itself. On a screen set to All open it leaves
    `name` off: the browser would close the extra open sections as soon as they are inserted. */
export function groupAttr(group, page, prefix = KEY) {
  return `${compactFor(page, prefix) ? "name" : "data-ds-group"}="${esc(group)}"`;
}

/** Apply the mode to the sections in `root`. True when a group has two or more sections. */
export function applyCompact(root, on) {
  const groups = new Map();
  for (const d of root.querySelectorAll("details[name], details[data-ds-group]")) {
    if (d.closest(FIXED)) continue;
    const group = d.getAttribute("name") || d.getAttribute("data-ds-group");
    if (!group) continue;
    groups.set(group, [...(groups.get(group) || []), d]);
  }
  for (const [group, sections] of groups) {
    if (on) {
      // Close the extra ones before the name is back: the first open section stays open.
      for (const d of sections.filter((s) => s.open).slice(1)) d.open = false;
    }
    for (const d of sections) {
      if (on) {
        d.setAttribute("name", group);
        d.removeAttribute("data-ds-group");
      } else {
        d.setAttribute("data-ds-group", group);
        d.removeAttribute("name");
      }
    }
  }
  return [...groups.values()].some((sections) => sections.length > 1);
}

/** A small icon button: the label is the accessible name and the tooltip. `attrs` is trusted markup. */
export function iconButtonHtml(icon, label, attrs = "") {
  return `<button class="ds-btn ds-icon-btn" type="button" aria-label="${esc(label)}" title="${esc(label)}"${attrs ? ` ${attrs}` : ""}>${iconSvg(icon, { size: 18 })}</button>`;
}

/** Refresh and Compact, together on the left above the content. `t` is the catalog lookup. */
export function pageToolsHtml(t) {
  return `<div class="ds-page-tools">${iconButtonHtml("rotate-cw", t("shell.refresh"), "data-refresh")}` +
    `${iconButtonHtml("chevrons-down-up", t("shell.compact"), 'data-compact aria-pressed="true" hidden')}</div>`;
}

/** Bind the Compact button to the sections in `root`.
    `page` is the screen's id, or a function that returns it (an app with client-side routes).
    Call `sync()` on the result after the sections, the screen or the language change. */
export function bindCompact(button, root, { page, t, prefix = KEY }) {
  if (bound.has(button)) return bound.get(button);
  const screen = () => (typeof page === "function" ? page() : page);

  const sync = () => {
    const on = compactFor(screen(), prefix);
    button.hidden = !applyCompact(root, on);
    // The name stays "Compact"; aria-pressed, the icon and the tooltip tell the state.
    button.setAttribute("aria-label", t("shell.compact"));
    button.setAttribute("aria-pressed", String(on));
    button.title = t(on ? "shell.compact.on" : "shell.compact.off");
    button.innerHTML = iconSvg(on ? "chevrons-down-up" : "chevrons-up-down", { size: 18 });
    const refresh = button.closest(".ds-page-tools")?.querySelector("[data-refresh]");
    if (refresh) {
      refresh.setAttribute("aria-label", t("shell.refresh"));
      refresh.title = t("shell.refresh");
    }
  };
  button.addEventListener("click", () => {
    rememberCompact(screen(), !compactFor(screen(), prefix), prefix);
    sync();
  });
  // Browsers without exclusive <details name>: close the others of the group here.
  root.addEventListener("toggle", (event) => {
    const opened = event.target;
    const group = opened.open && opened.getAttribute("name");
    if (!group) return;
    for (const other of root.querySelectorAll("details[name]")) {
      if (other !== opened && other.open && other.getAttribute("name") === group) other.open = false;
    }
  }, true);

  sync();
  const control = { sync };
  bound.set(button, control);
  return control;
}
