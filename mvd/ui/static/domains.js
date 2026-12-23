// The Domains and DNS page (docs/design/product.md section 2.4), in tabs: the names the estate
// owns, the records at the DNS provider (dns.js, read only) and every certificate on all
// machines. Plain ES module, no build step. Every text goes through ctx.t, every interpolation
// through esc().
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { CERT_ICONS, certificateList } from "/static/certificates.js";
import { renderDns } from "/static/dns.js";
import { WATCH } from "/static/watch_link.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const PAGE = "#/domains";
const API = "/api/system/domains";
const MANAGE = "system.domain.manage";
const TABS = [
  { id: "domains", action: "system.domain.read", draw: domainsTab },
  { id: "dns", action: "system.dns.read", draw: renderDns },
  { id: "certificates", action: "system.certificate.read", draw: certificatesTab },
];

function errorText(ctx, error) {
  const key = `system.error.${error?.detail?.code}`;
  if (error?.detail?.code && ctx.t(key) !== key) return ctx.t(key);
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

function domainRow(ctx, entry, canManage) {
  const { t } = ctx;
  const button = canManage
    ? `<button class="ds-btn" type="button" data-domain="${esc(entry.domain)}" aria-label="${esc(t("system.domain.remove_named", { name: entry.domain }))}">${esc(t("system.domain.remove"))}</button>`
    : "";
  return `<li class="ds-card mvd-route"><span class="mvd-route__body"><strong>${esc(entry.domain)}</strong>
    <span class="ds-muted">${esc(t(`system.domain.status.${entry.status}`))}</span></span>${button}</li>`;
}

function domainForm(ctx) {
  const { t } = ctx;
  return `<form class="ds-card mvd-route-form" id="system-domain-form" novalidate>
    <label class="ds-field"><span class="ds-label">${esc(t("system.domain.field"))}</span>
      <input class="ds-input" name="domain" required maxlength="253" autocomplete="off" autocapitalize="none" spellcheck="false">
      <span class="ds-hint">${esc(t("system.domain.field_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(t("system.domain.mode"))}</span>
      <select class="ds-select" name="mode"><option value="existing">${esc(t("system.domain.mode.existing"))}</option>
      <option value="new">${esc(t("system.domain.mode.new"))}</option></select></label>
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("system.domain.save"))}</button></p>
    <p id="system-domain-error" role="alert"></p></form>`;
}

async function domainsTab(ctx, box, has, said = "") {
  const { t, json } = ctx;
  const domains = await json(API);
  const canManage = has(MANAGE);
  // What a person can do here comes first; what MVD does not do is said once, below the list.
  box.innerHTML = `<p>${esc(t("system.domains.intro"))}</p><p id="system-domains-said" role="status"></p>
    ${canManage ? addPanel({ id: "system-domain-add", label: t("system.domain.add"), body: domainForm(ctx) }) : ""}
    ${domains.length ? `<ul class="mvd-routes">${domains.map((d) => domainRow(ctx, d, canManage)).join("")}</ul>` : figurePage(`<p>${esc(t(canManage ? "system.domains.none" : "system.domains.none_read"))}</p>`)}
    <p class="ds-muted">${esc(t("system.domains.not_here"))}</p>`;
  bindAddPanels(box);
  const status = box.querySelector("#system-domains-said");
  status.textContent = said;
  const attempt = async (problem, work, done) => {
    problem.textContent = "";
    try {
      await work();
    } catch (error) {
      if (error.signin) return ctx.signin();
      problem.textContent = errorText(ctx, error);
      return null;
    }
    return domainsTab(ctx, box, has, t(done)).catch((error) => {
      if (error.signin) return ctx.signin();
      problem.textContent = errorText(ctx, error);
      return null;
    });
  };
  const form = box.querySelector("#system-domain-form");
  form?.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const body = JSON.stringify({ domain: data.get("domain").trim(), mode: data.get("mode") });
    attempt(form.querySelector("#system-domain-error"), () => json(API, { method: "POST", body }), "system.domain.saved");
  });
  for (const button of box.querySelectorAll("[data-domain]")) {
    button.addEventListener("click", () =>
      attempt(status, () => json(`${API}/${encodeURIComponent(button.dataset.domain)}`, { method: "DELETE" }), "system.domain.removed"));
  }
}

async function certificatesTab(ctx, box, has) {
  const [found] = await Promise.all([ctx.json("/api/system/certificates"), ...CERT_ICONS.map(ctx.loadIcon)]);
  box.innerHTML = `<p>${esc(ctx.t("system.certificates.intro"))}</p>${certificateList(ctx, found, { machine: true, watch: has(WATCH) })}`;
}

// ctx: { main, t, json, icons (Map name -> svg), loadIcon, signin }
export async function showDomains(ctx) {
  const { main, t } = ctx;
  const shown = location.hash;
  const me = await ctx.json("/api/core/me");
  if (location.hash !== shown) return;
  const has = (action) => me.actions.includes(action);
  const tabs = TABS.filter((x) => has(x.action));
  const wanted = new URLSearchParams(shown.split("?")[1] || "").get("tab");
  const current = tabs.find((x) => x.id === wanted) || tabs[0];
  main.innerHTML = `<h1>${esc(t("domain.domains"))}</h1>
    <nav class="ds-tabs" aria-label="${esc(t("system.domains.tabs"))}">${tabs.map((x) =>
    `<a href="${PAGE}${x === TABS[0] ? "" : `?tab=${x.id}`}"${x === current ? ' aria-current="page"' : ""}>${esc(t(`system.domains.tab.${x.id}`))}</a>`).join("")}</nav><div></div>`;
  if (!current) {
    main.querySelector("div").textContent = t("system.error.forbidden");
    return;
  }
  // Drawn into its own box: when the person has gone on, the box is no longer on the page.
  const box = main.querySelector("div");
  try {
    await current.draw(ctx, box, has);
  } catch (error) {
    if (error.signin) throw error;
    box.innerHTML = `<p class="ds-callout ds-callout--danger" role="alert">${esc(errorText(ctx, error))}</p>`;
  }
}
