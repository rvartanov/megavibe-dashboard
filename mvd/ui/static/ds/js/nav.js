/* House menu. Each app supplies its own sections. Optional: the page works without this file.
   No script: <details> opens a dropdown; at 600px the lists stay visible under the header.
   With this script: one dropdown at a time, Escape and an outside click close it, and the
   hamburger hides the list until opened. The colour theme is data-palette (volt, stroom,
   hartslag; none for vitality) and is separate from light/dark (data-theme). Older pages
   with data-theme="volt|stroom|hartslag" keep it; the theme control then cycles data-mode. */

export const VITALITY_NAV = {
  parents: { activity: "activities", day: "today", diary: "today" },
  sections: [
    {
      id: "today",
      label: "Day",
      pages: [
        { id: "dashboard", label: "Dashboard", href: "#/dashboard" },
        { id: "today", label: "Diary", href: "#/today" },
        { id: "calendar", label: "Calendar", href: "#/calendar" },
      ],
    },
    {
      id: "training",
      label: "Training",
      pages: [
        { id: "activities", label: "Activities", href: "#/activities" },
        { id: "training", label: "Training", href: "#/training" },
        { id: "coach", label: "Coach", href: "#/coach" },
      ],
    },
    {
      id: "health",
      label: "Health",
      pages: [
        { id: "sleep", label: "Sleep", href: "#/sleep" },
        { id: "body", label: "Body", href: "#/body" },
      ],
    },
    {
      id: "insight",
      label: "Insight",
      pages: [
        { id: "metrics", label: "Metrics", href: "#/metrics" },
        { id: "correlations", label: "Correlations", href: "#/correlations" },
        { id: "sql", label: "SQL", href: "#/sql" },
      ],
    },
  ],
};

const NAMED_THEME = new Set(["volt", "stroom", "hartslag", "led"]);
export const PALETTES = ["vitality", "volt", "stroom", "hartslag", "led"];

/** Colour theme, as in Vitality #57: "vitality" (or an unknown or former name) removes data-palette. */
export function setPalette(palette, root = document.documentElement) {
  const value = PALETTES.includes(palette) ? palette : "vitality";
  if (value === "vitality") root.removeAttribute("data-palette");
  else root.setAttribute("data-palette", value);
  return value;
}
const shellText = new WeakMap();

export function themeMode(root = typeof document !== "undefined" ? document.documentElement : null) {
  if (!root) return "system";
  const named = NAMED_THEME.has(root.getAttribute("data-theme"));
  const attr = named ? root.getAttribute("data-mode") : root.getAttribute("data-theme");
  return attr === "light" || attr === "dark" ? attr : "system";
}

export function setThemeMode(mode, root = document.documentElement) {
  const named = NAMED_THEME.has(root.getAttribute("data-theme"));
  if (named) {
    if (mode === "system") root.removeAttribute("data-mode");
    else root.setAttribute("data-mode", mode);
  } else if (mode === "system") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", mode);
}

/** Menu, Close, Settings, and the theme label. `t` is the catalog lookup. */
export function applyShellText(header, t) {
  if (!header || !t) return;
  shellText.set(header, t);
  const toggle = header.querySelector(".ds-menu-toggle");
  if (toggle) {
    const open = toggle.getAttribute("aria-expanded") === "true";
    toggle.setAttribute("aria-label", t(open ? "shell.close" : "shell.menu"));
  }
  const gear = header.querySelector(".ds-gear");
  if (gear) {
    const label = t("shell.settings");
    gear.setAttribute("aria-label", label);
    gear.title = label;
  }
  const theme = header.querySelector(".ds-theme");
  if (theme) {
    const mode = themeMode();
    theme.setAttribute("aria-label", t("shell.theme.label"));
    theme.title = t("shell.theme.current", { mode: t(`shell.theme.${mode}`) });
  }
}
const CHEVRON =
  '<svg viewBox="0 0 10 6" width="10" height="6" aria-hidden="true"><path d="M1 1l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.5"/></svg>';
const bound = new WeakSet();

export function esc(value) {
  return String(value).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
}

export function visibleSections(sections) {
  return (sections || [])
    .map((section) => ({ ...section, pages: (section.pages || []).filter((page) => page && !page.hidden) }))
    .filter((section) => section.pages.length);
}

export function resolvePage(name, parents = {}) {
  return parents[name] || name;
}

/** Only same-site paths, fragments and https links; anything else (javascript:, data:, //host) becomes "#". */
export function safeHref(href) {
  const value = String(href ?? "");
  if (value.startsWith("#")) return value;
  if (value.startsWith("/") && !value.startsWith("//") && !value.startsWith("/\\")) return value;
  if (/^https:/i.test(value)) return value;
  return "#";
}

/** sections: [{ id, label, pages: [{ id, label, href?, hidden? }] }] */
export function renderNavHtml(sections) {
  return visibleSections(sections)
    .map((section) => {
      if (section.pages.length === 1) {
        const page = section.pages[0];
        const href = safeHref(page.href || `#/${page.id}`);
        return `<a class="ds-nav-section" href="${esc(href)}" data-section="${esc(section.id)}" data-page="${esc(page.id)}">${esc(section.label)}</a>`;
      }
      const links = section.pages
        .map((page) => {
          const href = safeHref(page.href || `#/${page.id}`);
          return `<a href="${esc(href)}" data-page="${esc(page.id)}">${esc(page.label)}</a>`;
        })
        .join("");
      return `<details class="ds-nav-menu" data-section="${esc(section.id)}"><summary class="ds-nav-section">${esc(section.label)}${CHEVRON}</summary><div class="ds-nav-list">${links}</div></details>`;
    })
    .join("");
}

function cssAttr(value) {
  if (typeof CSS !== "undefined" && CSS.escape) return CSS.escape(value);
  return String(value).replace(/["\\]/g, "\\$&");
}

export function markCurrent(header, name, parents = {}) {
  if (!header) return;
  const page = resolvePage(name, parents);
  const nav = header.querySelector(".ds-nav") || header;
  for (const link of nav.querySelectorAll("a[data-page]")) {
    if (link.dataset.page === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  for (const section of nav.querySelectorAll("[data-section]")) {
    const on = section.dataset.page === page || !!section.querySelector(`a[data-page="${cssAttr(page)}"]`);
    section.classList.toggle("ds-current", on);
  }
  const gear = header.querySelector(".ds-gear");
  if (gear) {
    if ((gear.dataset.page || "settings") === page) gear.setAttribute("aria-current", "page");
    else gear.removeAttribute("aria-current");
  }
}

export function pageFromHash(hash = "") {
  const path = String(hash).replace(/^#/, "").replace(/^\//, "");
  return path.split(/[/?#]/)[0] || "dashboard";
}

function closeMenus(nav, except) {
  for (const menu of nav.querySelectorAll("details.ds-nav-menu[open]")) {
    if (menu !== except) menu.open = false;
  }
}

function closePanel(header) {
  header.classList.remove("ds-menu-open");
  const toggle = header.querySelector(".ds-menu-toggle");
  toggle?.setAttribute("aria-expanded", "false");
  const t = shellText.get(header);
  if (toggle && t) toggle.setAttribute("aria-label", t("shell.menu"));
}

export function bindShell(header, options = {}) {
  if (!header || bound.has(header)) return;
  bound.add(header);
  const nav = header.querySelector(".ds-nav");
  const parents = options.nav?.parents || options.parents || {};
  if (!nav) return;

  nav.addEventListener("click", (event) => {
    const summary = event.target.closest("summary.ds-nav-section");
    if (!summary || !nav.contains(summary)) return;
    closeMenus(nav, summary.closest("details.ds-nav-menu"));
  });

  document.addEventListener("click", (event) => {
    if (!event.target.closest(".ds-nav-menu")) closeMenus(nav);
    const hashLink = event.target.closest("a[href^='#/']");
    if (hashLink || !event.target.closest(".ds-top")) closePanel(header);
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    closeMenus(nav);
    closePanel(header);
  });

  if (options.t) applyShellText(header, options.t);

  const toggle = header.querySelector(".ds-menu-toggle");
  toggle?.addEventListener("click", () => {
    const open = header.classList.toggle("ds-menu-open");
    toggle.setAttribute("aria-expanded", String(open));
    const t = options.t || shellText.get(header);
    if (t) toggle.setAttribute("aria-label", t(open ? "shell.close" : "shell.menu"));
  });

  if (options.routing === "none") return;
  const apply = () => {
    const name = pageFromHash(location.hash);
    const page = resolvePage(name, parents);
    markCurrent(header, name, parents);
    const link = nav.querySelector(`a[data-page="${cssAttr(page)}"]`);
    const gear = header.querySelector(".ds-gear");
    const label = page === (gear?.dataset.page || "settings") && !link
      ? gear?.getAttribute("aria-label") || "Settings"
      : link?.textContent?.trim() || page;
    const title = document.getElementById("page-title");
    const status = document.getElementById("route-status");
    if (title) title.textContent = label;
    if (status) status.textContent = label;
  };
  apply();
  window.addEventListener("hashchange", apply);
}

/* Without a bound translator, use labels the server rendered on the button:
   data-theme-title="Thema: {mode}" data-theme-system="Systeem" data-theme-light="Licht" data-theme-dark="Donker".
   Never fall back to hardcoded English text. */
export function themeTitleFromMarkup(button, mode) {
  const template = button.dataset.themeTitle;
  const name = button.dataset[`theme${mode[0].toUpperCase()}${mode.slice(1)}`];
  if (template && name) button.title = template.replace("{mode}", name);
  else button.removeAttribute("title");
}

export function bindTheme(button, root = document.documentElement) {
  if (!button) return;
  button.addEventListener("click", () => {
    const mode = themeMode(root);
    const next = mode === "system" ? "light" : mode === "light" ? "dark" : "system";
    setThemeMode(next, root);
    const header = button.closest(".ds-top");
    const t = header && shellText.get(header);
    if (t) applyShellText(header, t);
    else themeTitleFromMarkup(button, next);
  });
}

export function boot(options = {}) {
  if (typeof document === "undefined") return null;
  document.documentElement.classList.add("ds-js");
  const header = document.querySelector(options.header || ".ds-top");
  if (!header) return null;
  const nav = header.querySelector(".ds-nav");
  const sections = options.nav?.sections || options.sections;
  if (nav && sections && nav.children.length === 0) nav.innerHTML = renderNavHtml(sections);
  bindShell(header, options);
  bindTheme(header.querySelector(".ds-theme"));
  const domains = document.querySelector(".ds-domains");
  if (domains) {
    if (options.domains && domains.children.length === 0) domains.innerHTML = renderDomainNavHtml(options.domains, options.t, options.icon);
    bindDomains(domains, options);
  }
  bindSearch(header.querySelector(".ds-search"));
  return header;
}

/* ---------- Domain shell (LED, 6-12-2026; More tab 1.9.1) ----------
   One <nav class="ds-domains"> holds two lists of the same links:
   - .ds-domains__all: Reception, then the domains under group headings (headings only, never
     links or a level), then the Manage group (Access, Audit, Settings) last. Wider than 600px
     this is the side navigation.
   - .ds-destinations.ds-domains__bar: the phone bottom bar, at most MAX_BAR_TABS tabs:
     Reception, the pinned domains, and "More", which opens .ds-domains__all as a sheet. In the
     sheet the links that already have a tab (.ds-domains__pinned) are hidden, so it holds the
     other domains under their headings and the Manage group. There is no header More menu.
   No script: "More" is a link to #domains-all and the sheet opens with :target.
   With this script: "More" toggles the sheet (aria-expanded), Escape and a link click close it,
   and the tab of the current page is marked (or "More" when that page is not in the bar). */

export const MAX_BAR_TABS = 5;

/** The LED domains of docs/design/11-domains.md, labels as i18n keys. Demo and default. */
export const LED_DOMAINS = {
  reception: { id: "reception", label: "domain.reception", icon: "concierge-bell", href: "#/reception" },
  groups: [
    {
      id: "estate",
      label: "domain.group.estate",
      domains: [
        { id: "infrastructure", label: "domain.infrastructure", short: "domain.infrastructure.short", icon: "server" },
        { id: "ai", label: "domain.ai", icon: "bot" },
        { id: "studio", label: "domain.studio", icon: "palette" },
        { id: "security", label: "domain.security", short: "domain.security.short", icon: "shield" },
        { id: "knowledge", label: "domain.knowledge", short: "domain.knowledge.short", icon: "book-open" },
      ],
    },
    {
      id: "private",
      label: "domain.group.private",
      domains: [
        { id: "memory", label: "domain.memory", icon: "user-round" },
        { id: "house", label: "domain.house", icon: "house" },
        { id: "lounge", label: "domain.lounge", icon: "armchair" },
      ],
    },
  ],
  pinned: ["infrastructure", "ai", "security"],
  /* The destinations that are not domains; the last group of the list and of the More sheet. */
  manage: {
    id: "manage",
    label: "domain.group.manage",
    domains: [
      { id: "access", label: "shell.access", icon: "key-round" },
      { id: "audit", label: "shell.audit", icon: "scroll-text" },
      { id: "settings", label: "shell.settings", icon: "settings" },
    ],
  },
  more: { label: "shell.more", title: "shell.more.title", icon: "ellipsis" },
};

function allDomains(model) {
  return (model.groups || []).flatMap((group) => group.domains || []).filter((d) => d && !d.hidden);
}

/** The bottom-bar tabs: Reception, the pinned domains that exist (in pin order, no repeats),
    and "More". Never more than MAX_BAR_TABS, whatever is pinned. */
export function barDomains(model) {
  const byId = new Map(allDomains(model).map((d) => [d.id, d]));
  const room = MAX_BAR_TABS - 2;
  const pinned = [...new Set(model.pinned || [])].map((id) => byId.get(id)).filter(Boolean).slice(0, room);
  return [model.reception, ...pinned].filter(Boolean);
}

function domainHref(domain) {
  return safeHref(domain.href || `#/${domain.id}`);
}

/** `icon(name)` returns inline SVG (js/icons.js iconSvg); `t` translates the label keys. Both optional.
    `model.manage` (Access, Audit, Settings) is the last group; `model.more` names the last tab
    (`model.all` is still read for apps that passed their own before 1.9.1). */
export function renderDomainNavHtml(model, t = (key) => key, icon = () => "") {
  const link = (d, short) => {
    const key = short && d.short ? d.short : d.label;
    return `<a href="${esc(domainHref(d))}" data-page="${esc(d.id)}">${icon(d.icon)}<span data-i18n="${esc(key)}">${esc(t(key))}</span></a>`;
  };
  const more = model.more || model.all || LED_DOMAINS.more;
  const inBar = new Set(barDomains(model).map((d) => d.id));
  const item = (d) => `<li${inBar.has(d.id) ? ' class="ds-domains__pinned"' : ""}>${link(d, false)}</li>`;
  const groups = [...(model.groups || []), ...(model.manage ? [model.manage] : [])]
    .map((group) => ({ ...group, domains: (group.domains || []).filter((d) => d && !d.hidden) }))
    .filter((group) => group.domains.length)
    .map((group) => {
      const id = `domains-group-${group.id}`;
      const pinned = group.domains.every((d) => inBar.has(d.id)) ? " ds-domains__group--pinned" : "";
      return `<li class="ds-domains__group${pinned}"><h2 class="ds-domains__heading" id="${esc(id)}" data-i18n="${esc(group.label)}">${esc(t(group.label))}</h2><ul aria-labelledby="${esc(id)}">${group.domains.map(item).join("")}</ul></li>`;
    })
    .join("");
  const reception = model.reception ? item(model.reception) : "";
  const bar = barDomains(model).map((d) => `<li>${link(d, true)}</li>`).join("");
  return `<div class="ds-domains__all" id="domains-all"><h2 class="ds-domains__title" data-i18n="${esc(more.title)}">${esc(t(more.title))}</h2><ul class="ds-domains__list">${reception}${groups}</ul></div>` +
    `<ul class="ds-destinations ds-domains__bar">${bar}<li><a class="ds-domains__more" href="#domains-all" aria-controls="domains-all">${icon(more.icon)}<span data-i18n="${esc(more.label)}">${esc(t(more.label))}</span></a></li></ul>`;
}

/** Mark the current domain in both lists; mark "More" when the page has no tab of its own. */
export function markDomain(nav, page) {
  if (!nav) return;
  for (const a of nav.querySelectorAll("a[data-page]")) {
    if (a.dataset.page === page) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  const more = nav.querySelector(".ds-domains__more");
  const inBar = !!nav.querySelector(`.ds-domains__bar a[data-page="${cssAttr(page)}"]`);
  more?.classList.toggle("ds-current", !inBar && !!nav.querySelector(`.ds-domains__all a[data-page="${cssAttr(page)}"]`));
}

function setDomainsOpen(nav, open) {
  nav.classList.toggle("ds-domains-open", open);
  nav.querySelector(".ds-domains__more")?.setAttribute("aria-expanded", String(open));
}

export function bindDomains(nav, options = {}) {
  if (!nav || bound.has(nav)) return;
  bound.add(nav);
  const more = nav.querySelector(".ds-domains__more");
  if (more) {
    more.setAttribute("role", "button");
    more.setAttribute("aria-expanded", "false");
    more.addEventListener("click", (event) => {
      event.preventDefault();
      const open = !nav.classList.contains("ds-domains-open");
      setDomainsOpen(nav, open);
      // The first link the sheet shows: links that already have a tab are hidden there.
      if (open) nav.querySelector(".ds-domains__all li:not(.ds-domains__pinned)>a")?.focus();
    });
    more.addEventListener("keydown", (event) => {
      if (event.key === " ") { event.preventDefault(); more.click(); }
    });
  }
  nav.addEventListener("click", (event) => {
    if (event.target.closest(".ds-domains__all a")) setDomainsOpen(nav, false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && nav.classList.contains("ds-domains-open")) {
      setDomainsOpen(nav, false);
      more?.focus();
    }
  });
  if (options.routing === "none") return;
  // Only route hashes ("#/infrastructure/…") move the mark; "#main" or "#domains-all" do not.
  // Without a hash the server's aria-current stays, unless the app names its home page.
  const apply = () => {
    if (location.hash.startsWith("#/")) markDomain(nav, pageFromHash(location.hash));
    else if (!location.hash && options.home) markDomain(nav, options.home);
  };
  apply();
  window.addEventListener("hashchange", apply);
}

/** "/" focuses the header search, as in the LED design; not while typing in a field.
    Only inside the domain shell, so other apps keep "/" for themselves. */
export function bindSearch(form) {
  if (!form || bound.has(form) || !form.closest(".ds-domain-shell")) return;
  bound.add(form);
  const input = form.querySelector("input");
  document.addEventListener("keydown", (event) => {
    if (event.key !== "/" || event.ctrlKey || event.metaKey || event.altKey) return;
    const el = document.activeElement;
    if (el && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName))) return;
    event.preventDefault();
    input?.focus();
  });
}

/** The bell: count badge and accessible name. A count of 0 hides the badge and says so. */
export function setBellCount(bell, count, t) {
  if (!bell) return;
  const n = Math.max(0, Number(count) || 0);
  const badge = bell.querySelector(".ds-bell__count");
  if (badge) {
    badge.textContent = String(n);
    badge.hidden = n === 0;
  }
  const label = t ? (n ? t("shell.bell.count", { count: n }) : t("shell.bell.none")) : bell.getAttribute("aria-label");
  if (label) bell.setAttribute("aria-label", label);
}
