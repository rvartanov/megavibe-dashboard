// Drop boxes (ADR 0020 section F): leave files for someone else, one way. Who sends sees only a
// receipt; who receives sees the deliveries and fetches the files. What the caller may do is
// the server's answer (``may``). Names, notes and titles are someone else's data: every
// interpolation goes through esc(), every text through ctx.t. Plain ES module, no build step.
import { bindFiles, bindPicker, fileErrorText, fileList, filePicker, loadLimits, sizeText } from "/static/files.js";
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { addPanel, bindAddPanels } from "/static/add_panel.js";

const API = "/api/files/boxes";
const PAGE = "#/dropboxes";
const PATTERN = "[a-z0-9_\\-]{1,40}";

const boxFromHash = () => new URLSearchParams(location.hash.split("?")[1] || "").get("b") || "";
const address = (name) => `${API}/${encodeURIComponent(name)}`;
const names = (text) => String(text || "").split(",").map((n) => n.trim()).filter(Boolean);

function errorText(ctx, error, about) {
  if (error.status === 202) return ctx.t("files.error.waits");
  const known = fileErrorText(ctx, error);
  if (known) return known;
  if (error.status === 403) return ctx.t("dropbox.error.forbidden");
  return ctx.t(error.status === 409 || error.status === 400 ? about : "files.error.failed");
}

const field = (label, input, hint = "") => `<label class="ds-field"><span class="ds-label">${esc(label)}</span>${input}
  ${hint ? `<span class="ds-hint">${esc(hint)}</span>` : ""}</label>`;

function settingsFields(ctx, box) {
  const { t } = ctx;
  return `${field(t("dropbox.field.title"), `<input class="ds-input" name="title" maxlength="100" required value="${esc(box?.title || "")}">`)}
    ${field(t("dropbox.field.about"), `<input class="ds-input" name="about" maxlength="500" value="${esc(box?.about || "")}">`, t("dropbox.field.about_hint"))}
    ${field(t("dropbox.field.receivers"), `<input class="ds-input" name="receivers" required value="${esc((box?.receivers || []).join(", "))}">`, t("dropbox.field.receivers_hint"))}`;
}

async function showList(ctx) {
  const { main, t, json } = ctx;
  const { boxes, may_add: mayAdd } = await json(API);
  if (boxFromHash()) return;
  const row = (b) => `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <a href="${PAGE}?b=${encodeURIComponent(b.name)}"><strong>${esc(b.title)}</strong></a>
    ${b.about ? `<span>${esc(b.about)}</span>` : ""}
    ${b.closed ? `<span class="ds-muted">${esc(t("dropbox.closed"))}</span>` : ""}</span></li>`;
  main.innerHTML = `<h1>${esc(t("domain.files"))}</h1><p>${esc(t("dropbox.intro"))}</p>
    ${mayAdd ? addPanel({ id: "dropbox-new", label: t("dropbox.new"), body: `<form class="mvd-route-form ds-card" data-new>
      ${field(t("dropbox.field.name"), `<input class="ds-input" name="name" maxlength="40" pattern="${PATTERN}" autocapitalize="none" autocomplete="off" spellcheck="false" required>`, t("dropbox.field.name_hint"))}
      ${settingsFields(ctx)}
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("dropbox.add"))}</button></div>
      <p role="status"></p></form>` }) : ""}
    ${boxes.length ? `<ul class="mvd-routes">${boxes.map(row).join("")}</ul>` : `<p class="ds-muted">${esc(t(mayAdd ? "dropbox.none_add" : "dropbox.none"))}</p>`}`;
  bindAddPanels(main);
  const form = main.querySelector("[data-new]");
  submit(ctx, form, async (given) => {
    const body = { name: given.name, title: given.title, about: given.about, receivers: names(given.receivers) };
    await json(API, { method: "POST", body: JSON.stringify(body) });
    location.hash = `${PAGE}?b=${encodeURIComponent(given.name)}`;
  }, "dropbox.error.settings");
}

// One submit at a time; what went wrong is said in the form, and the input stays.
function submit(ctx, form, work, about) {
  form?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("[type=submit]");
    const status = form.querySelector("[role=status]");
    if (button.disabled) return;
    button.disabled = true;
    status.textContent = "";
    try {
      await work(Object.fromEntries(new FormData(form)));
    } catch (error) {
      if (error.signin) return ctx.signin();
      status.textContent = errorText(ctx, error, about);
    } finally {
      button.disabled = false;
    }
  });
}

function receiptRow(ctx, r) {
  const state = r.fetched_at ? ctx.t("dropbox.fetched_at", { at: formatDateTime(r.fetched_at) }) : ctx.t("dropbox.not_fetched");
  return `<li class="mvd-route"><span class="mvd-route__body"><strong>${esc(formatDateTime(r.created_at))}</strong>
    <span class="ds-muted">${esc(ctx.t("dropbox.receipt", { count: r.files, size: sizeText(r.size) }))}</span>
    <span>${esc(state)}</span></span></li>`;
}

function deliveryRow(ctx, d) {
  const { t } = ctx;
  const state = d.emptied_at ? t("dropbox.emptied") : d.fetched_at ? t("dropbox.fetched_at", { at: formatDateTime(d.fetched_at) }) : t("dropbox.new_here");
  return `<li class="ds-card mvd-route"><span class="mvd-route__body">
    <strong>${esc(t("dropbox.from", { name: d.from_name }))}</strong>
    <span class="ds-muted">${esc(formatDateTime(d.created_at))}</span>
    ${d.note ? `<span>${esc(d.note)}</span>` : ""}
    ${fileList(ctx, d.files, false)}<span class="ds-muted">${esc(state)}</span></span></li>`;
}

async function showBox(ctx, name, done = "") {
  const { main, t, json } = ctx;
  const back = `<p><a href="${PAGE}">${esc(t("dropbox.back"))}</a></p>`;
  let found;
  let limits;
  try {
    [found, limits] = await Promise.all([json(address(name)), loadLimits(ctx)]);
  } catch (error) {
    if (error.signin || error.status !== 404) throw error;
    main.innerHTML = `${back}<h1>${esc(t("domain.files"))}</h1><p class="ds-callout ds-callout--info">${esc(t("dropbox.unknown"))}</p>`;
    return;
  }
  if (boxFromHash() !== name) return;
  const { box, receipts = [], deliveries } = found;
  const may = new Set(box.may);
  const send = may.has("send") && !box.closed && limits ? `<form class="mvd-route-form" data-send>
      ${filePicker(ctx, limits, "dropbox.add_hint")}
      ${field(t("dropbox.field.note"), `<textarea class="ds-textarea" name="note" rows="2" maxlength="1000"></textarea>`)}
      <p class="ds-muted">${esc(t("dropbox.one_way"))}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("dropbox.send"))}</button></div>
      <p role="status"></p></form>` : "";
  const off = may.has("send") && !limits ? `<p class="ds-callout ds-callout--info">${esc(t("files.error.off"))}</p>` : "";
  main.innerHTML = `${back}<h1>${esc(box.title)}</h1>
    ${box.about ? `<p>${esc(box.about)}</p>` : ""}
    <p class="ds-muted">${esc(t("dropbox.goes_to", { names: box.receivers.join(", ") }))}</p>
    ${box.closed ? `<p class="ds-callout ds-callout--info">${esc(t("dropbox.closed"))}</p>` : ""}
    <p id="dropbox-status" role="status">${esc(done)}</p>${off}${send}
    ${deliveries ? `<section class="mvd-mon-section" aria-labelledby="dropbox-in"><h2 id="dropbox-in">${esc(t("dropbox.deliveries"))}</h2>
      ${deliveries.length ? `<p class="ds-muted">${esc(t("dropbox.keeps"))}</p><ul class="mvd-routes">${deliveries.map((d) => deliveryRow(ctx, d)).join("")}</ul>` : `<p class="ds-muted">${esc(t("dropbox.empty"))}</p>`}</section>` : ""}
    ${receipts.length ? `<section class="mvd-mon-section" aria-labelledby="dropbox-out"><h2 id="dropbox-out">${esc(t("dropbox.receipts"))}</h2>
      <ul class="mvd-routes">${receipts.map((r) => receiptRow(ctx, r)).join("")}</ul></section>` : ""}
    ${may.has("manage") ? `<details class="mvd-mon-more"><summary>${esc(t("dropbox.change"))}</summary>
      <form class="mvd-route-form" data-change>${settingsFields(ctx, box)}
      <label class="ds-check"><input type="checkbox" name="closed"${box.closed ? " checked" : ""}> <span>${esc(t("dropbox.field.closed"))}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn" type="submit">${esc(t("dropbox.save"))}</button></div>
      <p role="status"></p></form></details>` : ""}`;
  bindFiles(ctx, main, (text) => { main.querySelector("#dropbox-status").textContent = text; });
  const form = main.querySelector("[data-send]");
  if (form) {
    const picker = bindPicker(ctx, form, limits, form.elements.note);
    submit(ctx, form, async (given) => {
      const files = await picker.ids();
      if (!files.length) throw Object.assign(new Error("empty"), { status: 400 });
      await json(`${address(name)}/deliveries`, { method: "POST", body: JSON.stringify({ files, note: given.note }) });
      await showBox(ctx, name, t("dropbox.sent"));
    }, "dropbox.error.send");
  }
  submit(ctx, main.querySelector("[data-change]"), async (given) => {
    const body = { title: given.title, about: given.about, closed: given.closed === "on" };
    // Left as they were they are not checked again, so a box can still be closed.
    const receivers = names(given.receivers);
    if (receivers.join() !== box.receivers.join()) body.receivers = receivers;
    await json(address(name), { method: "PATCH", body: JSON.stringify(body) });
    await showBox(ctx, name, t("dropbox.saved"));
  }, "dropbox.error.settings");
}

export async function showDropboxes(ctx) {
  const name = boxFromHash();
  return name ? showBox(ctx, name) : showList(ctx);
}
