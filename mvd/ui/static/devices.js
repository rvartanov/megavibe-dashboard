// Where you are signed in (docs/sign-in.md): the devices on the account page, what is
// remembered, and signing one out. Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";

const API = "/api/core/account/devices";

function row(t, d) {
  const name = d.device || t("devices.unknown");
  const lines = [
    d.current ? t("devices.current") : t("devices.seen", { when: formatDateTime(d.last_seen_at) }),
    d.remembered ? t("devices.remembered", { date: formatDay(d.expires_at) }) : t("devices.not_remembered"),
  ];
  return `<li class="ds-card"><span><strong>${esc(name)}</strong><br><span class="ds-muted">${lines.map(esc).join("<br>")}</span></span>
    ${d.current ? "" : `<button class="ds-btn" type="button" data-end="${esc(d.id)}" aria-label="${esc(t("devices.end_named", { name }))}">${esc(t("devices.end"))}</button>`}</li>`;
}

/** remember: signs in again and keeps this device signed in; null when that is not possible. */
export async function showDevices(box, { t, json, signin, remember }) {
  let devices;
  try {
    ({ devices } = await json(API));
  } catch (error) {
    if (error.signin) return signin();
    box.hidden = true; // signed in with a token: that shows no devices
    return;
  }
  const here = devices.find((d) => d.current);
  box.innerHTML = `<h2 id="devices-title">${esc(t("devices.title"))}</h2><p>${esc(t("devices.intro"))}</p>
    <p role="status" id="devices-status"></p>
    ${remember && here && !here.remembered ? `<p><button class="ds-btn ds-btn--primary" type="button" data-remember>${esc(t("devices.remember"))}</button></p>` : ""}
    <ul class="mvd-passkeys" aria-labelledby="devices-title">${devices.map((d) => row(t, d)).join("")}</ul>
    ${devices.length > 1 ? `<button class="ds-btn" type="button" data-end-others>${esc(t("devices.end_others"))}</button>` : ""}`;
  const run = async (button, work, said) => {
    button.disabled = true;
    try {
      if ((await work()) === false) {
        button.disabled = false;
        return;
      }
      await showDevices(box, { t, json, signin, remember });
      box.querySelector("#devices-status").textContent = t(said);
    } catch (error) {
      if (error.signin) return signin();
      button.disabled = false;
      box.querySelector("#devices-status").textContent = t("error.load");
    }
  };
  box.querySelector("[data-remember]")?.addEventListener("click", (event) =>
    run(event.currentTarget, remember, "devices.remember_done"));
  box.querySelector("[data-end-others]")?.addEventListener("click", (event) =>
    run(event.currentTarget, () => json(API, { method: "DELETE" }), "devices.ended"));
  for (const button of box.querySelectorAll("[data-end]")) {
    button.addEventListener("click", () =>
      run(button, () => json(`${API}/${encodeURIComponent(button.dataset.end)}`, { method: "DELETE" }), "devices.ended"));
  }
}
