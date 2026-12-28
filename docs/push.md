# MVD as an app, and push messages

ADR: [0014](adr/0014-app-and-push.md). Mail to a person: [mail.md](mail.md). Nederlands: [push.nl.md](push.nl.md).

## For a person

1. Open MVD on its https address. On an iPhone or iPad: Share, Add to Home Screen, then open
   MVD from the Home Screen (iOS only offers push to an installed web app).
2. Go to **Notifications** (top bar) and choose **Turn on notifications on this device**.
3. **Send a test** to see it arrive. Every device you turned on is listed; remove one there.
4. **Quiet hours** (default 23:00 to 08:00, the time zone of the device you turned on first):
   a message waits until they end, unless it is urgent.

5. **What you get, and how**: per kind (approvals, mentions and private messages, tasks, cases,
   monitoring, messages from agents) choose push, mail, both or nothing. Approvals and
   monitoring start on both, the rest on push. A change to how you sign in always reaches
   you, and so does a monitoring problem of severity 1.

With push chosen and no device, or when no device took a message after three tries, it goes by
mail to your confirmed address. A mail that fails is tried again later, up to five times.

## For an agent or a person sending

- MCP tool `notify_person` with `to` (a person's name), `title`, `text`, optional `link`
  (inside MVD: `#/...` or `/...`) and `urgent`.
- `POST /api/core/push/send` with the same fields.
- Needs `core.push.send` on `principal:<id>` (or unscoped); `urgent` also needs
  `core.push.urgent`. The Concierge role template has `core.push.send`.
- At most 10 messages per sender per person per hour; then one "more waiting" message, the
  rest is dropped. Messages go to people only.

The person may have chosen mail or nothing for messages from agents; the outcome is then
`queued` or `off`.

## Notices MVD sends itself

- A domain calls `core.push.event(person, kind, title key, link, subject)` in the transaction
  of what happened. The notice has a fixed title in NL and EN, a name (who or what) and a link;
  it never holds text someone wrote.
- Events wait 30 seconds for others and then go out as one message; events in the quiet hours
  go out together when those end. Several kinds in one message give the number per kind.
- At most 10 such messages per person per hour. What comes after that waits for the next one,
  so nothing is lost. An urgent event goes at once and on its own, and does not count.
- With a `ref`, a person hears about the same event once, also after a retry.

Who gets what:

- **Mentions, private messages, tasks in a conversation**: the person it is for, also when it was
  posted through the hub's `/v0` API; never the writer. A task that also names its assignee is
  one notice.
- **Cases**: when a case opens, the people in the Concierge role or in a role with
  `concierge.case.watch`; when no person fills one, the maintainer. A monitoring incident is no
  second notice through its case. With
  [the agents first](domains/concierge.md) only when nobody is on it in time or you have to do
  something, and then also how it ended; what to do and how it was solved come by mail too, unless
  you chose nothing.
- **Monitoring**: the people on Settings › Notices (default the maintainer): a problem, that it
  is still there, and its recovery. It opens the page of that problem, where it can be given to
  someone. The mail with the details goes to those who chose mail or
  both, or have no device. Severity 1 goes at once, by push and by mail, also in quiet hours and to
  who chose push only or nothing.
  An address set on the server (`MVD_MONITORING_*`) keeps getting every mail. With
  [the agents first](domains/monitoring.md#the-concierge-and-the-agents-first) a problem is told
  only when nobody is on it in time or when you have to do something. How it ended is told only
  after such a notice, and always at severity 1; how it was solved comes by mail alone, or by push
  when no mail is set up.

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
