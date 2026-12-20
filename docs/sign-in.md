# Signing in

People sign in to MVD in one of these ways (ADR 0001, ADR 0010):

- **Passkey.** The usual way: fingerprint, face or screen lock. Add one per device under
  Account (`#/passkeys`).
- **Name, password and a second step.** For a device where a passkey does not work. Under
  Account, first set up a second step: an authenticator app (scan or type the key, confirm the
  first code) and/or a mail address (confirm the code that is mailed to it). Then set a password
  of 10 to 200 characters. Signing in asks for the name and password, then for a 6-digit code
  from the app or, on request, by mail. A password never works alone, and its last second step
  cannot be removed while a password is set.
- **A link by mail.** "No access?" on the sign-in page mails a one-time sign-in link to the
  person's confirmed mail address. The page gives the same answer whether or not the name
  exists. The link always uses a configured address (`mvd serve --origin`); without one no
  link is sent.
- **A pasted token.** For a quick test; it is not a strong sign-in.
- **A one-time link.** `mvd link --data DIR --origin https://<address> <name>` on the server
  prints a link that works once within 15 minutes. It is the way back in when nothing else
  works; afterwards add a passkey or set up a password.

A passkey, and a password with its second step, count as a **strong** sign-in: only those show
vault values, mark Concierge messages as instructions and sign in to other services through
MVD. A link (by mail or from `mvd link`) and a token do not.

## Limits

- After 5 failed passwords or codes within 15 minutes, password sign-in waits 15 minutes for
  that person. Failures also count against the client, like every failed sign-in.
- After a correct password the browser has 5 minutes and 5 tries for the code.
- An authenticator code works once. A mail code works once, for 10 minutes and 5 tries.
- At most 3 mails an hour per person (codes and links together).
- Changing or removing the password, the authenticator or the mail address needs a sign-in
  from the last 15 minutes, is audited (never with a secret or code), ends the person's other
  password sessions and sends a security notice to the mail address (and to the old address
  when it changes).

## Mail

MVD sends its own mail (codes, links, notices) only when these settings are present in the
environment of the MVD service; without them, mail is off and the account page says so.

| Setting | Meaning |
| --- | --- |
| `MVD_MAIL_SMTP_HOST` | SMTP server |
| `MVD_MAIL_SMTP_PORT` | port (default 465 for `tls`, 587 for `starttls`) |
| `MVD_MAIL_SMTP_USER` | SMTP user name |
| `MVD_MAIL_SMTP_SECURITY` | `tls` (default) or `starttls` |
| `MVD_MAIL_SENDER` | the From address |
| `MVD_MAIL_SMTP_PASSWORD_FILE` | file with the SMTP password; otherwise the systemd credential `smtp-password` |

With systemd, keep the password out of the environment:

```ini
[Service]
EnvironmentFile=/etc/mvd/mail.env           # MVD_MAIL_SMTP_HOST=..., MVD_MAIL_SENDER=...
LoadCredential=smtp-password:/etc/mvd/smtp-password
```

## Stored

The password only as an Argon2id hash; the authenticator secret encrypted with a key derived
from the server's wrapping key; mail codes only as a keyed hash (`credentials` schema,
migrations 1 and 2).
