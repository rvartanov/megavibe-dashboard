// What roles may do on a machine and what they did (ADR 0016): the policy and the list of actions
// as the machine tells them, the orders of the past year, and stopping everything at once. The
// policy is changed on the machine itself, so there is nothing to edit here.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const STOP_ALL = "/api/system/stop-all";
const LOG = "system.session.read";
const STOP = "system.machine.stop";
const RESUME = "system.machine.resume";
const PAGE_SIZE = 25;
const SESSIONS = 10;
const STATUS_ICON = {
  waiting: "clock", running: "activity", done: "circle-check", stopped: "circle-help", expired: "circle-help",
  ended: "circle-help", refused: "octagon-alert", failed: "octagon-alert", timeout: "octagon-alert", lost: "triangle-alert",
};
const STATUS_TONE = {
  done: "healthy", failed: "failed", refused: "failed", timeout: "failed", lost: "degraded",
};
export const ACCESS_ICONS = [...new Set(Object.values(STATUS_ICON))];

function errorText(ctx, error) {
  const key = `system.error.${error?.detail?.code}`;
  if (error?.detail?.code && ctx.t(key) !== key) return ctx.t(key);
  if (error?.detail?.code === "strong_sign_in") return ctx.t("error.strong_sign_in");
  return ctx.t(error?.status === 403 ? "system.error.forbidden" : "system.error.generic");
}

// A command can end by itself and still have failed: then its exit code is not 0.
export function orderState(order) {
  return order.status === "done" && order.exit_code !== 0 ? "failed" : order.status;
}

const parameters = (order) => Object.entries(order.parameters).map(([name, value]) => `${name}=${value}`).join(" ");

function rolesHtml(ctx, access) {
  const { t } = ctx;
  const names = Object.keys(access.roles).sort();
  if (!names.length) return `<p>${esc(t("system.access_page.no_roles"))}</p>`;
  const rights = (allow) => ["actions", "sudo", "ssh", "root"].filter((r) => allow.includes(r)).map((r) => t(`system.access_page.right.${r}`)).join(", ");
  return `<ul class="mvd-machine__list">${names.map((name) => `<li><strong>${esc(name)}</strong> <span class="ds-muted">· ${esc(rights(access.roles[name].allow) || t("system.access_page.nothing"))}</span></li>`).join("")}</ul>`;
}

function actionsHtml(ctx, access) {
  const { t } = ctx;
  if (!access.actions.length) return `<p>${esc(t("system.access_page.no_actions"))}</p>`;
  const choice = ([name, p]) => `${name}: ${p.values ? p.values.join(", ") : t("system.access_page.free_text", { characters: p.characters, count: p.max_length })}`;
  const row = (a) => {
    const heavy = a.right === "sudo" ? ` <span class="ds-muted">· ${esc(t("system.access_page.heavy"))}</span>` : "";
    const given = Object.entries(a.parameters).map(choice).map((line) => `<br><span class="ds-muted">${esc(line)}</span>`).join("");
    return `<li><strong>${esc(a.name)}</strong>${heavy}${given}</li>`;
  };
  return `<ul class="mvd-machine__list">${access.actions.map(row).join("")}</ul>`;
}

function orderRow(ctx, order) {
  const { t } = ctx;
  const state = orderState(order);
  const label = t(`system.order.status.${state}`);
  const why = order.code ? t(`system.order.code.${order.code}`) : "";
  const reason = why && why !== `system.order.code.${order.code}` ? why : order.code || "";
  const exit = order.exit_code ? t("system.order.exit", { code: order.exit_code }) : "";
  const result = [label, reason, exit].filter(Boolean).join(" · ");
  const tone = STATUS_TONE[state] ? ` mvd-state--${STATUS_TONE[state]}` : "";
  return `<li class="ds-card mvd-route"><span class="mvd-state${tone}" aria-hidden="true">${ctx.icons.get(STATUS_ICON[state]) || ""}</span>
    <span class="mvd-route__body">${order.session
      ? `<span>${esc(t(`system.session.as.${order.right.split(".").pop()}`))}</span><pre class="mvd-diff" tabindex="0" role="group" aria-label="${esc(t("system.order.command"))}">${esc(order.parameters.command)}</pre>`
      : `<span><strong>${esc(order.action)}</strong> ${esc(parameters(order))}</span>`}
    <span>${esc(result)}</span><span>${esc(order.reason)}</span>
    <span class="ds-muted">${esc([formatDateTime(order.created_at), order.role].join(" · "))}</span></span></li>`;
}

// The latest sessions: who could give any command, as what, from when to when and why.
async function renderSessions(ctx, box, machine) {
  const { t, json } = ctx;
  const sessions = await json(`/api/system/machines/${encodeURIComponent(machine)}/sessions?limit=${SESSIONS}`);
  const row = (s) => {
    const until = formatDateTime(s.closed_at && s.closed_at < s.ends_at ? s.closed_at : s.ends_at);
    const label = t(s.open ? "system.session.open" : "system.session.over");
    const span = t("system.session.span", { from: formatDateTime(s.opened_at), until });
    return `<li class="ds-card mvd-route"><span class="mvd-state${s.open ? " mvd-state--healthy" : ""}" aria-hidden="true">${ctx.icons.get(s.open ? "activity" : "clock") || ""}</span>
      <span class="mvd-route__body"><span><strong>${esc(t(`system.session.as.${s.right}`))}</strong> · ${esc(label)}</span>
      <span>${esc(s.reason)}</span><span class="ds-muted">${esc([span, s.role].join(" · "))}</span></span></li>`;
  };
  box.innerHTML = sessions.length ? `<ul class="mvd-routes" aria-label="${esc(t("system.session.title"))}">${sessions.map(row).join("")}</ul>` : `<p>${esc(t("system.session.none"))}</p>`;
}

// The orders of one machine, newest first, with a button for older ones.
async function renderLog(ctx, box, machine) {
  const { t, json } = ctx;
  const page = (before) => json(`/api/system/machines/${encodeURIComponent(machine)}/orders?limit=${PAGE_SIZE}${before ? `&before=${encodeURIComponent(before)}` : ""}`);
  const first = await page("");
  if (!first.length) {
    box.innerHTML = `<p>${esc(t("system.order.none"))}</p>`;
    return;
  }
  box.innerHTML = `<ul class="mvd-routes" aria-label="${esc(t("system.order.title"))}"></ul>
    <p class="mvd-form-actions"><button class="ds-btn" type="button" data-older>${esc(t("system.order.older"))}</button></p><p role="alert" data-log-error></p>`;
  const list = box.querySelector("ul");
  const older = box.querySelector("[data-older]");
  let last = "";
  const add = (rows) => {
    list.insertAdjacentHTML("beforeend", rows.map((row) => orderRow(ctx, row)).join(""));
    if (rows.length) last = rows.at(-1).created_at;
    if (rows.length < PAGE_SIZE) older.remove();
  };
  add(first);
  older.addEventListener("click", async () => {
    older.disabled = true;
    const seen = list.children.length;
    try {
      add(await page(last));
      // The button may be gone now: the keyboard goes on at the first of the older ones.
      const next = list.children[seen];
      if (next) {
        next.tabIndex = -1;
        next.focus();
      }
    } catch (error) {
      if (error.signin) return ctx.signin();
      box.querySelector("[data-log-error]").textContent = errorText(ctx, error);
    }
    older.disabled = false;
    return null;
  });
}

// Draws the access of one machine into `box`; `has(action)` says what the person may do.
export async function renderMachineAccess(ctx, box, machine, has) {
  const { t, json } = ctx;
  try {
    const { access } = await json(`/api/system/machines/${encodeURIComponent(machine)}/access`);
    const log = has(LOG) ? `<h2>${esc(t("system.session.title"))}</h2><p class="ds-muted">${esc(t("system.session.intro"))}</p><div data-sessions></div><h2>${esc(t("system.order.title"))}</h2><p class="ds-muted">${esc(t("system.order.intro"))}</p><div data-log></div>` : "";
    box.innerHTML = access
      ? `<div data-stop></div><h2>${esc(t("system.access_page.roles"))}</h2><p class="ds-muted">${esc(t("system.access_page.where"))}</p>${rolesHtml(ctx, access)}
        <h2>${esc(t("system.access_page.actions"))}</h2>${actionsHtml(ctx, access)}${log}`
      : `<p>${esc(t("system.access_page.none"))}</p>${log}`;
    const orders = box.querySelector("[data-log]");
    await Promise.all([
      orders ? renderLog(ctx, orders, machine) : null,
      orders ? renderSessions(ctx, box.querySelector("[data-sessions]"), machine) : null,
      access ? renderStopAll(ctx, box.querySelector("[data-stop]"), has) : null,
    ]);
  } catch (error) {
    if (error.signin) return ctx.signin();
    box.textContent = errorText(ctx, error);
  }
  return null;
}

// Stopping counts for every machine; only a person may start again.
export async function renderStopAll(ctx, box, has, message = "") {
  const { t, json } = ctx;
  const { stopped } = await json(STOP_ALL);
  if (stopped) {
    const start = has(RESUME) ? `<p><button class="ds-btn" type="button" data-start>${esc(t("system.stop_all.start"))}</button></p>` : "";
    box.innerHTML = `<div class="ds-callout ds-callout--warning"><div class="ds-callout__body"><p tabindex="-1">${esc(t("system.stop_all.stopped", { when: formatDateTime(stopped.at) }))}</p>${start}</div></div>`;
  } else {
    box.innerHTML = has(STOP) ? `<p class="mvd-form-actions"><button class="ds-btn" type="button" data-stop-all>${esc(t("system.stop_all.stop"))}</button></p>` : "";
  }
  box.insertAdjacentHTML("beforeend", `<p role="status" data-stop-note>${esc(message)}</p>`);
  const note = box.querySelector("[data-stop-note]");
  const send = async (button, method, done) => {
    button.disabled = true;
    try {
      const answer = await json(STOP_ALL, { method, ...(method === "POST" ? { body: "{}" } : {}) });
      await renderStopAll(ctx, box, has, done(answer));
      box.querySelector("button, [tabindex]")?.focus();
    } catch (error) {
      if (error.signin) return ctx.signin();
      button.disabled = false;
      note.textContent = errorText(ctx, error);
    }
    return null;
  };
  box.querySelector("[data-start]")?.addEventListener("click", (event) => send(event.currentTarget, "DELETE", () => t("system.stop_all.started")));
  // It counts for every machine, so the first press says so and the second one stops.
  box.querySelector("[data-stop-all]")?.addEventListener("click", (event) => {
    const button = event.currentTarget;
    if (!button.dataset.armed) {
      button.dataset.armed = "1";
      button.textContent = t("system.stop_all.confirm");
      note.textContent = t("system.stop_all.warning");
      return null;
    }
    return send(button, "POST", (n) => t("system.stop_all.done", n));
  });
}
