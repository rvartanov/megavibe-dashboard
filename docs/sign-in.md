# Signing in

People sign in to MVD in one of these ways (ADR 0001, ADR 0010):

- **Passkey.** The usual way: fingerprint, face or screen lock. Add one per device under
  Account (`#/passkeys`).
- **Name, password and an authenticator code.** For a device where a passkey does not work.
  Under Account, first set up an authenticator app (scan or type the key, confirm the first
  code), then set a password of 10 to 200 characters. Signing in asks for the name and password,
  then for the 6-digit code. A password never works alone, and the authenticator cannot be
  removed while a password is set.
- **A pasted token.** For a quick test; it is not a strong sign-in.
- **A one-time link.** `mvd link --data DIR --origin https://<address> <name>` on the server
  prints a link that works once within 15 minutes. It is the way back in when nothing else
  works; afterwards add a passkey or set up the password and authenticator.

A passkey, and a password with its code, count as a **strong** sign-in: only those show vault
values, mark Concierge messages as instructions and sign in to other services through MVD.

## Limits

- After 5 failed passwords or codes within 15 minutes, password sign-in waits 15 minutes for
  that person. Failures also count against the client, like every failed sign-in.
- After a correct password the browser has 5 minutes and 5 tries for the code.
- An authenticator code works once.
- Changing or removing the password or the authenticator needs a sign-in from the last
  15 minutes, is audited (never with a secret or code) and ends the person's other password
  sessions.

## Stored

The password only as an Argon2id hash; the authenticator secret encrypted with a key derived
from the server's wrapping key (`credentials` schema, migration 1).
