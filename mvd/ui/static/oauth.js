// The OAuth consent page (ADR 0003 decision 9a): an MCP client asks for access, the
// signed-in person picks the role it gets, or says no. The server builds the address to go
// back to from what it checked; this page only follows it.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { refusalReason } from "/static/refusals.js";
import { bindSees, loadPlaces, picked, placesOf, seesField } from "/static/sees.js";
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { refusalText, rights } from "/static/access.js";
import { loadModules, modulesField } from "/static/modules.js";
import { endSession } from "/static/page_person.js";
import { chosen, nameField, rightsField, rolesField } from "/static/connect.js";
import { bindDates, endField, endOf, wayEndOf } from "/static/ends.js";

const API = "/api/core";

function requestId() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("request") || "";
  return /^oar_[0-9a-f]{24}$/.test(id) ? id : "";
}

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
  let packages;
  let all;
  let modules;
  try {
    request = await ctx.json(`${API}/oauth/requests/${id}`);
    roles = (await ctx.json(`${API}/estate/roles`)).filter((r) => r.active);
    [actions, packages, all] = await Promise.all([ctx.json(`${API}/actions`), ctx.json(`${API}/packages`), loadPlaces(ctx)]);
    modules = await loadModules(ctx, (await rights(ctx)).may);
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
      <select class="ds-select" name="replaces">${existing.map((a) => `<option value="${esc(a.id)}"${a.keys ? " data-keys" : ""}>${esc(a.roles.length ? `${a.name} (${a.roles.join(", ")})` : a.name)}${a.same_app ? ` ${esc(t("oauth.same_app"))}` : ""}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("oauth.existing_hint"))}</span></label>
      <p class="ds-callout ds-callout--warning" data-keys hidden>${esc(t("oauth.existing_keys"))}</p></div>` : ""}
      <div data-who="new">${nameField(t, request.suggested_name)}
      ${rolesField(t, roles)}
      ${rightsField(t, actions, packages)}
      ${all ? seesField(t, all) : ""}${modulesField(t, modules)}</div>
      ${endField(ctx, { label: "ends.sign_in", start: "quarter", hint: t("oauth.days_hint", { minutes: request.access_minutes }) })}
      <div data-who="new">${endField(ctx, { label: "ends.gets", name: "gets" })}</div>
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
  bindDates(form);
  if (all) bindSees(form, () => picked(form, all, packages));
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
    if (data.get("who") === "existing") return decide({ approve: true, replaces: data.get("replaces"), ...wayEndOf(data) });
    const { gets, wrong } = chosen(t, data);
    if (wrong) return say(wrong);
    decide({ approve: true, name: data.get("name").trim(), ...wayEndOf(data), gets_end: endOf(data, "gets"), ...gets, ...placesOf(data), modules: data.getAll("module") });
  });
  main.querySelector("button[data-deny]").addEventListener("click", () => decide({ approve: false }));
}
