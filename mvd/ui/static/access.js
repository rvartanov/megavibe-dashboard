// What the Agents, People and Roles pages share: who may do what, when someone was last seen,
// credentials that are shown once, and one way to say what went wrong. Plain ES module, no
// build step. Every text goes through ctx.t, every interpolation through esc().
import { refusalReason } from "/static/refusals.js";
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { loadDisplayNames, roleShown } from "/static/actor.js";
import { bindDates, changeEnd, endField, endOf, untilText } from "/static/ends.js";
import { needsSignIn } from "/static/oauth.js";
import { PACKAGE, packageText } from "/static/connect.js";

export const API = "/api/core";
// The same rule as mvd.core.identity.NAME, so the browser says it before the server refuses.
export const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
export const ACCESS_ICONS = ["bell", "bot", "circle-check", "circle-help", "clock", "key-round", "scroll-text", "shield", "triangle-alert", "user-round"];
const ID = /^[a-z]+_[0-9a-f]+$/;

export const quietIcon = (ctx, name, label, tone = "") =>
  `<span class="mvd-state${tone ? ` mvd-state--${esc(tone)}` : ""}" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

// The second part of an address such as #/who/p_0a1b, or "" for the list itself.
export function idFromHash() {
  const part = location.hash.replace(/^#\/?/, "").split("?")[0].split("/")[1] || "";
  return ID.test(part) ? part : part ? "unknown" : "";
}

export async function rights(ctx) {
  const me = await ctx.json(`${API}/me`);
  const actions = new Set(me.actions);
  return { me, may: (action) => actions.has(action) };
}

export const send = (ctx, url, method, body) =>
  ctx.json(url, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

// Why something was not handed out, in the reader's words; empty for any other answer.
export function refusalText(ctx, error) {
  const { code, kind, name, rights = [] } = error?.detail ?? {};
  if (code === "name_taken") return ctx.t("access.error.name_taken", { name });
  if (code === "name_used") return ctx.t("access.error.name_used", { name });
  if (code !== "not_held") return "";
  const label = (right) => {
    const text = ctx.t(`action.${right}`);
    return text === `action.${right}` ? right : text;
  };
  const about = ["group", "agent"].includes(kind) ? kind : "role";
  return ctx.t(`access.error.not_held_${about}`, { name, rights: rights.map(label).join("; ") });
}

export function errorText(ctx, error) {
  const refusal = refusalText(ctx, error);
  if (refusal) return refusal;
  if (needsSignIn(error)) return ctx.t("error.strong_sign_in");
  const code = error?.detail?.code;
  const known = code ? ctx.t(`access.error.${code}`) : "";
  if (known && known !== `access.error.${code}`) return known;
  if (error?.status === 403) return ctx.t("access.error.forbidden");
  if (error?.status === 400 && typeof error.detail === "string") return ctx.t("access.error.refused", { reason: refusalReason(ctx, error.detail) });
  return ctx.t("access.error.generic");
}

// Why waking failed. A Claude task answers with a bare HTTP status: say what to do about it.
export function wakeErrorText(ctx, option, error = option?.last_error) {
  if (option?.kind === "claude") {
    const code = /^HTTP (\d{3})$/.exec(error || "")?.[1];
    if (code === "401" || code === "403") return ctx.t("agents.wake.claude.refused");
    if (code === "404") return ctx.t("agents.wake.claude.gone");
    if (code === "400") return ctx.t("agents.wake.claude.paused");
    if (code === "429") return ctx.t("agents.wake.claude.limit");
    if (/vault/.test(error || "")) return ctx.t("agents.wake.claude.no_key");
  }
  return error || "";
}

// A part of a page that its reader may not see is left out, not an error for the whole page.
export const optional = (promise, fallback) =>
  promise.catch((error) => {
    if (error.signin) throw error;
    return fallback;
  });

// Bind one handler to every match: on(selector, event, (element, FormData or null) => ...).
export const onEach = (root) => (selector, event, handler) => {
  for (const el of root.querySelectorAll(selector)) {
    el.addEventListener(event, (e) => {
      e.preventDefault();
      handler(el, event === "submit" ? new FormData(el) : null);
    });
  }
};

// How long ago, for the brackets after an absolute time.
function ago(ctx, value) {
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(value)) / 60000));
  if (minutes < 1) return ctx.t("access.ago.now");
  if (minutes < 60) return ctx.t("access.ago.minutes", { n: minutes });
  if (Math.round(minutes / 60) === 1) return ctx.t("access.ago.hour");
  if (minutes < 48 * 60) return ctx.t("access.ago.hours", { n: Math.round(minutes / 60) });
  return ctx.t("access.ago.days", { n: Math.round(minutes / 1440) });
}

export const seenText = (ctx, who) =>
  who.last_seen_at
    ? ctx.t("access.seen", { when: formatDateTime(who.last_seen_at), ago: ago(ctx, who.last_seen_at) })
    : ctx.t("access.never_seen");

export const rolesText = (ctx, who) =>
  !who.roles ? "" : who.roles.length ? who.roles.map((r) => roleShown(r.name)).join(", ") : ctx.t("access.no_role");

// The technical name under a display name: what keys, scopes and the record use.
export const technicalName = (ctx, thing) =>
  thing.display_name ? `<span class="ds-muted">${esc(ctx.t("access.technical_name", { name: thing.name }))}</span>` : "";

export const displayNamePart = (ctx, thing) => `<details class="mvd-mon-more"><summary>${esc(ctx.t("access.display_name"))}</summary><form class="mvd-route-form" data-display-name>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("access.display_name.label"))}</span>
    <input class="ds-input" name="display_name" value="${esc(thing.display_name || "")}" maxlength="48" autocomplete="off"><span class="ds-hint">${esc(ctx.t("access.display_name.hint", { name: thing.name }))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("access.save"))}</button></div></form></details>`;

export const bindDisplayName = (ctx, change, url) =>
  onEach(ctx.main)("form[data-display-name]", "submit", (el, data) =>
    change(async () => {
      await send(ctx, `${url}/display-name`, "PUT", { display_name: data.get("display_name").trim() || null });
      await loadDisplayNames(ctx.json);
    }, "access.saved"));

// A step that cannot be taken back sits behind one tap that says what it does.
export const confirmPart = (ctx, { label, named, text, attr }) =>
  `<details class="mvd-confirm-step"><summary aria-label="${esc(named || label)}">${esc(label)}</summary>
    <p>${esc(text)}</p><button class="ds-btn" type="button" ${attr}>${esc(label)}</button></details>`;

// A credential is shown once. Until the person says they copied it, it stays on the page
// through every re-render (in memory only, never in storage), so another change cannot make
// it disappear while the connection keeps working. Another sign-in in this tab never sees it.
const unseen = new Map();

export const keepOnce = (key, entry) => unseen.set(key, entry);

export function onceBoxes(ctx, me) {
  for (const [key, entry] of unseen) if (entry.by !== me.id) unseen.delete(key);
  const field = (f) => `<label class="ds-field"><span class="ds-label">${esc(f.label)}</span>
      <input class="ds-input" readonly value="${esc(f.value)}"></label>
      <button class="ds-btn" type="button" data-copy aria-label="${esc(ctx.t("access.copy_named", { name: f.label }))}">${esc(ctx.t("access.copy"))}</button>`;
  return [...unseen].map(([key, entry]) => `<div class="ds-callout ds-callout--success" data-once="${esc(key)}" tabindex="-1"><div class="ds-callout__body">
    <p><strong>${esc(entry.title)}</strong></p><p>${esc(entry.text)}</p>
    ${entry.fields.map(field).join("")}
    ${(entry.more || []).map((m) => `<details class="mvd-mon-more"><summary>${esc(m.label)}</summary>${m.text ? `<p>${esc(m.text)}</p>` : ""}${m.fields.map(field).join("")}</details>`).join("")}
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" data-once-done="${esc(key)}">${esc(ctx.t("access.copied_all"))}</button></p></div></div>`).join("");
}

export function bindOnce(ctx, box) {
  // A new credential gets the focus once, so it is read out and in view.
  for (const el of box.querySelectorAll("[data-once]")) {
    const entry = unseen.get(el.dataset.once);
    if (entry && !entry.shown) {
      entry.shown = true;
      el.focus();
    }
  }
  for (const button of box.querySelectorAll("[data-copy]")) {
    button.addEventListener("click", async () => {
      const input = button.previousElementSibling.querySelector("input");
      try {
        await navigator.clipboard.writeText(input.value);
        button.textContent = ctx.t("access.copy_done");
        button.removeAttribute("aria-label");
      } catch {
        input.focus();
        input.select();
      }
    });
  }
  for (const button of box.querySelectorAll("[data-once-done]")) {
    button.addEventListener("click", () => {
      unseen.delete(button.dataset.onceDone);
      button.closest("[data-once]").remove();
    });
  }
}

// Where an AI service reaches MVD: the agents' own entrance when there is one (``me`` of
// /api/core/me), else the address this page is on.
export const agentsOrigin = (me) => me?.agents_origin || location.origin;

// Claude Code on a computer takes MVD with one command. A key has letters, digits, "_" and "-"
// only, so it needs no escaping in a shell.
export const claudeCommand = (origin, token) =>
  `claude mcp add --scope user --transport http mvd ${origin}/mcp --header "Authorization: Bearer ${token}"`;

// The entry for a new connection's key: a token with the MCP address, or a secret address. What
// Claude asks for stands ready to copy: its form for a network secret fills in the header and
// "Bearer" itself, so the key goes in without them. A service that asks for a host, a header and
// its value gets those three, so nobody has to work out where "Bearer" goes.
export function credentialEntry(ctx, answer, name, role, me) {
  const origin = agentsOrigin(me);
  const url = answer.via === "url";
  const fields = url
    ? [{ label: ctx.t("agents.credential.url"), value: origin + answer.path }]
    : [{ label: ctx.t("agents.credential.address"), value: `${origin}/mcp` }, { label: ctx.t("agents.credential.token"), value: answer.token }];
  const host = { label: ctx.t("agents.credential.host"), value: new URL(origin).host };
  const more = url ? [] : [
    {
      label: ctx.t("agents.credential.claude_cloud"),
      text: ctx.t("agents.credential.claude_cloud_text"),
      fields: [host, { label: ctx.t("agents.credential.token"), value: answer.token }],
    },
    {
      label: ctx.t("agents.credential.claude_code"),
      text: ctx.t("agents.credential.claude_code_text"),
      fields: [{ label: ctx.t("agents.credential.command"), value: claudeCommand(origin, answer.token) }],
    },
    {
      label: ctx.t("agents.credential.parts"),
      fields: [
        host,
        { label: ctx.t("agents.credential.header"), value: "Authorization" },
        { label: ctx.t("agents.credential.value"), value: `Bearer ${answer.token}` },
      ],
    },
  ];
  return { by: me.id, title: ctx.t(role ? "agents.credential.for" : "agents.credential.alone", { name, role }), text: ctx.t(url ? "agents.credential.once_url" : "agents.credential.once"), fields, more };
}

// One handler for every change on a page: do it, draw the page again, say what happened.
export function changer(ctx, me, status, again) {
  let busy = false;
  return async (call, doneKey, focusOn = "") => {
    if (busy) return false;
    busy = true;
    const say = (text) => { const el = document.getElementById(status); if (el) el.textContent = text; };
    try {
      await call();
      try {
        await again();
      } catch (error) {
        if (error.signin) throw error;
        // The change is made; only the page could not be drawn again. A new credential must
        // still be seen, because it is shown only once.
        const box = document.getElementById("access-late") || document.createElement("div");
        box.id = "access-late";
        box.innerHTML = onceBoxes(ctx, me);
        document.getElementById(status)?.after(box);
        bindOnce(ctx, box);
        say(ctx.t("access.done_not_redrawn"));
        return true;
      }
      say(ctx.t(doneKey));
      // Back to the control that was used, when it is still there; otherwise to the result.
      const el = focusOn ? document.querySelector(focusOn) : document.getElementById(status);
      if (el && focusOn) el.focus();
      else if (el && !document.activeElement?.closest("[data-once]")) {
        el.tabIndex = -1;
        el.focus();
      }
      return true;
    } catch (error) {
      if (error.signin) { ctx.signin(); return false; }
      say(errorText(ctx, error));
      document.getElementById(status)?.scrollIntoView({ block: "nearest" });
      return false;
    } finally {
      busy = false;
    }
  };
}

// What one person or agent did last, newest first (only with the right to read the log).
export async function recentPart(ctx, kind, name) {
  const actor = `${kind}:${name}`;
  let rows;
  try {
    rows = await ctx.json(`${API}/audit?limit=20&actor=${encodeURIComponent(actor)}`);
  } catch (error) {
    if (error.signin) throw error;
    return "";
  }
  const actionText = (action) => {
    const key = `action.${action}`;
    return ctx.t(key) === key ? action : ctx.t(key);
  };
  const outcome = { ok: ["circle-check", "healthy"], denied: ["shield", "degraded"], failed: ["triangle-alert", "failed"] };
  const list = rows.length
    ? `<ul class="mvd-mon-recent">${rows.map((r) => {
      const [icon, tone] = outcome[r.outcome] || ["clock", "unknown"];
      const key = `access.outcome.${r.outcome}`;
      const word = ctx.t(key) === key ? r.outcome : ctx.t(key);
      return `<li>${quietIcon(ctx, icon, word, tone)}<span>${esc(formatDateTime(r.time))} · ${esc(actionText(r.action))}</span></li>`;
    }).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("access.recent.empty"))}</p>`;
  return `<section class="mvd-mon-section"><h2>${esc(ctx.t("access.recent"))}</h2>${list}</section>`;
}

// -- rights: the same table on a role and on a person ----------------------------------------

export const MODES = ["free", "report", "approve"];

const labelled = (ctx, key, fallback) => (ctx.t(key) === key ? fallback : ctx.t(key));

// What to choose from: the packages and every registered action with its text. The templates are
// what rights from before the packages were given as, and what gives everything at once.
export async function loadRights(ctx, may) {
  const [templates, actions, packages] = await Promise.all([
    may("core.principal.read") ? optional(ctx.json(`${API}/roles`), []) : [],
    may("core.role.read") ? optional(ctx.json(`${API}/actions`), []) : [],
    may("core.role.read") ? optional(ctx.json(`${API}/packages`), []) : [],
  ]);
  return { templates, actions, packages };
}

// What gives everything there is, also what MVD adds later (CORE_ROLES in mvd.core.permissions).
const EVERYTHING = ["viewer", "admin"];

const areaText = (ctx, area) => area === "core"
  ? ctx.t("access.right.area_core")
  : ctx.t("access.right.area", { name: labelled(ctx, `domain.${area}`, area) });

function rightText(ctx, grant, rights) {
  if (grant.role?.startsWith(PACKAGE)) return packageText(ctx.t, ...grant.role.slice(PACKAGE.length).split("."));
  if (grant.role) {
    const template = rights.templates.find((r) => r.name === grant.role);
    return template ? ctx.t(template.label) : labelled(ctx, `role.${grant.role}`, grant.role);
  }
  if (grant.pattern === "*") return ctx.t("access.right.all");
  if (grant.pattern === "*.read") return ctx.t("access.right.all_read");
  if (grant.pattern.endsWith(".*")) return areaText(ctx, grant.pattern.slice(0, -2));
  return labelled(ctx, `action.${grant.pattern}`, grant.pattern);
}

// Something from before rights added up: said where it stands, with the yes that makes it count.
// `what` is where that yes goes: "grants/ID" or "estate/assignments/ID".
export const sleeping = (ctx, what, name) => `<span class="ds-muted">${esc(ctx.t("rights.asleep.here"))}</span>${what
  ? confirmPart(ctx, { label: ctx.t("rights.asleep.count"), named: ctx.t("rights.asleep.count_named", { name }), text: ctx.t("rights.asleep.count_text"), attr: `data-count="${esc(what)}"` })
  : ""}`;

export const bindSleeping = (ctx, change) => onEach(ctx.main)("[data-count]", "click", (el) =>
  change(() => send(ctx, `${API}/${el.dataset.count}/count`, "POST"), "rights.asleep.counts"));

// Everywhere `endField` or `changeEnd` stands on the page.
export function bindEnds(ctx, change) {
  const on = onEach(ctx.main);
  bindDates(ctx.main);
  on("form[data-end-of]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/${el.dataset.endOf}/end`, "PUT", endOf(data)), "access.saved"));
}

// The roles somebody has, and under them what ended by itself. `endText`: what ending does.
export function roleRows(ctx, who, { can, asleep = [], endText }) {
  const { t } = ctx;
  const row = (r) => {
    const name = roleShown(r.name);
    const facts = [r.group ? t("access.role.through_group") : "", untilText(ctx, r)].filter(Boolean).join(" · ");
    const mine = can && !r.group;
    const end = mine
      ? changeEnd(ctx, `estate/assignments/${r.assignment}`, name, r.ended, { unused: r.unused_days }) + confirmPart(ctx, { label: t("agents.role.end"), named: t("agents.role.end_named", { name }), text: t(endText, { name }), attr: `data-end-role="${esc(r.assignment)}"` })
      : "";
    return `<li class="mvd-route"><span class="mvd-route__body"><a href="#/roles/${esc(r.id)}"><strong>${esc(name)}</strong></a>${facts ? `<span class="ds-muted">${esc(facts)}</span>` : ""}</span>${asleep.some((a) => a.assignment === r.assignment) ? sleeping(ctx, mine ? `estate/assignments/${r.assignment}` : "", name) : ""}${end}</li>`;
  };
  return [...who.roles, ...(who.expired_roles || []).map((r) => ({ ...r, ended: true }))].map(row).join("");
}

function rightRow(ctx, grant, rights, can, asleep = []) {
  const { t } = ctx;
  const what = rightText(ctx, grant, rights);
  const facts = [
    grant.role?.startsWith(PACKAGE) ? t("access.right.package") : "",
    grant.pattern && what !== grant.pattern ? grant.pattern : "",
    grant.scope ? t("access.right.only", { scope: grant.scope }) : "",
    grant.excluded?.length ? t("access.right.except", { scope: grant.excluded.join(", ") }) : "",
    untilText(ctx, grant),
    grant.note || "",
  ].filter(Boolean).join(" · ");
  const mode = can && !grant.ended
    ? `<span class="mvd-modes" role="group" aria-label="${esc(t("access.mode.of", { name: what }))}">${MODES.map((m) =>
      `<button class="ds-btn" type="button" data-grant="${esc(grant.id)}" data-mode="${m}" aria-pressed="${m === grant.mode}">${esc(t(`access.mode.${m}`))}</button>`).join("")}</span>`
    : `<span class="ds-muted">${esc(t(`access.mode.${grant.mode}`))}</span>`;
  const remove = can
    ? confirmPart(ctx, { label: t("access.right.remove"), named: t("access.right.remove_named", { name: what }), text: t(grant.mode === "free" ? "access.right.remove_text" : "access.right.remove_stricter"), attr: `data-remove-grant="${esc(grant.id)}"` })
    : "";
  return `<li class="mvd-right"><span class="mvd-route__body"><strong>${esc(what)}</strong>${facts ? `<span class="ds-muted">${esc(facts)}</span>` : ""}</span>${mode}${can && grant.id.startsWith("g_") ? changeEnd(ctx, `grants/${grant.id}`, what, grant.ended, { unused: grant.unused_days }) : ""}${asleep.includes(grant.id) ? sleeping(ctx, can ? `grants/${grant.id}` : "", what) : ""}${newPart(ctx, grant, what, can && !grant.ended)}${remove}</li>`;
}

// What MVD added to a package since it was given: it gives nothing until somebody says yes.
function newPart(ctx, grant, what, can) {
  if (!grant.new?.length) return "";
  const names = grant.new.map((a) => labelled(ctx, `action.${a}`, a)).join(", ");
  return `<span class="ds-muted">${esc(ctx.t("access.package.new", { names }))}</span>${can
    ? confirmPart(ctx, { label: ctx.t("access.package.take_in"), named: ctx.t("access.package.take_in_named", { name: what }), text: ctx.t("access.package.take_in_text", { names }), attr: `data-take-in="${esc(grant.id)}" data-new="${esc(grant.new.join(" "))}"` })
    : ""}`;
}

// Rights to read only, without the templates and actions to choose from.
export const rightRows = (ctx, grants) => grants.map((g) => rightRow(ctx, g, { templates: [], packages: [] }, false)).join("");

function rightForm(ctx, rights, ends) {
  const { t } = ctx;
  const option = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
  const actionText = (a) => {
    const name = a.risk === "risky" ? t("access.right.risky", { name: t(a.label) }) : t(a.label);
    return a.held ? name : t("access.right.not_held", { name });
  };
  const packed = (p) => {
    const name = packageText(t, p.part, p.level);
    return p.held ? name : t("access.right.not_held", { name });
  };
  const everything = rights.templates.filter((r) => EVERYTHING.includes(r.name));
  const groups = [
    [t("access.right.packages"), rights.packages.map((p) => option(`role:${p.name}`, packed(p)))],
    [t("access.right.actions"), rights.actions.map((a) => option(`pattern:${a.name}`, actionText(a)))],
    [t("access.right.everything"), everything.map((r) => option(`role:${r.name}`, t(r.label)))],
  ].filter(([, options]) => options.length);
  return `<details class="mvd-mon-more"><summary>${esc(t("access.right.add"))}</summary><form class="mvd-route-form" data-add-grant>
    <label class="ds-field"><span class="ds-label">${esc(t("access.right.what"))}</span>
    <select class="ds-select" name="what" required>${option("", t("access.right.choose"))}${groups.map(([name, options]) => `<optgroup label="${esc(name)}">${options.join("")}</optgroup>`).join("")}</select>
    <span class="ds-hint">${esc(t("access.right.what_hint"))}</span></label>
    <p class="ds-muted" role="status" data-holds></p>
    <label class="ds-field"><span class="ds-label">${esc(t("access.right.scope"))}</span>
    <input class="ds-input" name="scope" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("access.right.scope_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(t("access.mode"))}</span>
    <select class="ds-select" name="mode">${MODES.map((m) => option(m, t(`access.mode.${m}_long`))).join("")}</select></label>
    ${ends ? `${endField(ctx)}<label class="ds-field"><span class="ds-label">${esc(t("access.right.note"))}</span><input class="ds-input" name="note" maxlength="200" autocomplete="off"><span class="ds-hint">${esc(t("access.right.note_hint"))}</span></label>` : ""}
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.right.give"))}</button></div></form></details>`;
}

// `ends`: rights of somebody self, which can stop by themselves; those of a role cannot.
export function rightsPart(ctx, { title, grants, rights, can, empty, asleep, ends }) {
  const rows = grants.map((g) => rightRow(ctx, g, rights, can, asleep)).join("");
  return `<section class="mvd-mon-section"><h2>${esc(title)}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(empty)}</p>`}${can ? rightForm(ctx, rights, ends) : ""}</section>`;
}

// `url` is where a new right of this role or person is posted.
export function bindRights(ctx, change, url, rights) {
  const on = onEach(ctx.main);
  on("form[data-add-grant] select[name=what]", "change", (el) => {
    const found = rights?.packages.find((p) => `role:${p.name}` === el.value);
    el.form.querySelector("[data-holds]").textContent = found
      ? ctx.t("access.package.holds", { names: found.actions.map((a) => ctx.t(a.label)).join(", ") }) : "";
  });
  on("[data-take-in]", "click", (el) =>
    change(() => send(ctx, `${API}/grants/${encodeURIComponent(el.dataset.takeIn)}/new`, "POST", { actions: el.dataset.new.split(" ") }), "access.package.taken_in"));
  on("[data-mode]", "click", (el) => {
    if (el.getAttribute("aria-pressed") === "true") return;
    change(() => send(ctx, `${API}/grants/${encodeURIComponent(el.dataset.grant)}/mode`, "PUT", { mode: el.dataset.mode }), "access.saved",
      `[data-grant="${CSS.escape(el.dataset.grant)}"][data-mode="${el.dataset.mode}"]`);
  });
  on("[data-remove-grant]", "click", (el) =>
    change(() => send(ctx, `${API}/grants/${encodeURIComponent(el.dataset.removeGrant)}`, "DELETE"), "access.right.removed"));
  on("form[data-add-grant]", "submit", (el, data) => {
    const [kind, ...rest] = data.get("what").split(":");
    const scope = data.get("scope").trim();
    change(() => send(ctx, url, "POST", { [kind]: rest.join(":"), mode: data.get("mode"), ...(scope ? { scope } : {}), ...(data.has("end") ? { ...endOf(data), note: data.get("note") } : {}) }), "access.right.given");
  });
}
