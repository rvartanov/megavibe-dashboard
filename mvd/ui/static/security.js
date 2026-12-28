// The Vault page (#/vault, security domain): folders and the names of what is in them, search,
// adding an item with its details, new folders. What is for once in a while has a tab of its own
// (?view=upkeep), and an item has a page of its own (vault_item.js).
// Adding needs a passkey sign-in from the last few minutes; the page offers that confirmation in
// place and then repeats the step. Plain ES module, no build step; every text goes through ctx.t and esc().
import { groupAttr } from "/static/ds/js/sections.js";
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { API as CORE, optional, quietIcon, rights } from "/static/access.js";
import { aliasPart, loadReach, reachPart } from "/static/vault_reach.js";
import { bindBin, bindPicking, binPart, emptyFolderPart, loadBin, pickBar, pickBox } from "/static/vault_bin.js";
import { bindLook, lookPart } from "/static/vault_look.js";
import { arrangePart, bindArrange } from "/static/vault_arrange.js";
import { bindCarry, carryPart } from "/static/vault_carry.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";
import { roleShown } from "/static/actor.js";
import { itemFromHash, showItem } from "/static/vault_item.js";
import { API, MAKES, bindFields, changedFields, confirmTop, detailFields, errorText, fillPassword, itemLink, makeButtons, needsPasskey, notice, passkeyStep, refused } from "/static/vault_step.js";

// Only icons the vendored design system ships; a new one goes into the design system first.
const ICONS = ["bot", "layout-grid", "key-round", "search", "shield", "user-round"];
const encodePath = (folder) => folder.split("/").map(encodeURIComponent).join("/");

function itemRow(ctx, folder, name, { withFolder = false, pick = false } = {}) {
  return `<li class="mvd-route mvd-item" data-folder="${esc(folder)}" data-name="${esc(name)}">${pick ? pickBox(ctx, name) : ""}
    <span class="mvd-route__body"><a class="mvd-item__name mvd-item__link" href="${esc(itemLink(folder, name))}">${quietIcon(ctx, "key-round", ctx.t("vault.item"))} <span>${withFolder ? `<span class="ds-muted">${esc(folder)} /</span> ` : ""}<strong>${esc(name)}</strong></span></a></span></li>`;
}

// The folder MVD keeps its own secrets in (the SMTP password, the DNS key): its item names
// are listed with the lock, never a value, a change or a new item. They are set on Settings.
// The design system has no lock icon yet: the shield stands for it, with its name.
function reservedRow(ctx, folder, name, { withFolder = false } = {}) {
  return `<li class="mvd-route mvd-item"><span class="mvd-route__body"><span class="mvd-item__name">${quietIcon(ctx, "key-round", ctx.t("vault.item"))} ${withFolder ? `<span class="ds-muted">${esc(folder)} /</span> ` : ""}<strong>${esc(name)}</strong>
    ${quietIcon(ctx, "shield", ctx.t("vault.reserved"))}</span></span></li>`;
}

function reservedBody(ctx, items) {
  const rows = items.map((n) => reservedRow(ctx, "", n)).join("");
  return `<p class="ds-callout ds-callout--info">${ctx.icons.get("shield") || ""}<span>${esc(ctx.t("vault.reserved.explain"))} <a href="#/settings">${esc(ctx.t("vault.reserved.link"))}</a></span></p>
    ${items.length ? `<ul class="mvd-routes">${rows}</ul>` : `<p class="ds-muted">${esc(ctx.t("vault.folder.empty"))}</p>`}`;
}

const addFields = (ctx) => `<label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.add.name"))}</span>
    <input class="ds-input" name="name" required maxlength="128" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(ctx.t("vault.add.name_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.add.value"))}</span>
    <textarea class="ds-input mvd-secret-input" name="secret" required maxlength="65536" rows="3" autocomplete="off" autocapitalize="none" spellcheck="false"></textarea></label><div class="mvd-form-actions">${makeButtons(ctx)}</div>
    ${detailFields(ctx)}
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.detail.notes"))}</span>
    <textarea class="ds-input" name="notes" maxlength="8000" rows="2" autocomplete="off" spellcheck="false"></textarea><span class="ds-hint">${esc(ctx.t("vault.detail.notes_hint"))}</span></label>
    <span class="mvd-item__status" role="status"></span>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.save"))}</button></div>`;

// A new item from the top of the page. Its place comes first: what one role uses goes in the
// folder of that role (ADR 0012), which is made when it is not there yet.
const roleFolder = (role) => `roles/${role.name.trim().toLowerCase().replace(/[\s/*]+/g, "-").replace(/^[-.]+|[-.]+$/g, "")}`;

function addAnywhere(ctx, folders, roles) {
  const { t } = ctx;
  // Two names can come down to one folder: then neither is proposed, as it would open to both.
  const all = roles.map(roleFolder);
  const own = roles.filter((role) => role.active && all.filter((one) => one === roleFolder(role)).length === 1).map((role) => [roleFolder(role), roleShown(role.name)]);
  const others = folders.filter((one) => !own.some(([folder]) => folder === one));
  const group = (label, options) => (options.length ? `<optgroup label="${esc(label)}">${options.map(([value, text]) => `<option value="${esc(value)}">${esc(text)}</option>`).join("")}</optgroup>` : "");
  return addPanel({ id: "vault-add-any", label: t("vault.add.title"), body: `<form class="mvd-route-form ds-card" data-add-any>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.add.where"))}</span>
    <select class="ds-select" name="to" required><option value="">${esc(t("vault.add.choose"))}</option>${group(t("vault.add.one_role"), own)}${group(t("vault.folders"), others.map((one) => [one, one]))}</select><span class="ds-hint">${esc(t(own.length ? "vault.add.where_hint" : "vault.add.where_plain"))}</span></label>
    ${addFields(ctx)}</form>` });
}

function folderBody(ctx, folder, items, { reach, may }, index, hasInside) {
  const list = items.length
    ? `${pickBar(ctx, may)}<ul class="mvd-routes">${items.map((n) => itemRow(ctx, folder, n, { pick: true })).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("vault.folder.empty"))}</p>${hasInside ? "" : emptyFolderPart(ctx, folder, may)}`;
  const who = reach ? `<details class="mvd-mon-more" data-reach><summary>${esc(ctx.t("vault.reach.folder"))}</summary><div aria-live="polite"></div></details>` : "";
  // Adding comes before who can reach the folder: it is what people open a folder for, after reading.
  return `${list}${addPanel({ id: `vault-add-${index}`, label: ctx.t("vault.add.title"), quiet: true, body: `<form class="mvd-route-form ds-card" data-add="${esc(folder)}">
    ${addFields(ctx)}</form>` })}${who}`;
}

// A folder inside another shows its parents quietly, so the own name stands out.
function folderName(folder) {
  const at = folder.lastIndexOf("/");
  return at < 0 ? `<strong>${esc(folder)}</strong>` : `<span><span class="ds-muted">${esc(folder.slice(0, at).split("/").join(" / "))} /</span> <strong>${esc(folder.slice(at + 1))}</strong></span>`;
}

const countText = (ctx, count) =>
  ctx.t(count === 0 ? "vault.count_none" : count === 1 ? "vault.count_one" : "vault.count", { count });

function folderCard(ctx, folder, reserved, count) {
  const lock = reserved ? ` ${quietIcon(ctx, "shield", ctx.t("vault.reserved"))}<span class="ds-muted">${esc(ctx.t("vault.reserved"))}</span>` : "";
  return `<li><details class="mvd-folder" ${groupAttr("vault-folders", "vault")} data-folder="${esc(folder)}"${reserved ? " data-reserved" : ""}><summary><span class="mvd-folder__mark" aria-hidden="true"></span>${quietIcon(ctx, "layout-grid", ctx.t("vault.folder"))}${folderName(folder)}${lock} <span class="ds-muted" data-count>${esc(countText(ctx, count))}</span></summary>
    <div class="mvd-folder__body" aria-live="polite"></div></details></li>`;
}

export async function showSecurity(ctx) {
  const item = itemFromHash();
  const said = notice.text;
  notice.text = "";
  if (item) return showItem(ctx, item, said);
  const query = new URLSearchParams(location.hash.split("?")[1] || "");
  // From an item's page: its folder open again, and what was done there.
  return showVault(ctx, { view: query.get("view") === "upkeep" ? "upkeep" : "", folder: query.get("folder"), said });
}

function tabs({ t }, current) {
  const tab = (view, key) => `<a href="#/vault${view ? `?view=${view}` : ""}"${current === view ? ' aria-current="page"' : ""}>${esc(t(key))}</a>`;
  return `<nav class="ds-tabs" aria-label="${esc(t("vault.title"))}">${tab("", "vault.folders")}${tab("upkeep", "vault.upkeep")}</nav>`;
}

async function showVault(ctx, { view = "", folder: first = "", said = "" } = {}) {
  const upkeep = view === "upkeep";
  // An answer that comes after the person went to another page changes nothing there.
  const here = location.hash;
  const left = () => location.hash !== here;
  await Promise.all(ICONS.map(ctx.loadIcon));
  let folders;
  let reserved = [];
  let counts = {};
  try {
    const answer = await ctx.json(`${API}/folders?counts=true`);
    folders = answer.folders;
    counts = answer.counts;
    reserved = answer.reserved || [];
  } catch (error) {
    if (error.signin) throw error;
    if (left()) return;
    ctx.main.innerHTML = `<h1>${esc(ctx.t("vault.title"))}</h1>
      ${figurePage(`<p class="ds-callout ds-callout--${error.status === 409 ? "info" : "danger"}" role="alert"><span>${esc(ctx.t(error.status === 409 ? "vault.not_configured" : "vault.error.unavailable"))}
      <a href="#/settings?card=vault">${esc(ctx.t("vault.to_settings"))}</a></span></p>`)}`;
    return;
  }
  const { may } = await rights(ctx);
  const extra = { may, reach: may("core.role.read") };
  const [old, bin, roles] = await Promise.all([
    upkeep ? aliasPart(ctx, may) : "",
    upkeep ? loadBin(ctx) : null,
    !upkeep && extra.reach ? optional(ctx.json(`${CORE}/estate/roles`), []) : [],
  ]);
  const own = folders.filter((f) => !reserved.includes(f));
  if (left()) return;
  // Everything lives in one page-local root: a new render or another page replaces it, and its
  // listeners go with it, so no old handler ever sends a second request.
  const main = upkeep
    ? `<p>${esc(ctx.t("vault.upkeep.intro"))}</p>${lookPart(ctx)}${arrangePart(ctx, may)}${carryPart(ctx, may, own)}<div data-bin-box></div>${old}`
    : `<p>${esc(ctx.t("vault.intro"))}</p>
    <form class="mvd-run mvd-vault-search" role="search"><label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.search.label"))}</span>
      <input class="ds-input" name="q" type="search" required maxlength="128" autocomplete="off"></label>
      <button class="ds-btn" type="submit">${ctx.icons.get("search") || ""} ${esc(ctx.t("vault.search.submit"))}</button></form>
    <div class="mvd-vault-found" aria-live="polite"></div>
    ${may("security.secret.write") ? addAnywhere(ctx, own, roles) : ""}
    <h2>${esc(ctx.t("vault.folders"))}</h2>
    ${folders.length ? `<ul class="mvd-tree mvd-folders">${folders.map((f) => folderCard(ctx, f, reserved.includes(f), counts[f])).join("")}</ul>` : `<p class="ds-muted">${esc(ctx.t("vault.folders.empty"))}</p>`}
    ${addPanel({ id: "vault-folder-new", label: ctx.t("vault.folder.new"), quiet: true, body: `<form class="mvd-route-form ds-card" data-new-folder>
      <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.folder.name"))}</span>
      <input class="ds-input" name="name" required maxlength="128" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(ctx.t("vault.folder.name_hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.folder.create"))}</button></div></form>` })}`;
  ctx.main.innerHTML = `<div class="mvd-vault"><h1>${esc(ctx.t("vault.title"))}</h1>${tabs(ctx, view)}
    <p id="vault-status" role="status"></p>${confirmTop(ctx)}
    ${main}</div>`;
  const root = ctx.main.querySelector(".mvd-vault");
  bindAddPanels(root);
  for (const form of root.querySelectorAll("[data-add-any]")) bindFields(form);
  const folderDetails = [...root.querySelectorAll(".mvd-folder")];

  // Looked up each time: the page may have been drawn again, or left.
  const status = (text) => {
    const line = document.getElementById("vault-status");
    if (line) line.textContent = text;
  };
  // The answer shows where the person tapped, or at the top for steps without a row.
  const say = (row, text) => {
    const place = row?.querySelector(".mvd-item__status");
    if (place) place.textContent = text;
    else status(text);
  };
  const { run: guarded, drop: dropRetry, box: confirmBox } = passkeyStep(ctx, root, { say, under: (row) => row.querySelector(".mvd-route__body") || row });

  // What removing, several at once, and the bin need from this page (vault_bin.js).
  const cardOf = (folder) => folderDetails.find((d) => d.dataset.folder === folder);
  const part = {
    run: (what, row = null) => guarded(what, null, row),
    stops: needsPasskey,
    clear: dropRetry,
    status,
    errorText: (error) => errorText(ctx, error),
    folders: own,
    reload: (folder) => loadFolder(cardOf(folder)),
    redraw: async (text) => {
      if (left()) return;
      await showVault(ctx, { view });
      status(text);
    },
    folderGone: (name) => part.redraw(ctx.t("vault.folder.removed", { name })),
    refreshBin: async () => { if (upkeep) drawBin(await loadBin(ctx)); },
  };
  const binBox = root.querySelector("[data-bin-box]");
  function drawBin(found) {
    if (binBox.contains(confirmBox)) dropRetry();
    binBox.innerHTML = binPart(ctx, found, binBox.querySelector("details")?.open);
    bindBin(ctx, binBox, part);
  }
  if (upkeep) {
    drawBin(bin);
    bindLook(ctx, root, part);
    bindArrange(ctx, root, part);
    bindCarry(ctx, root, part);
  }

  async function loadFolder(details) {
    const body = details.querySelector(".mvd-folder__body");
    // Park the callout right before the rows go, never earlier: a step may have moved it
    // into a row while the list was loading.
    const replace = (html) => {
      if (body.contains(confirmBox)) dropRetry();
      body.innerHTML = html;
    };
    try {
      const answer = await ctx.json(`${API}/folders/${encodePath(details.dataset.folder)}/items`);
      replace(answer.reserved ? reservedBody(ctx, answer.items) : folderBody(ctx, details.dataset.folder, answer.items, extra, folderDetails.indexOf(details), folders.some((f) => f.startsWith(`${details.dataset.folder}/`))));
      bindAddPanels(body);
      for (const form of body.querySelectorAll("[data-add]")) bindFields(form);
      bindPicking(ctx, body, details.dataset.folder, part);
      // The count above the list follows what was just added.
      details.querySelector("[data-count]").textContent = countText(ctx, answer.items.length);
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      replace(`<p class="ds-callout ds-callout--danger" role="alert">${esc(errorText(ctx, error))}</p>`);
    }
  }

  for (const details of root.querySelectorAll(".mvd-folder")) {
    details.addEventListener("toggle", () => { if (details.open) loadFolder(details); });
  }

  // Who reaches a folder loads when it is opened. A toggle does not bubble, so it is caught on the way down.
  root.addEventListener("toggle", async (event) => {
    if (!event.target.open || !event.target.matches("[data-reach]")) return;
    const box = event.target.querySelector("div");
    try {
      box.innerHTML = reachPart(ctx, await loadReach(ctx, { folder: event.target.closest(".mvd-folder").dataset.folder }));
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      box.innerHTML = `<p role="alert">${esc(errorText(ctx, error))}</p>`;
    }
  }, true);

  const open = (folder) => {
    const details = cardOf(folder);
    if (!details) return;
    details.open = true;  // its toggle handler loads the items
    details.querySelector("summary").focus();
    details.scrollIntoView({ block: "start" });
  };
  root.addEventListener("click", async (event) => {
    const jump = event.target.closest("[data-open-folder]");
    if (jump) {
      open(jump.dataset.openFolder);
      return;
    }
    const button = event.target.closest("button");
    if (button?.dataset.alias) {
      await guarded(async () => {
        await ctx.json(`${API}/aliases/${encodeURIComponent(button.dataset.alias)}`, { method: "DELETE" });
        if (left()) return;
        await showVault(ctx, { view });
        status(ctx.t("vault.alias.removed"));
      });
      return;
    }
    if (button?.matches(MAKES)) {
      const form = button.closest("form");
      fillPassword(form.elements.secret, button);
      say(form, ctx.t("vault.made"));
    }
  });

  root.addEventListener("submit", async (event) => {
    const form = event.target;
    event.preventDefault();
    if (form.matches("[data-add], [data-add-any]")) {
      await guarded(async () => {
        const place = { folder: form.dataset.add ?? form.elements.to.value, name: form.elements.name.value.trim() };
        // Read at once: what is typed while the server is asked belongs to nothing yet.
        const secret = form.elements.secret.value;
        const details = changedFields(form);
        if (form.elements.notes.value) details.secret_notes = form.elements.notes.value;
        // Once the item is there only its details are left to save: after a passkey question, or
        // after details that were refused. What was typed stays until all of it is kept.
        if (!form.dataset.made) {
          if (!folders.includes(place.folder)) {
            try {
              await ctx.json(`${API}/folders`, { method: "POST", body: JSON.stringify({ name: place.folder }) });
            } catch (error) {
              if (error.detail !== "the folder exists") throw error;
            }
          }
          await ctx.json(`${API}/secrets`, { method: "PUT", body: JSON.stringify({ ...place, secret, create_only: true }) });
          form.dataset.made = "true";
          // What was made is what stands there, so a second try is about the same item.
          form.elements.name.value = place.name;
          form.elements.name.readOnly = form.elements.secret.readOnly = true;
          if (form.elements.to) {
            form.elements.to.value = place.folder;
            form.elements.to.disabled = true;
          }
          for (const one of form.querySelectorAll(MAKES)) one.disabled = true;
        }
        try {
          if (Object.keys(details).length) await ctx.json(`${API}/secrets/details`, { method: "PUT", body: JSON.stringify({ ...place, ...details }) });
        } catch (error) {
          if (error.signin || needsPasskey(error)) throw error;
          say(form, ctx.t("vault.added_without", { name: place.name, why: error.status === 400 ? refused(ctx, form, error) : errorText(ctx, error) }));
          return;
        }
        if (left()) return;
        if (form.elements.to) {
          // On its own page stands who can reach it, and there a role gets access.
          notice.text = ctx.t("vault.added", { name: place.name });
          location.hash = itemLink(place.folder, place.name);
          return;
        }
        status(ctx.t("vault.added", { name: place.name }));
        await loadFolder(form.closest(".mvd-folder"));
      }, form, form);
    } else if (form.matches("[data-new-folder]")) {
      const name = form.elements.name.value.trim();
      try {
        await ctx.json(`${API}/folders`, { method: "POST", body: JSON.stringify({ name }) });
        if (left()) return;
        await showVault(ctx, { view });
        status(ctx.t("vault.folder.created", { name }));
      } catch (error) {
        if (error.signin) return location.reload();  // in a handler: the sign-in page
        status(errorText(ctx, error));
      }
    } else if (form.matches(".mvd-vault-search")) {
      const q = form.elements.q.value.trim();
      const found = root.querySelector(".mvd-vault-found");
      const replace = (html) => {
        if (found.contains(confirmBox)) dropRetry();
        found.innerHTML = html;
      };
      try {
        const result = await ctx.json(`${API}/search?q=${encodeURIComponent(q)}`);
        // A found item opens its own page, a found folder opens below.
        const folderRows = result.folders.map((f) => `<li class="mvd-route">${quietIcon(ctx, "layout-grid", ctx.t("vault.folder"))}
          <button class="ds-btn" type="button" data-open-folder="${esc(f)}">${esc(ctx.t("vault.search.open_folder", { name: f }))}</button></li>`);
        const itemRows = result.items.map((i) =>
          (reserved.some((r) => i.folder === r || i.folder.startsWith(`${r}/`)) ? reservedRow : itemRow)(ctx, i.folder, i.name, { withFolder: true }));
        replace(folderRows.length || itemRows.length
          ? `<ul class="mvd-routes" aria-label="${esc(ctx.t("vault.search.results"))}">${folderRows.join("")}${itemRows.join("")}</ul>${result.truncated ? `<p class="ds-muted">${esc(ctx.t("vault.search.more"))}</p>` : ""}`
          : `<p class="ds-muted">${esc(ctx.t("vault.search.none"))}</p>`);
      } catch (error) {
        if (error.signin) return location.reload();  // in a handler: the sign-in page
        replace(`<p role="alert">${esc(errorText(ctx, error))}</p>`);
      }
    }
  });

  if (first) open(first);
  if (said) status(said);
}
