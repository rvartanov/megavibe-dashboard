# ADR 0010: Sign-in with a password and a second step, and recovery by mail

- Status: accepted, 20-12-2026 (the maintainer asked for it: a passkey does not work on every
  device, and without a passkey or a token there was no way in)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (one sign-in), the MegaVibe security baseline
  section 3 and interface rule 47 of the design system (the second step)
- Changes: "passkey sign-in only for people" in `docs/migration/production.md`
- Nederlands: [0010-password-and-mail-recovery.nl.md](0010-password-and-mail-recovery.nl.md)

## Context

People sign in to MVD with a passkey; a pasted token and a one-time link made on the server
(`mvd link`) are the other ways in. A passkey lives in a device or a password manager. On a
freshly installed machine, or a browser without a passkey store, the person cannot sign in
until the operator makes a link on the server. The baseline asks for passkeys and, with a
password, a second factor; rule 47 describes how the second step works.

## Decisions

1. **A person may set a password.** The name to sign in with is the person's MVD name. The
   password is stored only as an Argon2id hash. 10 to 200 characters; no other composition
   rules and no expiry.
2. **A password never works alone.** After a correct password the sign-in asks for a second
   step: a code from an authenticator app (TOTP, RFC 6238, 6 digits, 30 seconds) by default,
   with "send a code by mail instead"; a mail code (6 digits, 10 minutes, 5 tries) when no
   authenticator is set up. A password can only be set while the person has a second step
   (a confirmed authenticator or a confirmed mail address), and the last second step cannot be
   removed while a password is set. A wrong password and an unknown name give the same answer.
3. **Recovery by mail.** "No access?" on the sign-in page takes a name. When that person has a
   confirmed mail address, MVD sends a one-time sign-in link to it: the same link as
   `mvd link` (works once, 15 minutes). The page always gives the same answer, whether or not
   the name exists or has an address. After the link the person adds a passkey, a password or
   an authenticator.
4. **Mail address per person.** A person adds a mail address on the account page and confirms
   it with a code sent to it. Only a confirmed address is used. Without mail settings on the
   server, mail codes and recovery are unavailable and the page says why.
5. **What a sign-in counts for.** A password with a second step counts as a strong sign-in,
   like a passkey: it may show vault values, give instructions to the Concierge and sign in to
   other services through single sign-on (where a passkey session was required until now). A
   one-time link (from `mvd link` or from recovery) and a pasted token do not count as strong.
6. **Managing sign-in methods.** Only the person, in a fresh browser session (signed in within
   15 minutes), sets or removes the password, the authenticator and the mail address. An
   authenticator setup in progress is kept on the server until its first code is confirmed (it
   survives a reload) and expires after 15 minutes. This also holds for replacing an
   authenticator: the current one keeps working until the first code of the new one is
   confirmed. A passkey is the exception to resuming: it is made in one step in the browser's
   own dialog, which cannot be picked up again after a reload, so nothing is kept to resume;
   its challenge expires after 5 minutes and the person adds it again. Every change sends a security mail to the
   confirmed address (when there is one) and ends the person's other password sessions.
7. **Limits.** Failed passwords and codes count against the client (as every failed sign-in
   today) and against the person: after 5 failures in 15 minutes that person's password sign-in
   waits 15 minutes. At most 3 mail codes or recovery mails per person per hour. A TOTP code
   works once. Everything is audited without secrets or codes.

8. **Remembered devices** (added 22-12-2026). A person may stay signed in on a device of their
   own: 30 days without use, 90 days at most, only after a strong sign-in and not on a public
   entrance. Such a session stops being strong when an ordinary one would have ended, so
   everything that asks for a strong sign-in asks for it again. The person sees and ends their
   devices under Account ([sign-in.md](../sign-in.md#staying-signed-in-on-a-device)).

## Consequences

- The operator sets the mail settings for the server once (host, port, `starttls` or `tls`,
  user, sender address, password as a systemd credential). The same mail account as the
  monitoring notices can serve.
- MVD stays reachable on the private network only; these methods do not make it public.
- A lost authenticator with no mail address still needs the server: `mvd link`, or `mvd password
  --new-authenticator`, which also works without internet.

## Build order

1. Core: password, authenticator, the second step, strong sessions, the sign-in page and the
   account page.
2. Core: mail settings, mail address with confirmation, mail code, recovery, security mails.
