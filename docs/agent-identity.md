# Agents prove who they are to estate services

An agent (an AI service or a program) that acts for the estate proves itself to another
service with a short token from MVD ([ADR 0007](adr/0007-agent-identity.md)). The token names
the role the agent acts as and the entity that actually acts, for exactly one audience, and
lasts five minutes. This page covers step 1: the token exchange and checking a token.
Introspection for risky steps, key-bound tokens (DPoP) and identity cards come later.

## Getting a token

The agent sends its own MVD credential (a role token `mvd_...`, or an OAuth access token
`mvda_...` of the MCP server) to the OpenID Connect token endpoint with the token exchange
grant (RFC 8693). It sends no client id or client secret: the credential is its proof.

```bash
curl -s https://mvd.example.test/oidc/token \
  --data-urlencode grant_type=urn:ietf:params:oauth:grant-type:token-exchange \
  --data-urlencode subject_token="$MVD_TOKEN" \
  --data-urlencode subject_token_type=urn:ietf:params:oauth:token-type:access_token \
  --data-urlencode audience=service:svc
```

- `audience`: `service:<name>` for a registered service, or `role:<name>` for another role
  (an agent asking another agent).
- The answer holds `access_token`, `token_type` `Bearer`, `expires_in` 300 and
  `issued_token_type`.
- MVD checks at every exchange that the credential is valid, belongs to an active agent
  (people sign in with OpenID Connect instead), that the audience exists and is enabled, and
  that the agent (as its role) holds `core.service.use` on `service:<name>` or `role:<name>`.
  The exchange is audited as `core.service.use` on that audience. A refusal says only
  `invalid_target` (audience) or `invalid_grant` (credential).
- Give a role access to a service by granting the role `core.service.use` with that scope on
  the Roles page.

## Checking a token

A service checks a token itself, without asking MVD:

1. Fetch the key set from `/oidc/jwks` (keep it at most 5 minutes; fetch again for an unknown
   `kid`).
2. The header has `alg` `EdDSA` and `typ` `at+jwt`; the signature verifies with the key whose
   `kid` matches.
3. `iss` is the MVD address, `aud` is this service's own audience (`service:<name>`), and
   `exp` lies in the future.

The claims:

| Claim | Meaning |
| --- | --- |
| `sub` | The role (or the agent itself when it acts as itself), as an id for this audience only |
| `act.sub`, `act.name` | The entity that acts for the role; absent when the agent acts as itself |
| `client_id` | The same id as `act.sub` (or `sub`) |
| `mvd_role` | The role's name |
| `mvd_assignment` | The assignment, as an id for this audience only |
| `name` | A readable name, for example `director (service-a)` |
| `iat`, `exp`, `jti` | Issue time, expiry (5 minutes later) and a random id |

Ids are pairwise: the same role has another `sub` at another service, so services cannot link
their records. They stay the same for one service. MVD's internal ids never appear.

A token says who is asking, not what to do: the service decides with its own rights what the
role may do there, and text in a request never grants authority.

## Revoking

Ending the assignment, disabling the role, the entity, the service or the audience role, or
removing the grant stops new tokens at once. Tokens already issued run out within five
minutes.
