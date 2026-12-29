// Files with a message or a task (ADR 0020): showing them, removing one's own, and picking new
// ones. A picked file goes up at once as a draft that only you can read; sending the message
// attaches it. Names are someone else's data: every interpolation goes through esc().
// Plain ES module, no build step.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime, formatNumber } from "/static/ds/js/i18n.js";

const FILES = "/api/core/files";
const KB = 1024;
const MB = KB * KB;
const ERRORS = ["file", "thing", "owner", "total", "disk", "drafts", "busy", "off", "gone", "damaged"];

export const fileAddress = (id) => `${FILES}/${encodeURIComponent(id)}`;

const language = () => document.documentElement.lang || "en";

export function sizeText(bytes, locale = language()) {
  const [value, unit] = bytes >= MB ? [bytes / MB, "MB"] : [Math.max(bytes / KB, bytes ? 1 : 0), "kB"];
  return `${formatNumber(locale, value, { maximumFractionDigits: unit === "MB" && value < 10 ? 1 : 0 })} ${unit}`;
}

// What went wrong with a file, or an empty text when the error is about something else.
export function fileErrorText(ctx, error) {
  const { code, limit } = error?.detail || {};
  return ERRORS.includes(code) ? ctx.t(`files.error.${code}`, { limit }) : "";
}

function fileRow(ctx, file, pictures) {
  const { t } = ctx;
  if (file.removed_at) return `<li class="ds-muted">${esc(t(file.removed_by ? "files.removed" : "files.expired", { name: file.removed_by, at: formatDateTime(file.removed_at) }))}</li>`;
  const address = esc(fileAddress(file.id));
  const picture = file.image && pictures ? `<img class="mvd-file__picture" src="${address}" alt="" loading="lazy">` : "";
  const remove = file.can_remove
    ? `<button class="ds-btn" type="button" data-file-remove="${esc(file.id)}" aria-label="${esc(t("files.remove_named", { name: file.name }))}">${esc(t("files.remove"))}</button>` : "";
  return `<li class="mvd-file">${picture}<span class="mvd-file__name"><a href="${address}" download="${esc(file.name)}">${esc(file.name)}</a>
    <span class="ds-muted">${esc(sizeText(file.size))}</span></span>${remove}</li>`;
}

// ``pictures`` off: only names, where showing a picture would count as fetching it.
export function fileList(ctx, files, pictures = true) {
  if (!files?.length) return "";
  // MVD does not scan files, and says so next to a download from someone else.
  const unknown = files.some((f) => !f.removed_at && !f.mine && !f.image);
  return `<ul class="mvd-files" aria-label="${esc(ctx.t("files.title"))}">${files.map((f) => fileRow(ctx, f, pictures)).join("")}</ul>
    ${unknown ? `<p class="ds-muted mvd-files__note">${esc(ctx.t("files.not_scanned"))}</p>` : ""}`;
}

// Removing cannot be undone: the first press asks, the second removes. Only this line changes,
// so nothing that was being typed is lost.
export function bindFiles(ctx, root, say) {
  for (const button of root.querySelectorAll("[data-file-remove]")) {
    button.addEventListener("click", async () => {
      if (!button.dataset.armed) {
        button.dataset.armed = "1";
        button.textContent = ctx.t("files.remove_confirm");
        button.setAttribute("aria-label", ctx.t("files.remove_confirm"));
        return;
      }
      button.disabled = true;
      try {
        await ctx.json(fileAddress(button.dataset.fileRemove), { method: "DELETE", aside: true });
        const row = button.closest("li");
        row.className = "ds-muted";
        row.textContent = ctx.t("files.removed_now");
        say(ctx.t("files.removed_now"));
      } catch (error) {
        if (error.signin) return ctx.signin();
        button.disabled = false;
        say(fileErrorText(ctx, error) || ctx.t(error.status === 202 ? "files.error.waits" : "files.error.failed"));
      }
    });
  }
}

// A field to pick files, or nothing while files are switched off on this server.
export async function loadLimits(ctx) {
  try {
    const limits = await ctx.json(`${FILES}/limits`);
    return limits.enabled ? limits : null;
  } catch (error) {
    if (error.signin) throw error;
    return null;
  }
}

export function filePicker(ctx, limits, hint = "files.add_hint") {
  if (!limits) return "";
  return `<div class="mvd-picker" data-picker><label class="ds-field"><span class="ds-label">${esc(ctx.t("files.add"))}</span>
    <input class="ds-input" type="file" multiple aria-describedby="files-hint">
    <span class="ds-muted" id="files-hint">${esc(ctx.t(hint, { count: limits.per_thing, size: limits.max_mb }))}</span></label>
    <ul class="mvd-files" data-picked aria-live="polite"></ul></div>`;
}

function uploadName(file) {
  try {
    return encodeURIComponent(file.name);
  } catch {
    return "file"; // half a character in the name
  }
}

export async function uploadFile(ctx, file, limits) {
  if (file.size > limits.max_mb * MB) throw Object.assign(new Error("413"), { status: 413, detail: { code: "file", limit: limits.max_mb } });
  const headers = { "Content-Type": "application/octet-stream", "MVD-File-Name": uploadName(file) };
  return (await ctx.json(FILES, { method: "POST", body: file, headers, aside: true })).file;
}

// Uploads what is picked, one after the other, and keeps the list. ``pasteInto`` is a text
// field where a pasted screenshot counts as picked too. ``ids()`` waits for what is still
// going up and rejects when a file did not make it. ``kept`` is what an earlier drawing of
// the same page gave back, so a redraw keeps what was picked; ``clear()`` after sending.
export function bindPicker(ctx, root, limits, pasteInto = null, kept = null) {
  const box = root.querySelector("[data-picker]");
  if (!box) return { ids: async () => [], clear: () => {}, kept };
  const input = box.querySelector("input");
  const list = box.querySelector("[data-picked]");
  const state = kept || { picked: [], queue: Promise.resolve() };
  const { picked } = state;

  state.draw = () => {
    list.innerHTML = picked.map((p, at) => `<li class="mvd-file"><span class="mvd-file__name">${esc(p.name)}
      <span class="ds-muted">${esc(p.error || (p.id ? sizeText(p.size) : ctx.t("files.uploading")))}</span></span>
      <button class="ds-btn" type="button" data-drop="${at}" aria-label="${esc(ctx.t("files.drop_named", { name: p.name }))}">${esc(ctx.t("files.drop"))}</button></li>`).join("");
    for (const button of list.querySelectorAll("[data-drop]")) {
      button.addEventListener("click", () => {
        const [gone] = picked.splice(Number(button.dataset.drop), 1);
        gone.dropped = true;
        if (gone.id) ctx.json(fileAddress(gone.id), { method: "DELETE", aside: true }).catch(() => {});
        state.draw();
        input.focus();
      });
    }
  };

  const add = (files) => {
    for (const file of files) {
      const entry = { name: file.name || "file", size: file.size };
      picked.push(entry);
      state.queue = state.queue.then(async () => {
        if (entry.dropped) return;
        try {
          const made = await uploadFile(ctx, file, limits);
          // Taken off the list while it went up: the draft goes too.
          if (entry.dropped) return void ctx.json(fileAddress(made.id), { method: "DELETE", aside: true }).catch(() => {});
          entry.id = made.id;
          entry.name = made.name;
        } catch (error) {
          if (error.signin) ctx.signin();
          entry.error = fileErrorText(ctx, error) || ctx.t("files.error.failed");
        }
        state.draw();
      });
    }
    state.draw();
  };
  state.draw();

  input.addEventListener("change", () => {
    add([...input.files]);
    input.value = "";
  });
  pasteInto?.addEventListener("paste", (event) => {
    const files = [...(event.clipboardData?.files || [])];
    // Text from a word processor may bring a picture of itself along: then the text counts.
    if (!files.length || event.clipboardData.types.includes("text/plain")) return;
    event.preventDefault();
    add(files);
  });

  return {
    async ids() {
      await state.queue;
      if (picked.some((p) => p.error)) throw Object.assign(new Error("files"), { detail: { code: "gone" } });
      return picked.map((p) => p.id);
    },
    clear() {
      picked.length = 0;
      state.draw();
    },
    kept: state,
  };
}
