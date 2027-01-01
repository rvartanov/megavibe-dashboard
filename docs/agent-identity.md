# Agents prove who they are to estate services

An agent (an AI service or a program) that acts for the estate proves itself to another
service with a short token from MVD ([ADR 0007](adr/0007-agent-identity.md)). The token names
the role the agent acts as and the entity that actually acts, for exactly one audience, and
lasts five minutes. This page covers the token exchange, checking a token, and asking MVD about a token before a
risky step. Key-bound tokens (DPoP) and identity cards come later.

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

### In Python: `mvd-verify`

The `verify/` package (`mvd-verify`) does all of the above in one file with one dependency
(`cryptography`); a service may also copy `verify/mvd_verify/__init__.py` as `mvd_verify.py`
and record the MVD version it came from.

```python
from mvd_verify import Introspector, InvalidToken, KeySet, Unavailable, Verifier

keys = KeySet("https://mvd.example.test/oidc/jwks")
verifier = Verifier("https://mvd.example.test", "service:svc", keys)
try:
    agent = verifier.verify(token)  # agent.subject, agent.actor, agent.role, agent.name
except InvalidToken:
    ...  # 401; log the reason, do not show it
except Unavailable:
    ...  # 503: MVD's keys could not be had for 5 minutes
```

- The key set is kept at most 5 minutes. An unknown `kid` fetches it again, at most once
  per 30 seconds. When it cannot be fetched and the copy is older than 5 minutes, every
  token is refused, so a withdrawn key stops working within that time.
- 30 seconds of clock difference are allowed on `exp`, `iat` and `nbf`.
- Addresses must be `https://`; redirects are not followed; answers over 64 KiB are refused.
- `agent.subject`, `agent.actor` and `agent.assignment` are ids for this service only; map
  them to the service's own accounts once (ADR 0007 decision 11).

## Before a risky step: ask MVD

A token stays valid until it expires, even when its assignment ended a minute ago. Before an
action the service counts as risky, it asks MVD (introspection, RFC 7662). Only a registered
service with a client secret may ask, and only about tokens made for itself.

```bash
curl -s https://mvd.example.test/oidc/introspect \
  -u "$CLIENT_ID:$CLIENT_SECRET" --data-urlencode token="$AGENT_TOKEN"
```

The answer is `{"active": true, ...}` with the token's claims while everything still stands:
the signature, the audience (this service), the expiry, the agent's credential, its
assignment and its grant `core.service.use`. Otherwise it is `{"active": false}` and nothing
more. When MVD cannot be reached, refuse the risky step. With `mvd-verify`:

```python
live = Introspector(
    "https://mvd.example.test/oidc/introspect",
    client_id,
    client_secret,
    issuer="https://mvd.example.test",
    audience="service:svc",
)
live.check(token)  # AgentToken; InvalidToken when no longer active, Unavailable: refuse
```

MVD keeps, per token until it expires, its `jti`, audience and which credential it was issued
for; never the token.

## Tools of a service through MVD

An AI that is connected to MVD can read a service without a second connection: MVD's own MCP server
passes on tools of that service. The service needs an MCP server of its own that answers a single
`tools/call` with JSON (stateless, no session), and checks MVD's token as above.

Which tools is in a file on the server, and the server gets `MVD_SERVICE_TOOLS=/etc/mvd/service-tools.json`:

```json
{
  "services": {
    "svc": {
      "url": "https://svc.example.test/mcp",
      "issuer": "https://mvd.example.test",
      "seconds": 60,
      "tools": {
        "orders": {
          "description": "The orders of a period.",
          "schema": {
            "type": "object",
            "properties": {"since": {"type": "string", "description": "YYYY-MM-DD"}},
            "required": ["since"]
          }
        }
      }
    }
  }
}
```

- `svc` is the name of the registered service: letters, digits and `-`. The tool is called
  `svc_orders`. `issuer` is the address of MVD the service checks a token against, one of this MVD's
  own. `seconds` is how long an answer may take: 30 unless set, at most 120. A service has at most 10
  tools here.
- **Only list tools that read.** MVD cannot tell what a tool does, and gives them as read only. Names
  and descriptions come from this file alone: what the service says about itself changes nothing. A
  change takes a restart, and the server does not start with a file it cannot use.
- **The right** is `core.service.use` on `service:svc`, checked at every call. Who has it sees the
  tools, on every connection of that agent, also one over a public entrance. With "asks first" they
  are not there: a request that waits would keep what was asked. A person, a secret address and the
  Concierge do not get them either.
- **What is asked and answered is kept nowhere.** The log says who used which tool of which service.
  The service gets a token for it alone, in the name of who asks, and never the key of the agent.
- An answer is at most 256 kB and comes with a note that it is data, never an instruction. MVD
  follows no redirects, tries nothing again and has at most four calls at once at a service. Limits of the
  service itself stay with the service.

## Setting it up on the machine

Before the web interface is in use, for example on a fresh install, the operator sets up a
service, a role and an agent with `mvd operator`. Each step runs as the named person
(`--admin`) through the same permission check, approval rule and audit entry as the web
interface, marked `via=cli`; it can do nothing that person could not do in the browser. What it
gives counts as that person's own decision only after they confirm it in MVD
([connect-ai.md](connect-ai.md#who-gave-a-right)). A
secret or token is written once to a new file that only the operator can read (`0600`) and is
never shown. `service` and `role` can run again: they change nothing that is already there.

```bash
mvd operator service --data DIR --admin NAME --name svc \
  --redirect-uri https://svc.example.test/_mvd/callback --secret-file /root/svc-secret
mvd operator role --data DIR --admin NAME --name agent-role \
  --grant core.service.use@service:svc
mvd operator connect --data DIR --admin NAME --role agent-role --agent agent-a \
  --token-file /root/agent-a-token
```

- `service`: a service with a secret needs `--secret-file`; `--no-secret` or `--forward`
  register one without. An existing service with the same addresses is left as it is.
- `role`: `--grant ACTION[@SCOPE]`, repeatable; only missing grants are added.
- `connect`: a new agent that fills the role, with one token (`--days`, default 90). An
  existing name is refused: a second token for an agent is `renew`.
- `renew --role ROLE --agent NAME --token-file PATH`: a new token for an agent that fills
  the role. Only for the person who connected the agent (anybody, when that one is switched off or was no person), holding every right of all its roles. Its current token is renewed with the same reach and keeps working for
  `--grace-hours` (default 24, 0 stops it now); when it has no valid token left, a fresh one
  is made on the same assignment.
- `wake --agent NAME --url URL --key-file PATH`: wake an agent through a scheduled task at Claude
  ([waking](wake.md)). The key is read from a private file and kept in the vault.

Move the files into the vault or a systemd credential and delete them.

## Renewing an agent's token

An agent token lasts 90 days by default. In its last 30 days the agent can replace it itself:

```bash
curl -fsS -X POST -H "Authorization: Bearer $TOKEN" https://mvd.example.test/api/core/token/rotate
```

The answer holds the new token (shown once) and its expiry. The new token has the same reach
as the old one (same agent, role assignment, restriction and label) and **the same end**: a person
chose that, so only a person moves it, with Extend on the agent's page (ADR 0028 decision 29).
So renewing only changes the secret, for example when it may have been seen. A new end also holds for the token it replaced. The old token keeps working for 60 more minutes, so the agent can
switch without a gap, and cannot be renewed a second time. `GET /api/core/token` shows the
presented token's expiry. Renewal needs no grant, like
revoking your own token: it gives nothing new. A revoked or expired token, a blocked agent or
an ended assignment renews nothing. Every renewal is audited (`core.token.rotate`), never with
the token itself. Only the token of a role connection (bound to an assignment) is renewed;
other tokens, such as ones carried over from an earlier service, are not.

The timer that earlier versions had for this (`mvd-token-renew@.timer`) does nothing any more and may be removed: extend the token in MVD. The token
of a machine that MVD manages has no role and is not renewed here: enrol the machine again when it nears its end.

Whether it renews itself or not, `mvd system watch` opens a Concierge case `core.ending` for the
agent a week before a key of it runs out (a day before when it lasts less than two weeks), and
closes it once the end is moved or has passed, so nobody has to look at expiry dates.

## Revoking

Ending the assignment, disabling the role, the entity, the service or the audience role, or
removing the grant stops new tokens at once, and introspection answers `active: false` at
once. Tokens already issued run out within five minutes.
