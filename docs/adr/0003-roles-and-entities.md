# ADR 0003: Roles are separate from the AI service or person that fills them

- Status: proposed, 13-12-2026; decisions 1 to 7, 9, 15, 19 and 20 built in core (roles, groups, assignments, modes, approvals, the MCP server with role tokens, secret URLs and OAuth, proposals); decision 10 for OAuth connections (15-minute access tokens, rotating refresh tokens). Implementation note on decision 3: connecting a service (decision 9) makes the entity, its assignment and its credential in one step by a person in a fresh browser session; that is the one case where the person who creates an entity also assigns it, because no role or agent can do it
- Changed by: [ADR 0028](0028-who-roles-connections.md), decisions 1, 2, 3, 4, 9, 15 and 19; not built yet
- Builds on: [ADR 0001](0001-mvd-monorepo.md) decisions 4, 5 and 8 and the migration gate,
  [ADR 0002](0002-connections.md)
- Nederlands: [0003-roles-and-entities.nl.md](0003-roles-and-entities.nl.md)

## Context

Today an agent is one principal with its own tokens and grants. In practice a name such as
"director" or "finance" is a job in the estate, not a program: the job can be done by one AI
service today and another tomorrow, or by two at once, while its rights stay the same.
When the rights hang on the program, moving the job to another provider means rebuilding the
rights, and taking it away means finding every token. The maintainer wants to hand a job to
an AI service (any provider) or a person, and take it back, in one place, with clear levels
of access to management and to information. The hub and MVD are where that is managed.

## Decision

1. **Four things, kept apart.**
   - A **role** is a named job in the estate (for example `director`, `finance`,
     `assistant`). It has a description, an owner (the maintainer) and grants, like any
     principal in ADR 0001 decision 5: role templates and single actions, each with an
     optional scope. A role has no credentials and never signs in. Roles and entities are
     principals of different kinds with separate names (`role:director`,
     `agent:service-a`).
   - An **entity** is an account or a token, with roles hung on it: a person, an AI service
     such as a hosted assistant or a local model, or a service. An entity has its own identity and its own way to sign in (a passkey for
     a person, a token or OAuth client for a service; how a service reaches MVD is a
     connection under ADR 0002). An AI entity has no rights of its own beyond reading its own
     profile. A person keeps their own grants. Services that are not filling a role, such as
     `mvd-agent` on a machine, stay principals with their own narrow grants as today.
   - A **group** is a named set of entities (for example "household" or "operations
     agents"). A group can get grants and can be assigned roles; they apply to every member,
     each use audited per member. Groups never contain groups; to bundle groups there is a
     separate kind, the **umbrella group**, whose members are groups and which is never itself
     a member, so nesting stays one level deep. A group never signs in.
   - An **assignment** links one entity or group to one role, optionally until a stated
     time, always with all of the role's grants; a smaller need gets its own smaller role. It
     is the only thing that gives an entity the rights of a role.
   Access to a resource can thus be given to a role, a group or an entity. An entity can be
   a member of groups and can hold roles through assignments.
2. **A session acts as one role, or as itself.** Acting as itself, an entity has its own
   grants plus those of its groups; acting as a role (its own or one assigned to one of its
   groups), it has only the role's grants, and nothing of its own. A token issued to an entity is bound to one
   assignment, so it carries exactly one role and can be narrowed further (ADR 0001 restricted
   tokens), never widened; a request that names another role is refused and audited.
   *Amended 21-12-2026 (plan step 0c, ADR 0011):* the token also acts as every other role its
   entity fills directly (not through a group), rights added up; each such role ends with its
   own assignment and the token ends with its own. A signed agent token names one role and
   uses that role's rights only. A person
   acts either as themselves or as one chosen role per session, never as both at once. Rights
   held through an assignment are used, never granted onward to anyone; the only ways a
   role hands anything out are a delegation rule (decision 16) and a requestable right
   (decision 17), where the authority is the maintainer's, not the role's.
3. **Assign and revoke in one place.** Creating, changing or ending an assignment, and adding a member to
   a group, is a `risky` action. An assignment or a group membership counts as a grant of the role's or group's rights: the
   person who makes it must hold every grant of that role or group at the same or a wider scope, and is never the
   assignee or the one who created the assignee (except within a delegation rule, decision
   16). Moving a role to another provider is: assign
   the new entity, check, end the old assignment; the role's grants, history and audit stay.
4. **Revocation is complete.** Ending an assignment, disabling the role or the entity, or
   removing a grant from the role stops, at the next request: every credential bound to that
   assignment (including refresh credentials and open MCP sessions), its pending approvals and
   queued orders, and the ADR 0002 consents obtained through it. Credentials that were
   exported to that entity under ADR 0002 are listed for rotation. Disabling a role stops all
   its entities at once.
5. **Several entities can fill one role.** Each assignment is separate and audited on its own,
   so the audit shows which entity did what (`role:director via agent:service-a`, with the
   session). Ending one assignment leaves the others. Consents under ADR 0002 belong to one
   assignment, not to the role as a whole.
6. **Access levels are grants on the role, each with a mode.** What a role may see and manage
   is expressed with the existing model: actions with risk levels `read`, `write` and
   `risky`, role templates and scopes. Management actions on machines (the safe action path
   of the per-machine agent) are registered actions like any other, so a role gets them by
   grant, optionally scoped to one machine. Each grant of a `write` or `risky` action carries
   one of three modes, set by the maintainer per role, action and scope:
   - `free`: allowed and audited;
   - `report`: allowed, audited, and reported to the maintainer afterwards; MVD builds the
     report from the audit log, and refuses the action when the report cannot be queued;
   - `approve`: each use waits for a person's approval (decision 7).
   When several grants cover one action, the strictest mode wins; a restricted token can make
   a mode stricter, never looser. Changing assignments, groups, grants or modes, granting
   consents and exporting a secret go to a person, unless a delegation rule (decision 16)
   allows that change for the role. So a trusted role can
   work without interruptions where the maintainer chooses that, and asks only where the
   maintainer wants to be asked.
7. **An approval covers one request.** An approval names the action, a digest of the exact
   parameters, the scope, the role, the entity and the assignment. It is single use, expires,
   and is consumed in the same transaction as the action. MVD shows the approver the real
   parameters it will run, never an agent's description of them. The approver is a person
   who holds the action, signs in with a passkey, and did not ask for it.
8. **A role cannot widen itself.** Nobody grants to themselves (ADR 0001); no entity can create
   or change an assignment, grant or mode for a role it acts as, or edit the rules that role
   is served. Text from an agent, a message, a manifest or a served page never assigns a role
   or grants anything (ADR 0001 decision 8, ADR 0002 decision 5).
9. **The role's home is the MVD MCP server.** Assigning a role to an AI service means giving
   that entity access to the MVD MCP server as that role. Through it the entity finds what the
   role needs and nothing more: the tools for the actions its grants allow, the house rules
   and handbook pages for that role, its briefing and context, open work, and the state of its
   pending approvals (which it can never give). Every call is checked against the grants, not
   only the tool list. An MCP connection is an entity, set up in one of three ways: (a) OAuth,
   where the maintainer signs in while connecting and picks the role the connection gets;
   (b) a token entered when connecting, hung on a role and shown once; (c) a secret URL
   hung on a role, for clients that take only a URL. A secret URL is a bearer credential:
   it is kept out of logs, can be revoked and replaced at any time, and is only offered
   where the client supports nothing better. The provider only needs to speak MCP.
10. **Credentials are short-lived; hosts never get them.** The key or link of decision 9 only
    lets the entity obtain short-lived credentials for its assignment (minutes, not days),
    renewed while the assignment is active. A machine or service that carries out an action
    for a role (for example the per-machine agent) never receives the entity's credential:
    MVD sends it a single-use order bound to that host, the action, the parameter digest and
    an expiry. The host checks the order live with MVD using its own read-only token, does not
    cache the answer, and refuses when it cannot check.
11. **The whole access ladder is grantable per role.** Every kind of access in the estate is
    a registered action that a role can get by grant, on any machine or object, each with its
    own scope and mode (decision 6). For machines the ladder is, from low to high, with the machine's node in
    the resource tree (decision 12) as scope:
    - `system.machine.read`: status, logs and inventory;
    - `system.machine.files`: read and write in listed folders;
    - `system.machine.actions`: allowlisted management actions;
    - `system.machine.ssh`: a shell as the role's own user, only through the tunnel module;
    - `system.machine.sudo` and `system.machine.root`: elevated rights.
    Beyond machines the same holds for keys and secrets (`security.secret.use` with scope
    `secret:<path>`: used on the role's behalf, not handed out; ADR 0002), for services
    (their own actions) and for domains and routes (`system.domain.*`, `system.route.*`).
    Everything from `system.machine.files` up is `risky` and granted by exact name. When the
    maintainer grants such a right to a role, it works through the same MCP server without
    further steps; for machines it is carried by the per-machine agent and its tunnel
    module, which turns the grants into the machine's own accounts, sudo rules and folder
    permissions. SSH keys and passwords stay in the security domain: MVD opens a session on
    the role's behalf (ADR 0002 decision 4, MVD acts as the caller) and the entity never
    receives them. Every shell session is audited with the role, entity, machine, level, start,
    end and the commands sent. Ending the grant or the assignment closes open sessions and
    removes the rights on the machine at its next sync.
12. **One tree of resources per estate.** MVD keeps one hierarchy of what exists in an estate: networks,
    machines, the services on them, and next to them domains, routes and secret folders (the
    tree the monitoring registry already uses for network, machine and service). Scopes are
    paths in that tree (`resource:home-net/server-a/service-x`), so a grant on a node covers
    everything below it, and the role page shows per node which access a role has, inherited
    or direct. Adding a machine or service to the tree makes it grantable at once; removing it
    ends the grants on it. The root of the tree is the estate, so one installation can later
    serve several estates or households, each with its own tree, roles and groups. A `risky`
    action still needs its exact name, whatever the scope.
13. **Hub and MVD share one model.** The hub's identities (people, agents and their profiles)
    map to entities and roles under the migration gate: an existing agent identity becomes a
    role, with one assignment per known token holder. Imported tokens keep their expiry,
    restriction and reach, act as their one role with mode `free` for what they can do today,
    and gain nothing new (no new MCP reach) until the maintainer reassigns them. Until the hub
    moves into MVD, the hub manages access to the hub and MVD manages access to MVD, both with
    these terms, and the UI says that ending an assignment in MVD does not end hub access;
    after the move there is one place.
14. **Everything is audited.** Creating or disabling a role, changing its grants or modes,
    creating, using for the first time and ending an assignment, asking for, giving, using and
    expiring an approval, and every order to a host are audit entries. Every action records
    both the role and the entity.

15. **Without the right, propose.** An entity that may not do an action can file a proposal
    for it: the exact action, parameters (with their digest) and scope, plus a reason. A
    proposal is data and grants nothing. It goes to the `concierge` role (filled by a person
    or an AI service like any role), which can approve, reject or pass it to a higher
    decider (the maintainer, or a person the maintainer names per scope). Approving means the
    action runs exactly as proposed, under the authority and mode of the one who approves:
    the concierge can only approve what its own grants allow at that scope, and an action
    whose mode is `approve`, or that changes assignments, groups, grants or modes beyond its
    delegation rules (decision 16), goes to a person. Instead of passing a proposal on, the
    concierge can also answer with another proposal (a different route to the same goal)
    that the proposer or the next decider can take up. A proposal cannot be approved by the entity that filed it, and is audited
    from filing to outcome with the proposer, every decider and the reason given.

16. **Everything is configurable through delegation rules.** The maintainer can give a role
    a delegation rule: within a stated ceiling the role may itself create entities (for
    example a limited account for one task), add them to groups, assign roles and give
    grants, with a mode of its own (`free`, `report` or `approve`). A ceiling names which
    actions, scopes and levels may be handed out (for example "files and allowlisted actions
    on any machine under this network, never `sudo` or `root`"), for how long at most, and
    whether it must be tied to a task, after which it ends by itself. Everything above the
    ceiling goes to the maintainer as a proposal, or the role proposes another route. A
    delegation rule never lets a role hand out more than it holds, give anything to itself
    or to a role it fills, or change its own delegation rules. Delegation rules are set and
    changed only by the maintainer with a passkey, and without one the default stays: such
    changes go to a person.
    How it is checked: a delegation rule is itself a grant by the maintainer, checked when it
    is set and again at each use against what the maintainer holds then. Whatever a role hands
    out under it is recorded as granted by the maintainer through that rule
    (`person:<maintainer> via rule:<id>, acting role:<role>`), so the "nobody grants more than
    they hold" check runs against the maintainer and the rule's ceiling, never against the
    role's own rights. The usual ban on assigning to an entity one created is lifted only for
    entities created under the same rule, which must carry an end (a time or a task). The role
    can still never hand anything to itself, to an entity that fills it, or to its own role or
    groups. Ending or narrowing the rule ends or narrows everything handed out under it.
    Requestable rights (decision 17) are checked the same way: the authority is the
    maintainer's listing, and the concierge only decides that a request fits it.

17. **Rights a role can request.** Besides what a role holds, the maintainer can list rights
    the role may request when needed, as part of the role (for example "`system.machine.root`
    on the servers it manages, for one task, at most four hours"). Such a request goes to the
    concierge or straight to the task, as the maintainer set it: the concierge (or, where
    set, MVD itself) checks that it fits the listed right and the task, and then the right is
    given for that task and time only and ends by itself. Because the maintainer decided it in
    advance, the concierge does not need to hold the right itself; it only checks the fit and
    can refuse or pass the request to the maintainer. Every request, decision, use and end is
    audited.

18. **The concierge can act for the maintainer.** When the maintainer, signed in, gives the
    concierge an instruction in MVD itself (its chat or an approval screen), the concierge
    may carry out that instruction with the maintainer's rights, for that request only. It
    is audited as `role:concierge on behalf of person:<maintainer>` with the instruction.
    An action whose mode is `approve` still shows the exact action for the maintainer's
    passkey. An instruction that arrives any other way (a relayed message, a mail, a page,
    another agent) is not the maintainer's and counts only as a proposal.

19. **A role is named after its job; people see one agent.** A role's name says what is done
    (`finance`, `devops`), never who does it. A role can have one alias, a second name it answers
    to, for example that of the agent that fills it; names and aliases share one space. Renaming
    keeps the role's id, grants, assignments and keys. An entity can be marked as a connection of
    an agent: it keeps its own credential, roles and place in the audit (decisions 5 and 9), but
    where people see or choose who does something, the agent stands there once. Both are about
    names: neither gives, widens or passes on a right.

20. **People read a display name; everything else keeps the name.** An agent and a role can have
    one display name (`Finance`, `Agent A`), which pages show in lists, tasks and the log. Keys,
    scopes, machine policies and the audit record keep the name, and nothing is found by a display
    name. An agent is never shown under what another agent or a person is called, a role never
    under what another role or a person is called, and neither under words the pages use for
    something else, so nobody is taken for someone else; capitals, accents, spaces,
    punctuation and look-alikes make no difference. An agent and a role may read the same, as when the one fills
    the other. Only a person sets it, in a strong sign-in and with the right to manage agents or
    roles, and nobody does it for a role they fill.

## What this ADR does not decide yet

- The storage and API of roles, assignments and approvals, the exact credential lifetime,
  and how the UI shows them (a role page with its entities, grants and last use).
- The list of management actions, their risk levels and default modes for the director role;
  that comes from the design of the safe action path and uses these roles, not sessions or
  keys. Until MVD has roles, that design keeps today's tokens as the role credential.

## Consequences

- Switching an AI provider for a job no longer touches rights; only the assignment changes.
- Core needs a principal kind for roles, tables for assignments and approvals, and a check
  that resolves "entity acting as role" before the permission check; `holds()` must ignore
  rights held through an assignment (delegation rules and requestable rights are checked
  against the maintainer, decision 16), and the audit entity gains the role.
- The hub's agent identities need a mapping in its migration plan, so existing tokens and
  addresses stay valid.
- A leaked entity token is limited to one assignment and is stopped by ending it, without
  touching the role or its other entities.
