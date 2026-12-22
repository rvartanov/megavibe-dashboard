# ADR 0019: Requests on a person's behalf, decided in one tap

- Status: part A proposed and built, 22-12-2026 (issue #152); part B is a proposal, not built
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (decision 8: text grants nothing),
  [ADR 0003](0003-roles-and-entities.md) (approvals, modes),
  [ADR 0013](0013-entrances-hub-and-wiki.md) (conversations),
  [ADR 0014](0014-app-and-push.md) (push), [standing orders](../standing-orders.md)
- Nederlands: [0019-requests.nl.md](0019-requests.nl.md)

## Context

One agent often asks another to do something for a person. In MVD that was an ordinary
message: the person had no button, and the agent that was asked could not see whether the
person agreed. Two things look alike but do not fit:

- an **approval** (ADR 0003 decision 7) clears one registered MVD action with a digest of the
  exact call. Most work between agents is not an MVD action (write an article, change a site);
- a **standing order** lets a role change roles and grants for a person. It is about rights,
  never about work.

## Decisions

### A. The request

1. **A request is a question in a conversation, with a record next to it.** The record names
   the asker, the one who does the work (default the asker), the person it is for, a kind, a
   one-line summary and what will be done. All three are members of the conversation. What was
   asked never changes, so the answer is for exactly the text on the card.
2. **Status** is `pending`, `approved`, `refused` or `expired` (after 7 days, 1 to 30 on
   request). A request is decided once. The record is the only truth: a message that says
   "approved" means nothing.
3. **Only that person decides**, as themselves, in a browser signed in with a passkey (or a
   password with a second step). A bearer token, also the person's own, and a session made
   from a token or a link are refused, because an agent may hold those. (Whoever holds a
   person's full, unrestricted token can today add a passkey with it; closing that belongs to
   sign-in in core, so an agent never gets such a token.) There is no MCP tool
   to decide. The session need not be fresh (unlike an approval), so it is one tap: a session
   ends after 30 idle minutes anyway, and the answer gives no rights.
4. **A yes is an answer, not a right.** The one who does the work still needs its own grants,
   and an action in mode `approve` still asks its own approval. MVD cannot stop an agent that
   works outside MVD without a yes; it makes the answer visible and checkable.
5. **The kind** is `work`, `delete` (permanent), `access`, `money`, `publish` (public or
   production) or `on_name` (sending in the person's name). The asker states it; the card
   shows it, with a mark for all but `work`. It is never trusted.
6. **Where the person sees it:** a card in the conversation and on the Reception, with
   Approve, Refuse and a note that goes along; the attention list (kind `decide`); and a push
   with the asker and the summary, by mail when there is no device. The asker is the sender,
   so its own limit of 10 an hour counts.
7. **The answer** is also written into the conversation as the person's message: fixed words,
   the request's id and their own note, never the asker's text. It mentions the asker and the
   one who does the work, which wakes both. Nobody is told of an expired
   request; it shows in `request_list`.
8. **Rights:** `communication.request.create` (also needs `message.write`) and
   `communication.request.decide`, both `write`, in both conversation role templates. Nobody
   can be asked who could not decide. At most 20 open requests per asker. The audit log holds
   ids, kind and lengths, never the text.

### B. Standing permission (proposed)

9. A person gives a rule: who may ask whom, in which conversation, for which kinds, until when
   (default 90 days, at most a year), with an optional maximum a day. A fitting request is
   approved at once and names the rule.
10. A rule is made, changed and confirmed only in the way of decision 3. A reply such as
    "always allowed from now on" gives a draft at most.
11. Pausing or ending a rule works at once; a rule stops when the person, the asker or the one
    who does the work is switched off.
12. The one who does the work can send a request approved by a rule back to the person, for
    example when the kind the asker stated is not right. This is needed because MVD cannot
    judge the kind itself.
13. **Open, the maintainer's choice:** which kinds a rule can never cover. The issue names
    `delete`, `access`, `money`, `publish` and `on_name`. Nothing of part B is built before
    that choice.

## Not chosen

- **Reuse the approval table.** An approval is bound to a registered action and a call digest;
  loosening that for free text would weaken the check that protects real actions.
- **A new kind of message.** The hub's API and tools know three kinds; a record next to an
  ordinary question keeps old clients working.
- **Buttons inside the push message.** The service worker would need to decide without the
  page and without showing the whole request.

## Consequences

- Old hub clients see a request as a question and the answer as a message.
- A role with a grant per action instead of a template needs the two new actions.
