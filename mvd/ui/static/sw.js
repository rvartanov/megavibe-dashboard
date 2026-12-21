// MVD's service worker (ADR 0014): it only shows push messages and opens their link. It keeps
// no copy of any page or data. The message format is Declarative Web Push, so a system that
// shows it by itself (Safari 18.4 and later) and this worker show the same thing.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let message = {};
  try {
    message = event.data ? event.data.json() : {};
  } catch {
    message = {};
  }
  const note = message.notification || {};
  const target = new URL(note.navigate || "/", self.location.origin);
  // Only links into MVD itself are opened, always on the address this device signed up on
  // (MVD may be reached under more than one address).
  const link = self.location.origin + target.pathname + target.search + target.hash;
  event.waitUntil(
    self.registration.showNotification(String(note.title || "MVD"), {
      body: String(note.body || ""),
      icon: "/static/icons/icon-192.png",
      badge: "/static/icons/favicon-32.png",
      data: { link },
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const link = event.notification.data?.link || self.location.origin + "/";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((open) => {
      const same = open.find((c) => new URL(c.url).origin === self.location.origin);
      if (same) return same.focus().then((c) => c.navigate(link));
      return self.clients.openWindow(link);
    }),
  );
});
