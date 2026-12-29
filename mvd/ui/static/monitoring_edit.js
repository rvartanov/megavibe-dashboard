// What is watched, and changing it (plan step 17, docs/design/monitoring.md 3.5): the Checks
// tab, and behind it one page per change: something new (#/monitoring/new, which a link may
// fill in: ?type=tls&host=example.test&system=<id>, or ?via=<machine>), a check (#/monitoring/check/<id>) and a
// thing (#/monitoring/edit/<id>). Without the right to change it, the list is read only.
// The form of a check follows from the fields the server gives for its type. Plain ES module.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { PAGE, PUSH, SECTION, SECTIONS, checkNames, checkState, everyText, placed, stateIcon, stateBadge, textOf } from "/static/monitoring_parts.js";

export const EDIT_VIEWS = new Set(["new", "check", "edit"]);
const API = "/api/monitoring";
const CHECKS = `${PAGE}?tab=checks`;
// The kinds of check in the order a person thinks of them; others follow as the server has them.
const TYPES = ["http", "tls", "domain", "dns", "push", "tcp", "site", "line", "github", "usage", "usage_push"];
// The same for what the agent of a machine measures.
const AGENT_TYPES = ["disk", "units", "timers", "backup", "security_updates", "reboot", "mac_security", "time_machine", "disk_health", "mirror", "containers", "ports", "memory", "load", "temperature", "firewall", "ssh", "fail2ban"];
const KINDS = ["service", "external", "machine", "network", "domain"];
const EVERY = [60, 300, 3600, 86400];
// Asking GitHub or an AI service more often than this is refused.
const EVERY_LEAST = { github: 300, usage: 300 };
const EVERY_DEFAULT = { http: 60, tcp: 60, line: 60, dns: 3600, tls: 86400, domain: 86400, push: 86400, site: 86400, usage_push: 86400, units: 300, load: 300, memory: 300, temperature: 300, ports: 300 };
// What the thing is when a new one is added together with its first check.
const KIND_DEFAULT = { domain: "domain", tcp: "machine", line: "network" };
const HOUR = 3600000;

const sorted = (list) => [...list].sort((a, b) => a.name.localeCompare(b.name));

// A text by a made-up key, or what to show when the catalogue has none (a newer kind of check).
function textOr(ctx, key, other) {
  const text = ctx.t(key);
  return text === key ? other : text;
}

const typeName = (ctx, type) => textOr(ctx, `monitoring.type.${type}`, type);
const fieldName = (ctx, name) => textOr(ctx, `monitoring.field.${name}`, name);

// -- what went wrong ---------------------------------------------------------------------------

function problemText(ctx, error) {
  const { code, field } = error.detail || {};
  // Changing needs a sign-in of the last minutes. The form stays as it is.
  if (error.signin || code === "sign_in_again") return ctx.t("monitoring.edit.sign_in_again");
  if (error.status === 403) return ctx.t("monitoring.edit.not_allowed");
  if (error.status === 429) return ctx.t("monitoring.edit.error.busy");
  if (code === "approval_required") return ctx.t("monitoring.edit.error.approval_required");
  if (code) {
    const key = `monitoring.edit.error.${code}`;
    const text = ctx.t(key, { field: field ? fieldName(ctx, field) : "" });
    if (text !== key) return text;
  }
  return ctx.t(error.status === 404 ? "monitoring.edit.error.gone" : "monitoring.edit.error.failed");
}

function tell(box, text, bad = false) {
  box.className = bad ? "ds-callout ds-callout--danger" : "ds-callout ds-callout--success";
  box.hidden = !text;
  box.textContent = text;
}

// Runs a change: one at a time, the button off meanwhile, and the reason when it failed.
async function change(ctx, button, box, work) {
  button.disabled = true;
  tell(box, "");
  ctx.main.querySelectorAll("[aria-invalid]").forEach((x) => x.removeAttribute("aria-invalid"));
  try {
    await work();
  } catch (error) {
    tell(box, problemText(ctx, error), true);
    const wrong = error.detail?.field && ctx.main.querySelector(["f_", ""].map((x) => `[name="${x}${CSS.escape(error.detail.field)}"]`).join(","));
    if (wrong) {
      wrong.setAttribute("aria-invalid", "true");
      wrong.closest("details")?.setAttribute("open", "");
      wrong.focus();
    }
  } finally {
    button.disabled = false;
  }
}

const send = (ctx, method, path, body) =>
  ctx.json(`${API}${path}`, { method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

// -- the checks tab ----------------------------------------------------------------------------

function importCallout(ctx, list) {
  if (!list.can_manage || list.source !== "file") return "";
  return `<div class="ds-callout ds-callout--info"><div class="ds-callout__body">
    <p>${esc(ctx.t("monitoring.import.found", { things: list.systems.length, checks: list.checks.length }))}</p>
    <p><button class="ds-btn" type="button" id="monitoring-import">${esc(ctx.t("monitoring.import.do"))}</button></p>
    <p id="monitoring-import-said" role="status" hidden></p></div></div>`;
}

function checkRow(ctx, check, state, manage, name) {
  const until = check.paused_until ? ctx.t("monitoring.paused_until", { at: formatDateTime(check.paused_until) }) : "";
  const more = [check.severity === 1 ? ctx.t("monitoring.urgent") : "", until].filter(Boolean).map((x) => ` · ${esc(x)}`).join("");
  const text = manage ? `<a href="${PAGE}/check/${esc(check.id)}">${esc(name)}</a>` : esc(name);
  return `<li>${stateIcon(ctx, state ? checkState(state) : "never", until)} <span>${text}${more}</span></li>`;
}

// The same list out of the status, for who may see the states but not the settings.
function listOf(report) {
  const list = { source: "database", can_manage: false, systems: [], checks: [], types: [] };
  const go = (node) => {
    list.systems.push(node);
    list.checks.push(...node.checks.map((c) => ({ ...c, system: node.id })));
    node.children.forEach(go);
  };
  (report.tree || []).forEach(go);
  return list;
}

// Everything that is watched, also a thing that has no check yet. `report` has the states.
export async function checksTab(ctx, report, canRegistry) {
  const t = ctx.t;
  const list = canRegistry ? await ctx.json(`${API}/checks`) : listOf(report);
  const manage = list.can_manage && list.source !== "file";
  const states = new Map();
  const go = (node) => {
    node.checks.forEach((c) => states.set(c.id, c));
    node.children.forEach(go);
  };
  (report.tree || []).forEach(go);
  const add = manage ? `<p><a class="ds-btn ds-btn--primary" href="${PAGE}/new">${esc(t(list.systems.length ? "monitoring.edit.add" : "monitoring.edit.add_first"))}</a></p>` : "";
  if (!list.systems.length) return `<p>${esc(t("monitoring.nothing"))}</p>${add}`;
  const own = new Map(list.systems.map((s) => [s.id, []]));
  list.checks.forEach((c) => own.get(c.system)?.push(c));
  const thing = (s) => {
    const checks = own.get(s.id);
    const names = checkNames(ctx, checks.map((c) => ({ ...c, target: states.get(c.id)?.target })));
    // Something that only holds other things (a network) is there to change, not to read.
    if (!checks.length && !manage) return "";
    const tools = manage
      ? `<span class="mvd-mon-thing__tools"><a href="${PAGE}/new?system=${esc(s.id)}" aria-label="${esc(t("monitoring.edit.add_check_to", { thing: s.name }))}">${esc(t("monitoring.edit.add_check"))}</a>
        <a href="${PAGE}/edit/${esc(s.id)}" aria-label="${esc(t("monitoring.edit.change_named", { thing: s.name }))}">${esc(t("monitoring.edit.change"))}</a></span>`
      : "";
    const title = checks.length ? `<a href="${PAGE}/thing/${esc(s.id)}"><strong>${esc(s.name)}</strong></a>` : `<strong>${esc(s.name)}</strong>`;
    const rows = checks.length
      ? `<ul class="mvd-mon-checks">${checks.map((c) => checkRow(ctx, c, states.get(c.id), manage, names.get(c.id))).join("")}</ul>`
      : `<p class="ds-muted">${esc(t("monitoring.edit.no_checks"))}</p>`;
    return `<li class="mvd-mon-thing"><div class="mvd-mon-thing__head">${title}${tools}</div>${rows}</li>`;
  };
  const sections = SECTIONS.map((key) => {
    const rows = sorted(list.systems.filter((s) => (SECTION[s.kind] || "services") === key)).map(thing).join("");
    return rows && `<section class="mvd-mon-section" aria-labelledby="mon-c-${key}"><h2 id="mon-c-${key}">${esc(t(`monitoring.section.${key}`))}</h2>
      <ul class="mvd-mon-list">${rows}</ul></section>`;
  }).join("");
  return `${importCallout(ctx, list)}${add}${sections}`;
}

export function bindChecksTab(ctx, redraw) {
  const button = ctx.main.querySelector("#monitoring-import");
  button?.addEventListener("click", () => {
    const said = ctx.main.querySelector("#monitoring-import-said");
    change(ctx, button, said, async () => {
      await send(ctx, "POST", "/registry/import");
      await redraw();
    });
  });
}

// -- forms ---------------------------------------------------------------------------------------

const labelled = (ctx, label, input, hint = "") =>
  `<label class="ds-field"><span class="ds-label">${esc(label)}</span>${input}${hint ? `<span class="ds-hint">${esc(hint)}</span>` : ""}</label>`;

const option = (value, text, selected) => `<option value="${esc(String(value))}"${selected ? " selected" : ""}>${esc(text)}</option>`;

function fieldInput(ctx, field, value) {
  const name = `f_${field.name}`;
  const label = fieldName(ctx, field.name);
  const hint = textOr(ctx, `monitoring.hint.${field.name}`, "");
  const now = value === undefined ? field.default : value;
  // What only the server may set is shown, never sent.
  if (field.server_only) {
    return value === undefined ? "" : `<p class="ds-field"><span class="ds-label">${esc(label)}</span><span>${esc(String(value))}</span><span class="ds-hint">${esc(ctx.t("monitoring.edit.server_only"))}</span></p>`;
  }
  if (field.kind === "flag") return `<label class="ds-check"><input type="checkbox" name="${esc(name)}"${now ? " checked" : ""}> <span>${esc(label)}</span></label>`;
  if (field.kind === "list") {
    const lines = Array.isArray(now) ? now.join("\n") : "";
    return labelled(ctx, label, `<textarea class="ds-input ds-textarea" name="${esc(name)}" rows="3" autocapitalize="none" spellcheck="false">${esc(lines)}</textarea>`, hint || ctx.t("monitoring.hint.list"));
  }
  if (field.kind === "hours") {
    const lines = Object.entries(now || {}).map(([key, hours]) => `${key} ${hours}`).join("\n");
    return labelled(ctx, label, `<textarea class="ds-input ds-textarea" name="${esc(name)}" rows="3" autocapitalize="none" spellcheck="false">${esc(lines)}</textarea>`, hint);
  }
  if (field.choices?.length) {
    return labelled(ctx, label, `<select class="ds-select" name="${esc(name)}">${field.choices.map((x) => option(x, textOr(ctx, `monitoring.choice.${x}`, x), x === now)).join("")}</select>`, hint);
  }
  const mode = field.kind === "int" ? ' inputmode="numeric"' : field.kind === "number" ? ' inputmode="decimal"' : "";
  return labelled(ctx, label, `<input class="ds-input" name="${esc(name)}"${mode} value="${esc(now === null || now === undefined ? "" : String(now))}"${field.required ? " required" : ""} autocomplete="off" autocapitalize="none" spellcheck="false">`, hint);
}

function fieldsHtml(ctx, fields, settings) {
  const first = fields.filter((f) => f.required);
  const rest = fields.filter((f) => !f.required);
  const html = (list) => list.map((f) => fieldInput(ctx, f, settings[f.name])).join("");
  return `${html(first)}${rest.length ? `<details class="mvd-mon-more"><summary>${esc(ctx.t("monitoring.edit.more"))}</summary>${html(rest)}</details>` : ""}`;
}

function howHtml(ctx, type, every, severity) {
  const t = ctx.t;
  const fits = EVERY.filter((n) => n >= (EVERY_LEAST[type] || 0));
  const choices = fits.includes(every) ? fits : [...fits, every].sort((a, b) => a - b);
  const push = PUSH.has(type);
  const levels = [1, 2, 3].map((n) => `<label class="ds-check mvd-mon-urgency"><input type="radio" name="severity" value="${n}"${n === severity ? " checked" : ""}>
    <span>${esc(t(`monitoring.edit.urgency.${n}`))}</span></label>`).join("");
  return `${labelled(ctx, t(push ? "monitoring.edit.every_push" : "monitoring.edit.every"), `<select class="ds-select" name="interval_seconds">${choices.map((n) => option(n, everyText(ctx, n), n === every)).join("")}</select>`)}
    <fieldset class="mvd-mon-fieldset"><legend class="ds-label">${esc(t("monitoring.edit.urgency"))}</legend>${levels}</fieldset>`;
}

const wrongInput = (field, code) => Object.assign(new Error(code), { detail: { code, field } });

// The settings as the form has them. An empty field is left out: the type's default counts.
function readFields(form, fields) {
  const settings = {};
  for (const field of fields) {
    const input = form.elements[`f_${field.name}`];
    if (!input) continue;
    if (field.kind === "flag") {
      settings[field.name] = input.checked;
      continue;
    }
    let text = input.value.trim();
    if (!text) {
      if (field.required) throw wrongInput(field.name, "required");
      continue;
    }
    if (field.kind === "hours") {
      // A name and a number of hours per line: "nightly-copy.timer 26".
      const rows = text.split("\n").map((x) => x.trim()).filter(Boolean).map((x) => /^(\S+)[\s:=]+(\d{1,4}(?:[.,]\d{1,2})?)$/.exec(x));
      if (rows.some((row) => !row)) throw wrongInput(field.name, "wrong_kind");
      settings[field.name] = Object.fromEntries(rows.map((row) => [row[1], Number(row[2].replace(",", "."))]));
    } else if (field.kind === "list") settings[field.name] = text.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean);
    else if (field.kind === "int" || field.kind === "number") {
      text = text.replace(",", ".");
      if (!(field.kind === "int" ? /^-?\d{1,9}$/ : /^-?\d{1,9}(\.\d{1,6})?$/).test(text)) throw wrongInput(field.name, "wrong_kind");
      settings[field.name] = Number(text);
    } else {
      // People type an address without https://, and paste a whole address as a name.
      if (field.name === "url" && !text.includes("://")) text = `https://${text}`;
      if (field.name === "host" || field.name === "name") text = text.replace(/^[a-z]+:\/\//i, "").replace(/\/.*$/, "");
      input.value = text;
      settings[field.name] = text;
    }
  }
  return settings;
}

const readHow = (form) => ({
  interval_seconds: Number(form.elements.interval_seconds.value),
  severity: Number(form.elements.severity.value),
});

// `test`: MVD measures this kind itself, so it can be tried at once.
const buttons = (ctx, test, save) => `<p class="mvd-form-actions">
    ${!test ? "" : `<button class="ds-btn" type="button" data-mon-test>${esc(ctx.t("monitoring.edit.test"))}</button>`}
    <button class="ds-btn ds-btn--primary" type="submit">${esc(save)}</button></p>
    <div data-mon-tested role="status"></div><p data-mon-said role="alert" hidden></p>`;

function bindTest(ctx, form, type, fields, id) {
  const button = form.querySelector("[data-mon-test]");
  button?.addEventListener("click", () => {
    const result = form.querySelector("[data-mon-tested]");
    result.textContent = ctx.t("monitoring.edit.testing");
    change(ctx, button, form.querySelector("[data-mon-said]"), async () => {
      try {
        const found = await send(ctx, "POST", "/checks/test", { type, settings: readFields(form, fields), ...(id ? { id } : {}) });
        result.innerHTML = `<p>${stateBadge(ctx, found.status)} ${placed(textOf(ctx, found.summary))}</p>`;
      } catch (error) {
        result.textContent = "";
        throw error;
      }
    });
  });
}

const page = (ctx, title, body, back = CHECKS) => {
  ctx.main.innerHTML = `<p><a href="${esc(back)}">${esc(ctx.t("monitoring.edit.back"))}</a></p><h1 class="mvd-mon-title" tabindex="-1">${esc(title)}</h1>${body}`;
};

// -- something new -------------------------------------------------------------------------------

function chooseType(ctx, list, params) {
  const system = list.systems.find((s) => s.id === params.get("system"));
  const row = (type) => {
    const query = new URLSearchParams(params);
    query.set("type", type);
    const about = textOr(ctx, `monitoring.edit.about.${type}`, "");
    return `<li><a class="mvd-mon-row" href="${PAGE}/new?${esc(query.toString())}"><span class="mvd-mon-row__body"><strong>${esc(textOr(ctx, `monitoring.edit.what.${type}`, typeName(ctx, type)))}</strong>
      ${about ? `<span class="ds-muted">${esc(about)}</span>` : ""}</span></a></li>`;
  };
  const rows = (agent, order) => {
    const known = list.types.filter((x) => Boolean(x.agent) === agent).map((x) => x.type);
    return `<ul class="mvd-mon-list">${[...order.filter((x) => known.includes(x)), ...known.filter((x) => !order.includes(x))].map(row).join("")}</ul>`;
  };
  const { t } = ctx;
  const machines = list.machines || [];
  const via = machines.includes(params.get("via")) ? params.get("via") : "";
  const outside = rows(false, TYPES);
  const inside = `${machines.length ? rows(true, AGENT_TYPES) : `<p>${esc(t("monitoring.edit.no_machine"))} <a href="#/machines">${esc(t("domain.machines"))}</a></p>`}
    <p class="ds-muted">${esc(t("monitoring.edit.snmp_on_server"))}</p>`;
  if (via) return page(ctx, t("monitoring.edit.what_for", { thing: via }), inside);
  return page(ctx, system ? t("monitoring.edit.what_for", { thing: system.name }) : t("monitoring.edit.what"), `${outside}
    <section class="mvd-mon-section" aria-labelledby="mon-inside"><h2 id="mon-inside">${esc(t("monitoring.edit.inside"))}</h2>${inside}</section>`);
}

const machineOptions = (ctx, list, selected, not = "") =>
  option("", ctx.t("monitoring.edit.nowhere"), !selected) +
  sorted(list.systems.filter((s) => s.id !== not && (s.kind === "machine" || s.kind === "network" || s.id === selected))).map((s) => option(s.id, s.name, s.id === selected)).join("");

const kindOptions = (ctx, selected) => KINDS.map((k) => option(k, ctx.t(`monitoring.kind.${k}`), k === selected)).join("");

function newCheck(ctx, list, params) {
  const t = ctx.t;
  const type = params.get("type");
  const { fields, agent } = list.types.find((x) => x.type === type);
  const machines = list.machines || [];
  const via = machines.includes(params.get("via")) ? params.get("via") : machines[0] || "";
  // The thing that a machine is in this list, if it is there already.
  const thingOf = (machine) => list.systems.find((s) => s.id === machine || (s.kind === "machine" && s.name.toLowerCase() === machine))?.id || "";
  // A link may fill in a field; it is only shown in the form, nothing happens until Save.
  const given = {};
  for (const f of fields) if (f.kind === "text" && !f.server_only && params.get(f.name)) given[f.name] = params.get(f.name).slice(0, 500);
  const chosen = list.systems.some((s) => s.id === params.get("system")) ? params.get("system") : agent ? thingOf(via) : "";
  page(ctx, textOr(ctx, `monitoring.edit.what.${type}`, type), `<form class="mvd-route-form" id="monitoring-form" novalidate>
    ${agent ? labelled(ctx, t("monitoring.field.via"), `<select class="ds-select" name="via">${machines.map((m) => option(m, m, m === via)).join("")}</select>`, t("monitoring.edit.agent_measures")) : ""}
    ${fieldsHtml(ctx, fields, given)}
    ${labelled(ctx, t("monitoring.edit.belongs"), `<select class="ds-select" name="system">${option("", t("monitoring.edit.new_thing"), !chosen)}${sorted(list.systems).map((s) => option(s.id, s.name, s.id === chosen)).join("")}</select>`, t("monitoring.edit.belongs_hint"))}
    <div id="monitoring-new-thing"${chosen ? " hidden" : ""}>
      ${labelled(ctx, t("monitoring.edit.name"), `<input class="ds-input" name="thing" maxlength="120" value="${agent ? esc(via) : ""}" autocomplete="off">`, t("monitoring.edit.name_hint"))}
      ${labelled(ctx, t("monitoring.edit.kind"), `<select class="ds-select" name="kind">${kindOptions(ctx, agent ? "machine" : KIND_DEFAULT[type] || "service")}</select>`)}
      ${labelled(ctx, t("monitoring.edit.runs_on"), `<select class="ds-select" name="parent">${machineOptions(ctx, list, "")}</select>`, t("monitoring.edit.runs_on_hint"))}</div>
    ${howHtml(ctx, type, EVERY_DEFAULT[type] || 3600, 2)}${buttons(ctx, !agent && !PUSH.has(type), t("monitoring.edit.save"))}</form>`, `${PAGE}/new${params.get("via") && agent ? `?via=${via}` : chosen && !agent ? `?system=${chosen}` : ""}`);
  const form = ctx.main.querySelector("#monitoring-form");
  const showThing = () => {
    ctx.main.querySelector("#monitoring-new-thing").hidden = form.elements.system.value !== "";
  };
  form.elements.system.addEventListener("change", showThing);
  // The name starts as the address or name that was typed; it stays what a person made of it.
  const main = fields.find((f) => f.required && f.kind === "text" && ["url", "host", "name", "repository"].includes(f.name));
  const typed = main && form.elements[`f_${main.name}`];
  let filled = "";
  typed?.addEventListener("change", () => {
    const name = form.elements.thing;
    if (name.value.trim() && name.value !== filled) return;
    const text = typed.value.trim();
    filled = (main.name === "repository" ? text : text.replace(/^[a-z]+:\/\//i, "").replace(/\/.*$/, "")).slice(0, 120);
    name.value = filled;
  });
  // Another machine: it belongs to that one now, unless it was put under something else.
  let before = via;
  form.elements.via?.addEventListener("change", () => {
    const now = form.elements.via.value;
    if (form.elements.system.value === thingOf(before)) form.elements.system.value = thingOf(now);
    if (form.elements.thing.value === before) form.elements.thing.value = now;
    before = now;
    showThing();
  });
  bindTest(ctx, form, type, fields);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    change(ctx, form.querySelector("[type=submit]"), form.querySelector("[data-mon-said]"), async () => {
      const settings = readFields(form, fields);
      let system = form.elements.system.value;
      if (!system) {
        const name = form.elements.thing.value.trim();
        if (!name) throw wrongInput("thing", "required");
        const made = await send(ctx, "POST", "/systems", { name, kind: form.elements.kind.value, parent: form.elements.parent.value || null });
        // Should the check be refused, then Save goes on with the thing that is there now.
        form.elements.system.insertAdjacentHTML("beforeend", option(made.id, made.name, true));
        form.elements.system.value = made.id;
        ctx.main.querySelector("#monitoring-new-thing").hidden = true;
        system = made.id;
      }
      const check = await send(ctx, "POST", "/checks", { system, type, settings, ...(agent ? { via: form.elements.via.value } : {}), ...readHow(form) });
      ctx.saved(t("monitoring.edit.saved"));
      // A thing that reports by itself still has to be told how.
      location.hash = PUSH.has(type) ? `${PAGE}/check/${check.id}` : CHECKS;
    });
  });
}

// -- a check -------------------------------------------------------------------------------------

// The pauses on offer, each ending at a moment of the reader's own clock.
function pauses(ctx) {
  const now = new Date();
  const morning = new Date(now);
  morning.setDate(morning.getDate() + 1);
  morning.setHours(8, 0, 0, 0);
  return [["hour", new Date(now.getTime() + HOUR)], ["morning", morning], ["week", new Date(now.getTime() + 7 * 24 * HOUR)], ["month", new Date(now.getTime() + 30 * 24 * HOUR)]]
    .map(([key, at]) => ({ key, at: at.toISOString(), text: ctx.t(`monitoring.pause.${key}`, { at: formatDateTime(at.toISOString()) }) }));
}

function pauseHtml(ctx, check) {
  const t = ctx.t;
  if (check.paused_until) {
    return `<p>${esc(t("monitoring.paused_until", { at: formatDateTime(check.paused_until) }))}. ${esc(t("monitoring.pause.means"))}</p>
      <p><button class="ds-btn" type="button" id="monitoring-resume">${esc(t("monitoring.pause.resume"))}</button></p>`;
  }
  return `<p class="ds-muted">${esc(t("monitoring.pause.means"))}</p>
    ${labelled(ctx, t("monitoring.pause.until"), `<select class="ds-select" id="monitoring-pause-until">${pauses(ctx).map((p) => option(p.key, p.text, false)).join("")}</select>`)}
    <p><button class="ds-btn" type="button" id="monitoring-pause">${esc(t("monitoring.pause.do"))}</button></p>`;
}

// How something reports by itself: the command, for a token that may only report this check.
function reportHtml(ctx, check) {
  const every = Math.min(2 * check.interval_seconds, 2 * 86400);
  const body = `{"schema_version":2,"resource_id":"${check.system}","source":"${check.type === "push" ? "backup" : "script"}","observed_at":"'$(date -u +%Y-%m-%dT%H:%M:%SZ)'","fresh_for_seconds":${every},"status":"healthy","summary":{"en":"Done","nl":"Klaar"}${check.type === "usage_push" ? ',"metrics":{"used":40,"limit":100}' : ""}}`;
  const command = `curl -fsS -X POST ${location.origin}${API}/checks/${check.id}/observations \\\n  -H "Authorization: Bearer $(cat /path/to/token)" \\\n  -H "Content-Type: application/json" \\\n  -d '${body}'`;
  return `<section class="mvd-mon-section"><h2>${esc(ctx.t("monitoring.report.title"))}</h2><p>${esc(ctx.t("monitoring.report.text"))}</p>
    <pre class="ds-pre">${esc(command)}</pre><p class="ds-muted">${esc(ctx.t("monitoring.report.token", { scope: `check:${check.id}` }))} <a href="#/roles">${esc(ctx.t("monitoring.report.roles"))}</a></p></section>`;
}

const removeHtml = (ctx, title, text) => `<details class="mvd-mon-more"><summary>${esc(title)}</summary><p>${esc(text)}</p>
    <p><button class="ds-btn" type="button" id="monitoring-remove">${esc(title)}</button></p><p id="monitoring-remove-said" role="alert" hidden></p></details>`;

function editCheck(ctx, list, check) {
  const t = ctx.t;
  const thing = list.systems.find((s) => s.id === check.system);
  const known = list.types.find((x) => x.type === check.type);
  const fields = known?.fields || [];
  // A kind that is set up on the server keeps its settings; how often and how urgent can change.
  const fixed = known ? "" : `<p class="ds-callout ds-callout--info">${esc(t("monitoring.edit.server_type"))}</p>`;
  const named = checkNames(ctx, list.checks.filter((c) => c.system === check.system), false).get(check.id);
  page(ctx, `${named} · ${thing?.name || check.system}`, `${PUSH.has(check.type) ? reportHtml(ctx, check) : ""}${fixed}
    ${check.via ? `<p class="ds-muted">${esc(t("monitoring.edit.measured_by", { machine: check.via }))}</p>` : ""}
    <form class="mvd-route-form" id="monitoring-form" novalidate>${fieldsHtml(ctx, fields, check.settings)}
      ${howHtml(ctx, check.type, check.interval_seconds, check.severity)}${buttons(ctx, known && !known.agent && !PUSH.has(check.type), t("monitoring.edit.save"))}</form>
    <section class="mvd-mon-section"><h2>${esc(t("monitoring.pause.title"))}</h2><div id="monitoring-pausing"></div><p id="monitoring-pause-said" role="status" hidden></p></section>
    ${removeHtml(ctx, t("monitoring.edit.remove_check"), t("monitoring.edit.remove_check_text"))}`);
  const find = (id) => ctx.main.querySelector(id);
  const form = find("#monitoring-form");
  bindTest(ctx, form, check.type, fields, check.id);
  const before = readHow(form);
  try {
    if (known) before.settings = readFields(form, fields);
  } catch {
    /* what is stored does not fit the form: then every setting is sent */
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    change(ctx, form.querySelector("[type=submit]"), form.querySelector("[data-mon-said]"), async () => {
      // Only what was changed here, so a change made elsewhere meanwhile stays.
      const now = { ...readHow(form), ...(known ? { settings: readFields(form, fields) } : {}) };
      const changed = Object.entries(now).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(before[key]));
      if (changed.length) await send(ctx, "PUT", `/checks/${check.id}`, Object.fromEntries(changed));
      ctx.saved(t("monitoring.edit.saved"));
      location.hash = CHECKS;
    });
  });
  // Pausing draws only its own part again: what is typed in the form stays.
  const drawPause = (now) => {
    find("#monitoring-pausing").innerHTML = pauseHtml(ctx, now);
    const pause = (button, until, said) => change(ctx, button, find("#monitoring-pause-said"), async () => {
      drawPause(await send(ctx, "PUT", `/checks/${check.id}/pause`, { until }));
      tell(find("#monitoring-pause-said"), said);
      find("#monitoring-pausing button").focus({ preventScroll: true });
    });
    find("#monitoring-pause")?.addEventListener("click", (e) => {
      // Counted from the click, not from when the page was opened.
      const { at } = pauses(ctx).find((p) => p.key === find("#monitoring-pause-until").value);
      pause(e.currentTarget, at, t("monitoring.pause.done", { at: formatDateTime(at) }));
    });
    find("#monitoring-resume")?.addEventListener("click", (e) => pause(e.currentTarget, null, t("monitoring.pause.resumed")));
  };
  drawPause(check);
  find("#monitoring-remove").addEventListener("click", (e) => change(ctx, e.currentTarget, find("#monitoring-remove-said"), async () => {
    await send(ctx, "DELETE", `/checks/${check.id}`);
    ctx.saved(t("monitoring.edit.removed"));
    location.hash = CHECKS;
  }));
}

// -- a thing -------------------------------------------------------------------------------------

function editThing(ctx, list, thing) {
  const t = ctx.t;
  page(ctx, thing.name, `<form class="mvd-route-form" id="monitoring-form" novalidate>
    ${labelled(ctx, t("monitoring.edit.name"), `<input class="ds-input" name="thing" maxlength="120" required value="${esc(thing.name)}" autocomplete="off">`)}
    ${labelled(ctx, t("monitoring.edit.kind"), `<select class="ds-select" name="kind">${kindOptions(ctx, thing.kind)}</select>`)}
    ${labelled(ctx, t("monitoring.edit.runs_on"), `<select class="ds-select" name="parent">${machineOptions(ctx, list, thing.parent || "", thing.id)}</select>`, t("monitoring.edit.runs_on_hint"))}
    <p class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("monitoring.edit.save"))}</button></p><p data-mon-said role="alert" hidden></p></form>
    ${removeHtml(ctx, t("monitoring.edit.remove_thing"), t("monitoring.edit.remove_thing_text"))}`);
  const form = ctx.main.querySelector("#monitoring-form");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    change(ctx, form.querySelector("[type=submit]"), form.querySelector("[data-mon-said]"), async () => {
      const name = form.elements.thing.value.trim();
      if (!name) throw wrongInput("thing", "required");
      await send(ctx, "PUT", `/systems/${thing.id}`, { name, kind: form.elements.kind.value, parent: form.elements.parent.value || null });
      ctx.saved(t("monitoring.edit.saved"));
      location.hash = CHECKS;
    });
  });
  ctx.main.querySelector("#monitoring-remove").addEventListener("click", (e) => change(ctx, e.currentTarget, ctx.main.querySelector("#monitoring-remove-said"), async () => {
    await send(ctx, "DELETE", `/systems/${thing.id}`);
    ctx.saved(t("monitoring.edit.removed"));
    location.hash = CHECKS;
  }));
}

// route: { view: "new" | "check" | "edit", id, params }. These pages are never redrawn by the
// timer of the Monitoring page: what a person is typing stays.
export async function editView(ctx, route, shown) {
  const list = await ctx.json(`${API}/checks`);
  if (location.hash !== shown) return;
  if (!list.can_manage || list.source === "file") {
    page(ctx, ctx.t("domain.monitoring"), `<p class="ds-callout ds-callout--warning" role="alert">${esc(ctx.t(list.can_manage ? "monitoring.edit.error.import_first" : "monitoring.edit.not_allowed"))}</p>`);
    return;
  }
  // Say so before someone fills in a form, not after.
  if (list.sign_in_again) {
    page(ctx, ctx.t("domain.monitoring"), `<p class="ds-callout ds-callout--warning" role="alert">${esc(ctx.t("monitoring.edit.sign_in_again"))}</p>
      <button class="ds-btn ds-btn--primary" type="button" data-confirm-you>${esc(ctx.t("confirm_you.title"))}</button>`);
    ctx.main.querySelector("[data-confirm-you]").addEventListener("click", () =>
      ctx.confirmYou().then((yes) => (yes ? editView(ctx, route, shown) : null)).catch(() => location.reload()));
    return;
  }
  const check = list.checks.find((c) => c.id === route.id);
  const thing = list.systems.find((s) => s.id === route.id);
  if (route.view === "new") {
    if (list.types.some((x) => x.type === route.params.get("type"))) newCheck(ctx, list, route.params);
    else chooseType(ctx, list, route.params);
  } else if (route.view === "check" && check) editCheck(ctx, list, check);
  else if (route.view === "edit" && thing) editThing(ctx, list, thing);
  else page(ctx, ctx.t("domain.monitoring"), `<p class="ds-callout ds-callout--warning" role="alert">${esc(ctx.t("monitoring.unknown_thing"))}</p>`);
  window.scrollTo(0, 0);
  ctx.main.querySelector("h1").focus({ preventScroll: true });
}
