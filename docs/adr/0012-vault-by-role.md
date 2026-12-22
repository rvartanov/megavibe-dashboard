# ADR 0012: The vault arranged by role

- Status: accepted, 21-12-2026 (the maintainer asked for it: the vault holds everything mixed
  together; arrange it per role, with read and write access per folder, group of folders or
  item, fitting the role layout)
- Builds on: [ADR 0003](0003-roles-and-entities.md) (roles, grants with a mode, assignments),
  [ADR 0011](0011-one-product.md) (Roles and Vault pages), `docs/domains/security.md`
- Nederlands: [0012-vault-by-role.nl.md](0012-vault-by-role.nl.md)

## Context

The vault came over from the Secrets Service as it was: folders that grew per tool and per
moment, and access held by single tokens (each imported token became its own agent with its
own grants). Nobody can see at a glance which role needs which secret, and revoking a role
does not clearly end its access to secrets. Access can be given per folder (a folder covers
its subfolders), not per item.

## Decision

1. **Layout.** Top-level folders follow who uses a secret:
   - `roles/<role>/` for the secrets one role works with (for example `roles/concierge/`);
   - `shared/<topic>/` for secrets several roles use, with a topic name, not a tool name;
   - `people/<name>/` for a person's own secrets, readable by that person only;
   - `mvd/` reserved for MVD's own settings secrets (ADR 0011 decision 8).
   A secret lives in one place. Subfolders are free inside these.
2. **Access belongs to roles.** Vault rights are grants on a role, not on a token or an
   agent; an entity reaches a secret only by filling a role. Ending an assignment ends the
   access. The imported per-token grants are moved onto roles in one transaction per
   credential: the assignment is made and the existing credential is bound to it (same
   digest, expiry and revocation, so the client changes nothing) before its direct grants
   are removed.
3. **Two levels, three reaches.** *Read* is `security.folder.read` plus `security.secret.read`;
   *write* adds `security.secret.write` and `security.folder.create`. Each can be given on:
   a folder (covers its subfolders, which is also how a group of folders is given: a common
   parent, for example `shared/`), or one item. An item gets its own scope inside its
   folder's scope, written so that it can never be mistaken for a subfolder; a grant on the
   folder therefore still covers the item, and exceptions work as before. The core
   permission check is unchanged.
4. **On the Roles page.** A role's detail has a Vault card: rows of place (picker over folders
   and items), level (read or write) and mode (free, report, approve), saved with the normal
   grant routes. The Vault page shows per folder and item which roles reach it.
5. **Moving without breaking anything, and without reaching further.** Values are encrypted
   bound to their place, so a move decrypts and re-encrypts inside one transaction
   (`security.secret.move`, risky, audited with old and new place, never the value). The move
   keeps the *effective* access of the item exactly:
   - Before the move MVD computes who reaches the item now (per principal and per credential,
     read and write, exceptions and token restrictions included) and who would reach it at
     the new place. Anyone the new place would add (a wider grant, a lost exception) is shown
     in the proposal and the move is refused until the maintainer accepts that, or an
     exception keeps them out.
   - Anyone who reaches it now keeps reaching it: their grant gets the same reach on the new
     place (an item scope, never the whole destination folder), and a credential restricted
     to the old folder gets the new item scope added to its restriction, nothing wider.
   - Each moved item keeps its old address as an alias: the API and the Secrets Service
     compatibility API resolve the old folder and name to the new place and check access
     there.
   - The audit log counts alias use per caller. An alias is removed only when the maintainer
     confirms it, from a report with the last use per caller; never on a timer, because
     a client that reads once a month looks idle without having moved.
6. **Order.** (a) An inventory of folder and item names (never values) and of which callers
   read what in the last 30 days, kept outside the repository; (b) a proposal table "item →
   new place → roles" for the maintainer; (c) the build (item scope, move with alias, Vault
   card); (d) a rehearsal on a copy of the vault; (e) the move, then grants onto roles, then
   alias clean-up on the maintainer's word.

## As built (22-12-2026)

- The item scope is `vault:<folder>/%2F<mark>`, with the keyed mark of the item instead of its name, so
  grants and the audit log hold no item names.
- "Readable by that person only" for `people/<name>/` is the start: the person may give a role access.
- `security.secret.move` is needed at both places. Only a person in their own name accepts that others get
  access, and only what they could give with a grant; an agent can only keep them out. Removing an old address is an action of its own
  (`security.alias.remove`) that a person decides.
- Not built yet: the Vault page does not suggest a role's folder for a new secret, and binding an
  imported credential to a role (decision 2) is part of the move itself (step e).

## Consequences

- The build touches secrets and access: every step gets an independent review before merge.
- Names of real folders, items, roles and services stay out of the repository; the proposal
  table lives in the maintainer's private documents.
- New secrets are created under the layout from the start; the Vault page suggests the folder
  of the role the person is working for.
