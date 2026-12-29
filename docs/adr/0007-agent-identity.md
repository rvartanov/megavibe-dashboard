# ADR 0007: Agents and roles prove who they are to every estate service

- Status: accepted, 19-12-2026 (maintainer's approval; built in the order below)
- Builds on: [ADR 0003](0003-roles-and-entities.md) (roles, entities, assignments, decisions
  2, 4, 9, 10 and 13), [ADR 0005](0005-single-sign-on.md) (MVD as identity provider for
  people, its keys and its service registry), [ADR 0002](0002-connections.md) (connections)
- Changes: ADR 0005 decision 7 ("agents are unchanged")
- Nederlands: [0007-agent-identity.nl.md](0007-agent-identity.nl.md)

## Context

The maintainer's request: MVD (and the hub, until it moves into MVD) must also be usable to
identify and authenticate an agent or a role.

Today an agent proves itself with a bearer token that each service hands out on its own: the
hub has its own agent tokens, the training apps their own MCP keys, MVD its own role tokens.
A service that receives a request knows "this token is valid here", not "this is the role
`director`, filled right now by AI service X". Moving a role to another provider means
replacing tokens in every service, and ending an assignment in MVD does not end the role's
tokens elsewhere (ADR 0003 decision 13 states that gap for the hub). Agents that talk to each
other, through the hub or directly, can only trust a name written in a message, and a message
never grants authority.

ADR 0005 made MVD the identity provider for people and left agents out on purpose. This ADR
closes that gap with the same keys and the same registry.

## Line of thought

The question has three parts, each answered on its own:

1. **Who is it?** In ADR 0003 an agent never acts alone: an *entity* (an AI service, a
   program) acts *as a role* through an *assignment*. A useful proof must carry both, the role
   (what it may do) and the entity (who actually does it, for audit and for revoking a
   leaked credential).
2. **How does a service check it?** Options considered:
   - *Shared or per-service bearer tokens* (today). Simple, but every service keeps its own
     list, revoking means visiting each one, and a token says nothing about the role.
   - *Ask MVD on every request* (token introspection, RFC 7662). Always current, but every
     call to every service depends on MVD being up, and each service needs a secret to ask.
   - *Short-lived signed tokens per service* (JWT access tokens, RFC 9068, obtained by token
     exchange, RFC 8693). The service checks the signature with MVD's public keys, offline;
     the token names its one audience, so it is useless at any other service; it expires in
     minutes, so revoking an assignment takes effect quickly without every service asking.
   - *Mutual TLS or workload identity* (SPIFFE-style certificates per program). Strong, but
     heavy to run for an estate of a few machines, and hosted AI services cannot hold such a
     certificate.
   The third gives the best balance, with introspection kept for risky steps, where a
   minute of delay in revocation is too much.
3. **What if a token is stolen?** A bearer token works for whoever holds it. Binding the
   token to a key that only the agent holds (DPoP, RFC 9449) makes a copied token useless.
   Hosted AI services usually cannot do that yet, so it is required where we run the agent
   ourselves and optional elsewhere, with a shorter lifetime when it is missing.

The same mechanism serves both directions: an agent proving itself to a service, and one
agent proving itself to another (the other agent is then the audience). The hub keeps its own
identities only until it moves; meanwhile it trusts MVD's proofs instead of growing a second
identity store, which ADR 0003 decision 13 rules out.

Standards are moving in this area (an IETF draft on an actor profile for the `act` claim,
April 2026; signed agent cards in the A2A protocol). This design uses only settled RFCs and
keeps the formats replaceable.

## Decision

1. **MVD is the identity provider for agents and roles too.** ADR 0005 decision 7 is
   replaced: agents and AI services get their proofs from MVD, like people get their sign-in.
   The hub, until it moves into MVD, is a relying party that accepts MVD proofs next to its
   own tokens; it does not become a second identity provider.
2. **A proof names the role and the entity.** Every agent token MVD issues says who acts and
   as what: the subject is the role (or the entity itself when it acts as itself, ADR 0003
   decision 2), the actor (`act`, RFC 8693) is the entity, plus the assignment id, the audience
   and an expiry. A service sees a stable per-service id for each (as in ADR 0005 decision 3),
   not MVD's internal principal ids. A display name ("director, via service-a") is included
   for people who read the result.
3. **An agent gets a proof by exchange, per service.** The agent presents its own MVD
   credential (its role token or OAuth access token from ADR 0003 decision 9) at MVD's token
   endpoint and asks for one audience, `service:<name>` or `role:<name>` for another agent.
   MVD checks, live: the assignment is active, the role (or entity) holds `core.service.use`
   on that audience (ADR 0005 decision 3), and the entity is not disabled. The answer is a
   signed access token (RFC 9068 `at+jwt`) for that audience only, valid 5 minutes. It
   says who comes, not what they may do there: the service decides that. The issue is audited (role, entity,
   audience); each use is the service's own business.
4. **Services check offline; risky steps check live.** A service verifies the token with MVD's
   published keys (the key set of ADR 0005 decision 10, cached for at most 5 minutes), the
   audience, the expiry and the type. For an action the service marks as risky, it also asks MVD (introspection, RFC 7662,
   with its own client credential) so a revoked assignment stops at once. A service that cannot
   reach MVD refuses risky steps and accepts other ones until the token expires.
5. **Bound to a key where we can.** Agents we run ourselves (the per-machine agent, agents on
   estate machines, the concierge) hold a private key and use DPoP (RFC 9449): the token is
   bound to that key and a copied token is refused. Hosted AI services that cannot do this get
   unbound tokens with a lifetime of at most 5 minutes, and the role page shows which
   connections are bound and which are not.
6. **Agent to agent.** When one agent asks another (through the hub or directly), it sends a
   proof with the other role as audience. The receiver then knows for certain which role and
   entity asks, and decides with its own grants what to do. Text in a message still never
   grants authority (ADR 0001); a proof only says who is speaking. A proof is not passed on:
   an agent that calls a third party asks MVD for a new token for that audience, with itself
   as actor; chains are not built in this first version.
7. **A role has an identity card.** MVD publishes, for each role, a signed card: name,
   description, how to reach it (hub address, MCP), which proofs it accepts, and its public
   key for bound tokens. The card follows the A2A agent card shape where that is settled.
   Cards are visible to signed-in estate principals only, not to the public, and do not name
   the entity behind a role unless the maintainer turns that on.
8. **People see who spoke.** The hub and MVD show a sender that came with a valid proof as
   "role (entity)" with a quiet verified icon; a sender without one is marked as not verified.
9. **Programs that fill no role use the same path.** A service principal such as `mvd-agent`
   (ADR 0006) proves itself with its own key (`private_key_jwt`) and gets tokens for its own
   narrow grants, never a role's.
10. **Revocation is complete within minutes.** Ending an assignment, disabling a role or an
    entity, or removing `core.service.use` stops new tokens at once, fails introspection at
    once, and leaves at most the remaining lifetime (5 minutes) of tokens already issued.
    In an emergency the maintainer can withdraw MVD's signing key: unlike a routine rotation
    (ADR 0005 decision 10), the old public key leaves the key set at once. Services cache the
    key set for at most 5 minutes, so every token signed with the withdrawn key fails within
    that time, and risky steps fail at once through introspection.
11. **Moving keeps the migration promise.** A service gains MVD proofs next to its own tokens.
    Each existing agent token is mapped to its role and entity once (ADR 0003 decision 13);
    only after the maintainer's go is the old token switched off, service by service.
12. **Keys and encryption.** Same keys and rules as ADR 0005 decision 10: Ed25519 now,
    ML-DSA next to it when JOSE has settled on it; agent keys for DPoP are generated on the
    machine and never leave it.

## What this ADR does not decide yet

- Agents or services outside the estate (other people's agents, other estates). That needs
  federation and its own design.
- Chains of delegation beyond one step (agent A for role X asks agent B, which asks C).
- Which services move first; proposal: the hub, because agent-to-agent traffic runs there.

## Consequences

- An agent has one credential (its MVD connection) instead of one per service; moving a role
  to another provider or ending it is one change in MVD that every service follows.
- Services need a small check: fetch MVD's key set, verify a token, and for risky steps
  introspect. MVD offers this as a short library and a written recipe.
- MVD becomes a dependency for agents' access to other services. Existing tokens work for at
  most 5 minutes when MVD is down; risky steps stop. The emergency door of ADR 0005 decision 9
  is for people, not agents.
- Every proof is audited at issue, so the audit shows which entity, as which role, asked to
  reach which service and when.

## Build order

1. `core`: token exchange at the token endpoint, `at+jwt` access tokens with role, actor and
   audience, roles as audiences, audit. Codex review (security).
2. `core`: introspection for registered services. Codex review.
3. A small verify library and recipe; the hub as first relying party (in the hub repository,
   next to its own tokens).
4. DPoP for agents we run ourselves, starting with `mvd-agent`.
5. Identity cards per role and the verified sender in the hub and MVD.
6. Existing agent tokens mapped and retired, service by service, on the maintainer's go.
