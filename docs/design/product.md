# MVD as one product: screens, navigation and settings

The detailed design behind [ADR 0011](../adr/0011-one-product.md). Route names are relative to
`/api/<domain>`; "exists" means the route is in the code on 21-12-2026.

## 0. Principles for every screen

1. Every page answers one of three questions (ADR 0008): what is the state of the estate, what
   is AI doing on it, who may do what. The navigation has exactly those three groups.
2. A page shows state first and forms behind a tap ("Add ..." opens a sheet/dialog). No form
   is open by default on an empty page (today System shows three forms on an empty install).
3. Nothing is shown that is not built. No "not moved yet" tiles, no empty domain pages.
4. A missing server setting is never a blue banner naming an environment variable on a work
   page. The page shows a plain empty state with one link: "Set this up in Settings".
5. One list per thing: a machine, a person/agent, a role, a check, a case each have one list
   page and one detail page with a stable address (`#/machines/server-a`). Other pages link.
6. Every section and button is shown only when `GET /core/me` → `actions` holds its action;
   a button the person lacks is greyed with the reason only where it explains the page
   (otherwise absent). Risky steps ask for a fresh sign-in at the moment of the step.
7. Dense lists mark status with the design-system status icon plus accessible name; dates
   `dd-mm-yyyy`, times 24 h, relative ("4 min ago") only next to the absolute value.
8. Above every page stand Refresh and "Updated hh:mm", and Compact where sections stand next to
   each other (`page_tools.js`). Refresh keeps open what was open and warns before typed text is
   lost. Compact keeps one section open at a time; the choice is remembered per page on the
   device. A new group of sections takes `groupAttr`. Consent pages have none of this.
9. Adding to a list is a button that says what it adds and opens its form in place, with the
   cursor in the first field (`add_panel.js`): filled where adding is what people come for, plain
   where it is not. A row of tabs that does not fit a phone stays on one line and scrolls sideways.

## 1. Information architecture

### Navigation (desktop left rail, same order in the phone "More" sheet)

```
Reception                          (badge: number of things waiting on me)

SYSTEMS
  Monitoring                       status, incidents, checks
  Machines                         machines, their routes and certificates
  Domains and DNS                  domains, DNS (read only), all certificates
  Services                         the estate's services, link, single sign-on
  Vault                            secrets

AI
  Concierge                        cases, conversations, proposals
  Agents                           connected AI services: role, connection, wake, last seen

ACCESS
  People                           people and their sign-in state, tokens
  Roles                            roles, grants with mode, who fills them
  Log                              audit log and reports

Settings                           server settings and setup status
```

- **Phone bottom bar:** Reception · Monitoring · Machines · Concierge · More. "More" opens the
  full list above as a sheet (not a page). Reception carries the waiting badge.
- **Top bar:** "MVD" (home) · Concierge button (desktop: opens/closes the panel; hidden on
  phone, where Concierge is a tab) · account menu (person's name/initial). The account menu
  holds: Account, Language (NL/EN), Theme, Sign out. The Passkeys and Sign-out buttons go.
- **Empty domains.** Communication, Documentation and AI-as-a-domain-page are **hidden until
  built**: no nav entry, no Reception tile. Rule in core: a domain without a health function
  contributes no nav. Until the hub and wiki move (#52), they appear where they really are:
  as rows on **Services** with a link to their own address (ADR 0008 decision 3: link, do not
  copy). The "AI" nav *group* is real now because its two screens have working APIs.
- **Concierge: the page is the home, the panel is a shortcut.** The panel is **closed by
  default**, opened by the top-bar button, state remembered per browser. It shows only the
  person's current thread and a text box; "All conversations" links to the page. On phone
  there is no panel. When no entity fills `concierge`, the panel says in one line "No AI is
  connected; your message waits for whoever fills the Concierge role" and stays usable
  (ADR 0004 decision 9). This narrows ADR 0001 decision 7 ("fixed panel") to "panel on
  request"; record it in the new ADR (PR 1).
- **Account** (`#/account`, from the account menu, never in the nav): sign-in methods and
  language. "Settings" in the nav is the server only. The two are never mixed.
- **Approvals** have no page of their own: they are the first block of Reception ("Waits on
  you") and their history is in Log. One place to decide, one place to look back.
- **"Beveiliging en toegang"** is renamed to what it is: **Vault**. Access is its own group.

## 2. Screens, one by one

### 2.1 Reception (`#/reception`) — see section 4 and 5.

### 2.2 Monitoring (`#/monitoring`, tabs Status · Incidents · Checks)

Superseded in wording and layout by [monitoring.md](monitoring.md); the routes below stay.
- Purpose: is everything that is watched healthy, and what is watched.
- Status (default): the system tree, problems open, healthy branches collapsed to one line
  with a count; "Run checks now". Tap a system: its checks, last observation, 7-day history.
- Incidents: open first, then last 7 days; tap: timeline, close with reason; link to its case.
- Checks: the registry editor (section 3.3).
- Empty state: "Nothing is watched yet." + button "Add the first check" (and "Import the
  registry file" when one is configured). No environment variable names.
- Exists: `GET /status`, `GET /systems/{id}/history`, `GET /incidents`, `POST /checks/run`,
  `POST /incidents/{id}/close`. Missing: everything in 3.3.

### 2.3 Machines (`#/machines`, detail `#/machines/{name}`)
- Purpose: which machines are in the estate, does each agent report, what does each serve.
- List (default): one row per machine: status icon, name, last seen, agent version, counts
  "5 routes · 1 unmanaged · next certificate expires 12-02-2027", paused marker. Button
  "Add machine" → sheet with name → shows the one-time enrol code and the exact
  `mvd-agent enrol` command to copy.
- Detail, tabs: **Overview** (status, last report, new enrol code, remove machine) ·
  **Routes** (managed and unmanaged; add/edit → preview → apply; "go back one change";
  "resume" when paused; adopt an unmanaged site) · **Certificates** (host, issuer, expiry).
- The built-in "own Caddy" (single-machine install) appears as a first row "This server"
  with the same Routes tab, only when `MVD_SYSTEM_CADDY` is set. When it is not set the row
  and the banner are absent (this estate does not use it, ADR 0006 decision 9).
- Empty state: "No machines yet. Add the machine MVD runs on first." + Add machine.
- Exists: `GET/POST /machines`, `GET/DELETE /machines/{name}`, `POST /machines/{name}/code`,
  `GET /machines/{name}/routes`, `.../routes/preview|apply|resume`, `GET /routes`,
  `POST /routes/preview|apply|rollback`, `POST /intents/{id}/abandon`, `GET /discovery`.
  Missing: `POST /machines/{name}/routes/rollback` (only the own Caddy has a rollback route
  today); counts in the `GET /machines` rows (`routes`, `unmanaged`, `next_expiry`, `paused`).

### 2.4 Domains and DNS (`#/domains`, tabs Domains · DNS · Certificates)
- Purpose: which names the estate owns, where they point, when anything expires.
- Domains (default): the own list (name, registered?, note), "Add domain" behind a button.
- DNS: read only, per zone, public/private marker, "managed by MVD" marker. One button per
  zone: "Ask the Concierge to change a record" → opens the person's Concierge thread with a
  prefilled sentence (ADR 0006 decision 6; no editor). Empty: "No DNS provider is set up" +
  link to Settings › DNS.
- Certificates: every certificate over all machines, soonest expiry first, link to machine.
- Exists: `GET/POST /domains`, `DELETE /domains/{name}`, `GET /dns`, `GET /dns/managed`,
  `GET /certificates`. Missing: nothing (machine certificates must be included in
  `GET /certificates`; add a `machine` field if it only covers the own Caddy).

### 2.5 Services (`#/services`)
- Purpose: the overview of services of the estate (ADR 0008) and their single sign-on.
- Default: rows: name, address (opens in a new tab), SSO on/off, active. Tap: redirect
  addresses, "New secret" (shown once), disable. "Add service" behind a button.
- This is where the hub, the wiki, VibeSynergy etc. are visible until/unless they move in.
- Empty: "No services yet. Add one to give it a place here and, if you want, single sign-on."
- Exists: `GET/POST /core/services`, `POST /core/services/{name}/secret`,
  `POST /core/services/{name}/disable`. Missing: `url` and `label` on a service (today only
  name, redirect addresses, logout address); `PUT /core/services/{name}`, `.../enable`.

### 2.6 Vault (`#/vault`; old `#/security` redirects)
- As built (folders, items, search, read/write with a fresh strong sign-in). Changes: nav
  name "Vault"; empty state "The vault is not set up on this server" + link to Settings ›
  Vault (status and how to fix); the reserved folder `mvd/` (section 3.2) is shown with a
  lock and "used by MVD itself".
- Exists: `/security/folders`, `/folders/{f}/items`, `/secrets/read`, `PUT /secrets`,
  `/search`. An item has its own page ([ADR 0026](../adr/0026-vault-redesign.md)). Missing: nothing.

### 2.7 Concierge (`#/concierge`, tabs Cases · Conversations · Proposals)
- Purpose: what the Concierge watches, what was said, what it is asked to decide.
- Header line: who fills the role now ("agent `assistant-a`, last seen 14:02" / "Nobody: you
  handle this yourself") with link to Agents.
- Cases (default): open cases, newest signal first, last note, waiting approval; tap: signals,
  notes, add note, close with note, link to the subject (check, machine, certificate).
  Toggle "closed". Conversations: threads, unread first, new conversation behind a button.
  Proposals: queue with decide (only for whoever holds `core.proposal.decide`).
- Exists: `/concierge/cases*`, `/concierge/threads*`, `/concierge/ask`, `/core/proposals*`.
  Missing: `unread` count per thread in `GET /threads` if absent.

### 2.8 Agents (`#/agents`, detail `#/agents/{id}`)
- Purpose: which AI services are connected, as which role, how, and are they alive.
- List: each agent once, its other connections folded under it (ADR 0003 decision 19); name, role(s) it fills, connection kind (OAuth / token / secret URL), last seen,
  wake option, active. Button "Connect an AI service" → 3 steps on one sheet: name → role
  (the role `concierge` comes with MVD, `docs/domains/concierge.md`) → connection kind → credential shown once with
  copy-paste instructions per kind. This moves here from the Roles page.
- Detail: "May do" (per part of MVD: look, work, manage, and by name what comes on top; through which
  role or right; the exact rights under details; `GET /core/principals/{id}/may`, ADR 0028 decision 16),
  assignments (end one), credentials (renew, revoke; #101/#104 land here), wake
  (none / webhook / every N minutes, last wake, last seen), last 20 audit entries, deactivate. A paused agent can be removed
  (`#/agents/remove`: one or several, with what goes and what stays before the yes).
- Machine agents (`mvd-agent`) are not here: they are on Machines. Kind decides the list.
- Exists: `GET /core/principals`, `PUT /core/principals/{id}/active`,
  `GET/POST /core/principals/{id}/tokens`, `DELETE /core/tokens/{id}`, `GET /core/wake`,
  `PUT/DELETE /core/wake/{id}`, `POST /core/estate/roles/{id}/connections`,
  `DELETE /core/estate/assignments/{id}`. Missing: `last_seen_at`, `created_at`, `roles` in
  the principal JSON; `GET /core/principals/{id}`; `GET /core/oauth/connections` and
  `DELETE /core/oauth/connections/{id}` (see and end an OAuth connection);
  `GET /core/audit?actor=`.

### 2.9 People (`#/people`, detail `#/people/{id}`)
- Purpose: who can sign in and how safely.
- List: name, sign-in methods as icons (passkey, password+second step, mail confirmed), roles,
  last seen, active. "Add person" → name → one-time sign-in link shown once (today
  `mvd init` / `mvd link` only).
- Detail: "May do" as on an agent's page, roles and own grants (add/remove, scope, mode), tokens, "First sign-in link"
  (while the person cannot sign in yet), deactivate. Never shows or sets another person's password.
- Exists: principals/grants/tokens routes above. Missing: sign-in method summary per person
  (`methods: {passkeys: n, password, totp, email_confirmed}`) in `GET /core/principals/{id}`;
  `POST /core/principals/{id}/link` (a first sign-in link, only for a person without an
  own passkey, password, authenticator or mail address, so a maintainer never acts as someone with an account; recovery stays mail or
  the CLI `mvd link`): risky, fresh session, not proposable.

### 2.10 Roles (`#/roles`, detail `#/roles/{id}`)
- Purpose: the jobs in the estate and exactly what each may do.
- List: role, alias, description, filled by (names), number of grants, active. "New role" behind a
  button with presets: Read everything · Empty. The role `concierge` comes with MVD.
- Detail: grants table (template or action, scope, mode free/report/approve as a segmented
  control that saves directly), "Add grant" (pick template first, single action second),
  filled by (assign person / link to Agents to connect a service), disable role.
- Removed from this page: connecting a service and wake (now Agents).
- Exists: `/core/estate/roles*`, `/core/roles` (templates), `PUT /core/grants/{id}/mode`,
  `DELETE /core/grants/{id}`. Missing: `GET /core/actions` (registered actions with risk and
  label, for the picker) if the UI derives it from templates today.

### 2.11 Log (`#/log`, tabs Everything · Without asking · Decisions)
- Purpose: what happened, by whom, as which role; proof the chain is intact.
- Everything (default, the audit log): newest first, one compact line per entry: outcome, who,
  action, what it is about, with the time quiet. The line opens the exact record (outcome, exact
  name, action code, exact text), where "Show only this" filters on that name or action.
  Filters: who, action code prefix, day. The tamper check stands after the list as a quiet line
  with "Check now"; a broken chain is a warning above everything else. Without asking: the
  `report`-mode digest. Decisions: approval requests that were decided, withdrawn or ran out.
- Exists: `GET /core/audit?limit=`, `GET /core/reports`. Missing:
  `GET /core/audit?before=&actor=&action=&from=&to=` (paging and filters),
  `POST /core/audit/verify`, `GET /core/approvals?state=decided&limit=`.

### 2.12 Account (`#/account`)
- Sections in this order: Passkeys · Password and second step (authenticator, mail code) ·
  Mail address · Language (Nederlands / English / follow the browser) · "Signed in as, since,
  how (strong or not)". Copy of today's page, retitled, with Language added.
- Exists: `/core/passkeys*`, `/core/account/*`. Missing: `PUT /core/account/language`
  (action `core.account.language`, write) and `language` in `GET /core/me`.

### 2.13 Settings (`#/settings`) — section 3.
### 2.14 Sign-in, OAuth consent, OIDC sign-in — unchanged, outside the nav.

## 3. Settings

### 3.1 Mechanism (one, for all domains)
- Core gets a `setting` table (key, JSON value, set_by, set_at) and two actions:
  `core.settings.read` (read) and `core.settings.manage` (risky, fresh strong session, not
  proposable, audited with key names only). A domain declares its settings in its `Domain`
  contract (key, type, default, i18n label, validator); core serves them all.
- Routes: `GET /core/settings` (values, each with `source`: `default` | `saved` |
  `environment`, and for secrets only `present: true/false`), `PUT /core/settings/{key}`,
  `DELETE /core/settings/{key}` (back to default), `POST /core/settings/mail/test`,
  `GET /core/settings/status` (setup status, section 5).
- **Environment wins and locks.** A value set in the environment (or a systemd credential)
  keeps working unchanged and shows as read only "set on the server"; that is the migration
  promise for the running install and needs no import. Clear it on the server to edit in MVD.
- The Settings page has one card per topic. Closed, a card is one line: its name and a status
  (icon + "Works" / "Not set up: <what is missing>"); open, it has typed fields with one
  explicit Save.

### 3.2 Secrets
- Never shown back, anywhere. A secret field is write only: type a new one and Save, or "Remove",
  with "set on 21-12-2026 by <name>" or "from the server credential".
- Storage: the vault, reserved folder `mvd/` (`mvd/mail-smtp-password`, `mvd/dns-transip-key`),
  through a small `SecretStore` port in core that the security domain implements and
  `mvd.app` wires (boundary rule kept). Without a vault the field is greyed: "Needs the
  vault, or a credential on the server". File/credential on the server wins when present.
- The vault master key itself is the one secret that is never set from a page.

### 3.3 Every setting, decided

| Setting today | Decision |
|---|---|
| `MVD_MAIL_SMTP_HOST`, `_PORT`, `_SECURITY`, `_USER`, `MVD_MAIL_SENDER` | **Editable** (Settings › Mail), with "Send a test mail to me". |
| `MVD_MAIL_SMTP_PASSWORD_FILE` / credential `smtp-password` | **Secret, write only** via the vault (3.2); server credential keeps working. |
| `MVD_MONITORING_SMTP_*`, `_MAIL_SENDER`, `_SMTP_PASSWORD_FILE`, `MVD_MONITORING_MAIL_FILE` | **Retired into Mail**: monitoring sends through core mail. Still honoured when set (shown "set on the server, legacy"); no UI of their own. |
| `MVD_MONITORING_MAIL_RECIPIENT` | **Editable** as "Who gets notices": pick people with a confirmed mail address (default: the maintainer). Legacy address still honoured. |
| `MVD_MONITORING_STATUS_URL` | **Dropped as a setting**: the link is MVD's own address, setting "Address of this MVD" (Settings › General, editable). |
| `MVD_MONITORING_MAIL_LANGUAGE` | **Dropped**: the recipient's own language, else the server language. |
| `MVD_MONITORING_TIMEZONE` | **Editable** as the server time zone (Settings › General; used for quiet hours and scheduled rounds). Quiet hours 23:00–08:00 become two editable times next to it. |
| `MVD_MONITORING_REGISTRY` (+ `--monitoring-registry`) | **Moves into the database**, edited on Monitoring › Checks (3.4). |
| `MVD_DNS_TRANSIP_LOGIN`, `MVD_DNS_ZONES` | **Editable** (Settings › DNS), with "Read the zones now" as the test. |
| `MVD_DNS_TRANSIP_KEY_FILE` / credential | **Secret, write only** via the vault (paste the key); server credential keeps working. |
| `MVD_SYSTEM_CADDY`, `MVD_SYSTEM_TAILSCALE`, `MVD_SYSTEM_DIR`, `MVD_SYSTEM_PROXY_PORT`, `MVD_SYSTEM_PUBLIC_HTTP_PORT`, `_HTTPS_PORT` | **Read only with status** (Settings › This server): paths of programs and ports of the process are not changed from a web page. Shows "not used: routes go through the machine agents" when unset. |
| `MVD_VAULT_DIR`, `MVD_VAULT_KEY_FILE` / credential `vault-master` | **Deploy-time, read only with status**: "Vault works" / "No key: <the two commands to fix it>". Never a value, never a path to the key. |
| `MVD_LANG` | **Stays** environment (language of the CLI). New editable "Server language" (mail and signed-out pages); per person in Account. |
| `MVD_TOKEN` | **Stays** environment (CLI client credential). Not shown. |
| Timers (`mvd monitoring run`, `mvd system watch`, wake delivery, daily export) | **Read only with status** (Settings › Background work): last run of each, "has not run for 20 min: <how to fix>". Needs a heartbeat row per job. |

Settings page cards, in order: General (address, language, time zone, quiet hours) · Mail ·
Notices · DNS · Vault · This server · Background work · About (version, data folder, backup
marker age, setup checklist link).

### 3.4 Monitoring checks in the UI (registry → database)
- Tables `monitoring_system` and `monitoring_check` (same fields and validation as the TOML;
  the monitor types stay code, never a free command). The engine reads the database.
- **One-time import.** When the tables are empty and a registry file is configured, Checks
  shows "Import 12 systems and 31 checks from the registry file" → preview → import (ids
  kept, so history and open incidents stay attached). After that the file is ignored and
  Settings says "remove `MVD_MONITORING_REGISTRY` from the server". No two-way sync.
  `mvd monitoring import FILE` does the same; `mvd monitoring export` writes TOML (also in
  the daily export to the operations repository, ADR 0006 decision 10).
- **Checks tab.** The same tree as Status, with per system "Add check" and "Add system
  below". Add check = pick the type (http, tls, domain, dns, push) → the typed form of that
  type with defaults filled → **"Test now"** (runs once, shows the result, stores nothing) →
  Save. A push check shows its report command after saving. Per check: edit, **pause until**
  (date-time; maintenance), remove (only without an open incident; history stays 7 days).
- Actions: `monitoring.registry.read` (read), `monitoring.registry.manage` (**risky**: a check
  makes the server call internal addresses; fresh session; the Concierge holds it in mode
  `approve`, so "watch this new service" is a proposal the maintainer confirms).
- Routes: `GET/POST /monitoring/systems`, `PUT/DELETE /monitoring/systems/{id}`,
  `GET/POST /monitoring/checks`, `PUT/DELETE /monitoring/checks/{id}`,
  `PUT /monitoring/checks/{id}/pause`, `POST /monitoring/checks/test`,
  `POST /monitoring/registry/import` (`?preview=true`), `GET /monitoring/registry/export`.
- Glue without crossing domains: a route host or certificate row on Machines has "Watch
  this" → `#/monitoring/checks?new=tls&host=...` (a link with prefilled fields, no API call).

## 4. Reception: the real overview

Composed in the browser from the lists that exist (the `ui` domain may not import the
others); each block is fetched in parallel, shown only with its read action, and fails alone
("Could not load machines"). `GET /ui/reception` shrinks to the health per domain.

1. **Waits on you** ([ADR 0025](../adr/0025-waiting-list.md); "Nothing waits on you" when empty)
   - One row per single thing, decisions first, then the oldest: requests and questions with their
     options, approvals, proposals, wiki changes, own tasks, cases nobody picked up, unread mentions
     and answers of the Concierge. Each is decided right there.
   - "Being handled" (folded): cases somebody picked up. "Just handled" (folded): how the person's
     requests of the last 24 hours ended.
   - It brings itself up to date within a few seconds and says when it last did.
2. **Systems** (three compact cards, each one line of state + the exceptions only)
   - Monitoring: "31 checks healthy" or the failing ones by name (`GET /monitoring/status`)
   - Machines: "3 machines report" or the silent/paused ones (`GET /system/machines`)
   - Certificates and domains: "Next expiry: `app.example.test`, 12-02-2027"; anything inside
     30 days listed (`GET /system/certificates`, `/system/domains`)
3. **Agents**: one row per connected AI service: role, last seen, wake state; "Concierge:
   nobody fills this role" when so (`GET /core/principals` with `last_seen_at`, `/core/wake`)
4. **Recently** (collapsed): the last 10 audit entries that changed something (`/core/audit`)

The number of rows that wait is the Reception badge. Missing API:
only what sections 2.8 and 2.11 already list. No domain tiles; the nav is the way in.

## 5. First run: setup checklist on Reception

Shown while a required step is open: as the first block, or right after what waits on you
when something does. "Hide" appears when the required ones are done; always reachable from
Settings › About. One line per step still to do: status icon, what, why in six words, a link;
the finished steps fold away behind "Done: N". Computed from `GET /core/settings/status` plus the lists.

| # | Step | Done when | Goes to |
|---|---|---|---|
| 1 | Add a passkey (you are signed in with a token or link) | ≥ 1 passkey | Account |
| 2 | Set up mail on this server | mail status "works" | Settings › Mail |
| 3 | Confirm your mail address (your way back in) | confirmed address | Account |
| 4 | Check the vault | vault status "works" | Settings › Vault |
| 5 | Add the first machine and enrol its agent | ≥ 1 machine has reported | Machines |
| 6 | Watch something: add or import checks | ≥ 1 check | Monitoring › Checks |
| 7 | Background work runs | both timers seen < 15 min ago | Settings › Background work |
| 8 | Optional: connect an AI service as Concierge | an active assignment on `concierge` | Agents |
| 9 | Optional: set up the DNS overview | DNS status "works" | Settings › DNS |

Step 8 says "Everything works without it."

## 6. Build plan

Small PRs, one theme each, from fresh `origin/main`. Every screen is first looked at as the maintainer sees it, with made-up data, by a second model, and the design reviewed before it is built (as for Monitoring); core changes separate; NL+EN, changelog
line and phone-width check in every UI PR. **S** = sensitive (access, secrets or migration):
independent Codex review before merge.

| # | PR | Where | S |
|---|---|---|---|
| 1 | ADR 0011 "One whole": this IA, panel on request (amends ADR 0001 d.7), settings in the database with environment override, registry into the database, secrets via the vault port | docs | |
| 0a | Approvals reach the maintainer where he is (#109): a mail per new approval with a link that opens it (mail works today), then Web Push to the MVD app on the phone (home-screen app, VAPID keys in the vault); one tap opens the approval, the passkey confirms. An agent can withdraw its own pending request | core, ui | S |
| 0b | Role changes on the maintainer's word (#109): a person may let a role do `core.role.manage` and grant changes in mode `report` instead of a person's approval, set by that person in a fresh passkey session, audited and reported afterwards. Never on a role the agent itself fills, never wider than the person holds | core | S |
| 0c | Several roles per agent: one token or OAuth connection can act as several of its entity's roles at once (the union of their grants, each still ended by its own assignment); the consent page and the Agents page pick one or more roles | core, ui | S |
| 1a | Monitoring page redesigned for a person ([monitoring.md](monitoring.md)): plain words, things not checks, what is broken first, what is being done | monitoring, ui | |
| 1b | MCP connected with the maintainer's own sign-in (OAuth, ADR 0003 d.9a) as the normal way, also through the public agent entrance: there `/oauth/register`, `/oauth/token`, `/oauth/revoke` and the metadata are open, `/oauth/authorize` sends the browser to the private address where the passkey works. The consent page offers *a role* or *separate rights*: separate rights make a small role for this connection with the picked actions (no partial assignments, ADR 0003), each within what the person may give, risky ones still by exact name. Replaces handing a role token to an AI platform | core, ui | S |
| 2 | Nav contract: `NavItem.group` (estate / ai / access / none), domains without health give no nav; `/core/nav` returns groups | core | |
| 3 | Shell: new nav and phone bar, account menu, Concierge panel closed by default and absent on phone, waiting badge; remove empty-domain pages and tiles | ui | |
| 4 | Account page: retitle, `PUT /core/account/language`, `language` in `/core/me` | core, then ui | |
| 5 | Machines list + detail (tabs), "This server" row; counts in `GET /system/machines` | system, ui | |
| 6 | Domains and DNS page (tabs), "Ask the Concierge" link; `machine` in `/system/certificates`; old `#/system` redirects | system, ui | |
| 7 | Principal detail: `last_seen_at`, `roles`, `methods`, `GET /core/principals/{id}`, OAuth connections list/end, link for another person | core | S |
| 8 | Agents page with "Connect an AI service" and the Concierge preset; wake moves here | ui | S |
| 9 | People page; Roles page slimmed (list + detail, presets, `GET /core/actions`) | core (small), ui | S |
| 10 | Services page; `url`/`label`, edit and enable on services | core, ui | S |
| 11 | Log: audit paging and filters, verify, decided approvals; Log page | core, then ui | |
| 12 | Concierge page in tabs with the "who fills the role" line; vault renamed, `#/security` redirect | ui | |
| 13 | Reception rebuilt (section 4) | ui | |
| 14 | Settings store: `setting` table, declaration in the domain contract, routes, `core.settings.*`, status endpoint; Settings page read only with status for everything | core, then ui | S |
| 15 | Editable General and Mail (non-secret), test mail; monitoring sends through core mail, notice recipients, quiet hours | core, monitoring | S |
| 16 | Monitoring registry in the database: migration, engine reads it, import/export CLI and routes, `monitoring.registry.*` | monitoring | S |
| 17 | Checks tab: editor, test now, pause; "Watch this" links from Machines | monitoring, ui | |
| 18 | Editable DNS settings (login, zones) with "read now" | system | S |
| 19 | `SecretStore` port in core, security implements it, reserved folder `mvd/`; write-only secret fields for SMTP password and DNS key | core, security | S |
| 20 | Heartbeats for the timers; Background work card | core, monitoring, system | |
| 21 | Setup checklist on Reception (section 5) | ui | |
| 7a | MCP tools for what agents need and have no tool yet: vault (folders, read, write; same actions and fresh-approval rules as the page) and closing an incident; every page action an agent may do gets a tool | security, monitoring | S |
| 23 | Vault by role (ADR 0012): item scope, `security.secret.move` with aliases for old addresses (also in the compatibility API), Vault card on the role detail, "who reaches this" on the Vault page | security, ui | S |
| 24 | Vault move itself: private inventory and proposal table for the maintainer, rehearsal on a copy, move, grants onto roles, alias clean-up on the maintainer's word, from a last-use report | operations | S |
| 22 | Sweep: docs per domain, README/INSTALL, i18n check, WCAG pass (focus order, target size, contrast in both themes) at 390 px and 1280 px | docs, ui | |

After PR 13 the product is one whole for daily use; 14–21 bring every setting in.

### Parked, and where each plugs in
- **Hub move (#52):** returns as nav item "Conversations" in the AI group, unread messages
  join "Waits on you"; its Services row becomes an internal link. Wake settings already
  live on Agents.
- **Wiki:** nav item "Wiki" in the Systems group; subject pages (machine, service)
  link to their wiki page; the Concierge's context (ADR 0004 d.8).
- **Kanban (#20):** nav item "Tasks" in the AI group; cases and proposals show in their own
  block there, not as cards ([ADR 0015](../adr/0015-tasks.md)).
- **Machine SSH/sudo per role (#102):** an "Access" tab on the machine detail and the ladder
  actions in the role detail's grant picker; needs its own design and Codex review.
- **GitHub as a connection (#103):** no longer parked: a "GitHub" card in Settings and tokens
  per role (ADR 0002, first connection). A link column on Services stays parked.
- **Also parked:** visitor statistics (#63, ADR 0008), voice (RelaySynergy, designed in
  [ADR 0022](../adr/0022-voice.md): a microphone button at the Concierge, no page of its own),
  groups and delegation rules in the UI (ADR 0003 d.1/16/17; Roles detail gets tabs later),
  several estates.
