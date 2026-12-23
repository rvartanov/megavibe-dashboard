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

// Every single thing of the lists ({source, items}), in the order to handle them: by the rank
// of the source (who waits for a decision goes first), then the oldest. ``running`` is what the
// person does not have to do anything for.
export function arrange(lists, now) {
  const waits = [];
  const running = [];
  for (const { source, items } of lists) {
    for (const item of items || []) {
      const entry = { key: `${source.id}:${source.key(item)}`, source, item, at: source.at(item) };
      (source.waits && !source.waits(item, now) ? running : waits).push(entry);
    }
  }
  const order = (a, b) => a.source.rank - b.source.rank || String(a.at).localeCompare(String(b.at));
  return { waits: waits.sort(order), running: running.sort(order) };
}

// What changes on the page: the keys that go and those to draw (new or different). ``shown`` maps
// the keys on the page to what they were drawn from.
export function changes(shown, entries) {
  const next = new Map(entries.map((e) => [e.key, JSON.stringify(e.item)]));
  return {
    gone: [...shown.keys()].filter((key) => !next.has(key)),
    draw: entries.filter((e) => shown.get(e.key) !== next.get(e.key)).map((e) => e.key),
  };
}
