# ADR 0003: Roles are separate from the AI service or person that fills them

- Status: proposed, 13-12-2026 (design only; nothing is built from this ADR yet)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) decisions 4, 5 and 8 and the migration gate,
  [ADR 0002](0002-connections.md)
- Nederlands: [0003-roles-and-actors.nl.md](0003-roles-and-actors.nl.md)

## Context

Today an agent is one principal with its own tokens and grants. In practice a name such as
"director" or "finance" is a job in the estate, not a program: the job can be done by one AI
service today and another tomorrow, or by two at once, while its rights stay the same.
When the rights hang on the program, moving the job to another provider means rebuilding the
rights, and taking it away means finding every token. The maintainer wants to hand a job to
an AI service (any provider) or a person, and take it back, in one place, with clear levels
of access to management and to information. The hub and MVD are where that is managed.

## Decision

1. **Three things, kept apart.**
   - A **role** is a named job in the estate (for example `director`, `finance`,
     `assistant`). It has a description, an owner (the maintainer) and grants, like any
     principal in ADR 0001 decision 5: role templates and single actions, each with an
     optional scope. A role has no credentials and never signs in.
   - An **actor** is who fills a role: a person, or an AI service such as a hosted assistant
     or a local model. An actor has its own identity and its own way to sign in (a passkey for
     a person, a token or OAuth client for a service; how a service reaches MVD is a
     connection under ADR 0002). An actor has no rights of its own beyond reading its own
     profile.
   - An **assignment** links one actor to one role, optionally until a stated time. It is
     the only thing that gives an actor the rights of a role.
2. **A session acts as one role.** A request from an AI actor names the role it acts as; MVD
   checks that an active assignment exists and then checks the action against that role's
   grants. A token issued to an actor is bound to one assignment, so it carries exactly one
   role and can be narrowed further (ADR 0001 restricted tokens), never widened. A person
   keeps their own grants and also holds the roles assigned to them.
3. **Assign and revoke in one place.** Creating, changing or ending an assignment is a
   `risky` action of the maintainer (or of a person the maintainer granted it by exact name).
   Ending an assignment stops every token bound to it at the next request, with a clear
   reason. Disabling a role stops all its actors at once. Moving a role to another provider
   is: assign the new actor, check, end the old assignment. The role's grants, history and
   audit stay where they are.
4. **Several actors can fill one role.** Each assignment is separate and audited on its own,
   so the audit shows which actor did what (`role:director via agent:service-a`, with the
   session). Ending one assignment leaves the others.
5. **Access levels are grants on the role.** What a role may see and manage is expressed with
   the existing model: actions with risk levels `read`, `write` and `risky`, role templates
   (viewer, operator, admin per domain) and scopes. Management actions on machines (the safe
   action path of the per-machine agent) are registered actions like any other, so a role
   gets them by grant, optionally scoped to one machine. Each grant of a `write` or `risky`
   action carries one of three modes, set by the maintainer per role, action and scope:
   - `free`: allowed and audited;
   - `report`: allowed, audited, and reported to the maintainer afterwards;
   - `approve`: each use waits for a person's approval, given with a passkey in MVD.
   So a trusted role can work without interruptions where the maintainer chooses that, and
   asks only where the maintainer wants to be asked.
6. **A role cannot widen itself.** Nobody grants to themselves (ADR 0001); in addition, no
   actor can create or change an assignment for a role it acts as, or grant rights to a role
   it fills. Text from an agent, a message or a manifest never assigns a role (ADR 0001
   decision 8, ADR 0002 decision 5).
7. **Hub and MVD share one model.** The hub's identities (people, agents and their profiles)
   map to actors and roles: an existing agent identity in the hub becomes a role with one
   assignment to the actor that holds its tokens today, so those tokens keep working
   (migration gate). Until the hub moves into MVD, the hub manages access to the hub and MVD
   manages access to MVD, both with these terms; after the move there is one place.
8. **Everything is audited.** Creating or disabling a role, changing its grants, and creating,
   using for the first time, and ending an assignment are audit entries. Every action records
   both the role and the actor.
9. **The role's home is the MVD MCP server.** Assigning a role to an AI service means giving
   that actor access to the MVD MCP server as that role (an OAuth client or token bound to
   the assignment). Through it the actor finds everything the role needs and nothing more:
   the tools for the actions its grants allow, the house rules and handbook pages for that
   role, its briefing and context, open work and pending approvals. No separate setup per
   provider is needed; the provider only needs to speak MCP.
   For the maintainer this is one step: "give MCP access to role X" creates a key (or an
   OAuth sign-in link) hung on that role, shown once. Underneath it is an actor with one
   assignment, so the key can be revoked on its own, is audited as itself and never outlives
   the role.
10. **Credentials are short-lived and can be verified.** An actor receives a short-lived
    credential for its assignment, renewed while the assignment is active. A machine or
    service that acts on a request (for example the per-machine agent) can check with MVD,
    using its own read-only token, which role and actor a credential belongs to and whether
    an approval for an `approve` action is valid, and must refuse when it cannot check.

## What this ADR does not decide yet

- The storage and API of roles and assignments, and how the UI shows them (a role page with
  its actors, grants and last use).
- The list of management actions, their risk levels and default modes for the director role;
  that comes from the design of the safe action path and uses these roles, not sessions or
  keys. Until MVD has roles, that design keeps today's tokens as the role credential.
- Whether an assignment can be limited to a subset of the role's grants (a "trainee" actor).

## Consequences

- Switching an AI provider for a job no longer touches rights; only the assignment changes.
- Core needs a principal kind for roles and a table for assignments; checks resolve
  "actor acting as role" before the permission check, and the audit actor gains the role.
- The hub's agent identities need a mapping in its migration plan, so existing tokens and
  addresses stay valid.
- A leaked actor token is limited to one assignment and is stopped by ending it, without
  touching the role or its other actors.
