# 13 Signals and notifications

[Back to the design index](README.md)

Added on 5 December 2026 on request: a notification and signal system that fits every object in the [inventory](12-inventory.md). It replaces the separate treatment of incidents, "needs you" items and notifications in [03](03-modules.md#reception-what-needs-you) with one model. Those remain as kinds of signal.

> Reviewed on 5 December 2026. [15 Safeguards](15-safeguards.md) supplies the mechanisms behind this page and decides where the two disagree.

## Two words

- A **signal / signaal** is anything in LED that asks for attention. It is always about one thing (or the estate itself), it lives in LED, and it has a state.
- A **notification / melding** is the delivery of a signal to someone through a channel.

Keeping them apart is the point. A signal exists whether or not anyone was told; Reception shows all of them. Notifications can be quiet, bundled, delayed or off, and nothing is lost.

## Kinds of signal

| Kind | Means | Example | Ends when |
|---|---|---|---|
| **Problem / Storing** | Something is wrong now | A service is down; a disk is nearly full | The check recovers |
| **Deadline / Termijn** | Something will go wrong on a known date | A certificate, domain name, token or subscription expires | It is renewed, or the date passes (then it becomes a problem) |
| **Request / Vraag** | Someone needs an answer or an approval | An agent asks go or drop; an action waits for approval | It is answered, or it expires |
| **Finding / Bevinding** | A weakness, not yet a failure | A token without expiry; a thing without steward; updates pending | It is fixed, or accepted with an end date |
| **Change / Wijziging** | Something changed that you may want to know | A new device on the network; a route was published; a release went live | Seen, or after a set time |
| **Result / Resultaat** | Work finished | A task is done; a backup restore test passed or failed | Seen |

## What a signal carries

| Field | Meaning |
|---|---|
| About | The thing, and through it the domain |
| Kind and severity | Severity 1 (act now) to 4 (for information) |
| Title | One plain sentence in both languages: what is the matter, not which check fired |
| Since, and last confirmed | When it began; when a source last said it still holds |
| Source | The check, adapter, module, agent or person that raised it |
| State | open, acknowledged, snoozed until a time, resolved, expired |
| For whom | The stewards it resolved to, and from where ([12](12-inventory.md#people-and-roles-around-an-object)) |
| Next step | The runbook, the suggested action as a typed action, or the question with its answers |
| Root | The signal it follows from, if any (a host that is down is the root of its services' signals) |
| Key | What makes it the same signal next time, so repeats update it and do not multiply it |

**Severity is worked out, not typed in.** It starts from the kind's default for that situation, is raised or lowered by the thing's importance (important, normal, minor), and can be overridden per thing. A deadline grows more severe as the date nears: for example 30 days (4), 7 days (3), 2 days (2), passed (1 for an important thing).

## Where signals come from

1. **Standard signals of a kind.** Every kind in the inventory comes with the signals that make sense for it, switched on, with sensible thresholds:

| Kind | Standard signals |
|---|---|
| Computer | Unreachable; disk nearly full or filling fast; memory or load high for a sustained time; temperature high; restart needed; updates pending longer than N days; failed units; no backup within its expected age |
| Domain name | Expires within 30, 7, 2 days; automatic renewal off; name servers changed; no steward; registered contact missing |
| Certificate | Expires within 14, 3 days; last renewal failed |
| Route | Target unreachable; became public; changed outside LED |
| Service, job | Down; restarting repeatedly; health check failing; job late; job failed |
| Backup set | Late; failed; restore test overdue; copies differ |
| Provider, subscription | Unreachable; budget at 80 and 100 percent; allowance nearly used; renewal in N days; key rejected |
| Agent | Went offline while holding a task; exceeded a limit; token expires soon; many refused requests |
| Task | Waiting for approval longer than N; not picked up; overdue; needs reconciliation |
| Secret, token | Past rotation age; no expiry; unused for 30 days; read from an unusual kind of actor |
| Person, access | New sign-in device; recovery used; passkey added or removed; failed sign-ins |
| Document, runbook | Past its review date; linked thing no longer exists |
| Project, repository | A pull request waits for the owner longer than N days; pipeline failing on the main branch; license missing |
| Collection (memory) | Its job is late or failed; nothing new for longer than usual; grew or shrank abruptly; became readable for a new agent or provider (change) |
| Fact, document (memory) | Valid-until date within 90, 30, 7 days (a passport, a contract, an insurance); two confirmed facts disagree; unconfirmed for longer than N days (severity 4) |
| Memory bank | Rebuild failed; older than its sources; asked far more than usual by one agent (finding) |
| Curation queue | More than N items waiting (severity 4, in the digest only) |
| Home hub | Unreachable; update available longer than N days; backup late |
| Home device | Unavailable longer than N hours; battery low; firmware update available (severity 4) |
| Smoke, water, gas, alarm sensor | The fixed **safety** category: opens on the first event, severity 1 as a floor, passes quiet hours, mutes, maintenance and the storm guard, and keeps escalating until clear. LED is a second route, not the only one |
| Door, window, lock | Open or unlocked longer than N (off until the owner switches it on) |
| Automation | Failed; did not run when expected |
| Energy | Use far above the usual for this hour and day; return stopped while the sun shines; price threshold |
| Feed (personal) | Has not updated in N days (severity 4 only, never pushed) |
| LED itself | A source went silent; a module is down; backup of LED late; audit checkpoint missed; a signal could not be delivered |

2. **Checks the owner adds** on any measurement or fact of any thing: a threshold, "sustained for", "no change for", "changed at all".
3. **Raised by an agent, a job or a module** through the API or MCP, with a scope that names the source and the things it may signal about.
4. **Raised by a person**: "remind me", or "ask the steward about this" on any thing's page.

Rules that keep signals truthful, from [03](03-modules.md#observations): a problem opens after two failing checks in a row; unknown and stale are signals of their own ("no fresh data about X") and never silently mean "fine"; grouping follows declared dependencies only and never hides severity 1.

## Who gets it

Routing is decided per signal by a short chain, and the signal's page shows the outcome and the reason.

1. **The stewards of the thing**, or the inherited ones.
2. **Followers** of the thing, of a label it carries, or of a view it appears in: as information.
3. **Escalation**: if a severity 1 or 2 signal is not acknowledged within a set time, it goes one step up: domain steward, then estate owner. Each step is recorded.

When the steward is an **agent**, the signal becomes a task for it in the Hub, for information or for a draft, with a time limit. It acts without a person only under a standing rule the owner approved ([15](15-safeguards.md#6-a-signal-does-not-give-orders)). The agent may acknowledge it, act within its scopes, or hand it back with a note. If the limit passes, or the next step needs a person, the signal goes to the human up the chain. An agent never closes a signal by saying so: it closes when the check recovers or a person answers.

## How it is delivered

| Setting | Options |
|---|---|
| **Channels** | In LED (the bell and Reception: always on); push to a phone; e-mail; a chat webhook; a task to an agent. Each channel is a registered destination with its own test button |
| **Per person, per severity** | Which channels: for example 1 = push and e-mail at once, 2 = push, 3 = daily digest, 4 = in LED only |
| **Quiet hours** | Held and sent as one summary at the end. Severity 1 for important things always passes |
| **Rhythm** | Once when it opens; a reminder after a set time while unacknowledged; once when it resolves (only if the opening was sent) |
| **Digest** | Daily or weekly, per domain or for the whole estate: what opened, what closed, what is still open, what expires soon |
| **Mute and snooze** | Per thing, label, kind or domain, always with an end time and a note. A maintenance window mutes the thing and everything that depends on it, and says so on the pages |
| **Storm guard** | When more than N notifications would go out within a short time, LED sends one: "12 problems, probably one cause: host X". The signals themselves stay separate in Reception |

A notification is short, in the person's language, and self-contained: what, which thing, since when, how bad, and one link that opens the signal with its next step. It never contains a secret, a log line or a private address.

Delivery is tracked: sent, delivered where the channel reports it, opened in LED. A channel that fails raises a signal about itself and LED falls back to the next channel for severity 1 and 2. The **outside heartbeat** ([03](03-modules.md#notifications)) covers the case that LED itself is silent.

## In the interface

- **Reception → Now** is the signal inbox: safety signals above everything ([15](15-safeguards.md#7-safety-signals)), then requests, then problems, then deadlines, each worst first. Findings, changes and results are one line each with a count, opened on demand.
- **The bell** counts what waits for this person: requests, plus unacknowledged severity 1 and 2 signals addressed to them.
- **Every thing's page** has its open signals at the top and its history below. Every domain shows its roll-up.
- **One tap each**: acknowledge ("I have seen it, I am on it"), snooze until, answer a request, run the suggested action (through the normal action path), open the runbook.
- **Views are signal filters too**: "everything that expires this quarter", "all problems on important things", "what my agents are waiting for".
- Status words, icons and colours are the shared ones. Severity has its own word and icon and is never colour alone.

## Without AI, and with it

Everything above is rules and works with no model at all: severity, routing, escalation, grouping by declared dependencies, digests, the storm guard.

With the Concierge on, it adds three things and takes none away: plain-language summaries of grouped signals, a suggested cause when signals coincide without a declared dependency (always marked as a suggestion), and drafts of the next step. It cannot change a signal's severity, close it, or decide who is told.

## For agents and scripts

| Tool or path | Scope | Notes |
|---|---|---|
| `signals_list`, `signal_get` | `estate:read`, and the scope of the thing's own domain for House and Memory | Filter by thing, domain, kind, severity, state. Only signals about things the caller may read |
| `signal_raise` | `signals:raise:<source>` | Only about things that source is registered for; severity is capped per source |
| `signal_acknowledge`, `signal_note` | `signals:work` | Only signals addressed to that agent |
| `needs_ask` | `reception:ask` | Raises a request; unchanged from [05](05-api-mcp.md) |
| Event stream | by scope | Signal opened, changed, resolved |

## What this changes elsewhere

- [03](03-modules.md): incidents become signals of kind "problem"; needs-you items and approvals become kind "request". Their rules stand.
- [06](06-interface.md) and [11](11-domains.md): Reception's tabs become Now · Requests · Problems · Deadlines · Views. Briefing moves to the top of Now.
- [07](07-migration-roadmap.md): the signal model is built once, complete, in phase 1; phase 1 shows problems and deadlines with the bell, one channel and the heartbeat. Routing with stewards, escalation, digests and the storm guard are switched on in phase 2. Agents as stewards come with the Hub in phase 6.
- The policy table gains two rows: raising a signal (by scope, capped) and acknowledging one (the addressee only).
