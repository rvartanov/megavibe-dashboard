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

/** Rows of cells; a cell in quotes may hold the separator, line ends and doubled quotes. ``null`` when
    the file stops inside such a cell. A row with text next to the quotes is ``broken``. */
export function parseCsv(text) {
  const first = text.slice(0, text.search(/[\r\n]|$/));
  const separator = [",", ";", "\t"].map((s) => [s, first.split(s).length]).sort((a, b) => b[1] - a[1])[0][0];
  const rows = [];
  let line = 1;
  let row = { cells: [], broken: false, line };
  let cell = "";
  let state = "plain"; // or "quoted", or "closed" after the last quote
  const endCell = () => {
    row.cells.push(cell);
    cell = "";
    state = "plain";
  };
  const endRow = () => {
    endCell();
    if (row.cells.length > 1 || row.cells[0]) rows.push(row);
    row = { cells: [], broken: false, line };
  };
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (c === "\n" || (c === "\r" && text[i + 1] !== "\n")) line += 1;
    if (state === "quoted") {
      if (c !== '"') cell += c;
      else if (text[i + 1] === '"') { cell += c; i += 1; }
      else state = "closed";
    } else if (c === separator) endCell();
    else if (c === "\n" || c === "\r") { if (c === "\r" && text[i + 1] === "\n") { i += 1; line += 1; } endRow(); }
    else if (state === "closed") row.broken ||= c !== " ";
    else if (c === '"' && !cell.trim()) { cell = ""; state = "quoted"; }
    else cell += c;
  }
  if (state === "quoted") return null;
  endRow();
  return rows;
}

const SCHEME = "[a-z][a-z0-9+.-]*:\\/\\/";
/** An address without a name or password and without what follows a question mark; ``null`` when it is
    not certain where a password in it ends. */
function plainAddress(text) {
  const [, scheme, rest] = new RegExp(`^(${SCHEME}|mailto:)?(.*)$`, "is").exec(text.trim());
  let place = rest;
  if (/:.*@/s.test(rest)) {
    if (!/^[^@/?#]*@[^@]*$/.test(rest)) return null;
    place = rest.replace(/^.*@/, "");
  } else if (scheme?.endsWith("/")) place = rest.replace(/^[^@/?#]*@/, "");
  return ((scheme?.endsWith("/") ? scheme : "") + place).replace(/[?#].*$/s, "");
}

const oneLine = (text) => text.replace(/[\p{C}\s]+/gu, " ").trim();

/** ``{ items, empty, broken, other, cut }``: the items, how many rows held nothing, the lines of the rows
    that do not fit the first one, and the columns with something in them that are not brought over,
    and whether the last password may have been cut off. ``null`` when it is not such a file. */
export function itemsFrom(text) {
  const rows = parseCsv(text.replace(/^\uFEFF/, ""));
  if (!rows || rows.length < 2) return null;
  const titles = rows[0].cells.map((h) => h.trim());
  const heads = titles.map((h) => h.toLowerCase());
  const at = Object.fromEntries(Object.entries(COLUMNS).map(([field, names]) => [field, names.map((n) => heads.indexOf(n)).filter((i) => i >= 0)]));
  if (!at.value.length || !(at.name.length || at.address.length)) return null;
  const known = new Set(Object.values(at).flat());
  const other = new Set();
  const free = freeNames();
  const items = [];
  const broken = [];
  let empty = 0;
  rows.slice(1).forEach(({ cells, broken: odd, line }) => {
    // One separator too many or too few, and the password may be another cell.
    if (odd || cells.length !== heads.length) {
      broken.push(line);
      return;
    }
    cells.forEach((one, i) => { if (one.trim() && !known.has(i)) other.add(titles[i] || String(i + 1)); });
    // The first column of a kind that has something; what others of that kind add goes to the notes.
    const all = (field) => [...new Set(at[field].map((i) => cells[i]).filter((one) => field === "value" ? one : one.trim()))];
    const [title = "", ...titles2] = all("name");
    const [password = "", ...passwords] = all("value");
    const [user = "", ...users] = all("user");
    // LastPass keeps a note as a login at this made-up address.
    const [first = "", ...addresses] = all("address").filter((one) => one !== "http://sn").flatMap((one) => one.trim().split(new RegExp(`[\\s,]+(?=${SCHEME})`, "i")));
    const codes = all("code");
    const plain = plainAddress(first);
    if (plain === null) addresses.unshift(first); // there may be a password in it: never shown
    const address = plain || "";
    const notes = [...all("notes"), ...codes];
    const value = password || notes.shift() || "";
    if (!value) {
      empty += 1;
      return;
    }
    const kind = password ? "login" : value === codes[0] ? "key" : "note";
    if (kind !== "login" && user) users.unshift(user); // only a login has one
    const name = oneLine(title) || address.replace(new RegExp(`^${SCHEME}`, "i"), "").split("/")[0] || oneLine(user) || "?";
    items.push({
      name: free(name, oneLine(user)), value, kind, address, from: oneLine(all("from").join(" / ")),
      user: kind === "login" ? oneLine(user) : "",
      notes: [...notes, ...titles2, ...users, ...addresses, ...passwords].join("\n\n"),
    });
  });
  const cut = at.value.includes(heads.length - 1) && !/[\r\n"]$/.test(text) && items.length > 0;
  return { items, empty, broken, other: [...other], cut };
}

// The vault has one item of a name per folder: the next one gets its user name with it, or a number.
function freeNames() {
  const taken = new Set();
  const last = new Map();
  return (name, user) => {
    let own = [name, ...(user ? [`${name} (${user})`] : [])].find((one) => one.length <= 128 && !taken.has(one.toLowerCase()));
    const start = name.slice(0, 118).trim();
    for (let n = last.get(start) || 2; !own; n += 1) {
      last.set(start, n + 1);
      if (!taken.has(`${start} ${n}`.toLowerCase())) own = `${start} ${n}`;
    }
    taken.add(own.toLowerCase());
    return own;
  };
}
