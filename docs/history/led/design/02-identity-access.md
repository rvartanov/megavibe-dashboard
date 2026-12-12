# 02 Identity and access

[Back to the design index](README.md)

LED is the only place where people and agents prove who they are. The separate logins of Laddy and Secrets Service disappear. LED does not depend on an external sign-in service.

## Who can act

| Kind | Example | How it proves itself |
|---|---|---|
| Person | The owner; later a household member or colleague | Password plus passkey, in a browser session |
| Agent | A coding agent, an estate manager bot, a coach bot | An agent token, bound to one registered agent |
| Service | A collector on another host, a backup job that reports its result | A service token with one narrow scope |
| Concierge | LED's own AI | An agent token like any other, issued and limited by the owner |

An agent is a registered identity that can outlive any model, provider or session. A session, a chat window or a model name is never an identity. Nothing is trusted because a message says who sent it.

Roles for people: **owner** (everything, including people and policy, except other people's Memory spaces: see [15](15-safeguards.md#1-three-things-that-were-mixed-up)), **operator** (daily work, no people or policy changes), **viewer** (read only, no secrets). The first release has one owner; the data model has the roles from the start.

## Sign-in for people

- First run: a one-time setup code, delivered on the machine itself, creates the owner. It expires.
- Password: 16 characters or more, stored with a memory-hard hash.
- **Passkey** (WebAuthn): required for the owner, registered during setup; a second passkey on another device is asked for and can be added later. A time-based code is offered only as an extra way in for ordinary sign-in, never as a replacement for the passkey in confirmations.
- **Lost device**: recovery never goes through the web. On the machine itself, `led recover` (run as a local administrator) issues a one-time code that lets the owner sign in once and register a new passkey. It revokes all sessions, is written to the audit log and is announced through every notification channel. Printed recovery codes do the same without shell access; using one has the same effects. Vault confirmations stay locked until a passkey is enrolled with the vault worker again.
- Sessions live on the server. The cookie is host-bound, Secure and HttpOnly. A session is bound to the exact origin, ends after 12 hours or 1 hour idle (adjustable), and ends at once when credentials change.
- Every state-changing request checks the exact origin and a form token.
- Failed sign-ins are limited per device address, so a local process cannot lock the owner out by guessing (a weakness of today's vault).
- Trust in a private-network front end follows today's strict rules from both tools: loopback peer only, exact host, HTTPS, one forwarded address that is on the device allow-list and inside the private network's range, and public-tunnel requests refused.

## Fresh confirmation for sensitive acts

Some acts need the person to confirm again, right then, with a passkey.

| Act | Who issues and verifies the challenge |
|---|---|
| Reveal or edit a secret value | The vault worker |
| Issue a vault token that reaches all folders | The vault worker |
| Publish a route to the public internet | The proxy worker |
| Change the destination a credential may be sent to | The vault worker |
| Add or remove a person, passkey or role | The gateway |
| Let the Concierge act on its own for an action class | The gateway |
| Restore a backup, rotate the vault key | The worker concerned |

How it works:

- **One confirmation, one act.** The worker builds a challenge from a single-use nonce and a digest of the exact act: action, target, parameters, the revision of the object, the person, and an expiry of two minutes. The passkey signs that challenge. The worker verifies the signature against the passkey it enrolled itself, checks the digest against what it is about to do, and uses the nonce once. There is no "confirmed for five minutes" window.
- **Enrolment with a worker** is itself a confirmed act: a new passkey is accepted by a worker only when signed for by an already enrolled passkey, or through the local recovery path.
- **What this does and does not protect.** A taken-over gateway cannot read secrets at rest, cannot mint or widen a vault grant, cannot replay a vault token (it never sees one), and cannot make a worker act without a fresh signature over the exact act. A passkey cannot show the owner what is being signed, and the confirmation page is served from the same site. An attacker who controls the gateway while the owner is actively confirming something could therefore show one act and ask a signature for another of the same kind. LED limits that (the vault and proxy pages that ask for a confirmation are served by the worker itself, with the act in plain words; every confirmed act is announced to the owner through a notification channel within a minute), and says plainly that it does not remove it.

## Tokens

One token family replaces Laddy's password file, Secrets Service's agent and admin tokens, and the Hub's planned client credentials.

- Format: `led_` plus a kind letter plus 43 random characters. Shown once. Stored only as a hash. Each stored row carries a keyed checksum, so editing the database cannot widen a grant.
- Kinds: **agent** (bound to one agent), **service** (bound to one adapter or job), **personal** (acts for a person from a script, with a subset of that person's rights and never the acts that need fresh confirmation).
- Every token has a label, an issuer, a creation time and an expiry. The interface defaults to 24 hours for task tokens and 90 days for standing integrations. "No expiry" is possible only for the owner, is shown with a warning, and appears in the weekly access review.
- A token can create narrower tokens only if it holds `tokens:delegate`, never wider than itself, never outliving itself. Revoking a token revokes everything it issued.
- **Vault tokens are a separate kind (`led_v…`), issued, stored and checked by the vault worker alone**, and used only on the vault's own listener. Their issuer chain lives in the vault, so revoking one with all its children is a single vault transaction. Gateway tokens cannot reach the vault and vault tokens cannot reach the gateway. An agent that needs both holds two tokens.
- **Revocation across processes** uses epochs, not hope. Each agent identity has an authorization epoch in the gateway. Disabling an agent raises the epoch, and the gateway tells every worker and waits for each acknowledgement. Until a worker has acknowledged, the interface shows the revocation as "in progress" for that worker; a worker that cannot be reached refuses that agent's operations when it comes back, because it asks for the current epoch at start and at a short interval, and refuses to act for any agent when it cannot get an answer.
- Existing `sas_` tokens of an adopted vault keep working on the old two endpoints until they expire or are revoked. They cannot be extended.

### Scopes

Scopes are `module:action[:object]`. The object narrows the reach.

| Scope | Allows |
|---|---|
| `estate:read` | Resources, observations, incidents, time series |
| `estate:observe:<source>` | Push observations for one named source, for the resources that source is registered for |
| `reception:read`, `reception:ask` | Read own items; ask the owner a question or request an approval |
| `signals:raise:<source>`, `signals:work` | Raise signals for one registered source; acknowledge and annotate signals addressed to the holder ([13](13-signals.md)) |
| `hub:read`, `hub:post`, `hub:task:create`, `hub:task:work` | Threads the agent belongs to; posting; creating tasks; claiming and reporting on tasks assigned to it |
| `routes:read`, `routes:preview` | Read routes; build a preview. Applying is a person's act |
| `actions:run:<action>` | Request one named action of class low or medium within policy. There is no wildcard, and high-class actions cannot be requested with any token |
| `concierge:chat` | Talk to the Concierge through the API |
| `tokens:delegate`, `audit:read` | As named |

Vault grants, carried by vault tokens only:

| Grant | Allows |
|---|---|
| `read:<folder>`, `write:<folder>` | One exact folder. Not its subfolders |
| `use:<consumer>` | Ask one registered consumer to use its secret, without receiving it ([03](03-modules.md#using-a-secret-without-seeing-it)) |
| `read:*` | All folders, also future ones. Needs a passkey confirmation to issue |

There is no scope for adding people, changing policy, revealing a value in the interface, or publishing a public route. Those belong to signed-in people only.

## Approvals

When policy says an act needs a person, the requester gets "approval required" and an item appears in Reception.

- The approval covers an exact digest of the act: what, on which object, with which limits, until when. Any change to those voids it.
- An agent can ask for approval and can never give it. Approval is separated by **channel**, not by person: a request that arrived through any token (also the owner's personal token) is approved only in a signed-in browser session, with a passkey confirmation for medium and high acts. So a single owner can approve what their own script asked for, and a stolen token still cannot approve itself.
- Approvals expire. A late answer to an expired or cancelled request does nothing.
- The approval screen shows the act in plain words, the preview or diff, who asks, and what undo looks like.

## Policy

One policy function answers every request: who is asking, through which channel, with which scopes, for which action on which object, at what risk class, and whether a confirmation or approval is present. The interface, the API, the MCP server and the Concierge all call it.

Risk classes: **read**; **low** (reversible, local, no exposure); **medium** (interrupts something or changes configuration); **high** (exposes, deletes, spends, or touches access).

The whole rule set is one table. The checks in the code and the permission tests are generated from it, so the document, the code and the tests cannot drift apart.

| Action class | Person in a browser | Personal token | Agent or service token | Concierge |
|---|---|---|---|---|
| Read | Yes, by role | Yes, by scope | Yes, by scope | Yes, by scope |
| Draft (a needs-you item, a task not yet sent, a route preview, a proposal) | Yes | Yes, by scope | Yes, by scope | From mode "Propose" |
| Low | Yes | By scope; else approval | By scope, if the owner granted that action to that agent; else approval | Only in mode "Autonomous", only actions on its list; else it becomes a proposal |
| Medium | Yes | Approval in a browser | Approval in a browser | Proposal, then approval in a browser |
| Raise a signal | Yes | By scope | By scope, only about things its source is registered for, severity capped | By scope, capped |
| Acknowledge or annotate a signal | Yes | By scope | Only signals addressed to it | Never (it may add a note) |
| High | Yes, with passkey confirmation | Never | Never | Never |
| People, roles, policy, passkeys, Concierge mode, approvals themselves | Owner only, with passkey confirmation | Never | Never | Never |

The last two rows cannot be changed by any setting, scope or grant. "Never" means the request is refused, not queued for approval. A draft has no effect outside LED until a person sends or applies it.

## Audit

- One audit log in the gateway, and one in each worker for the acts that worker performs. Records are chained with hashes, and the head of each chain is sent to an outside checkpoint on a schedule ([01](01-architecture.md#storage)), so editing, cutting off the end, and rewriting the whole log are all detectable. `led audit verify` checks chain and checkpoints.
- Recorded: sign-ins and failures, confirmations, token issue and revoke, every permission refusal, every action with its digest and outcome, secret reads and writes by agents (folder and entry reference, never the value), route previews and applies, Concierge proposals and acts, policy changes.
- Not recorded: secret values, message bodies, model prompts. Those have their own stores with their own retention.
- Retention is set by the owner; the default is two years. The Access page shows a weekly review: tokens without expiry, tokens unused for 30 days, agents with wide reach, recent refusals.
