# Settings

ADR: [0011](adr/0011-one-product.md) decisions 7, 8 and 10; design:
[product.md](design/product.md) section 3. Nederlands: [settings.nl.md](settings.nl.md).

**Settings** in the menu is the server only. A person's own sign-in methods, mail address and
notifications are on their own pages (Passkeys, Notifications), never here.

## For a person

- The page has one card per topic: General, Mail, Monitoring alerts, DNS, GitHub, Vault, This server, Background
  work, About. Closed, a card is one line: its name, an icon and a word (Works, Not set up,
  Problem, Not used), and what is missing. Tap the line to open the card; a card with a
  problem is open already.
- A card has one **Save**. It sends only what you changed, all at once: when one value does not
  fit, nothing is saved and the reason shows next to that field. A password goes with the
  same Save: it is saved after the other values, and when that fails the page says what was
  saved and what was not. **Back to the default**, or emptying a field, removes a saved value.
  An empty field names its default. What you typed and did not save yet stays when something else is saved. Times are 24-hour
  `HH:MM`.
- A value set on the server shows as read only, "Set on the server" ("older setting" for a
  variable that is still honoured from before). Clear it on the server to change it here.
  A value on the server that does not fit shows "The value on the server is not valid" next
  to the field (never the value itself), and its card names it under "Not valid".
- A secret (the SMTP password, the DNS key, the GitHub App key) is write only: type a new one and
  **Save**, or **Remove** it; an empty field keeps what is there. It is never shown back. Without a vault the field is greyed: "Needs the vault, or a credential on the
  server".
- Mail has **Send a test mail to me**: it goes to your own confirmed mail address.
- Monitoring alerts has **Who gets alerts**: a tick per person, with one Save. A person without a
  confirmed mail address is greyed with that reason. Nobody picked: the maintainer (the first
  administrator). When nobody picked can be reached any more (left, or no confirmed mail
  address), the alerts go to the maintainer too and the card shows a problem until the list
  is fixed. An older address set on the server shows only "Set on the server", never the
  address. Monitoring sends its alerts through Mail, one mail per person.
- DNS has the provider login, the zones and the key (write only, paste the PEM key), and
  **Read the zones now**: it reads every zone afresh and says how many zones and records it
  read, or what went wrong. MVD never changes a record from a page; these settings only feed
  the read-only DNS overview. A DNS value set on the server that does not fit (for example a
  zone list that names no valid zone) is a problem on the card: MVD then reads and changes no
  DNS at all, so an invalid zone list never widens to every zone on the account.
- GitHub has the App ID and the private key of the GitHub App (write only, paste the whole .pem
  file), and **Check the App**: it asks GitHub whether they belong together and says on which
  accounts the App is installed. Who gets a token is decided by the rights of a role
  ([security.md](domains/security.md#github-tokens-per-role)). Without an App the card shows
  "Not used".
- AI services has a key per provider that monitoring reads usage or credit with (write only,
  [monitoring.md](domains/monitoring.md#ai-services)). MVD never hands these keys out and uses
  them for nothing else. Without keys the card shows "Not used".
- Background work lists each job (monitoring round, watching machines, waking agents, the
  daily exports) with its state, last run, and, when it is late or never ran, the command
  the timer on the server should run, in the order of the table under Background work. An
  optional job that never ran shows "Not used", not a warning. Each item has `required`
  (`true` or `false`) in `GET /settings/status`.
- Changing anything asks for a fresh sign-in with a passkey (or a password with a second
  step), at most 15 minutes old, in the browser. The page asks for it at the moment you save.

## Rights

- `core.settings.read` (read): see the settings and their status, and the menu entry.
- `core.settings.manage` (risky): change them and send the test mail. Never proposed and never
  covered by a wildcard: the first administrator gets it by name (`mvd init`, or
  `mvd init --top-up` on an existing install). A bearer token never changes a setting. The
  audit log names the key, never the value.

## Resolving a value

1. The environment (or a systemd credential for a secret) wins and locks the setting. A value
   set there goes through the same check as one saved on the page; one that does not fit is
   not used and its card shows a problem (never the value). For mail this means: an
   incomplete or invalid mail configuration in the environment does not stop the server; MVD
   sends no mail and the Mail card says why.
2. Otherwise the value saved on the page (table `setting`: key, JSON value, who, when).
3. Otherwise the default.

A secret set on the page is kept in the vault folder `mvd/` (`mvd/mail-smtp-password`,
`mvd/dns-transip-key`); the `setting` row records only who set it and when. The Vault page
shows that folder with "Used by MVD itself": item names only, never read, changed or added
there ([security.md](domains/security.md)). Without the vault, saving or clearing a secret
answers "needs the vault, or a credential on the server". Program paths, ports, the vault
folder and its key are set when installing: the page shows whether they are set, never a path
or a value.

**Upgrade note.** From this version on the vault folder `mvd/` (and every folder below it) is
reserved for MVD. A vault that already holds items there from before keeps them, but they can
no longer be read, changed or listed in a search through the vault pages, the API or the
compatibility API (refused, as for any reserved item). MVD does not hide this: at start-up it
writes a warning in the log with the number of such items and their folders (never a name or
a value), and the Vault card on Settings shows a problem until they are moved. Move them to
another folder with the vault tools on the server.

### Where a secret goes

A secret can name the settings that decide where it is sent (`Setting.tied`); for the SMTP
password these are the mail server, port, encryption and user name. So that nobody with
`core.settings.manage` can point a saved password at a server of their own and read it with
the mail test:

- While the password is set on the server (file or credential), these settings are locked too
  (409 `locked_environment`), also when they are not set in the environment themselves.
- While the password is saved on the page, changing (or clearing) one of them removes the
  saved password from the vault: enter it again for the new server. The answer lists it
  under `cleared`. Saving the same value again changes nothing.
- On the page, while a password is saved, these fields show beforehand "Changing this removes
  the saved password"; after such a change the page says the password must be entered again.
  A field locked because the password is on the server reads "Set on the server, because the
  password for it is set there"; the answer gives the reason in `locked` (`environment` or
  `deploy-time`) and each secret lists its settings under `tied`.

## The settings

| Key | Card | Environment (wins) | Default |
| --- | --- | --- | --- |
| `core.general.address` | General | none | none |
| `core.general.language` | General | `MVD_MONITORING_MAIL_LANGUAGE` (older) | `nl` |
| `core.general.timezone` | General | `MVD_MONITORING_TIMEZONE` (older) | `Europe/Amsterdam` |
| `core.general.quiet_start`, `core.general.quiet_end` | General | none | `23:00`, `08:00` |
| `core.mail.smtp_host` | Mail | `MVD_MAIL_SMTP_HOST` | none |
| `core.mail.smtp_security` | Mail | `MVD_MAIL_SMTP_SECURITY` | `tls` |
| `core.mail.smtp_port` | Mail | `MVD_MAIL_SMTP_PORT` | 465 / 587 |
| `core.mail.smtp_user` | Mail | `MVD_MAIL_SMTP_USER` | none |
| `core.mail.smtp_password` (secret) | Mail | `MVD_MAIL_SMTP_PASSWORD_FILE`, credential `smtp-password` | none |
| `core.mail.sender` | Mail | `MVD_MAIL_SENDER` | none |
| `monitoring.notices.recipients` (people) | Monitoring alerts | `MVD_MONITORING_MAIL_RECIPIENT` (older, an address) | the maintainer |
| `system.dns.login` | DNS | `MVD_DNS_TRANSIP_LOGIN` | none |
| `system.dns.zones` | DNS | `MVD_DNS_ZONES` | every zone on the account |
| `system.dns.transip_key` (secret) | DNS | `MVD_DNS_TRANSIP_KEY_FILE`, credential `dns-transip-key` | none |
| `security.github.app_id` | GitHub | `MVD_GITHUB_APP_ID` | none |
| `security.github.app_key` (secret) | GitHub | `MVD_GITHUB_APP_KEY_FILE`, credential `github-app-key` | none |
| `core.files.max_mb`, `.per_thing`, `.owner_mb`, `.total_mb` | Files | none; the key is the credential `files-master` or `MVD_FILES_KEY_FILE` ([files.md](files.md)) | 25, 10, 1024, 5120 |
| `security.vault.reads_per_minute`, `security.vault.items_per_day` | Vault | none | 60 and 40; how fast an agent may read values, and from when many different ones give an alert ([security](domains/security.md)) |
| `monitoring.ai.openrouter_key`, `.elevenlabs_key`, `.deepseek_key` (secret) | AI services | `MVD_AI_OPENROUTER_KEY_FILE`, `MVD_AI_ELEVENLABS_KEY_FILE`, `MVD_AI_DEEPSEEK_KEY_FILE` | none |
| `ai.voice.listen`, `.turns_per_hour`, `.turns_per_day` | Voice | none | `off`, 60, 300; where speech becomes text and how often ([ai](domains/ai.md)) |
| `ai.voice.aloud`, `.elevenlabs_voice`, `.aloud_characters` | Voice | none | `off`, none, 2000; who reads answers aloud, with which voice, and the longest text |
| `ai.voice.elevenlabs_key` (secret) | Voice | `MVD_AI_VOICE_ELEVENLABS_KEY_FILE` | none |
| `ai.voice.openai_key` (secret) | Voice | `MVD_AI_VOICE_OPENAI_KEY_FILE` | none |
| `concierge.ai.provider`, `.model`, `.level` | Concierge | none | `off`, none, `medium`; who runs the model, which one from its own list, and how much it thinks ([concierge](domains/concierge.md)) |
| `concierge.ai.fallback_provider`, `.fallback_model`, `.fallback_level` | Concierge | none | `off`, none, `medium`; who goes on when the first choice cannot |
| `concierge.ai.anthropic_key` (secret) | Concierge | `MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE` | none |
| `concierge.ai.fallback_paid` | Concierge | none | `no`; whether the fallback may cost money when the first choice does not |
| `ai.claude_code.socket` | Concierge | `MVD_AI_CLAUDE_CODE_SOCKET` | none; only on the server: the socket of Claude Code there |
| `ai.gateway.address` | Concierge | `MVD_AI_GATEWAY_ADDRESS` | none; the address of GatewaySynergy |
| `ai.gateway.key` (secret) | Concierge | `MVD_AI_GATEWAY_KEY_FILE` | none; another address removes it |
| `ai.muse.address`, `concierge.ai.side_chat` | Concierge | none | none; the server that talks with Muse, and the one chat to use there |
| `ai.muse.sign_in` (secret) | Concierge | none | none; MVD keeps it after you sign in from the card; another address removes it |
| `ai.openai.key` (secret) | Concierge | `MVD_AI_OPENAI_KEY_FILE` | none |
| `ai.google.key`, `ai.xai.key` (secret) | Concierge | `MVD_AI_GOOGLE_KEY_FILE`, `MVD_AI_XAI_KEY_FILE` | none |
| `ai.openrouter.key` (secret) | Concierge | `MVD_AI_OPENROUTER_KEY_FILE` | none |
| `ai.compatible.address`, `.cents_in`, `.cents_out` | Concierge | `MVD_AI_COMPATIBLE_ADDRESS` (the address; needed when its key comes from the server) | none; an address with the OpenAI API and its price per million tokens, in dollar cents |
| `ai.compatible.key` (secret) | Concierge | `MVD_AI_COMPATIBLE_KEY_FILE` | none; another address removes it |
| `security.vault.bin_days` | Vault | none | 30; days that a removed secret can be restored ([security](domains/security.md#removing-an-item)) |
| `security.vault.directory`, `security.vault.key` | Vault | `MVD_VAULT_DIR`, `MVD_VAULT_KEY_FILE` | status only |
| `system.server.*`, `monitoring.server.registry` | This server | `MVD_SYSTEM_*`, `MVD_MONITORING_REGISTRY` | status only |

The server time zone and quiet hours are used by monitoring for its alerts. Mail and DNS
settings are read at each use, so a change works without a restart.

Monitoring's alerts go through Mail (in the server language, with a link to the Monitoring
page at the address of this MVD). Monitoring's own older mail settings
(`MVD_MONITORING_SMTP_*`, `MVD_MONITORING_MAIL_SENDER`, `MVD_MONITORING_SMTP_PASSWORD_FILE`,
`MVD_MONITORING_MAIL_FILE`) still win when set, so a running install keeps sending as before;
the Monitoring alerts card then says so. Remove them on the server to use Mail and the list.

## Background work

Each job writes a heartbeat (job, when) when it went through; a domain declares its jobs in its
domain contract (`Domain.jobs`). A late job makes the card a problem; a required job that
never ran makes it "not set up"; the daily exports are optional.

| Job | Runs | Late after |
| --- | --- | --- |
| Monitoring round (`mvd monitoring run`) | every minute | 10 minutes (not used while nothing is watched) |
| Watching machines, certificates and register dates (`mvd system watch`) | every five minutes | 20 minutes |
| Waking agents (the server, or `mvd wake send`) | every 20 seconds | 5 minutes (optional) |
| Export of the desired state (`mvd system export`) | daily | 26 hours (optional) |
| Copy of the wiki (`mvd docs export`) | daily | 26 hours (optional) |

## API

Under `/api/core`: `GET /settings` (each setting with `source`: `default`, `saved` or
`environment`; a secret, a path, a deploy-time setting or an older list of people set on the
server only with `present`, never its value; `editable` and `locked`; `invalid` for a
value set on the server that does not fit), `PUT /settings/{key}` with
`{"value": ...}`, `PATCH /settings` with `{"changes": {key: value}}` (several at once, all or
nothing; `null` is back to the default; never a secret), `DELETE /settings/{key}`, `POST /settings/mail/test`, `GET /settings/status`
(one status line per card; Background work with one item per job). A setting of kind
`people` also lists the active people who can be picked (name and whether a confirmed mail
address exists, never the address) and the default. A domain declares its settings in its domain contract
(`Domain.settings`) and its status lines in `Domain.setup`.

As a tool (`core_settings`, for agents and the Concierge) the same list is shorter, so that it fits: a field
that is empty or `false` is left out, except `value` and `present`. A field that is not there therefore means "none"
or "no"; a `0` is always there. The API itself leaves nothing out.
