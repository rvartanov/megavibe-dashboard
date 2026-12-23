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
| `system.errors` | `machine:<name>` | `system.errors.new` (a new kind of error in the logs, or a clear jump) | `system.errors.settled` (marked as known, or gone) |
| `system.order_lost` | `machine:<name>` | `system.order.lost` (an order that never came back) | nothing; a person looks and closes it |
| `system.orders_differ` | `machine:<name>` | `system.orders.differ` (the machine's journal and the log of its orders differ) | nothing; a person looks and closes it |
| `system.orders_not_compared` | `machine:<name>` | `system.orders.not_compared` (no comparison for two days after an order ran) | `system.orders.compared` |
| `system.inventory` | `machine:<name>` | `system.inventory.new` (a service, timer, container or open port that was not there before) | `system.inventory.settled` (marked as expected, or gone) |
| `system.certificate` | `host:<name>@<machine>` | `system.certificate.expiring` (the last 14 days, or the last sixth of its lifetime when that is shorter) | `system.certificate.renewed` |
| `core.token` | `agent:<name>` | `core.token.ending` (the agent's last token runs out within 7 days) | `core.token.renewed` |
| `docs.date` | `register:<name>.<key>.<field>` | `docs.date.due` (a due date in a register is 30, 7 or 1 days away, or the days in its `warn_days`) | `docs.dates.checked` without it (the date moved, the entry retired) |
| `security.vault_reads` | `agent:<name>` or `person:<name>` | `security.vault.reads_unusual` (a credential reaches the read limit, reads far more secrets than before, or makes many vault tokens) | by hand |
| `concierge.overflow` | `estate:all` | a new case while 200 are open | by hand |

A signal keeps the catalogue key of its text, our own text in both languages where the
publishing domain gives one (a monitoring summary), and short plain values from the event.
Signals and notes are data: they grant nothing. A `monitoring.incident` case gives the number of
its problem as `incident`, and the page links to it. The start page shows the open cases first; the
Concierge page lists them with a form to close one with a note.

The handlers run in the process that publishes the event, also `mvd monitoring run` from a
timer, so a case opens when the incident does. Silent machines, certificates, agent tokens and
register dates come from `mvd system watch --data DIR`, which looks at every enrolled machine's
last report, at when each active agent's tokens end and at the due dates in the registers; run
it from a timer (every five minutes is enough). The same state told again adds no entry to a
case. A `docs.date` case closed by hand stays closed until the next warning for that date.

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
| `concierge.case.note` | write | Add a note to an open case |
| `concierge.case.close` | write | Close an open case with a note (the note's length is audited, not its text) |

API: `GET /api/concierge/cases[?closed=true]`, `GET /api/concierge/cases/{id}` (with its
entries), `POST /api/concierge/cases/{id}/notes` and `POST /api/concierge/cases/{id}/close`
with `{"note": "..."}` (409 when it is closed already).

MCP tools: `concierge_cases`, `concierge_case`, `concierge_case_note` and
`concierge_case_close`, each behind the action above.

## Setting up the Concierge role

The `concierge` role holds what it may read freely, and the estate's change actions in mode
`approve` (ADR 0009 decision 3): the Concierge can propose every fix, and each one runs only
after the maintainer confirms the exact action with a passkey. Agents › Connect an AI service
offers "Make the Concierge role" while there is none (for whoever may also
give rights, `core.grant.manage`), and gives it exactly this:

| Grant | Mode |
|---|---|
| role template `concierge-keeper` (threads and cases) | free |
| role templates `monitoring-watcher` and `system-viewer` (read the estate) | free |
| role templates `monitoring-operator` and `system-operator` (change the estate, DNS changes included) | approve |

A lower mode for one kind of action (for example `report` for resuming a machine) is the
maintainer's choice later, through the same grants. Secrets stay out: the role gets no
security grants.

## Other roles that follow the cases

A new case, news on one and a cleared case (an incident that recovered, a machine that is
back) wake whoever fills the `concierge` role. Another role can follow the cases too, for
example the role an operations agent fills: grant it `concierge.case.watch` by name (a
wildcard such as `concierge.*` does not count) and its holders are woken the same way, through
their own wake setting. To read and answer the cases it also needs `concierge.case.read` and
`concierge.case.note`; over MCP that is `concierge_cases`, `concierge_case` and
`concierge_case_note`.

```bash
mvd operator role --data DIR --admin NAME --name one \
  --grant concierge.case.watch --grant concierge.case.read --grant concierge.case.note
```

## Instructions: the Concierge acts for you

When a person writes to the Concierge in MVD itself, signed in with a passkey, in their own
thread, MVD marks that message as their instruction (ADR 0003 decision 18, ADR 0004
decision 6). The mark shows as a key icon next to the message. A message sent with a token, a
sign-in link, over MCP or by anyone else is never marked: it is data, and what it asks goes
the normal way (the Concierge's own rights, or a proposal).

The entity that fills the `concierge` role sees `instruction_ref` on a marked message when
it reads the thread (`concierge_read`). To carry the instruction out it sends that reference
as `mvd_instruction` on the tool that does the change. The call then runs with the writer's
current rights, never more, and is audited as
`role:concierge via … instruction=concierge:<thread>#<seq> on behalf of person:<name>`.

- An instruction counts while it is the writer's newest message in an open thread, and at
  most 24 hours. A newer message replaces it; closing the thread ends it.
- A risky change, or one only a person may decide (grants, assignments), waits for an
  approval even when you could do it freely yourself. You approve it yourself in the
  approvals screen, after a strong sign-in (a passkey, or a password with its second step)
  from the last 15 minutes; the approval binds the exact call and the instruction.
- On your behalf the Concierge never acts as you yourself: it cannot change grants,
  decide approvals or file proposals, and it only uses tools that change something.
