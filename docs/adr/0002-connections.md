# ADR 0002: One way to connect services, and to grant their credentials

- Status: accepted for the first connection only, 22-12-2026: GitHub, as described under
  [First connection: GitHub](#first-connection-github). The rest (manifests, other providers,
  a consent register) stays proposed, 13-12-2026: nothing is built from it yet
- Builds on: [ADR 0001](0001-mvd-monorepo.md), decisions 4, 5, 8 and 9 and the migration gate
- Nederlands: [0002-connections.nl.md](0002-connections.nl.md)

## Context

More and more services and apps need to talk to each other and to outside providers: the hub,
the monitoring checks, a voice relay app, a device bridge for a headset, agents, and later
spaces. Each of them tends to grow its own settings screen, its own key store and its own
sign-in for outside providers. Every copy is another place where a secret can leak, another
place to rotate, and another place with no audit. ADR 0001 already says that there is one
sign-in, one permission model, and that secrets live only in the security domain. What is
missing is one shared answer to "how does a service join MVD, how is a connection to an
outside provider described, and how does a person, agent or service get a token for it".

## Decision

1. **Every service registers with a manifest.** A service or app that works with MVD (a
   domain inside MVD, a program on another machine, or an outside app) describes itself in a
   manifest: a name, a version, what it offers (its actions with risk levels and their input
   and output schemas), what it needs (the connections and actions it wants to use), its
   health endpoint in the shared status shape, and how it is reached. A manifest is data: it
   asks, it never grants. Registering a manifest is itself a risky action of the maintainer;
   a later version of the manifest that asks for more needs the same approval again.
2. **A connection is a record, not a secret.** A connection names a service (a provider or
   one of the registered services), a sign-in type and a reference to a secret: `api_key`,
   `oauth` (client registration, scopes, refresh token), `session` (a sign-in that holds a
   session for a site or app) or `sdk` (a pairing or token that a vendor SDK issues). The
   connection holds no secret value; it holds a reference to an item in the security domain.
   Who owns a connection (a person, an agent, a service, or the installation) is part of the
   record, and so is its scope.
3. **Secrets stay in the security domain.** Secret values are written, read and rotated only
   through security actions, under the envelope encryption of ADR 0001 decision 9. No other
   domain, service or app keeps its own key store; a value is never written to the audit log,
   a log line, an error message, a manifest or the UI after it is entered.
4. **Tokens are handed out through consent.** When a person, an agent or a service needs to
   act through a connection, it asks MVD. The answer is one of three consents:
   - `once`: a single use, for one stated action;
   - `temporary`: until a stated time, at most the length the maintainer allows for that
     connection;
   - `standing`: until revoked, only for services and agents the maintainer trusts for that
     connection, and shown on a list that can be reviewed and revoked at any time.
   A consent names who asks, which connection, which actions or scopes, and how long. MVD
   hands out the narrowest credential it can: a short-lived token derived from the secret
   (an OAuth access token, a scoped API token) rather than the secret itself. Where a provider
   only offers a long-lived key, MVD performs the request on the service's behalf (MVD acts as
   the caller), so every use still passes the consent check and the audit.
   **Exported credentials.** A credential that leaves MVD can be used without asking MVD
   again, so the consent limits, revocation at next use (decision 8) and per-use audit
   (decision 6) cannot be enforced for it. MVD therefore hands a credential out directly only
   when the provider itself enforces a lifetime, a scope and revocation no longer and no wider
   than the consent (for example a short-lived OAuth access token). Handing out a raw
   long-lived key is an export: it needs a `risky` grant of the maintainer, is audited as an
   export (the handover, not later uses), is shown on the connection as exported, and
   revoking it means rotating the key at the provider, which MVD asks for and tracks. Until
   then the key counts as in the hands of the service that received it.
5. **Who may consent.** Granting a consent is an action in the permission model: a person
   consents for their own connections; the maintainer consents for installation and service
   connections. An agent can ask, never consent. Text from an agent, a message or a manifest
   never counts as consent (ADR 0001 decision 8).
6. **Everything is audited.** Registering a manifest, creating or changing a connection,
   entering or rotating a secret, asking, granting, refusing, using and revoking a consent are
   all audit entries, with the connection, the requester and the consent, never the value.
   Each use of a `standing` consent is audited too.
7. **Identities come from the hub.** People, agents and their profiles are the identities the
   hub already uses; when the hub moves into MVD (communication domain), core takes them over
   unchanged under the migration gate. A connection owner and a requester are always one of
   those principals, and a service is a principal of its own kind.
8. **Revocation is immediate and visible.** Revoking a consent or a connection stops every
   use through MVD and every token MVD derived from it at the next use (for an exported key
   see decision 4: only rotation at the provider stops it); a revoked token is refused with a clear reason. The
   UI shows per connection who has which consent and when it was last used.

## First connection: GitHub

Accepted 22-12-2026 (issue #103). Decisions 3 to 6 and 8 apply to it in the form below;
decisions 1, 2 and 7 are not needed for it.

1. **One GitHub App, kept as settings.** The connection is one GitHub App: its App ID and its
   private key, on a GitHub card in Settings (ADR 0011 decisions 7 and 8). The key is write
   only and lives in the vault folder `mvd/`, which nobody can read through MVD; on the server
   it can be a file or a systemd credential instead. Where the App is installed is asked at
   GitHub for each request and not stored. There is no connection table until a second
   provider needs one.
2. **MVD hands out installation tokens only.** The security domain signs a short App
   assertion with the key and asks GitHub for an installation token for **one repository**
   and one **level of access**. GitHub itself enforces the scope and ends the token after one
   hour, so decision 4 allows handing it out. The key and the assertion never leave MVD.
   MVD checks GitHub's answer against what was asked (that repository, no permission beyond
   the level, no longer than an hour) and otherwise revokes the token and refuses. A
   repository that moved to another name or owner is refused, never followed.
3. **Three levels, each its own action**, all `risky`, so no wildcard ever gives them:

   | Action | GitHub permissions |
   | --- | --- |
   | `security.github.read` | read on `metadata`, `contents`, `issues`, `pull_requests`, `actions`, `checks`, `statuses` |
   | `security.github.write` | the same, with write on `contents`, `issues` and `pull_requests` |
   | `security.github.workflows` | the same as write, with write on `workflows` (the workflow files of GitHub Actions) |

   A level never gives more than the App itself has at GitHub: what the App lacks is left out
   and named in the answer. Everything else is in no level (managing a repository: decision 8); adding a permission to a level is
   a change to this ADR. Each level is asked and granted by itself: a grant for `write` does
   not cover a request for `read`.

   **`write` is not a wall around a repository's secrets.** Whoever changes code can change a
   script that an existing workflow runs, and can merge where GitHub lets them. For a
   repository with secrets or automatic deploys, protect its branches at GitHub, or give the
   grant in mode `approve`.
   **MVD's own watch** (issue #164). To watch a repository, MVD itself uses a token with read
   on `metadata`, `actions`, `checks`, `pull_requests`, `vulnerability_alerts` and
   `secret_scanning_alerts`: no code and no writing. It is not a level: nobody can ask for it,
   it is never handed out, and MVD revokes it after each look. The operator chooses the
   repositories in the monitoring registry; the run is audited, not each token.
   With the same token MVD reads which alerts are open when someone with `monitoring.alert.read`
   on that check looks at a problem; that look is audited, and nobody gets the token.
4. **The grant is the consent.** There is no second permission path: a role (or a person or
   agent) holds a grant for a level on the scope `github:<owner>/<repository>`, or
   `github:<owner>` for every repository of that owner the App can reach. GitHub does not
   tell capitals apart, so MVD checks the lower-case name, percent-encoded like every scope
   (`github:acme/%2Egithub`); a grant or an exception is written in that form too, and MVD
   refuses one that is not, so an exception never silently misses its repository. The
   consents of decision 4 map onto what exists:
   - `standing` is a grant in mode `free` or `report`;
   - `temporary` is an assignment to a role with an end;
   - `once` is mode `approve`: one approval gives one token, which then works for its hour.

   Core's rules decide who may give such a grant, so an agent never gives one to itself. A
   token is never proposed (ADR 0003 decision 15): a role without the grant asks for the
   grant. Nor does an agent get one by carrying out a person's instruction (ADR 0004 decision 6).
5. **Audit.** Every request is audited with the level, the repository and the outcome, never
   the token. What is done with the token is in GitHub's own log, under the App's name; MVD
   does not see it. Who holds which grant is on the Roles page, and when it was used is in the
   audit log; there is no separate list.
6. **Ending it.** Ending the assignment or the grant stops new tokens at once. A token already
   handed out keeps working until its hour is over, a deliberate exception to decision 8: MVD
   keeps no copy, so it cannot take it back. The holder can revoke it at GitHub. In an
   emergency the maintainer suspends the App's installation at GitHub, which blocks its access,
   or uninstalls it, which ends every token. When the key leaked, that comes first, because
   whoever has it can make tokens with everything the App may do; then the maintainer makes a
   new key at GitHub, sets it in MVD and deletes the old one.
7. **Without GitHub or without the App** MVD works as before; only a request for a token fails,
   with a clear reason.
8. **Managing a repository is done by MVD, without a token** (added 23-12-2026). Runners, branch
   rules, secrets, variables, environments, settings, workflow runs and alerts have one action,
   `security.github.manage` (`risky`, never by a wildcard, never proposed, never on an
   instruction), on the same scopes. It is not a level: GitHub's permission `administration`
   also covers deleting a repository and making it public, and GitHub cannot split it. So MVD
   makes the request itself (decision 4 of this ADR), from a fixed table of operations with
   fixed paths and fields, with a token that holds only what that operation needs; MVD ends it
   right after, and GitHub does within the hour if that fails. Everything outside the table cannot be asked.
   - Not in the table, and so for a person at GitHub: moving a repository to another owner, which
     GitHub lets no App do, and paying: plans, budgets and paid features. Starting workflows
     does use the minutes a private repository has; the budget at GitHub is the limit. The big
     steps are decision 9.
   - A secret arrives sealed with the repository's public key: MVD never sees its value, and
     GitHub never shows one. A code to register a runner does leave MVD, works an hour, and is
     never given for a public repository.
   - The App needs, only for this: write on `administration`, `secrets`, `actions_variables`,
     `environments`, `actions`, `vulnerability_alerts` and `secret_scanning_alerts`, on
     `repository_hooks` for webhooks, on `repository_creation` for a new repository, and read on `contents`, `issues` and `pull_requests` for a
     copy. What it lacks is refused and named. The levels and the watch get nothing more from it.
   - A runner sees what the jobs on it get: their token and their secrets. So whoever may do this
     can reach those, by registering a machine of their own. Give the action only to a role that
     may have them, or in mode `approve`. The standing token of workflows can only be held back
     here, never widened.
   - The price: whoever steals the App's key can now also delete repositories. The key stays on
     the server and is in no answer; decision 6 says what to do when it leaked. Without this
     action in use, take these permissions away from the App again.
   - The audit names the operation, its target and the fields, asked and done, never a value.
   - Making a repository (added 24-12-2026) has an action of its own, `security.github.create`, and
     takes no yes by itself: it is always private and can be undone, so the grant is the consent.
     GitHub cannot tie that token to one repository, so it holds only `repository_creation` (GitHub
     adds reading metadata), and MVD ends it at once. MVD refuses a name that a grant names already: a grant goes by name and was
     given for an earlier repository.
9. **The big steps take a person's yes, each time** (added 23-12-2026). Deleting a repository,
   making it public or private, giving it another name and changing who gets in (people, deploy keys,
   webhooks; giving and taking away) go through the same table, each kind with an action of its own.
   - The yes is an approval in MVD (ADR 0003 decision 7) for exactly that request, on that repository,
     once; or a yes that the person gave elsewhere, typed or spoken, which the agent sends along with
     its words and place. The second is allowed by a grant in mode `free` or `report` only, always
     counts as `report`, and is written in the audit log.
   - Since 30-12-2026 the second way counts only for what deletes nothing and lets nobody in: another name, making it private
     and taking access away. Deleting, making public and letting somebody in (also a change of a
     webhook) take the yes in MVD, whatever the mode of the grant ([ADR 0028](0028-who-roles-connections.md):
     only a person approves a risky action).
   - That second way is an agreement, not a check: MVD cannot see that the person said it, so an agent
     that is wrong or misled gets through. The maintainer chose this for its ease. It departs from
     "text grants nothing" (ADR 0001 decision 8) in this sense only: the right comes from the grant,
     given by a person; the text records when it was used. Mode `approve` closes it.
   - Deleting rests on a whole copy on the server that MVD made and checked itself. The request
     names that copy, so an approval in MVD is for the repository as it was then; when it changed
     since, MVD refuses, and a new copy takes a new approval. No grant and no yes goes around that.
   - The other steps name GitHub's own number of the repository, so a yes is not for a name that
     another repository can have later. MVD compares it before it asks and right before the step.
   - An approval is used up before GitHub is called, and stays used when that fails (added 24-12-2026).
     GitHub can have done a step without a clear answer, and one approval may never lead to two runs.
     So MVD checks what it can first, and a failure after that takes a new
     approval. A yes given elsewhere cannot be counted; that is part of the agreement above.
   - A copy goes by itself after 90 days (added 24-12-2026), as long as GitHub can bring a deleted
     repository back. The maintainer chose this over asking each time and over keeping everything.
   - What the copy could not hold or find is named in the request, so the person reads it.
   - Not chosen: an approval by a message in a chat of MVD's own (a second way to approve next to
     the button), a waiting time before a deletion (the copy and GitHub's 90 days do more), and a sign-in
     per person at GitHub only to move a repository.

Not part of it: working on code inside MVD (issues or pull requests as actions of their own),
tokens for more than one repository, and per-person GitHub sign-in.

## Reading the usage of AI services

Added 22-12-2026 (issue #167). Monitoring reads the usage or credit of OpenRouter, ElevenLabs
and DeepSeek with a key per provider. These are plain settings with a write-only secret, like
the first connection: MVD makes the one request itself (decision 4: the caller never gets a
long-lived key), sends the key to that provider's own address only, and offers no action to
use or read it. There is still no connection table. A provider that needs a key for the whole
organization to report costs is not asked; an agent or script can report instead.

## What this ADR does not decide yet

- The exact manifest schema and the API paths. They follow in a design page and the first
  implementation pull request, which gets a security review.
- Which providers follow GitHub. The next users are expected to be the voice relay
  app (spoken conversations with agents) and the device bridge, both of which move into MVD
  later as parts of the `ai` or `communication` domain.
- How a `session` connection keeps a session alive without storing a password where a
  provider offers no token flow.

## Consequences

- Services stop building their own settings screens and key stores; work that does so outside
  MVD now is temporary and will be dropped when the service moves.
- The security domain becomes a dependency of every connection, so it moves before any
  service that needs connections, with backups and a tested key recovery first.
- Every migration plan under ADR 0001 lists the connections and secrets of the service and how
  each maps to a connection record and a consent, so existing tokens keep working.
- A compromised service can only use what its consents allow, and the audit log shows what it
  did.
