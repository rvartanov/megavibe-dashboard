// The sign-in page for estate services (ADR 0005): a service sent the browser here because
// the person was not signed in to MVD, or the service asked for a fresh (passkey) sign-in.
// The app shell signs the person in first; this page then goes on to the address the server
// built. It never follows an address from the page address.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";

function requestId() {
  const query = location.hash.split("?")[1] || "";
  const id = new URLSearchParams(query).get("request") || "";
  return /^oidr_[0-9a-f]{24}$/.test(id) ? id : "";
}

function problem(ctx, key) {
  ctx.main.innerHTML = `<h1>${esc(ctx.t("oidc.title"))}</h1>
    ${figurePage(`<p class="ds-callout ds-callout--danger" role="alert">${esc(ctx.t(key))}</p>`)}`;
}

export async function showOidc(ctx) {
  const { main, t, json } = ctx;
  const id = requestId();
  if (!id) return problem(ctx, "oidc.error.expired");
  let answer;
  try {
    answer = await json(`/api/core/oidc/requests/${id}`);
  } catch (error) {
    if (error.signin) throw error;
    return problem(ctx, error.status === 404 ? "oidc.error.expired" : "oidc.error.generic");
  }
  const name = answer.service;
  if (!answer.need) {
    main.innerHTML = `<h1>${esc(t("oidc.title"))}</h1><p role="status">${esc(t("oidc.continuing", { name }))}</p>`;
    location.assign(answer.continue);
    return;
  }
  const text = answer.need === "passkey" ? "oidc.passkey" : "oidc.fresh";
  main.innerHTML = `<h1>${esc(t("oidc.title"))}</h1><p>${esc(t(text, { name }))}</p>
    ${ctx.passkey ? `<button class="ds-btn ds-btn--primary mvd-oidc-passkey" type="button">${esc(t("oidc.passkey_button"))}</button>`
      : `<p>${esc(t("oidc.no_passkey"))}</p>`}
    <button class="ds-btn mvd-oidc-sign-out" type="button">${esc(t("oidc.sign_out"))}</button>
    <p class="mvd-oidc-status" role="status"></p>`;
  main.querySelector(".mvd-oidc-passkey")?.addEventListener("click", async () => {
    try {
      await ctx.passkey();
      await showOidc(ctx);
    } catch {
      main.querySelector(".mvd-oidc-status").textContent = t("oidc.error.generic");
    }
  });
  main.querySelector(".mvd-oidc-sign-out").addEventListener("click", async () => {
    // Keep this address: after signing in, the page comes back to the same request.
    await fetch("/api/core/session", { method: "DELETE" }).catch(() => null);
    location.reload();
  });
}
