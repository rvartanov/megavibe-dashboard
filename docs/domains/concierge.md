# Concierge

The Concierge is the estate's main AI role ([ADR 0004](../adr/0004-concierge.md)): conversations
with it live in MVD, and it watches the estate ([ADR 0009](../adr/0009-concierge-watches.md)).
Everything here works without AI: a person filling the `concierge` role, or the maintainer,
uses the same page.

## Cases

Other domains publish events; the Concierge domain turns those that may need attention into a
**case** per kind and subject. One open case per kind and subject: a new signal is added to it.
A case closes by itself when its signal clears, or by hand with a note.

| Kind | Subject | Opens on | Closes on |
|---|---|---|---|
| `monitoring.incident` | `check:<id>` | `monitoring.incident.opened` | `monitoring.incident.closed` |
| `system.apply` | `machine:<name>` | `system.routes.apply_failed` (the machine is paused) | `system.routes.applied`, `system.routes.resumed` |
| `system.silent` | `machine:<name>` | `system.machine.silent` (no report for 15 minutes) | `system.machine.back` |
| `system.certificate` | `host:<name>@<machine>` | `system.certificate.expiring` (expires within 14 days) | `system.certificate.renewed` |
| `concierge.overflow` | `estate:all` | a new case while 200 are open | by hand |

A signal keeps the catalogue key of its text, our own text in both languages where the
publishing domain gives one (a monitoring summary), and short plain values from the event.
Signals and notes are data: they grant nothing. The start page shows the open cases first; the
Concierge page lists them with a form to close one with a note.

The handlers run in the process that publishes the event, also `mvd monitoring run` from a
timer, so a case opens when the incident does. Silent machines and certificates come from
`mvd system watch --data DIR`, which looks at every enrolled machine's last report; run it from
a timer (every five minutes is enough). The same state told again adds no entry to a case.

```ini
# /etc/systemd/system/mvd-watch.timer (with an mvd-watch.service that runs the command as
# the MVD user)
[Timer]
OnCalendar=*:0/5
Persistent=true
```

| Action | Risk | What |
|---|---|---|
| `concierge.case.read` | read | List and read cases |
| `concierge.case.close` | write | Close an open case with a note (the note's length is audited, not its text) |

API: `GET /api/concierge/cases[?closed=true]`, `GET /api/concierge/cases/{id}` (with its
entries), `POST /api/concierge/cases/{id}/close` with `{"note": "..."}` (409 when it is closed
already).
