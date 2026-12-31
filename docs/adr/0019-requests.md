# ADR 0019: Requests on a person's behalf, decided in one tap

- Status: proposed and built, 22-12-2026 (issue #152)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (decision 8: text grants nothing),
  [ADR 0003](0003-roles-and-entities.md) (approvals, modes),
  [ADR 0013](0013-entrances-hub-and-wiki.md) (conversations),
  [ADR 0014](0014-app-and-push.md) (push), [standing orders](../standing-orders.md)
- Extended by: [ADR 0025](0025-waiting-list.md) (options, taking back, one list)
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
   from a token or a link are refused, because an agent may hold those. There is no MCP tool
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
   can be asked who could not decide. At most 50 open requests per asker. The audit log holds
   ids, kind and lengths, never the text.

### B. Standing permission

9. **A person gives a rule while approving a request**: "do not ask again". It repeats that yes
   for **exactly the same request**: the same summary and action letter for letter, kind, asker
   and one who does the work; in the same conversation, for 30, 90 (default) or 365 days, at most
   10 times in 24 hours (1 to 100). It is approved at once, names the rule and wakes the one who
   does the work. One other letter, or a use above the limit, asks the person as usual.
10. **Never covered: `delete`, `access` and `money`** (the maintainer's choice, 22-12-2026). The
    store refuses such a rule too. `publish`, `on_name` and `work` can be covered.
11. **Giving a rule and going on after a pause** ask what decision 3 asks, from the last 15
    minutes. A reply such as "always allowed from now on" makes no rule. Pausing and ending work
    at once, from any session of the person; they only take away. A rule never changes. At most
    one rule covers a request: a new one takes the place of the old, so limits never add up.
12. **A rule does nothing** while the person, the asker or the one who does the work is switched
    off or not in the conversation, or while the person has no right to decide there.
13. **MVD cannot judge the text or the kind**, and the asker writes both, often for work it does
    itself. A rule for a whole kind would let it file something about money as `work`. That is why
    a rule holds one text that the person has read, and nothing the asker can fill in later. A
    request with a `reason` or a `source` (ADR 0025) is therefore always asked, also when its
    summary and action are those of a rule, and no rule can be made from it. What
    remains is a text that points elsewhere ("do what we agreed"): the page says to give a rule
    only when the text itself says all that happens. Actions that MVD does itself never go by a
    request: they keep their own grants and approvals (ADR 0003), which name the real action.
14. The one who does the work can hand back a request that a rule approved (`request_return`): the
    person decides after all, sees the reason, and their rules for that asker and worker pause
    until they let them go on. A yes by a rule still gives no rights (decision 4).
15. The Approvals page lists the person's rules with the whole text, how often each was used, and
    Pause and End. The Reception shows what was approved without asking, one line per rule, until
    the person says "Seen" in a strong sign-in; it is read from the requests, so no asker can hide
    or bury a use. A push message tells the first use of a rule in each clock hour. The audit log names
    the rule at every request it approved.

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
