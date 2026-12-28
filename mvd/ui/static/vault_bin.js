// Removing vault items, several at once, and the bin they wait in: parts of the Vault page.
// Plain ES module, no build step; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { confirmPart, optional, send } from "/static/access.js";
import { hourText } from "/static/vault_step.js";

const API = "/api/security";
export const REMOVE = "security.secret.remove";
const MOVE = "security.secret.move";

// How many items one question to the server may have (mvd/security/removing.py).
const AT_ONCE = 200;

const callout = (tone, html) => `<div class="ds-callout ds-callout--${tone}"><div class="ds-callout__body">${html}</div></div>`;
const button = (text, attr, primary = false) => `<button class="ds-btn${primary ? " ds-btn--primary" : ""}" type="button" ${attr}>${esc(text)}</button>`;
const placeOf = (one) => `${one.folder} / ${one.name}`;

// -- choosing items in a folder --------------------------------------------------------------------

export const pickBox = (ctx, name) =>
  `<label class="ds-check mvd-pick" hidden><input type="checkbox" data-pick aria-label="${esc(ctx.t("vault.select.item", { name }))}"></label>`;

export function pickBar(ctx, may) {
  const { t } = ctx;
  if (!may(REMOVE) && !may(MOVE)) return "";
  return `<div class="mvd-picking" data-picking>${button(t("vault.select.start"), "data-pick-start")}
    <div data-pick-tools hidden><div class="mvd-form-actions">
      <label class="ds-check"><input type="checkbox" data-pick-all> <span>${esc(t("vault.select.all"))}</span></label>
      ${may(REMOVE) ? button(t("vault.select.remove"), "data-pick-remove") : ""}
      ${may(MOVE) ? button(t("vault.select.move"), "data-pick-move") : ""}
      ${button(t("vault.select.cancel"), "data-pick-stop")}</div>
      <div class="mvd-route__body"><div data-pick-plan></div><span class="mvd-item__status" role="status"></span></div></div></div>`;
}

export const emptyFolderPart = (ctx, folder, may) => may(REMOVE)
  ? confirmPart(ctx, { label: ctx.t("vault.folder.remove"), named: ctx.t("vault.folder.remove_named", { name: folder }), text: ctx.t("vault.folder.remove_text"), attr: "data-drop-folder" })
  : "";

function useRow(ctx, one) {
  const { t } = ctx;
  const who = one.used.map((u) => t("vault.select.used_by", { name: u.name || t("vault.select.somebody"), when: hourText(ctx, u.at) })).join(", ");
  const facts = [
    who ? t("vault.select.used", { who }) : t("vault.select.not_used"),
    one.old_addresses.length ? t("vault.select.old", { places: one.old_addresses.map(placeOf).join(", ") }) : "",
  ].filter(Boolean).join(" · ");
  return `<li><span><strong>${esc(one.name)}</strong> <span class="ds-muted">${esc(facts)}</span></span></li>`;
}

// One request per item, so each has its own right, approval and line in the log. A passkey that is
// asked for halfway stops the round; the same call goes on where it was. What failed is told.
export function eachOf(items, one, stops) {
  const todo = [...items];
  const done = [];
  const failed = [];
  return async () => {
    while (todo.length) {
      try {
        done.push(await one(todo[0]));
      } catch (error) {
        if (error.signin || stops(error)) throw error;
        failed.push({ item: todo[0], error });
      }
      todo.shift();
    }
    return { done, failed };
  };
}

// `page` has what the Vault page gives: run (one step, with the passkey question at `row`), stops
// (whether an error is that question), errorText, folders to move to, reload (a folder again)
// and refreshBin.
export function bindPicking(ctx, body, folder, page) {
  const { t } = ctx;
  const bar = body.querySelector("[data-picking]");
  const drop = body.querySelector("[data-drop-folder]");
  drop?.addEventListener("click", () => page.run(async () => {
    await ctx.json(`${API}/folders/${folder.split("/").map(encodeURIComponent).join("/")}`, { method: "DELETE" });
    await page.folderGone(folder);
  }));
  if (!bar) return;
  const tools = bar.querySelector("[data-pick-tools]");
  const start = bar.querySelector("[data-pick-start]");
  const all = bar.querySelector("[data-pick-all]");
  const plan = bar.querySelector("[data-pick-plan]");
  const status = bar.querySelector(".mvd-item__status");
  const boxes = [...body.querySelectorAll("[data-pick]")];
  // Raised by every other choice: an answer that comes late is for an old one.
  let choice = 0;
  const picked = () => boxes.filter((b) => b.checked).map((b) => ({ folder, name: b.closest(".mvd-item").dataset.name }));

  const picking = (on) => {
    choice += 1;
    tools.hidden = !on;
    start.hidden = on;
    for (const box of boxes) {
      box.closest(".mvd-pick").hidden = !on;
      if (!on) box.checked = false;
    }
    all.checked = false;
    page.clear();
    plan.innerHTML = "";
    status.textContent = "";
    (on ? all : start).focus();
  };
  start.addEventListener("click", () => picking(true));
  bar.querySelector("[data-pick-stop]").addEventListener("click", () => picking(false));
  // Another choice needs another look.
  const changed = () => {
    choice += 1;
    page.clear();
    plan.innerHTML = "";
    status.textContent = "";
    all.checked = boxes.every((b) => b.checked);
  };
  all.addEventListener("change", () => {
    for (const box of boxes) box.checked = all.checked;
    changed();
  });
  for (const box of boxes) box.addEventListener("change", changed);

  const failedText = ({ failed }) => failed.length
    ? t("vault.select.some_failed", { count: failed.length, names: failed.map((f) => f.item.name).join(", "), why: page.errorText(failed[0].error) })
    : "";
  const some = () => {
    const items = picked();
    if (!items.length) status.textContent = t("vault.select.none");
    return items;
  };

  bar.querySelector("[data-pick-remove]")?.addEventListener("click", () => {
    const items = some();
    if (!items.length) return;
    changed();
    const mine = choice;
    page.run(async () => {
      const found = { items: [], days: 0 };
      for (let i = 0; i < items.length; i += AT_ONCE) {
        const part = await send(ctx, `${API}/secrets/uses`, "POST", { items: items.slice(i, i + AT_ONCE) });
        found.items.push(...part.items);
        found.days = part.days;
      }
      if (mine !== choice) return;
      plan.innerHTML = callout("warning", `<p>${esc(t("vault.select.remove_text", { days: found.days }))}</p>
        <ul class="mvd-role__list">${found.items.map((one) => useRow(ctx, one)).join("")}</ul>
        <div class="mvd-form-actions">${button(t("vault.select.remove_go", { count: items.length }), "data-go", true)}</div>`);
      const go = plan.querySelector("[data-go]");
      go.focus();
      const round = eachOf(items, async (item) => ({ ...item, ...(await send(ctx, `${API}/secrets/remove`, "POST", item)) }), page.stops);
      go.addEventListener("click", () => {
        go.disabled = true;
        page.run(async () => {
          if (mine !== choice) return; // the ticks changed since
          const result = await round();
          await page.reload(folder);
          await page.refreshBin();
          told(result.done, failedText(result));
        }, bar).finally(() => { go.disabled = false; });
      });
    }, bar);
  });

  // The folder is drawn again by now: the answer, with the way back, stands above its items.
  function told(done, failed) {
    const box = document.createElement("div");
    box.setAttribute("role", "status");
    body.prepend(box);
    box.innerHTML = callout(failed ? "warning" : "success", `<p>${esc([done.length ? t("vault.select.removed", { count: done.length }) : "", failed].filter(Boolean).join(" "))}</p>
      ${done.length ? `<div class="mvd-form-actions">${button(t("vault.select.undo"), "data-undo")}</div>` : ""}<div class="mvd-route__body"><span class="mvd-item__status"></span></div>`);
    const undo = box.querySelector("[data-undo]");
    if (!undo) return;
    undo.focus();
    const back = eachOf(done, async (one) => ({ ...one, ...(await send(ctx, `${API}/bin/${encodeURIComponent(one.id)}/restore`, "POST")) }), page.stops);
    undo.addEventListener("click", () => {
      undo.disabled = true;
      page.run(async () => {
        const result = await back();
        await page.reload(folder);
        await page.refreshBin();
        const waits = result.done.filter((one) => !one.restored).map((one) => t("vault.bin.on_its_way", one));
        page.status([t("vault.select.undone", { count: result.done.length - waits.length }), ...waits, failedText(result)].filter(Boolean).join(" "));
      }, box).finally(() => { undo.disabled = false; });
    });
  }

  bar.querySelector("[data-pick-move]")?.addEventListener("click", () => {
    const items = some();
    if (!items.length) return;
    changed();
    const mine = choice;
    const others = page.folders.filter((f) => f !== folder);
    plan.innerHTML = callout("info", `<p>${esc(t("vault.select.move_text"))}</p>
      <label class="ds-field"><span class="ds-label">${esc(t("vault.move.folder"))}</span>
      <select class="ds-select" data-to>${others.map((f) => `<option value="${esc(f)}">${esc(f)}</option>`).join("")}</select></label>
      <div class="mvd-form-actions">${button(t("vault.select.move_go", { count: items.length }), "data-go", true)}</div>`);
    const to = plan.querySelector("[data-to]");
    const go = plan.querySelector("[data-go]");
    to.focus();
    go.disabled = !others.length;
    let round = null;
    to.addEventListener("change", () => { round = null; page.clear(); });
    go.addEventListener("click", () => {
      const target = to.value;
      const doing = round ||= eachOf(items, (item) => send(ctx, `${API}/secrets/move`, "POST", { ...item, to_folder: target, keep_out: true }), page.stops);
      go.disabled = true;
      page.run(async () => {
        if (round !== doing || mine !== choice) return; // another place or other ticks since
        const result = await doing();
        round = null;
        await page.redraw([result.done.length ? t("vault.select.moved", { count: result.done.length, folder: target }) : "", failedText(result)].filter(Boolean).join(" "));
      }, bar).finally(() => { go.disabled = false; });
    });
  });
}

// -- the bin ----------------------------------------------------------------------------------------

export const loadBin = (ctx) => optional(ctx.json(`${API}/bin`), { items: [], days: 0 });

export function binPart(ctx, { items }, open = false) {
  if (!items.length) return "";
  const { t } = ctx;
  const rows = items.map((one) => {
    const name = placeOf(one);
    const dates = { when: formatDateTime(one.removed_at), until: formatDay(one.erase_at) };
    const who = one.asked.map((a) => t("vault.alias.by", { name: a.name || t("vault.alias.someone"), count: a.asks, when: formatDateTime(a.at) })).join("; ");
    return `<li class="mvd-route" data-binned="${esc(one.id)}" data-folder="${esc(one.folder)}" data-name="${esc(one.name)}"><span class="mvd-route__body"><strong>${esc(name)}</strong>
      <span class="ds-muted">${esc(one.removed_by ? t("vault.bin.facts_by", { ...dates, name: one.removed_by }) : t("vault.bin.facts", dates))}</span>
      ${who ? `<span class="ds-callout ds-callout--warning"><span>${esc(t("vault.bin.asked", { who }))}</span></span>` : ""}
      ${one.old_addresses.length ? `<span>${esc(t("vault.bin.old", { places: one.old_addresses.map(placeOf).join(", ") }))}</span>` : ""}
      <span class="mvd-item__status" role="status"></span></span>
      ${one.may_restore ? `<span class="mvd-route__actions"><button class="ds-btn" type="button" data-restore aria-label="${esc(t("vault.bin.restore_named", { name }))}">${esc(t("vault.bin.restore"))}</button></span>` : ""}
      ${one.may_erase ? confirmPart(ctx, { label: t("vault.bin.erase"), named: t("vault.bin.erase_named", { name }), text: t("vault.bin.erase_text"), attr: "data-erase" }) : ""}</li>`;
  }).join("");
  return `<details class="mvd-mon-more"${open ? " open" : ""}><summary>${esc(t("vault.bin.title", { count: items.length }))}</summary>
    <p>${esc(t("vault.bin.intro"))}</p><ul class="mvd-routes">${rows}</ul></details>`;
}

export function bindBin(ctx, box, page) {
  const { t } = ctx;
  for (const row of box.querySelectorAll("[data-binned]")) {
    const url = `${API}/bin/${encodeURIComponent(row.dataset.binned)}`;
    const { folder, name } = row.dataset;
    row.querySelector("[data-restore]")?.addEventListener("click", () => page.run(async () => {
      let restored;
      try {
        ({ restored } = await send(ctx, `${url}/restore`, "POST"));
      } catch (error) {
        if (error.detail?.code !== "value_gone") throw error;
        await page.refreshBin(); // it left the bin, and its row with it
        return page.status(page.errorText(error));
      }
      await page.redraw(t(restored ? "vault.bin.restored" : "vault.bin.on_its_way", { name, folder }));
    }, row));
    row.querySelector("[data-erase]")?.addEventListener("click", () => page.run(async () => {
      await ctx.json(url, { method: "DELETE" });
      await page.refreshBin();
      page.status(t("vault.bin.erased", { name }));
    }, row));
  }
}
