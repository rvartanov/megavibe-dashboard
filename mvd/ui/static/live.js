// Keeps an open page up to date: asks every few seconds for a mark that is another one after
// any change in MVD, and only then has the lists read again. These reads say that MVD does them
// by itself, so the session still ends when the person does nothing. Plain ES module.
export const EVERY_MS = 3000;
// Some things change only because time passes (a request that ends, a case nobody picks up).
export const AT_LEAST_MS = 60_000;

// ``json`` for a read the page does by itself.
export const inBackground = (json) => (url) => json(url, { headers: { "MVD-Background": "1" } });

// ``changed(mark, timed)`` reads the lists again (a promise; false when one failed, then it is asked again);
// ``timed`` when nothing changed and only time passed. ``state(name)`` hears "live", "offline" or
// "signin" (the session ended). ``wake()`` starts it again after a sign-in.
// ``again()``: look at everything once more, soon.
// ``released(version)`` hears which release MVD runs.
export function keepLive({ json, changed, state, released }) {
  const read = inBackground(json);
  let mark = null;
  let readAt = 0;
  let busy = false;
  let ended = false;
  const visible = () => document.visibilityState === "visible";
  async function look() {
    if (busy || ended || !visible()) return;
    busy = true;
    try {
      const { mark: now, release } = await read("/api/core/changed");
      released(release);
      if (now !== mark || Date.now() - readAt >= AT_LEAST_MS) {
        // What could not be read is tried again at the next look.
        if ((await changed(now, now === mark)) !== false) mark = now;
        readAt = Date.now();
      }
      state("live");
    } catch (error) {
      ended = Boolean(error.signin);
      state(ended ? "signin" : "offline");
    } finally {
      busy = false;
    }
  }
  setInterval(look, EVERY_MS);
  document.addEventListener("visibilitychange", look);
  window.addEventListener("online", look);
  return { wake: () => { ended = false; }, again: () => { mark = null; } };
}
