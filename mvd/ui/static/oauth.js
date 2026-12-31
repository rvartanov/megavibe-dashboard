// The OAuth consent page (ADR 0003 decision 9a): an MCP client asks for access, the
// signed-in person picks the role it gets, or says no. The server builds the address to go
// back to from what it checked; this page only follows it.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { refusalReason } from "/static/refusals.js";
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { refusalText } from "/static/access.js";
import { endSession } from "/static/page_person.js";

const API = "/api/core";
// The same rule as mvd.core.identity.NAME.
const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";

function requestId() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("request") || "";
  return /^oar_[0-9a-f]{24}$/.test(id) ? id : "";
}

// The most separate rights one connection gets (``OAuthDecision.grants`` on the server).
const MAX_RIGHTS = 30;
// One connection can carry several roles (plan step 0c): the first and at most this many more.
const MAX_ALSO = 4;

function errorText(ctx, error) {
  if (error?.detail?.code === "approval_required") return ctx.t("oauth.error.approval_required");
  if (error?.detail?.code === "rights_need_approval") return ctx.t("oauth.error.rights_need_approval");
  if (error?.detail?.code === "roles_need_approval") return ctx.t("oauth.error.roles_need_approval");
  const refusal = refusalText(ctx, error);
  if (refusal) return refusal;
  if (error?.status === 404) return ctx.t("oauth.error.expired");
  if (error?.status === 403) return ctx.t("oauth.error.forbidden");
  if (error?.status === 400 && typeof error.detail === "string") return ctx.t("oauth.error.refused", { reason: refusalReason(ctx, error.detail) });
  return ctx.t("oauth.error.generic");
}

// The session is too old, or was not started with a passkey or a password and second step.
// A right this person does not have ("not allowed: ...") is not solved by signing in again.
export function needsSignIn(error) {
  if (error?.status !== 403) return false;
  if (error.detail?.code) return error.detail.code === "strong_sign_in";
  return !String(error.detail ?? "").startsWith("not allowed:");
}

function signInAgain(ctx) {
  const { main, t } = ctx;
  main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1><p role="alert">${esc(t("oauth.sign_in_again"))}</p>
    <button class="ds-btn ds-btn--primary" type="button">${esc(t("oauth.sign_in_again_button"))}</button>`;
  main.querySelector("button").addEventListener("click", async () => {
    // Keep this address: after signing in, the page comes back to the same request.
    await endSession();
    location.reload();
  });
}

// Separate rights: every action, grouped per domain; one the person does not hold is shown
// greyed with the reason, because nobody gives what they do not have.
function rightsPicker(ctx, actions) {
  const { t } = ctx;
  const groups = new Map();
  for (const a of actions) {
    if (!groups.has(a.domain)) groups.set(a.domain, []);
    groups.get(a.domain).push(a);
  }
  return [...groups].map(([domain, list]) => `<details class="mvd-rights"><summary>${esc(t(domain === "ui" ? "domain.reception" : `domain.${domain}`))}</summary>
    ${list.map((a) => `<label class="ds-check"><input type="checkbox" name="action" value="${esc(a.name)}" ${a.held ? "" : "disabled"}>
      <span>${esc(t(a.label))}${a.risk === "risky" ? ` <span class="ds-muted">(${esc(t("oauth.risky"))})</span>` : ""}${a.held ? "" : ` <span class="ds-muted">${esc(t("oauth.not_held"))}</span>`}</span></label>`).join("")}
  </details>`).join("");
}

export async function showOAuth(ctx) {
  const { main, t } = ctx;
  const id = requestId();
  if (!id) {
    main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1>${figurePage(`<p class="ds-callout ds-callout--warning">${esc(t("oauth.error.expired"))}</p>`)}`;
    return;
  }
  let request;
  let roles;
  let actions;
  try {
    request = await ctx.json(`${API}/oauth/requests/${id}`);
    roles = (await ctx.json(`${API}/estate/roles`)).filter((r) => r.active);
    actions = await ctx.json(`${API}/actions`);
  } catch (error) {
    if (error.signin) throw error;
    if (needsSignIn(error)) return signInAgain(ctx);
    main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1>${figurePage(`<p class="ds-callout ds-callout--warning" role="alert">${esc(errorText(ctx, error))}</p>`)}`;
    return;
  }
  const client = request.client;
  const existing = request.existing || [];
  const from = client.host ? t("oauth.from_host", { host: client.host }) : t("oauth.from_this_computer");
  main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1>
    <section class="ds-card">
      <h2>${esc(t("oauth.asks", { name: client.name }))}</h2>
      <p>${esc(from)}</p>
      <p class="ds-muted">${esc(t("oauth.name_is_claimed"))}</p>
      ${client.registered ? `<p class="ds-callout ds-callout--warning">${esc(t("oauth.registered_warning"))}</p>` : ""}
      <p class="ds-muted">${esc(t("oauth.goes_back_to", { host: request.redirect_host || t("oauth.this_computer") }))}</p>
    </section>
    <form class="mvd-route-form">
      ${existing.length ? `<fieldset class="ds-field"><legend class="ds-label">${esc(t("oauth.who"))}</legend>
      <label class="ds-check"><input type="radio" name="who" value="new" checked> ${esc(t("oauth.who_new"))}</label>
      <label class="ds-check"><input type="radio" name="who" value="existing"> ${esc(t("oauth.who_existing"))}</label></fieldset>
      <div data-who="existing" hidden><label class="ds-field"><span class="ds-label">${esc(t("oauth.existing"))}</span>
      <select class="ds-select" name="replaces">${existing.map((a) => `<option value="${esc(a.id)}"${a.keys ? " data-keys" : ""}>${esc(`${a.name} (${a.roles.join(", ")})`)}${a.same_app ? ` ${esc(t("oauth.same_app"))}` : ""}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("oauth.existing_hint"))}</span></label>
      <p class="ds-callout ds-callout--warning" data-keys hidden>${esc(t("oauth.existing_keys"))}</p></div>` : ""}
      <div data-who="new"><fieldset class="ds-field"><legend class="ds-label">${esc(t("oauth.gets"))}</legend>
      <label class="ds-check"><input type="radio" name="kind" value="role" ${roles.length ? "checked" : "disabled"}> ${esc(t("oauth.gets_role"))}</label>
      <label class="ds-check"><input type="radio" name="kind" value="rights" ${roles.length ? "" : "checked"}> ${esc(t("oauth.gets_rights"))}</label></fieldset>
      <div data-kind="role" ${roles.length ? "" : "hidden"}>
      <fieldset class="ds-field"><legend class="ds-label">${esc(t("oauth.roles"))}</legend>
      ${roles.map((r, i) => `<label class="ds-check"><input type="checkbox" name="role" value="${esc(r.id)}" ${i === 0 ? "checked" : ""}> ${esc(r.name)}</label>`).join("")}
      <span class="ds-hint">${esc(t("oauth.roles_hint", { max: String(MAX_ALSO + 1) }))}</span></fieldset></div>
      <div data-kind="rights" ${roles.length ? "hidden" : ""}>
      <p class="ds-hint">${esc(t("oauth.rights_hint", { max: String(MAX_RIGHTS) }))}</p>
      ${rightsPicker(ctx, actions)}
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.mode"))}</span>
      <select class="ds-select" name="mode">
        <option value="free">${esc(t("oauth.mode.free"))}</option>
        <option value="report">${esc(t("oauth.mode.report"))}</option>
        <option value="approve">${esc(t("oauth.mode.approve"))}</option>
      </select><span class="ds-hint">${esc(t("oauth.mode_hint"))}</span></label></div>
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.name"))}</span>
      <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(request.suggested_name)}">
      <span class="ds-hint">${esc(t("oauth.name_hint"))}</span></label></div>
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.days"))}</span>
      <input class="ds-input" name="days" type="number" min="1" max="365" value="90" required>
      <span class="ds-hint">${esc(t("oauth.days_hint", { minutes: request.access_minutes }))}</span></label>
      <p id="oauth-status" role="status"></p>
      <div class="mvd-form-actions">
        <button class="ds-btn ds-btn--primary" type="submit">${esc(t("oauth.allow"))}</button>
        <button class="ds-btn" type="button" data-deny>${esc(t("oauth.deny"))}</button>
      </div></form>`;

  // Right above the buttons: on a phone the top of this page is far out of sight.
  const say = (text) => { document.getElementById("oauth-status").textContent = text; };
  const decide = async (body) => {
    for (const button of main.querySelectorAll("button")) button.disabled = true;
    try {
      const answer = await ctx.json(`${API}/oauth/requests/${id}/decision`, { method: "POST", body: JSON.stringify(body) });
      say(t(body.approve ? "oauth.allowed" : "oauth.denied"));
      location.assign(answer.redirect);
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      for (const button of main.querySelectorAll("button")) button.disabled = false;
      if (needsSignIn(error)) return signInAgain(ctx);
      say(errorText(ctx, error));
    }
  };
  const form = main.querySelector("form");
  for (const radio of form.querySelectorAll('input[name="kind"]')) {
    radio.addEventListener("change", () => {
      for (const part of form.querySelectorAll("[data-kind]")) part.hidden = part.dataset.kind !== radio.value;
    });
  }
  for (const radio of form.querySelectorAll('input[name="who"]')) {
    radio.addEventListener("change", () => {
      for (const part of form.querySelectorAll("[data-who]")) part.hidden = part.dataset.who !== radio.value;
      form.querySelector('input[name="name"]').disabled = radio.value === "existing"; // else the browser asks for it
    });
  }
  const which = form.querySelector("select[name=replaces]");
  const keys = () => { form.querySelector("p[data-keys]").hidden = !which.selectedOptions[0]?.hasAttribute("data-keys"); };
  if (which) {
    which.addEventListener("change", keys);
    keys();
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    if (data.get("who") === "existing") return decide({ approve: true, replaces: data.get("replaces"), days: Number(data.get("days")) });
    const base = { approve: true, name: data.get("name").trim(), days: Number(data.get("days")) };
    if (data.get("kind") === "role") {
      const [role, ...also] = data.getAll("role");
      if (!role) return say(t("oauth.roles_none"));
      if (also.length > MAX_ALSO) return say(t("oauth.roles_too_many", { max: String(MAX_ALSO + 1) }));
      return decide({ ...base, role, also });
    }
    const picked = data.getAll("action");
    if (!picked.length) return say(t("oauth.rights_none"));
    if (picked.length > MAX_RIGHTS) return say(t("oauth.rights_too_many", { max: String(MAX_RIGHTS) }));
    const mode = data.get("mode");
    decide({ ...base, grants: picked.map((pattern) => ({ pattern, mode })) });
  });
  main.querySelector("button[data-deny]").addEventListener("click", () => decide({ approve: false }));
}
