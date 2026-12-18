// The OAuth consent page (ADR 0003 decision 9a): an MCP client asks for access, the
// signed-in person picks the role it gets, or says no. The server builds the address to go
// back to from what it checked; this page only follows it.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";

const API = "/api/core";
// The same rule as mvd.core.identity.NAME.
const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";

function requestId() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("request") || "";
  return /^oar_[0-9a-f]{24}$/.test(id) ? id : "";
}

// A name suggestion from the client's own name: lower case, safe characters only.
function suggestName(text) {
  const slug = String(text).toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[^a-z0-9]+/, "").slice(0, 40);
  return slug || "mcp-client";
}

function errorText(ctx, error) {
  if (error?.detail?.code === "approval_required") return ctx.t("oauth.error.approval_required");
  if (error?.status === 404) return ctx.t("oauth.error.expired");
  if (error?.status === 403) return ctx.t("oauth.error.forbidden");
  if (error?.status === 400 && typeof error.detail === "string") return ctx.t("oauth.error.refused", { reason: error.detail });
  return ctx.t("oauth.error.generic");
}

function signInAgain(ctx) {
  const { main, t } = ctx;
  main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1><p role="alert">${esc(t("oauth.sign_in_again"))}</p>
    <button class="ds-btn ds-btn--primary" type="button">${esc(t("oauth.sign_in_again_button"))}</button>`;
  main.querySelector("button").addEventListener("click", async () => {
    // Keep this address: after signing in, the page comes back to the same request.
    await fetch("/api/core/session", { method: "DELETE" }).catch(() => null);
    location.reload();
  });
}

export async function showOAuth(ctx) {
  const { main, t } = ctx;
  const id = requestId();
  if (!id) {
    main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1><p class="ds-callout ds-callout--warning">${esc(t("oauth.error.expired"))}</p>`;
    return;
  }
  let request;
  let roles;
  try {
    request = await ctx.json(`${API}/oauth/requests/${id}`);
    roles = (await ctx.json(`${API}/estate/roles`)).filter((r) => r.active);
  } catch (error) {
    if (error.signin) throw error;
    if (error.status === 403 && !error.detail?.code) return signInAgain(ctx);
    main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1><p class="ds-callout ds-callout--warning" role="alert">${esc(errorText(ctx, error))}</p>`;
    return;
  }
  const client = request.client;
  const from = client.host ? t("oauth.from_host", { host: client.host }) : t("oauth.from_this_computer");
  const roleOptions = roles.map((r) => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join("");
  main.innerHTML = `<h1>${esc(t("oauth.title"))}</h1>
    <section class="ds-card">
      <h2>${esc(t("oauth.asks", { name: client.name }))}</h2>
      <p>${esc(from)}</p>
      <p class="ds-muted">${esc(t("oauth.name_is_claimed"))}</p>
      ${client.registered ? `<p class="ds-callout ds-callout--warning">${esc(t("oauth.registered_warning"))}</p>` : ""}
      <p class="ds-muted">${esc(t("oauth.goes_back_to", { host: request.redirect_host || t("oauth.this_computer") }))}</p>
    </section>
    <p id="oauth-status" role="status"></p>
    ${roles.length ? `<form class="mvd-route-form">
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.role"))}</span>
      <select class="ds-select" name="role" required>${roleOptions}</select>
      <span class="ds-hint">${esc(t("oauth.role_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.name"))}</span>
      <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(suggestName(client.name))}">
      <span class="ds-hint">${esc(t("oauth.name_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("oauth.days"))}</span>
      <input class="ds-input" name="days" type="number" min="1" max="365" value="90" required>
      <span class="ds-hint">${esc(t("oauth.days_hint", { minutes: request.access_minutes }))}</span></label>
      <div class="mvd-form-actions">
        <button class="ds-btn ds-btn--primary" type="submit">${esc(t("oauth.allow"))}</button>
        <button class="ds-btn" type="button" data-deny>${esc(t("oauth.deny"))}</button>
      </div></form>`
    : `<p class="ds-callout ds-callout--info">${esc(t("oauth.no_roles"))}</p>
      <div class="mvd-form-actions"><button class="ds-btn" type="button" data-deny>${esc(t("oauth.deny"))}</button></div>`}`;

  const say = (text) => { document.getElementById("oauth-status").textContent = text; };
  const decide = async (body) => {
    for (const button of main.querySelectorAll("button")) button.disabled = true;
    try {
      const answer = await ctx.json(`${API}/oauth/requests/${id}/decision`, { method: "POST", body: JSON.stringify(body) });
      say(t(body.approve ? "oauth.allowed" : "oauth.denied"));
      location.assign(answer.redirect);
    } catch (error) {
      for (const button of main.querySelectorAll("button")) button.disabled = false;
      if (error.status === 403 && !error.detail?.code) return signInAgain(ctx);
      say(errorText(ctx, error));
    }
  };
  main.querySelector("form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    decide({ approve: true, role: data.get("role"), name: data.get("name").trim(), days: Number(data.get("days")) });
  });
  main.querySelector("button[data-deny]").addEventListener("click", () => decide({ approve: false }));
}
