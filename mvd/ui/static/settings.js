// Settings (#/settings): the server's own settings, one card per topic with a status line
// first (ADR 0011, docs/design/product.md section 3). A person's own sign-in methods and
// notifications are on their account pages, never here. Plain ES module, no build step, no
// eval; every text goes through ctx.t, every interpolation through esc().
//
// A card is one line when closed: its name and how it stands; it opens to its fields. It has one
// explicit Save, which sends only what was changed; a value set on the server is read only; a
// secret is write only (type a new one and Save, or Remove) and is never shown back.
import { groupAttr } from "/static/ds/js/sections.js";
import { esc } from "/static/ds/js/nav.js";
import { figure, partOf } from "/static/brand.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { iconSvg } from "/static/ds/js/icons.js";
import { typeAgain } from "/static/leave.js";

const API = "/api/core/settings";
const MANAGE = "core.settings.manage";
// "Read the zones now" uses the read-only overview's own route with a fresh read.
const DNS_READ = "system.dns.read";
const DNS_API = "/api/system/dns?fresh=true";
// Copying a value from the vault into a secret setting.
const VAULT_API = "/api/security";
const VAULT_READ = "security.secret.read";
const GITHUB_API = "/api/security/github/check";

// state → design-system tone, icon and word: never colour alone.
const STATE = {
  works: { tone: "success", icon: "circle-check", word: "settings.state.works" },
  not_set_up: { tone: "warning", icon: "triangle-alert", word: "settings.state.not_set_up" },
  problem: { tone: "danger", icon: "octagon-alert", word: "settings.state.problem" },
  not_used: { tone: "info", icon: "info", word: "settings.state.not_used" },
};

// A time is a text field with a 24-hour HH:MM pattern: type=time hides the default and shows
// AM/PM in some browser languages.
const INPUT_TYPE = { number: "number", url: "url", email: "email" };
const TIME_PATTERN = "([01][0-9]|2[0-3]):[0-5][0-9]";

// Background work in the order of docs/settings.md; an unknown job goes last.
const JOB_ORDER = ["monitoring.run", "system.watch", "core.wake", "system.export", "docs.export"];

// Any domain's reason key renders as it is; the keys it lists are named "missing", or
// "not valid" when every one of them is a value on the server that does not fit.
function statusLine(ctx, line, byKey) {
  const { t } = ctx;
  const def = STATE[line.state] || STATE.not_used;
  const parts = [];
  if (line.reason) parts.push(t(line.reason, line.values || {}));
  if (line.missing && line.missing.length) {
    const names = line.missing.map((k) => (byKey[k] ? t(byKey[k].label) : k)).join(", ");
    const invalid = line.missing.every((k) => byKey[k] && byKey[k].invalid);
    parts.push(t(invalid ? "settings.status.not_valid" : "settings.status.missing", { names }));
  }
  const values = line.values || {};
  if (values.last_run_at) parts.push(t("settings.status.last_run", { when: formatDateTime(values.last_run_at) }));
  return `<span class="ds-status ds-status--${def.tone}">${iconSvg(def.icon, { size: 16 })}${esc(t(def.word))}</span>
    ${parts.length ? `<span class="mvd-settings__why">${esc(parts.join(" "))}</span>` : ""}`;
}

// Where a value comes from, and why it cannot be changed here (``locked``).
function sourceText(ctx, s) {
  const { t } = ctx;
  if (s.locked === "deploy-time") return t("settings.source.deploy");
  if (s.source === "environment") return t(s.legacy ? "settings.source.environment_legacy" : "settings.source.environment");
  // Not set on the server itself, but the password that goes with it is.
  if (s.locked === "environment") return t("settings.source.environment_tied");
  if (s.source === "saved") {
    const when = s.set_at ? formatDateTime(s.set_at) : "";
    return s.set_by ? t("settings.source.saved_by", { when, name: s.set_by }) : t("settings.source.saved", { when });
  }
  if (!s.editable) return t("settings.source.deploy");
  if (s.kind === "model") return ""; // its default belongs to one provider
  // The default shown in words, also when the field is empty (a placeholder is easy to miss).
  const fallback = s.default;
  // A choice that stands on its default already shows it.
  if (s.kind === "choice" && (s.value ?? fallback) === fallback) return "";
  if (fallback !== null && fallback !== undefined && fallback !== "" && s.kind !== "people") {
    return t("settings.source.default_value", { value: s.kind === "choice" ? t(`settings.choice.${fallback}`) : String(fallback) });
  }
  // Nothing saved and no default to name: say nothing.
  return "";
}

function peopleNames(s) {
  const names = Object.fromEntries((s.people || []).map((p) => [p.id, p.name]));
  if (Array.isArray(s.value)) return s.value.map((id) => names[id] || id).join(", ");
  // The default only names who can be reached: the maintainer without a confirmed address
  // gets nothing, so the page does not promise otherwise.
  const reachable = new Set((s.people || []).filter((p) => p.address).map((p) => p.id));
  return (s.default_people || []).filter((p) => reachable.has(p.id)).map((p) => p.name).join(", ");
}

// A deploy-time setting, or a list of people set on the server (an older single address):
// the server sends no value, only whether it is set.
function statusOnly(s) {
  return (!s.editable && s.locked === "deploy-time") || (s.kind === "people" && s.source === "environment");
}

function shownValue(ctx, s) {
  const { t } = ctx;
  if (statusOnly(s) && !s.invalid && s.kind !== "secret" && s.kind !== "path") {
    return t(s.present ? "settings.value.on_server" : "settings.value.not_set");
  }
  if (s.kind === "people") {
    const names = peopleNames(s);
    if (!names) return t("settings.people.nobody");
    return s.source === "saved" ? names : t("settings.people.default", { names });
  }
  if (s.invalid) return t("settings.value.invalid");
  if (s.kind === "secret" || s.kind === "path") {
    if (s.present && s.source === "environment") return t("settings.source.environment");
    return t(s.present ? "settings.value.set" : "settings.value.not_set");
  }
  if (s.value === null || s.value === undefined || s.value === "") return t("settings.value.not_set");
  if (s.kind === "choice") return t(`settings.choice.${s.value}`);
  return String(s.value);
}

function inputHtml(ctx, s, id, describedBy = "") {
  const { t } = ctx;
  const value = s.source === "saved" || s.kind === "model" ? s.value : "";
  const placeholder = s.default !== null && s.default !== undefined ? String(s.default) : "";
  const described = describedBy ? ` aria-describedby="${describedBy}"` : "";
  if (s.kind === "choice") {
    const current = s.value ?? s.default ?? "";
    return `<select class="ds-select" id="${id}" name="value" data-was="${esc(current)}"${described}>${s.choices
      .map((c) => `<option value="${esc(c)}"${c === current ? " selected" : ""}>${esc(t(`settings.choice.${c}`))}</option>`)
      .join("")}</select>`;
  }
  if (s.kind === "chat") {
    const current = s.value ?? "";
    return `<select class="ds-select" id="${id}" name="value" data-was="${esc(current)}"${described}><option value="${esc(current)}" selected>${esc(current || t("settings.muse.chat.pick"))}</option></select>`;
  }
  const type = INPUT_TYPE[s.kind] || "text";
  let limits = ' maxlength="500"';
  if (s.kind === "number") {
    limits = `${s.minimum !== null ? ` min="${esc(s.minimum)}"` : ""}${s.maximum !== null ? ` max="${esc(s.maximum)}"` : ""} inputmode="numeric"`;
  } else if (s.kind === "time") {
    limits = ` maxlength="5" pattern="${TIME_PATTERN}" title="${esc(t("settings.time.format"))}"`;
  }
  return `<input class="ds-input" id="${id}" name="value" type="${type}"${limits} autocomplete="off" spellcheck="false"${described} value="${esc(value ?? "")}" data-was="${esc(value ?? "")}" placeholder="${esc(placeholder)}"${s.kind === "model" && s.source === "default" ? " data-first" : ""}>`;
}

// A list of people: a checkbox per active person; one without a confirmed mail address is
// greyed with that reason (never hidden). One Save for the list.
function peopleHtml(ctx, s, id) {
  const { t } = ctx;
  // Saved: the list as saved (one who lost their address stays ticked, so it can be
  // unticked). Not saved: the default, but only who can be reached, so that saving the list
  // as shown always works.
  const reachable = new Set((s.people || []).filter((p) => p.address).map((p) => p.id));
  const chosen = new Set(Array.isArray(s.value) ? s.value : (s.default_people || []).map((p) => p.id).filter((id) => reachable.has(id)));
  const rows = (s.people || []).map((p, i) => {
    const box = `${id}-${i}`;
    const off = !p.address && !chosen.has(p.id);
    const reason = p.address ? "" : `<span class="ds-hint">${esc(t("settings.people.no_address"))}</span>`;
    return `<li><label class="mvd-settings__person" for="${box}"><input type="checkbox" id="${box}" name="person" value="${esc(p.id)}"${chosen.has(p.id) ? " checked" : ""}${off ? " disabled" : ""}>
      <span>${esc(p.name)}</span></label>${reason}</li>`;
  }).join("");
  return `<fieldset class="mvd-settings__people"><legend class="ds-label" id="${id}-name">${esc(t(s.label))}</legend>
    ${rows ? `<ul>${rows}</ul>` : `<p class="ds-muted">${esc(t("settings.people.none"))}</p>`}</fieldset>`;
}

// A value on the server that does not fit: an icon and words next to the field, never the
// value itself and never colour alone.
function invalidHtml(ctx, s) {
  if (!s.invalid) return "";
  return `<span class="ds-status ds-status--danger">${iconSvg("octagon-alert", { size: 16 })}${esc(ctx.t("settings.value.invalid"))}</span>`;
}

// A field that only counts with one provider shows once that one is chosen on the same card.
const onlyFor = (s) => (s.only ? ` data-only="${esc(s.only)}"` : "") + (s.unless ? ` data-unless="${esc(s.unless)}"` : "");
const providerOf = (form) => form?.querySelector('[data-key$="provider"] select')?.value;
function showChosen(form) {
  const card = form.closest("[data-topic]");
  const chosen = new Set([...card.querySelectorAll('[data-kind="choice"] select')].map((select) => select.value));
  for (const field of card.querySelectorAll("[data-only], [data-unless]")) {
    const { only, unless } = field.dataset;
    field.hidden = only ? !chosen.has(only) : [unless, "off"].includes(providerOf(field.closest("form")));
    // What is not shown is not asked for and not saved.
    for (const input of field.querySelectorAll("input, select")) {
      if (field.hidden && !input.disabled) { input.disabled = true; input.dataset.off = ""; }
      else if (!field.hidden && input.dataset.off !== undefined) { input.disabled = false; delete input.dataset.off; }
    }
  }
}

// The models of the provider that is chosen, from its own list. Without a list the name is typed.
async function fillModels(ctx, field) {
  const { t, json } = ctx;
  const form = field.closest("form");
  const provider = providerOf(form);
  const said = field.querySelector("[data-models]");
  if (!provider || !said) return;
  const goes = form.querySelector("[data-goes]");
  goes.textContent = provider === "off" ? "" : t(`settings.goes.${provider}`);
  field.dataset.asked = provider;
  said.textContent = provider === "off" || field.hidden ? "" : t("settings.model.loading");
  if (provider === "off" || field.hidden) return;
  let answer = { models: [], why: "no_list" };
  try {
    answer = await json(`/api/ai/models?provider=${encodeURIComponent(provider)}`);
  } catch (error) {
    if (error.signin) return void ctx.signin();
  }
  if (!field.isConnected || field.dataset.asked !== provider) return;
  const input = field.querySelector('[name="value"]');
  // What MVD has now: a model somebody saved counts at the provider that was saved with it, and the
  // one MVD begins with at its own provider only.
  const has = (field.dataset.has ??= input.dataset.was || "");
  const begins = input.dataset.first !== undefined;
  const saved = form.querySelector('[data-key$="provider"] select').dataset.was === provider;
  const base = (begins ? (answer.first ?? has) === has : saved) ? has : "";
  // What was picked or typed at this same provider stays; at another one it is no choice.
  const picked = (field.dataset.of ?? provider) === provider && input.value !== input.dataset.was;
  const now = picked ? input.value : base;
  field.dataset.of = provider;
  const fresh = document.createElement(answer.models.length ? "select" : "input");
  fresh.className = answer.models.length ? "ds-select" : "ds-input";
  Object.assign(fresh, { id: input.id, name: "value" });
  fresh.dataset.was = begins ? base : has;
  if (begins) fresh.dataset.first = "";
  if (answer.models.length) {
    const known = answer.models.some((m) => m.id === now);
    const first = known ? "" : now ? `<option value="${esc(now)}">${esc(t("settings.model.not_listed", { name: now }))}</option>` : `<option value="">${esc(t("settings.model.pick"))}</option>`;
    fresh.innerHTML = first + answer.models.map((m) => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join("");
    fresh.value = now;
  } else {
    Object.assign(fresh, { type: "text", maxLength: 200, autocomplete: "off", spellcheck: false, value: now });
  }
  const focused = input === document.activeElement;
  input.replaceWith(fresh);
  if (focused) fresh.focus({ preventScroll: true });
  const levels = () => {
    const can = answer.models.find((m) => m.id === fresh.value)?.levels || [];
    for (const option of form.querySelectorAll('[data-key$="level"] option')) option.disabled = can.length > 0 && option.value !== "own" && !can.includes(option.value);
  };
  levels();
  fresh.addEventListener("change", levels);
  const { why } = answer;
  const away = ["provider_unreachable", "provider_down", "provider_busy"].includes(why);
  const text = ["no_key", "no_address"].includes(why) ? (provider === "claude_code" ? "settings.status.concierge.no_install" : "settings.model.save_first")
    : away ? "settings.model.unreachable" : ["key_refused", "no_program"].includes(why) ? `settings.status.concierge.${why}` : "settings.model.no_list";
  said.textContent = answer.models.length ? "" : t(text);
}

// The chats at Muse that MVD may use, by name. What was chosen stays, also when it is gone there.
async function fillChats(ctx, field) {
  const { t, json } = ctx;
  if (field.hidden || field.dataset.filled) return;
  field.dataset.filled = "yes";
  const said = field.querySelector("[data-models]");
  said.textContent = t("settings.muse.chat.loading");
  let answer = { models: [], why: "" };
  try {
    answer = await json(`/api/ai/models?provider=${encodeURIComponent(field.dataset.only)}`);
  } catch (error) {
    if (error.signin) return void ctx.signin();
    answer.why = "failed";
  }
  if (!field.isConnected) return;
  const select = field.querySelector("select");
  const now = select.value;
  const names = answer.models.map((m) => m.id);
  if (names.length) {
    const gone = now && !names.includes(now);
    select.innerHTML = `${now ? "" : `<option value="">${esc(t("settings.muse.chat.pick"))}</option>`}${gone ? `<option value="${esc(now)}">${esc(t("settings.muse.chat.gone", { name: now }))}</option>` : ""}${names
      .map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("")}`;
    select.value = now;
  }
  const why = { no_address: "sign_in_first", no_key: "sign_in_first", signed_out: "sign_in_first", only_own: "only_own", no_list: "none" };
  // A sign-in that ended there is still kept here, and the field only knows that it is.
  const state = field.closest("[data-topic]").querySelector("[data-made]");
  if (answer.why === "signed_out" && state) state.textContent = t("settings.muse.state.over");
  said.textContent = names.length ? "" : t(`settings.muse.chat.${why[answer.why] || "no_list"}`);
}

function fieldHtml(ctx, s, may, secrets, clears) {
  const { t } = ctx;
  const id = `setting-${s.key.replace(/[^a-z0-9]/g, "-")}`;
  const hint = s.hint ? `<span class="ds-hint">${esc(t(s.hint))}</span>` : "";
  const from = sourceText(ctx, s);
  const source = from ? `<span class="ds-muted">${esc(from)}</span>` : "";
  // The result of a save or reset, next to the field it is about.
  const said = '<p class="mvd-settings__said" role="status" aria-live="polite"></p>';
  // Read only: set on the server, set when installing, or no right to change it.
  if (!s.editable || !may) {
    const shown = shownValue(ctx, s);
    const value = s.invalid ? invalidHtml(ctx, s) : `<strong>${esc(shown)}</strong>`;
    // "Set on the server" once, not as the value and again as where it comes from.
    const where = !s.invalid && shown === from ? "" : ` ${source}`;
    return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)}><p><span class="ds-label">${esc(t(s.label))}</span><br>
      ${value}${where}</p>${hint}</div>`;
  }
  if (s.kind === "secret") {
    if (!secrets) {
      return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)}><p><span class="ds-label">${esc(t(s.label))}</span><br>
        <strong>${esc(shownValue(ctx, s))}</strong> <span class="ds-muted">${esc(t("settings.secret.needs_vault"))}</span></p></div>`;
    }
    // MVD gets this one from a sign-in in the browser: nothing to type.
    if (s.made) {
      const state = s.present ? t("settings.muse.state.in", { name: s.set_by || "?" }) : t("settings.muse.state.out");
      return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)} role="group" aria-labelledby="${id}-name">
        <p><span class="ds-label" id="${id}-name">${esc(t(s.label))}</span><br><strong data-made>${esc(state)}</strong></p>${hint}
        <div class="mvd-form-actions"><button class="ds-btn" type="button" data-sign-in>${esc(t(s.present ? "settings.muse.start_again" : "settings.muse.start"))}</button>
        ${s.present ? `<button class="ds-btn" type="button" data-sign-out>${esc(t("settings.muse.end"))}</button>` : ""}</div>${said}</div>`;
    }
    // In the card's own form: type a new one and Save. Empty keeps what is there (the server
    // refuses one of only spaces). While something is typed over a saved one, the field says
    // that Save replaces it: the old one cannot be read back.
    const state = s.present ? `${t("settings.secret.is_set")} ${from}`.trim() : t("settings.secret.not_set");
    return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)} data-kind="secret">
      <label class="ds-field" for="${id}"><span class="ds-label" id="${id}-name">${esc(t(s.label))}</span>
      <input class="ds-input" id="${id}" name="value" type="password" autocomplete="new-password" data-1p-ignore data-lpignore="true" maxlength="16384" data-was=""${s.present ? ` aria-describedby="${id}-replaces"` : ""}>
      ${hint}<span class="ds-hint">${esc(state)}</span></label>
      ${s.present ? `<p class="ds-hint mvd-settings__clears" id="${id}-replaces" data-replaces hidden>${iconSvg("triangle-alert", { size: 16 })}<span>${esc(t("settings.secret.replaces"))}</span></p>` : ""}
      ${s.present ? `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-clear aria-describedby="${id}-name">${esc(t("settings.secret.remove"))}</button></div>` : ""}
      ${ctx.mayPick ? `<details class="mvd-mon-more" data-pick><summary aria-describedby="${id}-name">${esc(t("settings.pick"))}</summary><p class="ds-muted">${esc(t("settings.pick.loading"))}</p></details>` : ""}${said}</div>`;
  }
  // Back to the default is its own button: it takes effect at once, like removing a secret.
  const reset = s.source === "saved"
    ? `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-clear aria-describedby="${id}-name">${esc(t("settings.reset"))}</button></div>`
    : "";
  if (s.kind === "people") {
    return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)} data-kind="people">
      ${peopleHtml(ctx, s, id)}${hint}
      <p><span class="ds-muted">${esc(shownValue(ctx, s))}</span>${s.source === "default" ? "" : ` ${source}`}</p>${reset}${said}</div>`;
  }
  // Preview of the consequence before the change: a saved password goes with this value.
  const preview = clears
    ? `<p class="ds-hint mvd-settings__clears" id="${id}-clears">${iconSvg("triangle-alert", { size: 16 })}<span>${esc(t("settings.secret.clears"))}</span></p>`
    : "";
  return `<div class="mvd-settings__field" data-key="${esc(s.key)}"${onlyFor(s)} data-kind="${esc(s.kind)}">
    <label class="ds-field" for="${id}"><span class="ds-label" id="${id}-name">${esc(t(s.label))}</span>${inputHtml(ctx, s, id, clears ? `${id}-clears` : "")}${hint}</label>
    ${s.key.endsWith("provider") ? '<p class="ds-hint" data-goes role="status"></p>' : ""}${["model", "chat"].includes(s.kind) ? '<p class="ds-hint" data-models role="status"></p>' : ""}
    ${preview}${source ? `<p>${source}</p>` : ""}${reset}${said}</div>`;
}

// What a field holds now and whether a person changed it: { value } (null is back to the
// default), or null when it is as it was drawn.
function changeOf(field) {
  if (field.dataset.kind === "people") {
    const boxes = [...field.querySelectorAll('input[name="person"]')];
    if (boxes.every((box) => box.checked === box.defaultChecked)) return null;
    return { value: boxes.filter((box) => box.checked).map((box) => box.value) };
  }
  const input = field.querySelector('[name="value"]');
  if (field.dataset.kind === "secret") return input.value === "" ? null : { value: input.value };
  const text = input.value.trim();
  if (text === input.dataset.was) return null;
  if (text === "") return { value: null };
  return { value: field.dataset.kind === "number" ? Number(text) : text };
}

// What is typed but not saved, to put back after a redraw. Stays in this page's memory.
function keepTyped(root, saved) {
  const kept = [];
  for (const field of root.querySelectorAll("[data-kind]")) {
    if (saved.has(field.dataset.key)) continue;
    if (field.dataset.kind === "people") {
      if (changeOf(field)) kept.push([field.dataset.key, [...field.querySelectorAll("input:checked")].map((box) => box.value)]);
    } else {
      const input = field.querySelector('[name="value"]');
      if (input.value !== (input.dataset.was || "")) kept.push([field.dataset.key, input.value]);
    }
  }
  return (fresh) => {
    for (const [key, value] of kept) {
      const field = fresh.querySelector(`[data-kind][data-key="${CSS.escape(key)}"]`);
      if (!field) continue;
      if (Array.isArray(value)) for (const box of field.querySelectorAll('input[name="person"]')) box.checked = value.includes(box.value);
      else {
        const input = field.querySelector('[name="value"]');
        // A chat that was picked is not in the list yet: that comes after this.
        if (field.dataset.kind === "chat" && value && input.value !== value) input.add(new Option(value, value));
        typeAgain(input, value);
      }
      // A password typed before still replaces the saved one.
      const replaces = field.querySelector("[data-replaces]");
      if (replaces) replaces.hidden = value === "";
    }
    // Which fields count follows from the provider that is chosen, also from one put back.
    for (const [key] of kept.filter(([k]) => k.endsWith("provider"))) {
      const select = fresh.querySelector(`[data-key="${CSS.escape(key)}"] select`);
      const model = select?.closest("form")?.querySelector('[data-kind="model"]');
      if (model) model.dataset.of = select.value;
      select?.dispatchEvent(new Event("change", { bubbles: true }));
    }
  };
}

// "Choose from the vault": the names a person may see there; those that look like the setting
// ("anthropic" for its key) come first. The value itself never comes to this page.
async function fillPick(ctx, fold) {
  const { t, json } = ctx;
  const { key } = fold.closest("[data-key]").dataset;
  const { folders, reserved } = await json(`${VAULT_API}/folders`);
  const lists = await Promise.all(folders.filter((f) => !reserved.includes(f)).map((f) => json(`${VAULT_API}/folders/${f.split("/").map(encodeURIComponent).join("/")}/items`)));
  const word = key.split(".").pop().split("_")[0];
  const fits = (i) => `${i.folder}/${i.name}`.toLowerCase().includes(word);
  const items = lists.flatMap((l) => l.items.map((name) => ({ folder: l.folder, name })));
  items.sort((a, b) => fits(b) - fits(a));
  const id = `pick-${key.replace(/[^a-z0-9]/g, "-")}`;
  const drawn = document.createElement("div");
  drawn.innerHTML = items.length
    ? `<label class="ds-field" for="${id}"><span class="ds-label">${esc(t("settings.pick.which"))}</span><select class="ds-select" id="${id}">${items
      .map((i) => `<option data-folder="${esc(i.folder)}" data-name="${esc(i.name)}">${esc(`${i.folder} / ${i.name}`)}</option>`).join("")}</select>
      <span class="ds-hint">${esc(t("settings.pick.hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn" type="button" data-pick-use>${esc(t("settings.pick.use"))}</button></div>`
    : `<p class="ds-muted">${esc(t("settings.pick.none"))}</p>`;
  fold.querySelector(":scope > p")?.replaceWith(drawn);
}

function aboutHtml(ctx, line) {
  const { t } = ctx;
  const values = (line && line.values) || {};
  return `${figure()}<dl class="mvd-settings__about">
    <dt>${esc(t("settings.about.version"))}</dt><dd>${esc(values.version || "")}</dd>
    <dt>${esc(t("settings.about.backup"))}</dt><dd>${esc(values.backup_at ? formatDateTime(values.backup_at) : t("settings.about.no_backup"))}</dd></dl>
    <p><a href="#/reception?setup=1">${esc(t("setup.open_list"))}</a></p><p>${partOf(t)}</p>`;
}

// Background work: one line per job, with its state (icon and word), last run, and the
// command that should run when it is late or never ran.
function jobsHtml(ctx, line) {
  const { t } = ctx;
  const rank = (job) => (JOB_ORDER.includes(job.job) ? JOB_ORDER.indexOf(job.job) : JOB_ORDER.length);
  const items = [...((line && line.items) || [])].sort((a, b) => rank(a) - rank(b));
  if (!items.length) return "";
  return `<ul class="mvd-settings__jobs">${items.map((job) => {
    // An optional job that never ran is neutral, not a warning.
    if (job.state === "not_set_up" && job.required === "false") {
      return `<li><span class="ds-status ds-status--info">${iconSvg(STATE.not_used.icon, { size: 16 })}${esc(t(STATE.not_used.word))}</span>
      <strong>${esc(t(job.label))}</strong> <span class="ds-muted">${esc(t("settings.job.optional"))}</span>
      <span class="ds-hint">${esc(t("settings.job.optional_how"))} <code>${esc(job.command)}</code></span></li>`;
    }
    const def = STATE[job.state] || STATE.not_used;
    const when = job.last_run_at
      ? t("settings.job.last_run", { when: formatDateTime(job.last_run_at) })
      : t("settings.job.never");
    const fix = job.state === "problem" || job.state === "not_set_up"
      ? `<span class="ds-hint">${esc(t(job.state === "problem" ? "settings.job.late" : "settings.job.not_seen", { minutes: job.late_after_minutes }))} <code>${esc(job.command)}</code></span>`
      : "";
    return `<li><span class="ds-status ds-status--${def.tone}">${iconSvg(def.icon, { size: 16 })}${esc(t(def.word))}</span>
      <strong>${esc(t(job.label))}</strong> <span class="ds-muted">${esc(job.state === "not_used" ? t("settings.job.not_used") : when)}</span>${fix}</li>`;
  }).join("")}</ul>`;
}

function cardHtml(ctx, topic, rows, line, byKey, may, secrets, mayDns, clearing, open, more) {
  const { t } = ctx;
  const head = `<h2 id="settings-${topic}">${esc(t(`settings.topic.${topic}`))}</h2>`;
  const status = line ? statusLine(ctx, line, byKey) : "";
  const intro = `<p class="ds-muted">${esc(t(`settings.topic.${topic}.about`))}</p>`;
  const html = (list) => list.map((s) => fieldHtml(ctx, s, may, secrets, clearing.has(s.key))).join("");
  // One Save for all that can be changed here, a password included. What nobody has to look at
  // to get going is folded away below that, with a Save of its own.
  const form = (list) => (may && list.some((s) => s.editable && (s.kind !== "secret" || secrets))
    ? `<form class="mvd-settings__form" data-save>${html(list)}<div class="mvd-settings__save"><button class="ds-btn ds-btn--primary" type="submit" aria-describedby="settings-${topic}">${esc(t("settings.save"))}</button>
      <p class="mvd-settings__said" role="status" aria-live="polite"></p></div></form>`
    : html(list));
  // Who does it first, then what only that one needs.
  if (rows.some((s) => s.only)) {
    const place = (s) => (s.key.endsWith(".provider") ? 0 : s.only ? 1 : 2);
    rows = [...rows].sort((a, b) => place(a) - place(b));
  }
  const rest = rows.filter((s) => s.more);
  const fields = `${form(rows.filter((s) => !s.more))}${rest.length
    ? `<details class="mvd-mon-more" data-more${more ? " open" : ""}><summary>${esc(t("settings.more"))}</summary>${form(rest)}</details>` : ""}`;
  let extra = "";
  if (topic === "mail" && may) {
    extra = `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-mail-test>${esc(t("settings.mail.test"))}</button></div>`;
  } else if (topic === "dns" && mayDns) {
    extra = `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-dns-test>${esc(t("settings.dns.test"))}</button></div>
      <p class="ds-muted">${esc(t("settings.dns.read_only"))} <a href="#/domains?tab=dns">${esc(t("settings.dns.overview"))}</a></p>`;
  } else if (topic === "github") {
    extra = `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-github-check>${esc(t("settings.github.check"))}</button></div>
      <p class="ds-muted">${esc(t("settings.github.roles"))} <a href="#/roles">${esc(t("domain.roles"))}</a></p>`;
  } else if (topic === "background") {
    extra = jobsHtml(ctx, line);
  } else if (topic === "about") {
    extra = aboutHtml(ctx, line);
  }
  const said = ["mail", "dns", "github"].includes(topic) ? '<p class="mvd-settings__said" role="status" aria-live="polite"></p>' : "";
  // Closed, the card is its name and how it stands; the whole line opens it.
  return `<section class="ds-card mvd-settings__card" data-topic="${esc(topic)}" aria-labelledby="settings-${topic}">
    <details class="mvd-settings__fold" ${groupAttr("settings", "settings")} data-fold${open ? " open" : ""}><summary>${head}${status}</summary>
    <div class="mvd-settings__body">${intro}${fields}${extra}</div></details>${said}</section>`;
}

function problemKey(error) {
  const code = error.detail && typeof error.detail === "object" ? error.detail.code : "";
  if (error.status === 202) return "settings.waits";
  if (code === "strong_sign_in") return "settings.error.strong";
  if (code === "needs_vault") return "settings.secret.needs_vault";
  if (code && code.startsWith("locked_")) return "settings.error.locked";
  if (code === "no_address") return "settings.mail.no_address";
  if (code === "mail_not_set_up") return "settings.mail.not_set_up";
  if (code === "send_failed") return "settings.mail.failed";
  if (code === "dns_not_configured") return "settings.dns.not_set_up";
  if (code === "dns_settings_invalid") return "settings.dns.invalid";
  if (code === "github_not_set_up") return "settings.github.not_set_up";
  if (code === "github_settings_invalid") return "settings.github.invalid";
  if (code === "github_app_refused") return "settings.github.refused";
  if (code && code.startsWith("github_")) return "settings.github.unavailable";
  if (code === "dns_unavailable") return "settings.dns.unavailable";
  if (error.status === 400) return "settings.error.invalid";
  if (error.status === 403) return "settings.error.forbidden";
  return "error.load";
}

// Why one field of a card is refused (PATCH /api/core/settings); any other code is a lock.
const REFUSED = { invalid: "settings.error.invalid", needs_vault: "settings.secret.needs_vault" };

// The status line that belongs to an element: its field's, else its card's.
function saidFor(root, el) {
  const field = el && el.closest("[data-key]");
  const own = field && field.querySelector(":scope > .mvd-settings__said");
  if (own) return own;
  const save = el && el.closest("form[data-save]");
  if (save) return save.querySelector(".mvd-settings__save > .mvd-settings__said");
  const card = el && el.closest(".mvd-settings__card");
  return (card && card.querySelector(":scope > .mvd-settings__said")) || root.querySelector("#settings-status");
}

// What the server finds out after a save can take a moment (whether a provider takes a key): the
// status line of its card follows that for a while, and what is wrong also comes next to Save.
const FOLLOW = { every: 2000, times: 6 };
function followStatus(ctx, topic, byKey, left = FOLLOW.times) {
  const card = ctx.main.querySelector(`.mvd-settings [data-topic="${CSS.escape(topic)}"]`);
  if (!left || !card) return;
  setTimeout(async () => {
    const summary = card.querySelector(":scope > details > summary");
    let line = null;
    try {
      if (card.isConnected) line = (await ctx.json(`${API}/status`)).topics.find((l) => l.topic === topic);
    } catch {
      return; // the card keeps what it said; opening the page again reads it anew
    }
    if (!line || !card.isConnected) return;
    const fresh = document.createElement("template");
    fresh.innerHTML = statusLine(ctx, line, byKey);
    const now = summary.querySelector(".mvd-settings__why")?.textContent;
    if (fresh.content.querySelector(".mvd-settings__why")?.textContent !== now) {
      summary.replaceChildren(summary.querySelector("h2"), fresh.content);
      if (line.state === "problem" && line.reason) card.querySelector("form[data-save] .mvd-settings__save > .mvd-settings__said").textContent = ctx.t(line.reason, line.values || {});
    }
    followStatus(ctx, topic, byKey, left - 1);
  }, FOLLOW.every);
}

export async function showSettings(ctx) {
  const { main, t, json } = ctx;
  const [answer, status, me] = await Promise.all([json(API), json(`${API}/status`), json("/api/core/me")]);
  const may = (me.actions || []).includes(MANAGE);
  ctx.mayPick = may && (me.actions || []).includes(VAULT_READ);
  const mayDns = (me.actions || []).includes(DNS_READ);
  const labels = Object.fromEntries(answer.settings.map((s) => [s.key, s.label]));
  const byKey = Object.fromEntries(answer.settings.map((s) => [s.key, s]));
  // The settings whose change would remove a password saved on this page.
  const clearing = new Set(
    answer.settings.filter((s) => s.kind === "secret" && s.source === "saved").flatMap((s) => s.tied || []),
  );
  const lines = Object.fromEntries(status.topics.map((l) => [l.topic, l]));
  const topics = [...answer.topics];
  for (const l of status.topics) if (!topics.includes(l.topic)) topics.push(l.topic);
  const order = answer.order || [];
  const rank = (topic) => (order.includes(topic) ? order.indexOf(topic) : order.length);
  topics.sort((a, b) => rank(a) - rank(b));
  // A card shows its status; its fields unfold. Open: what is broken, what a link asks for, and
  // whatever was open before a redraw.
  const query = ctx.shownCard ? null : new URLSearchParams(location.hash.split("?")[1] || "").get("card");
  const wasOpen = new Set([...main.querySelectorAll(".mvd-settings__card:has(> details[open])")].map((el) => el.dataset.topic));
  const moreOpen = new Set([...main.querySelectorAll(".mvd-settings__card:has([data-more][open])")].map((el) => el.dataset.topic));
  const isOpen = (topic) => wasOpen.has(topic) || topic === query || (!ctx.shownCard && lines[topic]?.state === "problem");
  const cards = topics
    .map((topic) => cardHtml(ctx, topic, answer.settings.filter((s) => s.topic === topic), lines[topic], byKey, may, answer.secrets, mayDns, clearing, isOpen(topic), moreOpen.has(topic)))
    .join("");
  main.innerHTML = `<div class="mvd-settings"><h1>${esc(t("settings.title"))}</h1>
    <p>${esc(t("settings.intro"))} <a href="#/account">${esc(t("account.page"))}</a> · <a href="#/push">${esc(t("push.title"))}</a></p>
    <p id="settings-status" role="status" aria-live="polite"></p>${cards}</div>`;
  const root = main.querySelector(".mvd-settings");
  // A link to one card (#/settings?card=mail), once: a redraw after saving stays where it was.
  ctx.shownCard = true;
  const asked = topics.includes(query) && root.querySelector(`#settings-${query}`);
  if (asked) {
    asked.tabIndex = -1;
    asked.focus({ preventScroll: true });
    asked.closest(".mvd-settings__card").scrollIntoView({ block: "start" });
  }
  // Every message goes next to what it is about: the field, or the card for a test.
  const say = (near, key, vars) => { saidFor(root, near).textContent = t(key, vars); };
  const hush = (near) => { saidFor(root, near).textContent = ""; };

  // Redraw after a change; the page reads everything afresh. What was typed elsewhere and the
  // scroll position stay, the message comes next to what it is about, and focus goes back to
  // the button (or the field when that button is gone). ``find`` looks that place up in the
  // new page. When the change removed a saved password, say plainly to enter it again.
  const redraw = async (saved, find, text, cleared) => {
    const putBack = keepTyped(root, new Set(saved));
    const top = window.scrollY;
    await showSettings(ctx);
    putBack(main);
    const { near, focus } = find();
    window.scrollTo(0, top);
    if (!near) return;
    focus?.focus({ preventScroll: true });
    const said = saidFor(main, near);
    said.textContent = cleared && cleared.length ? `${text} ${t("settings.secret.cleared_again")}` : text;
    // The message below the buttons can sit just under the fold: bring it in, no further.
    said.scrollIntoView({ block: "nearest" });
  };
  const afterOne = (key, button, text, changed) => redraw([key], () => {
    const near = main.querySelector(`[data-key="${CSS.escape(key)}"]`);
    return { near, focus: near?.querySelector(button) || near?.querySelector("input, select, button") };
  }, text, changed.cleared);
  const fail = (near, error, key) => {
    if (error.signin) return ctx.signin();
    say(near, key || problemKey(error));
  };

  // Which fields count, and which models there are, follows from the provider that is chosen.
  for (const form of root.querySelectorAll("form[data-save]")) showChosen(form);
  const filling = new WeakMap(); // the list of models that a card still waits for
  const models = (form) => { for (const field of form.querySelectorAll('[data-kind="model"]')) filling.set(form, fillModels(ctx, field)); };
  const chats = () => { for (const field of root.querySelectorAll('[data-fold][open] [data-kind="chat"]')) fillChats(ctx, field); };
  root.addEventListener("change", (event) => {
    const form = event.target.closest("form[data-save]");
    if (!form || !event.target.closest('[data-kind="choice"]')) return;
    showChosen(form);
    if (event.target.closest('[data-key$="provider"]')) { models(form); chats(); }
  });
  for (const fold of root.querySelectorAll("[data-fold]")) {
    const once = () => { if (fold.open) { fold.removeEventListener("toggle", once); fold.querySelectorAll("form[data-save]").forEach(models); chats(); } };
    fold.addEventListener("toggle", once);
    once();
  }

  // A new edit, or a value the browser refuses, makes an earlier result stale.
  root.addEventListener("input", (event) => {
    hush(event.target);
    const replaces = event.target.closest('[data-kind="secret"]')?.querySelector("[data-replaces]");
    if (replaces) replaces.hidden = event.target.value === "";
    const form = event.target.closest("form[data-save]");
    if (form) hush(form);
  });
  root.addEventListener("invalid", (event) => hush(event.target), true);

  // One Save for a card. The plain values go first, all or nothing; then each password that was
  // typed, on its own (the server keeps a secret apart). That order matters: a new server address
  // removes the saved password, and the one typed with it must come after.
  const saveCard = async (form) => {
    // Until its list is there, the model on the card can be one of the provider before.
    const submit = form.querySelector('[type="submit"]');
    if (submit.disabled) return null;
    submit.disabled = true;
    try {
      for (let now; now !== filling.get(form);) await (now = filling.get(form));
    } finally { submit.disabled = false; }
    if (!form.isConnected) return null;
    const { topic } = form.closest("[data-topic]").dataset;
    const part = form.closest("[data-more]") ? "[data-more] " : "";
    const fields = [...form.querySelectorAll("[data-kind]")].filter((field) => !field.hidden);
    const changes = {};
    const passwords = {};
    for (const field of fields) {
      hush(field);
      for (const input of field.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
      const change = changeOf(field);
      if (!change) continue;
      if (field.dataset.kind === "secret") passwords[field.dataset.key] = change.value;
      else changes[field.dataset.key] = change.value;
    }
    const keys = Object.keys(changes);
    if (!keys.length && !Object.keys(passwords).length) return say(form, "settings.nothing_changed");
    // Next to each field why it is refused, next to the button that nothing is saved.
    const refuse = (why) => {
      say(form, "settings.none_saved");
      let first = null;
      for (const field of fields) {
        const code = why[field.dataset.key];
        if (!code) continue;
        const people = field.dataset.kind === "people";
        const empty = people && !changes[field.dataset.key]?.length;
        say(field, empty ? "settings.people.pick" : people && code === "invalid" ? "settings.people.refused" : code === "invalid" && /^ai\..*address$/.test(field.dataset.key) ? (field.dataset.key === "ai.muse.address" ? "settings.error.address_https" : "settings.error.address") : REFUSED[code] || "settings.error.locked");
        const input = field.querySelector("input, select");
        input?.setAttribute("aria-invalid", "true");
        first ||= input;
      }
      first?.focus();
    };
    const nobody = keys.filter((key) => Array.isArray(changes[key]) && !changes[key].length);
    const blank = Object.keys(passwords).filter((key) => passwords[key].trim() === "");
    if (nobody.length || blank.length) return refuse(Object.fromEntries([...nobody, ...blank].map((key) => [key, "invalid"])));
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    const saved = [];
    let cleared = [];
    const again = (text) => redraw(saved, () => {
      const near = main.querySelector(`[data-topic="${CSS.escape(topic)}"] ${part}form[data-save]`);
      return { near, focus: near?.querySelector('[type="submit"]') };
    }, text, cleared);
    const names = () => saved.map((key) => t(labels[key]).replace(/\?$/, "")).join(", ");
    // The save is done; when the page cannot be read again, say what was saved where it stands.
    const shown = async (text) => {
      try {
        await again(text);
      } catch (error) {
        if (error.signin) return ctx.signin();
        button.disabled = false;
        saidFor(root, form).textContent = text;
      }
      return null;
    };
    try {
      if (keys.length) {
        const changed = await json(API, { method: "PATCH", body: JSON.stringify({ changes }) });
        saved.push(...keys);
        cleared = changed.cleared || [];
      }
      for (const [key, value] of Object.entries(passwords)) {
        await json(`${API}/${encodeURIComponent(key)}`, { method: "PUT", body: JSON.stringify({ value }) });
        saved.push(key);
        // Entered again in this same save: nothing left to ask for.
        cleared = cleared.filter((gone) => gone !== key);
      }
    } catch (error) {
      if (error.signin) return ctx.signin();
      if (!saved.length) {
        button.disabled = false;
        if (error.detail?.code === "refused") return refuse(error.detail.refused);
        return fail(form, error);
      }
      // Part went through before this one failed: show the page as it now stands and say both.
      return shown(`${t("settings.saved", { name: names() })} ${t("settings.rest_failed", { why: t(problemKey(error)) })}`);
    }
    await shown(t("settings.saved", { name: names() }));
    followStatus(ctx, topic, byKey);
    return null;
  };

  root.addEventListener("submit", (event) => {
    event.preventDefault();
    if (event.target.matches("form[data-save]")) saveCard(event.target);
  });

  // ``toggle`` does not bubble, so it is caught on the way down.
  root.addEventListener("toggle", (event) => {
    const fold = event.target;
    if (!fold.matches("[data-pick]") || !fold.open || fold.dataset.filled) return;
    fold.dataset.filled = "yes";
    fillPick(ctx, fold).catch((error) => {
      delete fold.dataset.filled;
      fold.open = false;
      fail(fold, error);
    });
  }, true);

  // Signing in at the server that talks with Muse: the browser goes there and comes back here.
  const MUSE_KEY = "ai.muse.sign_in";
  const museFails = (near, error) => {
    if (error.signin) return ctx.signin();
    const key = `settings.muse.error.${error.detail?.code}`;
    const known = ["no_address", "other_address", "provider_unreachable"].includes(error.detail?.code);
    return say(near, known ? key : error.status === 409 && error.detail?.code !== "needs_vault" ? "settings.muse.error" : problemKey(error));
  };
  const cameBack = new URLSearchParams(location.hash.split("?")[1] || "");
  if (cameBack.has("muse")) {
    // Off the address at once: it counts one time only.
    history.replaceState(history.state, "", "#/settings?card=concierge");
    const near = root.querySelector(`[data-key="${MUSE_KEY}"] [data-sign-in]`);
    if (near && cameBack.get("muse") === "no") say(near, "settings.muse.no");
    else if (near) {
      json("/api/ai/muse/finish", { method: "POST", body: JSON.stringify({ state: cameBack.get("muse"), code: cameBack.get("code") || "" }) })
        .then(() => afterOne(MUSE_KEY, "[data-sign-in]", t("settings.muse.signed_in"), {}))
        .catch((error) => museFails(near, error));
    }
  }

  root.addEventListener("click", async (event) => {
    const sign = event.target.closest("button[data-sign-in], button[data-sign-out]");
    if (sign) {
      const { key } = sign.closest("[data-key]").dataset;
      const typed = root.querySelector('[data-key="ai.muse.address"] [name="value"]');
      if (typed && typed.value.trim() !== typed.dataset.was) return say(sign, "settings.muse.error.no_address");
      hush(sign);
      sign.disabled = true;
      try {
        if (sign.matches("[data-sign-in]")) {
          const { go } = await json("/api/ai/muse/start", { method: "POST", body: "{}" });
          location.assign(go);
          return;
        }
        const { ended_there: there } = await json("/api/ai/muse/end", { method: "POST", body: "{}" });
        await afterOne(key, "[data-sign-in]", t(there ? "settings.muse.ended" : "settings.muse.ended_here"), {});
      } catch (error) {
        sign.disabled = false;
        museFails(sign, error);
      }
      return;
    }
    const pick = event.target.closest("button[data-pick-use]");
    if (pick) {
      const { key } = pick.closest("[data-key]").dataset;
      const { folder, name } = pick.closest("[data-pick]").querySelector("select").selectedOptions[0].dataset;
      hush(pick);
      pick.disabled = true;
      try {
        const changed = await json(`${VAULT_API}/secrets/use`, { method: "POST", body: JSON.stringify({ folder, name, setting: key }) });
        // It waits for a person: nothing is copied yet.
        if (changed.status) throw Object.assign(new Error("waits"), { status: 202 });
        await afterOne(key, "[data-pick] > summary", t("settings.pick.used", { name: t(labels[key]), item: `${folder} / ${name}` }), changed);
        followStatus(ctx, byKey[key].topic, byKey);
      } catch (error) {
        pick.disabled = false;
        const why = { 404: "vault.error.not_found", 429: "vault.error.too_many", 503: "vault.error.unavailable" }[error.status];
        fail(pick, error, why);
      }
      return;
    }
    const clear = event.target.closest("button[data-clear]");
    if (clear) {
      const key = clear.closest("[data-key]").dataset.key;
      try {
        const changed = await json(`${API}/${encodeURIComponent(key)}`, { method: "DELETE" });
        const gone = byKey[key]?.kind === "secret" ? "settings.secret.removed" : "settings.cleared";
        await afterOne(key, "[data-clear]", t(gone, { name: t(labels[key]) }), changed);
      } catch (error) {
        fail(clear, error);
      }
      return;
    }
    const dns = event.target.closest("button[data-dns-test]");
    if (dns) {
      say(dns, "settings.dns.reading");
      try {
        const found = await json(DNS_API);
        if (!found.configured) {
          say(dns, "settings.dns.not_set_up");
          return;
        }
        const records = found.zones.reduce((sum, z) => sum + z.records.length, 0);
        say(dns, "settings.dns.read", { zones: found.zones.length, records });
      } catch (error) {
        fail(dns, error);
      }
      return;
    }
    const github = event.target.closest("button[data-github-check]");
    if (github) {
      say(github, "settings.github.checking");
      try {
        const found = await json(GITHUB_API);
        const where = found.accounts.length ? "settings.github.works" : "settings.github.nowhere";
        say(github, where, { app: found.app, accounts: found.accounts.join(", ") });
      } catch (error) {
        fail(github, error);
      }
      return;
    }
    const test = event.target.closest("button[data-mail-test]");
    if (test) {
      hush(test);
      try {
        await json(`${API}/mail/test`, { method: "POST" });
        say(test, "settings.mail.sent");
      } catch (error) {
        // "Not set up" from the server also covers a value on the server that does not
        // fit; the Mail card's own status line tells the two apart.
        const code = error.detail && typeof error.detail === "object" ? error.detail.code : "";
        const invalid = code === "mail_not_set_up" && lines.mail && lines.mail.state === "problem";
        fail(test, error, invalid ? "settings.mail.server_invalid" : "");
      }
    }
  });
}
