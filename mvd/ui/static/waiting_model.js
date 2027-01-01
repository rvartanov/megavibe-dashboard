// What "Waiting for you" makes of the lists it reads: one list of single things, with what
// somebody else already looks at kept apart. No imports and no DOM, so it runs in the tests as
// it is.

// A new case is somebody's to pick up for half an hour; what was written on it holds a day.
export const PICK_UP_MS = 30 * 60_000;
export const HELD_MS = 24 * 3600_000;

// Whether a case waits for the person: nobody wrote what they do about it, or not for a day.
export function caseWaits(c, now) {
  const noted = c.noted_at ? Date.parse(c.noted_at) : NaN;
  if (Number.isFinite(noted) && now - noted < HELD_MS) return false;
  return now - Date.parse(c.opened_at) >= PICK_UP_MS;
}

// What makes a case another one: not when it was last seen, nor the days that count down.
export function caseNews(c) {
  const without = (from, names) => Object.fromEntries(Object.entries(from || {}).filter(([name]) => !names.includes(name)));
  const last = { ...without(c.last, ["seq", "at"]), data: without(c.last?.data, ["days"]) };
  return { ...without(c, ["updated_at", "entries"]), last };
}

// When what the case is about ends, for a certificate or a key that runs out.
export const caseEnds = (c) => c.last?.data?.ends_at || c.last?.data?.not_after || null;

// A short mark that differs when anything about an item does (cyrb53; no secret is in play).
export function stateOf(item) {
  let a = 0xdeadbeef;
  let b = 0x41c6ce57;
  for (const char of JSON.stringify(item)) {
    const code = char.codePointAt(0);
    a = Math.imul(a ^ code, 2654435761);
    b = Math.imul(b ^ code, 1597334677);
  }
  a = Math.imul(a ^ (a >>> 16), 2246822507) ^ Math.imul(b ^ (b >>> 13), 3266489909);
  b = Math.imul(b ^ (b >>> 16), 2246822507) ^ Math.imul(a ^ (a >>> 13), 3266489909);
  return [b, a].map((part) => (part >>> 0).toString(16).padStart(8, "0")).join("");
}

export const newsState = (source, item) => stateOf(source.news ? source.news(item) : item);

// The list of what was set aside when it could not be read again: what is over by now is back.
export const keptLater = (later, now) => later && {
  ...later, items: later.items.map((m) => ({ ...m, away: m.away && Date.parse(m.until) > now })),
};

// What the person set aside (``later`` of /api/core/later) says of one thing: ``until`` when it is
// away, otherwise the ``choices`` to set it aside; ``over`` when its week is over. Anything that
// changed on it gives another ``state``, and then it waits again. What ends or is due before it
// would come back is not set aside.
function laterOf(later, { key, source, item, state }) {
  if (!later) return null;
  const mark = later.items.find((m) => m.item === key && m.state === state);
  const end = source.ends ? source.ends(item) : item.expires_at;
  const ends = end ? Date.parse(end) : Infinity;
  const inTime = ({ until }) => Date.parse(until) < ends;
  if (mark?.away && inTime(mark)) return { until: mark.until };
  return { choices: (mark || later).choices.filter(inTime), over: Boolean(mark && !mark.choices.length) };
}

// Every single thing of the lists ({source, items, later}), in the order to handle them: by the
// rank of the source (who waits for a decision goes first), then the oldest. ``running`` is what
// the person does not have to do anything for, ``aside`` what they set aside, by when it is back.
export function arrange(lists, now) {
  const waits = [];
  const running = [];
  const aside = [];
  for (const { source, items, later } of lists) {
    for (const item of items || []) {
      const entry = { key: `${source.id}:${source.key(item)}`, source, item, at: source.at(item), state: newsState(source, item) };
      if (source.waits && !source.waits(item, now)) {
        running.push(entry);
        continue;
      }
      entry.later = laterOf(later, entry);
      (entry.later?.until ? aside : waits).push(entry);
    }
  }
  const order = (a, b) => a.source.rank - b.source.rank || String(a.at).localeCompare(String(b.at));
  const back = (a, b) => a.later.until.localeCompare(b.later.until) || order(a, b);
  return { waits: waits.sort(order), running: running.sort(order), aside: aside.sort(back) };
}

// What a card was drawn from.
export const drawnFrom = ({ item, later }) => JSON.stringify(item) + (later ? JSON.stringify(later) : "");

// What changes on the page: the keys that go and those to draw (new or different). ``shown`` maps
// the keys on the page to what they were drawn from.
export function changes(shown, entries) {
  const next = new Map(entries.map((e) => [e.key, drawnFrom(e)]));
  return {
    gone: [...shown.keys()].filter((key) => !next.has(key)),
    draw: entries.filter((e) => shown.get(e.key) !== next.get(e.key)).map((e) => e.key),
  };
}
