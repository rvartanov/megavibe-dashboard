# ADR 0016: Machine access per role, carried out by the machine's own agent

- Status: accepted, 22-12-2026 (the maintainer chose 2, "Free everywhere", see
  [The maintainer's choice](#the-maintainers-choice); built in the order below)
- Issues: [#102](https://github.com/rvartanov/megavibe-dashboard/issues/102),
  [#54](https://github.com/rvartanov/megavibe-dashboard/issues/54) (the tunnel part)
- Builds on: [ADR 0003](0003-roles-and-entities.md), [ADR 0006](0006-central-routes-dns-certificates.md)
  (the agent pulls), [ADR 0008](0008-focus.md), [ADR 0014](0014-app-and-push.md) (push)
- Changes:
  - ADR 0006 decisions 1 and 4 ("MVD never runs a command there", "no free-form commands"):
    still true for `mvd-agent`, no longer for the separate runner of this ADR.
  - ADR 0003 decision 11: no SSH keys, sudo rules or tunnel are needed (decisions 1 and 5).
  - ADR 0003 decisions 6 and 7: for `ssh` and `root` the mode and the approval cover the opening
    of a session, not each command in it (decision 7).
  - ADR 0003 decision 10: MVD checks an order live when the agent claims it; the runner, which has
    no network, checks MVD's signature of at most 60 seconds old (decisions 3 and 10).
  - ADR 0008: the tunnel to the machine becomes this module.
- Nederlands: [0016-machine-access.nl.md](0016-machine-access.nl.md)

## Context

The agent that fills the director role reaches the machines outside MVD today: a WebSocket
tunnel to each SSH server, one long-lived SSH key, its own account and full passwordless sudo.
MVD cannot see it, limit it or end it. Whoever holds that key and the tunnel's token is root on
every machine, production included. Moving the role to another provider means moving a key.

ADR 0003 decision 11 already gives the ladder of rights (`read`, `files`, `actions`, `ssh`,
`sudo`, `root`). Open are the transport, what `sudo` means on the machine and how a session is
recorded. A dashboard that can run root commands on machines is also the most valuable target in
the estate, so this ADR says plainly what still holds when a part is broken into.

## Decision

### A. Transport

1. **No tunnel and no SSH: the machine fetches its orders.** `mvd-agent` already talks to MVD
   over outgoing HTTPS with its own token. Next to its report it gets a second loop that waits at
   MVD for **orders** (a long poll of about 25 seconds) and sends their output back. No port is
   opened, no SSH server is involved, and no login key exists that could leak. An entity uses it
   through the MVD MCP server, so every provider that speaks MCP can fill the role. The right
   keeps its name `system.machine.ssh` ("a shell as the role's own user").
2. **Two programs on the machine, so the one with a network has no power.**
   - `mvd-agent` (exists): its own unprivileged user, talks to MVD, only a courier here.
   - `mvd-agent-runner` (new): runs as root, has no network access, listens on a local socket that
     only the user of `mvd-agent` may open, and carries out orders.
   The runner is a separate unit that an operator installs on purpose. A machine without it can
   only report, as today.
3. **The runner trusts a signature, not the courier.** MVD signs every order with an Ed25519 key
   used for nothing else; its public half is pinned on the machine at installation and changed
   only by hand there. The runner carries out an order only when all of this is true: the
   signature is good; the order names this machine; it was signed at most 60 seconds ago, with 5
   seconds of clock difference allowed; its number is higher than the last one (kept in a local
   file, written before the command starts); it names the digest of the machine's current policy and,
   for an action, of the action file; and the policy allows it. Anything else is refused and
   reported.
   A stolen agent token or a broken-into courier cannot make or change an order. It can delay or
   drop orders, and read or falsify what comes back. The digests keep it from showing MVD a tamer
   policy or action than the one that runs.
4. **The machine has the last word.** `/etc/mvd-agent/policy.toml`, owned by root and changed only
   on the machine, caps what any grant in MVD can do there:

   ```toml
   [role.director]
   account = "mvd-r-director"                   # made by the runner; never an existing account
   allow = ["actions", "ssh", "sudo", "root"]
   max_minutes = 60                             # the longest session
   ```

   Without the file nothing is allowed. MVD shows each machine's policy; it cannot change it. The
   policy does not bind someone who is already root on the machine: giving a role `root` means
   trusting it with that machine.

### B. The ladder on the machine

5. **What each right does.** Each is its own `risky` action, granted by exact name and with a mode
   (`free`, `report` or `approve`). Having one never gives another.

   | Right | On the machine |
   |---|---|
   | `system.machine.read` | The agent's report: state, checks, services. Exists; runs nothing on request. |
   | `system.machine.actions` | Run an action from the machine's list (decision 6) that asks for `actions`. |
   | `system.machine.ssh` | Any command as the role's own account. `sudo`, `su` and other set-user-id programs do not work (`NoNewPrivileges`). |
   | `system.machine.sudo` | Run an action from the same list that asks for `sudo`: the heavy ones, such as a package upgrade or a production restart. |
   | `system.machine.root` | Any command as root, only inside a session (decision 7). |

   `system.machine.files` (listed folders only) waits until a role needs files but not `ssh`: for a
   role that has `ssh` it would limit nothing. It then gets its own design. Fixed already (22-12-2026):
   only folders the machine's policy names, no link or mount out of them, and never keys (SSH, GPG, API),
   password stores, vault data, health data or backups, also when a named folder holds them.

   **No sudo rules are written.** The runner itself starts the command as root or as the role's
   account. So nothing in `/etc/sudoers.d` can be wrong, forgotten or left behind.

   **Always for a role, always for a named machine.** These rights work only with a scope
   `machine:<name>`: a grant without a scope gives no order, unlike elsewhere in MVD. Only an
   entity acting through an assignment gets orders; a person acting as themselves does not, so a
   stolen session or token of the maintainer opens no machine by itself.
6. **Actions are files on the machine, not text from MVD.** `/etc/mvd-agent/actions.d/<name>.toml`
   (root-owned) gives: the fixed program and arguments, the parameters with the allowed characters or a list of
   allowed values each, the account it runs as, the right it asks for (`actions` or `sudo`) and a
   time limit. There is no shell and the environment is fixed. A parameter is matched as a whole
   and never starts with `-`. An order names an action and its parameters; anything that does not
   match is refused. MVD shows the list per machine. A new action is a change on the machine,
   reviewed like code, and the review checks that nothing the action executes or loads can be
   written by a role's account; the runner checks this itself for the program and the folders
   above it.
7. **A session is opened once, then used.** For `ssh` and `root` the entity asks for a session:
   machine, right, reason and length. That request is the permission check with the grant's mode,
   so with `approve` a person approves once, not per command, and sees exactly these four things.
   A session lasts at most 60 minutes, or less when the policy says so. It belongs to one
   entity in one assignment, and a machine has at most one root session at a time. There is no
   separate opening order: every signed command carries its session with its begin and end. The
   runner checks the length against its policy and ends the command at the end of the session, on
   its own clock, also when MVD is out of reach. (Changed while building, 22-12-2026: this way the
   machine keeps no session state that can differ from MVD's.)
8. **Each role has its own account** on the machine, made by the runner under the name in the
   policy: no password, no login shell, no SSH, no timers or cron of its own. The runner refuses
   a name that exists and that it did not make. Every command runs in its own transient systemd
   unit, with a time and memory limit, and what is left in the unit when the command ends is
   stopped. The account is locked from the start and is never removed, so its number is not used
   again. (Added 23-12-2026: the policy can give every agent of a role its own folder, `/tmp`, ports
   and number of commands within that one account. It keeps them out of each other's way and is no
   wall between them; an account per agent was left out as more than is needed.)

### C. Use, end and record

9. **The MCP tools:** `machine_list`, `machine_actions`, `machine_action_run`,
   `machine_session_open`, `machine_run`, `machine_output` and `machine_stop`. `machine_run`
   waits up to 50 seconds for the result and otherwise gives a number to ask on. There is no
   interactive terminal: a command gets its input beforehand, in its own text (a heredoc). MVD gets no terminal page either (ADR
   0008); a person uses their own SSH access, which this ADR leaves alone.
10. **Checked at the last moment.** The agent claims an order just before it is carried out. In that
    one transaction MVD checks again that the entity, assignment, grant and session still stand,
    marks the order used, writes the audit entry and only then signs it. So a right that ended a
    second ago gives no order, and nothing runs without having been recorded first. Orders of one
    machine are claimed one by one, so that their numbers arrive in order.
11. **Ending.** Ending a grant, an assignment, an entity or a session gives no new orders from that
    moment, and stops a running command at the agent's next contact (normally within half a
    minute). When the agent has no contact, a running command goes on to its own time limit (10
    minutes unless asked, 60 at most) and no later than the end of its session; its result waits on
    the machine and is delivered later. So MVD can also be updated through this path.
    **Stop all** on the Machines page ends everything on every machine; every person and the
    Concierge may press it. Starting again is a `risky` right of its own that only a person can
    use. On the machine `mvd-agent-runner stop` does the same without MVD.
12. **What is recorded, and where.**
    - The **audit chain** gets, per session and per order: role, entity, machine, right, session,
      time, a digest of the command, and the outcome. No command text, because the chain can never
      be cleaned.
    - The **session log** in MVD keeps the reason (who approved is in the chain), and per command the text, start,
      end, exit code, and the size and digest of the output, for one year. Values that look like
      secrets are masked. Reading it is an own right, `system.session.read`.
    - The **output** stays on the machine, in a folder only root can read, for 30 days. MVD passes
      it on to the entity and forgets it after 10 minutes, so private data from a machine does not
      pile up in MVD and its backups.
    An order without a result after its time limit becomes a Concierge case.
13. **Text never becomes a right.** Output and reasons are data from outside. The approver sees the
    reason marked as the entity's own words.
14. **Secrets do not go into commands.** An action that needs a secret reads it on the machine.
    Letting MVD hand a secret to one command (`security.secret.use`) is a later step with its own
    design.

## The maintainer's choice

What the director role may do where. **Chosen on 22-12-2026: 2, "Free everywhere".** The rest of
this ADR stays the same whichever is chosen, and it can be changed later per machine.

| | Development machine | Home server and production |
|---|---|---|
| **1. Tap where it matters** | everything, root included: `report` | actions and `ssh`: `free`; `sudo`: `report`; root: `approve`, one tap per session of at most 60 minutes |
| **2. Free everywhere** (chosen) | everything: `report` | everything: `report`, root included |
| **3. Tap for root everywhere** | as 1, but root: `approve` | as 1 |

The proposal was 1: the development machine holds nothing that cannot be lost, the other two hold
production and the irreplaceable data. The difference between 1 and 2: with 2, whoever takes over
the director's connection is root on production, as today; with 1 they still need the
maintainer's tap. The maintainer chose 2 knowing this. What remains with 2: `report` tells the
maintainer about every root session and every action, "Stop all" ends them, and the policy on a
machine can leave `root` out. Other roles get nothing until the maintainer grants it.

## What this does not protect against

- **MVD itself taken over.** Whoever controls the MVD server can sign orders and can do on each
  machine whatever its policy allows, in all three choices. That is no worse than the key of today,
  but not better either. What limits it: the policy on the machine (leaving out `root` there), MVD
  being reachable on the private network only, and the audit copy outside MVD. A second proof that
  the machine checks itself, without trusting MVD (for example a one-time code of which only the
  machine and the maintainer's phone know the secret), can be added to the policy later, in its own
  ADR. A passkey does not do this: it signs what the page of MVD puts before it.
- **A role with `root`** can change that machine's runner, policy and logs, and can start things
  that outlive its session. What MVD recorded before remains.
- **The `ssh` right reaches further than files.** The role's account can talk to services on the
  machine that ask no sign-in (for example a local admin port) and to the private network as that
  machine. Such services are listed and closed off per machine before the cutover.
- **A misled assistant** can do everything its role may do in mode `free` or `report`.
- **Agents that run under a person's own account** on the development machine are outside this ADR
  and keep that person's access.

## Alternatives considered

- **Keep the tunnel and SSH, with MVD handing out short-lived SSH certificates.** Well-known tools
  and a real terminal. But every entity needs an SSH client and a tunnel program, which hosted
  assistants do not have; the entity would hold the credential, against ADR 0003 decision 11; and
  commands are recorded on the machine only, where root can change them.
- **MVD logs in over SSH with keys from the vault.** The entity gets no key, but each machine needs
  an open SSH port for MVD, and the machine cannot cap what the key does as finely.
- **SSH of the private network's own product.** Little to build, but a second place that decides who
  may do what, which knows no roles, modes or approvals.
- **Sudo rules per level.** Rules on free commands are easy to escape through arguments, and they
  outlive the right when a sync fails. The action list replaces them.

## Consequences

- MVD holds one more key, for orders, in a private file outside the database and its backups. When
  it leaks, a new public half has to be put on every machine by hand; until then the runners are
  stopped.
- When MVD is down, no role has machine access. The maintainer's own SSH access and console stay as
  the way in and are never managed by MVD.
- The runner is the most sensitive code in the project: small, tested, independently reviewed for
  every change, installed by hand from a release.
- `mvd-agent` uses the standard library only; the runner needs one library to check signatures
  (`cryptography`, as MVD itself), pinned in an extra that only a machine with a runner installs.

## Build order

Each step is its own small pull request with an independent security review. None changes the access
that exists today.

1. Core of the runner: order format, signature, numbers, policy, actions. No machine gets it yet.
2. MVD side: rights, orders, claim, audit, session log, stop all; the agent's second loop.
3. MCP tools and the machine page (policy, actions, sessions, log).
4. Sessions, `ssh` and `root`.
5. Trial on the development machine, next to today's access.
6. Cutover, machine by machine, each on the maintainer's go: two weeks beside each other, then the
   old key, account rights and tunnel for that machine go. Production last.

**Rollback:** until step 6 nothing depends on it: stop and remove the runner. After the cutover of a
machine: the maintainer's own access, from which the old tunnel can be put back, with a new key.
