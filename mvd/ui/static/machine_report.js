// What a machine's agent told: its checks, what is new there, errors per service and what runs
// (#159 to #163), on the overview of the machine's page.
// Plain ES module, no build step. Every text goes through ctx.t, every interpolation through esc().
import { groupAttr } from "/static/ds/js/sections.js";
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";

const CHECKS = "monitoring.status.read";
const EXPECT = "system.inventory.expect";

// What the agent saw running (services, timers, containers, own apps), and on top what is new
// there, with a button for who may say that it belongs.
function newHtml(ctx, items, canExpect) {
  const t = ctx.t;
  if (!items?.length) return "";
  const row = (item) => {
    const name = `${t(`system.inventory.kind.${item.kind}`)} ${item.name}`;
    // A jump ends by itself; there is nothing to say about it.
    const [label, named] = item.kind === "error" ? ["system.errors.known", "system.errors.known_named"] : ["system.inventory.expect", "system.inventory.expect_named"];
    const button = canExpect && item.kind !== "jump"
      ? ` <button class="ds-btn" type="button" data-expect-kind="${esc(item.kind)}" data-expect-name="${esc(item.name)}" aria-label="${esc(t(named, { name }))}">${esc(t(label))}</button>`
      : "";
    return `<li><strong>${esc(name)}</strong> <span class="ds-muted">· ${esc(formatDateTime(item.first_seen))}${item.gone ? ` · ${esc(t("system.inventory.gone"))}` : ""}</span>${button}</li>`;
  };
  return `<h2>${esc(t("system.inventory.new"))}</h2><ul class="mvd-machine__list">${items.map(row).join("")}</ul>`;
}

function inventoryHtml(ctx, inventory) {
  if (!inventory) return "";
  const t = ctx.t;
  const extra = {
    services: (i) => (i.state === "failed" ? t("system.inventory.failed") : ""),
    timers: (i) => (i.state === "failed" ? t("system.inventory.failed") : ""),
    containers: (i) => `${i.image} · ${i.state}`,
    apps: (i) => i.version || t("system.machine.unknown"),
  };
  const part = (key) => {
    const items = inventory[key];
    if (key === "apps" && !items.length) return "";
    const note = (i) => (extra[key](i) ? ` <span class="ds-muted">· ${esc(extra[key](i))}</span>` : "");
    const body = !items
      ? `<p class="ds-muted">${esc(t("system.inventory.unread"))}</p>`
      : items.length
        ? `<ul class="mvd-machine__list">${items.map((i) => `<li>${esc(i.name)}${note(i)}</li>`).join("")}</ul>`
        : `<p class="ds-muted">${esc(t("system.machine.none"))}</p>`;
    return `<details ${groupAttr("machine-inventory", "machines")}><summary>${esc(t(`system.inventory.${key}`))}${items ? ` (${items.length})` : ""}</summary>${body}</details>`;
  };
  return `<h2>${esc(t("system.inventory.title"))}</h2>${["apps", "containers", "services", "timers"].map(part).join("")}`;
}

// Counts and fingerprints per service; the lines themselves stay on the machine.
function errorsHtml(ctx, errors) {
  if (!errors) return "";
  const t = ctx.t;
  const busy = errors.filter((e) => e.week || e.jump_at);
  const row = (e) => `<li>${esc(e.service)} <span class="ds-muted">· ${esc(t("system.errors.line", { day: e.day, week: e.week }))}${e.jump_at ? ` · ${esc(t("system.errors.jump"))}` : ""}</span></li>`;
  return `<h2>${esc(t("system.errors.title"))}</h2>${busy.length ? `<ul class="mvd-machine__list">${busy.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t("system.errors.none"))}</p>`}`;
}

// The checks its own agent measures: one line per topic, with per jail the blocked addresses.
// Only numbers; which addresses never leaves the machine.
const HEALTH_ICON = { healthy: "circle-check", degraded: "triangle-alert", failed: "octagon-alert", unknown: "circle-help" };
export const REPORT_ICONS = [...new Set(Object.values(HEALTH_ICON))];
const HEALTH_ORDER = ["failed", "unknown", "degraded", "healthy"];

function healthHtml(ctx, checks) {
  if (!checks.length) return "";
  const t = ctx.t;
  const state = (c) => (c.measured && !c.stale ? c.status : "unknown");
  const jails = (c) => Object.keys(c.metrics)
    .filter((key) => key.endsWith(".bans_7d"))
    .map((key) => key.slice(0, -".bans_7d".length))
    .map((name) => `<li>${esc(t("system.machine.jail", { name, now: c.metrics[`${name}.banned`] ?? 0, week: c.metrics[`${name}.bans_7d`] }))}</li>`)
    .join("");
  const row = (c) => {
    const word = t(`monitoring.state.${state(c)}`);
    const lines = c.type === "fail2ban" ? jails(c) : "";
    return `<li><span class="mvd-state mvd-state--${esc(state(c))}" role="img" aria-label="${esc(word)}" title="${esc(word)}">${ctx.icons.get(HEALTH_ICON[state(c)])}</span>
      <strong>${esc(t(`monitoring.type.${c.type}`))}</strong> <span class="ds-muted">· ${esc((state(c) === c.status && c.measured && !c.stale && (c.summary[ctx.i18n.locale] || c.summary.en)) || word)}</span>${lines ? `<ul class="mvd-machine__list">${lines}</ul>` : ""}</li>`;
  };
  const sorted = [...checks].sort((a, b) => HEALTH_ORDER.indexOf(state(a)) - HEALTH_ORDER.indexOf(state(b)));
  return `<h2>${esc(t("system.machine.health"))}</h2><ul class="mvd-machine__list mvd-machine__health">${sorted.map(row).join("")}</ul>`;
}

// A machine without a single open port is one whose ports could not be read.
function portsHtml(ctx, { listeners, listeners_own_only: ownOnly }) {
  const t = ctx.t;
  const items = listeners || [];
  const row = (p) => `<li>${esc(p.bind.includes(":") ? `[${p.bind}]` : p.bind)}:${esc(p.port)}${p.process ? ` <span class="ds-muted">· ${esc(p.process)}</span>` : ""}</li>`;
  const body = items.length
    ? `${ownOnly ? `<p class="ds-muted">${esc(t("system.ports.own_only"))}</p>` : ""}<ul class="mvd-machine__list">${items.map(row).join("")}</ul>`
    : `<p class="ds-muted">${esc(t("system.inventory.unread"))}</p>`;
  return `<details ${groupAttr("machine-inventory", "machines")}><summary>${esc(t("system.ports.title"))}${items.length ? ` (${items.length})` : ""}</summary>${body}</details>`;
}

// Extra on this page, so a refusal or a fault leaves the rest of the machine as it is.
async function ownChecks(ctx, name) {
  try {
    const { tree } = await ctx.json("/api/monitoring/status");
    const all = (nodes) => nodes.flatMap((n) => [...n.checks, ...all(n.children)]);
    return all(tree).filter((c) => c.via === name);
  } catch (error) {
    if (error.signin) throw error;
    return [];
  }
}

// Draws into `box`; `fail(error)` says what went wrong with saying that something belongs here.
export async function renderReport(ctx, box, machine, has, fail) {
  const checks = has(CHECKS) ? await ownChecks(ctx, machine.name) : [];
  const { report } = machine;
  box.innerHTML = healthHtml(ctx, checks) + newHtml(ctx, machine.new, has(EXPECT)) + errorsHtml(ctx, report.errors) + inventoryHtml(ctx, report.inventory) + portsHtml(ctx, report);
  box.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-expect-kind]");
    if (!button) return;
    button.disabled = true;
    const item = { kind: button.dataset.expectKind, name: button.dataset.expectName };
    try {
      await ctx.json(`/api/system/machines/${encodeURIComponent(machine.name)}/expected`, { method: "POST", body: JSON.stringify({ items: [item] }) });
    } catch (error) {
      button.disabled = false;
      fail(error);
      return;
    }
    const items = button.closest("ul");
    button.closest("li").remove();
    const next = items.querySelector("button[data-expect-kind]");
    if (!items.children.length) {
      items.previousElementSibling.remove();
      items.remove();
    }
    // The pressed button is gone: the keyboard goes on at the next one, or at the title.
    const to = next || document.querySelector("main h1");
    if (to && !next) to.tabIndex = -1;
    to?.focus();
  });
}
