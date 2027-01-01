// What an entry of the log is about, in words. The server writes the target for the record
// ("role:r_1a2b role=docs-editor mode=free grant=…"); a page says "Role writer: docs-editor" and
// keeps the exact text behind a tap. ``names`` holds the names of the ids in that text, as the
// server gives them. An unknown form stays as it is. Plain text: escape it like any other.
// Plain ES module, no build step.
const ID = /^[a-z]+_[0-9a-zA-Z]{6,}$/;
// A group is only in lines of before ADR 0028 step 5.
// The word before the colon, or before "=", and the text key of that kind of thing.
const KIND = {
  principal: "principal", person: "principal", agent: "principal", role: "role", group: "group",
  machine: "machine", check: "check", system: "thing", service: "service", host: "host",
  page: "page", register: "register", board: "board", task: "task", conversation: "conversation",
  conv: "conversation", concierge: "thread", thread: "thread", case: "case", request: "request",
  proposal: "proposal", approval: "approval", dropbox: "dropbox", token: "token", item: "secret",
  file: "file", order: "order", session: "session",
};
// When a target names several things, the first of these is what it is about.
const MAIN = ["name", "machine", "check", "page", "register", "task", "service", "case", "request", "thread", "item", "proposal"];
const NONE = new Set(["", "None", "-"]);

function parse(target) {
  const [first = "", ...rest] = target.split(/\s+/);
  const at = first.indexOf(":");
  const pairs = new Map();
  for (const word of [first, ...rest]) {
    const is = word.indexOf("=");
    if (is > 0 && !pairs.has(word.slice(0, is)) && !NONE.has(word.slice(is + 1))) pairs.set(word.slice(0, is), word.slice(is + 1));
  }
  return { kind: at > 0 ? first.slice(0, at) : "", value: at > 0 ? first.slice(at + 1) : "", pairs };
}

export function aboutWords(t, target, names = {}) {
  const raw = String(target ?? "").trim();
  if (!raw) return "";
  // What someone typed (a reason) stands last and between quotes: never read it as the record.
  const { kind, value, pairs } = parse(raw.replace(/\s(?:reason=|[a-z_]+=['"]).*$/s, ""));
  const nameOf = (id) => (Object.hasOwn(names, id) ? names[id] : "");
  const settings = (pairs.get("keys") || pairs.get("key") || "").split(",").filter((key) => /^[a-z]+\.[a-z_]+\.[a-z_]+$/.test(key));
  if (settings.length) {
    const topics = [...new Set(settings.map((key) => `settings.topic.${key.split(".")[1]}`))].map((key) => [key, t(key)]);
    if (topics.every(([key, text]) => text !== key)) return t("log.about.settings", { topics: topics.map(([, text]) => text).join(", ") });
  }
  // "Role writer", or only "A role" for something whose name is not known here.
  const say = (what, id) => {
    const name = nameOf(id) || (ID.test(id) ? "" : id);
    return name ? t(`log.about.${what}`, { name }) : t(`log.about.${what}.some`);
  };
  let text = "";
  // A board says less than the task on it, a conversation less than the request in it.
  const inside = { board: ["task"], conversation: ["request"], conv: ["request"] }[kind]?.find((key) => pairs.has(key));
  if (inside) text = say(KIND[inside], pairs.get(inside));
  else if (KIND[kind] && value) {
    // Before a conversation's id stands the group it belongs to, never its title.
    text = say(KIND[kind], KIND[kind] === "conversation" ? "" : value);
  } else {
    const main = MAIN.find((key) => pairs.has(key)) || (pairs.has("role") ? "role" : "");
    if (!main) return ID.test(raw) || raw.includes("=") ? "" : raw;
    text = main === "name" ? pairs.get("name") : say(KIND[main], pairs.get(main));
  }
  // What was given: a set of rights or one action.
  const given = pairs.get("pattern") || (kind && kind !== "role" || pairs.has("grant") ? pairs.get("role") : "");
  return given && (nameOf(given) || !ID.test(given)) ? `${text}: ${nameOf(given) || given}` : text;
}
