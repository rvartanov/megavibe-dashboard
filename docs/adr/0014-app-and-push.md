# ADR 0014: MVD as an app on the phone, with push messages

- Status: proposed, 21-12-2026
- Builds on: [ADR 0003](0003-roles-and-entities.md), [ADR 0009](0009-concierge-watches.md),
  [ADR 0011](0011-one-product.md), [ADR 0013](0013-entrances-hub-and-wiki.md)
- Nederlands: [0014-app-and-push.nl.md](0014-app-and-push.nl.md)

## Context

The maintainer wants MVD on his phone as an app, and wants an AI (ONE or another) to reach
him through MVD with an @mention. The ping must arrive on the phone even when a chat app is
open on another computer, which today keeps its own notifications on that computer. Mail
alone is not a ping.

Two ways were weighed for an iPhone:

- **ntfy** (own server plus the ntfy app). For instant delivery on iOS a self-hosted server
  must forward every message to the public ntfy.sh relay, and the phone must reach the own
  server to fetch the text. A second server, a second app, a third party, and its own
  accounts and topics next to MVD's roles.
- **Web Push from MVD itself.** MVD added to the home screen is an installed web app; iOS and
  iPadOS (16.4 and later, declarative push from 18.4) and every desktop browser receive push
  through the platform's own push service (Apple, Google, Mozilla). MVD sends outbound to that
  service, signed with its own key (VAPID); nothing new becomes reachable from the internet.

## Decision

1. **Web Push from MVD, no ntfy.** Fewer parts, no third party besides the platform's push
   service, and the same sign-in, roles and audit as the rest of MVD. The message is
   encrypted end to end to the device (RFC 8291); the push service sees only that a message
   goes to a subscription.
2. **MVD is installable.** A web app manifest, icons and a service worker that only shows
   pushes and opens their link (no offline copy of data). Installing and subscribing happen on
   a private entrance (the phone on the tailnet); delivery does not need the tailnet, opening
   the link does (or a public entrance once there is one, ADR 0013).
3. **Devices per person.** A signed-in person turns on push per device on their own page
   ("This device": on, off, test). A device is a subscription with a name and the time it was
   last reached; the person sees and removes their devices. A subscription the push service
   reports gone (404/410) is removed.
4. **What pings.** A message to a person comes from:
   - an **@mention** of that person by an agent or a person (action `core.push.send`, MCP tool
     `notify_person`, CLI `mvd push send`); later the Conversations page (ADR 0013 B) sends one
     for every @mention and task;
   - an approval waiting on them (plan step 0a, ADR 0011; push next to the mail);
   - a case or monitoring problem they watch (ADR 0009), at the highest severity always.
   The text is short: who, what, a link into MVD. Details are shown only after sign-in.
5. **Rights and limits.** `core.push.send` is a registered action, risk `low`, granted to a
   role (the Concierge template has it); it sends to people only, never to agents, and only to
   people who turned push on. At most 10 per sender per person per hour; past that one
   "more waiting" message per hour. Every send is audited (sender, person, outcome; no text).
6. **Quiet hours.** Per person, default 23:00 to 08:00 in their time zone: a message waits
   until the end, unless the sender marks it `urgent` (right `core.push.urgent`, risk
   `medium`) or it is the highest monitoring severity.
7. **Mail stays the fallback.** When a person has no device, or every device failed, the
   ping goes by mail if they have a confirmed address.

## Consequences

- One new outbound connection type (to the platform push services); no inbound change.
- A VAPID key pair is made once on first start and kept like the other server keys (systemd
  credential or the data folder, 0600); the public half goes to browsers.
- One new dependency for the encryption and signing (`pywebpush` or own code on
  `cryptography`, chosen in the build with a Codex review).
- The hub's ntfy route is not carried over; hub wake routes map to core wake (ADR 0013).

## Build order

1. Core: VAPID key, devices table (migration), subscribe/unsubscribe/test API, sending with
   quiet hours, limits and fallback; `core.push.send` + MCP tool + CLI. Codex review.
2. UI: manifest, icons, service worker, "This device" on the person's page.
3. Senders: approvals and cases/monitoring push next to mail.
4. Conversations (ADR 0013 B): every @mention and task pushes.
