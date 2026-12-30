// One item of the vault on a page of its own (#/vault?folder=F&item=N, ADR 0026): what it is,
// its value and notes, who used it, who can reach it, and moving or removing it. The value and the
// notes show after a tap only and hide again. Plain ES module; every text goes through ctx.t and esc().
import { esc } from "/static/ds/js/nav.js";
import { moveTo } from "/static/leave.js";
import { formatDateTime, formatDay } from "/static/ds/js/i18n.js";
import { confirmPart, quietIcon, rights } from "/static/access.js";
import { addRolePart, bindAddRole, bindMove, loadReach, loadRoles, moveForm, reachPart } from "/static/vault_reach.js";
import { REMOVE } from "/static/vault_bin.js";
import { API, HIDE_AFTER_MS, MAKES, bindFields, changedFields, confirmTop, copyStep, copyText, detailFields, errorText, fillPassword, hourText, itemLink, makeButtons, notice, passkeyStep, refused, visits } from "/static/vault_step.js";

const NAMES = "security.folder.read";
const post = (ctx, url, body) => ctx.json(url, { method: "POST", body: JSON.stringify(body) });
const button = (text, attr, named = "", primary = false) => `<button class="ds-btn${primary ? " ds-btn--primary" : ""}" type="button" ${attr}${named ? ` aria-label="${esc(named)}"` : ""}>${esc(text)}</button>`;
const block = (title, attr) => `<details class="mvd-mon-more" ${attr}><summary>${esc(title)}</summary><div aria-live="polite"></div></details>`;

// A site may be opened from here; anything else is only text.
const addressPart = (address) => /^https?:\/\//i.test(address)
  ? `<a href="${esc(address)}" target="_blank" rel="noopener noreferrer">${esc(address)}</a>` : esc(address);

function expiresPart(ctx, day) {
  const today = new Date().toLocaleDateString("sv");  // YYYY-MM-DD, here
  return `${esc(formatDay(day, "UTC"))}${day < today ? ` <strong>${esc(ctx.t("vault.item.ended"))}</strong>` : ""}`;
}

function factsPart(ctx, facts) {
  const { t } = ctx;
  const row = (label, html, copy = "") => `<div class="mvd-fact"><dt>${esc(label)}</dt><dd>${html}${copy}</dd></div>`;
  const folder = `<a href="#/vault?folder=${esc(encodeURIComponent(facts.folder))}">${esc(facts.folder.split("/").join(" / "))}</a>`;
  return [
    facts.user ? row(t("vault.detail.user"), `<span class="mvd-fact__text">${esc(facts.user)}</span>`, button(t("vault.copy"), "data-copy-user", `${t("vault.copy")}: ${t("vault.detail.user")}`)) : "",
    facts.address ? row(t("vault.detail.address"), `<span class="mvd-fact__text">${addressPart(facts.address)}</span>`) : "",
    facts.about ? row(t("vault.detail.about"), esc(facts.about)) : "",
    facts.expires ? row(t("vault.detail.expires"), expiresPart(ctx, facts.expires)) : "",
    row(t("vault.folder"), folder),
  ].join("");
}

// Since when the value is there. It comes from the audit log, after the page itself.
function sincePart(ctx, one, kind) {
  const { t } = ctx;
  const when = formatDay(one.since);
  const old = one.old && kind !== "note" ? ` <strong>${esc(t("vault.item.unchanged"))}</strong>` : "";
  return `<div class="mvd-fact" data-since><dt>${esc(t("vault.item.since"))}</dt><dd>${esc(one.exact ? when : t("vault.item.or_earlier", { when }))}${old}</dd></div>`;
}

// Whether something still depends on it, without a tap: the program that read it last. MVD keeps
// the hour, so of several in that hour none is known to be the last.
function lastPart(ctx, used) {
  const { t } = ctx;
  const names = used.filter((one) => one.at === used[0].at).map((one) => one.name || t("vault.select.somebody"));
  const text = names.length ? t("vault.select.used_by", { name: names.join(", "), when: hourText(ctx, used[0].at) }) : t("vault.item.not_used");
  return `<div class="mvd-fact" data-last><dt>${esc(t("vault.item.last"))}</dt><dd>${esc(text)}</dd></div>`;
}

// A value or the notes: hidden until asked for. `part` is value or notes.
const secretPart = (ctx, part, label, copy) => {
  const { t } = ctx;
  return `<section class="mvd-item__secret" data-part="${part}" aria-label="${esc(label)}"><h2>${esc(label)}</h2>
    <span class="mvd-item__status" role="status"></span>
    <textarea class="ds-input mvd-reveal__value" readonly rows="2" hidden autocomplete="off" spellcheck="false" aria-label="${esc(label)}"></textarea>
    <div class="mvd-form-actions">${copy ? button(t("vault.copy"), "data-copy", `${t("vault.copy")}: ${label}`, true) : ""}${button(t("vault.show"), "data-show", `${t("vault.show")}: ${label}`)}</div></section>`;
};

const usedPart = (ctx, one) => {
  const { t } = ctx;
  const text = { true: "vault.replace.has_new", false: "vault.replace.has_old" };
  const used = one?.used || [];
  const lines = used.map((u) => `<li>${esc(t(text[u.new] || "vault.select.used_by", { name: u.name || t("vault.select.somebody"), when: hourText(ctx, u.at) }))}</li>`);
  const waiting = used.filter((u) => u.new === false).length;
  const after = one?.replaced ? `<p>${esc(t("vault.replace.when", { when: formatDateTime(one.replaced) }))} ${used.length ? esc(t(waiting ? "vault.replace.waiting" : "vault.replace.all_new", { count: waiting })) : ""}</p>` : "";
  const old = (one?.old_addresses || []).map((o) => `${o.folder} / ${o.name}`).join(", ");
  return `${after}${lines.length ? `<ul>${lines.join("")}</ul>` : `<p class="ds-muted">${esc(t("vault.item.not_used"))}</p>`}${old ? `<p>${esc(t("vault.item.old", { places: old }))}</p>` : ""}`;
};

function versionsPart(ctx, versions, may) {
  const { t } = ctx;
  const row = (one) => {
    const when = formatDateTime(one.replaced_at);
    const label = t("vault.version.of", { when });
    return `<li class="mvd-item__secret" data-version="${esc(one.id)}"><span>${esc(t("vault.version.facts", { when, until: formatDay(one.until) }))}</span>
      <span class="mvd-item__status" role="status"></span>
      <textarea class="ds-input mvd-reveal__value" readonly rows="2" hidden autocomplete="off" spellcheck="false" aria-label="${esc(label)}"></textarea>
      ${may("security.secret.read") ? `<div class="mvd-form-actions">${button(t("vault.show"), "data-show", `${t("vault.show")}: ${label}`)}</div>` : ""}
      ${may("security.secret.write") ? confirmPart(ctx, { label: t("vault.version.restore"), named: `${t("vault.version.restore")}: ${label}`, text: t("vault.version.restore_text"), attr: "data-restore" }) : ""}
      ${may("security.secret.erase") ? confirmPart(ctx, { label: t("vault.version.erase"), named: `${t("vault.version.erase")}: ${label}`, text: t("vault.version.erase_text"), attr: "data-erase-version" }) : ""}</li>`;
  };
  return `<p>${esc(t(versions.length ? "vault.version.intro" : "vault.version.none"))}</p>${versions.length ? `<ul class="mvd-versions">${versions.map(row).join("")}</ul>` : ""}`;
}

// Replacing a value, in the order that keeps everything working. MVD ticks off the programs itself,
// under "Used by"; where a person filled it in, only people know.
function replaceForm(ctx, facts) {
  const { t } = ctx;
  const field = `<label class="ds-field"><span class="ds-label">${esc(t("vault.new_value"))}</span>
      <textarea class="ds-input mvd-secret-input" name="secret" required maxlength="65536" rows="3" autocomplete="off" autocapitalize="none" spellcheck="false"></textarea></label>`;
  const save = `<span class="mvd-item__status" role="status"></span>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.save"))}</button>${button(t("vault.cancel"), "data-cancel")}</div>`;
  const open = '<form class="mvd-route-form ds-card" data-form="new-value" hidden>';
  if (facts.kind === "note") return `${open}${field}${save}</form>`;
  const site = facts.address ? ` ${addressPart(facts.address)}` : "";
  return `${open}<ol class="mvd-replace">
    <li><strong>${esc(t("vault.replace.who"))}</strong><div data-who aria-live="polite"></div><p>${esc(t(facts.notes ? "vault.replace.by_hand_notes" : "vault.replace.by_hand"))}</p></li>
    <li><strong>${esc(t("vault.replace.make"))}</strong>${field}<div class="mvd-form-actions">${makeButtons(ctx)}${button(t("vault.copy"), "data-copy-new", `${t("vault.copy")}: ${t("vault.new_value")}`)}</div></li>
    <li><strong>${esc(t("vault.replace.set"))}</strong>${site}<p>${esc(t("vault.replace.set_text"))}</p></li>
    <li><strong>${esc(t("vault.replace.save"))}</strong><p>${esc(t("vault.replace.save_text"))}</p>${save}</li></ol></form>`;
}

/** The item in the address of this page, or null. */
export function itemFromHash() {
  const query = new URLSearchParams(location.hash.split("?")[1] || "");
  return query.get("folder") && query.get("item") ? { folder: query.get("folder"), name: query.get("item") } : null;
}

export async function showItem(ctx, ref, said = "") {
  const { t } = ctx;
  // An answer that comes after the person went to another page changes nothing there.
  const here = location.hash;
  const visit = visits;
  const left = () => location.hash !== here || visit !== visits;
  await Promise.all(["bot", "key-round", "shield", "user-round"].map(ctx.loadIcon));
  const back = `<p><a href="#/vault">${esc(t("vault.item.back"))}</a></p>`;
  let facts;
  let damaged = false;
  try {
    facts = await post(ctx, `${API}/secrets/details`, ref);
  } catch (error) {
    if (error.signin) throw error;
    if (left()) return;
    // Details that cannot be read never keep a person from the value, or from new details.
    damaged = error.status === 503;
    if (damaged) facts = { ...ref, notes: true };
    else ctx.main.innerHTML = `${back}<h1>${esc(ref.name)}</h1><p class="ds-callout ds-callout--danger" role="alert">${esc(errorText(ctx, error))}</p>`;
    if (!damaged) return;
  }
  if (left()) return;
  const place = { folder: facts.folder, name: facts.name };
  // Asked for at its old address: the page goes on at the one it has now.
  if (place.folder !== ref.folder || place.name !== ref.name) return void moveTo(itemLink(place.folder, place.name));
  const { me, may } = await rights(ctx);
  if (left()) return;
  const secretLabel = t(facts.kind === "login" ? "vault.item.password" : "vault.add.value");
  ctx.main.innerHTML = `<div class="mvd-vault mvd-vault-item">${back}
    <h1>${quietIcon(ctx, "key-round", t("vault.item"))} ${esc(place.name)}</h1>
    ${facts.kind ? `<p class="ds-muted">${esc(t(`vault.kind_of.${facts.kind}`))}</p>` : ""}
    <p id="vault-status" role="status" tabindex="-1">${esc(said)}</p>${confirmTop(ctx)}
    ${damaged ? `<p class="ds-callout ds-callout--warning">${esc(t("vault.item.damaged"))}</p>` : ""}
    ${secretPart(ctx, "value", secretLabel, true)}
    <dl class="mvd-facts">${factsPart(ctx, facts)}</dl>
    ${facts.notes ? secretPart(ctx, "notes", t("vault.detail.notes"), false) : ""}
    ${may("security.secret.write") ? `<div class="mvd-form-actions">${button(t("vault.item.new_value"), 'data-open="new-value"')}${button(t("vault.item.change"), 'data-open="details"')}</div>
    ${replaceForm(ctx, facts)}
    <form class="mvd-route-form ds-card" data-form="details" hidden>${detailFields(ctx, facts)}
      <label class="ds-field"><span class="ds-label">${esc(t(facts.notes ? "vault.item.notes_new" : "vault.detail.notes"))}</span>
      <textarea class="ds-input" name="notes" maxlength="8000" rows="3" autocomplete="off" spellcheck="false"></textarea><span class="ds-hint">${esc(t(facts.notes ? "vault.item.notes_keep" : "vault.detail.notes_hint"))}</span></label>
      ${facts.notes ? `<label class="ds-check"><input type="checkbox" name="clear"> <span>${esc(t("vault.item.notes_clear"))}</span></label>` : ""}
      <span class="mvd-item__status" role="status"></span>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("vault.save"))}</button>${button(t("vault.cancel"), "data-cancel")}</div></form>` : ""}
    ${block(t("vault.item.used"), "data-used")}
    ${block(t("vault.version.title"), "data-versions")}
    ${may("core.role.read") ? block(t("vault.reach.item"), "data-reach") : ""}
    ${may("security.secret.move") ? block(t("vault.move.title"), "data-move-box") : ""}
    ${may(REMOVE) ? `<div data-remove-box>${confirmPart(ctx, { label: t("vault.item.remove"), named: `${t("vault.item.remove")}: ${place.name}`, text: t("vault.item.remove_text"), attr: "data-remove" })}<span class="mvd-item__status" role="status"></span></div>` : ""}</div>`;
  const root = ctx.main.querySelector(".mvd-vault-item");
  const status = (text) => { root.querySelector("#vault-status").textContent = text; };
  // A row here is the part of the page the step belongs to.
  const say = (row, text) => { (row?.querySelector(".mvd-item__status") || root.querySelector("#vault-status")).textContent = text; };
  const step = passkeyStep(ctx, root, { say, under: (row) => row });
  if (said) root.querySelector("#vault-status").focus();  // the page was drawn again
  // Said late or not at all: the item can be used without it.
  post(ctx, `${API}/secrets/uses`, { items: [place], replaced: true }).then(({ items }) => {
    const list = root.querySelector(".mvd-facts");
    if (!items[0] || !list) return;
    if (items[0].since) list.insertAdjacentHTML("beforeend", sincePart(ctx, items[0], facts.kind));
    if (facts.kind !== "note") list.insertAdjacentHTML("beforeend", lastPart(ctx, items[0].used));
  }).catch(() => null);
  const again = (text) => (left() ? null : showItem(ctx, place, text));

  // Show, and hide again after a minute: the value, the notes or an earlier value.
  function bindShow(part, read) {
    const field = part.querySelector("textarea");
    const show = part.querySelector("[data-show]");
    if (!show) return;
    const label = field.getAttribute("aria-label");
    let timer = null;
    let asking = false;
    const hide = () => {
      clearTimeout(timer);
      field.value = "";
      field.hidden = true;
      say(part, "");
      show.textContent = t("vault.show");
      show.setAttribute("aria-label", `${t("vault.show")}: ${label}`);
    };
    show.addEventListener("click", async () => {
      if (asking) return;
      if (!field.hidden) return hide();
      asking = true;
      await step.run(async () => {
        const text = await read();
        clearTimeout(timer);
        field.value = text;
        field.rows = Math.min(12, Math.max(2, text.split("\n").length));
        field.hidden = false;
        show.textContent = t("vault.hide");
        show.setAttribute("aria-label", `${t("vault.hide")}: ${label}`);
        say(part, t("vault.item.shown"));
        timer = setTimeout(hide, HIDE_AFTER_MS);
      }, null, part);
      asking = false;
    });
  }
  for (const part of root.querySelectorAll("[data-part]")) {
    const what = part.dataset.part;
    const read = async () => (await post(ctx, `${API}/secrets/${what === "notes" ? "notes" : "read"}`, place))[what];
    bindShow(part, read);
    part.querySelector("[data-copy]")?.addEventListener("click", () => step.run(() => copyStep(ctx, read, (text) => say(part, text)), null, part));
  }
  root.querySelector("[data-copy-user]")?.addEventListener("click", async () => {
    try {
      await copyText(facts.user);
      status(t("vault.copied"));
    } catch {
      status(t("vault.item.copy_failed"));
    }
  });

  const form = (name) => root.querySelector(`[data-form="${name}"]`);
  const close = (one) => {
    if (step.waitsFor(one)) step.drop();
    one.reset();
    say(one, "");
    one.hidden = true;
    if (one.elements.kind) one.elements.kind.dispatchEvent(new Event("change"));
  };
  for (const open of root.querySelectorAll("[data-open]")) {
    open.addEventListener("click", async () => {
      const one = form(open.dataset.open);
      one.hidden = false;
      one.querySelector("select, textarea").focus();
      const who = one.querySelector("[data-who]");
      if (!who) return;
      try {
        const { items } = await post(ctx, `${API}/secrets/uses`, { items: [place] });
        who.innerHTML = usedPart(ctx, items[0]);
      } catch (error) {
        if (error.signin) return; // the sign-in page is there already
        who.innerHTML = `<p>${esc(errorText(ctx, error))}</p>`;
      }
    });
  }
  for (const cancel of root.querySelectorAll("[data-cancel]")) {
    cancel.addEventListener("click", () => {
      const one = cancel.closest("form");
      close(one);
      root.querySelector(`[data-open="${one.dataset.form}"]`).focus();
    });
  }
  if (form("details")) {
    bindFields(form("details"));
    for (const one of root.querySelectorAll(MAKES)) {
      one.addEventListener("click", () => {
        fillPassword(form("new-value").elements.secret, one);
        say(form("new-value"), t("vault.made"));
      });
    }
    root.querySelector("[data-copy-new]")?.addEventListener("click", async () => {
      const { value } = form("new-value").elements.secret;
      if (!value) return say(form("new-value"), t("vault.replace.empty"));
      try {
        await copyText(value);
        say(form("new-value"), t("vault.copied"));
      } catch {
        say(form("new-value"), t("vault.replace.copy_failed"));
      }
    });
    form("new-value").addEventListener("submit", (event) => {
      event.preventDefault();
      const one = event.target;
      step.run(async () => {
        const body = { ...place, secret: one.elements.secret.value };
        await ctx.json(`${API}/secrets`, { method: "PUT", body: JSON.stringify(body) });
        await again(t(facts.kind === "note" ? "vault.saved" : "vault.replace.done", { name: place.name }));
        // Who still has the old one shows at once.
        const used = left() ? null : ctx.main.querySelector(".mvd-vault-item [data-used]");
        if (used) used.open = true;
      }, one, one);
    });
    form("details").addEventListener("submit", (event) => {
      event.preventDefault();
      const one = event.target;
      step.run(async () => {
        const body = changedFields(one, facts);
        if (one.elements.clear?.checked) body.secret_notes = "";
        else if (one.elements.notes.value) body.secret_notes = one.elements.notes.value;
        if (!Object.keys(body).length) return close(one);
        try {
          await ctx.json(`${API}/secrets/details`, { method: "PUT", body: JSON.stringify({ ...place, ...body }) });
        } catch (error) {
          if (error.status !== 400) throw error;
          say(one, refused(ctx, one, error));
          return;
        }
        await again(t("vault.saved", { name: place.name }));
      }, one, one);
    });
  }

  const onOpen = (selector, fill) => root.querySelector(selector)?.addEventListener("toggle", async (event) => {
    if (!event.target.open || event.target !== event.currentTarget) return;
    const box = event.target.querySelector("div");
    try {
      await fill(box);
    } catch (error) {
      if (error.signin) return; // the sign-in page is there already
      box.innerHTML = `<p role="alert">${esc(errorText(ctx, error))}</p>`;
    }
  });
  onOpen("[data-used]", async (box) => {
    const { items } = await post(ctx, `${API}/secrets/uses`, { items: [place], replaced: true });
    box.innerHTML = usedPart(ctx, items[0]);
  });
  onOpen("[data-versions]", async (box) => {
    const { versions } = await post(ctx, `${API}/secrets/versions`, place);
    // Drawn again with the passkey question still in it: the question goes back to the top first.
    if (box.contains(step.box)) step.drop();
    box.innerHTML = versionsPart(ctx, versions, may);
    for (const row of box.querySelectorAll("[data-version]")) {
      const one = { ...place, id: row.dataset.version };
      bindShow(row, async () => (await post(ctx, `${API}/secrets/versions/read`, one)).value);
      row.querySelector("[data-restore]")?.addEventListener("click", () => step.run(async () => {
        await post(ctx, `${API}/secrets/versions/restore`, one);
        await again(t("vault.version.restored"));
      }, null, row));
      row.querySelector("[data-erase-version]")?.addEventListener("click", () => step.run(async () => {
        await post(ctx, `${API}/secrets/versions/erase`, one);
        await again(t("vault.version.erased"));
      }, null, row));
    }
  });
  onOpen("[data-reach]", (box) => fillReach(box));
  async function fillReach(box, said = "") {
    const [reach, roles] = await Promise.all([loadReach(ctx, place), may("core.grant.manage") ? loadRoles(ctx, me) : []]);
    if (box.contains(step.box)) step.drop();
    box.innerHTML = `${reachPart(ctx, reach)}${addRolePart(ctx, roles, reach)}<span class="mvd-item__status" role="status">${esc(said)}</span>`;
    bindAddRole(ctx, box, place, (what, one) => step.run(what, one, one), (text) => fillReach(box, text));
  }
  onOpen("[data-move-box]", async (box) => {
    const answer = may(NAMES) ? await ctx.json(`${API}/folders`) : { folders: [place.folder], reserved: [] };
    box.innerHTML = moveForm(ctx, place.folder, place.name, answer.folders.filter((f) => !answer.reserved.includes(f)));
    bindMove(ctx, box, place, (what, one) => step.run(what, one, one), async (to) => {
      if (left()) return;
      const now = { folder: to.to_folder, name: to.to_name };
      history.replaceState(history.state, "", itemLink(now.folder, now.name));
      await showItem(ctx, now, t("vault.move.done", { name: place.name, place: `${now.folder} / ${now.name}` }));
    });
  });
  root.querySelector("[data-remove]")?.addEventListener("click", () => step.run(async () => {
    await post(ctx, `${API}/secrets/remove`, place);
    if (left()) return;
    notice.text = t("vault.item.removed", { name: place.name });
    location.hash = "#/vault";
  }, null, root.querySelector("[data-remove-box]")));
}
