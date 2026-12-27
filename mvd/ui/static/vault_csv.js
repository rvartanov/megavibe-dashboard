// The CSV file of a password manager as vault items (ADR 0026). It is read in the browser and never
// sent as a whole. Plain ES module without a page, so it knows no texts.

// What the known programs call each column, in small letters.
const COLUMNS = {
  name: ["name", "title", "account", "item name"],
  value: ["password", "login_password"],
  user: ["username", "login_username", "user", "user name", "login name", "login", "email"],
  address: ["url", "login_uri", "website", "web site", "uri", "login_url"],
  notes: ["notes", "note", "extra", "comments"],
  code: ["totp", "login_totp", "otpauth", "otp"],
  from: ["folder", "group", "grouping", "vault"],
};

/** Rows of cells; a cell in quotes may hold the separator, line ends and doubled quotes. */
export function parseCsv(text) {
  const first = text.slice(0, text.search(/[\r\n]|$/));
  const separator = [",", ";", "\t"].map((s) => [s, first.split(s).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = [];
  let row = [];
  let cell = "";
  let quoted = false;
  const endRow = () => {
    row.push(cell);
    if (row.length > 1 || row[0]) rows.push(row);
    row = [];
    cell = "";
  };
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (quoted) {
      if (c !== '"') cell += c;
      else if (text[i + 1] === '"') { cell += c; i += 1; }
      else quoted = false;
    } else if (c === '"' && !cell) quoted = true;
    else if (c === separator) { row.push(cell); cell = ""; }
    else if (c === "\n" || c === "\r") { if (c === "\r" && text[i + 1] === "\n") i += 1; endRow(); }
    else cell += c;
  }
  if (quoted) return null;  // cut off: the last items would be wrong
  endRow();
  return rows;
}

// Without what the vault refuses in an address: a name or password, and what follows a question mark.
function plainAddress(text) {
  const first = text.trim().split(/[\s,]+(?=[a-z][a-z0-9+.-]*:\/\/)/i)[0];
  return first.replace(/[?#].*$/s, "").replace(/^([a-z][a-z0-9+.-]*:\/\/)[^/]*@/i, "$1");
}

const oneLine = (text) => text.replace(/[\p{C}\s]+/gu, " ").trim();

/** ``{ items, empty, other }``: the items, how many rows held nothing, and the columns with
    something in them that are not brought over. ``null`` when it is not such a file. */
export function itemsFrom(text) {
  const rows = parseCsv(text.replace(/^\uFEFF/, ""));
  if (!rows || rows.length < 2) return null;
  const heads = rows[0].map((h) => h.trim().toLowerCase());
  const at = Object.fromEntries(Object.entries(COLUMNS).map(([field, names]) => [field, names.map((n) => heads.indexOf(n)).find((i) => i >= 0) ?? -1]));
  if (at.value < 0 || (at.name < 0 && at.address < 0)) return null;
  const known = new Set(Object.values(at));
  const other = new Set();
  const taken = new Set();
  const items = [];
  let empty = 0;
  for (const row of rows.slice(1)) {
    const get = (field) => row[at[field]] ?? "";
    row.forEach((cell, i) => { if (cell.trim() && !known.has(i)) other.add(rows[0][i]?.trim() || String(i + 1)); });
    // LastPass keeps a note as a login at this made-up address.
    const address = get("address") === "http://sn" ? "" : plainAddress(get("address"));
    const code = get("code").trim();
    const parts = [get("notes"), code].filter((one) => one.trim());
    const value = get("value") || parts.shift() || "";
    if (!value) {
      empty += 1;
      continue;
    }
    const user = oneLine(get("user"));
    const name = oneLine(get("name")) || address.replace(/^[a-z][a-z0-9+.-]*:\/\//i, "").split("/")[0] || user || "?";
    // The vault has one item of a name per folder.
    const tries = [name, ...(user ? [`${name} (${user})`] : [])];
    let own = tries.find((one) => one.length <= 128 && !taken.has(one.toLowerCase()));
    for (let n = 2; !own; n += 1) {
      const next = `${name.slice(0, 120).trim()} ${n}`;
      if (!taken.has(next.toLowerCase())) own = next;
    }
    taken.add(own.toLowerCase());
    const kind = get("value") ? "login" : value === code ? "key" : "note";
    items.push({ name: own, value, kind, user: kind === "login" ? user : "", address, notes: parts.join("\n\n"), from: oneLine(get("from")) });
  }
  return { items, empty, other: [...other] };
}
