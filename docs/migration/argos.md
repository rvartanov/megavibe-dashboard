# Migration plan: Argos into the monitoring domain

[Nederlands](argos.nl.md)

Status: proposed. This is the plan that the
[ADR 0001 migration gate](../adr/0001-mvd-monorepo.md#migration-gate-per-service) asks for
before Argos may be switched off. The mapping and the differences are in
[Monitoring](../domains/monitoring.md#how-argos-maps-to-mvd). It is a procedure; it says nothing
about which steps a given machine has had. Examples use made-up names and paths only.

The cutover happens on the [production install](production.md): monitoring must not measure from
a home line. Until then Argos keeps measuring and mailing.

## What moves

- The **registry**: the same TOML format without the `[notify]` table.
- The **database**, once, with `mvd monitoring import`: observations, day counts (the uptime
  bars continue), the state per check (streaks and last notice time, so nothing is announced
  twice) and incidents with their ids. Checks that are not in the registry are listed and left
  out.
- The **mail**, the **timer** and the scripts that report with `argos record`.

`DIR` is MVD's data directory, `REGISTRY` the registry for MVD.

**The import runs once, into empty monitoring tables.** Any run, report or "Check now" on
`DIR` fills them and the import then refuses. No command empties them again. So nothing measures
on `DIR` before the import: the parallel run uses a scratch directory, and `mvd serve` gets its
registry only after the import.

## The migration gate, point by point

1. **Credentials and authority.** Argos has no users and no tokens for sources; its page is read
   only on a private network. Whoever reads it gets the role `monitoring-watcher`, or
   `monitoring-operator` to run checks and close incidents. The page's proxy token, if set, is
   not carried over. A script that runs `argos record` becomes an agent with one grant,
   `monitoring.observation.record` with scope `check:<id>`, and a token restricted to the same;
   or it runs `mvd monitoring record` on the machine. Nobody gains anything in other domains.
2. **Passkeys.** Does not apply: Argos has none.
3. **Passwords and sessions.** Does not apply: Argos has none. Where a proxy asks MVD to sign
   people in for the Argos page, that is MVD's own session already.
4. **OAuth.** Does not apply: Argos has none.
5. **Legacy interfaces.** The Argos page (`argos serve`) and its snapshot JSON
   (`argos.snapshot/1`) are **not** served by MVD. People move to the Monitoring page. A script
   that reads the snapshot moves to `GET /api/monitoring/status` with a token of its own and the
   role `monitoring-watcher`; the fields differ, so it is changed and tested before the cutover.
6. **Deliveries.** The only delivery is mail. **One side mails at any moment**: Argos until its
   timer stops, MVD from its first run on `DIR`. The mail password moves to MVD's mail settings,
   never into the registry. Notices that wait in Argos for the end of the quiet hours are not
   lost: the open incident and its last notice time come along, so MVD announces it.
7. **Data and rollback.** A consistent copy during a short write freeze, a reconciliation, and a
   rollback window of 14 days. What MVD measured after the cutover is **not** replayed into
   Argos; it is exported as a record. See "Rollback".

## Before the cutover

1. **Registry.** Copy the Argos registry, remove `[notify]`, and run
   `mvd monitoring validate --registry REGISTRY`. Argos keeps its own file. From now until the
   end of the rollback window every change goes into both.
2. **Mail.** Set up mail in MVD ([Notices](../domains/monitoring.md#notices)), choose who gets
   notices, and send the test mail. Do this before the cutover: without mail settings MVD drops
   its notices, it does not keep them.
3. **General settings.** The time zone and quiet hours are those Argos uses (23:00 to 08:00,
   Europe/Amsterdam, unless changed on purpose).
4. **Who watches the watcher.** A check from another machine, not run by MVD, asks MVD's
   `/health`. That shows that MVD answers, not that checks run: it does not look at the timer.
   So the same check also reads `runner_stopped` from `GET /api/monitoring/status`, with a
   `monitoring-watcher` token, and alerts when it is `true`.
5. **Sources and readers.** Make the agents and tokens of point 1, and prepare the changed
   scripts, but do not let them write to `DIR` yet.
6. **Rehearse** the cutover and the rollback once on the test machine with synthetic data.

## The parallel run: scratch directory, no mail

Argos keeps running and mailing, unchanged, during all of this. MVD measures next to it for a few
days and mails nobody.

There is no mute switch, so the run has **no mail settings at all**. Use a new, empty data
directory, never a copy of `DIR`: a copy brings the mail settings and the people along and would
mail every problem a second time.

1. Take a copy of the Argos database with SQLite's backup API (Argos may keep running), not a
   file copy.
2. `mvd init --data SCRATCH --admin NAME`, then
   `mvd monitoring import --data SCRATCH --registry REGISTRY --argos-db COPY` (a dry run that
   prints counts), then the same with `--apply`.
3. Run `mvd monitoring run --data SCRATCH --registry REGISTRY` every minute from a timer of its
   own, on the machine where MVD will measure. Its unit sets no `MVD_MAIL_*` and no
   `MVD_MONITORING_*` mail variable and loads no mail password. Its notices are then dropped.
   Before you start it, run it once by hand with the same unit and check that no mail comes.
4. **Push checks** report to one place only. Either let the source also report to the scratch
   directory (`mvd monitoring record --data SCRATCH ...`), or leave push checks out of the
   comparison: without a report they turn `unknown` and open an incident there.
5. **Compare** every day: `argos status` with `mvd monitoring status --data SCRATCH`, and the
   `events` and `notify` fields in the output of both runs, which show what each would have
   announced. Both measure at their own moment, so one round of difference is normal. Explain every
   other difference before going on.
6. Stop the scratch timer and remove `SCRATCH` and the copy. Nothing from it is carried over.

## Cutover

Outside the quiet hours, preferably with no incident open.

1. **Freeze.** Stop and disable the Argos timer and wait until a run in progress has ended.
   Hold the scripts that report with `argos record`. From here nobody watches, until step 5; do
   not stop in between.
2. **Copy.** Take a fresh copy of the Argos database with SQLite's backup API.
3. **Import.** `mvd monitoring import --data DIR --registry REGISTRY --argos-db COPY`: read the
   counts and the list of checks left out (it should hold only checks removed on purpose). Then
   the same with `--apply`.
4. **Reconcile** before anything measures: `argos --registry FILE --db COPY status` and
   `mvd monitoring status --data DIR --registry REGISTRY`, right after each other, show the same
   state per system and the same open incidents, and the counts are those of the dry run.
5. **Switch.** Start the MVD timer ([Commands](../domains/monitoring.md#commands)). From its
   first run MVD owns the mail. Set the registry for `mvd serve` and restart it. Let the sources
   report to MVD and the readers read from it.
6. **Check** after a few minutes: "Last checked" moves on the Monitoring page, the Settings
   card "Monitoring alerts" shows no problem, and the outside check of "who watches the watcher" is content.
   Break one harmless check on purpose and see that one mail comes, from MVD.
7. Stop the Argos page. Without the timer it only shows old measurements.

If step 3 or 4 fails, nothing is lost: start the Argos timer again. After a failed `--apply`
nothing was written. After a successful one whose result is wrong, `DIR` can take no second
import; see "A second cutover".

**A clean start instead** is allowed when the history is not worth keeping: skip steps 2 to 4.
The uptime bars then start empty and a problem that is still going on is announced again. Say so
in the record of the cutover.

## Rollback

The window is **14 days** from step 5. In it Argos stays installed, with its timer disabled and
its database, registry and mail password untouched.

1. Stop and disable the MVD timer and remove the registry from `mvd serve`, so nobody can run a
   check there. MVD now sends no notices.
2. Save what MVD recorded as a file: `GET /api/monitoring/incidents?state=all&limit=500`, and
   keep MVD's nightly backup of that day.
3. Point the sources and readers back at Argos and start its page.
4. Start the Argos timer. Argos owns the mail again.

**What Argos then does not know:** everything between the cutover and the rollback. An incident
that was open at the cutover and is over closes after two good runs, with one mail; one that is
still open is announced again at once; a new problem opens after two bad runs. The uptime bars
have a gap. This is the stated exception to replaying data (gate point 7): the record from step 2
is kept for reading, not imported.

**A second cutover** needs empty monitoring tables, and `DIR` has data. It needs its own small
plan first: do not go back to an older copy of `DIR`, because everything else MVD keeps there
would go back too.

After 14 days without a rollback, on the maintainer's word: remove the Argos units, program and
mail password, keep a last copy of its database for as long as the history matters, and archive
the repository with a pointer to MVD.
