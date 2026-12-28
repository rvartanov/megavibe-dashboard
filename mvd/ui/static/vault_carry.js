// Bringing items over from another password manager, and taking the vault along as an encrypted file
// (ADR 0026): parts of the Vault page. Plain ES module; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { send } from "/static/access.js";
import { eachOf } from "/static/vault_bin.js";
import { itemsFrom } from "/static/vault_csv.js";
import { API, MAKES, fillPassword, makeButtons, needsPasskey } from "/static/vault_step.js";

const WRITE = "security.secret.write";
const EXPORT = ["security.vault.export", "security.secret.read"];
const AT_ONCE = 25;
const LARGEST = 10 * 1024 * 1024;

const lines = `<div class="mvd-route__body"><span class="mvd-item__status" role="status"></span></div>`;

export function carryPart(ctx, may, folders) {
  const { t } = ctx;
  const bring = may(WRITE) && folders.length ? `<details class="mvd-mon-more" data-bring><summary>${esc(t("vault.bring.title"))}</summary>
    <p>${esc(t("vault.bring.intro"))}</p>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.bring.file"))}</span><input class="ds-input" type="file" accept=".csv,text/csv" data-file></label>
    <p role="status" data-said></p>
    <form class="mvd-route-form" hidden><fieldset class="mvd-arrange__fields"><legend data-count></legend>
      <label class="ds-field"><span class="ds-label">${esc(t("vault.bring.all_to"))}</span><select class="ds-select" name="all">${options(folders)}</select></label>
      <ul class="mvd-arrange"></ul>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.bring.go"))}</button><button class="ds-btn" type="button" data-skip>${esc(t("vault.bring.skip"))}</button></div></fieldset>
      ${lines}</form></details>` : "";
  const take = EXPORT.every(may) ? `<details class="mvd-mon-more" data-take><summary>${esc(t("vault.take.title"))}</summary>
    <p>${esc(t("vault.take.intro"))}</p>
    <form class="mvd-route-form"><label class="ds-field"><span class="ds-label">${esc(t("vault.take.passphrase"))}</span>
      <input class="ds-input" name="secret" required minlength="16" maxlength="256" autocomplete="off" autocapitalize="none" spellcheck="false"><span class="ds-hint">${esc(t("vault.take.hint"))}</span></label><div class="mvd-form-actions">${makeButtons(ctx)}</div>
      <label class="ds-check"><input type="checkbox" required> <span>${esc(t("vault.take.kept"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.take.go"))}</button></div>
      <div data-made></div>${lines}</form></details>` : "";
  return bring + take;
}

const options = (folders, chosen) => folders.map((f) => `<option value="${esc(f)}"${f === chosen ? " selected" : ""}>${esc(f)}</option>`).join("");

/** ``page`` as for choosing items (vault_bin.js). */
export function bindCarry(ctx, root, page) {
  const bring = root.querySelector("[data-bring]");
  const take = root.querySelector("[data-take]");
  if (bring) bindBring(ctx, bring, page);
  if (take) bindTake(ctx, take, page);
}

function bindBring(ctx, box, page) {
  const { t } = ctx;
  const file = box.querySelector("[data-file]");
  const said = box.querySelector("[data-said]");
  const form = box.querySelector("form");
  const fields = form.querySelector("fieldset");
  const list = form.querySelector("ul");
  const status = form.querySelector("[role=status]");
  let left = []; // what still waits for the person
  const items = new Map(); // what each row shows: only that is ever added or skipped
  let added = 0;
  const lost = []; // what of the items that were added did not come along
  let round = null; // goes on where the passkey question stopped it
  const changed = () => { round = null; page.clear(); status.textContent = ""; };

  const row = (one) => `<li><label class="ds-check"><input type="checkbox"${one.off ? "" : " checked"} aria-label="${esc(t("vault.select.item", { name: one.name }))}"></label>
    <div class="mvd-bring__item"><label class="ds-field"><span class="ds-label">${esc(t("vault.add.name"))}</span><input class="ds-input" name="name" required maxlength="128" value="${esc(one.name)}" autocomplete="off" autocapitalize="none" spellcheck="false"${one.made ? " disabled" : ""}></label>
    <span class="ds-muted">${esc([t(`vault.kind_of.${one.kind}`), one.user, one.address, one.from && t("vault.bring.was_in", { folder: one.from })].filter(Boolean).join(" · "))}</span>
    <label class="ds-field"><span class="ds-label">${esc(t("vault.move.folder"))}</span><select class="ds-select" name="folder"${one.made ? " disabled" : ""}>${options(page.folders, one.folder)}</select></label></div></li>`;
  const draw = () => {
    const now = left.slice(0, AT_ONCE);
    form.hidden = !left.length;
    form.querySelector("[data-count]").textContent = t("vault.bring.count", { count: now.length, total: left.length });
    list.innerHTML = now.map(row).join("");
    items.clear();
    now.forEach((one, i) => items.set(list.children[i], one));
  };
  const rowOf = (one) => [...items.keys()].find((li) => items.get(li) === one);
  const lostText = (all) => all.length ? t("vault.bring.without", { names: all.join("; ") }) : "";
  // Set aside; when its value is in the vault already, its details are not.
  const drop = (one) => {
    if (one.made) lost.push(`${one.name}: ${detailsOf(one).flatMap(Object.keys).map(called).join(", ")}`);
    settled(one);
  };
  const called = (field) => t(`vault.detail.${field.replace("secret_", "")}`);
  // In the parts that the vault takes or refuses together.
  const detailsOf = (one) => [
    { kind: one.kind, ...(one.user ? { user: one.user } : {}) },
    ...(one.address ? [{ address: one.address }] : []),
    ...(one.notes ? [{ secret_notes: one.notes }] : []),
  ];
  const settled = (one) => {
    left = left.filter((other) => other !== one);
    const li = rowOf(one);
    items.delete(li);
    li.remove();
  };
  // Done with everything in the file: the page again, with what is new in it.
  const next = async (text) => {
    if (!box.isConnected) { // another block drew the page again meanwhile
      page.status([text, left.length ? t("vault.bring.again") : t("vault.bring.throw_away")].filter(Boolean).join(" "));
      return;
    }
    draw();
    if (left.length) {
      status.textContent = text;
      list.querySelector("input")?.focus();
      return;
    }
    await page.redraw([t("vault.bring.done", { count: added }), lostText(lost), t("vault.bring.throw_away")].filter(Boolean).join(" "));
  };

  file.addEventListener("change", async () => {
    changed();
    for (const one of [...items.values()]) if (one.made) drop(one);
    left = [];
    draw();
    const before = lostText(lost);
    said.textContent = before;
    const chosen = file.files[0];
    if (!chosen) return;
    const bytes = chosen.size > LARGEST ? new ArrayBuffer(0) : await chosen.arrayBuffer().catch(() => new ArrayBuffer(0));
    if (file.files[0] !== chosen) return; // another file since
    let found;
    try {
      // Strict: a letter that cannot be read would change a password without a word.
      found = itemsFrom(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
    } catch {
      said.textContent = `${before} ${t("vault.bring.not_utf8")}`.trim();
      return;
    }
    if (!found) {
      said.textContent = `${before} ${t("vault.bring.not_known")}`.trim();
      return;
    }
    left = found.items.map((one) => ({ ...one, folder: form.elements.all.value }));
    said.textContent = [
      before,
      t("vault.bring.found", { count: left.length }),
      found.empty ? t("vault.bring.empty", { count: found.empty }) : "",
      found.broken.length ? t("vault.bring.broken", { rows: found.broken.join(", ") }) : "",
      found.cut ? t("vault.bring.cut", { name: left.at(-1).name }) : "",
      found.other.length ? t("vault.bring.other", { names: found.other.join(", ") }) : "",
    ].filter(Boolean).join(" ");
    draw();
  });

  form.addEventListener("input", (event) => {
    changed();
    const field = event.target;
    if (field.name === "all") {
      for (const one of left) if (!one.made) one.folder = field.value;
      for (const select of list.querySelectorAll("select:enabled")) select.value = field.value;
      return;
    }
    const one = items.get(field.closest("li"));
    if (field.type === "checkbox") one.off = !field.checked;
    else one[field.name] = field.value;
  });
  form.querySelector("[data-skip]").addEventListener("click", () => {
    changed();
    for (const one of [...items.values()]) drop(one);
    next(lostText(lost));
  });

  // First the value, then its details: after a passkey question only what is left to save.
  async function add(one) {
    const place = { folder: one.folder, name: one.name.trim() };
    if (!one.made) {
      await send(ctx, `${API}/secrets`, "PUT", { ...place, secret: one.value, create_only: true });
      one.made = true;
      // It is there under this name: only its details are left.
      for (const field of rowOf(one).querySelectorAll("[name]")) field.disabled = true;
      added += 1;
    }
    const save = (details) => send(ctx, `${API}/secrets/details`, "PUT", { ...place, ...details });
    const refusedOne = (error) => error.status === 400 || error.status === 422;
    const parts = detailsOf(one);
    try {
      await save(Object.assign({}, ...parts));
    } catch (error) {
      // Any other error may pass: the item stays in the list with its details.
      if (!refusedOne(error)) throw error;
      const gone = [];
      for (const part of parts) {
        await save(part).catch((why) => {
          if (!refusedOne(why)) throw why;
          gone.push(...Object.keys(part).map(called));
        });
      }
      if (gone.length) lost.push(`${place.name}: ${gone.join(", ")}`);
    }
    settled(one);
    return {};
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    event.stopPropagation();
    const chosen = [...items.values()].filter((one) => !one.off);
    if (!chosen.length) {
      status.textContent = t("vault.select.none");
      return;
    }
    const doing = eachOf(chosen, add, needsPasskey);
    round = doing;
    page.run(async () => {
      if (round !== doing) return; // something else was chosen since
      fields.disabled = file.disabled = true;
      try {
        const { done, failed } = await doing();
        round = null;
        // What was not ticked stays behind; what was refused stays here, to change.
        for (const one of [...items.values()]) if (one.off) drop(one);
        fields.disabled = file.disabled = false;
        await next([
          t("vault.bring.added", { count: done.length }),
          lostText(lost),
          failed.length ? t("vault.select.some_failed", { count: failed.length, names: failed.map((f) => f.item.name).join(", "), why: page.errorText(failed[0].error) }) : "",
        ].filter(Boolean).join(" "));
      } finally {
        fields.disabled = file.disabled = false;
      }
    }, form);
  });
}

function bindTake(ctx, box, page) {
  const { t } = ctx;
  const form = box.querySelector("form");
  const made = box.querySelector("[data-made]");
  let link = "";
  const clean = () => {
    if (link) URL.revokeObjectURL(link);
    link = "";
    made.innerHTML = "";
  };
  form.addEventListener("input", () => { page.clear(); clean(); });
  for (const button of form.querySelectorAll(MAKES)) {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      fillPassword(form.elements.secret, button);
      form.querySelector("[type=checkbox]").checked = false; // that was about the one before
    });
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    event.stopPropagation();
    clean();
    const passphrase = form.elements.secret.value;
    const go = form.querySelector("[type=submit]");
    page.run(async () => {
      if (form.elements.secret.value !== passphrase) return; // another one since
      go.disabled = true;
      try {
        const found = await send(ctx, `${API}/export`, "POST", { passphrase });
        if (form.elements.secret.value !== passphrase) return;
        const bytes = Uint8Array.from(atob(found.file), (c) => c.charCodeAt(0));
        link = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
        made.innerHTML = `<div class="ds-callout ds-callout--success"><div class="ds-callout__body"><p>${esc([t("vault.take.made", { count: found.items }), found.left_out ? t("vault.take.left_out", { count: found.left_out }) : "", found.unreadable.length ? t("vault.take.unreadable", { names: found.unreadable.map((one) => `${one.folder} / ${one.name}`).join(", ") }) : ""].filter(Boolean).join(" "))}</p></div></div>
          <div class="mvd-form-actions"><a class="ds-btn ds-btn--primary" href="${link}" download="${esc(found.name)}">${esc(t("vault.take.save"))}</a></div>`;
        made.querySelector("a").focus();
      } finally {
        go.disabled = false;
      }
    }, form);
  });
}
