// MVD shell: sign-in, the domain menu from /api/core/nav, the Reception and the Concierge panel.
// Plain ES module, no build step, no eval (AGENTS.md).
import { boot, esc, markCurrent, pageFromHash } from "/static/ds/js/nav.js";
import { createI18n } from "/static/ds/js/i18n.js";

const TOKEN_KEY = "mvd.token";
const icons = new Map();

async function json(url, options = {}) {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(url, { ...options, headers });
  if (response.status === 401) sessionStorage.removeItem(TOKEN_KEY);
  if (response.status === 401) throw Object.assign(new Error("signin"), { signin: true });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

async function loadIcon(name) {
  if (!/^[a-z-]+$/.test(name)) return "";
  if (!icons.has(name)) {
    const response = await fetch(`/static/ds/icons/lucide/${name}.svg`);
    icons.set(name, response.ok ? (await response.text()).replace("<svg", '<svg class="ds-i" focusable="false"') : "");
  }
  return icons.get(name);
}

async function catalogs() {
  const out = {};
  for (const lang of ["en", "nl"]) {
    const [shell, own] = await Promise.all([
      fetch(`/static/ds/i18n/${lang}.json`).then((r) => r.json()),
      fetch(`/api/ui/i18n/${lang}`).then((r) => r.json()),
    ]);
    out[lang] = { ...shell, ...own };
  }
  return out;
}

const i18n = createI18n({ catalogs: await catalogs() });
const t = i18n.t;
const main = document.getElementById("main");
const header = document.querySelector(".ds-top");

function showSignin(failed = false) {
  main.innerHTML = `<section class="mvd-signin ds-card">
    <h1>${esc(t("signin.title"))}</h1>
    <p>${esc(t("signin.later"))}</p>
    ${failed ? `<p class="ds-callout ds-callout--danger" role="alert">${esc(t("signin.failed"))}</p>` : ""}
    <form><label class="ds-field"><span class="ds-label">${esc(t("signin.token"))}</span>
    <input class="ds-input" name="token" type="password" autocomplete="off" required></label>
    <button class="ds-btn ds-btn--primary" type="submit">${esc(t("signin.submit"))}</button></form></section>`;
  main.querySelector("form").addEventListener("submit", (event) => {
    event.preventDefault();
    sessionStorage.setItem(TOKEN_KEY, new FormData(event.target).get("token").trim());
    start().catch(() => showSignin(true));
  });
}

async function renderNav(menu) {
  const names = new Set(["ellipsis", ...menu.flatMap((d) => [d.icon, ...d.items.map((i) => i.icon)])]);
  await Promise.all([...names].map(loadIcon));
  const reception = menu.find((d) => d.domain === "ui");
  const rest = menu.filter((d) => d.domain !== "ui");
  const asDomain = (d) => ({ id: d.items[0].path.slice(1), label: d.label, icon: d.icon, href: `#${d.items[0].path}` });
  const model = {
    reception: reception ? asDomain(reception) : { id: "reception", label: "domain.reception", icon: "house", href: "#/reception" },
    groups: [{ id: "estate", label: "domain.group.estate", domains: rest.filter((d) => d.domain !== "core").map(asDomain) }],
    pinned: ["monitoring", "docs", "ai"],
    manage: { id: "manage", label: "domain.group.manage", domains: rest.filter((d) => d.domain === "core").map(asDomain) },
    more: { label: "shell.more", title: "shell.more.title", icon: "ellipsis" },
  };
  document.querySelector(".ds-domains").innerHTML = "";
  boot({ domains: model, t, icon: (name) => icons.get(name) || "" });
}

async function showReception() {
  const rows = await json("/api/ui/reception");
  const state = { ok: "success", warning: "warning", down: "danger" };
  main.innerHTML = `<h1>${esc(t("reception.title"))}</h1><p>${esc(t("reception.intro"))}</p>
    <ul class="mvd-health">${rows.map((r) => `<li class="ds-card">${icons.get(r.icon) || ""}
      <span>${esc(t(r.label))}</span>
      <span class="ds-status ds-status--${r.moved && Object.hasOwn(state, r.status) ? state[r.status] : "info"}">${esc(t(r.moved ? `status.${r.status}` : "status.not_moved"))}</span></li>`).join("")}</ul>`;
}

function showDomain(name) {
  main.innerHTML = `<h1>${esc(t(`domain.${name}`))}</h1><p>${esc(t(`domain.${name}.about`))}</p>
    <p class="ds-callout ds-callout--info">${esc(t("domain.not_moved"))}</p>`;
}

async function route() {
  const page = pageFromHash(location.hash) === "dashboard" ? "reception" : pageFromHash(location.hash);
  markCurrent(document.querySelector(".ds-domains"), page);
  try {
    if (page === "reception") await showReception();
    else showDomain(page);
  } catch (error) {
    if (error.signin) return showSignin();
    main.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(t("error.load"))}</p>`;
  }
  document.getElementById("route-status").textContent = main.querySelector("h1")?.textContent || "";
}

function bindConcierge() {
  const panel = document.getElementById("concierge");
  const openButton = document.querySelector(".mvd-concierge-open");
  const log = panel.querySelector(".mvd-concierge__log");
  loadIcon("concierge-bell").then((svg) => { openButton.innerHTML = svg; });
  const setOpen = (open) => {
    panel.classList.toggle("mvd-open", open);
    openButton.setAttribute("aria-expanded", String(open));
    if (open) panel.querySelector("textarea").focus();
    else openButton.focus();
  };
  openButton.addEventListener("click", () => setOpen(true));
  panel.querySelector(".mvd-concierge-close").addEventListener("click", () => setOpen(false));
  panel.addEventListener("keydown", (event) => { if (event.key === "Escape" && panel.classList.contains("mvd-open")) setOpen(false); });
  panel.querySelector("form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const field = event.target.elements.text;
    const text = field.value.trim();
    if (!text) return;
    log.insertAdjacentHTML("beforeend", `<li class="mvd-mine">${esc(text)}</li>`);
    field.value = "";
    try {
      const answer = await json("/api/concierge/ask", { method: "POST", body: JSON.stringify({ text }) });
      const places = answer.places.map((p) => `<a href="#${esc(p.path)}">${esc(t(p.label))}</a>`).join(", ");
      log.insertAdjacentHTML("beforeend", `<li>${esc(t(answer.reply))} ${places}</li>`);
    } catch (error) {
      log.insertAdjacentHTML("beforeend", `<li role="alert">${esc(t(error.signin ? "signin.failed" : "error.load"))}</li>`);
    }
  });
}

async function start() {
  const menu = await json("/api/core/nav");
  await renderNav(menu);
  i18n.apply(document);
  await route();
}

bindConcierge();
window.addEventListener("hashchange", route);
start().catch((error) => (error.signin ? showSignin() : null));
