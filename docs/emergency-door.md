# The emergency door of a service

[Nederlands](emergency-door.nl.md)

MVD is a way in to the services connected to it ([one sign-in](sso.md)). A service with a sign-in
of its own keeps that ([connect-app.md](connect-app.md)): when MVD is down you use it, and need
nothing of this page. A service for which MVD is the only way in keeps one emergency door for the
maintainer ([ADR 0005](adr/0005-single-sign-on.md) decision 9): **closed by default, opened only
on the machine itself, and visible in a log**. This page says how to make, use and close it.

## First try MVD itself

The door is for when MVD cannot be repaired quickly. Look at these first:

| What you see | What to do |
| --- | --- |
| You cannot sign in, but MVD works | On the machine: `mvd link --data DIR --origin https://mvd.example.test NAME` prints a link that works once, for 15 minutes ([ways back in](sign-in.md)). A service that accepts only a passkey refuses this sign-in; add a passkey first |
| You cannot sign in at home without internet | On the machine: `mvd password --data DIR NAME` sets a new password ([ways back in](sign-in.md)) |
| MVD does not answer | `systemctl status mvd` and `journalctl -u mvd -n 50`, then restart it |
| MVD broke after an update | Go back to the previous version **with the copy of the database made before the update** |
| Only one service refuses you | On the Services page: is it on, and do you hold `core.service.use` for it? |

What still works while MVD is down:

- **A service with its own OpenID Connect sign-in** keeps the sessions it has, at most until they
  end. New sign-ins fail.
- **A service behind forward sign-in** stops for everyone at the next request, because the proxy
  asks MVD every time.

## Which door fits

### A service behind forward sign-in: a tunnel

The service listens on a loopback address and the proxy does the asking. Whoever may sign in to
the machine over SSH reaches it past the proxy, so nothing has to be prepared or changed:

```bash
ssh -N -L 8080:127.0.0.1:8080 server-a
```

Then open `http://localhost:8080` on your own computer. Stopping the command closes the door.

- The service gets no `X-MVD-*` headers, so it does not know who you are. A service that shows
  nothing without a name needs its own switch, as below. Do not add a site to the proxy that fills
  in the headers: anyone who reaches that site is then that person.
- The machine's SSH log shows that someone signed in, not what they did in the service.
- **Never** take `forward_auth` out of the proxy's site to get in. That opens the service to
  everyone who can reach the address.

### A service with its own OpenID Connect sign-in: a local switch

The service keeps one local sign-in for the maintainer. It has to meet all of these:

1. Off by default; the sign-in page does not offer it while it is off.
2. Turned on only on the machine: a command, or a setting in a file that only the service's user
   and root can write. Never through the web or the API.
3. A password of its own, long and random, kept in a place that you can reach **without MVD**.
   The vault of MVD is not such a place.
4. It ends by itself after an hour, or at the next restart. If the service cannot do that, set a
   timer when you open it.
5. Opening, every sign-in, every failed attempt and closing are in the service's own log.

A service that cannot do this does not get its old login switched off until there is another
door, for example the tunnel to an address on which it asks for no sign-in.

## Open, use, close

1. **Write down** the time and why.
2. **Open** the door on the machine.
3. **Do only what is needed.** Repairing MVD goes first.
4. **Close** it, and check from another computer that it is closed.
5. **Change the password** of the door, if it has one.
6. **When MVD works again**, sign in to the service the normal way, read the service's log for
   the time the door was open, and note it in the decision log.

## The card for each service

Fill this in for every service before its old login goes off, and keep it with the private notes
of the estate, also on paper or on a device that works without MVD. Do not put it in this
repository, and never write the password on it.

```text
Service:            svc
Runs on:            server-a, user svc
Kind of door:       tunnel | local switch
Open:               the exact command
Address then:       http://localhost:8080
Password kept in:   the name of the place, not the password
Closes by itself:   after 1 hour | at restart | no, set a timer
Close:              the exact command
Check it is closed: the exact command, and what it should answer
Log:                where opening and signing in show
Last tried:         dd-mm-yyyy, by whom
```

## Try it before you need it

Before the old login of a service goes off, and once a year after that:

1. Pick a quiet moment and tell the people who use the service.
2. Stop MVD: `systemctl stop mvd`. Every service behind forward sign-in now refuses everyone.
3. Follow the card, word for word. Whatever is missing or wrong goes on the card at once.
4. Close the door and check that it is closed.
5. Start MVD, sign in to the service the normal way, and fill in "Last tried".

A door that was never tried does not count as a door.
