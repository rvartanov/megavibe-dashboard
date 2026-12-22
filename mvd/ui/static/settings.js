// Settings (#/settings): the server's own settings, one card per topic with a status line
// first (ADR 0011, docs/design/product.md section 3). A person's own sign-in methods and
// notifications are on their account pages, never here. Plain ES module, no build step, no
// eval; every text goes through ctx.t, every interpolation through esc().
//
// Each typed field has its own explicit Save; a value set on the server is read only; a
// secret is write only (Set / Replace / Remove) and is never shown back.
import { esc } from "/static/ds/js/nav.js";
import { formatDateTime } from "/static/ds/js/i18n.js";
import { iconSvg } from "/static/ds/js/icons.js";

const API = "/api/core/settings";
const MANAGE = "core.settings.manage";
// "Read the zones now" uses the read-only overview's own route with a fresh read.
const DNS_READ = "system.dns.read";
const DNS_API = "/api/system/dns?fresh=true";

// state → design-system tone, icon and word: never colour alone.
const STATE = {
  works: { tone: "success", icon: "circle-check", word: "settings.state.works" },
  not_set_up: { tone: "warning", icon: "triangle-alert", word: "settings.state.not_set_up" },
  problem: { tone: "danger", icon: "octagon-alert", word: "settings.state.problem" },
  not_used: { tone: "info", icon: "info", word: "settings.state.not_used" },
};

const INPUT_TYPE = { number: "number", time: "time", url: "url", email: "email" };

// Any domain's reason key renders as it is; the keys it lists are named "missing", or
// "not valid" when every one of them is a value on the server that does not fit.
function statusLine(ctx, line, byKey) {
  const { t } = ctx;
  const def = STATE[line.state] || STATE.not_used;
  const parts = [];
  if (line.reason) parts.push(t(line.reason, line.values || {}));
  if (line.missing && line.missing.length) {
    const names = line.missing.map((k) => (byKey[k] ? t(byKey[k].label) : k)).join(", ");
    const invalid = line.missing.every((k) => byKey[k] && byKey[k].invalid);
    parts.push(t(invalid ? "settings.status.not_valid" : "settings.status.missing", { names }));
  }
  const values = line.values || {};
  if (values.last_run_at) parts.push(t("settings.status.last_run", { when: formatDateTime(values.last_run_at) }));
  return `<p class="mvd-settings__status"><span class="ds-status ds-status--${def.tone}">${iconSvg(def.icon, { size: 16 })}${esc(t(def.word))}</span>
    ${parts.length ? `<span>${esc(parts.join(" "))}</span>` : ""}</p>`;
}

// Where a value comes from, and why it cannot be changed here (``locked``).
function sourceText(ctx, s) {
  const { t } = ctx;
  if (s.locked === "deploy-time") return t("settings.source.deploy");
  if (s.source === "environment") return t(s.legacy ? "settings.source.environment_legacy" : "settings.source.environment");
  // Not set on the server itself, but the password that goes with it is.
  if (s.locked === "environment") return t("settings.source.environment_tied");
  if (s.source === "saved") {
    const when = s.set_at ? formatDateTime(s.set_at) : "";
    return s.set_by ? t("settings.source.saved_by", { when, name: s.set_by }) : t("settings.source.saved", { when });
  }
  if (!s.editable) return t("settings.source.deploy");
  return t("settings.source.default");
}

function peopleNames(s) {
  const names = Object.fromEntries((s.people || []).map((p) => [p.id, p.name]));
  if (Array.isArray(s.value)) return s.value.map((id) => names[id] || id).join(", ");
  return (s.default_people || []).map((p) => p.name).join(", ");
}

// A deploy-time setting, or a list of people set on the server (an older single address):
// the server sends no value, only whether it is set.
function statusOnly(s) {
  return (!s.editable && s.locked === "deploy-time") || (s.kind === "people" && s.source === "environment");
}

function shownValue(ctx, s) {
  const { t } = ctx;
  if (statusOnly(s) && !s.invalid && s.kind !== "secret" && s.kind !== "path") {
    return t(s.present ? "settings.value.on_server" : "settings.value.not_set");
  }
  if (s.kind === "people") {
    const names = peopleNames(s);
    if (!names) return t("settings.people.nobody");
    return s.source === "saved" ? names : t("settings.people.default", { names });
  }
  if (s.invalid) return t("settings.value.invalid");
  if (s.kind === "secret" || s.kind === "path") return t(s.present ? "settings.value.set" : "settings.value.not_set");
  if (s.value === null || s.value === undefined || s.value === "") return t("settings.value.not_set");
  if (s.kind === "choice") return t(`settings.choice.${s.value}`);
  return String(s.value);
}

function inputHtml(ctx, s, id, describedBy = "") {
  const { t } = ctx;
  const value = s.source === "saved" ? s.value : "";
  const placeholder = s.default !== null && s.default !== undefined ? String(s.default) : "";
  const described = describedBy ? ` aria-describedby="${describedBy}"` : "";
  if (s.kind === "choice") {
    const current = s.value ?? s.default ?? "";
    return `<select class="ds-select" id="${id}" name="value"${described}>${s.choices
      .map((c) => `<option value="${esc(c)}"${c === current ? " selected" : ""}>${esc(t(`settings.choice.${c}`))}</option>`)
      .join("")}</select>`;
  }
  const type = INPUT_TYPE[s.kind] || "text";
  const limits = s.kind === "number" ? `${s.minimum !== null ? ` min="${esc(s.minimum)}"` : ""}${s.maximum !== null ? ` max="${esc(s.maximum)}"` : ""} inputmode="numeric"` : ' maxlength="500"';
  return `<input class="ds-input" id="${id}" name="value" type="${type}"${limits} autocomplete="off" spellcheck="false"${described} value="${esc(value ?? "")}" placeholder="${esc(placeholder)}">`;
}

// A list of people: a checkbox per active person; one without a confirmed mail address is
// greyed with that reason (never hidden). One Save for the list.
function peopleHtml(ctx, s, id) {
  const { t } = ctx;
  const chosen = new Set(Array.isArray(s.value) ? s.value : (s.default_people || []).map((p) => p.id));
  const rows = (s.people || []).map((p, i) => {
    const box = `${id}-${i}`;
    const off = !p.address && !chosen.has(p.id);
    const reason = p.address ? "" : `<span class="ds-hint">${esc(t("settings.people.no_address"))}</span>`;
    return `<li><label class="mvd-settings__person" for="${box}"><input type="checkbox" id="${box}" name="person" value="${esc(p.id)}"${chosen.has(p.id) ? " checked" : ""}${off ? " disabled" : ""}>
      <span>${esc(p.name)}</span></label>${reason}</li>`;
  }).join("");
  return `<fieldset class="mvd-settings__people"><legend class="ds-label">${esc(t(s.label))}</legend>
    ${rows ? `<ul>${rows}</ul>` : `<p class="ds-muted">${esc(t("settings.people.none"))}</p>`}</fieldset>`;
}

// A value on the server that does not fit: an icon and words next to the field, never the
// value itself and never colour alone.
function invalidHtml(ctx, s) {
  if (!s.invalid) return "";
  return `<span class="ds-status ds-status--danger">${iconSvg("octagon-alert", { size: 16 })}${esc(ctx.t("settings.value.invalid"))}</span>`;
}

function fieldHtml(ctx, s, may, secrets, clears) {
  const { t } = ctx;
  const id = `setting-${s.key.replace(/[^a-z0-9]/g, "-")}`;
  const hint = s.hint ? `<span class="ds-hint">${esc(t(s.hint))}</span>` : "";
  const source = `<span class="ds-muted">${esc(sourceText(ctx, s))}</span>`;
  // Read only: set on the server, set when installing, or no right to change it.
  if (!s.editable || !may) {
    const shown = shownValue(ctx, s);
    const value = s.invalid ? invalidHtml(ctx, s) : `<strong>${esc(shown)}</strong>`;
    // "Set on the server" once, not as the value and again as where it comes from.
    const from = !s.invalid && shown === sourceText(ctx, s) ? "" : ` ${source}`;
    return `<div class="mvd-settings__field" data-key="${esc(s.key)}"><p><span class="ds-label">${esc(t(s.label))}</span><br>
      ${value}${from}</p>${hint}</div>`;
  }
  if (s.kind === "secret") {
    if (!secrets) {
      return `<div class="mvd-settings__field" data-key="${esc(s.key)}"><p><span class="ds-label">${esc(t(s.label))}</span><br>
        <strong>${esc(shownValue(ctx, s))}</strong> <span class="ds-muted">${esc(t("settings.secret.needs_vault"))}</span></p></div>`;
    }
    return `<form class="mvd-settings__field" data-key="${esc(s.key)}" data-kind="secret">
      <label class="ds-field" for="${id}"><span class="ds-label">${esc(t(s.label))}</span>
      <input class="ds-input" id="${id}" name="value" type="password" autocomplete="new-password" maxlength="16384" required>
      <span class="ds-hint">${esc(t(s.present ? "settings.secret.is_set" : "settings.secret.not_set"))}${s.present ? ` ${esc(sourceText(ctx, s))}` : ""}</span></label>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t(s.present ? "settings.secret.replace" : "settings.secret.set"))}</button>
      ${s.present ? `<button class="ds-btn" type="button" data-clear>${esc(t("settings.secret.remove"))}</button>` : ""}</div></form>`;
  }
  if (s.kind === "people") {
    return `<form class="mvd-settings__field" data-key="${esc(s.key)}" data-kind="people">
      ${peopleHtml(ctx, s, id)}${hint}
      <p><span class="ds-muted">${esc(shownValue(ctx, s))}</span> ${source}</p>
      <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("settings.save"))}</button>
      ${s.source === "saved" ? `<button class="ds-btn" type="button" data-clear>${esc(t("settings.reset"))}</button>` : ""}</div></form>`;
  }
  // Preview of the consequence before the change: a saved password goes with this value.
  const preview = clears
    ? `<p class="ds-hint mvd-settings__clears" id="${id}-clears">${iconSvg("triangle-alert", { size: 16 })}<span>${esc(t("settings.secret.clears"))}</span></p>`
    : "";
  const described = clears ? ` aria-describedby="${id}-clears"` : "";
  return `<form class="mvd-settings__field" data-key="${esc(s.key)}" data-kind="${esc(s.kind)}">
    <label class="ds-field" for="${id}"><span class="ds-label">${esc(t(s.label))}</span>${inputHtml(ctx, s, id, clears ? `${id}-clears` : "")}${hint}</label>
    ${preview}<p>${source}</p>
    <div class="mvd-form-actions"><button class="ds-btn ds-btn--primary" type="submit">${esc(t("settings.save"))}</button>
    ${s.source === "saved" ? `<button class="ds-btn" type="button" data-clear>${esc(t("settings.reset"))}</button>` : ""}</div></form>`;
}

function aboutHtml(ctx, line) {
  const { t } = ctx;
  const values = (line && line.values) || {};
  return `<dl class="mvd-settings__about">
    <dt>${esc(t("settings.about.version"))}</dt><dd>${esc(values.version || "")}</dd>
    <dt>${esc(t("settings.about.backup"))}</dt><dd>${esc(values.backup_at ? formatDateTime(values.backup_at) : t("settings.about.no_backup"))}</dd></dl>`;
}

// Background work: one line per job, with its state (icon and word), last run, and the
// command that should run when it is late or never ran.
function jobsHtml(ctx, line) {
  const { t } = ctx;
  const items = (line && line.items) || [];
  if (!items.length) return "";
  return `<ul class="mvd-settings__jobs">${items.map((job) => {
    const def = STATE[job.state] || STATE.not_used;
    const when = job.last_run_at
      ? t("settings.job.last_run", { when: formatDateTime(job.last_run_at) })
      : t("settings.job.never");
    const fix = job.state === "problem" || job.state === "not_set_up"
      ? `<span class="ds-hint">${esc(t(job.state === "problem" ? "settings.job.late" : "settings.job.not_seen", { minutes: job.late_after_minutes }))} <code>${esc(job.command)}</code></span>`
      : "";
    return `<li><span class="ds-status ds-status--${def.tone}">${iconSvg(def.icon, { size: 16 })}${esc(t(def.word))}</span>
      <strong>${esc(t(job.label))}</strong> <span class="ds-muted">${esc(job.state === "not_used" ? t("settings.job.not_used") : when)}</span>${fix}</li>`;
  }).join("")}</ul>`;
}

function cardHtml(ctx, topic, rows, line, byKey, may, secrets, mayDns, clearing) {
  const { t } = ctx;
  const head = `<h2 id="settings-${topic}">${esc(t(`settings.topic.${topic}`))}</h2>`;
  const status = line ? statusLine(ctx, line, byKey) : "";
  const intro = `<p class="ds-muted">${esc(t(`settings.topic.${topic}.about`))}</p>`;
  const fields = rows.map((s) => fieldHtml(ctx, s, may, secrets, clearing.has(s.key))).join("");
  let extra = "";
  if (topic === "mail" && may) {
    extra = `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-mail-test>${esc(t("settings.mail.test"))}</button></div>`;
  } else if (topic === "dns" && mayDns) {
    extra = `<div class="mvd-form-actions"><button class="ds-btn" type="button" data-dns-test>${esc(t("settings.dns.test"))}</button></div>
      <p class="ds-muted">${esc(t("settings.dns.read_only"))} <a href="#/system">${esc(t("settings.dns.overview"))}</a></p>`;
  } else if (topic === "background") {
    extra = jobsHtml(ctx, line);
  } else if (topic === "about") {
    extra = aboutHtml(ctx, line);
  }
  return `<section class="ds-card mvd-settings__card" aria-labelledby="settings-${topic}">${head}${status}${intro}${fields}${extra}</section>`;
}

function problemKey(error) {
  const code = error.detail && typeof error.detail === "object" ? error.detail.code : "";
  if (error.status === 202) return "settings.waits";
  if (code === "strong_sign_in") return "settings.error.strong";
  if (code === "needs_vault") return "settings.secret.needs_vault";
  if (code && code.startsWith("locked_")) return "settings.error.locked";
  if (code === "no_address") return "settings.mail.no_address";
  if (code === "mail_not_set_up") return "settings.mail.not_set_up";
  if (code === "send_failed") return "settings.mail.failed";
  if (code === "dns_not_configured") return "settings.dns.not_set_up";
  if (code === "dns_settings_invalid") return "settings.dns.invalid";
  if (code === "dns_unavailable") return "settings.dns.unavailable";
  if (error.status === 400) return "settings.error.invalid";
  if (error.status === 403) return "settings.error.forbidden";
  return "error.load";
}

export async function showSettings(ctx) {
  const { main, t, json } = ctx;
  const [answer, status, me] = await Promise.all([json(API), json(`${API}/status`), json("/api/core/me")]);
  const may = (me.actions || []).includes(MANAGE);
  const mayDns = (me.actions || []).includes(DNS_READ);
  const labels = Object.fromEntries(answer.settings.map((s) => [s.key, s.label]));
  const byKey = Object.fromEntries(answer.settings.map((s) => [s.key, s]));
  // The settings whose change would remove a password saved on this page.
  const clearing = new Set(
    answer.settings.filter((s) => s.kind === "secret" && s.source === "saved").flatMap((s) => s.tied || []),
  );
  const lines = Object.fromEntries(status.topics.map((l) => [l.topic, l]));
  const topics = [...answer.topics];
  for (const l of status.topics) if (!topics.includes(l.topic)) topics.push(l.topic);
  const order = answer.order || [];
  const rank = (topic) => (order.includes(topic) ? order.indexOf(topic) : order.length);
  topics.sort((a, b) => rank(a) - rank(b));
  const cards = topics
    .map((topic) => cardHtml(ctx, topic, answer.settings.filter((s) => s.topic === topic), lines[topic], byKey, may, answer.secrets, mayDns, clearing))
    .join("");
  main.innerHTML = `<div class="mvd-settings"><h1>${esc(t("settings.title"))}</h1>
    <p>${esc(t("settings.intro"))} <a href="#/passkeys">${esc(t("passkeys.title"))}</a> · <a href="#/push">${esc(t("push.title"))}</a></p>
    ${may ? `<p class="ds-muted">${esc(t("settings.strong_note"))}</p>` : ""}
    <p id="settings-status" role="status" aria-live="polite"></p>${cards}</div>`;
  const root = main.querySelector(".mvd-settings");
  const say = (key, vars) => { root.querySelector("#settings-status").textContent = t(key, vars); };

  // Redraw after a change, keeping the message; the page reads everything afresh. When the
  // change removed a saved password, say plainly that it must be entered again.
  const after = async (key, label, changed) => {
    await showSettings(ctx);
    const cleared = changed && Array.isArray(changed.cleared) && changed.cleared.length;
    const text = t(key, { name: label });
    main.querySelector("#settings-status").textContent = cleared ? `${text} ${t("settings.secret.cleared_again")}` : text;
  };
  const fail = (error) => {
    if (error.signin) return ctx.signin();
    say(problemKey(error));
  };

  root.addEventListener("submit", async (event) => {
    const form = event.target.closest("form[data-key]");
    if (!form) return;
    event.preventDefault();
    const key = form.dataset.key;
    const field = form.elements.value;
    let value;
    if (form.dataset.kind === "people") {
      value = [...form.querySelectorAll('input[name="person"]:checked')].map((box) => box.value);
      if (!value.length) {
        say("settings.people.pick");
        return;
      }
    } else {
      value = field.value;
      if (form.dataset.kind === "number") value = value.trim() === "" ? "" : Number(value);
      if (value === "") {
        say("settings.error.empty");
        return;
      }
    }
    try {
      const changed = await json(`${API}/${encodeURIComponent(key)}`, { method: "PUT", body: JSON.stringify({ value }) });
      if (field) field.value = "";
      await after(form.dataset.kind === "secret" ? "settings.secret.saved" : "settings.saved", t(labels[key]), changed);
    } catch (error) {
      fail(error);
    }
  });

  root.addEventListener("click", async (event) => {
    const clear = event.target.closest("button[data-clear]");
    if (clear) {
      const key = clear.closest("[data-key]").dataset.key;
      try {
        const changed = await json(`${API}/${encodeURIComponent(key)}`, { method: "DELETE" });
        await after("settings.cleared", t(labels[key]), changed);
      } catch (error) {
        fail(error);
      }
      return;
    }
    if (event.target.closest("button[data-dns-test]")) {
      say("settings.dns.reading");
      try {
        const found = await json(DNS_API);
        if (!found.configured) {
          say("settings.dns.not_set_up");
          return;
        }
        const records = found.zones.reduce((sum, z) => sum + z.records.length, 0);
        say("settings.dns.read", { zones: found.zones.length, records });
      } catch (error) {
        fail(error);
      }
      return;
    }
    if (event.target.closest("button[data-mail-test]")) {
      try {
        await json(`${API}/mail/test`, { method: "POST" });
        say("settings.mail.sent");
      } catch (error) {
        fail(error);
      }
    }
  });
}
