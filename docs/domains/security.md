# Security

The security domain holds the estate's secrets and, later, the access register and what is
exposed. It replaces the Secrets Service; the move follows
[the migration plan](../migration/secrets-service.md).

## The vault

- **Its own file and key.** The vault is one SQLite file in its own private directory
  (`MVD_VAULT_DIR`, mode 0700, the file 0600), in the Secrets Service format (schema 3, and 4 or 5 from the first
  [details](#details-of-an-item) on). The
  32-byte master key comes from the file `MVD_VAULT_KEY_FILE` or, under systemd, the credential
  `vault-master`; it is never stored next to the vault or in MVD's own database. Without
  `MVD_VAULT_DIR` the vault is not configured and the API answers 409.
- **The key file.** `MVD_VAULT_KEY_FILE` must be a regular file of the service user with mode
  0400 or 0600. The systemd credential works directly: a file right inside
  `$CREDENTIALS_DIRECTORY` may also be root's 0400 or 0440 file that systemd makes and the
  service reads through an ACL, as long as the directory is owned by root (or the service
  user) and nobody else can write to it. A symlink out of that directory, a file in a
  subdirectory, or a looser mode is refused. Nothing else is needed in the unit:

  ```ini
  [Service]
  LoadCredentialEncrypted=vault-master:/etc/example/vault-master.cred
  ```

  A oneshot unit that decrypts the credential to a 0400 file of the service user under
  `/run` and points `MVD_VAULT_KEY_FILE` at it is no longer needed; it still works as an
  alternative.
- **Encryption.** Values and names are AES-256-GCM envelopes bound to their place; names are
  found through HMAC-SHA256 indexes. Everything is symmetric, so quantum-ready (rule 3f).
- **Backups.** How to take a consistent copy, keep the key apart and test a restore every month:
  [backups](../backup.md). `mvd backup verify --vault COPY --key-file FILE` shows that the key
  fits and that everything in a copy decrypts.
- **Folders.** A folder name is 1 to 128 characters without control characters; `/` makes
  subfolders. Access to a folder covers its subfolders.

## Who may do what

Every route goes through core permissions with the scope `vault:<folder>`. Each part of the
folder path is percent-encoded (`My keys` is `vault:My%20keys`). One item has a scope of its own
inside its folder: `vault:<folder>/%2F<mark>`, with the item's mark (below) instead of its name, so
a grant never shows a name and an item is never mistaken for a subfolder. A grant on the folder
covers its items; a grant or an exception can also be for one item. `GET /places` gives the scopes.

| Action | Risk | What |
| --- | --- | --- |
| `security.overview.read` | read | see the security page |
| `security.folder.read` | read | see folder and item names and the [details](#details-of-an-item) of an item, and search them |
| `security.folder.create` | write | create a folder inside the scope (checked on the parent folder; a top-level folder needs it on every folder) |
| `security.secret.read` | risky | read a value, or the notes with it |
| `security.secret.write` | risky | store or change a value or the details of an item |
| `security.secret.move` | risky | move an item to another place; needed at the old and the new one ([below](#moving-an-item)) |
| `security.secret.remove` | risky | move an item to the bin, restore it, and remove an empty folder ([below](#removing-an-item)) |
| `security.secret.erase` | risky | erase an item in the bin, or an [earlier value](#earlier-values), for good; only a person decides |
| `security.vault.export` | risky | take every value one may read along in one encrypted file ([below](#exporting-the-vault)); only a person decides |
| `security.alias.remove` | risky | let the old address of a moved item go; only a person decides |
| `security.token.manage` | risky | issue and revoke vault tokens (compatibility API, later) |
| `security.github.read`, `.write`, `.workflows` | risky | get a GitHub token for one repository, on the scope `github:<owner>/<repository>` ([below](#github-tokens-per-role)) |
| `security.github.manage` | risky | let MVD manage a repository at GitHub, on the same scopes ([below](#managing-a-repository-at-github)) |
| `security.github.create` | risky | let MVD make a new private repository at GitHub ([below](#a-new-repository)) |
| `security.github.delete`, `.visibility`, `.rename`, `.access` | risky | the big steps at GitHub: a person's yes for each one ([below](#big-steps-at-github)) |

Values are `risky`, so only a grant that names the action exactly gives them: no wildcard,
`admin` or `viewer` template does. The role template `security-viewer` gives the overview and
the names, never values. A grant can leave folders out with exceptions (read everything except
`vault:private`).

## API

Under `/api/security`, JSON:

- `GET /folders`: the folders whose names the caller may see, and `reserved`: those kept for
  MVD itself (below). With `?counts=true` also `counts`: per folder how many items the caller may
  see in it, without those in its subfolders.
- `GET /folders/<folder>/items`: the item names in a folder, and `reserved` (true or false).
- `POST /folders` `{"name"}`: create a folder (201).
- `POST /secrets/read` `{"folder","name"}`: `{"value"}`.
- `PUT /secrets` `{"folder","name","secret","create_only"?}` (named `secret` so an approval
  or proposal for a write never shows the value): `{"saved":true}`; 409 when
  `create_only` and the item exists.
- `POST /secrets/details` `{"folder","name"}`, `PUT /secrets/details` with the fields to change, and
  `POST /secrets/notes` `{"folder","name"}`: `{"notes"}` ([below](#details-of-an-item)).
- `POST /secrets/move/plan` `{"folder","name","to_folder","to_name"?,"keep_out"?}`: what a move
  would change; `POST /secrets/move` (the same, and `accept`) moves ([below](#moving-an-item)).
- `POST /secrets/uses` `{"items":[{"folder","name"}],"replaced"?}`: who read these items last, and their old
  addresses. `POST /secrets/remove` `{"folder","name"}`: `{"id","erase_at"}`; `GET /bin`,
  `POST /bin/<id>/restore`, `DELETE /bin/<id>` and `DELETE /folders/<folder>` ([below](#removing-an-item)).
- `POST /export` `{"passphrase"}`: the vault as an encrypted file ([below](#exporting-the-vault)).
- `GET /reach?folder=&name=`: which roles, people and agents reach a folder or an item, and
  how (`mode` is the strictest, `modes` says it per thing). It needs `core.role.read`; without `core.principal.read` it only counts those that are not a role.
- `GET /roles/<id>`: what one role reaches. `GET /places?folder=`: the scopes of a folder and its items.
- `GET /readers/<id>`: of one person or agent, by the id under Who, the items whose value it read in the last 30 days (`last`, to the hour,
  and `reads`) and those it can read but did not. `may` is false for what it can no longer read. It needs `core.principal.read` and
  `core.role.read`, and names only items that the caller may see; `hidden` counts the others it read.
- `GET /aliases`, `DELETE /aliases/<id>`: the old addresses of moved items.
- `GET /items`: every item whose name the caller may see, in one list, with the [details](#details-of-an-item) that go with a name and `read`: whether the caller may read its value, freely or after a yes. No value, and nothing about notes. The folder of MVD itself is left out. Only for a person in the browser (403 `person_only`).
- `GET /search?q=`: folders by name, and items by name, user name, address or what they are for, that hold `q`,
  case-insensitive, of what the caller may see. Values and notes are never searched.

- `POST /secrets/use` (`folder`, `name`, `setting`): copy a value into a secret setting ("Choose
  from the vault" at Settings). It asks the same recent passkey as showing a value and
  counts as one, and it needs the right to read the item and the right to change settings. The
  value is not in the answer. It is a copy: after a change of the item, choose it again.

A program uses a bearer token. A person in the browser must have signed in with a passkey in
the last five minutes to read or change a value (otherwise 403: confirm again); a session
from a token or a sign-in link does not count. They see at
most 12 values a minute. Reads and writes of values are audited with the folder and the item's
mark (below), never the value or the item's name.

### Limit and alert on reading values

For every caller with its own credential (an agent, a program, or a person with a bearer token),
the same on `/api/security`, MCP and the compatibility API:

- **Limit.** `security.vault.reads_per_minute` (Settings > Vault, 60 by default): that many
  values at once, and after that the room fills up evenly, one a second at 60. Above it the API
  answers 429 with `Retry-After`, the MCP tool says how long to wait and the compatibility API
  answers 429 `too_many_requests`. A miss (no such item) counts too, as a read. It counts per principal,
  not per token, so a renewed or second token gives no fresh count, and it survives a restart.
- **Alert.** A Concierge case `security.vault_reads` and an urgent push to every person who may
  revoke tokens, when a caller
  - reaches the limit;
  - reads more different items in 24 hours than `security.vault.items_per_day` (40 by default)
    and than three times its busiest 24 hours between 30 and 7 days ago;
  - reads values more than 500 times in 24 hours and more than five times its busiest
    24 hours between 30 and 7 days ago;
  - is an admin vault token and makes more than 5 tokens in 24 hours, or the tokens it
    made in the last 7 days together read more than `security.vault.items_per_day` different
    items in 24 hours. Each token it makes is
    a principal of its own, with its own count and limit.

  What a caller reads counts as usual only after 7 days, so a leak does not pass for normal
  use the next day, and it raises the bar to at most five times the floor (200 different
  items, 2500 reads). The limit and the tokens are
  told again after 24 hours; the other two only when the number has grown by half, or after 30
  days, so a caller that steadily reads a lot is told once and not every day. The case closes by hand: someone has to
  say whether it was right.
- **Which item.** The audit log names an item by its mark, at the end of the scope
  (`vault:demo/%2F3f2a…`; before the vault had item scopes: `item=3f2a…`): a hash with a key
  made from the vault key. The same item always has the same mark, and without the vault key
  nobody can find the name by trying. After a leak, `mvd security reads --data DIR --name AGENT`
  on the server shows by name what that agent read in the last 30 days: those are the secrets
  to replace. It needs the vault and its key, and is audited. What a person read on the Vault
  page is not counted there; the audit log has it.

The counts came with security migration 2. An older MVD refuses a database that has it: to go
back, restore the copy made before the upgrade.

**When a token leaked:** revoke it, run `mvd security reads`, and replace the secrets it lists.
An admin token may have made others: revoke those too, and run it for each (`vault-<id>`).

A credential is not tied to a device. Agents run on machines and in clouds whose address
changes, and an address proves little; short-lived tokens, the limit and the alert do more.
The compatibility listener keeps its device list.

### The folder `mvd/`, used by MVD itself

MVD keeps the secrets set on the Settings page in the folder `mvd/` (`mvd/mail-smtp-password`,
`mvd/dns-transip-key`, `mvd/github-app-key`; ADR 0011 decision 8). They are set, replaced and removed on the Settings
page only and never shown back. The Vault page, the vault tools and the compatibility API list
the folder and its item names, with the shield and "Used by MVD itself", but refuse to read or
write an item in it or make a folder in it (409 `reserved_folder`; a tool error; the
compatibility API denies), whoever asks and whatever their grants. Each refusal is audited
with the folder only.

## Details of an item

An item can say what it is ([ADR 0026](../adr/0026-vault-redesign.md)). All of it is optional, and the value a
program gets stays the same one field.

| Field | What |
| --- | --- |
| `kind` | `login`, `key` (a key or token), `file` (a key file or certificate) or `note` |
| `user` | the user name; only for a login |
| `address` | where it is used, without a user name, a password or anything after a `?` |
| `about` | what it is for |
| `expires` | the day it ends, `YYYY-MM-DD` |
| `secret_notes` | free text of at most 8000 characters |

- **Who sees them.** Whoever may see the item's name sees the fields, so no secret belongs in them. The notes
  are for that: they are read like the value, with the same right, passkey, limit and audit entry.
  `POST /secrets/details` only says whether there are any (`notes`).
- **Changing** takes the right to write the value. A field that is not sent stays, an empty text clears it. A user
  name goes with `kind` = `login` in the same request; another kind clears it. An approval shows the fields and
  hides the notes.
- **They belong to the item:** a new value keeps them, a move and the bin take them along, erasing ends them.
- **Encrypted** like the value and bound to its place. The audit log has which fields were changed, not what is in them.
- **Damaged details** never keep a value from being read or moved: a search leaves them out, a move or the bin drops
  them with a line in the log, and saving starts afresh. `mvd backup verify` counts them.
- **Over MCP:** `vault_search` with `details` = true, `vault_details`, `vault_describe`, and `vault_read` with `part` = `notes`. The Concierge's AI gets none of them.

## Replacing a value

"Replace" on the page of an item takes a person along in the order that keeps everything working: see who read it in the last 30
days, make a new value and copy it, set it at the service, and save it here. A note has only the field.

After saving, "Used by" shows who has read the new value since, and who has not yet: `POST /secrets/uses` with
`"replaced": true` adds `replaced` (when, or null when that is more than 30 days ago) and, per reader, `new`. That comes from the
audit log; nothing extra is stored. MVD does not see where a person filled the value in, nor a copy that was taken to the settings of MVD:
the steps say so. The old value stays under [earlier values](#earlier-values).

## Earlier values

When a value is replaced, the old one is kept: the last five of an item, each for 90 days after it was replaced. Then
it is out of reach at once, and the hourly round of the server erases it. Saving the same value again keeps nothing extra.

- **Only a person** sees or restores one, in the browser, with a recent passkey sign-in (403 `person_only` for a token or an
  agent). A program always gets the current value. There is no MCP tool to see them, and the old API does not know them.
- **Erasing one at once**, for example after a leak: `.../erase`, a person with `security.secret.erase` and a recent passkey
  sign-in. The current value stays. Back-ups keep the erased one until they expire, and a key that leaked still has to be
  withdrawn at the service itself.
- **An agent can only ask for it**, with `vault_erase_earlier {folder,name}` and `mvd_propose`, and only for an item whose value
  it may replace. That needs no right to erase and gives none: a person with that right approves it under "Waiting for you" with
  a passkey, and then the agent sends the same call again with `mvd_proposal`. No agent can approve it, the Concierge neither.
  It is for all earlier values of the item that were replaced before the agent asked (one replaced in that very second stays too); the answer says how many went and how
  many stay. The audit log has who asked, the reason, who said yes and what went. Someone's words in a chat do not count.
- `POST /secrets/versions` (the right to see the name) lists when each was replaced and until when it is kept;
  `.../read` takes the right to read the value and counts against the values a person may see in a minute; `.../restore`
  takes the right to write it. The value that a restore replaces is kept in turn.
- **They belong to the item:** a move and the bin take them along, erasing ends them. Whoever gets the right to read an
  item can see its earlier values too.
- **Encrypted** like the value, and bound to the item and to the moment it was replaced. A damaged one never keeps
  the item from being used; `mvd backup verify` counts it.
- Of its own secrets in `mvd/` MVD keeps none.

## What to look at

The block "Look at these" on the Vault page helps to clear out. It is for a person in the browser (403 `person_only` for a
token), and shows only items whose name that person may see. Nothing is stored for it, and it changes nothing.

- `GET /look`: per item `why` it is there. `expired` and `soon` (within 30 days) come from its end date; `old`: the value was not
  changed for 180 days; `unused`: no program or agent read it in 30 days. A login or a note is never `unused`, and a note
  never `old`: those are for people, and MVD does not see whether a person still uses one.
- **How old a value is** comes from the audit log, which has every change and every move made through MVD. Of an item without a
  change in the log MVD only knows that the value was there when the vault was first used in MVD, or was imported (`since`; `exact` is
  then false). So nothing is called old or unused until that is long enough ago. A restored earlier value is at least as old as the one it
  replaced; saving the same value again counts as a change.
- `POST /look/same`: which items hold the same value. It takes a recent passkey sign-in and compares only values that the person may
  read freely, not those where a read asks first or is reported; the audit log gets one line with how many. The values are compared by hashes with a key that is made for that
  one time and forgotten. An empty or damaged value counts for nothing.
- `POST /look/weak` and `POST /look/leaked`: which passwords are easy to guess, and which were in a known leak. Both are under the same
  rules as `/look/same`, and look at logins and at items without a kind, up to 128 characters on one line. The audit log gets one line with how many.
  - `weak` is judged in MVD. `why` is `short` (fewer than 12 characters), `few` (fewer than 6 different ones), `digits` (only
    digits, fewer than 20) or `name` (more than half is the user name, the item's name or the address). It misses a password that is
    long and still easy to guess; the leaks catch part of those.
  - `leaked` asks [Have I Been Pwned](https://haveibeenpwned.com/API/v3#PwnedPasswords), and only when a person taps the button. **This is the one check
    where something about the value of an item leaves the server**: the first 5 characters of the SHA-1 hash of each password, which fit hundreds of leaked passwords.
    MVD compares the rest itself. The service also sees the address of the server and how many different ones are asked.
    What got no answer within about 30 seconds, or something else than a list of hashes, is counted in `missed`, never as safe. One check runs at a time
    (409 `already_checking`).
  - `skipped` counts what is empty, damaged, too long or more than one line.

## When the vault file changes

**The first details that are saved change the vault file** (schema 4), and so does **the first value that a person replaces**
in the browser (schema 5). Until then a program that replaces a value leaves the file as it is, and nothing earlier is kept; once
it is at schema 4 or 5, what programs replace is kept too. An older MVD and the Secrets Service refuse the file
from then on, because they would lose this without a word. An update alone changes nothing in the file, but one
ordinary change on the Vault page does. So make a [backup](../backup.md) of the
vault and the database together before the update, and leave both changes until the
[rollback window](../migration/secrets-service.md) of the Secrets Service is over.

## Moving an item

The vault can be arranged by role ([ADR 0012](../adr/0012-vault-by-role.md)): `roles/<role>/`,
`shared/<topic>/`, `people/<name>/`. A move changes where an item is and nothing about who reaches it:

- **Whoever reaches it keeps it.** A role, person or agent that reached the item through its
  old folder gets the same right, in the same mode, on this one item at the new place; a token that
  was limited to the old folder gets the item added to its limit. Never the whole new folder.
  What ends by itself keeps its end, and what stops for not being used keeps that too. Of several rights
  for the same thing each goes along, unless another one that is as strict lasts at least as long in every case. Each in
  the strictest mode that counted at the old place, since [an end never leaves something freer](../connect-ai.md).
- **Whoever would get it is shown first.** Somebody with a right on the new folder would reach the
  item too. The plan lists them, and the move stops (409 `move_widens`) until `keep_out` gives them an
  exception for this item or `accept` names them by the plan's `id`. Accepting is giving a right, so the
  rules of a grant hold (`may_accept` in the plan says whether they do): a person in their own name, in a fresh
  browser session, with `core.grant.manage` and with what the others would get (otherwise 409
  `not_yours_to_give`). An agent can move with `keep_out` only. A holder the caller may not see comes without
  name and `id`.
- **The old address keeps working**, on the API, over MCP and on the old Secrets Service API. It means the
  item at its new place, with the rights there. An answer to an old address says `moved_to` when the
  caller may see the name there (not on the old API, whose answers stay as they were). `GET /aliases` and the Vault page show who still used an old
  address, how often and when last. It goes only when a person removes it: a program that reads once a
  month looks idle. Exceptions and limits that named it go too, so
  something new at that address falls under the rights of its folder.
- **The right to move does not go along.** `security.secret.move` counts at the place where the item is.
- Reads count on for the [limit and alert](#limit-and-alert-on-reading-values): a moved item is not a new item.

The `id` says what a holder would get, so when that changed since the plan the move stops
again. Other refusals: 403 `a_person_accepts`; 409 `moved_meanwhile`, `still_moving` (an earlier move there
is not done yet), `same_place`, `no_such_folder` (make the folder first), `old_address` (in use as the old
address of another item), `reserved_folder`, `too_many_exceptions`, and 409 when another item is there, also when it holds the same value.

The vault and MVD's database are two files. A move first commits the rights, the old address and the
audit entry, and then moves the item in one transaction of the vault. When it is cut off in between, the
item is still in one place only and shut at both addresses (503) until the next request for it finishes
the move, which happens by itself; the answer to a move says `done` false then. A request that was
checked before a move was decided is checked again after it. The audit entry has the ids of who was accepted (`accepted=`) and of the
grants that got an exception (`kept_out=`).

**Before moving:** make a [backup](../backup.md) of the vault and of MVD's database in the same go, and
restore them together: the rights and old addresses in one belong to the places in the other. The
Secrets Service does not know old addresses, so the first move ends the way back to it; move after its
[rollback window](../migration/secrets-service.md). Security migration 3 and identity migration 6 came with
this: an older MVD refuses the database, so going back means restoring the copy from before the upgrade.
An existing install gives its first administrator the two new risky actions with `mvd init --top-up`.

### Arranging the vault by role

"Arrange by role" on the Vault page proposes a place for every item that is not in `roles/`, `shared/` or `people/` yet, from who
read it in the last 30 days (`GET /arrange`):

- read by one role: `roles/<role>`; by several: `shared/<the folder it is in now>`. A role counts when the reader fills it and the
  role itself may read the item;
- read by somebody without such a role, or by nobody: no proposal. Those stand together per reader, and a person says where they go.

It is for a person in the browser with `core.role.read`, and lists only items that person may move. The proposal changes nothing. A
person confirms per group, at most ten items at a time; each is then moved as above, always with `keep_out`, so nobody gets more
access, and with its own line in the audit log. A new folder is made first, with the right for that. It can stop at any moment and go on
another day: what has its place is not proposed again. Where a name is taken at the
proposed place, the proposal has another, with the old folder in front; the person can change it. What is refused stays in the
list. `still_here` in the move refuses an item that somebody else moved meanwhile.

A move with `keep_out` gives each wider right an exception per item, and a right has room for 50 of those. So where somebody may read
all of `roles/` or `shared/`, narrow that right first.

**Before the first group:** make a [backup](../backup.md) of the vault and the database together.

## Removing an item

A removed item goes to the bin and stays there for `security.vault.bin_days` (30, at Settings > Vault).
Nobody can read, change, move or search it meanwhile, and nothing else can take its address (409
`in_bin`; a read answers 404 `in_bin` to whoever may read there).

- **Restoring** puts it back at the same address, also when its folder was removed. Its rights, exceptions,
  limits and old addresses waited for it, so exactly the same people and programs reach it again, with
  the changes made to their rights since.
- **Erasing** is for good: by a person with `security.secret.erase` and a recent passkey sign-in, or by MVD
  itself after the set number of days. The item, the rights and exceptions that name it, and its old addresses
  go. Backups keep the value until they expire. The counts of who read it stay for 30 days, for a leak that shows
  later; a new item at the same address shows them too.
- **Who sees the bin.** Whoever may see the name in its folder, with who removed it and who asked for it since.
- **Still in use.** The first time an agent with the right to read asks for a removed item, a case opens at the
  [Concierge](concierge.md); it closes when the items it asked for are restored or erased. The case names
  the folder, the Vault page the item.
- **An empty folder** goes at once; rights and exceptions given on it stay, and count again when a folder with
  that name is made (409 `folder_not_empty` when an item or a folder is in it). The folder `mvd/` cannot
  be removed, nor an item in it. An item is removed at the address where it is, not at an old one (409 `by_old_address`).

On the Vault page several items of a folder can be chosen, to remove or to move. Each is a request of its own, with
its own check and audit entry, so one that fails stops no other. The audit log has the folder and the item's mark,
as for a read, and the id in the bin.

Like a move, a removal first commits in MVD's database and then changes the vault; when it is cut off in
between, the item is shut and the next request finishes it. When the vault file and the database are from
different moments and the value is in neither place, the item leaves the bin, and the log says `value is
gone`. MVD erases nothing by itself
whose value is back at its address; a person can. In the vault file a removed item sits in a hidden folder under a random name. Security migration 4 came
with this: an older MVD refuses the database, so going back means restoring the copy of the vault and of MVD's
database from before the upgrade, together. An existing install gives nobody the two new actions by itself.

## Importing from a password manager

"Import from a password manager" on the Vault page reads a CSV file as password managers export it, for somebody who may store
values. The browser reads the file; it is never sent or kept. The page shows per item the name, user name, address and the folder it was in, never a
value, 25 at a time. A person ticks what comes along, changes a name where needed and chooses a folder for all or per item. Each is then added
as with "Add an item": first the value, then its details, each with its own right and its own line in the audit log.

- Columns are known by the names that common programs use (`name` or `title`, `url` or `login_uri`, `username`, `password`,
  `notes`, `totp`, `folder`). What is in other columns does not come along; the page names those columns.
- A row that does not fit the first line is not read, and the page gives its number. The file has to be UTF-8, or a password could change.
- What there is more than one of, such as a second address, goes to the notes, and so does the code for one-time passwords. A row without a password but with notes becomes a note.
- From an address, a user name, a password and what follows a question mark are left out. Where it is not certain where a password
  in it ends, the whole address goes to the notes.
- Details that the vault refuses are named, to copy by hand. When something else goes wrong the item stays in the list, and only what is left is sent.
- An item that is there already is never changed: it stays in the list, to give another name.

The CSV file holds every password for anyone to read. Delete it afterwards, also from the bin of the device.

## Exporting the vault

`POST /export` with `{"passphrase"}` (16 to 256 characters) gives `{"file","name","items","left_out","unreadable"}`: a KeePass file (KDBX 4, base64), which KeePassXC and other
programs open without MVD. It is sealed with AES-256 and a key made from the passphrase with Argon2id. MVD keeps neither the file nor the
passphrase.

- Only for a person in the browser, with a passkey sign-in from the last five minutes and `security.vault.export`. An update gives that
  right to nobody, and no template or wildcard has it. `mvd init` and `mvd init --top-up` give it to the first administrator, like every risky action.
- In it are the items on which the person has both that right and `security.secret.read`, both free: not where a read asks first or
  is reported. `left_out` counts the other items they see, and `unreadable`
  names those that are damaged or left meanwhile. Folders become groups, and the details and notes come along.
- Not in it: earlier values, the bin, and the folder `mvd/`. It is no [backup](../backup.md).
- Control characters in a value are in the file as they are; some programs drop them.
- One export at a time: another meanwhile gets a 429.
- Every item in it has a line in the audit log (`security.vault.export`).

## MCP tools

An agent reaches the vault over the MCP server (`/mcp`) with the same actions, scopes, modes
and audit as the API: `vault_folders`, `vault_items {folder}`, `vault_search {query}`,
`vault_read {folder,name}`, `vault_write {folder,name,secret,create_only?}` and
`vault_move {folder,name,to_folder,to_name?,keep_out?,plan_only?}`, which only shows the plan unless
`plan_only` is false. `vault_folder_create {name}` makes a folder, `vault_folder_remove {name}` removes an
empty one. `vault_remove {folder,name}` moves an item to the bin, `vault_bin` lists the bin and `vault_restore {id}`
puts an item back; there is no tool to erase one. `vault_erase_earlier {folder,name}` [asks a person](#earlier-values)
to erase the earlier values of an item. A tool is listed
only when the caller may do its action somewhere; reading or writing a value needs a grant
that names the action exactly and covers the folder, so a role gets values per folder only.
A grant in mode `approve` returns `approval_required`; the agent sends the same call again with
`mvd_approval` once a person approved. There is no passkey step: the MCP caller holds its own
credential (an agent token or an OAuth connection made with a passkey).

## GitHub tokens per role

[ADR 0002](../adr/0002-connections.md), first connection. MVD holds the private key of one
GitHub App and hands out installation tokens: for one repository, one level of access, at most
an hour. The key never leaves MVD, and MVD keeps no copy of a token.

**Setting it up.** Make a GitHub App (Settings, Developer settings, GitHub Apps at GitHub)
without a webhook, with only the repository permissions the levels need (the table in the
ADR), install it on the accounts whose repositories the roles work on, and make a private key.
Fill in the App ID and paste the key in Settings, GitHub; **Check the App** asks GitHub whether
they belong together and says where the App is installed. Delete the downloaded key file. Do not
leave the key in another vault folder or on another machine: whoever has it can make tokens with
everything the App may do.

**Giving a role access.** Grant a level by name, on a repository or an owner, in lower case:

| Grant | Gives |
| --- | --- |
| `security.github.read` on `github:acme/app` | tokens that read `acme/app` |
| `security.github.write` on `github:acme` except `github:acme/billing` | tokens that change any repository of `acme` but that one |
| `security.github.workflows` on `github:acme/app`, mode `approve` | a person approves each token that may change workflow files |

A name that starts with a dot or a dash is percent-encoded there (`acme/.github` is
`github:acme/%2Egithub`). A grant or an exception in another spelling is refused. A person's instruction to an
agent never gives the agent a token. Each level is
its own grant: a role with only `write` cannot ask for a `read` token.

**Asking for one.** `POST /api/security/github/token` `{"repository":"acme/app",
"access":"read"}` (`read`, `write` or `workflows`), or the MCP tools `github_token_read`,
`github_token_write` and `github_token_workflows` with `{repository}`. The answer has `token`,
`expires_at`, `repository`, `access`, the `permissions` GitHub gave, and `left_out`: what the
level holds but the App does not have. A person in the browser needs a passkey sign-in from the
last five minutes, as for a vault value. A token is a secret: use it, never write it down. The
API keeps it out of an AI's context, so prefer it over the MCP tool where a program can ask.

**For git**, [`examples/github/git-credential-mvd`](../../examples/github/git-credential-mvd) is
a credential helper: git asks it for a password, and it asks MVD for a token for that one
repository. It needs `curl` and `jq`, keeps nothing, and works only with a grant in mode
`free` or `report`, because git cannot wait for a person. In the git settings of the agent's
user (the empty `helper` first drops any helper that would store the token):

```ini
[credential "https://github.com"]
    helper =
    helper = /usr/local/bin/git-credential-mvd https://mvd.example.test /var/lib/example-agent/agent-a.token write
    useHttpPath = true
```

| Answer | Code | Meaning |
| --- | --- | --- |
| 409 | `github_not_set_up`, `github_settings_invalid` | the App ID or key is missing or cannot be used |
| 502 | `github_app_refused` | GitHub refuses the App ID and key |
| 502 | `github_not_installed`, `github_suspended`, `github_no_permission` | the App does not reach this repository, is suspended, or may not read code |
| 502 | `github_moved` | the repository has a new name or owner: ask for that |
| 502 | `github_not_as_asked` | GitHub's token was wider or longer than asked; MVD revoked it |
| 502 | `github_unavailable` | GitHub did not answer, or not as expected |

**Audit and ending it.** Each request gives two entries, asked and the outcome, with the level
and the repository, never the token. In mode `approve` an approval is used up when the request
runs, also when GitHub then fails. Ending the assignment or the grant stops new tokens at once;
one already handed out works until its hour is over.

## Managing a repository at GitHub

[ADR 0002](../adr/0002-connections.md), first connection, decision 8. With `security.github.manage`
on `github:acme/app` (or `github:acme`) a role manages a repository through MVD: MVD does it itself
and gives no token. `POST /api/security/github/manage` or the MCP tool `github_manage` with
`repository`, `operation` and what that operation takes: `name` (the branch, secret or variable),
`environment`, `number` (from the list) and `body` (the fields of
[GitHub's REST API](https://docs.github.com/en/rest)). A person in the browser needs a passkey
sign-in from the last five minutes.

| For | Operations |
| --- | --- |
| Settings | `settings.read`, `settings.change`, `topics.set`, `alerts.on`, `fixes.on`, `fixes.off` |
| Branch rules and required checks | `protection.read`, `protection.set`, `protection.remove`, `checks.set`, `ruleset.list`, `ruleset.read`, `ruleset.add`, `ruleset.change`, `ruleset.remove` |
| Own runners | `runner.list`, `runner.code`, `runner.remove` |
| What GitHub Actions may do | `actions.read`, `actions.set`, `actions.token.read`, `actions.token.set` |
| Workflows and runs | `workflow.list`, `workflow.start`, `workflow.on`, `workflow.off`, `run.again`, `run.again.failed`, `run.cancel` |
| Secrets and variables | `secret.list`, `secret.key`, `secret.set`, `secret.remove`, `variable.list`, `variable.add`, `variable.change`, `variable.remove` |
| Environments | `environment.list`, `environment.set`, `environment.remove`, `environment.secret.list`, `environment.secret.key`, `environment.secret.set`, `environment.secret.remove`, `environment.variable.list`, `environment.variable.add`, `environment.variable.change`, `environment.variable.remove` |
| Alerts | `alert.list`, `alert.set`, `leak.list`, `leak.set` |
| Who gets in | `person.list`, `invitation.list`, `key.list`, `hook.list` |
| A whole copy | `repository.copy` |
| A new repository | `repository.create`, with a right of its own: see below |

```json
{"repository": "acme/app", "operation": "checks.set", "name": "main",
 "body": {"strict": true, "contexts": ["tests"]}}
```

- **Not possible, at any grant:** moving a repository to another owner (GitHub lets no App do it),
  and plans, budgets, paid features and the bill of a personal account. That stays
  with a person at GitHub.
- **A secret** is sealed first: ask `secret.key`, seal the value with it (libsodium sealed box) and
  send `{"encrypted_value", "key_id"}` with `secret.set`. MVD never sees the value.
- **`runner.code`** gives a code to register a runner, a secret for an hour; not for a public
  repository, where anyone could run code on that machine. A runner sees the token and the secrets of the jobs
  it runs, so grant this action only to a role that may have those, or in mode `approve`.
- **`actions.token.set`** only holds the standing token of workflows back (`read`, no approving).
- **Starting or repeating a workflow** in a private repository uses its Actions minutes.
- **Branch rules on a private repository** need a paid plan at GitHub; it says so in its refusal.
- **The App needs** at GitHub, under Permissions & events, read and write on Administration,
  Secrets, Variables, Environments, Actions, Dependabot alerts and Secret scanning alerts, on
  Webhooks for `hook.*`, on Repository creation for `repository.create`, and read on Contents, Issues and Pull requests for a copy. After
  saving, the account it is installed on approves them once. Whoever holds the App's key can then
  do everything these allow, also what MVD does not offer: keep it on the server only.

Refusals are those of a token, and `github_no_permission` (names what the App lacks),
`github_refused` (with GitHub's own reason), `github_public_runner`, `github_id_first`, `github_copy_first`,
`github_copy_misses`, `github_copy_busy`, `github_exists`, `github_name_granted` and `github_name_excepted` (409), `github_copy_failed`, and `github_unsure`: GitHub did
not answer a change, so look whether it was done before you retry. The audit log has each request
twice, asked and the outcome, with the operation, its target and the names of the fields.

### A new repository

`repository.create` with `security.github.create` on `github:acme/new`, or on `github:acme` for any name.
`repository` is the new name, in lower case; `body` may have `description` and `auto_init` (`true`
gives it a first commit). It takes no yes of its own, because nobody else gets in and it can be
undone; a grant in mode `approve` asks a person each time anyway.

- **Always private.** Making it public is `repository.visibility`, with its yes. When GitHub made
  something else, the answer is `github_not_as_asked`: look at GitHub at once.
- **For a personal account** that the App is on (`github_not_personal` for an organization).
- **A name with rights on it is refused** (`github_name_granted`): a grant on exactly this name was
  given for an earlier repository, and the new one must not fall under it. End it first, and give new
  rights after the repository is there. A grant on the owner (`github:acme`) covers new ones too, also
  through a token that is limited to this name: that limit gives nothing by itself.
- **The answer** has GitHub's number (`id`), which the big steps ask for as `repository_id`. When the App is on
  chosen repositories only and does not reach the new one, a person adds it at GitHub.
- The token for this can make repositories for that account and read the names
  of those the App reaches; it stays in MVD, which ends it right after.

### Big steps at GitHub

Decision 9 of the same ADR. These go through the same address and tool, but each has an action
of its own and takes a person's yes, every time:

| Operation | Action | Takes |
| --- | --- | --- |
| `repository.delete` | `security.github.delete` | `body.copy`: the name that `repository.copy` gave; `body.without` when the copy misses something |
| `repository.visibility` | `security.github.visibility` | `body.visibility`: `public` or `private` |
| `repository.rename` | `security.github.rename` | `body.name` |
| `person.give` | `security.github.access` | `name` (the account), `body.permission` in an organization |
| `key.give` | `security.github.access` | `body`: `title`, `public` (the public SSH key), `read_only` |
| `hook.give`, `hook.change` | `security.github.access` | `body`: `config` (`url` with https, `content_type`, `secret`), `events`, `active` |
| `person.remove`, `invitation.remove`, `key.remove`, `hook.remove` | `security.github.access` | `name` (the account), or `number` from the list |

**Which repository.** A deletion names its copy. The other steps name `repository_id` next to
`repository`: GitHub's own number, which stays with a repository when its name goes to another one.
Without it the answer is `github_id_first`, which says the number. MVD compares it before it asks the
person and again right before the step.

**A new name with rights on it is refused** (409 `github_name_granted`), as for [a new repository](#a-new-repository):
end those rights first. The same goes when somebody has rights on all but this repository (`github_name_excepted`): make
that exception for the new name first, or they would get in. MVD looks before it asks the person and again before the yes
is used. The rights on the old name, also stricter ones that ask or report first, do not go along: give them on the new name after the change, and end the old ones,
which also stand in the way of changing the name back.

**The yes, in one of two ways:**

1. **In MVD.** The answer is `202` with the id of an approval. The person sees the step and the
   repository under "Waiting for you" and taps Approve, in their own strong sign-in. Then the same
   request goes again with that id (`MVD-Approval`, or `mvd_approval` over MCP). It counts for exactly
   this request, once, for 24 hours. Nobody approves their own request, a person neither: have an agent ask, or somebody
   else approve.
2. **Given elsewhere:** typed in a chat or said in a call. Only for what deletes nothing and lets nobody in: another name,
   making it private, and taking access away. Send it along as `said`:
   `{"words": "yes, rename it", "where": "project chat, 23-12-2026 16:15"}`. The step goes at once.
   The words and the place are in the audit log and under Reports. With deleting, making public and letting
   somebody in (`person.give`, `key.give`, `hook.give`, `hook.change`) the answer is 400
   `yes_only_in_mvd`, whatever the mode of the grant, and nothing is asked or done.

**An approval is used once, also when GitHub fails.** MVD checks what it can (the repository, the copy, the
App's permissions, own runners) before it uses the approval up, and leaves it alone when that fails. After
that it counts as used, whatever GitHub answers: GitHub may have done the step without saying so, and
one approval never leads to two runs. Look at GitHub first, then ask again. MVD cannot count a yes given
elsewhere (`said`): whoever sends it along does so once, and asks the person again after a failure.

**What is a hard limit and what is an agreement.** The first way is hard. The second is an agreement:
MVD cannot check that the person said it, so an agent that is wrong, misled or lying gets through. That
is why it does not count for deleting, making public and letting somebody in.
For the other steps whoever gives the grant chooses: mode `approve` allows only the first way, mode `report` or `free`
both. A new grant has mode `free` unless you choose another. The hard limits that stay in either case are the copy, the one repository and step, and the log.

- **A copy before deleting.** `repository.copy` (with `security.github.manage`) writes
  `repository-copies/<owner>__<name>__<time>/` in the data directory: `code.bundle` with every
  branch, tag and pull request, `wiki.bundle`, the issues, pull requests, reviews, comments, labels,
  milestones, releases and their files, and `about.json` with counts and checksums. Deleting is
  refused (`github_copy_first`) without a whole copy of at most seven days old, or when something
  changed after it: a push, the wiki, an issue, a comment, a label, a milestone or a release. A new
  copy has another name, so it takes a new approval. Making one can take minutes; asking again gives the
  copy that is there.
- **Named in `missing`:** `wiki` when GitHub shows no wiki (it says the same when there is none),
  `lfs` when any commit of the code or the wiki used Git LFS, `discussions` when they are on, `issues` when they are switched
  off (that hides them, it does not remove them: switch them on to copy them), `forks` when a private
  repository has forks: GitHub deletes those along. Deleting then needs the same
  names in `body.without`, so the person sees them in the question.
- **Not in a copy, and not named:** the values of secrets, the settings around Actions, rules and
  access, logs of runs, draft releases, files that people put in an issue or comment, security
  advisories, packages, pages and stars.
- **The last look** at GitHub is right before the deletion, after the files were checked. Something
  written in those few seconds is lost: archive a repository that is still in use first.
- **Getting it back.** Within 90 days a person can restore most deleted repositories at GitHub
  (Settings, Repositories, Deleted repositories). From the copy: `git clone --mirror code.bundle`,
  then `git push --mirror` to a new repository; issues are only there to read.
- **MVD removes a copy after 90 days**, by itself, and writes that in the audit log. It looks every hour.
  Until then a copy holds private code in the clear, readable by MVD's user only: take the directory
  into the backup. To keep one longer, or to work from
  one that came back from a backup, give its directory another name: MVD only removes what still has the
  name it gave. A copy whose `about.json` cannot be read stays.
  Names that start with `.leaving-mvd-` are for copies on their way out: what has one goes.
- **Public is for good:** who copied it keeps it. Look through the code and its history for secrets
  first. It is refused while the repository has runners of its own;
  MVD does not see the runners of an organization. Going private loses stars and
  watchers, and a private repository uses Actions minutes.
- **After a new name** GitHub sends the old address on, but MVD's grants and checks go by name:
  change those too.
- **Taking access away** takes a yes as well: it can lock someone out or stop a deployment. A key, a
  webhook or an invitation goes by its number from the list, and that number is what the person sees.
- **The address of a webhook** is shown as its host only (`https://example.test/…`), because the rest is
  often a secret. In an approval it is whole: the person has to see where it goes,
  and who may read the audit log still finds it in the history of approvals.
- **In an approval** the `secret` of a webhook is masked; a public SSH key is shown.

## The Vault page

`#/vault` in the dashboard (menu Vault; the old `#/security` goes there) opens on all items a person may see, in one list: name, kind, user name, what it is for, folder, and whether it has ended. The list
narrows while somebody types, on every word of what is on the row and on the address; that happens in the browser, and never on values or notes. Copy on the row puts the value on the clipboard
without showing it: it asks for the same recent passkey, counts to the same limit a minute and is recorded like Show. The tab Folders (`#/vault?view=folders`) has the folders, each with how many items
one may see in it, and, when a folder opens, its item names. Adding an item
takes a name, a value and, if wanted, its details; MVD can make a strong password, in the browser: 24 letters and digits
(about 140 bits), or, for a password that has to be typed, seven common Dutch words with a hyphen between them (77 bits). The 2048 words are in
`mvd/ui/static/vault_words.js`; they were chosen for MVD, so no licence of a word list applies. A service that asks for a capital or a digit, or that
takes fewer than 62 characters, may need the first kind.
Add an item above the list asks first where it belongs, and proposes the folder of each role (`roles/<role>`, made on the way). That gives
the role no right: access is given on the page of the item, which opens next.

Each item has a page of its own, `#/vault?folder=F&item=N`; an old address goes on to the new one. It shows the details,
with its folder, Copy for the user name, which program read it last (to the hour), since when the value is there ([as far as MVD knows](#what-to-look-at)), and the value and the notes only after a tap on Show; they hide themselves after a minute and are
never kept when the page changes. Copy puts the value on the clipboard without showing it, and counts as a read like Show. Below
stand changing the value or the details (an explicit Save; line breaks are kept), who used the item (to the hour), who can
reach it, with a form that lets a role reach this one item (the same grants as on the page of the role), moving it, and removing it to the bin. When the passkey sign-in is older than five minutes, the page asks
for a passkey confirmation in place and then repeats the step.

The folder `mvd/` shows a shield and "Used by MVD itself": its item names without a page or Add,
and a link to Settings. Under a folder stands who can reach it. The tab Upkeep (`#/vault?view=upkeep`) holds what is for once in a while: [what to look at](#what-to-look-at), [arranging by role](#arranging-the-vault-by-role), [importing](#importing-from-a-password-manager), [exporting](#exporting-the-vault), the bin and the old addresses. Items
of a folder can be chosen together, to remove or to move; removing first shows who read them last, and can be undone at once. The page of a role
has a card Vault: which folders and items the role reaches, reading only or also changing, and whether
it is free, reports or asks first. The page of an agent or program under Who says what it read in the vault in the last 30 days, and what it can read
and did not: a right that may go. The page uses the API above and holds no rights of its
own.

## Importing Secrets Service tokens

`mvd security import --data DIR` reads the token rows of the vault in `MVD_VAULT_DIR` (with
its key) and shows, as counts only, what it would import. With `--apply` it writes the
import in one transaction; it runs once. Each token becomes an agent principal
`vault-<first 8 characters of its id>` with its bearer digest, label, expiry and revocation,
and grants that reach exactly what it reached in the Secrets Service:

- an agent token reads (`security.secret.read`, `security.folder.read`) and writes
  (`security.secret.write`) on its folders, or on every folder;
- writing also allows a new subfolder (`security.folder.create`, checked on the parent)
  inside a folder it writes, never the folder itself; a token that writes everywhere gets that inside each top-level folder that exists
  at the import, because only an admin token makes a top-level folder (inside a later
  top-level folder it needs a new grant; the compatibility API checks the Secrets Service
  rule itself: write on the parent folder);
- a policy token gets a grant at each place its default or a rule gives a right, leaving
  out (`excluded`) every deeper place where a rule takes that right away, also below a
  rule that keeps it, so the most specific rule still wins;
- an admin token gets `security.folder.read`, `security.folder.create` and
  `security.token.manage`, never a value.

The grants are made by the domain's own principal `vault`, which holds every security
action and has no token; the import makes it and refuses when the name `vault` is taken.
A policy that would need more than 50 exceptions in one grant is refused (split it first).
A row whose seal does not check, a name already in use or a
second run stops the import before anything is written. The table `vault_token` keeps the
Secrets Service id, kind and issuer of each imported token for the compatibility API and
the rollback.

## The old API on its old address

`mvd serve --vault-compat 127.0.0.1:PORT` also serves the Secrets Service API (`/api/v1`) on
the address it had, so programs with a Secrets Service token keep working unchanged after the
import. It answers only a loopback client whose `Host` is that address, with no forwarding
headers and no `Origin`, and reads bodies as strictly as before. `get`, `put`, `search`,
`folders/list` and `folders/create` give the same answers and errors as the Secrets Service,
with one addition: 429 `too_many_requests` with `Retry-After` above the
[read limit](#limit-and-alert-on-reading-values), so a program that reads much must wait and try again;
each request runs as the principal the token became, through core permissions, and value
reads and writes are audited. An agent token makes a subfolder where it may write the parent;
an admin token makes any folder; any other MVD token needs `security.folder.create` on the
parent, as in `/api/security`.

When clients reached the Secrets Service through a private TLS gateway on the same machine (its
`--trusted-private-host` with `--trusted-device-file`), give the same to MVD:
`--vault-compat-host NAME:PORT` (the gateway's exact authority, up to five) and
`--vault-compat-devices PATH` (a private 0400 or 0600 file of the mvd user, one client address
per line, read on every request). A request through the gateway is then accepted only in the
gateway's exact shape: a loopback client, `Host` and `X-Forwarded-Host` both that authority,
`X-Forwarded-Proto: https`, exactly one `X-Forwarded-For` that is a listed device, and no
`Forwarded`, `X-Forwarded-Port` or Funnel header. A browser `Origin` stays refused.

Token management (`tokens/list|create|revoke`) answers as it did for an admin token, with the
same checks and errors (a lifetime of 1 to 720 hours, never past the issuing admin token's own
expiry). It needs `security.token.manage` on every folder; issuing also needs an admin token
from the import, because the new token names it as its issuer. Each change is made on both
sides, so the Secrets Service could take over again during the rollback window (gate point 7
of the migration plan):

- **issue**: a sealed row in the Secrets Service token tables first, then the principal
  (`vault-<id>`), its token and its grants in core, exactly as the import makes them. When
  anything in core fails (the change, its audit entry or the commit), the new row is taken
  back; its value was never handed out.
- **revoke**: the id is checked against the Secrets Service tables, then the core token is
  revoked and committed with its audit entry, then the row gets its revocation and a fresh
  seal. If that last step fails, the token is already dead in MVD and the caller gets
  `unavailable`; revoking it again finishes the row. Revoking an imported token ends it in
  both places. Admin tokens are not revoked here, as before.
- **list**: the agent and policy tokens from the Secrets Service tables, in its shape.

During the window, change vault tokens through this API, so both sides stay the same.
