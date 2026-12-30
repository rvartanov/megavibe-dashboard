// Notifications on this device (ADR 0014): turn push on per device, send a test, see and
// remove your devices, choose push, mail or nothing per kind, and set your quiet hours.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const API = "/api/core/push";

function keyBytes(base64url) {
  const text = atob(base64url.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (base64url.length % 4)) % 4));
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
}

// A name for this device that a person recognises, without fingerprinting.
function deviceName() {
  const ua = navigator.userAgent;
  if (/iPhone/.test(ua)) return "iPhone";
  if (/iPad/.test(ua)) return "iPad";
  if (/Android/.test(ua)) return "Android";
  if (/Mac OS X/.test(ua)) return "Mac";
  if (/Windows/.test(ua)) return "Windows";
  if (/Linux/.test(ua)) return "Linux";
  return "Browser";
}

const supported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const standalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const appleMobile = () => /iPhone|iPad/.test(navigator.userAgent);

export async function registerWorker() {
  if (!("serviceWorker" in navigator)) return null;
  try {
    return await navigator.serviceWorker.register("/sw.js", { scope: "/" });
  } catch {
    return null;
  }
}

function deviceRow(ctx, d) {
  const { t } = ctx;
  const last = d.last_ok_at ? t("push.last_ok", { when: formatDateTime(d.last_ok_at) }) : t("push.never");
  return `<li class="ds-card" data-device="${esc(d.id)}">
    <p><strong>${esc(d.name)}</strong> <span class="ds-muted">${esc(last)}</span></p>
    <div class="mvd-form-actions">
      <button class="ds-btn" type="button" data-test>${esc(t("push.test"))}</button>
      <button class="ds-btn" type="button" data-remove>${esc(t("push.remove"))}</button>
    </div></li>`;
}

const WAYS = ["push", "mail", "both", "none"];
function choiceRow({ t }, c) {
  return `<label class="ds-field"><span class="ds-label">${esc(t(`push.kind.${c.event}`))}</span>
    <select class="ds-select" data-choice="${esc(c.event)}">${WAYS.map((w) => `<option value="${w}"${w === c.way ? " selected" : ""}>${esc(t(`push.way.${w}`))}</option>`).join("")}</select></label>`;
}

export async function showPush(ctx) {
  const { main, t, json } = ctx;
  const [state, devices, quiet, choices] = await Promise.all([json(API), json(`${API}/devices`), json(`${API}/quiet`), json(`${API}/choices`)]);
  let here = "";
  if (!state.enabled) {
    here = `<p class="ds-callout ds-callout--info">${esc(t("push.off_here"))}</p>`;
  } else if (!supported()) {
    here = `<p class="ds-callout ds-callout--info">${esc(t(appleMobile() && !standalone() ? "push.add_to_home" : "push.unsupported"))}</p>`;
  } else {
    here = `<div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" id="push-on">${esc(t("push.turn_on"))}</button></div>`;
  }
  main.innerHTML = `<h1>${esc(t("push.title"))}</h1><p>${esc(t("push.intro"))}</p>
    <section aria-labelledby="push-here"><h2 id="push-here">${esc(t("push.this_device"))}</h2>${here}
      <p id="push-status" role="status" class="ds-muted"></p></section>
    <section aria-labelledby="push-devices"><h2 id="push-devices">${esc(t("push.devices"))}</h2>
      ${devices.length ? `<ul class="mvd-approvals">${devices.map((d) => deviceRow(ctx, d)).join("")}</ul>` : `<p class="ds-muted">${esc(t("push.none"))}</p>`}</section>
    <section aria-labelledby="push-choice"><h2 id="push-choice">${esc(t("push.choice"))}</h2>
      <p class="ds-muted" id="push-choice-about">${esc(t("push.choice_about"))}</p>
      <div class="mvd-route-form" role="group" aria-labelledby="push-choice" aria-describedby="push-choice-about">${choices.map((c) => choiceRow(ctx, c)).join("")}</div>
      <p id="push-choice-status" role="status" class="ds-muted"></p></section>
    <section aria-labelledby="push-quiet"><h2 id="push-quiet">${esc(t("push.quiet"))}</h2>
      <p class="ds-muted">${esc(t("push.quiet_about"))}</p>
      <form id="push-quiet-form" class="mvd-route-form">
        <label class="ds-field"><span class="ds-label">${esc(t("push.quiet_from"))}</span>
          <input class="ds-input" type="time" name="from" value="${esc(quiet.from || "")}"></label>
        <label class="ds-field"><span class="ds-label">${esc(t("push.quiet_to"))}</span>
          <input class="ds-input" type="time" name="to" value="${esc(quiet.to || "")}"></label>
        <label class="ds-field"><span class="ds-label">${esc(t("push.time_zone"))}</span>
          <input class="ds-input" name="time_zone" maxlength="64" autocomplete="off" value="${esc(quiet.time_zone)}"></label>
        <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("push.save"))}</button></div>
        <p id="push-quiet-status" role="status" class="ds-muted"></p>
      </form></section>`;
  const status = main.querySelector("#push-status");
  const say = (key) => { status.textContent = t(key); };

  main.querySelector("#push-on")?.addEventListener("click", async () => {
    try {
      if ((await Notification.requestPermission()) !== "granted") return say("push.denied");
      const registration = (await registerWorker()) || (await navigator.serviceWorker.ready);
      const subscription = (await registration.pushManager.getSubscription())
        || (await registration.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(state.public_key) }));
      const body = subscription.toJSON();
      await json(`${API}/devices`, {
        method: "POST",
        body: JSON.stringify({
          endpoint: body.endpoint,
          keys: { p256dh: body.keys.p256dh, auth: body.keys.auth },
          name: deviceName(),
          time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
        }),
      });
      await showPush(ctx);
      main.querySelector("#push-status").textContent = t("push.on");
    } catch (error) {
      if (error.signin) throw error;
      say("push.failed");
    }
  });

  main.querySelectorAll("[data-device]").forEach((row) => {
    const id = encodeURIComponent(row.dataset.device);
    row.querySelector("[data-test]").addEventListener("click", async () => {
      try {
        const answer = await json(`${API}/devices/${id}/test`, { method: "POST" });
        say(answer.delivered ? "push.test_sent" : "push.test_failed");
      } catch (error) {
        if (error.signin) return;
        say("push.test_failed");
      }
    });
    row.querySelector("[data-remove]").addEventListener("click", async () => {
      try {
        await json(`${API}/devices/${id}`, { method: "DELETE" });
        await showPush(ctx);
      } catch {
        say("error.step");
      }
    });
  });

  // A choice is saved at once; when that fails the list goes back to what is saved.
  main.querySelectorAll("[data-choice]").forEach((select) => {
    let saved = select.value;
    select.addEventListener("change", async () => {
      const tell = (key) => { main.querySelector("#push-choice-status").textContent = t(key); };
      const way = select.value;
      select.disabled = true;
      try {
        await json(`${API}/choices`, { method: "PUT", body: JSON.stringify({ event: select.dataset.choice, way }) });
        saved = way;
        tell("push.saved");
      } catch (error) {
        if (error.signin) return;
        select.value = saved;
        tell("push.choice_failed");
      } finally {
        select.disabled = false;
        select.focus();
      }
    });
  });

  main.querySelector("#push-quiet-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    // Below the form: the line of this device is far above it on a phone.
    const tell = (key) => { main.querySelector("#push-quiet-status").textContent = t(key); };
    const from = String(form.get("from") || "") || null;
    const to = String(form.get("to") || "") || null;
    try {
      await json(`${API}/quiet`, {
        method: "PUT",
        body: JSON.stringify({ from, to, time_zone: String(form.get("time_zone") || "UTC") }),
      });
      tell("push.saved");
    } catch (error) {
      if (error.signin) return;
      tell(error.status === 422 || error.status === 400 ? "push.not_saved" : "error.step");
    }
  });
}
