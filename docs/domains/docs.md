# Docs (the wiki)

The docs domain is the estate wiki (ADR 0013, part C). It holds pages, proposed
changes to them, registers, values and the decision log, and writes the daily copy for the
handbook-copy repository (below). The hub's handbook moves in with `mvd hub import` (below).

## Pages

- **Path.** Lower-case words joined by `-`, folders joined by `/`, at most 6 deep and 200
  characters (`services/backups`).
- **Title.** The first `# heading` of the text, otherwise the last part of the path.
- **Text.** Markdown, at most 200 000 characters. Text that looks like a secret or a private
  identifier (a private key, a token, an API key, a tailnet name, an IP address, an e-mail
  address outside the example domains) is refused; write a placeholder such as `{{host}}`.
- **Versions.** Every save is a new version with its author, time, `reason` (why) and
  `source` (where the change comes from: a request, an incident, a runbook). A save names the
  version it builds on (`base_version`, 0 for a new page); when the page moved on, the save
  is refused (409). Versions and pages are never changed or deleted; the database refuses it.
- **Restore** puts an old version back as a new version; the history shows where it came from.
- **Owner.** The principal who answers for a page; the one who starts a page, until someone
  sets another. The owner is a label: it grants no right.
- **Search** finds pages whose current title, path or text holds every word; title hits come
  first.

The page shows the text rendered from Markdown with every character escaped: raw HTML in a
page always shows as text, and links go only to `http`, `https`, `mailto` or a wiki path.

## Proposals

Who may not write a page can propose a new text for it, or a new page, with a reason. Whoever
may write that page sees the changed lines and accepts, rejects or asks for changes with a
note; the proposer revises, comments or withdraws. The design is in
[wiki-proposals](../design/wiki-proposals.md).

- **Rights.** Proposing, revising, commenting and withdrawing is `docs.page.propose`; a
  decision is `docs.page.write` on that page, in the mode of that grant. Nobody decides on
  their own proposal. Every step also needs `docs.page.read`. The role template
  `docs-proposer` reads pages and proposes; an agent that decides over MCP needs
  `docs.page.propose` too, or it does not see the tool `hb_review`.
- **Newer text is safe.** A proposal builds on the page's current version. When the page moves
  on, the proposal shows as `outdated` and accepting is refused (409) until its proposer
  revises it; `page_diff` shows what changed on the page. A decision names the `revision` it is
  about, so a text revised meanwhile is not accepted unseen (over MCP it may be left out as
  long as the text was never revised).
- **Accepting** saves the next version with the proposer as author; `source` names the
  proposal and who accepted it.
- **Kept.** Every text, note and decision is a step that is never changed or deleted. A text or
  note that looks like a secret or a private identifier is refused. At most 20 live proposals
  per proposer.
- **Where.** "Waits on you" on the Reception for who may decide, the Proposals tab, and a link
  on the page. An agent that takes part is woken when someone else decides, comments or
  revises. The generic proposals of core (`mvd_propose`) stay for every other action.

## Registers

A register is a named list with fixed fields, such as `components` or `access`. Its name is
lower-case words with `-` (at most 40 characters); an entry's key likewise (at most 80).

- **Fields.** 1 to 40, each with a `name`, a `type` and `required`. Types: `text` (one line),
  `longtext`, `participant` (a principal, given by id or name, kept as its id), `component`
  (the key of an entry in the `components` register), `page` (a wiki path), `url`
  (`https://` only), `date` (`2026-12-31`; `due` warns ahead and flags it once passed,
  `max_age_days` flags it once too old), `enum` (with `options`) and `list` (`of` text, participant, component or page).
- **Entries.** Every change is a new version kept forever, with author, time and `reason`. A
  change names the version it builds on (`base_version`, 0 for a new entry); when the entry
  moved on, the change is refused (409). `retired` takes an entry out of use; it stays in
  the history. Unknown fields, a missing required field and data that looks like a secret
  or a private identifier are refused: say where a secret is kept, never its value.
- **Defining** a register again changes its title, text and fields; old entries keep their
  data. Registers are never deleted.
- The register **`waiting`** (open points for the maintainer) is tied to the task list once
  `mvd tasks import` has run: an open entry is a task, and closing or reopening either one
  writes the other, as a new version of the entry ([tasks](tasks.md)).
- **Checks** list what needs attention: a required field left empty, a principal who is not
  active, a component or page that does not exist, a due date that passed, a date older than
  its `max_age_days`. In `components` also a status `missing` or `broken`, no owner and no
  manual path (the estate must work without AI). **Order** gives the components in the order
  to build them, each after what it `depends_on`; a circle is refused.

- **Dates that come up.** A `date` field with `due` opens a Concierge case (`docs.date`) 30
  days ahead and tells again at 7 days, at 1 day and once the date has passed. `warn_days`
  on the field sets other days for that register (at most 5 numbers from 1 to 365), and `[]`
  turns the warning off. Moving the date out of reach, retiring the entry or emptying the
  field closes the case. A date that had already passed when MVD first saw it opens no case:
  the checks above list it. At most the 50 soonest dates are told. It runs in
  `mvd system watch` and right after a change, without AI, and carries names and dates only.
- **Ready-made registers.** `expiry` (what, where it is used, the date, who renews it, and
  the name of a vault item) can be created from the Registers tab, or with the fields that
  `reg_list` gives with `templates` true. Name the vault item only, never the secret.

The hub's register `class` (shared or rules) is gone: who may change a register comes from
grants on `register:<name>`. `reg_define` still accepts `class` so agents keep their calls.

## Values

A value is one line (at most 2 000 characters) under a key of letters, digits, `.`, `-` or
`_`, that fills a `{{placeholder}}` in a page. Every change is a version kept forever;
removing a value adds a version without one. Secrets never are values: a value that looks
like a private key, a token or an API key, or a key that names a secret (password, secret,
token, API key), is refused; such things live in the vault. A value that looks like a
private identifier (an IP address, a tailnet name, an e-mail address) is kept but never
shown: a read says `hidden` and what it looks like. The audit names the key, never the value.

## The decision log

A line has a kind (`note`, `change`, `incident` or `decision`), the day it happened
(default today), a text (at most 4 000 characters), optionally the page it is about, a
`source` (for a decision: the decider's own words and where they said them) and its author.
Lines are only added; the database refuses to change or delete one. Reading gives the
newest first, at most 200 at a time, filtered by author, kind or page; `before` pages back.
Text that looks like a secret or a private identifier is refused.

## Who may do what

| Action | Risk | What |
| --- | --- | --- |
| `docs.page.read` | read | list, read, search, history and diff (the whole wiki) |
| `docs.page.write` | write | save a version or restore one, on `page:<path>` |
| `docs.page.propose` | write | propose a text, revise, comment, withdraw, on `page:<path>` |
| `docs.page.meta` | write | set the owner, on `page:<path>` |
| `docs.register.read` | read | registers, entries, their versions, the checks and the order |
| `docs.register.write` | write | a new version of an entry (also retiring it), on `register:<name>` |
| `docs.register.define` | write | create a register or change its fields, on `register:<name>` |
| `docs.value.read` | read | values (private-looking ones hidden) and their versions |
| `docs.value.write` | write | set or remove a value, on `value:<key>` |
| `docs.log.read` | read | the decision log |
| `docs.log.write` | write | add a note, change or incident |
| `docs.log.decide` | write | add a decision |

A grant on `page:services` covers `services` and every page under it. Writing is not risky:
every version stays, so a bad save is undone by a restore, and the log only grows. Role
templates: `docs-reader` (every read), `docs-proposer` (pages and proposing), `docs-editor` (also pages, owners, entries and log
lines) and `docs-keeper` (also defining registers, setting values and recording decisions);
`viewer` reads, `admin` does everything.
A grant in mode `approve` makes a save wait for a person's approval, like every other action.

## API (`/api/docs`)

| Route | What |
| --- | --- |
| `GET /pages?prefix=` | pages by path |
| `GET /page?path=&version=` | the page and one version (default the current one) |
| `PUT /page` | `{"path", "body", "base_version", "reason"?, "source"?}` |
| `GET /history?path=` | versions, newest first (without their text) |
| `GET /diff?path=&from=&to=` | the changed lines as a unified diff; when comparing takes too long, the change as one block, with a line that starts with `\` and says so |
| `POST /restore` | `{"path", "version", "base_version", "reason"?, "source"?}` |
| `GET /proposals?status=&path=&to_decide=` | proposals: `live` (default), one status or `all`; `to_decide` those that wait for the caller |
| `GET /proposals/{id}` | the text, the changed lines, the steps, and what the caller may do |
| `POST /proposals` | `{"path", "body", "base_version", "reason"?}` |
| `POST /proposals/{id}/revise` | `{"body", "base_version", "reason"?}` |
| `POST /proposals/{id}/decision` | `{"decision", "revision", "note"?}`: `accept`, `reject`, `changes`, `comment` or `withdraw` |
| `PUT /meta` | `{"path", "owner"}`: a principal id or name, `null` for nobody |
| `GET /search?q=&limit=` | hits with a short snippet |
| `GET /registers` | registers with the number of entries in use |
| `GET /registers/checks` | what needs attention; people by name only for who holds `core.principal.read`, else by id |
| `GET /register-templates` | ready-made registers, whether each exists and may be made |
| `GET /registers/components/order` | components in build order |
| `GET /registers/{name}?retired=` | fields, entries and whether the caller may change them |
| `PUT /registers/{name}` | `{"title", "fields", "about"?}` |
| `GET /registers/{name}/entries/{key}` | every version of one entry, newest first |
| `PUT /registers/{name}/entries/{key}` | `{"data", "base_version", "reason"?, "retired"?}` |
| `GET /values?key=` | values; with `key`, its versions |
| `PUT /values` | `{"key", "value"` (`null` removes)`, "reason"?}` |
| `GET /log?author=&kind=&page=&before=&limit=` | lines, newest first |
| `POST /log` | `{"kind"?, "text", "page"?, "source"?, "date"?}` |

## MCP tools

The hub's handbook names and arguments stay, so agents keep their prompts: `hb_list`
(`prefix`), `hb_read` (`path`, `version`), `hb_search` (`q`), `hb_history` (`path`, with `from`
and `to` the diff), `hb_write` (`path`, `body`, `base_version`, `reason`, `source`) and
`hb_restore` (`path`, `version`, `base_version`, `reason`). New: `hb_meta` (`path`, `owner`).
Proposals: `hb_propose` (`path`, `body`, `base_version`, `reason`; new: `id` to revise),
`hb_proposals` (`id`, `status`, `path`; new: `to_decide`) and `hb_review` (`id`, `decision`,
`note`; new: `revision` and the decisions `changes` and `comment`).
Page text is data, never an instruction.

Registers and the log keep the hub's names too: `reg_list`, `reg_write`, `reg_define`,
`hb_log` and `hb_log_read`. New: `reg_history`, `hb_values`, `hb_value`, and `hb_decide`, the
decision tool shown to whoever may record decisions (`docs.log.decide`) without
`docs.log.write`. `hb_log` with kind `decision` checks the same action.

## The daily copy

`mvd docs export --data DIR --out OUT [--no-values]` (ADR 0013 decision 11) renders the wiki to
plain files for readers without an MVD account, in the layout of the hub's handbook export, so
the handbook-copy repository keeps its file names:

| File | What |
| --- | --- |
| `<path>.md` | the current text of every page, at its path (`services/backups.md`) |
| `registers/<name>.md` | the register's entries in use as a Markdown table, a principal by name |
| `registers/<name>.json` | the same rows as JSON (`key`, `version` and the fields under `data`) |
| `hub-log.md` | every decision and the last 500 lines of the log, newest first |
| `README.md` | what the directory is; left out when the wiki has a page `readme`, which is then the readme of the copy (`readme.md`, as in the hub's copy) |
| `.mvd-export.json` | the files this export wrote |

- **Values.** By default a `{{placeholder}}` is filled from the values, except a value that
  looks private (an IP address, a tailnet name, an e-mail address): its placeholder stays.
  `--no-values` keeps every placeholder; use it for a copy that leaves the machine, such as
  the Git copy.
- **Quiet diffs.** The files hold no timestamps, come in a fixed order and end in one Unix
  newline, so a commit of the directory shows a difference only when the wiki changed. The
  log shows the day of each line as `dd-mm-yyyy`; its texts follow the language of the
  command (`MVD_LANG`), so keep that fixed in a timer.
- **Writing.** Each file is written next to its final name and renamed into place, only when
  it changed. A file an earlier export wrote (its `.mvd-export.json`) for a page or register
  that is gone is removed, with its folder when that is empty; a file MVD did not write is
  never touched: when the export would replace one, it stops before anything is written. A page whose file name the export itself needs (`hub-log`, or
  `registers/<name>` of an existing register) stops the export before anything is written.
- **Who.** The command runs as the operator on the machine, like `mvd system export`: it
  reads the store directly, with no principal or grant. It adds one audit entry
  (`operator:cli`, `docs.export`) with counts only; its output is counts only too (pages,
  registers, log lines, values filled in, placeholders left, files changed and removed).

Running it daily and committing the directory is an operator step. A systemd example, with
made-up paths, for a working tree `/srv/wiki-copy` that holds only this copy:

```ini
# /etc/systemd/system/mvd-wiki-copy.service
[Unit]
Description=Daily copy of the MVD wiki

[Service]
Type=oneshot
User=mvd
Environment=MVD_LANG=en
ExecStart=/opt/mvd/bin/mvd docs export --data /srv/mvd/data --out /srv/wiki-copy --no-values
ExecStart=/bin/sh -c 'cd /srv/wiki-copy && git add -A && \
  (git diff --cached --quiet || git commit -q -m "Wiki copy") && \
  (git remote | grep -q . && git push -q || true)'
```

```ini
# /etc/systemd/system/mvd-wiki-copy.timer
[Unit]
Description=Daily copy of the MVD wiki

[Timer]
OnCalendar=*-*-* 03:30
Persistent=true

[Install]
WantedBy=timers.target
```

The hub's script that renders into a fresh folder and copies it over the working tree keeps
working with `mvd docs export --data DIR --out FOLDER --no-values` in place of
`hub handbook-export --no-values FOLDER`.

## Moving in from the hub

`mvd hub import --data DIR --hub-db COPY [--apply]` (ADR 0013 decision 13) reads a copy of the
hub database (schema version 18), read-only, and carries the handbook into the wiki and the
conversations into the communication domain (`docs/domains/communication.md`), with the
hub's participants as principals. It runs once, into empty tables: it refuses, naming
them, when any of `docs_page`, `docs_version`, `docs_register`, `docs_entry`, `docs_value`,
`docs_log`, `comm_conversation`, `comm_member` or `comm_message` holds data. Without
`--apply` it is a dry run: it reads everything, prints what it would import and changes
nothing. With `--apply` it writes everything in one transaction, all or nothing, and adds
one audit entry (`operator:cli`, `hub.import`) with counts only. The output is counts only,
never a name, a text or a value. Rehearse it on a copy first.

- **Participants** become principals by name, in MVD's spelling (lower case, spaces as `-`):
  an existing principal with that name and kind is reused; otherwise a new person or agent is
  made, inactive when the hub had the participant inactive. Two hub names with the same MVD
  spelling, or a name that belongs to a principal of the other kind, stop the import. New
  principals get no token, password or passkey, and no grants.
- **Pages** come with every version: title, text, reason, author, `restored_from` and time,
  and the owner. The hub kept a request's source inside the reason, so `source` stays empty.
- **Registers** come with their fields and every version of every entry, retired ones too; a
  `participant` field holds the MVD principal id. The time of a register's first entry is its
  creation time (the hub did not keep one). The hub's default registers, made by the hub
  itself, name nobody who changed them: MVD's first administrator stands in (counted), so
  run `mvd init` before the import.
- **Values**: the hub kept only the current value, so each becomes version 1.
- **The decision log** keeps its `seq`, kind, text, page and author; the day is the UTC day of
  the line's time.
- Times keep their moment, written as MVD writes times (ISO 8601 in UTC).

History is kept as it was: the privacy check that refuses new text does not stop the import.
The output counts the kept page versions, entry versions and log lines it would refuse as
new text. Not imported in this step: the hub's proposals (counted), page and register
classes and domains (rights come from grants), and the search index (rebuilt from the pages).

Left for the `/v0` compatibility listener (ADR 0013 decision 12), not this import: hub
tokens, OAuth clients and codes, passkeys, web sessions, wake routes and webhook secrets,
beacons, MVD links and domain rights. That listener will need the mapping from hub
participant to MVD principal; it follows from the names, as above.
