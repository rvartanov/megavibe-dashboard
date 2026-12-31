# Signing in

People sign in to MVD in one of these ways (ADR 0001, ADR 0010):

- **Passkey.** The usual way: fingerprint, face or screen lock. Add one per device under
  Account (`#/account`, in the account menu); each passkey is added and removed on its own (at most 10). On a
  computer without a fingerprint, face or screen lock, keep the passkey in a password
  manager's browser extension, use a security key (USB or NFC), or scan the browser's QR
  code with a phone.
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
- **A pasted token.** For the first sign-in or a quick test; it is not a strong sign-in. It can
  set up the first passkey or password, and does not manage sign-in methods after that.
- **A one-time link.** `mvd link --data DIR --origin https://<address> <name>` on the server
  prints a link that works once within 15 minutes. It is the way back in when nothing else
  works; afterwards add a passkey or set up a password.
- **A new password on the server.** `mvd password --data DIR <name>` asks for a new password twice
  and sets it. Without an authenticator app, or with `--new-authenticator` when it is lost, it sets up
  a new one too. Other password sign-ins end. Passkeys, sign-ins made with a passkey, token or link, and
  the mail address for recovery stay: after a lost device or a break-in, check those under Account.
  It needs no mail, link or internet, so it is the way back in for the addresses at home too. Run it as
  MVD's own user, in a terminal. Where `sudo` records what is typed or shown (`log_input`,
  `log_output`), the password or the authenticator key ends up in that recording: start it there from a
  shell that is not recorded. It stops, with nothing changed, where the terminal cannot hide what
  is typed.
- **A first link from a maintainer.** `POST /api/core/principals/{id}/link` makes the same
  kind of one-time link, as Who › Add person and the page of a person do, for another
  person who cannot sign in yet (no passkey, password,
  authenticator or confirmed mail address of their own), and returns its path once, to put
  behind MVD's address. It needs `core.principal.link` (risky, never proposed; `mvd init
  --top-up` gives it to the first administrator) in a fresh browser session of a strong
  sign-in, never a bearer token. The other person must be active and hold no right the maker
  lacks. Earlier links and open sessions of that person end. It is audited (never with the
  link) and the person gets a security notice. For a person who already has an account it is
  refused (409): whoever opens a link can act as that person, so they get back in with a
  link by mail or with `mvd link` on the server.

A passkey, and a password with its second step, count as a **strong** sign-in: only those show
vault values, mark Concierge messages as instructions, decide approvals and proposals, and
give standing orders. A link (by mail or from `mvd link`) and a token do not.

Making access that lasts asks a strong sign-in of at most 15 minutes old too: issuing a token,
giving a right or changing its mode, giving a role a right or a person or agent a role,
turning a role or an account back on, connecting an AI service, registering a service or
renewing its secret, setting how an agent is woken, and adding a machine or handing out its
code. Anything else gets 403 `strong_sign_in`, also a person's own bearer token: sign
in again in the browser, or use `mvd operator` on the server for services, roles and
connecting an agent. Taking access away (revoke, end, block, disable)
does not ask this. Agents and standing orders are held by their grants, as before.

## At home without internet

A server at home can also answer on its address on the home network, for when names, the
internet or the private network do not work:

```
mvd serve --origin https://mvd.example.test \
  --local-origin https://192.0.2.10 --local-origin https://server-a.local
```

A local address is https with a private IP address or a `.local` name, next to at least one
`--origin`. You sign in there with name, password and the code of your authenticator app; set
those up beforehand under Account, or on the server with `mvd password`. A code by mail needs the internet. A passkey belongs to the
name it was made on, so it works on the usual address only. A local address cannot get
a passkey of its own: browsers allow none on an IP address, and on a `.local` name only with a certificate
that you first install on every device. Pasted tokens, one-time links and
"Remember this device" are closed there, and a remembered session does not count. The audit
marks these sign-ins with `entrance=local` ([ADR 0013](adr/0013-entrances-hub-and-wiki.md)).

The usual address keeps all its sign-in ways, also when the home network reaches it: serve it
there only if that is what you want. Every other `Host` follows the local rules as soon as there
is a local address. An agent's token works on `/api` and `/mcp` as on any private address.

The proxy in front passes the address on in `Host` and needs a certificate for it, for example
one of its own that you trust once on your device. **Other programs on the same address:** a
browser sends cookies to every https port of a name. A program that
receives your session cookie can use it on every address of MVD. Let the proxy take MVD's
cookies (their names start with `__Host-mvd`) out of requests to the other ports, or give those
programs a name of their own.

## Single sign-on

Every way of signing in to MVD also signs in to the other services you may use. MVD tells the
service how you signed in ([sso.md](sso.md#how-the-person-signed-in)): `mvd:passkey`,
`mvd:strong` (password with a second step) or `mvd:secret` (a link or a token). MVD itself asks
for a strong sign-in only when the service sends `max_age`; otherwise the service decides what
it accepts, so one that insists on a passkey refuses the others.

## Staying signed in on a device

An open page that brings itself up to date does not count as use. Without a choice a sign-in ends after 30 minutes without use, and after 12 hours at the
latest. **Remember this device** on the sign-in page, or under Account, keeps you signed in
on that browser: until 30 days without use, and 90 days at most. It works for a passkey and
for a password with a second step; never for a token or a link, and not on a public entrance: its session does not count there
either. A private window forgets every sign-in when it closes.

A remembered device only keeps you *signed in*. From the moment an ordinary sign-in would have
ended (30 minutes without use, or 12 hours) it no longer counts as a strong one: vault values,
approvals, proposals, requests, sign-in methods and every action marked risky (rights, keys,
settings, sessions and actions on machines, public routes) and adding a device for push
messages ask for the passkey again, and a
message to the Concierge is a question, not an instruction. The page asks this in place
("Confirm that it is you") and then carries on; you stay signed in.
Only a passkey of the same person counts there: the page sends whom it is open for (`confirms`),
and MVD answers 409 to a passkey of another account, without a new session or cookie.

The tabs of a browser share one session. So every request of a page says whom the page was loaded
for, in the header `MVD-Person` (a principal id). When somebody else signed in in the meantime,
MVD answers 409 `other_session`, does nothing, and the page loads again as that person's. The
header only refuses: it never signs anybody in, a request without it works as before, and with a
bearer token it is not looked at. Leaving it out gains nothing: it guards against a mix-up, not
against somebody who writes their own requests. Signing out follows the same rule. Text that was
typed but not sent waits in the tab for the same person only. Going on to a service is the one step
without the header: the browser follows an address there, and the service gets whoever is signed in
to MVD at that moment, as with every sign-in through MVD.

**Your devices** under Account lists where you are signed in (browser and system, last use,
remembered or not) and signs one out, or all others. That works at once, also from a device
that is only remembered, and is in the audit log as `core.session.end`. Removing a passkey
ends the sign-ins made with it; changing or removing the password, the authenticator or the
mail address ends the other password sign-ins. The API is `GET /api/core/account/devices`, `DELETE
/api/core/account/devices/{id}` and `DELETE /api/core/account/devices` (all others), only from
the person's own browser, never with a token.

A service that renews its sign-in through MVD stays signed in as long. A new sign-in at a
service (and a forward service, every hour) asks for the passkey once the device no longer
counts as strong, because the service is told how you signed in. Confirming in the same
browser keeps the sign-ins at other services.

## The last way to sign in

Passkeys and the password (with its second step) are the sign-in methods; a link by mail or
from `mvd link` is a way back in, not a method. The last method stays: the only passkey
cannot be removed while no password is set, and the password cannot be removed while there
is no passkey (409, and the account page greys the button with the reason). Add the other
method first. Only a method that works counts: not a passkey made for an address this server
no longer answers for or whose token was revoked, and not a password whose only second step is
mail while the server sends none. A passkey that no longer works may always be removed. The
token behind your own passkey cannot be revoked by itself (409): remove the passkey.

## Setting up survives a reload

An authenticator setup and a mail address waiting for its code are kept on the server, so a
reload or a switch to another app resumes them ("Continue setting up"); they expire after 15
minutes (authenticator) or 10 minutes (mail code). A passkey is made in one step in the
browser's own dialog, so there is nothing to resume: its challenge expires after 5 minutes and
the person simply adds it again (ADR 0010 decision 6).

## Replacing the authenticator

"Replace the authenticator app" on the account page sets up a new one, also when the
authenticator is the password's only second step. The current one keeps working until the
first code of the new one is confirmed; from then on only the new one works and the person's
other password sessions end. A replacement that is not finished within 15 minutes lapses and
changes nothing.

## Notices

Every sign-in method added, replaced or removed (passkey, password, authenticator, mail address) is
written to the audit log (never with a secret, code, address or passkey name) and sends a
security notice: a mail to the confirmed address (and to the old address when it changes),
and a push message to the person's devices when they turned push on (see `docs/push.md`;
quiet hours apply, the mail goes at once). A refused change sends nothing; refusing to remove
the last way to sign in, or the password's last second step, is in the audit log as `denied`.

## Who signs in how

`GET /api/core/principals/{id}` (with `core.principal.read`) tells for a person how many
passkeys work and whether there is a password, an authenticator and a confirmed mail address;
never an address, a passkey name or a secret. `last_seen_at` is the last authenticated call or
visit, written at most once a minute; empty means not since MVD began recording it.
`GET /api/core/principals/{id}/tokens` gives `last_used_at` for every key in the same way, whoever
it is of and also when it has no end: a call with it, or a browser session it started. Without one,
`uses_since` says from when a use would have been seen: what came before MVD kept it is not known,
so watch for a while before you call a key unused. A call that is refused for want of a right counts
here too; for stopping after days without use ([ADR 0028](adr/0028-who-roles-connections.md) decision 27) only what
was done with a right counts.

## Limits

- After 5 failed passwords or codes within 15 minutes, password sign-in waits 15 minutes for
  that person. Failures also count against the client, like every failed sign-in.
- After a correct password the browser has 5 minutes and 5 tries for the code.
- An authenticator code works once. A mail code works once, for 10 minutes and 5 tries.
- At most 3 mails an hour per person (codes and links together).
- Adding or removing a passkey needs a full browser sign-in from the last 15 minutes.
- Once a person has a passkey or password, managing any sign-in method (also the mail
  address) needs a sign-in with one of those or with a one-time link. Without them, use the
  link by mail or `mvd link`.
- Changing or removing the password, the authenticator or the mail address needs a sign-in
  from the last 15 minutes, is audited (never with a secret or code), ends the person's other
  password sessions and sends a security notice to the mail address (and to the old address
  when it changes).

## Mail

MVD sends its own mail (codes, links, notices) only when these settings have a value; without
them, mail is off and the account page says so. Set them on **Settings > Mail** (see
[settings.md](settings.md)), or in the environment of the MVD service, which wins and locks
them on the page. The password set on the page is kept in the vault, write only.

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
