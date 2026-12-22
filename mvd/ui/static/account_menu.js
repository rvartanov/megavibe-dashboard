// The account menu in the top bar (docs/design/product.md section 1): Account, notifications,
// language, theme and signing out. Plain ES module, no build step; texts go through i18n.
import { setThemeMode, themeMode } from "/static/ds/js/nav.js";

const THEME_KEY = "mvd.theme";

function stored(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // private mode
  }
}

function store(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* private mode: the choice lasts until the page closes */
  }
}

/** Something small remembered in this browser only, such as an open panel. */
export const remembered = { get: stored, set: store };

export function applyStoredTheme() {
  const mode = stored(THEME_KEY);
  if (["light", "dark"].includes(mode)) setThemeMode(mode);
}

/** onLanguage(code) runs after a language is picked; onSignOut after Sign out. */
export function bindAccountMenu({ i18n, onLanguage, onSignOut }) {
  const box = document.querySelector(".mvd-account");
  const button = box.querySelector(".mvd-account__button");
  const menu = box.querySelector(".mvd-account__menu");
  let name = "";

  function draw() {
    button.setAttribute("aria-label", i18n.t("account.menu", { name }));
    // Drawn by the stylesheet: as text it would stand before the name ("DDana") for voice control.
    box.querySelector(".mvd-account__initial").dataset.initial = [...name][0]?.toUpperCase() || "";
    for (const el of box.querySelectorAll("[data-account-name]")) el.textContent = name;
    for (const el of menu.querySelectorAll("[data-lang]")) el.setAttribute("aria-pressed", String(el.dataset.lang === i18n.locale));
    for (const el of menu.querySelectorAll("[data-theme-mode]")) el.setAttribute("aria-pressed", String(el.dataset.themeMode === themeMode()));
  }

  function setOpen(open) {
    menu.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
  }

  button.addEventListener("click", () => setOpen(menu.hidden));
  box.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || menu.hidden) return;
    event.stopPropagation();
    setOpen(false);
    button.focus();
  });
  // A click or the focus going elsewhere closes it.
  document.addEventListener("click", (event) => { if (!box.contains(event.target)) setOpen(false); });
  box.addEventListener("focusout", (event) => { if (event.relatedTarget && !box.contains(event.relatedTarget)) setOpen(false); });
  menu.addEventListener("click", (event) => {
    const el = event.target.closest("a, button");
    if (!el) return;
    if (el.dataset.lang) {
      if (el.dataset.lang !== i18n.locale) onLanguage(el.dataset.lang);
    } else if (el.dataset.themeMode) {
      setThemeMode(el.dataset.themeMode);
      store(THEME_KEY, el.dataset.themeMode);
    } else {
      setOpen(false);
      if (el.matches("[data-signout]")) onSignOut();
    }
    draw();
  });

  return {
    draw,
    /** person: GET /api/core/me, or null when nobody is signed in. */
    show(person) {
      name = person?.name || "";
      box.hidden = !person;
      if (!person) setOpen(false);
      draw();
    },
  };
}
