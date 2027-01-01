// The Services page (product design 2.5): every service of the estate with a link to it, and
// whether people sign in there through MVD (ADR 0005). Forms stay behind a tap.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { refusalReason } from "/static/refusals.js";
import { groupAttr } from "/static/ds/js/sections.js";
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";
import { showModules } from "/static/modules.js";

const API = "/api/core/services";
// The same rule as mvd.core.identity.NAME, so the browser says it before the server refuses.
const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
const ICONS = ["circle-check", "clock", "key-round", "layout-grid"];
const CALLBACK = "/_mvd/callback";
const SIGN_IN = ["none", "oidc", "forward"];

// A new secret is shown once. It stays on the page, in memory only, until the person says it
// is copied, so working on another service cannot make it disappear.
const unseen = new Map();

function errorText(ctx, error) {
  if (error?.detail?.code === "approval_required") return ctx.t("services.error.approval_required");
  if (error?.detail?.code === "strong_sign_in") return ctx.t("error.strong_sign_in");
  if (error?.status === 403) return ctx.t("services.error.forbidden");
  if (error?.status === 404) return ctx.t("services.error.gone");
  if (error?.status === 422) return ctx.t("services.error.fields");
  // The server says this one in English only; it is what goes wrong most.
  if (error?.status === 400 && /^a service named \S+ exists$/.test(error.detail)) return ctx.t("services.error.taken");
  if (error?.status === 400 && typeof error.detail === "string") return ctx.t("services.error.refused", { reason: refusalReason(ctx, error.detail) });
  return ctx.t("services.error.generic");
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

const shownName = (s) => s.label || s.name;

// Only http(s) becomes a link; the server refuses anything else, this is the second lock.
const linkable = (url) => /^https?:\/\//i.test(url || "");

const field = (ctx, key, name, value, attrs, hint = "") =>
  `<label class="ds-field"><span class="ds-label">${esc(ctx.t(key))}</span>
    <input class="ds-input" name="${name}" value="${esc(value || "")}" autocomplete="off" ${attrs}>${hint ? `<span class="ds-hint">${esc(ctx.t(hint))}</span>` : ""}</label>`;

// The fields that a new and an existing service share. How people sign in can only be chosen
// while the service has no sign-in yet; turning it off is always possible.
function commonFields(ctx, s) {
  const { t } = ctx;
  const now = s?.sign_in || "none";
  const choices = now === "none" ? SIGN_IN : ["none", now];
  return `${field(ctx, "services.label", "label", s?.label, 'maxlength="80"', "services.label_hint")}
    ${field(ctx, "services.url", "url", s?.url, 'type="url" maxlength="2000" placeholder="https://" spellcheck="false"', "services.url_hint")}
    <fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("services.sign_in"))}</legend>
    ${choices.map((c) => `<label class="ds-check"><input type="radio" name="sign_in" value="${c}"${c === now ? " checked" : ""}> <span>${esc(t(`services.sign_in.${c}`))}</span></label>`).join("")}</fieldset>
    <div data-for="oidc"><label class="ds-field"><span class="ds-label">${esc(t("services.redirects"))}</span>
    <textarea class="ds-textarea" name="redirect_uris" rows="2" spellcheck="false" autocapitalize="none">${esc(now === "oidc" ? s.redirect_uris.join("\n") : "")}</textarea>
    <span class="ds-hint">${esc(t("services.redirects_hint"))}</span></label>
    ${now !== "none" ? "" : `<label class="ds-check"><input type="checkbox" name="public"> <span>${esc(t("services.public"))}</span></label>`}
    ${field(ctx, "services.logout", "logout_uri", s?.logout_uri, 'type="url" maxlength="2000" placeholder="https://" spellcheck="false"', "services.logout_hint")}</div>
    <div data-for="forward">${field(ctx, "services.host", "host", s?.forward_host, 'maxlength="260" spellcheck="false" autocapitalize="none"', "services.host_hint")}</div>`;
}

const copyButton = (ctx, text, label) =>
  ` <button class="ds-btn" type="button" data-copy="${esc(text)}" aria-label="${esc(`${ctx.t("services.copy")}: ${label}`)}">${esc(ctx.t("services.copy"))}</button>`;

// What the app needs and who may sign in, read when the details open: most visits need neither.
async function fillConnect(ctx, details, name) {
  const { t } = ctx;
  const issuer = details.querySelector("[data-issuer]");
  const people = details.querySelector("[data-people]");
  if (!people || details.dataset.filled) return;
  details.dataset.filled = "1";
  let found;
  try {
    found = await ctx.json(`${API}/${encodeURIComponent(name)}/connect`);
  } catch (error) {
    delete details.dataset.filled; // opening it again asks again
    if (error.signin) return void ctx.signin();
    people.textContent = `${errorText(ctx, error)} `;
    return;
  }
  if (issuer) {
    issuer.innerHTML = found.issuer
      ? `<span class="mvd-code">${esc(found.issuer)}</span>${copyButton(ctx, found.issuer, t("services.issuer"))}<br><span class="ds-hint">${esc(t("services.issuer_hint"))}</span>`
      : esc(t("services.no_issuer"));
  }
  // Without the right to read who has which rights the names are not in the answer.
  if (found.people) people.innerHTML = `${esc(found.people.join(", ") || t("services.nobody"))}<br>`;
}

// What the form says, as the API takes it; only the fields that apply.
function bodyOf(form) {
  const data = new FormData(form);
  const text = (name) => (data.get(name) || "").trim();
  const signIn = data.get("sign_in");
  const uris = {
    none: [],
    oidc: text("redirect_uris").split(/\s+/).filter(Boolean),
    forward: [`https://${text("host").toLowerCase()}${CALLBACK}`],
  }[signIn];
  return {
    label: text("label") || null,
    url: text("url") || null,
    redirect_uris: uris,
    logout_uri: signIn === "oidc" ? text("logout_uri") || null : null,
    forward: signIn === "forward",
    // Only asked while the service has no sign-in yet: does it get a secret?
    ...(signIn === "oidc" && form.elements.public ? { confidential: !data.get("public") } : {}),
  };
}

// Show the part that belongs to the chosen way to sign in, and require its one field.
function bindChoice(form) {
  const show = () => {
    const chosen = new FormData(form).get("sign_in");
    for (const part of form.querySelectorAll("[data-for]")) part.hidden = part.dataset.for !== chosen;
    form.elements.redirect_uris.required = chosen === "oidc";
    form.elements.host.required = chosen === "forward";
    // Turning sign-in off ends every sign-in at once: say so before it is saved.
    const warning = form.querySelector("[data-off]");
    if (warning) warning.textContent = chosen === "none" ? warning.dataset.off : "";
  };
  for (const radio of form.querySelectorAll("[name=sign_in]")) radio.addEventListener("change", show);
  show();
}

function serviceRow(ctx, s, canManage, open) {
  const { t } = ctx;
  const state = t(s.disabled ? "services.disabled" : "services.active");
  const link = linkable(s.url)
    ? `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.url)}<span class="ds-visually-hidden"> ${esc(t("services.new_tab"))}</span></a>`
    : `<span class="ds-muted">${esc(t("services.no_url"))}</span>`;
  const signIn = t(`services.state.${s.sign_in}`);
  const facts = [
    [t("services.name"), `<span class="mvd-code">${esc(s.name)}</span>`],
    ...(s.sign_in === "none" ? [] : [
      ...(s.sign_in === "oidc" ? [[t("services.issuer"), '<span data-issuer></span>']] : []),
      [t("services.client_id"), `<span class="mvd-code">${esc(s.client_id)}</span>${s.sign_in === "oidc" ? copyButton(ctx, s.client_id, t("services.client_id")) : ""}`],
      [t("services.redirects"), s.redirect_uris.map((u) => `<span class="mvd-code">${esc(u)}</span>`).join("<br>")],
      ...(s.sign_in === "oidc" ? [[t("services.secret"), esc(t(s.confidential ? "services.secret.set" : "services.secret.none"))]] : []),
      ...(s.old_secret_until ? [[t("services.old_secret"), esc(t("services.old_secret.until", { when: formatDateTime(s.old_secret_until) }))]] : []),
      [t("services.who"), `<span data-people></span>${esc(t("services.who_text", { scope: `service:${s.name}` }))} <a href="#/roles">${esc(t("services.who_link"))}</a>`],
    ]),
  ];
  const manage = !canManage ? "" : `<details class="mvd-services__change"><summary>${esc(t("services.change"))}</summary><form class="mvd-route-form" data-change="${esc(s.name)}">${commonFields(ctx, s)}
      ${s.sign_in === "none" ? "" : `<p class="mvd-services__off" role="alert" data-off="${esc(t("services.off_warning"))}"></p>`}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("services.save"))}</button></div></form></details>
    <div class="mvd-form-actions">
      ${s.sign_in === "oidc" ? `<button class="ds-btn" type="button" data-secret="${esc(s.name)}">${esc(t("services.new_secret"))}</button>` : ""}
      <button class="ds-btn" type="button" data-toggle="${s.disabled ? "enable" : "disable"}" data-name="${esc(s.name)}">${esc(t(s.disabled ? "services.enable" : "services.disable"))}</button></div>
    ${s.sign_in === "oidc" ? `<p class="ds-hint">${esc(t("services.new_secret_hint"))}</p>` : ""}
    <p class="ds-hint">${esc(t(s.disabled ? "services.enable_hint" : "services.disable_hint"))}</p>`;
  return `<li class="ds-card mvd-route" data-service="${esc(s.name)}">${quietIcon(ctx, s.disabled ? "clock" : "circle-check", state)}
    <div class="mvd-route__body"><strong>${esc(shownName(s))}</strong>${link}
    <span class="ds-muted">${s.sign_in === "none" ? "" : `${ctx.icons.get("key-round") || ""} `}${esc(signIn)}${s.disabled ? ` · ${esc(state)}` : ""}</span>
    <details class="mvd-services__details" ${groupAttr("services", "services")}${open ? " open" : ""}><summary aria-label="${esc(t("services.details_named", { name: shownName(s) }))}">${esc(t("services.details"))}</summary>
    <dl class="mvd-mon-facts">${facts.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>${manage}</details>
    <p class="mvd-settings__said" role="status"></p></div></li>`;
}

function secretBox(ctx, entry) {
  return `<div class="ds-callout ds-callout--success"><div class="mvd-services__secret">
    <p><strong>${esc(ctx.t("services.secret_for", { name: entry.shown }))}</strong></p>
    <p>${esc(ctx.t("services.secret_once"))}</p>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("services.client_id"))}</span>
    <input class="ds-input" readonly value="${esc(entry.client)}"></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("services.secret"))}</span>
    <input class="ds-input" readonly value="${esc(entry.secret)}"></label>
    <div class="mvd-form-actions"><button class="ds-btn" type="button" data-copied="${esc(entry.name)}">${esc(ctx.t("services.copied"))}</button></div></div></div>`;
}

export async function showServices(ctx, open = "") {
  const { main, t, json } = ctx;
  await Promise.all(ICONS.map(ctx.loadIcon));
  const [me, services] = await Promise.all([json("/api/core/me"), json(API)]);
  const canManage = me.actions.includes("core.service.manage");
  // Only the person who made it sees a secret again; another sign-in in this tab never does.
  for (const [key, entry] of unseen) if (entry.by !== me.id) unseen.delete(key);
  const add = !canManage ? "" : addPanel({ id: "services-add", label: t("services.add"), body: `<form class="mvd-route-form ds-card" data-add>
    ${field(ctx, "services.name", "name", "", `required maxlength="48" pattern="${NAME_PATTERN}" autocapitalize="none" spellcheck="false"`, "services.name_hint")}
    ${commonFields(ctx, null)}
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("services.add_now"))}</button></div><p class="mvd-settings__said" role="status" data-said></p></form>` });
  const shown = [...services].sort((a, b) => a.disabled - b.disabled || shownName(a).localeCompare(shownName(b)));
  main.innerHTML = `<h1>${esc(t("services.title"))}</h1><p>${esc(t("services.intro"))}</p>
    <p id="services-status" class="mvd-settings__said" role="status"></p>
    ${[...unseen.values()].map((entry) => secretBox(ctx, entry)).join("")}${add}
    ${shown.length ? `<ul class="mvd-routes">${shown.map((s) => serviceRow(ctx, s, canManage, s.name === open)).join("")}</ul>` : `<p>${esc(t(canManage ? "services.empty" : "services.empty_read"))}</p>`}<section class="mvd-mon-section" data-modules></section>`;

  const rowOf = (name) => (name ? main.querySelector(`[data-service="${CSS.escape(name)}"]`) : null);
  // The answer shows next to the service it is about, or on top when there is none.
  const say = (text, name = "") => {
    const line = rowOf(name)?.querySelector("[role=status]") || document.getElementById("services-status");
    if (line) line.textContent = text; // no line: the person went to another page meanwhile
  };
  const send = (path, method, body) =>
    json(`${API}${path}`, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
  const path = (name) => `/${encodeURIComponent(name)}`;
  // One request at a time per control. ``name`` is the service the answer belongs to.
  const act = async (control, name, call, done) => {
    if (control.dataset.busy) return;
    control.dataset.busy = "1";
    try {
      const key = await call();
      const scroll = window.scrollY;
      await showServices(ctx, name);
      window.scrollTo(0, scroll);
      const again = rowOf(name);
      (again?.querySelector("[role=status]") || document.getElementById("services-status")).textContent = t(key || done);
      again?.querySelector("summary")?.focus({ preventScroll: true });
      const fresh = main.querySelector(`[data-copied="${CSS.escape(name)}"]`);
      if (key === "services.secret_made" && fresh) fresh.closest(".ds-callout").querySelectorAll("input")[1].focus();
    } catch (error) {
      delete control.dataset.busy;
      if (error.signin) return ctx.signin();
      const own = control.querySelector?.("[data-said]");
      if (own) own.textContent = errorText(ctx, error);
      else say(errorText(ctx, error), name);
    }
  };
  const keep = (service, secret) =>
    unseen.set(service.name, { name: service.name, shown: shownName(service), client: service.client_id, secret, by: me.id });

  // A new or changed service may come with a secret, shown once.
  const kept = (service) => {
    if (!service.client_secret) return "";
    keep(service, service.client_secret);
    return "services.secret_made";
  };

  bindAddPanels(main);
  for (const form of main.querySelectorAll("form")) bindChoice(form);
  main.querySelector("form[data-add]")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = event.target;
    const name = new FormData(form).get("name").trim();
    act(form, name, async () => kept(await send("", "POST", { ...bodyOf(form), name })), "services.added");
  });
  for (const form of main.querySelectorAll("form[data-change]")) {
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      act(form, form.dataset.change, async () => kept(await send(path(form.dataset.change), "PUT", bodyOf(form))), "services.saved");
    });
  }
  for (const details of main.querySelectorAll(".mvd-services__details")) {
    const { service } = details.closest("[data-service]").dataset;
    const fill = () => { if (details.open) fillConnect(ctx, details, service); };
    details.addEventListener("toggle", fill);
    fill();
    // On the list itself: the address and its button come later.
    details.addEventListener("click", async (event) => {
      const button = event.target.closest("[data-copy]");
      if (!button) return;
      try {
        await navigator.clipboard.writeText(button.dataset.copy);
        button.textContent = t("services.copy_done"); // here too: on a phone the line below is far away
        button.removeAttribute("aria-label");
        say(t("services.copy_done"), service);
      } catch {
        say(t("services.copy_failed"), service);
      }
    });
  }
  for (const button of main.querySelectorAll("[data-secret]")) {
    button.addEventListener("click", () => act(button, button.dataset.secret, async () => {
      const answer = await send(`${path(button.dataset.secret)}/secret`, "POST");
      keep(services.find((s) => s.name === button.dataset.secret), answer.client_secret);
      return "services.secret_made";
    }));
  }
  for (const button of main.querySelectorAll("[data-toggle]")) {
    const { toggle, name } = button.dataset;
    button.addEventListener("click", () =>
      act(button, name, () => send(`${path(name)}/${toggle}`, "POST").then(() => ""), toggle === "enable" ? "services.enabled" : "services.disabled_done"));
  }
  for (const button of main.querySelectorAll("[data-copied]")) {
    button.addEventListener("click", () => {
      unseen.delete(button.dataset.copied);
      button.closest(".ds-callout").remove();
      // The button is gone: give focus to the service the secret was for.
      rowOf(button.dataset.copied)?.querySelector("summary")?.focus();
    });
  }
  await showModules(ctx, main.querySelector("[data-modules]"), me);
}
