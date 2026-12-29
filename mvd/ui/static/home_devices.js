// Devices at home (issue #382): what is on the network and has no agent of its own. Added devices
// are watched; the found ones are only listed. Of a phone only the last time it was seen is known.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { formatDateTime } from "/static/ds/js/i18n.js";
import { esc } from "/static/ds/js/nav.js";

const API = "/api/monitoring/devices";
const CODES = ["personal", "not_added", "has_alert", "open_incident", "unknown_machine", "import_first", "file_elsewhere"];

/** The state in words. Exported for the tests. */
export function stateText(t, device, when = formatDateTime) {
  if (!device.here) return t("home_devices.state.away", { when: when(device.last_seen) });
  return device.since ? t("home_devices.state.since", { when: when(device.since) }) : t("home_devices.state.here");
}

const nameOf = (t, d) => d.name || t("home_devices.unnamed", { address: d.address });
const kindOf = (t, d) => t(d.kind ? `home_devices.kind.${d.kind}` : "home_devices.kind.unknown");

function errorText(t, error) {
  const code = error?.detail?.code;
  if (CODES.includes(code)) return t(`home_devices.error.${code}`);
  return t(error?.status === 403 ? "home_devices.error.forbidden" : "home_devices.error.failed");
}

function form(t, device, kinds, others) {
  const kind = `<option value="">${esc(t("home_devices.kind.unknown"))}</option>` + kinds.map((k) =>
    `<option value="${esc(k)}"${k === device.kind ? " selected" : ""}>${esc(t(`home_devices.kind.${k}`))}</option>`).join("");
  const merge = others.length ? `<form class="mvd-form-actions" data-merge>
      <label>${esc(t("home_devices.merge.label"))}
        <select class="ds-input" name="into" required><option value=""></option>${others.map((o) =>
    `<option value="${esc(o.id)}">${esc(nameOf(t, o))} · ${esc(o.address)}</option>`).join("")}</select></label>
      <button class="ds-btn" type="submit">${esc(t("home_devices.merge"))}</button>
      <span class="ds-muted">${esc(t("home_devices.merge.hint"))}</span></form>` : "";
  return `<details><summary>${esc(t(device.added ? "home_devices.edit" : "home_devices.add"))}</summary>
    <form data-save>
      <p><label>${esc(t("home_devices.name"))} <input class="ds-input" name="name" maxlength="80" value="${esc(device.own_name || "")}" placeholder="${esc(device.name || "")}"></label></p>
      <p><label>${esc(t("home_devices.kind"))} <select class="ds-input" name="kind">${kind}</select></label></p>
      <p><label><input type="checkbox" name="alert"${device.alert ? " checked" : ""}> ${esc(t("home_devices.alert"))}</label></p>
      <p class="ds-muted">${esc(t("home_devices.alert.hint"))}</p>
      <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t(device.added ? "home_devices.save" : "home_devices.add"))}</button>
      ${device.added ? `<button class="ds-btn" type="button" data-remove>${esc(t("home_devices.remove"))}</button>` : ""}</p>
    </form>${merge}</details>`;
}

function row(t, device, found) {
  const others = [...found.added, ...found.found].filter((o) => o.id !== device.id);
  const facts = [kindOf(t, device), device.address, device.alert ? t("home_devices.mails") : ""].filter(Boolean);
  return `<li class="ds-card" data-device="${esc(device.id)}">
    <p><strong>${esc(nameOf(t, device))}</strong> <span class="ds-muted">· ${facts.map(esc).join(" · ")}</span></p>
    <p>${esc(stateText(t, device))}</p>
    ${device.changing ? `<p class="ds-muted">${esc(t("home_devices.changing"))}</p>` : ""}
    ${found.can_manage ? form(t, device, found.kinds, others) : ""}</li>`;
}

/** What the form asks for. Exported for the tests. */
export function changeOf(form, device) {
  const kind = form.elements.kind.value;
  const alert = form.elements.alert.checked;
  const body = { name: form.elements.name.value, kind };
  // Untouched, MVD chooses for a new device: on for a router, off for the rest.
  if (alert !== device.alert) body.alert = alert;
  return body;
}

export async function showHomeDevices(ctx) {
  const { main, t, json } = ctx;
  let said = "";
  const draw = async () => {
    const found = await json(API);
    const list = (title, items, none) => `<section><h2>${esc(t(title))}</h2>${items.length
      ? `<ul class="mvd-routes">${items.map((d) => row(t, d, found)).join("")}</ul>` : `<p class="ds-muted">${esc(t(none))}</p>`}</section>`;
    main.innerHTML = `<h1>${esc(t("home_devices.title"))}</h1><p class="ds-muted">${esc(t("home_devices.intro"))}</p>
      <p data-notice role="status" tabindex="-1">${esc(said)}</p>
      ${list("home_devices.added", found.added, "home_devices.added.none")}
      ${list("home_devices.found", found.found, "home_devices.found.none")}`;
    const all = new Map([...found.added, ...found.found].map((d) => [d.id, d]));
    for (const item of main.querySelectorAll("[data-device]")) wire(item, all.get(item.dataset.device));
  };
  const attempt = async (button, path, method, body, done) => {
    button.disabled = true;
    try {
      await json(`${API}/${path}`, { method, body: JSON.stringify(body) });
      said = t(done);
      await draw();
      main.querySelector("[data-notice]").focus?.();
    } catch (error) {
      if (error.signin) { ctx.signin(); return; }
      main.querySelector("[data-notice]").textContent = errorText(t, error);
      button.disabled = false;
    }
  };
  function wire(item, device) {
    const id = encodeURIComponent(device.id);
    item.querySelector("[data-save]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const target = event.currentTarget;
      const body = changeOf(target, device);
      attempt(target.querySelector("[type=submit]"), device.added ? id : `${id}/add`, device.added ? "PUT" : "POST", body,
        device.added ? "home_devices.saved" : "home_devices.was_added");
    });
    item.querySelector("[data-remove]")?.addEventListener("click", (event) =>
      attempt(event.currentTarget, `${id}/remove`, "POST", {}, "home_devices.was_removed"));
    item.querySelector("[data-merge]")?.addEventListener("submit", (event) => {
      event.preventDefault();
      const target = event.currentTarget;
      attempt(target.querySelector("button"), `${id}/merge`, "POST", { into: target.elements.into.value }, "home_devices.merged");
    });
  }
  await draw();
}
