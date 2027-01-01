// What connecting asks, the same for an app that signs in, a key and a secret address (ADR 0028
// decision 7): the name, the roles and the single rights. Plain ES module, no build step.
import { roleShown } from "/static/actor.js";
import { esc } from "/static/ds/js/nav.js";

// The same rule as mvd.core.identity.NAME.
export const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
// Somebody can have several roles (plan step 0c): the first and at most this many more.
export const MAX_ALSO = 4;
// The most single rights at once (mvd.core.connecting.MAX_SINGLE).
export const MAX_RIGHTS = 30;

export const nameField = (t, value = "") => `<label class="ds-field"><span class="ds-label">${esc(t("connect.name"))}</span>
  <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(value)}">
  <span class="ds-hint">${esc(t("connect.name_hint"))}</span></label>`;

// Nothing is chosen beforehand, unless the page was opened for one role.
export const rolesField = (t, roles, wanted = "") => `<fieldset class="ds-field"><legend class="ds-label">${esc(t("connect.roles"))}</legend>
  ${roles.map((r) => `<label class="ds-check"><input type="checkbox" name="role" value="${esc(r.id)}" data-name="${esc(r.name)}"${r.risky ? " data-risky" : ""}${r.id === wanted ? " checked" : ""}> ${esc(roleShown(r.name))}</label>`).join("") || `<p>${esc(t("connect.no_roles"))}</p>`}
  <span class="ds-hint">${esc(t("connect.roles_hint", { max: String(MAX_ALSO + 1) }))}</span></fieldset>`;

// A package of rights: one part of MVD up to one level (mvd.core.packages).
export const PACKAGE = "package:";
const known = (t, key) => (t(key) === key ? "" : t(key));
const levelText = (t, part, level) => known(t, `rights.level.${part}.${level}`) || t(`rights.level.${level}`);
export const packageText = (t, part, level) => `${t(`rights.part.${part}`)}: ${levelText(t, part, level)}`;

// Per part of MVD how far it goes: nothing, looking, working or managing.
function packagesField(t, packages) {
  const parts = new Map();
  for (const p of packages) {
    if (!parts.has(p.part)) parts.set(p.part, []);
    parts.get(p.part).push(p);
  }
  const option = (p) => `<option value="${esc(p.name)}"${p.held ? "" : " disabled"}>${esc(levelText(t, p.part, p.level))}${p.held ? "" : ` ${esc(t("connect.not_held"))}`}</option>`;
  return `<p class="ds-hint">${esc(t("connect.packages_hint"))}</p>${[...parts].map(([part, list]) => `<label class="ds-field"><span class="ds-label">${esc(t(`rights.part.${part}`))}</span>
    <select class="ds-select" name="package"><option value="">${esc(t("connect.package.none"))}</option>${list.map(option).join("")}</select></label>`).join("")}`;
}

// The packages, and every action, per part of MVD; one the person does not hold is greyed with the reason, because
// nobody gives what they do not have.
export function rightsField(t, actions, packages) {
  const groups = new Map();
  for (const a of actions) {
    if (!groups.has(a.domain)) groups.set(a.domain, []);
    groups.get(a.domain).push(a);
  }
  const one = (a) => `<label class="ds-check"><input type="checkbox" name="action" value="${esc(a.name)}"${a.held ? "" : " disabled data-not-held"}${a.risk === "risky" ? " data-risky" : ""}>
    <span>${esc(t(a.label))}${a.risk === "risky" ? ` <span class="ds-muted">(${esc(t("connect.risky"))})</span>` : ""}${a.held ? "" : ` <span class="ds-muted">${esc(t("connect.not_held"))}</span>`}</span></label>`;
  return `<details class="mvd-mon-more" data-rights><summary>${esc(t("connect.rights"))}</summary>
    <p class="ds-hint">${esc(t("connect.rights_hint", { max: String(MAX_RIGHTS) }))}</p>
    ${packagesField(t, packages)}
    <p class="ds-hint">${esc(t("connect.by_name_hint"))}</p>
    ${[...groups].map(([domain, list]) => `<details class="mvd-rights"><summary>${esc(t(domain === "ui" ? "domain.reception" : `domain.${domain}`))}</summary>${list.map(one).join("")}</details>`).join("")}
    <label class="ds-field"><span class="ds-label">${esc(t("connect.mode"))}</span>
    <select class="ds-select" name="mode">${["free", "report", "approve"].map((m) => `<option value="${m}">${esc(t(`connect.mode.${m}`))}</option>`).join("")}</select>
    <span class="ds-hint">${esc(t("connect.mode_hint"))}</span></label></details>`;
}

// A secret address never goes with a risky right.
export function withoutRisky(form, off) {
  for (const box of form.querySelectorAll("input[data-risky]:not([data-not-held])")) {
    box.disabled = off;
    if (off) box.checked = false;
  }
}

// What was chosen as the server takes it, or what is wrong with it.
export function chosen(t, data) {
  const [role, ...also] = data.getAll("role");
  const picked = [
    ...data.getAll("package").filter(Boolean).map((name) => ({ role: name })),
    ...data.getAll("action").map((pattern) => ({ pattern })),
  ];
  if (!role && !picked.length) return { wrong: t("connect.none") };
  if (also.length > MAX_ALSO) return { wrong: t("connect.roles_too_many", { max: String(MAX_ALSO + 1) }) };
  if (picked.length > MAX_RIGHTS) return { wrong: t("connect.rights_too_many", { max: String(MAX_RIGHTS) }) };
  const mode = data.get("mode");
  return { gets: { ...(role ? { role } : {}), also, grants: picked.map((one) => ({ ...one, mode })) } };
}
