// What connecting asks, the same for an app that signs in, a key and a secret address (ADR 0028
// decision 7): the name and the roles. Plain ES module, no build step.
import { roleShown } from "/static/actor.js";
import { esc } from "/static/ds/js/nav.js";

// The same rule as mvd.core.identity.NAME.
export const NAME_PATTERN = "[a-z0-9][a-z0-9._\\-]{0,47}";
// Somebody can have several roles (plan step 0c): the first and at most this many more.
export const MAX_ALSO = 4;

export const nameField = (t, value = "") => `<label class="ds-field"><span class="ds-label">${esc(t("connect.name"))}</span>
  <input class="ds-input" name="name" required maxlength="48" pattern="${NAME_PATTERN}" autocomplete="off" autocapitalize="none" spellcheck="false" value="${esc(value)}">
  <span class="ds-hint">${esc(t("connect.name_hint"))}</span></label>`;

// Nothing is chosen beforehand, unless the page was opened for one role.
export const rolesField = (t, roles, wanted = "") => `<fieldset class="ds-field"><legend class="ds-label">${esc(t("connect.roles"))}</legend>
  ${roles.map((r) => `<label class="ds-check"><input type="checkbox" name="role" value="${esc(r.id)}"${r.risky ? " data-risky" : ""}${r.id === wanted ? " checked" : ""}> ${esc(roleShown(r.name))}</label>`).join("")}
  <span class="ds-hint">${esc(t("connect.roles_hint", { max: String(MAX_ALSO + 1) }))}</span></fieldset>`;

// The chosen roles as the server takes them, or what is wrong with the choice.
export function chosenRoles(t, data) {
  const [role, ...also] = data.getAll("role");
  if (!role) return { wrong: t("connect.roles_none") };
  if (also.length > MAX_ALSO) return { wrong: t("connect.roles_too_many", { max: String(MAX_ALSO + 1) }) };
  return { role, also };
}
