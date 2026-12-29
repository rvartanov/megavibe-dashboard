// The line above every page: Refresh, Compact or all open, and when the page was last read
// (interface rules 3 and 48). It stands outside <main>, so a page that draws itself again
// never takes it away.
import { formatClock } from "/static/ds/js/i18n.js";
import { bindCompact, pageToolsHtml } from "/static/ds/js/sections.js";

// A consent page asks one question about one request: nothing to refresh, nothing to fold.
const WITHOUT = new Set(["oauth", "oidc"]);

const visible = (element) => element.getClientRects().length > 0;
// A name for a section that survives a new drawing: its words without the counts in them.
const nameOf = (section) => {
  const summary = section.querySelector("summary");
  return (summary?.getAttribute("aria-label") || summary?.textContent || "").replace(/\d+/g, "").trim();
};
const sections = (main) => {
  const seen = new Map();
  return [...main.querySelectorAll("details:not(.mvd-confirm-step)")].map((element) => {
    const name = nameOf(element);
    const nth = seen.get(name) || 0;
    seen.set(name, nth + 1);
    return { element, key: `${name}#${nth}` };
  });
};

/** `box` is the element for the tools; `redraw` draws the current page again and returns true
    when that worked. */
export function bindPageTools({ box, main, t, page, redraw }) {
  box.innerHTML = `${pageToolsHtml(t)}<span class="ds-muted" data-updated></span>
    <p class="mvd-page-tools__warning" role="status"></p>`;
  const refresh = box.querySelector("[data-refresh]");
  const updated = box.querySelector("[data-updated]");
  const warning = box.querySelector("[role=status]");
  const compact = bindCompact(box.querySelector("[data-compact]"), main, { page, t });
  let at = null;
  let touched = new WeakSet();

  // The form that was just sent, for the request it makes, and whether a step worked since the
  // person last did something: then a page that goes to another address does so by itself.
  let sent = [];
  let worked = false;
  const acts = () => { sent = []; worked = false; };
  main.addEventListener("input", (event) => { touched.add(event.target); worked = false; });
  for (const act of ["click", "keydown"]) document.addEventListener(act, acts, { capture: true });
  main.addEventListener("submit", (event) => {
    sent = [...event.target.elements].filter((field) => touched.has(field)).map((field) => ({ field, text: field.value }));
  }, { capture: true });
  // What would be gone after drawing again: text not saved yet, or a key shown only once.
  const loses = () => [...main.querySelectorAll("input, textarea, select, code.mvd-secret")].some((field) =>
    (touched.has(field) && field.value !== "") || ((field.readOnly || field.matches("code")) && visible(field)));

  const show = () => {
    updated.textContent = at ? t("state.updated", { time: formatClock(at) }) : "";
    compact.sync();
  };
  // Pages draw parts of themselves later or again; the toggle follows what is there now.
  let waiting = false;
  new MutationObserver(() => {
    if (waiting) return;
    waiting = true;
    requestAnimationFrame(() => { waiting = false; if (!box.hidden) compact.sync(); });
  }).observe(main, { childList: true, subtree: true });

  refresh.addEventListener("click", async () => {
    if (refresh.getAttribute("aria-disabled") === "true") return;
    if (loses() && !warning.textContent) {
      warning.textContent = t("page.refresh.loses");
      return;
    }
    warning.textContent = "";
    refresh.setAttribute("aria-disabled", "true");
    const open = new Set(sections(main).filter((s) => s.element.open).map((s) => s.key));
    const hash = location.hash;
    try {
      if ((await redraw()) && location.hash === hash) {
        for (const { element, key } of sections(main)) if (open.has(key)) element.open = true;
        document.getElementById("route-status").textContent = updated.textContent;
      }
    } finally {
      refresh.removeAttribute("aria-disabled");
    }
  });

  return {
    /** The page was read just now. A page that says it could not load keeps the older time. */
    fresh() {
      if (!main.querySelector(".mvd-figure-page > .ds-callout--danger")) at = new Date();
      show();
    },
    /** Another page is being drawn: no time until it is there. */
    leave() { at = null; touched = new WeakSet(); sent = []; warning.textContent = ""; box.hidden = WITHOUT.has(page()); show(); },
    hide() { box.hidden = true; },
    /** The page of before the sign-in is there again, with what was typed. */
    back() { box.hidden = WITHOUT.has(page()); show(); },
    /** A request goes out: what the form that makes it holds, for saved(). */
    sending() {
      const held = sent;
      sent = [];
      return held;
    },
    /** That request worked: its text is saved, but not what was typed since. */
    saved(held) {
      worked = true;
      for (const { field, text } of held) if (field.value === text) touched.delete(field);
    },
    /** Whether a page that goes to another address now does so by itself, after its step. */
    goesOn: () => worked,
    /** Whether leaving would lose text. Not what only looks something up, a code of the moment,
        or a form that keeps its own draft. */
    unsaved: () => [...main.querySelectorAll("input, textarea")].some((field) =>
      touched.has(field) && field.value !== "" && field.value !== field.defaultValue && !field.readOnly
      && !["search", "checkbox", "radio", "file"].includes(field.type)
      && !["one-time-code", "current-password"].includes(field.autocomplete)
      && !field.closest("[role=search], [data-nothing-lost]")),
    /** Whether something was typed here that is not saved yet. */
    typed: () => [...main.querySelectorAll("input, textarea, select")].some((field) =>
      touched.has(field) && field.type !== "password" && field.value !== ""),
  };
}
