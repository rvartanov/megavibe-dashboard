# Settings

ADR: [0011](adr/0011-one-product.md) decisions 7, 8 and 10; design:
[product.md](design/product.md) section 3. Nederlands: [settings.nl.md](settings.nl.md).

Server settings are kept by core. A person's own sign-in methods, mail address and
notifications are on their own pages (Passkeys, Notifications), never here.

## Rights

- `core.settings.read` (read): see the settings and their status, and the menu entry.
- `core.settings.manage` (risky): change them and send the test mail. Never proposed and never
  covered by a wildcard: the first administrator gets it by name (`mvd init`, or
  `mvd init --top-up` on an existing install). A bearer token never changes a setting. The
  audit log names the key, never the value.
- Changing anything asks for a fresh sign-in with a passkey (or a password with a second
  step), at most 15 minutes old, in the browser.

## Resolving a value

1. The environment (or a systemd credential for a secret) wins and locks the setting. A value
   set there goes through the same check as one saved on the page; one that does not fit is
   not used and its card shows a problem (never the value). For mail this means: an
   incomplete or invalid mail configuration in the environment does not stop the server; MVD
   sends no mail and the Mail card says why.
2. Otherwise the value saved on the page (table `setting`: key, JSON value, who, when).
3. Otherwise the default.

A secret is write only: it is never shown back. A secret set on the page is kept in the vault
folder `mvd/` (`mvd/mail-smtp-password`) through the `SecretStore` port a domain gives
(`Domain.secret_store`); the `setting` row records only who set it and when. Without one,
saving or clearing a secret answers "needs the vault, or a credential on the server". Settings
declared as set when installing (program paths, ports) only show whether they are set, never a
path.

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

Mail settings are read at each send, so a change works without a restart. The mail test goes
to the caller's own confirmed mail address.

## Background work

Each job writes a heartbeat (job, when) when it went through; a domain declares its jobs in its
domain contract (`Domain.jobs`). A late job makes the card a problem; a required job that
never ran makes it "not set up"; an optional one does not.

| Job | Runs | Late after |
| --- | --- | --- |
| Waking agents (the server, or `mvd wake send`) | every 20 seconds | 5 minutes (optional) |

## API

Under `/api/core`: `GET /settings` (each setting with `source`: `default`, `saved` or
`environment`; a secret or path only with `present`; `editable` and `locked`; `invalid` for a
value set on the server that does not fit), `PUT /settings/{key}` with
`{"value": ...}`, `DELETE /settings/{key}`, `POST /settings/mail/test`, `GET /settings/status`
(one status line per card; Background work with one item per job). A setting of kind
`people` also lists the active people who can be picked (name and whether a confirmed mail
address exists, never the address) and the default. A domain declares its settings in its domain contract
(`Domain.settings`) and its status lines in `Domain.setup`.
