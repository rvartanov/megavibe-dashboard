# Monitoring

The monitoring domain is the watchdog of the estate. It watches systems (network > machine >
service) with checks of named monitor types. When a check stays wrong it opens an incident,
sends one calm notice and tells the other domains through core events. Checks and notices work
without AI. It replaces Argos (see [How Argos maps to MVD](#how-argos-maps-to-mvd)).

## What it does

- **Monitor types, not custom jobs.** A *pull* type is measured by MVD itself: `http`, `tls`,
  `site` (is a public website set up safely), `domain` (registration, over RDAP), `dns`,
  `tcp` (a port answers), `line` (MVD's own internet line), `github` (a repository) and `usage` (an AI service). A *push* type
  (`push`, `usage_push`) is reported by a service or a script. An *agent* type (`disk`,
  `memory`, `units`, `reboot` and more) is measured by `mvd-agent` on the machine itself, or
  (`snmp`) near it. A new kind of watching is a new monitor type in code, with tests; the registry
  never holds a free-form command.
- **The observation contract (LED, schema version 2).** Statuses are `healthy`, `degraded`,
  `failed` and `unknown`. Every observation has a freshness window; a stale observation counts
  as `unknown`, and `unknown` never counts as healthy. An observation dated more than five
  minutes in the future is refused.
- **Calm incidents.** An incident opens after two bad runs in a row and closes after two good
  runs in a row. An open incident is announced again at most once a day,
  and once an hour at severity 1; the mail then says "Reminder". Between 23:00 and
  08:00 (the quiet hours and time zone of Settings > General, default `Europe/Amsterdam`;
  `MVD_MONITORING_TIMEZONE` still wins when set; an unknown zone is refused
at start by `mvd serve` and the monitoring commands) only severity 1
  goes out; the rest waits in the notice outbox until the morning (an opening, a worsening and
  a recovery alike, also when the incident is closed by then). A push check that stops reporting turns
  `unknown` and opens an incident like any failure, after two silent intervals.
- **Events.** `monitoring.incident.opened` and `monitoring.incident.closed` are published on
  the core event bus after the change is committed, for the communication domain to deliver.
  The data holds the incident, check, system, severity and status, never free text from a
  person (`how` is `recovered` or `manual`).
- **Health.** The domain reports `down` while an incident of severity 1 is open, `warning`
  while any other incident is open, `ok` otherwise. Without a registry it reports `ok` with the
  reason "no registry"; an invalid registry is a `warning`.

## The registry

What is watched lives in the database, or, until it is moved there, in a file.

### Moving the file into the database

`mvd monitoring import-registry --data DIR [--registry FILE]` shows what would move;
`--apply` does it (or `POST /registry/import`). It happens once, whole or not at all:

- Ids, order and settings are kept, so history, streaks and open incidents stay attached. What
  was written is read back and compared with the file before it counts.
- From then on the database decides. The file is never read again, also when `--registry` or
  `MVD_MONITORING_REGISTRY` still names it, and there is no synchronisation. Remove the setting
  when it suits you. Comments in the file are not kept.
- The file must be the list that the last scheduled run (`mvd monitoring run`) used, otherwise
  the import is refused: the timer may read another file than the server, and then checks would
  stop or change unnoticed. After an upgrade, or after changing the file, wait for the next run.
- A check of a type that this version does not know becomes `unknown`; the others go on.

`mvd monitoring export --data DIR` prints the whole registry in the file format. The API
(`GET /registry/export`) and, once the database decides, `mvd system export` (as
`monitoring.toml`) give the same with sign-ins and the part after `?` left out of each `url` and `rdap_base`; a key in a path stays, so keep the export private.

### Changing what is watched

Once the database decides (without a file that is from the first system you add), systems and
checks change one at a time, over the API or the MCP tools. Every change is judged as part of the
whole list, with the rules of the file format and of the type.

- An id, and the type and system of a check, never change: the history hangs on them. MVD makes
  the id of something new.
- **Try first.** `POST /checks/test` measures a check once and stores nothing. It waits at most 30
  seconds, and at most three run at a time (429 above that).
- **Pause.** Until a moment at most a year ahead a check is not measured, not counted in the
  status, and opens, closes and mails nothing. Reports for a push check, and what a machine's
  agent measures, are kept to look back at but do not count in the uptime. It goes on by
  itself. An open incident stays open.
- **Remove.** A check with an open incident cannot be removed, nor a system with checks or other
  systems on it. The measurements and incidents of a removed check stay as long as others do.
- After a change of its settings a check is due at once; until then it shows no reading.
- **Before the import** nothing can be added: as long as the scheduled run has used a file, also one
  that this server does not know of, a change is refused (`import_first`, or `file_elsewhere` when
  this process has no file). Then give this server the same file and import it. Is the file gone for
  good, then point the registry setting at an empty file, let the scheduled run pass once, and import
  that. A timer that never ran yet cannot be noticed: import before adding the first thing.
- A check that is changed, paused or removed while it is being measured: that measurement is dropped.
- What a machine's agent measures can be added once a machine has an enrolled agent. `via` names
  that machine and stays what it is; the check cannot be tried first, the agent measures it at its
  next report, and again when its settings change. The names of units, timers, disks and backup
  markers are only names: the agent reads them with its own few rights.
- **Only on the server.** Some settings are the server operator's (now `rdap_base`), and so is
  a type without fields for the editor (`snmp`: which device, and which sign-in from the vault).
  They are shown, kept when the rest changes, and set with
  `mvd monitoring merge FILE --data DIR` (a dry run unless `--apply`): the systems and checks
  of a small file in the same format are added, or replace those with the same id (how often and
  how urgent stay unless the file says so). It never removes anything. It also says when a new
  check measures the same as one that is there under another id.

A new monitor type lists its settings as `FIELDS` (`mvd/monitoring/monitors/common.py`); the
editor and the server's checks follow from that. For the agent types they are in
`mvd/monitoring/monitors/agent_fields.py`.

**Going back.** An older MVD refuses the newer database. Take a snapshot before the upgrade and
run `mvd monitoring export` before going back; the older version uses that file again.

### The file

One TOML file; its path comes from `--registry` or `MVD_MONITORING_REGISTRY` (for
`mvd serve`: `--monitoring-registry`). The real file stays outside the repository; a made-up
example is in [`examples/monitoring.toml`](../../examples/monitoring.toml). The file is read
afresh on every call, so a change needs no restart. Check it with `mvd monitoring validate`.

```toml
[[system]]
id = "server-a"          # lowercase letters, digits, ".", "_" and "-"
kind = "machine"         # network, machine, service, domain or external
name = "Server A"
parent = "home-net"      # optional; the tree must not loop

[[check]]
id = "web-app.http"
system = "web-app"
type = "http"            # http, tls, site, domain, dns, tcp, line, github, usage, push, usage_push,
                         # disk, memory, units, reboot, snmp or one of the health types
interval_seconds = 60    # at least 30; default 300
severity = 1             # 1 is the most urgent; default 2
url = "https://app.example.test/health"
```

Settings per type (`site` refuses a setting it does not know):

| Type | Settings (default) |
|---|---|
| `http` | `url`, `expect_status` (200), `contains`, `health` (false; true for [our own apps](#the-health-answer-of-our-own-apps)), `slow_ms` (3000, slower is degraded), `timeout_seconds` (10). Redirects are not followed. |
| `tls` | `host`, `port` (443), `warn_days` (30), `fail_days` (7), `timeout_seconds`. An untrusted or mismatched certificate is failed whatever its dates. A certificate that lives shorter than three times `warn_days` (12 hours from an internal CA, 6 or 45 days from some public ones) is normally renewed after the warning would start, so it is judged by its own lifetime: degraded in its last sixth, and failed in the same proportion as `fail_days` to `warn_days` (the last 28 minutes of 12 hours). |
| `site` | `url` (the https address of a page that answers 200), `internal_names` (at most 20), `timeout_seconds` (30). See [Public websites](#public-websites-site). |
| `domain` | `name`, `warn_days`, `fail_days`, `timeout_seconds` (20). Some registries publish no expiry date; then only the status counts. An answer that is not an RDAP domain object (empty, wrong shape, bad date) is `unknown`. |
| `dns` | `host`, `expect` (a list of addresses; the answer must be exactly this set). |
| `tcp` | `host`, `port` (required), `slow_ms` (1000), `timeout_seconds`. Opens and closes a connection, sends nothing: for a NAS, router, printer, file share or SSH. |
| `line` | `addresses` (2 to 5 public IP addresses of different services, `ADDRESS` or `ADDRESS:PORT`; port 443 without one), `timeout_seconds` (5, for each). See [The line of MVD itself](#the-line-of-mvd-itself). |
| `github` | `repository` (`owner/name`), `stale_days` (14), `accepted_alerts`, `timeout_seconds` (30). At most every 300 seconds. See [Repositories](#repositories). |
| `usage` | `provider` (`openrouter`, `elevenlabs` or `deepseek`), `warn_percent` (80), or for `deepseek` `minimum` (5, in its currency), `timeout_seconds` (15). At most every 300 seconds. See [AI services](#ai-services). |
| `usage_push` | `warn_percent` (80). Reported like `push`, with the metrics `used` and `limit`. |
| `push` | none. Reported with `mvd monitoring record` or `monitoring.observation.record`. |
| `disk` | `path` (`/`), `warn_percent` (80), `fail_percent` (90), `mount` (false; true: failed when nothing is mounted there). Counts space and inodes. |
| `memory` | `warn_percent` (90), `fail_percent` (97) of the memory in use. |
| `units` | `require` (systemd units that must run, else failed), `ignore`. Any other unit that failed, or that keeps being started again, is degraded. |
| `reboot` | none. Degraded when an update asked for a restart. Reads `/run/reboot-required`, which Debian and Ubuntu write only with `unattended-upgrades` or `update-notifier-common` installed; without them it is always healthy. It says how many days the restart waits. |
| `snmp` | A router or switch near the machine; see [network devices](#network-devices-over-snmpv3). |

### Checks measured on the machine

The last five types and those under [Health of a machine](#health-of-a-machine) need `via = "server-a"`: the name of a machine with an enrolled `mvd-agent` (see
[system.md](system.md#machines-and-their-agents)); the other types take no `via`. The agent gets
the type and the settings of its own machine's checks with `GET /api/system/agent/desired`,
measures the ones that are due and reports to `POST /api/system/agent/checks`, with the token it
already has. It never gets a command. MVD sets the system, the source (`agent.<type>`), the time
and the freshness itself. When the results stop, the check is `unknown` after two
intervals and a minute, and one interval later it opens an incident, like a silent push check; so the agent's `--interval` must not be longer than the
shortest `interval_seconds` of its checks. A check that hangs on the machine (a dead network mount)
is `unknown` after 20 seconds, and is not started again while it hangs. An agent from before these
checks ignores them, so they stay silent until it is updated. Notices go out with the next
scheduled `mvd monitoring run`. Results that change nothing are not
audited; a changed status, and results that may open or close an incident, are. "Check now" does not
reach these checks.

**While MVD cannot be reached** the agent goes on measuring the checks it last got, one result per
interval, and keeps them in memory: at most 5000 results and a week, and not over a restart of the
agent. When MVD is back it first sends new results and then the ones MVD missed, to
`POST /api/system/agent/checks/late`, each with its age (so a wrong clock on the machine does not
matter). Those are history only: they fill the timeline, but open or close no incident and send no
notice afterwards. MVD's own `unknown` notes about the silence stay next to them. A late result that
is not older than the last one MVD received, or that lies too close to another one, is left out.

`timeout_seconds` is the total time of one check: resolving, connecting and the whole answer
(a server that answers one byte at a time is cut off at the limit; name resolution runs in a
worker with the same limit). A pass of the checks measures for at most 120 seconds; checks it
does not reach are recorded as `unknown` with the reason, and a check that raises is `unknown`
while the rest of the pass goes on.

The types that ask several questions (`site`, `github`, `usage`) come after the quick ones, the one
that waits longest first. After 30 seconds of these no further one starts in that pass. The rest stay
due for the next pass and are not recorded as `unknown`; a last result that gets too old shows as
such. So many of them due at once, for example after the server was off, spread out by
themselves and never keep an urgent check waiting for long.

### The health answer of our own apps

Our own apps answer `GET /health` without a sign-in in one shape, based on
`application/health+json`. An `http` check with `health = true` reads it:

```json
{
  "status": "warn",
  "checks": {
    "database": [{"status": "pass"}],
    "backup": [{"status": "warn", "output": "last one is 3 days old"}]
  }
}
```

| `status` | Meaning | HTTP status | Result |
|---|---|---|---|
| `pass` | everything works | 200 | healthy (or degraded when slow) |
| `warn` | it works, but something needs attention | 200 | degraded |
| `fail` | it does not do its work | 503 | failed |

- `checks` is optional: the parts of the app by name, each a list of results with a `status` and,
  when it is not `pass`, a short `output`. The incident names the parts that are wrong, the worst
  first (three at most, the rest as a number).
- The top `status` decides. A part that is worse than the whole is not counted: the app knows
  which of its parts matter.
- `fail` is failed whatever the status code. Otherwise the code must be `expect_status`. An
  answer with another shape is `unknown`. `contains` still works next to it.
- The other spellings are read too: `ok` and `up` for `pass`, `warning` and `degraded` for `warn`,
  `error` and `down` for `fail`.
- Everybody can read this answer. It names no hosts, addresses, versions, paths, people or error
  texts; choose fixed names and sentences. MVD treats the texts as untrusted: shortened, on one
  line, without control characters.

### Public websites (`site`)

One check per public site, seen from the public side. `tls` still watches the expiry date.

| Checked | Otherwise |
|---|---|
| TLS 1.1 and older are refused | degraded |
| Post-quantum key exchange: the server chooses `X25519MLKEM768` in TLS 1.3 when only that is offered | degraded |
| Plain HTTP only redirects to `https://` (no plain HTTP at all is fine) | degraded |
| `Strict-Transport-Security` of at least a year | degraded |
| `Content-Security-Policy` that blocks `unsafe-eval` | degraded |
| Protection against framing: `frame-ancestors`, or `X-Frame-Options` | degraded |
| `X-Content-Type-Options: nosniff` and a `Referrer-Policy` that is not too weak | degraded |
| IPv4 and IPv6 give the same status and kind of page | degraded |
| The names in `internal_names` do not answer | failed |

A site that does not answer over TLS 1.2 or later with a trusted certificate is failed. A part
that could not be measured (no clear answer, out of time, a page that does not answer 200) is
`unknown`, never healthy. The summary names everything that was found, the worst first.

- **IPv4 and IPv6.** A site with both kinds of address is checked over each separately, the
  certificate included; a finding that holds for one of them says which. Not answering over one
  of them is failed. A machine without IPv6 cannot tell, so there such a site is `unknown`.
- **Post-quantum.** MVD sends a ClientHello of its own and reads the first answer, so the result
  does not depend on the OpenSSL of the machine. The server has to name the group in its
  HelloRetryRequest; the handshake is not finished.
- **Internal names.** Each name is asked, over https and plain HTTP, at every public address of
  the site and at the public addresses the name itself has in DNS. Refusing the connection,
  403, 421 and (on plain HTTP) a redirect to https are no answer. Another error, a redirect or an
  empty page is only accepted when a made-up name next to it gets exactly the same. A page or a
  sign-in is an answer, also when every name gets it, because the default may be the internal
  app; only the public site's own page is accepted (when `url` is its front page).
- **Where it runs.** The site must resolve to public addresses only, otherwise the result is
  `unknown`. A machine that watches a site on itself does not pass its own outer firewall: watch
  from another machine when that matters.

Targets of `http`, `tls`, `dns` and `tcp` are the operator's own and may be internal addresses:
watching the inside of a network is the purpose. The `domain` type reaches out to addresses
that it did not choose itself (the IANA server list and redirects): those must be `https` and
resolve to public addresses only (no loopback, private, link-local, multicast, reserved or
unspecified address, IPv4-mapped forms included), at most three redirects are followed by
hand, and the connection goes to the address that was checked. Only an `rdap_base` that the
operator wrote down is used as written.

### The line of MVD itself

An MVD at home or in an office loses sight of everything outside when its internet line drops.
With one `line` check that is one problem instead of one for every site, certificate and report:

```toml
[[check]]
id = "home-net.line"
system = "home-net"
type = "line"
interval_seconds = 60
addresses = ["1.1.1.1", "9.9.9.9"]
```

- The line works when one of the addresses accepts a connection. Nothing is sent to them.
- It is also looked at as soon as something outside fails, so the first failure already waits.
- While it is down, checks that need it are not tried and what fails is not noted. A problem that
  was open stays open, and nothing new opens. They go on as soon as the line is back.
- `http`, `tls` and `tcp` checks of a private IP address, `localhost` or a `.local` name go on as
  usual, so a device that fails during the outage is told.
- A report that stays away (`push` and what an agent measures) may come from outside. It counts
  again one interval after the line is back, at most an hour.
- Mail and push leave only when the line is back. To hear of it earlier, an
  outside watch has to notice that MVD is silent ([the plan for a server at
  home](../migration/home-server.md), decision 2).
- One check run by hand always shows what it saw. MVD uses the first `line` check that is not
  paused; without one nothing changes.

### Repositories

The `github` type says in one line how a repository at GitHub is doing, with a link; the rest
is on GitHub's own screens. Make the repository a system (kind `external`) with one check:

```toml
[[system]]
id = "repo-app"
kind = "external"
name = "Repository app"

[[check]]
id = "repo-app.github"
system = "repo-app"
type = "github"
interval_seconds = 900
severity = 3
repository = "acme/app"
```

| Status | When |
|---|---|
| failed | the last finished run on the default branch of an active GitHub Actions workflow failed, on a push or started by hand, or a secret alert is open |
| degraded | a dependency alert is open, or a pull request stays behind: untouched for a day with a failing check or a conflict, or untouched for `stale_days` |
| unknown | GitHub or the App gave no answer; the text says what to do |

A run that is going, was cancelled or was skipped does not count; the one before it does. Of a workflow that runs
on a push, a run started by hand counts as well, so a good one ends the problem. A workflow that only ever
ran by hand stays out on purpose, and so do runs on a schedule. The default
branch counts GitHub Actions only; a pull request counts every check run, but not a build that
reports the older commit status. Of the pull requests
untouched for a day, the twenty that waited longest are looked at in one run; the line says how many were not.

The status, the notices and the history say of alerts only that one is open, never which or how
many. **Which** they are is on the page of the problem, for who holds `monitoring.alert.read` on
the check: per dependency the package, the severity, what is wrong, the version that fixes it and
a link to the alert at GitHub; of a leaked secret only its kind and the link. MVD asks GitHub at
that moment, at most once a minute per check, and stores nothing of it; each look is in the log.
No role template gives this right, except the administrator's: grant it on `check:<check-id>`.

An alert that has no fix yet and does no harm here would keep the problem open, and hide the next
one. `accepted_alerts` names such advisories, each with the day it counts again:
`accepted_alerts = ["GHSA-xxxx-xxxx-xxxx 2027-02-01"]`. Until that day (UTC) only other alerts make
the check degraded; the line still says that a known alert is accepted, and the page of a problem
shows until when. An entry without a day is refused. Secret alerts cannot be accepted here. Who
may see the settings of the check sees these names too.

Alerts that are off at GitHub, or that the App may not read, are named
and change nothing else.

It uses the GitHub App of Settings › GitHub ([security.md](security.md#github-tokens-per-role)),
installed on the repository, with read on Actions, Checks, Pull requests, Dependabot alerts
and Secret scanning alerts. MVD asks a token for that one repository with only those rights
and ends it after the look. `mvd monitoring run` therefore needs the same vault settings (or
the same App key file) as `mvd serve`.

### AI services

The `usage` type shows how much of an AI service is used up, so a warning comes before the
work stops. It asks only what a provider officially reports, with a key set in Settings › AI
services; nothing is read from a web page.

| Provider | What it reports | Checked against its documentation |
|---|---|---|
| OpenRouter | the budget that blocks the key first: limit, what is left, when it starts again. Not the credit of the account: that needs a management key. A key without a limit is healthy and says so | 22-12-2026 |
| ElevenLabs | characters used, the limit, when it starts again. Past the limit it is degraded, not failed, when the plan goes on at a price | 22-12-2026 |
| DeepSeek | the balance left; there is no limit, so `minimum` is the threshold | 22-12-2026 |

For Anthropic and OpenAI no official request for the remaining credit was found (22-12-2026),
only reports of the costs, which need a key that manages the whole organization. MVD does not
ask for such a key. Use a `usage_push` check for these, and for subscriptions: an agent or
script that knows the numbers reports them.

```toml
[[check]]
id = "assistant.usage"
system = "assistant"
type = "usage_push"
interval_seconds = 3600
warn_percent = 80
```

The report is the usual observation with `metrics` `used` and `limit`, and if known the fact
`resets_at` (ISO time). MVD holds the threshold: at `warn_percent` the check is degraded, at
the limit failed; a `limit` of 0 means there is none. The reporter can say it is worse, never better. When the reports stop the
check turns unknown, like any push check. A key that is refused, or a provider that gives no
usable answer, is unknown too.

Mail settings are not part of the registry; a `[notify]` table is refused with a hint.

## Network devices over SNMPv3

A router or switch can tell more than "a port answers": whether its internet connection is up,
how much traffic passes and whether a cable gives errors. `mvd-agent` reads that on a machine in
the same network (`agent/mvd_agent/checks/snmp.py`), for a check of type `snmp`:

```toml
[[check]]
id = "router.wan"
system = "home-net"
type = "snmp"
via = "server-a"                       # the machine whose agent measures
host = "router.example.test"
interfaces = ["wan"]
credential = "shared/network/router"   # the vault item; never the secret itself
interval_seconds = 60
severity = 1
```

Two bad results in a row open an incident and send a notice, like any other check. When MVD runs
outside this network, its agent cannot report while the internet connection is down: then the check
turns `unknown` because the results stop, and the notice says that instead of "No connection".

- **SNMPv3 with `authPriv` only**: every message is signed (SHA-1, or SHA-256 or SHA-512 with
  `auth_protocol`) and encrypted (AES-128). There is no v1 or v2c and there are no community
  strings.
- **Read only.** GET and GETBULK of a fixed set: `sysUpTime`, `ifName`, `ifOperStatus`,
  `ifHCInOctets`, `ifHCOutOctets`, `ifInErrors` and `ifOutErrors`. Never SET.
- **Status.** `failed` when the device does not answer or a watched port is not up (a port that
  left the device's list counts as down: a dialled connection does that); `degraded` when a port
  counts more errors a minute than `max_errors_per_minute`; `unknown` when it could not be
  measured. Traffic and errors come from the difference with the previous measurement; the first
  one, and the first after a restart of the device, have none.

| Setting | Default | Meaning |
|---|---|---|
| `host`, `port` | -, 161 | The device, by name or address. |
| `interfaces` | - | 1 to 6 port names as the device gives them (`ifName`), for example `["wan"]`. |
| `credential` | - | The vault item with the sign-in, as `folder/name`. Never the secret itself. |
| `auth_protocol` | `sha` | `sha`, `sha256` or `sha512`; take the strongest the device has. |
| `max_errors_per_minute` | 10 | In and out together, per port. |
| `timeout_seconds` | 10 | For the whole reading, at most 15. |

### Setting up the device safely

1. Make one SNMPv3 user on the device, **read only**, security level `authPriv`, with SHA and
   AES-128. Give it two different long random passwords, used nowhere else.
2. Switch SNMP v1 and v2c **off** and remove the default communities (`public`, `private`). A
   device that cannot do this, or that has no `authPriv`, does not get SNMP: use the `tcp` type.
3. Allow only the address of the machine that measures as SNMP manager, on the device itself and
   in its firewall, and let the device answer on the inside of the network only. Check from
   outside that UDP port 161 of the internet address does not answer.
4. If the device can limit what a user sees (a view), allow only `1.3.6.1.2.1.1.3`,
   `1.3.6.1.2.1.2.2` and `1.3.6.1.2.1.31.1.1`.
5. Put the sign-in in the vault as one item, for example `shared/network/router`, with the value
   `{"user": "...", "auth_password": "...", "priv_password": "..."}` (plain ASCII, passwords of
   at least 8 characters).
6. Make a role that may read that folder only (`security.secret.read` on
   `vault:shared/network`, in the mode free or report: with approve every reading would wait for
   a person), let an agent of its own fill it, and store that agent's token in a
   private file (mode 0600) of the agent user on the measuring machine. Give `mvd-agent report`
   that file with `--vault-token-file`, and keep it running with `--interval`: with `--once` there
   is no previous measurement, so no traffic and no errors a minute. The machine's own token
   never reads the vault ([ADR 0006](../adr/0006-central-routes-dns-certificates.md)).
7. Install the agent there with its extra: `mvd-agent[snmp]` (Python 3.11.5 or newer).

The agent uses the sign-in for at most an hour after it read it, also when the role has ended by
then. When the device refuses it, the agent reads the vault again, at most every five minutes. It
never writes the sign-in to disk, a log or an observation. To change the passwords: change the
vault item first, then the device; the check is `unknown` until both match.

## Health of a machine

`mvd-agent` measures these on its own machine, read only (`agent/mvd_agent/checks/`), like the
[other checks measured there](#checks-measured-on-the-machine): with `via`, and never a free-form
command. The page of the machine under System shows them in one list, with per jail of fail2ban how
many addresses are blocked now and in 7 days (`monitoring.status.read`).

| Type | Settings (default) | Wrong when |
|---|---|---|
| `timers` | `timers`: per systemd timer the most hours between two runs, for example `{ "nightly.timer" = 26 }`; at most 20 | `failed`: ran longer ago, is not active, does not exist. After a restart a timer whose last run systemd no longer knows gets its full time first. |
| `load` | `warn_per_cpu` (1.5), `fail_per_cpu` (4) | The 15-minute load average per processor reaches a limit; a short peak does not count. |
| `temperature` | `sensors` (the processor), `warn_celsius` (80), `fail_celsius` (95) | The hottest of these sensors reaches a limit. `sensors` holds kernel driver names, for example `["nvme"]`. |
| `backup` | `marker`, `max_age_hours` (26), `restore_marker`, `restore_max_age_days` (35) | `failed`: no good backup, or too old. `degraded`: the restore test is too old or was never done. |
| `mac_security` | `accept_off` (none) | `degraded`: FileVault, the firewall, Gatekeeper or SIP is off and not in `accept_off`. `unknown`: one could not be read. |
| `time_machine` | `warn_hours` (48), `fail_hours` (168) | The newest Time Machine backup is that old. |
| `disk_health` | `disks` (none), `max_bad_sectors` (0), `warn_wear_percent` (90) | What the disks say themselves (SMART). `failed`: a disk says it is failing, or a disk named in `disks` is gone. `degraded`: more bad sectors than allowed, or nearly worn out. A sleeping disk keeps its last verdict; it is woken once a week to ask again. A disk with SMART switched off is `unknown`. |
| `mirror` | `mirror_disks` (2), `max_scrub_age_days` (40) | A btrfs file system on more disks. `failed`: a disk is missing. `degraded`: a disk gave errors, a part of the data is on one disk only, or the last check of all data (scrub) found errors, did not finish or is too long ago. Every mounted one with more disks is judged with the same settings; one that is not mounted is not seen, so give its folder a `disk` check with `mount`. |
| `containers` | `containers` (required) | `failed`: a container of Docker or Podman with this name does not run, or calls itself unhealthy. Asked once an hour. |
| `ports` | `ports` (required): `tcp:445`, `http:8080` or `https:9090:401` | `failed`: the port does not answer on the machine's own address on its network (IPv4). A page is right with a status below 500, or only with the status that is named. The certificate is not judged. |
| `security_updates` | `warn_days` (2), `fail_days` (7), `max_list_age_days` (3) | A security update waits that long, counted from when it was first seen; nobody looked for updates for days; or no archive with security updates is set up. Held packages count. Debian and Ubuntu, from their own archives; other archives do not mark security updates and count only in the number of other updates. |
| `firewall` | `trusted_interfaces` (none) | `failed`: what no rule allows still comes in, over IPv4 or over IPv6 when the machine has it. Read from the rules in the kernel (nftables), whichever program made them. `degraded`: everything comes in over an interface that is not in `trusted_interfaces`. A wide rule for some addresses or ports is not judged, nor are ports that Docker publishes, which go around this. |
| `ssh` | `allow_password_for_some` (false), `allow_root_key` (false) | `failed`: the SSH server accepts a password. `degraded`: it does so in a `Match` block, or lets root sign in. The two settings allow a declared exception. |
| `fail2ban` | `jails` (required), `jump_least` (20), `jump_factor` (3), `max_log_quiet_hours` (48) | `failed`: fail2ban does not run or an expected jail is missing. `degraded`: a log file it reads stopped growing (a jail that reads the journal has no such test), or a day has at least `jump_least` bans and `jump_factor` times the average day of the week before. |

- **A Mac** measures `disk`, `memory`, `load`, `ports`, `reboot`, `mac_security` and `time_machine`;
  another type is `unknown` there. `disk` with path `/` reads the data volume. `reboot` says that
  updates are waiting, with the version of macOS and the days since the start. macOS tells the time of
  the last backup only to a program with Full Disk Access, and maybe only while the backup disk is
  connected; without that `time_machine` is `unknown`. `reboot` is `unknown` when macOS has not looked
  for updates for 14 days.
- **A machine that may be away.** Every check measured on a machine takes `away_days` (1 to 365), for
  a laptop that sleeps. Until that many days after the last result, silence is no problem and the last
  result still counts, with its own time. MVD does not send this setting to the agent. A problem in the last
  result stays open while the machine is away, without reminders until it reports again.
- **Not there is not a problem.** A machine without such a sensor is `healthy`, with "not
  available" as its summary and the fact `available` false. Something that is there but cannot be
  read is `unknown`.
- **Backup markers.** The backup script touches a file after a success, the restore test another
  one. The time of the file counts; the agent never reads its content. The registry holds only the
  name of a marker; the path that belongs to it is in the agent's configuration on the machine
  (`mvd-agent report --backup-marker nightly=/var/lib/backup/last-success`, repeat per marker), so
  MVD cannot point the agent at another file.
- **Backup files.** A job that runs can still copy the same old file. For the age of the backup
  itself, start `mvd-agent-facts` with `--backup-file app-a=/srv/backup/app-a/app-a-*.db` (repeat per
  backup) and use that name as `marker`. The newest file that is not empty counts. Only its time goes to the agent, and
  the agent needs no access to the folder. A marker with the same name goes first.
- **Never another machine.** `ports` always asks the machine's own address; there is no setting for
  another one. MVD learns only which of the ports gave no right answer.

### What only root can read

The agent is not root and cannot ask root for anything: there is no sudo rule. A timer starts
`mvd-agent-facts` as root every hour. That program takes no input from the agent or
MVD, has no internet access, runs a fixed list of reading programs (`smartctl`, `apt-get --simulate`,
`nft list`, `sshd -T`, `fail2ban-client status` and `docker ps` or `podman ps`), reads the state of btrfs from `/sys` and `/var/lib/btrfs`, and writes one file,
`/var/lib/mvd-agent-facts/facts.json`, that the agent's group may read. It holds picked fields
only: counts, dates and yes or no, the names of disks, jails and waiting packages, and the
name, image and state of containers, the label of a btrfs and the time of the newest file of a backup. No serial
numbers, no addresses of blocked clients, no users, no firewall rules, no raw output. A file older than three hours, or none, makes the
checks that need it `unknown`.

Units with a tight sandbox are in [`examples/systemd/`](../../examples/systemd). Because root runs
the program, its files and every folder above them must belong to root: install the agent in a
folder like `/opt/mvd-agent`, never one the agent's own user can write. The program checks this
itself and refuses to run as root otherwise.

Asking disks and reading the firewall takes heavy rights (`CAP_SYS_ADMIN`, `CAP_NET_ADMIN`), so
treat the program as root: it only reads, but a fault in it would not be harmless. Leave the unit
out on a machine where these checks are not wanted; the other checks work without it.

## Devices at home

The page "Devices at home" lists what is on the network of the house and has no agent: name, kind,
address and when it was last seen. The agent of a machine that is always on there fills it when it
is started with `mvd-agent report --devices` (Linux only; it needs `ip`, `ping` and, for names, avahi).

- **How it looks.** Every five minutes the agent reads the kernel's neighbour table and, when avahi is
  installed, the names avahi heard (mDNS). It scans nothing and signs in nowhere. Only an added device
  gets one `ping` to its last address, and only on the machine's own private network; with more than
  50 added devices, the 50 that were seen last.
- **Found and added.** A found device is only listed, and forgotten after 30 days away. An added one says
  whether it answers and since when.
- **More machines.** A line belongs to the machine that saw it first; another machine takes it over
  only after a day of silence, and never while it gives mail. A machine has at most 300 lines that were only found.
- **Mail.** Per device: on for a router, off for the rest until somebody turns it on. With mail on it
  is a check of type `device`, with incidents, and its name shows on the page Monitoring too, also to
  who has no right to this list. It makes no case for the agents: people get the mail
  at once, and only by mail, because MVD could not erase a push message.
- **Personal devices.** Of a phone, another personal device and a device of an unknown kind only the
  last time it was seen is kept, also when it is added. It cannot give mail, because its incidents
  would say when somebody was at home. Making a device personal, or merging it with a personal one,
  also erases what its checks ever measured, with their incidents. What cannot be erased is mail that
  was sent, an older backup, and that an incident opened or closed then, without a name, in the log.
  The log of the list names the line that was changed, never a name, an address or a time it was seen.
- **One line per device**, also when its address changes. A phone can make up a new hardware address;
  the list says so, and you can merge two lines.
- **Rights.** `monitoring.device.read` and `monitoring.device.manage`. No role template and no pattern
  gives them, only their exact names.

| Request | Right |
|---|---|
| `GET /api/monitoring/devices` | `monitoring.device.read` |
| `POST /api/monitoring/devices/{id}/add` `{name?, kind?, alert?}`, `PUT /api/monitoring/devices/{id}` with the same, `POST …/{id}/remove`, `POST …/{id}/merge` `{into}` | `monitoring.device.manage` |

An agent has the tools `home_devices`, `home_device_add`, `home_device_change` and
`home_device_remove`. The Concierge does not get them, so this list goes to no AI
provider; the name of a device with mail on is part of what it may read of monitoring.

## Visitors of the public sites

The page `#/visitors` (Visitors) shows how many people come to every public site, today, in 7
and in 30 days, with a line of the last 30 days and whether this week is busier than the one
before. A site opens to any period with visitors and pages opened per day, the pages, the
downloads, where people came from, countries, devices and browsers. Details holds what was not
counted as a visit (bots, our own checks) and the pages that gave an error. A new site appears by
itself once somebody visits it. The numbers are kept for good.

`mvd-agent-visits` counts on the machine that serves the sites, every five minutes, from the
access logs of Caddy ([units and settings](system.md#visitors-from-the-access-logs)). MVD gets
totals per site and day, never a line of a log or anything else about one visitor:

- **Someone counts once per site per day.** Over more days the visitors of each day are added up,
  so whoever comes back the next day counts again. MVD cannot tell that it was the same person,
  and that is on purpose.
- **Never shown**: how long somebody stayed, the size of the screen, the way through a site. That
  would take a script or a cookie in the pages.
- **Left out**: known bots, what does not behave like a browser, and our own monitors and
  addresses. That is an estimate: a program that behaves exactly like a browser counts.
- A path can hold a secret. What comes after `?` is never kept, paths such as `/reset` and
  `/invite` are left out, and a piece that looks like a long key, a long number, a bare date or an address
  shows as `…`. That is an estimate too: a name written as ordinary words stays. Leave out a site
  where people sign in (`skip_sites`).
- Countries come from the free database IP to Country Lite of [DB-IP](https://db-ip.com)
  (CC BY 4.0) on the machine itself; without that file the list stays away.

A day never gets smaller: a machine that lost its counts cannot take history away. It may send a
day up to 20 days back. The numbers of a site are the sum of what every machine sent for it, so
they are as good as the machines: one that was broken into could add visitors that never came.

## Notices

Each problem in a mail, and a push about one problem, opens the page of that problem
(`#/monitoring/problem/<id>`): what is wrong, since when, who is on it, and for a repository the
link to GitHub and the open alerts. **Assign** there makes a [task](tasks.md) for a person or an
agent, with links to the problem, its case and the repository; you see and change the title and
the text first, because everyone who reads the board reads them. The page and the list of problems then show
the owner of that task as the one who is on it. It needs `tasks.task.create` and `tasks.task.read`.
"Check again" measures that one check now, and "Close by hand" asks what you did before it closes.

A person gets notices by push, mail, both (the default) or not at all, as chosen on Notifications
([push.md](../push.md)); severity 1 always goes out. The rest of this section is about the mail.

Notices go through MVD's own mail (Settings › Mail, see [settings.md](../settings.md)) to the
people on Settings › Notices, **Who gets notices**: people with a confirmed mail address, each
a mail of their own; nobody picked means the maintainer (the first administrator). The mail is
in the server language and links to the Monitoring page at the address of this MVD. Without
mail set up no notice is sent; with mail but nobody reachable the notices wait and the card
says so. When a mail reaches at least one person the notices count as sent; only when every
send fails do they wait for the next run.

The older settings of monitoring's own still work and win, so an existing install keeps running
unchanged: when `MVD_MONITORING_SMTP_HOST` or `MVD_MONITORING_MAIL_FILE` is set, monitoring
sends exactly as before with the settings below, and Settings › Notices says so. Remove them on
the server to use Mail and the list. `MVD_MONITORING_MAIL_RECIPIENT` alone is honoured as the
recipient (it locks the list, shown "set on the server, older setting").
An address set on the server belongs to no account, so MVD cannot check what its reader may see:
it gets what the maintainer may read, also the words of agents about a problem.

Older settings: the environment, or a TOML file outside the repository named by
`MVD_MONITORING_MAIL_FILE` (the environment wins).

| File key | Environment variable (`MVD_MONITORING_...`) |
|---|---|
| `smtp_host`, `smtp_port`, `smtp_user` | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER` |
| `smtp_security`: `tls` (default, port 465) or `starttls` (port 587) | `SMTP_SECURITY` |
| `sender`, `recipient` | `MAIL_SENDER`, `MAIL_RECIPIENT` |
| `password_file` | `SMTP_PASSWORD_FILE` |
| `status_page` (link in the mail) | `STATUS_URL` |
| `language` (`nl` or `en`, default `nl`) | `MAIL_LANGUAGE` |

The password is never in the environment or the registry: it comes from `password_file`, or from
the systemd credential `smtp-password` when `CREDENTIALS_DIRECTORY` is set. One mail goes out
per run, with every problem and recovery of that run. Every notice is first written to an outbox table
(`monitoring_notice`) in the same transaction as the incident change, and goes out when quiet
hours allow. A mail that fails is logged and the notices stay in the outbox; the next run (or
report) tries again, whether the incident is still open or not, and `mvd monitoring run` then
exits with 1. The retry touches only the outbox rows, never the state of a check or an
incident, so a close that happens meanwhile is never undone. Two senders never mail the same
notice.

### The Concierge and the agents first

Settings › Notices, **Who hears of a problem first**, has two choices. "The people below at once"
(the default) is as above. With "The Concierge and the agents first" a problem goes to them
through its [case](concierge.md), and people hear of it when:

- **Only they can go on**: the note says what they have to do (`state` `person` on a note). It goes
  out at once, once; at night it waits for the morning unless the severity is 1.
- **Nobody is on it**: the net below. It is plain times, without AI.
- **It is over**, only after one of the two above, and always at severity 1. When it was solved that is
  a mail in blocks (see below), from the words the case, its tasks or the incident were closed with;
  without those, from the last note about work on it. After a recovery the mail waits at most half an
  hour for such a last word. Who closed the incident themselves gets no mail.

| Severity | Nobody took it up | Somebody did, and is silent since |
|---|---|---|
| 1 | 15 minutes, also at night | 1 hour |
| 2 | 1 hour | 4 hours |
| 3 | 24 hours | 48 hours |

Severity 2 and 3 wait for the end of the quiet hours. After that the reminders go on as usual.
Someone is on it when a note on the case says so (`state` `working`), or when an open task with an
owner links to the incident or its case; every next note, comment or change starts the time anew.
A task on waiting with a due date is quiet until that day has passed, at most 14 days and not at
severity 1. A signal, a plain note, a first look and the fixed words of MVD itself do not count.
When MVD cannot find out who is on it, nobody is.

A problem of severity 2 or 3 that ends before people were told of it is no mail, whether it was solved
or passed by itself; the problem and its case stay in MVD. A notice goes to everyone on the list, so
"told" is kept per problem and not per person. A paused check waits.

The mail starts with one sentence on how it stands, then short blocks with a heading: What you have
to do (as steps, always first), What was wrong, Cause, Solution, Who and When. An empty block is
left out. A note fills them when it names them, each on a line of its own (`Cause: ...`,
`Solution: ...`, or in Dutch `Oorzaak:`, `Oplossing:`); a note without names goes under Solution, or
under What you have to do when only a person can go on. Mails about cases and tasks look the same.

The words of agents stand in the mail with who wrote them, as plain text, at most 400 characters a
block and without web addresses; the rest is behind the button to MVD. They go along only when
everyone who gets the mail may read the case or the task; else the mail says that it is in MVD.
When the scheduled run stands still for more than 10 minutes, the server
itself sends the notices that are due, as long as mail is set up on Settings › Mail or in its own
environment. Turning the choice off again loses nothing: what waits goes out at once.

## Commands

```bash
mvd monitoring validate [--registry FILE]
mvd monitoring import-registry --data DIR [--registry FILE] [--apply]
mvd monitoring merge --data DIR FILE [--apply]               # add or replace from a small file
mvd monitoring export --data DIR                             # the registry as TOML
mvd monitoring run    --data DIR [--registry FILE] [CHECK]   # due checks, or one check now
mvd monitoring status --data DIR [--registry FILE]
mvd monitoring record --data DIR [--registry FILE] CHECK     # one observation as JSON on stdin
mvd serve --data DIR --monitoring-registry FILE
```

There is no scheduler inside the app. Run `mvd monitoring run` every minute from a systemd
timer (checks that are not due again are skipped, so every minute is right). A run that wrote observations, and every run
that failed, is audited with its outcome; a pass in which nothing was due writes nothing and is
not audited. `record` is always audited, a refused report as `failed`, as the actor
`operator:cli`. Observations older than 30 days are dropped on each run,
except the latest of every check. Each observation also adds one to a count per check, UTC day
and status; those day counts feed the uptime history and are kept 400 days. An
observation from more than five minutes ahead, stored while the clock of the server ran ahead,
does not count as the last one, also not when its time comes: the check is measured again at once.

The history of one system (`GET /systems/{system}/history`, MCP tool `monitoring_history`)
covers it and everything under it: per day over 90 days the worst state and how often it was
measured (unknown counts as no answer and is left out of the uptime percentage), the response
times of the last 24 hours of its most important `http` check, and the latest measurements.
The MCP tools `monitoring_visitors` and `monitoring_visitors_site` read the visitors, and
`monitoring_run` runs one check now, or every check that is due, as the API does.

```ini
# mvd-monitoring.service (the registry and mail settings stay outside the repository)
[Service]
Type=oneshot
EnvironmentFile=/etc/mvd/monitoring.env      # MVD_MONITORING_REGISTRY=..., SMTP settings
LoadCredential=smtp-password:/etc/mvd/smtp-password
ExecStart=/usr/local/bin/mvd monitoring run --data /var/lib/mvd

# mvd-monitoring.timer
[Timer]
OnCalendar=minutely
```

`GET /health` of MVD (no sign-in, always HTTP 200) answers `"status": "warning"` when the last
scheduled run is more than 10 minutes ago, so an outside check that reads the status notices a
stopped timer; the next run clears it. A check that looks only at the HTTP code notices
nothing. It stays `ok` without a registry, with a registry without checks, and as long as the
scheduled run never ran (not set up yet); the Monitoring page and Settings › Background work
say so there. A machine that was off for longer, or a timer stopped on purpose while the
registry stays, is a `warning` too: to stop monitoring for good, take the registry away as well.

## Actions and roles

| Action | Risk | Meaning |
|---|---|---|
| `monitoring.status.read` | read | The tree with the state per node and the open incidents. |
| `monitoring.incident.read` | read | Incidents, open or closed. |
| `monitoring.check.run` | write | Run the due checks, or one check now (scope `check:<id>`). |
| `monitoring.observation.record` | write | Report for a push check (scope `check:<id>`). |
| `monitoring.incident.close` | write | Close an incident by hand, with a reason. |
| `monitoring.registry.read` | read | Every system and check with its settings, with only the host of a web address. |
| `monitoring.registry.manage` | risky | Change what is watched. |
| `monitoring.visitors.view` | read | The visitor numbers of the public sites. |

`monitoring.registry.manage` is risky because a check makes the server call the address it
names, also an internal one. No template or wildcard covers it; the first administrator of an
existing install gets it with `mvd init --data DIR --top-up --admin NAME`. A person uses it in
a fresh browser session, never with a bearer token.

Role templates: `monitoring-watcher` (the status and the incidents) and `monitoring-operator`
(those, run and close). Neither gives the visitor numbers; that is a right of its own. Who may read everything (the
template `viewer`) sees them too. Reporting is not in a template: give an agent a grant of
`monitoring.observation.record` with scope `check:<check-id>` and a token restricted to the
same action and scope, so it can report for that one check and nothing else. Every write
action is audited together with its change.

## API

All routes are under `/api/monitoring` and go through `perform`, so each is checked and audited.

| Route | Action |
|---|---|
| `GET /status` (with `timeline`: incidents opened, recovered or closed by hand in the last 7 days; a closing by hand has no status) | `monitoring.status.read` |
| `GET /systems/{system}/history` | `monitoring.status.read` |
| `GET /incidents?state=open\|closed\|all&limit=50` | `monitoring.incident.read` |
| `GET /incidents/{id}`, one incident with its course | `monitoring.incident.read` |
| `GET /incidents/{id}/alerts`, the open alerts at GitHub of a repository; `allowed: false` without the second right | `monitoring.incident.read` and `monitoring.alert.read` |
| `POST /checks/run` with `{"check": "<id>"}` or no check | `monitoring.check.run` |
| `POST /checks/{check}/observations` with an observation (schema version 2) | `monitoring.observation.record` |
| `GET /checks` (systems, checks with settings, the fields per type; whole addresses only for who may change them now, without an approval; for a person in a fresh session) | `monitoring.registry.read` |
| `POST /systems` with `name`, `kind`, `parent`; `PUT`, `DELETE /systems/{system}` | `monitoring.registry.manage` |
| `POST /checks` with `system`, `type`, `interval_seconds`, `severity`, `settings`; `PUT` (without the first two), `DELETE /checks/{check}` | `monitoring.registry.manage` |
| `POST /checks/test` with `type`, `settings` and, for a change, `id` | `monitoring.registry.manage` |
| `PUT /checks/{check}/pause` with `until` (with a time zone, or null) | `monitoring.registry.manage` |
| `GET /registry` (`source`: `database`, `file` or `none`; whether a file is configured; the counts) | `monitoring.registry.read` |
| `GET /registry/export` (TOML) | `monitoring.registry.read` |
| `POST /registry/import?preview=true` (changes nothing) | `monitoring.registry.read` |
| `POST /registry/import` | `monitoring.registry.manage` |
| `POST /incidents/{id}/close` with `{"reason": "..."}` | `monitoring.incident.close` |
| `GET /visitors` (every site: today, 7 and 30 days, and the total) | `monitoring.visitors.view` |
| `GET /visitors/{site}?days=30` or `?start=2026-01-01&end=2026-01-31` | `monitoring.visitors.view` |

A refused change answers 422, or 409 when only the present state is in the way, with a `code`
(`required`, `out_of_range`, `server_only`, `open_incident`, `import_first`, ...) and the `field`.

A caller who may not run checks never makes the server touch the network (the refusal is
audited). A run leaves two audit entries: the permitted attempt (`started`), then its outcome
(`checks=... events=...`, or `failed`). The network is measured between the two, outside any
database transaction, so a slow check never holds the store. Only one pass
of the checks runs at a time on the machine: the pass holds a lock file (`monitoring.lock`,
next to the store), so the timer, the API and any other worker exclude each other. The API
answers 409 "a run is already going"; `mvd monitoring run` waits up to 30 seconds. When a
pass applies its results, a measurement is dropped if a newer observation of that check was
stored in the meantime. A push request body is at most 16 KiB (413 above that). A check
takes a pushed observation at most once per `max(10 s, interval / 10)`, counted from the moment
the domain received the previous one (not the date the sender gave it); sooner is a 429 with
`Retry-After` (`mvd monitoring record` keeps the same rule). The sources `monitoring.silence`
and `argos.silence` are reserved: a report that names one is refused. Observations the domain
makes itself (measurements, notes of silence) carry a `generated` flag in the store, which a
sender cannot set. `observed_at` may be at most 5 minutes ahead and 7 days behind. Text in an
observation (source, summaries, fact and metric names, fact values) and system names in the
registry hold no control characters or line breaks. A push observation must
belong to a push check and carry the check's system as `resource_id`; a pull check cannot be
reported for.

The tab All checks lists everything that is watched. Who holds `monitoring.registry.manage` adds,
changes, tries, pauses and removes there; a link such as
`#/monitoring/new?type=tls&host=example.test` opens the form filled in, and nothing happens
until Save. A person signs in again when the last sign-in is longer than 15 minutes ago.

The page `#/monitoring` shows the same, in the order a person asks: one sentence that says how it
stands, what does not work now (each row opens its problem), then when it was last checked with,
only for people who may run checks, the "Check now" button, and then every thing by group. When
the automatic run stopped, that is said in a red box right under the sentence, with the last check
and the button in it. When mail is missing or broken, one small line says that problems only go
out by push, with a link to Settings › Mail; the page of a problem says the same in its "Reported"
line. A sentence of a check that names a place ("Settings, GitHub") shows that place as a link.
Two checks of one thing that would read the same carry the last part of their id.

## How Argos maps to MVD

| Argos | MVD |
|---|---|
| `argos/model.py` | `mvd/monitoring/model.py` (limits added on sizes) |
| `argos/rules.py` | `mvd/monitoring/rules.py` (unchanged rules) |
| `argos/registry.py`, `argos.toml` | `mvd/monitoring/registry.py`; same format without `[notify]` |
| `argos/monitors/` | `mvd/monitoring/monitors/` (source of an observation: `monitoring.<type>`) |
| `argos/store.py` (own SQLite file) | `mvd/monitoring/store.py`: `monitoring_*` tables in the one MVD store, a core migration |
| `argos/engine.py`, `runner.py` | `engine.py`, `runner.py`; measuring and applying are separate steps |
| `argos/notify.py` (mail from `[notify]`) | `notify.py`; settings from the environment or a file, texts in the NL/EN catalogues |
| `argos record`, `run`, `status`, `validate` | `mvd monitoring record`, `run`, `status`, `validate` |
| `argos snapshot`, `argos serve` | `GET /api/monitoring/status`, `GET /api/monitoring/systems/{system}/history` and the `#/monitoring` page |
| `daily` table (migration 2) | `monitoring_daily` (monitoring migration 3), same counts, same 400 days |

Dates that people read (`mvd monitoring status`, the "No report received" summary in the mail
and on the page) are `dd-mm-yyyy` with a 24-hour time in the configured zone; the machine
fields of the JSON stay ISO 8601. Observations stored by Argos with the source `argos.silence`
count as silence like `monitoring.silence`, so imported rows keep working.

Differences to know when moving over:

- `mvd monitoring record` refuses a pull-type check (`http`, `tls`, `site`, `domain`, `dns`, `tcp`, `line`) and a
  `resource_id` that is not the check's system.
- A `[notify]` table in the registry is refused; the mail settings come from the environment
  or a mail file (see [Notices](#notices)).
- Mail is sent without `--notify`: there is no such flag; a run mails when mail is configured.

New compared with Argos: permissions and audit on every action, the push API, manual close with
a reason, incident events, domain health in the Reception, severity stored on each incident.

## Migrating a running Argos

The plan, with the migration gate, the parallel run, the cutover and the rollback window, is in
[docs/migration/argos.md](../migration/argos.md) ([Nederlands](../migration/argos.nl.md)).
