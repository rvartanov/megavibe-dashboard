// Modules (ADR 0027): a service that an AI uses through MVD. On the Services page a person looks at
// what a module says about itself and says yes to it; on the page of an agent they choose which
// connection sees it. Plain ES module, no build step.
import { addPanel, bindAddPanels } from "/static/add_panel.js";
import { confirmPart, errorText, onEach, optional, quietIcon, send } from "/static/access.js";
import { esc } from "/static/ds/js/nav.js";
import { formatDay } from "/static/ds/js/i18n.js";

const API = "/api/modules";
const RISKS = ["read", "write", "risky"];
const at = (name) => `${API}/${encodeURIComponent(name)}`;
const risk = (ctx, one) => ctx.t(`modules.risk.${one}`);
const reads = (module) => module.actions.filter((a) => a.risk === "read");
const same = (a, b) => JSON.stringify([a?.said, a?.label, a?.text, a?.input]) === JSON.stringify([b?.said, b?.label, b?.text, b?.input]);

const actionList = (ctx, module) => `<ul class="mvd-role__list">${module.actions.map((a) => `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(a.name)}</strong>
  <span class="ds-muted">${esc(risk(ctx, a.risk))} · ${esc(a.text)}</span></span></li>`).join("")}</ul>`;

function row(ctx, m, may) {
  const { t } = ctx;
  const state = t(m.on ? "modules.on" : "modules.off");
  const buttons = !may ? "" : `<div class="mvd-form-actions">
    <button class="ds-btn" type="button" data-module-look="${esc(m.address)}">${esc(t("modules.look_again"))}</button>
    <button class="ds-btn" type="button" data-module-turn="${m.disabled ? "enable" : "disable"}" data-name="${esc(m.name)}">${esc(t(m.disabled ? "modules.enable" : "modules.disable"))}</button>
    ${confirmPart(ctx, { label: t("modules.remove"), named: t("modules.remove_named", { name: m.name }), text: t("modules.remove_text"), attr: `data-module-remove="${esc(m.name)}"` })}</div>`;
  return `<li class="ds-card mvd-route" data-module="${esc(m.name)}">${quietIcon(ctx, m.on ? "circle-check" : "clock", state)}
    <div class="mvd-route__body"><strong>${esc(m.name)}</strong>
    <span class="ds-muted">${esc([state, t("modules.version", { version: m.version }), t("modules.reads", { count: reads(m).length })].join(" · "))}</span>
    <details class="mvd-services__details"><summary aria-label="${esc(t("services.details_named", { name: m.name }))}">${esc(t("services.details"))}</summary>
    <p class="ds-muted">${esc(t("modules.approved", { date: formatDay(m.approved_at), name: m.approved_by }))} · ${esc(m.address)}</p>
    ${actionList(ctx, m)}${buttons}</details></div></li>`;
}

// What the module says now, next to what somebody said yes to before.
function seenPart(ctx, seen) {
  const { t } = ctx;
  const before = new Map((seen.before?.actions || []).map((a) => [a.name, a]));
  const mark = (a) => !seen.known || seen.before?.name !== seen.name ? ""
    : !before.has(a.name) ? t("modules.new") : same(a, before.get(a.name)) ? "" : t("modules.changed");
  const gone = [...before.keys()].filter((name) => !seen.actions.some((a) => a.name === name));
  const pick = (a) => {
    const least = RISKS.indexOf(a.said);
    const now = RISKS.includes(seen.raised[a.name]) && RISKS.indexOf(seen.raised[a.name]) > least ? seen.raised[a.name] : a.said;
    return `<label class="ds-field"><span class="ds-label">${esc(t("modules.risk", { name: a.name }))}</span><select class="ds-select" name="risk" data-action="${esc(a.name)}" data-said="${esc(a.said)}"${least === RISKS.length - 1 ? " disabled" : ""}>
      ${RISKS.slice(least).map((r) => `<option value="${r}"${r === now ? " selected" : ""}>${esc(risk(ctx, r))}</option>`).join("")}</select></label>`;
  };
  const notes = [
    ...Object.keys(seen.asks).map((one) => t("modules.asks", { name: one })),
    ...(seen.unknown.length ? [t("modules.unknown", { names: seen.unknown.join(", ") })] : []),
    ...(gone.length ? [t("modules.gone", { names: gone.join(", ") })] : []),
    ...(seen.known && seen.before.address !== undefined && seen.before.address !== seen.address ? [t("modules.moved")] : []),
  ];
  const yes = !seen.known || seen.changed;
  return `<form class="mvd-route-form ds-card" data-module-yes tabindex="-1"><h3>${esc(seen.name)}</h3>
    <p class="ds-muted">${esc(t("modules.version", { version: seen.version }))} · ${esc(seen.address)}</p>
    <p>${esc(t(!seen.known ? "modules.first" : seen.changed ? "modules.differs" : "modules.same"))}</p>
    <p class="ds-hint">${esc(t("modules.own_words"))}</p>
    <ul class="mvd-role__list">${seen.actions.map((a) => `<li><p><strong>${esc(a.name)}</strong> ${esc(mark(a))}<br>${esc(a.text)}</p>
      <details><summary>${esc(t("modules.input", { name: a.name }))}</summary><pre class="mvd-modules__input">${esc(JSON.stringify(a.input, null, 2))}</pre></details>${pick(a)}</li>`).join("")}</ul>
    ${notes.map((n) => `<p class="ds-hint">${esc(n)}</p>`).join("")}
    <label class="ds-field"><span class="ds-label">${esc(t("modules.role"))}</span><input class="ds-input" name="role" maxlength="100" value="${esc(seen.role || "")}" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("modules.role_hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t(yes ? "modules.approve" : "modules.save"))}</button>
    <button class="ds-btn" type="button" data-module-close>${esc(t("modules.close"))}</button></div></form>`;
}

// The part of the Services page about modules, in `box`. Nothing for who may not add one while
// there are none.
export async function showModules(ctx, box, me, said = "", seen = null) {
  const { t } = ctx;
  const may = me.actions.includes("modules.module.manage");
  const list = me.actions.includes("core.service.read") ? await optional(ctx.json(API), []) : [];
  if (!box.isConnected || (!may && !list.length)) return;
  const add = !may ? "" : addPanel({ id: "modules-add", label: t("modules.add"), body: `<form class="mvd-route-form ds-card" data-module-find>
    <label class="ds-field"><span class="ds-label">${esc(t("modules.address"))}</span><input class="ds-input" name="address" type="url" required maxlength="300" placeholder="https://" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(t("modules.address_hint"))}</span></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("modules.look"))}</button></div></form>` });
  box.innerHTML = `<h2>${esc(t("modules.title"))}</h2><p>${esc(t("modules.intro"))}</p><p role="status" class="mvd-settings__said" data-module-said>${esc(said)}</p>
    ${add}${seen ? seenPart(ctx, seen) : ""}${list.length ? `<ul class="mvd-routes">${list.map((m) => row(ctx, m, may)).join("")}</ul>` : ""}`;
  bindAddPanels(box);
  const on = onEach(box);
  let busy = false;
  const run = async (call, done) => {
    if (busy) return;
    busy = true;
    try {
      const answer = await call();
      await showModules(ctx, box, me, done ? t(done) : "", done ? null : answer);
      box.querySelector(done ? "[data-module-said]" : "[data-module-yes]")?.scrollIntoView({ block: "nearest" });
      if (!done) box.querySelector("[data-module-yes]")?.focus({ preventScroll: true });
    } catch (error) {
      if (error.signin) return ctx.signin();
      const line = box.querySelector("[data-module-said]");
      if (!line) return;
      line.textContent = error?.detail?.code === "module_changed" ? t("modules.changed_meanwhile") : errorText(ctx, error);
      line.scrollIntoView({ block: "nearest" });
    } finally {
      busy = false;
    }
  };
  const look = async (address) => {
    const found = await send(ctx, `${API}/look`, "POST", { address });
    const now = list.find((m) => m.name === found.name);
    if (found.before && now) Object.assign(found, { role: now.role, before: { ...found.before, address: now.address } });
    return found;
  };
  on("form[data-module-find]", "submit", (el, data) => run(() => look(data.get("address").trim())));
  on("[data-module-look]", "click", (el) => run(() => look(el.dataset.moduleLook)));
  on("[data-module-close]", "click", () => run(async () => null));
  on("form[data-module-yes]", "submit", (el, data) => {
    const raised = {};
    for (const one of el.querySelectorAll("select[name=risk]")) raised[one.dataset.action] = one.value;
    const role = data.get("role").trim();
    run(() => send(ctx, API, "POST", { address: seen.address, sha256: seen.sha256, raised, ...(role ? { role } : {}) }), "modules.approved_now");
  });
  on("[data-module-turn]", "click", (el) => run(() => send(ctx, `${at(el.dataset.name)}/${el.dataset.moduleTurn}`, "POST"), el.dataset.moduleTurn === "enable" ? "modules.on_now" : "modules.off_now"));
  on("[data-module-remove]", "click", (el) => run(() => send(ctx, at(el.dataset.moduleRemove), "DELETE"), "modules.removed"));
}

// -- the page of an agent: what each connection sees -----------------------------------------

export async function loadChoices(ctx, may, principal) {
  if (!may("modules.module.manage") || !may("core.service.read")) return null;
  const [list, chosen] = await Promise.all([
    optional(ctx.json(API), []),
    optional(ctx.json(`${API}/choices/${encodeURIComponent(principal)}`), {}),
  ]);
  return list.length ? { list, chosen } : null;
}

// While connecting: what the new connection sees. Empty for who does not manage modules.
export const loadModules = async (ctx, may) => (may("modules.module.manage") && may("core.service.read") ? optional(ctx.json(API), []) : []);

const placeBox = (place, text, on) => `<label class="ds-check"><input type="checkbox" name="module" value="${esc(place)}"${on ? " checked" : ""}> <span>${esc(text)}</span></label>`;
const placeBoxes = (t, list, chosen) => list.map((m) => `<fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(m.name)}</legend>${placeBox(`module:${m.name}`, t("modules.choose_all"), chosen.has(`module:${m.name}`))}
      ${reads(m).map((a) => placeBox(`module:${m.name}/${a.name}`, a.name, chosen.has(`module:${m.name}/${a.name}`))).join("")}</fieldset>`).join("");

export const modulesField = (t, list) => (list.length ? `<details class="mvd-mon-more" data-modules-field><summary>${esc(t("modules.connect"))}</summary>
  <p class="ds-hint">${esc(t("modules.choose_hint"))}</p>${placeBoxes(t, list, new Set())}</details>` : "");

// For one connection: `id` is its key or the sign-in of an app, `name` what the page calls it.
export function choicePart(ctx, choices, id, name) {
  if (!choices) return "";
  const { t } = ctx;
  const chosen = new Set(choices.chosen[id] || []);
  return `<details class="mvd-mon-more"><summary aria-label="${esc(t("modules.choose_named", { name, count: chosen.size }))}">${esc(t("modules.choose", { count: chosen.size }))}</summary><form class="mvd-route-form" data-module-choice="${esc(id)}">
    <p class="ds-hint">${esc(t("modules.choose_hint"))}</p>
    ${placeBoxes(t, choices.list, chosen)}
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("modules.save"))}</button></div></form></details>`;
}

export const bindChoices = (ctx, change, principal) => onEach(ctx.main)("form[data-module-choice]", "submit", (el, data) =>
  change(() => send(ctx, `${API}/choices/${encodeURIComponent(principal)}/${encodeURIComponent(el.dataset.moduleChoice)}`, "PUT", { places: data.getAll("module") }), "access.saved"));
