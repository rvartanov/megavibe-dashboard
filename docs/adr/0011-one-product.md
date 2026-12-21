# ADR 0011: MVD as one product: navigation, screens and settings

- Status: accepted, 21-12-2026 (the maintainer asked for it: MVD is a skeleton with loose parts;
  it must become one whole with every screen and setting in it)
- Builds on: [ADR 0001](0001-mvd-monorepo.md), [ADR 0003](0003-roles-and-entities.md),
  [ADR 0004](0004-concierge.md), [ADR 0006](0006-central-routes-dns-certificates.md),
  [ADR 0008](0008-focus.md), [ADR 0009](0009-concierge-watches.md)
- Changes: ADR 0001 decision 7 ("the Concierge is a fixed chat panel"): the panel opens on
  request. The monitoring registry file of `docs/domains/monitoring.md` moves into the database.
- Detail: [docs/design/product.md](../design/product.md) (every screen, every setting, build plan)
- See also: [ADR 0012](0012-vault-by-role.md) (the vault arranged by role)
- Nederlands: [0011-one-product.nl.md](0011-one-product.nl.md)

## Context

An audit of main on 21-12-2026 (every page at phone and desktop width, every route, action,
command and setting) showed a working core with loose parts around it:

- Three menu entries (Communication, Documentation, AI) open an empty page that says the
  domain has not moved yet; the Reception shows them as tiles.
- Much that exists in the API has no screen: people and agents, their tokens, estate services
  for single sign-on, the audit log, reports, decided approvals.
- "Settings" is the Roles page only. Mail, notices, DNS, the monitoring checks, the vault and
  the background timers are set in environment variables, credentials or a TOML file; no page
  shows what is set up or what is missing.
- The System page is one long scroll with three forms open on an empty install; the
  Concierge panel is always open, also when no AI fills the role; passkeys and sign-out are
  loose buttons in the top bar.

## Decision

1. **Three groups, after the questions of ADR 0008.** The menu is Reception, then *Estate*
   (Monitoring, Machines, Domains and DNS, Services, Vault), *AI* (Concierge, Agents),
   *Access* (People, Roles, Log), then Settings. The phone bar is Reception, Monitoring,
   Machines, Concierge, More. A domain names its group in its menu entries (`NavItem.group`).
2. **Nothing is shown that is not built.** A domain without a working page gives no menu entry
   and no Reception tile. Until the hub and the wiki move in (#52), they are rows with a link
   on the Services page (ADR 0008 decision 3: link, do not copy).
3. **The Reception is the overview.** In this order: what waits on me (approvals, proposals,
   cases, unread Concierge answers), the estate (checks, machines, certificates: the
   exceptions only), the agents (who fills which role, last seen), recent changes. It is put
   together in the browser from the domains' own lists; the `ui` domain imports no domain.
   On an empty install a setup checklist comes first.
4. **The Concierge page is its home; the panel opens on request.** The panel is closed by
   default, remembered per browser, absent on a phone (the Concierge is a tab there). When no
   one fills the role, the page and panel say so in one line and stay usable (ADR 0004).
5. **Account is not Settings.** Passkeys, password and second step, mail address and language
   are on Account, from the account menu. Settings is the server only.
6. **One page per thing, one address per thing.** Machines, agents, people, roles, checks and
   cases each have a list and a detail page (`#/machines/server-a`). A page shows state first;
   forms open behind a button.
7. **Settings live in the database, the environment wins.** Core keeps a `setting` table; a
   domain declares its settings (key, type, default, label, check) in its domain contract.
   `core.settings.read` reads them, `core.settings.manage` (risky, fresh strong sign-in, not
   proposable) changes them; the audit log names the key, never a value. A value set in the
   environment or a systemd credential keeps working, shows as "set on the server" and cannot
   be changed from a page, so a running install needs no import.
8. **Secrets are write only.** A secret setting (SMTP password, DNS provider key) is never
   shown back. It is kept in the vault, in a folder reserved for MVD, through a small port in
   core that the security domain implements. The vault's own key is never set from a page.
9. **Monitoring checks move into the database.** Systems and checks become tables with the
   same fields and checks as the registry file; monitor types stay code, never a free command.
   A one-time import with a preview keeps ids, so history and open incidents stay attached;
   after that the file is ignored. Checks are added on Monitoring › Checks with a typed form,
   "Test now" and "Pause until". `monitoring.registry.manage` is risky. Monitoring sends its
   mail through the core mail settings.
10. **What stays outside a page.** Program paths and ports of the server process, the vault
    directory and key, the CLI language and token stay deploy-time; Settings shows their status
    and how to fix a missing one, never a value.

## Consequences

- The build is a row of small pull requests (docs/design/product.md section 6). Those that
  touch access, secrets or a migration get an independent review before merge.
- After the screens (PRs 2 to 13) MVD is one whole for daily use; PRs 14 to 21 bring every
  setting in.
- Parked, with a place in the menu reserved: the hub as Conversations (#52), the wiki, tasks
  (#20), machine access per role (#102), GitHub as a connection (#103).
