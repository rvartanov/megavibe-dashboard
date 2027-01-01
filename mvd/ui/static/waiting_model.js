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

// What the person set aside (``later`` of /api/core/later) says of one thing: ``until`` when it is
// away, otherwise the ``choices`` to set it aside; ``over`` when it was away for a week already.
// Something new on it is another moment ``at``, and then it waits again. What ends before it would
// come back is not set aside.
function laterOf(later, { key, item, at }, now) {
  if (!later || !at) return null;
  const mark = later.items.find((m) => m.item === key && m.at === at);
  const ends = item.expires_at ? Date.parse(item.expires_at) : Infinity;
  const inTime = ({ until }) => Date.parse(until) < ends;
  if (mark && Date.parse(mark.until) > now && inTime(mark)) return { until: mark.until };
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
      const entry = { key: `${source.id}:${source.key(item)}`, source, item, at: source.at(item) };
      if (source.waits && !source.waits(item, now)) {
        running.push(entry);
        continue;
      }
      entry.later = laterOf(later, entry, now);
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
