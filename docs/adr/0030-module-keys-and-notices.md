# ADR 0030: Keys from the vault and notices for a module

- Status: accepted, 02-01-2027, with the advice of all five choices. The side of MVD needs no code; the work is at the end
- Builds on: [ADR 0027](0027-modules.md) parts D and E, [ADR 0012](0012-vault-by-role.md),
  [ADR 0028](0028-who-roles-connections.md), [monitoring](../domains/monitoring.md), [push](../push.md)
- Changes: ADR 0027 choice 5 and decisions 22 and 23 (below)
- Nederlands: [0030-module-keys-and-notices.nl.md](0030-module-keys-and-notices.nl.md)

## Context

The first module is a gateway to AI services. It wants to use keys from the vault of MVD, and to
tell people through MVD when something is wrong. ADR 0027 designed the first and left out the second.
Most of both is in MVD already, so this design adds rules and no new right, table or page.

## The choices

| | Question | Advice | Other option |
| --- | --- | --- | --- |
| 1 | How does a module get a key from the vault? | **It reads that one item with a role of its own.** A person says yes per key | It keeps its own keys, outside MVD, as now |
| 2 | MVD is away while the module restarts | **Connections with a key from the vault wait**, the rest works. No copy on disk for now | A sealed copy of at most 7 days: always up, but a secret outside the vault and a change of its own |
| 3 | MVD no longer accepts the module's own token | **It keeps its keys for 24 hours and warns**, then forgets them | Until it restarts (ADR 0027), or at once: an expired token then stops everything |
| 4 | How do faults of a module reach people? | **Through monitoring**: one check on its health | The module sends messages itself, with a right to send |
| 5 | And what is not a fault? | **Stays with the module**: security events, and its own keys that end soon | Through MVD as well |

## A key from the vault

1. **The right is the one that is there**: `security.secret.read`, on the scope of one item
   (`vault:<folder>/%2F<mark>`), never on a folder. It is risky, so a wildcard does not give it. Only the
   maintainer gives it, key by key. The module does not see the names of other items.
2. **A role and a token of its own.** The role holds only those rights, and seeing the name of those items, and is named when the module is
   approved, so turning the module off stops it. An agent fills the role; its token is in a file that only the
   user of the module can read. MVD opens a case a week before the token ends.
3. **The module asks with what exists**: `POST /api/security/secrets/read`. A person chooses in the module
   which item belongs to which connection, after a fresh sign-in. What is in the item never decides the
   address it is sent to.
4. **When**: at the start and every hour, spread out, and only what is in use. At most 20 keys: a
   new reader that passes 500 reads in 24 hours sets off the alarm of the vault.
5. **The value is never on disk, in a log or in a backup of the module.** When another value comes back, the
   module treats it as a new key, which can be of another account. It compares them itself; MVD needs no version number for that.
6. **In the log of MVD**: each read and each refusal, with the role, the time, the folder and the mark of the
   item. Never the value or the name. The vault shows who read an item last.
7. **What the module does with an answer**:

   | Answer | Meaning | The module |
   | --- | --- | --- |
   | 200 | the value | uses it |
   | 403, 404 | the right or the item is gone | forgets that value at once |
   | 401 | its token ended or was revoked, or the module was turned off | warns; forgets all values when this lasts 24 hours |
   | 429, 5xx, no answer | MVD is away, the vault is closed, or too many reads | keeps what it has and warns |

   A module that restarts without an answer waits for those connections only, and says so in its health.
8. **Turning a module off does not wipe its memory at once**, because it gets the same 401 as for an expired token.
   In a hurry: end the right to the key (403), or replace the key at the provider. Only the last one helps
   against a program that does not keep to the rules.

Only reading. A sign-in whose key changes with use, and the sign-in of a subscription, stay in the module.

## A notice through MVD

9. **A fault is a check, not a message.** The module answers `GET /health` in the
   [shape of our own apps](../domains/monitoring.md#the-health-answer-of-our-own-apps): `pass`, `warn` or `fail`, with a few
   parts of fixed names. MVD reads it with an `http` check (`health = true`, severity 2). No token and no right.
   Everybody can read the answer, so it has fixed words only: no names, accounts, addresses or error texts.
10. **Few mails come with it.** Two bad runs open a problem and two good ones close it; quiet hours hold; with
    "The Concierge and the agents first" people hear of it only when nobody took it up in time or when they have to do
    something, and a problem that is over before that is no mail.
11. **A known problem stays quiet**, with that same setting on, while somebody is on it: a note that says so, or a task that waits with a date, at most 14
    days. Otherwise there is one reminder a day.
12. **One problem at a time.** A second part that only warns is added to the problem without a new notice. When it gets
    worse, from `warn` to `fail`, there is one. If that proves too coarse, a module can report per part to a `push` check with
    `monitoring.observation.record` on `check:<id>`; that takes a right, so it waits until it is needed.
13. **Not twice.** Who chooses MVD for faults turns that kind off in the module. A person does that, it does not happen by itself.
14. **Security events stay with the module**: a changed passkey, password or link to MVD. They must also arrive when MVD is
    away or when that link is what changed. A key that ends within two weeks stays there too: as a check it would
    be a problem for two weeks and hide a real fault.

## What changes in ADR 0027

- Decision 22: after a 401 the module keeps its keys for 24 hours and not until it restarts.
- Choice 5 and decision 23: the sealed copy, advised there for a gateway, waits until a restart without MVD has proved to be a problem.

## Work

- **MVD**: no code. A page for builders with the table of decision 7 and the steps for the role; a test that follows one key from
  the yes to the end of the right.
- **The module**: a choice of the source per connection, reading and forgetting, and the health answer. Each with a second review.
- **The maintainer**: gives the role each key, and adds the check.

## Not chosen

- **A new right for modules** or an address of its own for keys: the same rule in two places.
- **Passing the traffic of the provider through MVD**, so that the module never sees the key: everything then stops with MVD (ADR 0027 decision 16).
- **A right to send people messages** (`core.push.send`): a module could then send ten an hour, without the agents first.
