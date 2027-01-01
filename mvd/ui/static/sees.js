// What a connection sees of MVD itself (ADR 0027 decision 34): everything its rights give, or only
// the parts and tools that a person picks. The same while connecting and on the page of an agent.
// Plain ES module, no build step.
import { onEach, optional, send } from "/static/access.js";
import { esc } from "/static/ds/js/nav.js";

const API = "/api/core";
const USE = "core.service.use";

export const loadPlaces = (ctx) => optional(ctx.json(`${API}/choices`), null);

// `chosen`: a Set of places, or null for everything.
export function seesField(t, all, chosen = null) {
  const on = (place) => (chosen?.has(place) ? " checked" : "");
  const box = (place, text, more = "") => `<label class="ds-check"><input type="checkbox" name="place" value="${esc(place)}"${on(place)}${more}> <span>${text}</span></label>`;
  const tool = (one) => `<div data-tool data-actions="${esc(one.everyone ? "*" : one.actions.join(" "))}">${box(one.place, `${esc(one.label ? t(one.label) : one.name)} <span class="ds-muted">${esc(one.name)}</span>`)}</div>`;
  const part = (one) => `<details class="mvd-rights" data-part><summary>${esc(t(one.label))} <span class="ds-muted" data-count></span></summary>
    ${box(one.place, esc(t("sees.whole")), " data-whole")}${one.tools.map(tool).join("")}</details>`;
  const proofs = [
    ...all.services.map((s) => box(s.place, esc(t("sees.service", { name: s.name })))),
    ...all.roles.map((r) => box(r.place, esc(t("sees.role", { name: r.name })))),
  ];
  return `<div data-sees><fieldset class="ds-field mvd-choice"><legend class="ds-label">${esc(t("sees.title"))}</legend>
    <label class="ds-check"><input type="radio" name="sees" value="all"${chosen ? "" : " checked"}> ${esc(t("sees.all"))}</label>
    <label class="ds-check"><input type="radio" name="sees" value="only"${chosen ? " checked" : ""}> ${esc(t("sees.only"))}</label></fieldset>
    <div data-sees-only${chosen ? "" : " hidden"}><p class="ds-hint">${esc(t("sees.hint"))}</p><p class="ds-hint" data-sees-none hidden>${esc(t("sees.none"))}</p>
    ${all.parts.map(part).join("")}
    ${proofs.length ? `<details class="mvd-rights" data-tool data-actions="${USE}"><summary>${esc(t("sees.proofs"))}</summary><p class="ds-hint">${esc(t("sees.proofs_hint"))}</p>${proofs.join("")}</details>` : ""}</div></div>`;
}

// Shows what belongs to `may`, the actions it gets (null: not known, so everything). What was
// chosen stays in sight, also when no right gives it now.
export function bindSees(form, may) {
  const root = form.querySelector("[data-sees]");
  if (!root) return () => {};
  const draw = () => {
    const actions = may();
    const given = actions && new Set(actions);
    root.querySelector("[data-sees-only]").hidden = form.elements.sees.value !== "only";
    for (const one of root.querySelectorAll("[data-tool]")) {
      const wants = one.dataset.actions.split(" ");
      one.hidden = Boolean(given) && !wants.some((a) => a === "*" || given.has(a)) && !one.querySelector("input:checked");
    }
    for (const part of root.querySelectorAll("[data-part]")) {
      const whole = part.querySelector("[data-whole]");
      const tools = [...part.querySelectorAll("[data-tool]")];
      const seen = tools.filter((one) => !one.hidden);
      part.hidden = !seen.length && !whole.checked;
      for (const one of tools) one.querySelector("input").disabled = whole.checked;
      const picked = whole.checked ? seen.length : seen.filter((one) => one.querySelector("input").checked).length;
      part.querySelector("[data-count]").textContent = `${picked}/${seen.length}`;
    }
    root.querySelector("[data-sees-none]").hidden = !given || given.size > 0;
  };
  form.addEventListener("change", draw);
  draw();
  return draw;
}

// The actions that the roles, packages and single rights picked in a connect form give.
export function picked(form, all, packages) {
  const data = new FormData(form);
  const roles = new Map(all.roles.map((r) => [r.place, r.actions]));
  const names = [...form.querySelectorAll("input[name=role]:checked")].map((el) => `role:${el.dataset.name}`);
  const offers = new Map(packages.map((p) => [p.name, p.actions.map((a) => a.name)]));
  return [
    ...names.flatMap((name) => roles.get(name) || []),
    ...data.getAll("package").flatMap((name) => offers.get(name) || []),
    ...data.getAll("action"),
  ];
}

// As the server takes it: nothing to say, null for everything, or the places.
export const placesOf = (data) => (data.has("sees") ? { places: data.get("sees") === "only" ? data.getAll("place") : null } : {});

// -- the page of an agent ---------------------------------------------------------------------

export async function loadSees(ctx, may, principal) {
  if (!may("core.role.read")) return null;
  const [all, found] = await Promise.all([loadPlaces(ctx), optional(ctx.json(`${API}/principals/${encodeURIComponent(principal)}/choices`), null)]);
  return all && found && { all, ...found };
}

// For one connection: `path` is its address in the API, `can` whether this person may change it.
export function seesPart(ctx, sees, { id, path, name, can, key }) {
  if (!sees) return "";
  const { t } = ctx;
  const places = sees.chosen[id];
  const count = places ? t("sees.some") : t("sees.everything");
  if (!can) return places ? `<span class="ds-muted">${esc(t("sees.now", { what: count }))}</span>` : "";
  return `<details class="mvd-mon-more"><summary aria-label="${esc(t("sees.now_named", { name, what: count }))}">${esc(t("sees.now", { what: count }))}</summary><form class="mvd-route-form" data-sees-form="${esc(path)}">
    ${seesField(t, sees.all, places ? new Set(places) : null)}
    ${key ? `<p class="ds-hint">${esc(t("sees.key_hint"))}</p>` : ""}<p class="ds-hint">${esc(t("sees.refresh"))}</p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("access.save"))}</button></div></form></details>`;
}

export function bindSeesParts(ctx, change, sees) {
  if (!sees) return;
  for (const form of ctx.main.querySelectorAll("form[data-sees-form]")) bindSees(form, () => sees.actions);
  onEach(ctx.main)("form[data-sees-form]", "submit", (el, data) =>
    change(() => send(ctx, `${API}/${el.dataset.seesForm}/choice`, "PUT", placesOf(data)), "access.saved"));
}
