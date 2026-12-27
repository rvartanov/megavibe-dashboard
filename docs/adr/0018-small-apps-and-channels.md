# ADR 0018: Small apps, podcasts and message channels: what MVD does and does not take in

- Status: accepted, 22-12-2026 (the maintainer's choice; design only; issues #11, #12 and #15); decisions 4 to 7 changed
  27-12-2026 by [ADR 0027](0027-modules.md)
- Builds on: [ADR 0002](0002-connections.md), [ADR 0004](0004-concierge.md) (decision 6),
  [ADR 0005](0005-single-sign-on.md), [ADR 0007](0007-agent-identity.md),
  [ADR 0008](0008-focus.md) (the test in decision 4),
  [ADR 0014](0014-app-and-push.md) (push, with mail as the fallback)
- Nederlands: [0018-small-apps-and-channels.nl.md](0018-small-apps-and-channels.nl.md)

## Context

Three older wishes from 12-12-2026 predate the focus of MVD (ADR 0008, 19-12-2026): a page for
podcasts (#11), "spaces", small private apps that agents build and fill (#12), and WhatsApp or
other channels for notifications (#15). ADR 0008 decision 4 asks of anything new: is it about
the estate as a whole, about AI acting on it, or about who may do what? If it only repeats an
existing product, it stays out.

| Wish | Test | Outcome |
|---|---|---|
| Podcast page with a player | No. A podcast app already does this. The server behind it is a service of the estate. | Out; the service itself is in the overview |
| Spaces | No. Building, hosting and versioning personal apps is a product of its own. Who may use such an app, and whether it runs, is about the estate. | Out; an app joins as a service |
| Reaching a person with an alert | Yes. | In, and already there: push, then mail |
| WhatsApp and other outside channels | Only when push and mail do not reach someone. | Not now; rules below |

## Decisions

### Podcasts

1. **MVD gets no podcast page.** The feeds stay static files, managed by whoever makes them.
   Listening and subscribing happen in a podcast app.
2. **The podcast server is a service like any other**: a row with a link on Services and a
   check in Monitoring.
3. **Sharing a private feed through a secret, revocable address per listener** belongs to the
   podcast server. If it is wanted, it gets its own small design and security review there.

### Spaces

4. **MVD runs no apps of others.** It does not build, host or version them and gets no store
   for their data or media. Code that an agent generates must never run on the address where
   people sign in and where the vault and approvals live.
5. **A small app is a service of the estate.** It has its own address, its own system user, and
   its own data and backup. From MVD it uses what exists: a row on Services, sign-in through
   MVD (ADR 0005), a check, and a route.
6. **An agent fills the app through the app's own API or MCP server**, and proves who it is with
   a token from MVD (ADR 0007). MVD does not pass the app's actions on. If that is ever needed,
   it goes through the manifest and permissions of ADR 0002, not a second way.
7. **Look again only when two such apps exist** and repeat the same work. The first answer is
   then a shared template outside MVD.

### Message channels

8. **Push and mail are the only two ways to reach a person.** Both go through
   core, with its rights, limits, quiet hours and audit; no domain builds its own sender.
9. **A further channel needs a reason**: a named person whom push and mail do not reach, or
   push that measurably fails. Its costs and provider need the maintainer's yes.
10. **If one comes, it only sends**, as one more way out of the push queue:
    - through the provider's official interface, never an unofficial bridge to a personal
      account: that breaks the terms and can read every chat of the account;
    - per person, off by default, with a confirmed number and an off switch;
    - only a title and a link into MVD; the sign-in details of the channel stay in the vault.
11. **An outside message is never an instruction.** WhatsApp and the like do not wake agents
    and do not answer an approval. Asking the Concierge something happens in MVD, where the
    sign-in proves who asks (ADR 0004 decision 6).

## Why not WhatsApp now

Checked on 22-12-2026. It adds a second message on the same phone that can already get push.

- Since 01-10-2026 Meta charges for utility templates and, above 1,000 a month per number, for
  service messages ([pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing)).
- The terms bar AI assistants as the main function, except in countries Meta lists
  ([terms, section 4.7](https://www.facebook.com/legal/Meta-Terms-for-WhatsApp-Business-Platform)).
  A line to the Concierge would depend on that exception.
- Unofficial apps risk a ban of the account
  ([WhatsApp help](https://faq.whatsapp.com/1217634902127718)).
- It does not help when MVD itself is down: the message would come from MVD. That case needs a
  watcher outside MVD.

## Consequences

- Nothing new is built from this ADR. The Services page (product.md, step 10) still has to be
  built; until then an app or the podcast server shows only in Monitoring.
- #11, #12 and #15 close with a link here. "Spaces" is off the parked list in
  [product.md](../design/product.md).
- The word "space" keeps one meaning in MVD: the space of a conversation.

## The maintainer's choice

All three stay outside MVD (chosen 22-12-2026). Not chosen: a separate product for spaces next
to MVD, or taking a part into MVD after all.
