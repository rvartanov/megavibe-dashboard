# MVD as an app, and push messages

ADR: [0014](adr/0014-app-and-push.md). Mail to a person: [mail.md](mail.md). Nederlands: [push.nl.md](push.nl.md).

## For a person

1. Open MVD on its https address. On an iPhone or iPad: Share, Add to Home Screen, then open
   MVD from the Home Screen (iOS only offers push to an installed web app).
2. Go to **Notifications** (top bar) and choose **Turn on notifications on this device**.
3. **Send a test** to see it arrive. Every device you turned on is listed; remove one there.
4. **Quiet hours** (default 23:00 to 08:00, the time zone of the device you turned on first):
   a message waits until they end, unless it is urgent.

With no device, or when no device took a message after three tries, it goes by mail to your
confirmed address. A mail that fails is tried again later, up to five times.

## For an agent or a person sending

- MCP tool `notify_person` with `to` (a person's name), `title`, `text`, optional `link`
  (inside MVD: `#/...` or `/...`) and `urgent`.
- `POST /api/core/push/send` with the same fields.
- Needs `core.push.send` on `principal:<id>` (or unscoped); `urgent` also needs
  `core.push.urgent`. The Concierge role template has `core.push.send`.
- At most 10 messages per sender per person per hour; then one "more waiting" message, the
  rest is dropped. Messages go to people only.

## How it works

- Web Push (RFC 8030) with the message encryption of RFC 8291 and the VAPID sender proof of
  RFC 8292, in `mvd/core/webpush.py`. The server key is derived from MVD's wrapping key: it is
  never stored and stays the same across restarts.
- A device address must be a push service of a platform (Apple, Google, Mozilla, Microsoft);
  MVD posts nowhere else. A device the service reports gone (404, 410) is removed.
- The message is Declarative Web Push (`{"web_push": 8030, "notification": {...}}`), shown by
  the system itself or by the service worker `/sw.js`, which only shows messages and opens
  their link inside MVD.
- The server's loop sends due messages every 20 seconds.
