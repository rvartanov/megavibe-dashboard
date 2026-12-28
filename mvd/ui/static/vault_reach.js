// Who reaches what in the vault, moving an item and old addresses (ADR 0012): the parts the
// Vault page and a role's page share. Plain ES module, no build step; every text goes through
// ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { agentShown, roleShown } from "/static/actor.js";
import { needsPasskey } from "/static/vault_step.js";
import { API as CORE, MODES, confirmPart, errorText as givenError, onEach, optional, quietIcon, send } from "/static/access.js";

const API = "/api/security";
const NAMES = "security.folder.read";
const READ = "security.secret.read";
const WRITE = "security.secret.write";
const CREATE = "security.folder.create";
const KIND_ICON = { role: "shield", group: "user-round", person: "user-round", agent: "bot", token: "key-round" };

const option = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
const callout = (tone, html) => `<div class="ds-callout ds-callout--${tone}"><div class="ds-callout__body">${html}</div></div>`;

// "Read and change", "Read", "Change" or "Only names": what somebody can do, in words.
function canText(ctx, can) {
  const level = can.includes("read") ? (can.includes("write") ? "both" : "read") : can.includes("write") ? "write" : "names";
  return ctx.t(`vault.can.${level}`);
}

const canWithMode = (ctx, one) =>
  new Set(Object.values(one.modes)).size > 1
    ? Object.entries(one.modes).map(([what, mode]) => canWithMode(ctx, { can: [what], mode, modes: {} })).join(", ")
    : one.mode === "free" ? canText(ctx, one.can) : `${canText(ctx, one.can)} (${ctx.t(`access.mode.${one.mode}`).toLowerCase()})`;

const kindIcon = (ctx, one) => quietIcon(ctx, KIND_ICON[one.kind] || "key-round", ctx.t(`vault.kind.${one.kind}`));

export function reachPart(ctx, { holders, hidden }) {
  const { t } = ctx;
  const row = (one) => {
    const name = `<strong>${esc(one.kind === "role" ? roleShown(one.name) : agentShown(one.name))}</strong>`;
    const page = { role: "#/roles", person: "#/who", agent: "#/who" }[one.kind];
    const linked = page ? `<a href="${page}/${esc(one.id.split(":")[1])}">${name}</a>` : name;
    const facts = [
      canWithMode(ctx, one),
      one.filled_by?.length ? t("vault.reach.filled", { names: one.filled_by.map(agentShown).join(", ") }) : "",
      one.active === false ? t("vault.reach.off") : "",
    ].filter(Boolean).join(" · ");
    return `<li class="mvd-reach">${kindIcon(ctx, one)}<span>${linked} <span class="ds-muted">${esc(facts)}</span></span></li>`;
  };
  return `${holders.length ? `<ul class="mvd-role__list">${holders.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("vault.reach.nobody"))}</p>`}
    ${hidden ? `<p class="ds-muted">${esc(t("vault.reach.hidden", { count: hidden }))}</p>` : ""}`;
}

export const loadReach = (ctx, place) => ctx.json(`${API}/reach?${new URLSearchParams(place)}`);

// -- a role that may reach one item too --------------------------------------------------------

// Nobody changes the rights of a role they fill; a role that is off would get nothing.
export async function loadRoles(ctx, me) {
  const roles = await optional(ctx.json(`${CORE}/estate/roles`), []);
  return roles.filter((role) => role.active && !role.assignments.some((a) => !a.ended_at && a.principal === me.id));
}

// What each choice takes. A role gets only what it does not have yet.
const LEVELS = { read: { names: NAMES, read: READ }, both: { names: NAMES, read: READ, write: WRITE } };
const missing = (level, can) => Object.entries(LEVELS[level]).filter(([what]) => !can.includes(what)).map(([, pattern]) => pattern);
const canOf = (holders, id) => holders.find((one) => one.id === `role:${id}`)?.can || [];

export function addRolePart(ctx, roles, { holders }) {
  const { t } = ctx;
  const free = roles.filter((role) => missing("both", canOf(holders, role.id)).length);
  if (!free.length) return "";
  return `<details class="mvd-mon-more"><summary>${esc(t("vault.reach.add"))}</summary><form class="mvd-route-form" data-reach-add>
    <label class="ds-field"><span class="ds-label">${esc(t("agents.key.role"))}</span>
    <select class="ds-select" name="role" required>${option("", t("vault.reach.choose"))}${free.map((role) => option(role.id, roleShown(role.name))).join("")}</select><span class="ds-hint">${esc(t("vault.reach.add_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.role.level"))}</span>
    <select class="ds-select" name="level">${option("read", t("vault.can.read"))}${option("both", t("vault.can.both"))}</select></label>
    <label class="ds-field"><span class="ds-label">${esc(t("access.mode"))}</span>
    <select class="ds-select" name="mode">${MODES.map((m) => option(m, t(`access.mode.${m}_long`))).join("")}</select><span class="ds-hint">${esc(t("vault.reach.mode_hint"))}</span></label>
    <span class="mvd-item__status" role="status"></span>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.right.give"))}</button></div></form></details>`;
}

// All of it or nothing: half a right would look like the whole one.
async function giveAll(ctx, url, patterns, scope, mode) {
  const given = [];
  try {
    for (const pattern of patterns) given.push((await send(ctx, url, "POST", { pattern, scope, mode })).id);
  } catch (error) {
    for (const id of given) await optional(send(ctx, `${CORE}/grants/${encodeURIComponent(id)}`, "DELETE"), null);
    throw error;
  }
}

/** ``run`` and ``done`` as in :func:`bindMove`; ``done`` gets what to say. */
export function bindAddRole(ctx, box, place, run, done) {
  const form = box.querySelector("[data-reach-add]");
  form?.addEventListener("submit", (event) => {
    event.preventDefault();
    const { role, level, mode } = Object.fromEntries(new FormData(form));
    const name = form.elements.role.selectedOptions[0].text;  // another can be chosen meanwhile
    run(async () => {
      // Looked up now: what the role has, and where the item is, can be another since.
      const [{ holders }, { items }] = await Promise.all([loadReach(ctx, place), ctx.json(`${API}/places?${new URLSearchParams({ folder: place.folder })}`)]);
      const patterns = missing(level, canOf(holders, role));
      const scope = items.find((one) => one.name === place.name)?.scope;
      const status = form.querySelector("[role=status]");
      if (!scope) return void (status.textContent = ctx.t("vault.error.not_found"));
      if (!patterns.length) return void (status.textContent = ctx.t("vault.reach.has"));
      let why = "";
      try {
        await giveAll(ctx, `${CORE}/estate/roles/${encodeURIComponent(role)}/grants`, patterns, scope, mode);
      } catch (error) {
        if (error.signin || needsPasskey(error)) throw error;
        why = givenError(ctx, error);
      }
      // What the role has now decides what is said: taking a part back can be refused too, and
      // the item can have moved halfway.
      const can = canOf((await loadReach(ctx, place)).holders, role);
      if (why && missing(level, can).length === patterns.length) return void (status.textContent = why);
      await done(missing(level, can).length ? `${why} ${ctx.t("vault.reach.half", { name })}`.trim() : ctx.t("vault.reach.given", { name }));
    }, form);
  });
}

// -- moving one item ----------------------------------------------------------------------------

export function moveForm(ctx, folder, name, folders) {
  const { t } = ctx;
  return `<form class="mvd-route-form" data-move>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.move.folder"))}</span>
    <select class="ds-select" name="to_folder">${folders.map((f) => `<option value="${esc(f)}"${f === folder ? " selected" : ""}>${esc(f)}</option>`).join("")}</select></label>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.move.name"))}</span>
    <input class="ds-input" name="to_name" required maxlength="128" value="${esc(name)}" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(t("vault.move.hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.move.plan"))}</button></div>
    <span class="mvd-item__status" role="status"></span><div data-plan aria-live="polite"></div></form>`;
}

function changeRow(ctx, one) {
  const { t } = ctx;
  const facts = [
    one.kind === "token" ? t("vault.move.token", { label: one.label || "" }) : "",
    one.gains.length ? t("vault.move.gains", { what: canText(ctx, one.gains).toLowerCase() }) : "",
    one.stricter.length ? t("vault.move.stricter", { what: canText(ctx, one.stricter).toLowerCase() }) : "",
  ].filter(Boolean).join(" · ");
  return `<li>${kindIcon(ctx, one)}<span><strong>${esc(one.name || t("vault.move.hidden"))}</strong> <span class="ds-muted">${esc(facts)}</span></span></li>`;
}

// First what would change, then the move itself. The button that goes on names the choice.
async function planPart(ctx, body) {
  const { t } = ctx;
  const plan = (more) => send(ctx, `${API}/secrets/move/plan`, "POST", { ...body, ...more });
  const { changes, may_accept: mayAccept } = await plan({});
  if (!changes.length) {
    return callout("info", `<p>${esc(t("vault.move.same"))}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="button" data-go="{}">${esc(t("vault.move.go"))}</button></div>`);
  }
  const accept = JSON.stringify({ accept: changes.map((c) => c.id) });
  const without = (await plan({ keep_out: true })).changes;
  return callout("warning", `<p>${esc(t("vault.move.changes"))}</p>
    <ul class="mvd-role__list">${changes.map((c) => changeRow(ctx, c)).join("")}</ul>
    <div class="mvd-form-actions">${without.length ? "" : `<button class="ds-btn ds-btn--primary" type="button" data-go='{"keep_out":true}'>${esc(t("vault.move.keep_out"))}</button>`}
    ${mayAccept ? `<button class="ds-btn" type="button" data-go="${esc(accept)}">${esc(t("vault.move.accept"))}</button>` : ""}</div>
    ${mayAccept ? "" : `<p>${esc(t("vault.move.not_yours"))}</p>`}`);
}

// `run` does one step and says what went wrong; `done` follows a move that was made.
export function bindMove(ctx, box, place, run, done) {
  const form = box.querySelector("[data-move]");
  if (!form) return;
  const show = form.querySelector("[data-plan]");
  const wanted = () => ({ ...place, to_folder: form.elements.to_folder.value, to_name: form.elements.to_name.value.trim() });
  // Another place needs another plan.
  form.addEventListener("input", () => { show.innerHTML = ""; });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    event.stopPropagation();
    show.innerHTML = "";
    run(async () => {
      const body = wanted();
      show.innerHTML = await planPart(ctx, body);
      for (const button of show.querySelectorAll("[data-go]")) {
        button.addEventListener("click", () => run(async () => {
          if (!button.isConnected) return; // another place was chosen since
          await send(ctx, `${API}/secrets/move`, "POST", { ...body, ...JSON.parse(button.dataset.go) });
          await done(body);
        }, form));
      }
    }, form);
  });
}

// -- old addresses ------------------------------------------------------------------------------

export async function aliasPart(ctx, may) {
  const { t } = ctx;
  const { aliases } = await optional(ctx.json(`${API}/aliases`), { aliases: [] });
  if (!aliases.length) return "";
  const used = (one) => one.used.length
    ? t("vault.alias.used", { who: one.used.map((u) => t("vault.alias.by", { name: u.name || t("vault.alias.someone"), count: u.uses, when: formatDateTime(u.last_at) })).join("; ") })
    : t("vault.alias.unused", { when: formatDateTime(one.moved_at) });
  const rows = aliases.map((one) => {
    const old = `${one.folder} / ${one.name}`;
    return `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(old)}</strong>
      <span>${esc(t("vault.alias.now", { place: `${one.now.folder} / ${one.now.name}` }))}</span><span class="ds-muted">${esc(used(one))}</span></span>
      ${may("security.alias.remove") ? confirmPart(ctx, { label: t("vault.alias.remove"), named: t("vault.alias.remove_named", { name: old }), text: t("vault.alias.remove_text"), attr: `data-alias="${esc(one.id)}"` }) : ""}</li>`;
  }).join("");
  return `<details class="mvd-mon-more"><summary>${esc(t("vault.alias.title", { count: aliases.length }))}</summary>
    <p>${esc(t("vault.alias.intro"))}</p><ul class="mvd-routes">${rows}</ul></details>`;
}

// -- the Vault card of a role ----------------------------------------------------------------------

function placeText(ctx, one) {
  const { t } = ctx;
  if (one.folder === null) return t("vault.role.everything");
  if (one.one_item) return t("vault.role.one_item", { folder: one.folder });
  return one.name ? `${one.folder} / ${one.name}` : t("vault.role.folder", { folder: one.folder });
}

export async function loadRoleVault(ctx, id, can) {
  const [reach, found] = await Promise.all([
    optional(ctx.json(`${API}/roles/${encodeURIComponent(id)}`), null),
    can ? optional(ctx.json(`${API}/folders`), null) : null,
  ]);
  if (!reach) return null;
  return { places: reach.places, folders: (found?.folders || []).filter((f) => !found.reserved.includes(f)) };
}

const inVault = (grant) => grant.scope?.startsWith("vault:");

// The rights on the Vault card are left out of the general table; a right on the vault that the
// card does not show (moving an item, for example) stays there.
export function outsideVault(grants, vault) {
  const shown = new Set((vault?.places || []).flatMap((one) => one.grants));
  return grants.filter((g) => !inVault(g) || !shown.has(g.id));
}

export function roleVaultPart(ctx, role, vault, can) {
  if (!vault) return "";
  const { t } = ctx;
  const own = new Set(role.grants.filter(inVault).map((g) => g.id));
  const rows = vault.places.map((one) => {
    const where = placeText(ctx, one);
    const except = one.except.length ? t("access.right.except", { scope: one.except.map((x) => placeText(ctx, x)).join(", ") }) : "";
    // A right that covers more than the vault is changed in the table of rights.
    const mine = can && one.grants.every((g) => own.has(g));
    const ids = esc(one.grants.join(" "));
    const values = one.can.some((c) => c !== "names");
    const modes = mine && values
      ? `<span class="mvd-modes" role="group" aria-label="${esc(t("access.mode.of", { name: where }))}">${MODES.map((m) =>
        `<button class="ds-btn" type="button" data-vault-mode="${m}" data-grants="${ids}" aria-pressed="${m === one.mode}">${esc(t(`access.mode.${m}`))}</button>`).join("")}</span>`
      : values ? `<span class="ds-muted">${esc(t(`access.mode.${one.mode}`))}</span>` : "";
    const remove = mine
      ? confirmPart(ctx, { label: t("access.right.remove"), named: t("access.right.remove_named", { name: where }), text: t(one.mode === "free" ? "access.right.remove_text" : "access.right.remove_stricter"), attr: `data-vault-remove="${ids}"` })
      : "";
    const facts = [canText(ctx, one.can), except, can && !mine ? t("vault.role.wider") : ""].filter(Boolean).join(" · ");
    return `<li class="mvd-right"><span class="mvd-route__body"><strong>${esc(where)}</strong><span class="ds-muted">${esc(facts)}</span></span>${modes}${remove}</li>`;
  }).join("");
  const add = can && vault.folders.length
    ? `<details class="mvd-mon-more"><summary>${esc(t("vault.role.add"))}</summary><form class="mvd-route-form" data-vault-add>
      <label class="ds-field"><span class="ds-label">${esc(t("vault.folder"))}</span>
      <select class="ds-select" name="folder" required>${option("", t("vault.role.choose"))}${vault.folders.map((f) => option(f, f)).join("")}</select><span class="ds-hint">${esc(t("vault.role.folder_hint"))}</span></label>
      <label class="ds-field"><span class="ds-label">${esc(t("vault.item"))}</span>
      <select class="ds-select" name="scope" disabled>${option("", t("vault.role.whole"))}</select></label>
      <label class="ds-field"><span class="ds-label">${esc(t("vault.role.level"))}</span>
      <select class="ds-select" name="level">${option("read", t("vault.can.read"))}${option("both", t("vault.can.both"))}</select></label>
      <label class="ds-field"><span class="ds-label">${esc(t("access.mode"))}</span>
      <select class="ds-select" name="mode">${MODES.map((m) => option(m, t(`access.mode.${m}_long`))).join("")}</select></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit" disabled>${esc(t("access.right.give"))}</button></div></form></details>`
    : "";
  return `<section class="mvd-mon-section"><h2>${esc(t("vault.title"))}</h2>
    ${rows ? `<ul class="mvd-role__list">${rows}</ul>` : `<p class="ds-muted">${esc(t("vault.role.empty"))}</p>`}${add}</section>`;
}

export function bindRoleVault(ctx, change, url) {
  const on = onEach(ctx.main);
  const grant = (id) => `${CORE}/grants/${encodeURIComponent(id)}`;
  const each = async (ids, step) => { for (const id of ids.split(" ")) await step(id); };
  on("[data-vault-mode]", "click", (el) => {
    if (el.getAttribute("aria-pressed") === "true") return;
    change(() => each(el.dataset.grants, (id) => send(ctx, `${grant(id)}/mode`, "PUT", { mode: el.dataset.vaultMode })), "access.saved",
      `[data-grants="${CSS.escape(el.dataset.grants)}"][data-vault-mode="${el.dataset.vaultMode}"]`);
  });
  on("[data-vault-remove]", "click", (el) =>
    change(() => each(el.dataset.vaultRemove, (id) => send(ctx, grant(id), "DELETE")), "access.right.removed"));
  const form = ctx.main.querySelector("[data-vault-add]");
  if (!form) return;
  const { folder, scope } = form.elements;
  const button = form.querySelector("button[type=submit]");
  folder.addEventListener("change", async () => {
    const chosen = folder.value;
    scope.disabled = button.disabled = true;
    scope.innerHTML = option("", ctx.t("vault.role.whole"));
    if (!chosen) return;
    let places;
    try {
      places = await ctx.json(`${API}/places?${new URLSearchParams({ folder: chosen })}`);
    } catch (error) {
      if (error.signin) ctx.signin();
      return;
    }
    if (folder.value !== chosen) return;
    scope.innerHTML = option(places.scope, ctx.t("vault.role.whole")) + places.items.map((i) => option(i.scope, i.name)).join("");
    scope.dataset.whole = places.scope;
    scope.disabled = button.disabled = false;
  });
  on("[data-vault-add]", "submit", (el, data) => {
    const at = data.get("scope");
    const patterns = [NAMES, READ, ...(data.get("level") === "both" ? [WRITE, ...(at === scope.dataset.whole ? [CREATE] : [])] : [])];
    change(() => giveAll(ctx, url, patterns, at, data.get("mode")), "access.right.given");
  });
}
