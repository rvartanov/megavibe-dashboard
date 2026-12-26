// The Vault page (#/vault, security domain): folders and item names, a value shown only after a tap
// and hidden again, changing or adding a value with an explicit Save, new folders, search.
// Seeing or changing a value needs a passkey sign-in from the last few minutes; the page
// offers that confirmation in place and then repeats the step. A shown value is set with
// .value / textContent only, never kept after the page changes, and hides itself after a
// minute. Plain ES module, no build step; every text goes through ctx.t and esc().
import { groupAttr } from "/static/ds/js/sections.js";
import { esc } from "/static/ds/js/nav.js";
import { figurePage } from "/static/brand.js";
import { rights } from "/static/access.js";
import { aliasPart, bindMove, loadReach, moveForm, reachPart } from "/static/vault_reach.js";
import { bindBin, bindPicking, binPart, emptyFolderPart, loadBin, pickBar, pickBox } from "/static/vault_bin.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const API = "/api/security";
const HIDE_AFTER_MS = 60_000;
// Only icons the vendored design system ships; a new one goes into the design system first.
const ICONS = ["bot", "layout-grid", "key-round", "search", "shield", "user-round"];
// The server's reason when the passkey sign-in is too old (mvd/security/web.py CONFIRM_AGAIN).
const CONFIRM_PREFIX = "seeing or changing a value needs a passkey sign-in";

const needsPasskey = (error) =>
  error?.status === 403 && (error.detail?.code === "strong_sign_in" || (typeof error.detail === "string" && error.detail.startsWith(CONFIRM_PREFIX)));

const MOVE_ERRORS = ["same_place", "no_such_folder", "old_address", "moved_meanwhile", "too_many_exceptions", "move_widens", "a_person_accepts", "not_yours_to_give", "still_moving"];

function errorText(ctx, error) {
  if (MOVE_ERRORS.includes(error?.detail?.code)) return ctx.t(`vault.move.error.${error.detail.code}`);
  if (["in_bin", "by_old_address", "folder_not_empty", "value_gone"].includes(error?.detail?.code)) return ctx.t(`vault.error.${error.detail.code}`);
  if (error?.detail?.code === "reserved_folder") return ctx.t("vault.reserved.explain");
  if (error?.detail?.code === "approval_required") return ctx.t("vault.error.approval_required");
  if (needsPasskey(error)) return ctx.t("vault.confirm.needed");
  return ctx.t(
    {
      400: "vault.error.invalid",
      403: "vault.error.forbidden",
      404: "vault.error.not_found",
      409: "vault.error.exists",
      429: "vault.error.too_many",
      503: "vault.error.unavailable",
    }[error?.status] || "vault.error.generic",
  );
}

const quietIcon = (ctx, name, label) =>
  `<span class="mvd-state" role="img" aria-label="${esc(label)}" title="${esc(label)}">${ctx.icons.get(name) || ""}</span>`;

const encodePath = (folder) => folder.split("/").map(encodeURIComponent).join("/");

function itemRow(ctx, folder, name, { withFolder = false, more = false, pick = false } = {}) {
  return `<li class="mvd-route mvd-item" data-folder="${esc(folder)}" data-name="${esc(name)}">${pick ? pickBox(ctx, name) : ""}
    <span class="mvd-route__body"><span class="mvd-item__name">${quietIcon(ctx, "key-round", ctx.t("vault.item"))} ${withFolder ? `<span class="ds-muted">${esc(folder)} /</span> ` : ""}<strong>${esc(name)}</strong></span>
      <span class="mvd-item__status" role="status"></span>
      <span class="mvd-reveal" hidden><textarea class="ds-input mvd-reveal__value" readonly rows="2" autocomplete="off" spellcheck="false" aria-label="${esc(ctx.t("vault.value_of", { name }))}"></textarea>
      <span class="mvd-form-actions"><button class="ds-btn" type="button" data-copy>${esc(ctx.t("vault.copy"))}</button>
      <button class="ds-btn" type="button" data-hide>${esc(ctx.t("vault.hide"))}</button></span></span>
      <form class="mvd-route-form" data-change hidden>
        <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.new_value"))}</span>
        <textarea class="ds-input mvd-secret-input" name="secret" required maxlength="65536" rows="3" autocomplete="off" autocapitalize="none" spellcheck="false"></textarea></label>
        <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.save"))}</button>
        <button class="ds-btn" type="button" data-cancel>${esc(ctx.t("vault.cancel"))}</button></div></form>
      </span>
    <span class="mvd-route__actions">
      <button class="ds-btn" type="button" data-show aria-label="${esc(ctx.t("vault.show_named", { name }))}">${esc(ctx.t("vault.show"))}</button>
      <button class="ds-btn" type="button" data-edit aria-label="${esc(ctx.t("vault.change_named", { name }))}">${esc(ctx.t("vault.change"))}</button>
    </span>
    ${more ? `<details class="mvd-mon-more mvd-item__more" data-more><summary aria-label="${esc(ctx.t("vault.more_named", { name }))}">${esc(ctx.t("vault.more"))}</summary><div aria-live="polite"></div></details>` : ""}</li>`;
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

function folderBody(ctx, folder, items, { more, reach, may }, index, hasInside) {
  const list = items.length
    ? `${pickBar(ctx, may)}<ul class="mvd-routes">${items.map((n) => itemRow(ctx, folder, n, { more, pick: true })).join("")}</ul>`
    : `<p class="ds-muted">${esc(ctx.t("vault.folder.empty"))}</p>${hasInside ? "" : emptyFolderPart(ctx, folder, may)}`;
  const who = reach ? `<details class="mvd-mon-more" data-reach><summary>${esc(ctx.t("vault.reach.folder"))}</summary><div aria-live="polite"></div></details>` : "";
  // Adding comes before who can reach the folder: it is what people open a folder for, after reading.
  return `${list}${addPanel({ id: `vault-add-${index}`, label: ctx.t("vault.add.title"), quiet: true, body: `<form class="mvd-route-form ds-card" data-add="${esc(folder)}">
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.add.name"))}</span>
    <input class="ds-input" name="name" required maxlength="128" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(ctx.t("vault.add.name_hint"))}</span></label>
    <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.add.value"))}</span>
    <textarea class="ds-input mvd-secret-input" name="secret" required maxlength="65536" rows="3" autocomplete="off" autocapitalize="none" spellcheck="false"></textarea></label>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.save"))}</button></div></form>` })}${who}`;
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
    ctx.main.innerHTML = `<h1>${esc(ctx.t("vault.title"))}</h1>
      ${figurePage(`<p class="ds-callout ds-callout--${error.status === 409 ? "info" : "danger"}" role="alert"><span>${esc(ctx.t(error.status === 409 ? "vault.not_configured" : "vault.error.unavailable"))}
      <a href="#/settings?card=vault">${esc(ctx.t("vault.to_settings"))}</a></span></p>`)}`;
    return;
  }
  const { may } = await rights(ctx);
  const extra = { may, reach: may("core.role.read"), more: may("core.role.read") || may("security.secret.move") };
  const [old, bin] = await Promise.all([aliasPart(ctx, may), loadBin(ctx)]);
  // Everything lives in one page-local root: a new render or another page replaces it, and its
  // listeners go with it, so no old handler ever sends a second request.
  ctx.main.innerHTML = `<div class="mvd-vault"><h1>${esc(ctx.t("vault.title"))}</h1><p>${esc(ctx.t("vault.intro"))}</p>
    <p id="vault-status" role="status"></p><div class="mvd-vault-top">
    <div class="ds-callout ds-callout--info mvd-confirm" hidden>${ctx.icons.get("shield") || ""}<div class="ds-callout__body"><p>${esc(ctx.t("vault.confirm.needed"))}</p>
      <button class="ds-btn ds-btn--primary" type="button" data-confirm>${esc(ctx.t("vault.confirm.button"))}</button></div></div></div>
    <form class="mvd-run mvd-vault-search" role="search"><label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.search.label"))}</span>
      <input class="ds-input" name="q" type="search" required maxlength="128" autocomplete="off"></label>
      <button class="ds-btn" type="submit">${ctx.icons.get("search") || ""} ${esc(ctx.t("vault.search.submit"))}</button></form>
    <div class="mvd-vault-found" aria-live="polite"></div>
    <h2>${esc(ctx.t("vault.folders"))}</h2>
    ${folders.length ? `<ul class="mvd-tree mvd-folders">${folders.map((f) => folderCard(ctx, f, reserved.includes(f), counts[f])).join("")}</ul>` : `<p class="ds-muted">${esc(ctx.t("vault.folders.empty"))}</p>`}
    ${addPanel({ id: "vault-folder-new", label: ctx.t("vault.folder.new"), quiet: true, body: `<form class="mvd-route-form ds-card" data-new-folder>
      <label class="ds-field"><span class="ds-label">${esc(ctx.t("vault.folder.name"))}</span>
      <input class="ds-input" name="name" required maxlength="128" autocomplete="off" spellcheck="false"><span class="ds-hint">${esc(ctx.t("vault.folder.name_hint"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(ctx.t("vault.folder.create"))}</button></div></form>` })}<div data-bin-box></div>${old}</div>`;
  const root = ctx.main.querySelector(".mvd-vault");
  bindAddPanels(root);
  const folderDetails = [...root.querySelectorAll(".mvd-folder")];

  const status = (text) => { document.getElementById("vault-status").textContent = text; };
  const confirmBox = root.querySelector(".mvd-confirm");
  // The one step waiting for a passkey confirmation, and the edit form it came from (if any).
  let retry = null;
  let retryForm = null;
  let retryRow = null;
  // The callout goes back to the top whenever it is not needed or its row is redrawn, so a
  // redraw never takes it out of the page.
  const parkConfirm = () => {
    confirmBox.hidden = true;
    root.querySelector(".mvd-vault-top").append(confirmBox);
  };
  const dropRetry = () => {
    retry = null;
    retryForm = null;
    retryRow = null;
    parkConfirm();
  };

  // Run a value step; when the passkey sign-in is too old, offer it and repeat the step after.
  // The answer shows where the person tapped: in the item's row (a long folder list puts the
  // top of the page out of sight), or at the top for steps without a row.
  const say = (row, text) => {
    const place = row?.querySelector(".mvd-item__status");
    if (place) place.textContent = text;
    else status(text);
  };
  async function guarded(step, form = null, row = null) {
    dropRetry();
    say(row, "");
    try {
      await step();
      confirmBox.hidden = true;
    } catch (error) {
      if (error.signin) return location.reload();  // in a handler: the sign-in page
      if (needsPasskey(error) && ctx.passkey) {
        retry = step;
        retryForm = form;
        retryRow = row;
        // Offer the confirmation right under the item, not only at the top of the page.
        if (row?.isConnected) row.querySelector(".mvd-route__body").append(confirmBox);
        confirmBox.hidden = false;
        confirmBox.querySelector("button").focus();
        status("");  // the callout says it, once
        return;
      }
      say(row, errorText(ctx, error));
    }
  }

  confirmBox.querySelector("[data-confirm]").addEventListener("click", async () => {
    try {
      await ctx.passkey();
    } catch {
      say(retryRow, ctx.t("vault.confirm.failed"));
      return;
    }
    confirmBox.hidden = true;
    const step = retry;
    const form = retryForm;
    const row = retryRow;
    dropRetry();
    say(row, ctx.t("vault.confirm.done"));
    // Never repeat a write whose form was closed or emptied since.
    if (step && (!form || (form.isConnected && !form.hidden))) await guarded(step, form, row);
  });

  // What removing, several at once, and the bin need from this page (vault_bin.js).
  const cardOf = (folder) => folderDetails.find((d) => d.dataset.folder === folder);
  const part = {
    run: (step, row = null) => guarded(step, null, row),
    stops: needsPasskey,
    clear: dropRetry,
    status,
    errorText: (error) => errorText(ctx, error),
    folders: folders.filter((f) => !reserved.includes(f)),
    reload: (folder) => loadFolder(cardOf(folder)),
    redraw: async (text) => {
      await showSecurity(ctx);
      document.getElementById("vault-status").textContent = text;
    },
    folderGone: (name) => part.redraw(ctx.t("vault.folder.removed", { name })),
    refreshBin: async () => drawBin(await loadBin(ctx)),
  };
  const binBox = root.querySelector("[data-bin-box]");
  function drawBin(found) {
    if (binBox.contains(confirmBox)) dropRetry();
    binBox.innerHTML = binPart(ctx, found, binBox.querySelector("details")?.open);
    bindBin(ctx, binBox, part);
  }
  drawBin(bin);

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

  // Who reaches a place, and moving an item, load when they are opened.
  async function openPart(details) {
    const box = details.querySelector("div");
    const row = details.closest(".mvd-item");
    const folder = row ? row.dataset.folder : details.closest(".mvd-folder").dataset.folder;
    const place = row ? { folder, name: row.dataset.name } : { folder };
    let html = "";
    if (extra.reach) {
      try {
        html = `${row ? `<h3>${esc(ctx.t("vault.reach.item"))}</h3>` : ""}${reachPart(ctx, await loadReach(ctx, place))}`;
      } catch (error) {
        if (error.signin) return location.reload();  // in a handler: the sign-in page
        html = `<p role="alert">${esc(errorText(ctx, error))}</p>`;
      }
    }
    if (row && may("security.secret.move")) html += moveForm(ctx, folder, place.name, folders.filter((f) => !reserved.includes(f)));
    box.innerHTML = html;
    if (row) {
      bindMove(ctx, box, place, (step, form) => guarded(step, form, row), async (to) => {
        await showSecurity(ctx);
        document.getElementById("vault-status").textContent = ctx.t("vault.move.done", { name: place.name, place: `${to.to_folder} / ${to.to_name}` });
      });
    }
  }
  // A toggle does not bubble, so it is caught on the way down.
  root.addEventListener("toggle", (event) => {
    if (event.target.open && event.target.matches("[data-more], [data-reach]")) openPart(event.target);
  }, true);

  const timers = new WeakMap();
  // The exact value as stored (a field may normalise line breaks), only while it is shown.
  const shown = new WeakMap();
  function hide(row) {
    const reveal = row.querySelector(".mvd-reveal");
    shown.delete(row);
    reveal.querySelector("textarea").value = "";
    reveal.hidden = true;
    clearTimeout(timers.get(row));
  }

  root.addEventListener("click", async (event) => {
    const jump = event.target.closest("[data-open-folder]");
    if (jump) {
      const details = [...root.querySelectorAll(".mvd-folder")].find((d) => d.dataset.folder === jump.dataset.openFolder);
      if (details) {
        details.open = true;  // its toggle handler loads the items
        details.querySelector("summary").focus();
        details.scrollIntoView({ block: "start" });
      }
      return;
    }
    const button = event.target.closest("button");
    if (button?.dataset.alias) {
      await guarded(async () => {
        await ctx.json(`${API}/aliases/${encodeURIComponent(button.dataset.alias)}`, { method: "DELETE" });
        await showSecurity(ctx);
        status(ctx.t("vault.alias.removed"));
      });
      return;
    }
    const row = button?.closest(".mvd-item");
    if (!row) return;
    const ref = { folder: row.dataset.folder, name: row.dataset.name };
    if (button.hasAttribute("data-show")) {
      await guarded(async () => {
        const { value } = await ctx.json(`${API}/secrets/read`, { method: "POST", body: JSON.stringify(ref) });
        const reveal = row.querySelector(".mvd-reveal");
        shown.set(row, value);
        const field = reveal.querySelector("textarea");
        field.value = value;
        field.rows = Math.min(8, Math.max(2, value.split("\n").length));
        reveal.hidden = false;
        clearTimeout(timers.get(row));
        timers.set(row, setTimeout(() => hide(row), HIDE_AFTER_MS));
        say(row, ctx.t("vault.shown", { name: ref.name }));
      }, null, row);
    } else if (button.hasAttribute("data-hide")) {
      hide(row);
      row.querySelector("[data-show]").focus();
    } else if (button.hasAttribute("data-copy")) {
      try {
        await navigator.clipboard.writeText(shown.get(row) ?? "");
        say(row, ctx.t("vault.copied"));
      } catch {
        say(row, ctx.t("vault.copy_failed"));
      }
    } else if (button.hasAttribute("data-edit")) {
      const form = row.querySelector("[data-change]");
      form.hidden = false;
      form.elements.secret.focus();
    } else if (button.hasAttribute("data-cancel")) {
      const form = row.querySelector("[data-change]");
      if (retryForm === form) dropRetry();
      form.reset();
      form.hidden = true;
    }
  });

  root.addEventListener("submit", async (event) => {
    const form = event.target;
    event.preventDefault();
    if (form.matches("[data-change]")) {
      const row = form.closest(".mvd-item");
      const body = { folder: row.dataset.folder, name: row.dataset.name, secret: form.elements.secret.value };
      await guarded(async () => {
        await ctx.json(`${API}/secrets`, { method: "PUT", body: JSON.stringify(body) });
        form.reset();
        form.hidden = true;
        // The same item can be on the page twice (its folder and a search): none of the
        // copies keeps showing the old value.
        for (const copy of root.querySelectorAll(".mvd-item")) {
          if (copy.dataset.folder === body.folder && copy.dataset.name === body.name) hide(copy);
        }
        say(row, ctx.t("vault.saved", { name: body.name }));
      }, form, row);
    } else if (form.matches("[data-add]")) {
      const body = { folder: form.dataset.add, name: form.elements.name.value.trim(), secret: form.elements.secret.value, create_only: true };
      await guarded(async () => {
        await ctx.json(`${API}/secrets`, { method: "PUT", body: JSON.stringify(body) });
        status(ctx.t("vault.added", { name: body.name }));
        await loadFolder(form.closest(".mvd-folder"));
      }, form);
    } else if (form.matches("[data-new-folder]")) {
      const name = form.elements.name.value.trim();
      try {
        await ctx.json(`${API}/folders`, { method: "POST", body: JSON.stringify({ name }) });
        await showSecurity(ctx);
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
        // A found item works like one in its folder (Show, Change); a found folder opens below.
        const folderRows = result.folders.map((f) => `<li class="mvd-route">${quietIcon(ctx, "layout-grid", ctx.t("vault.folder"))}
          <button class="ds-btn" type="button" data-open-folder="${esc(f)}">${esc(ctx.t("vault.search.open_folder", { name: f }))}</button></li>`);
        const itemRows = result.items.map((i) =>
          (reserved.some((r) => i.folder === r || i.folder.startsWith(`${r}/`)) ? reservedRow : itemRow)(ctx, i.folder, i.name, { withFolder: true, more: extra.more }));
        replace(folderRows.length || itemRows.length
          ? `<ul class="mvd-routes" aria-label="${esc(ctx.t("vault.search.results"))}">${folderRows.join("")}${itemRows.join("")}</ul>${result.truncated ? `<p class="ds-muted">${esc(ctx.t("vault.search.more"))}</p>` : ""}`
          : `<p class="ds-muted">${esc(ctx.t("vault.search.none"))}</p>`);
      } catch (error) {
        if (error.signin) return location.reload();  // in a handler: the sign-in page
        replace(`<p role="alert">${esc(errorText(ctx, error))}</p>`);
      }
    }
  });
}
