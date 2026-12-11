/* House i18n. Catalogs are JSON with the same keys for nl and en.
   Locale: chosen, then the browser, then en.
   Server apps persist the choice in cookie `lang`. SPAs use localStorage key `lang`.
   Both set <html lang>. Numbers and dates go through Intl. */

export function resolveLocale(chosen, browserLanguages = [], available = ["nl", "en"]) {
  const have = new Set(available);
  const candidates = [];
  const push = (value) => {
    if (value == null) return;
    const raw = String(value).trim().toLowerCase();
    if (!raw) return;
    candidates.push(raw);
    const base = raw.split("-")[0];
    if (base !== raw) candidates.push(base);
  };
  push(chosen);
  for (const language of browserLanguages) push(language);
  push("en");
  return candidates.find((code) => have.has(code)) || "en";
}

export function translate(catalogs, locale, key, vars) {
  const order = [];
  if (locale) order.push(locale);
  if (locale !== "en") order.push("en");
  let text = null;
  for (const code of order) {
    const catalog = catalogs[code];
    if (catalog && Object.prototype.hasOwnProperty.call(catalog, key) && catalog[key] != null && catalog[key] !== "") {
      text = String(catalog[key]);
      break;
    }
  }
  if (text == null) return String(key);
  if (!vars) return text;
  return text.replace(/\{(\w+)\}/g, (_, name) => (vars[name] == null ? `{${name}}` : String(vars[name])));
}

export function formatNumber(locale, value, options) {
  return new Intl.NumberFormat(locale, options).format(value);
}

export function formatDate(locale, value, options) {
  const date = value instanceof Date ? value : new Date(value);
  return new Intl.DateTimeFormat(locale, options).format(date);
}

/* House date and time rule (Robert 31-10-2026 and 1-11-2026), the same in nl and en:
   dates dd-mm-yyyy (day and month always two digits, rule 21), clock times HH:mm (24 h). Sport times always carry seconds: durations,
   laps, splits, pace, race times and recorded timestamps ({ seconds: true } gives HH:mm:ss).
   A planned start time is a plain clock time. `timeZone` is optional; the default is the device zone. */
function parts(value, timeZone) {
  const date = value instanceof Date ? value : new Date(value);
  const opts = {
    day: "numeric", month: "numeric", year: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  };
  if (timeZone) opts.timeZone = timeZone;
  const out = {};
  for (const p of new Intl.DateTimeFormat("en-GB", opts).formatToParts(date)) out[p.type] = p.value;
  return out;
}

export function formatDay(value, timeZone) {
  const p = parts(value, timeZone);
  return `${p.day.padStart(2, "0")}-${p.month.padStart(2, "0")}-${p.year}`;
}

export function formatClock(value, timeZone, { seconds = false } = {}) {
  const p = parts(value, timeZone);
  return seconds ? `${p.hour}:${p.minute}:${p.second}` : `${p.hour}:${p.minute}`;
}

export function formatDateTime(value, timeZone, options = {}) {
  return `${formatDay(value, timeZone)} ${formatClock(value, timeZone, options)}`;
}

/** Seconds → "1:02:03" or "4:05". Sport times always keep their seconds. */
export function formatDuration(totalSeconds) {
  const s = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** Seconds per km → "4:35" (pace keeps its seconds). */
export function formatPace(secondsPerKm) {
  return formatDuration(secondsPerKm);
}

export function readCookie(source, name = "lang") {
  for (const part of String(source || "").split(";")) {
    const eq = part.indexOf("=");
    if (eq === -1) continue;
    if (part.slice(0, eq).trim() === name) {
      try {
        return decodeURIComponent(part.slice(eq + 1).trim()) || null;
      } catch {
        return null; // malformed percent-encoding: treat as unset
      }
    }
  }
  return null;
}

export function langCookie(locale, secure = typeof location !== "undefined" && location.protocol === "https:") {
  return `lang=${encodeURIComponent(locale)}; Path=/; Max-Age=31536000; SameSite=Lax${secure ? "; Secure" : ""}`;
}

function browserLanguages() {
  if (typeof navigator === "undefined") return [];
  if (navigator.languages && navigator.languages.length) return navigator.languages;
  return navigator.language ? [navigator.language] : [];
}

function readPersisted(persist) {
  if (typeof document === "undefined") return null;
  if (persist === "cookie") return readCookie(document.cookie, "lang");
  try {
    return localStorage.getItem("lang");
  } catch {
    return null;
  }
}

function writePersisted(locale, persist) {
  if (typeof document === "undefined") return;
  if (persist === "cookie") {
    document.cookie = langCookie(locale);
    return;
  }
  try {
    localStorage.setItem("lang", locale);
  } catch {
    /* private mode */
  }
}

export function applyMessages(root, t) {
  if (!root || !t) return;
  for (const el of root.querySelectorAll("[data-i18n]")) {
    el.textContent = t(el.getAttribute("data-i18n"));
  }
  for (const el of root.querySelectorAll("[data-i18n-aria-label]")) {
    el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria-label")));
  }
}

export function createI18n(options = {}) {
  const catalogs = options.catalogs || {};
  const available = Object.keys(catalogs);
  const persist = options.persist || "localStorage";
  const state = { locale: "en" };
  const api = {
    t(key, vars) {
      return translate(catalogs, state.locale, key, vars);
    },
    get locale() {
      return state.locale;
    },
    apply(root) {
      if (typeof document === "undefined") return;
      document.documentElement.lang = state.locale;
      applyMessages(root || document, api.t);
    },
    setLocale(code) {
      state.locale = resolveLocale(code, [], available.length ? available : ["nl", "en"]);
      writePersisted(state.locale, persist);
      api.apply(document);
      options.onChange?.(state.locale);
    },
  };
  const chosen = options.chosen !== undefined ? options.chosen : readPersisted(persist);
  const languages = options.languages || browserLanguages();
  state.locale = resolveLocale(chosen, languages, available.length ? available : ["nl", "en"]);
  if (typeof document !== "undefined") api.apply(document);
  return api;
}

export function bindLanguageSelect(select, i18n) {
  if (!select || !i18n) return;
  select.value = i18n.locale;
  select.addEventListener("change", () => i18n.setLocale(select.value));
}
