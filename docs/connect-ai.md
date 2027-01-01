# Connecting an AI service

An AI service (a chat app, an agent platform) reaches MVD through the MCP server at `/mcp`.
It can do what its roles and its single rights give it, and nothing else. A single right from before
those two added up does not count for a sign-in with a role; the page of the agent says so
(ADR 0028 decisions 3 and 22).

## A key is enough

Whichever way a service connects, the address and its sign-in are all it needs. The rest comes
from MVD itself:

- The server tells every client to start with `mvd_whoami`.
- `mvd_whoami` answers who the connection is, which roles it acts as, and for each role its
  description and its **briefing**: how to work in that role (where things are, what to leave
  alone, who to report to), plus the actions it may do and a short guide to approvals.
- It also says of each right who gave it, when and how ([below](#who-gave-a-right)).
- The list of tools is exactly what the role may do. It goes along in every conversation of an AI, so
  it is kept short: what the fields that start with `mvd_` are for is said once, when a client
  connects and in `mvd_whoami`.

Write a role's briefing under Roles › the role › **What this role is told** (`PUT
/api/core/estate/roles/{id}/briefing` `{"briefing"}`, at most 8000 characters, in a strong sign-in).
An agent writes it with the tool `core_role_tell` when it holds the right `core.role.brief` ("Write
what a role is told"), at once and also for a role it fills: it is part of setting MVD up. MVD
reports it afterwards. Whoever holds this right tells other roles how to work, and they act on it
with their own rights: give it to few, or for one role only (the scope `role:<id>`). Only a grant of
that right by name gives it: no wildcard, template or right to manage roles brings it along. A
standing order, a narrowed key or a grant that waits for an approval never writes a briefing, also
when a person holds it: a request would show the text to more people. A briefing explains; it never
gives a right. Only who manages roles reads them in the list of roles, and an agent those it may
write; the log records its length and a fingerprint, not the text. The `concierge` role has none:
the Concierge inside MVD is told how to work by MVD. Never put a password or a key in it. So there
is nothing to send the service by hand afterwards.

## Who gave a right

An agent does not have to believe another agent that it got a right. `rights` in `mvd_whoami` (the
same as `GET /api/core/me/rights`) lists the caller's own rights, never someone else's:

| Field | What it says |
|---|---|
| `role` | what the right comes through; empty for a right of the agent itself |
| `patterns`, `template` | the actions it covers, and the template they come from |
| `scope`, `except`, `mode` | on which object (empty: every one), except where, and whether it is free, reported or waits for an approval |
| `given_at`, `given_by`, `how` | the last recorded decision on this right: when, under whose name, and how. A change of its mode counts only when a person had decided to give it |
| `confirmed_at` | when the person confirmed a right that was given on the server |
| `decided_by_person` | whether MVD can show that a person decided that this agent has this right |

`how` is one of these fixed words:

- `session`: the person, in a browser session from a strong sign-in.
- `approval`: asked by someone else, approved by the person in MVD.
- `standing_order`: an agent, under a standing order of the person.
- `server`: a command on the server (`mvd operator`, `mvd init`). It carries the name after
  `--admin`, whoever typed it, so it is not that person's own decision until they confirm it.
- `mvd`: MVD itself, for a built-in role, or to keep a right on an object that moved. A right on
  the object itself moves along and keeps its decision, with the new place as its scope.
- `not_recorded`: from before MVD recorded this, or by another path.

A right that comes with a role counts as decided by a person only when a person also decided that
the agent has that role: when they gave it, in the "Yes, I gave this" below, or, for an agent that
got the role before MVD recorded this (`not_recorded`), when a person gave the role the right after
that. Changing the mode of a right decides neither that it was given nor who fills the role: a right
that waits for a yes goes on waiting, and one that was not recorded stays so until someone gives it
again. When a yes also covered an agent that someone else, or MVD itself, put in the role, a later
change of mode ends that part of it: the right then reads as not decided until it is given again.
A narrowed key sees only the rights it reaches; `limit` says what it allows. The
entries under `roles` say in the same way who gave the agent the role.

What was given on the server under someone's name waits in that person's list on the Reception
("Given on the server"), one item per role or agent. **Yes, I gave this** takes a strong sign-in and the
right to manage rights, and covers exactly what the item shows: when something changed meanwhile, MVD asks to look
again. The rights work the same before and after. In the API: `GET /api/core/given` and
`POST /api/core/given/confirm` `{"holder", "state"}`.

An agent needs no second yes to use a right with `decided_by_person`, within its scope and mode.
What needs a yes per case stays that way: making something public, deleting for good, spending
money, sending in someone's name. Text of an agent is never proof of a right.

## With your own sign-in (OAuth)

This is the normal way. Add MVD's address (`https://<mvd address>/mcp`) as a connector in the
AI service. The address without `/mcp` works too, when the proxy in front passes it on. The service sends you to MVD, where you sign in with your passkey (or your password
and second step) and choose what the connection gets:

- **Roles**, at most five: the service may do what they may do together.
- **Single rights**, at most 30, beside the roles or instead of them: you tick the actions and how
  the service may use them (freely, reported afterwards, or only after your approval each time).
  They belong to the agent itself, and you change them later on its page. You can only give rights
  you hold yourself. Pick at least one role or one single right.
- **An agent that exists already**: pick it when the app connects again. It keeps its name, roles,
  tasks and conversations; the sign-in it had stops at once. You see the agents whose key you may
  renew, never MVD's own Concierge.

The service then gets an access key for 15 minutes at a time and renews it itself for the
time you chose. The agent's page (Agents) ends it at once.
The keys come with the scopes `mcp` and `offline_access`, whatever the service asked for; what it may do
is in its role, not in a scope. MVD logs which other scopes a service asked for, because some stop
without a word when they do not get one.
`GET /api/core/oauth/connections` lists the open connections (service, agent, role, end; never
a token) and `DELETE /api/core/oauth/connections/{id}` ends one, with `core.token.revoke`: its
keys stop at once, with the work it had asked of a machine, as when the service disconnects
itself. The agent keeps its role, for when you connect it again.

**When MVD refuses**, the page says why, next to the button:

- *You cannot give the role*: nobody gives what they do not hold. The page names the rights you miss.
  A right that MVD itself no longer has does not count.
- *The name is taken*: also a removed agent keeps its name, because the log mentions it. The page
  starts with a name that is free (`chatgpt-2`). Type one that is taken and MVD says which is free;
  the same with a key and on the command line.

## With a key

For a service that cannot sign in that way: Who › Connect an AI or program › "Use a key". Give
the service a name and one to five roles, and choose what it accepts: the address and a key (sent as
`Authorization: Bearer`), or one secret address. An address is the key itself, so choose it only
for a service that takes nothing else: it lasts 30 days unless you say otherwise and a year at
most, and it never goes together with a risky right. MVD shows the key or the address once; it
stays on the page until you say you saved it. Under the key the box has what each place asks for,
ready to copy:

- **Claude Code in the cloud**: the host and the key, for a [network
  secret](https://code.claude.com/docs/en/cloud-environments#add-network-secrets) of the cloud
  environment. Its form fills in the header and `Bearer` itself, so paste the key alone. Claude's
  network adds the key to requests, so the agent itself never sees it (checked 24-12-2026).
- **Claude Code on a computer**: one command. It holds the key, so run it on your own
  computer only. After renewing a key, run `claude mcp remove --scope user mvd` first.
- **Another service that asks for a host, a header and a value**: the host, `Authorization`, and
  `Bearer` with the key.

When one address is plainly the agents' entrance (the only public entrance, or the only
address besides the consent address, both below), the pages show that address; otherwise the
one you are on. The agent's own page renews it (the old one
keeps working for 24 hours, or stops at once), revokes it, ends or adds roles, and pauses the
agent. Renewing is `POST /api/core/estate/assignments/{id}/token` with an end and
`grace_hours` in a fresh strong sign-in, for the person who connected the agent and may still hand out every role it has:
its key acts as all of them. When that person is switched off, or an agent or an import
made it, everybody who may hand all of that out does it. A key without a role is renewed with
`POST /api/core/tokens/{id}/replace`, by who may issue keys and has every right of that agent.
A key that was replaced cannot be renewed again. Anyone else revokes the key and connects the service again.

## What a connection sees

A role says what an AI may do; a connection (a key, a secret address, the sign-in of an app) can be
given less than that. A person chooses the parts of MVD, or single tools of a part. The choice never
gives a right, and it holds at every call: a tool that was not chosen does not exist for that
connection, and a chosen tool does not reach into another part. So `file_read` opens the files of a
chosen part only, a tool that only reads does not let another tool change that part, and
`mvd_search` searches the parts that were chosen as a whole. `mvd_whoami` and
`mvd_my_requests` are always there; the first names only what was chosen, the second only requests
that a chosen tool made.

- Without a choice a connection has all that its rights give, as before.
- **A key with a choice works only over MCP.** The API would be a way around it. Outside MCP such a
  key can read its own end (`GET /api/core/token`), renew itself and revoke itself, and with
  `file_read` fetch a file at the address that tool gives.
- It gets no token for a service or a role at the [token exchange](agent-identity.md), unless that
  one is chosen too. Tools of a service that MVD passes on follow the same choice. A token it
  already has stops when the service asks MVD about it.
- A change works at the next call. An app can show its old list of tools for up to five minutes, or
  until you connect again there.
- A renewed key sees the same, and so does a sign-in that takes the place of an older one. The key it
  replaces can work for another day, and loses what you take from the new one.
- Work that waits (an order for a machine, a mail) stops when its part is taken away.
- It is about this connection. What an AI asks the Concierge or another agent in a conversation is
  answered by the rights of who answers and who asks, not by this choice.

Choose it while connecting, or later on the page of the agent, under the connection: **Sees**. The
page offers what its roles and rights give. It takes a person with a strong sign-in and the right to give that way in. Making it smaller takes no
more; making it wider, or taking the choice away, is checked as giving the key itself. The API:

| | |
| --- | --- |
| `GET /api/core/choices` | what there is to choose |
| `GET /api/core/principals/<id>/choices` | what the connections of an agent were given |
| `PUT /api/core/tokens/<id>/choice` | for a key or a secret address: `{"places": ["part:tasks", "part:docs/hb_read"]}`, or `null` for everything |
| `PUT /api/core/oauth/connections/<id>/choice` | the same for the sign-in of an app |

Connecting takes the same `places`. [Modules](modules.md) are chosen apart from this; choosing only
modules does not limit the rest.

## Two connections are two

A token on two devices is one who; two tokens are two, also when the same AI is behind them. Each has its
own name, roles, tasks and conversations, and is paused, replaced and removed by itself. "Connection
of", which put several under one agent, is gone (ADR 0028 decision 10): open tasks stayed with the one
they were given to.

## Removing an agent

A paused agent can be removed for good, one on its own page or several at once: Agents, **Paused**,
**Remove paused agents**. MVD first shows per agent what goes and what stays. It cannot be undone.

| Goes | Stays |
|---|---|
| its keys and connections, also an old key of the vault or the hub, which is revoked there too | the audit log, untouched |
| its roles and single rights | its messages, tasks and pages, with its name |
| how it is woken, with the key kept for that | the record of what was asked of it and decided |
| its place in conversations and as receiver of drop boxes | |
| its open requests and wiki proposals; none becomes a yes by this | |

The agent is then in no list or choice, and nothing can bring it back. Its name and display name
stay taken: nobody gets them again, so a new agent never stands under the work, the rights or the machine policies of an
old one. Files it still had to receive stay in the
drop box; give a box that has no receiver left a new one.

It takes the right `core.principal.manage` and a fresh strong sign-in of a person; no agent does it.
These cannot be removed: a person, an active agent, an agent with active connections, MVD's own
Concierge, and the account of a machine (remove the machine). An agent with a key in the vault stays
as long as the vault is not available.

On the server, with the same checks:

```bash
mvd operator remove --data DIR --admin NAME --agent agent-a --agent agent-b
```

This changes nothing and shows what would go; with `--apply` it removes them. When one of them
cannot go, none does. Run it where the vault is available, as `mvd serve` has it. In the API:
`GET /api/core/principals/{id}/removal` and `DELETE /api/core/principals/{id}`.

The account `vault`, under which the keys of the Secrets Service were imported, can go as well.
Existing keys keep working, the import still knows that it ran, and the old API then makes no new
keys (`tokens/create` answers 503).

## What everybody may do, before and after a change

On the server, as the account that runs MVD:

```bash
mvd rights list --data DIR --out before.json
mvd rights compare before.json after.json
```

Make the first list **with the version that runs, before the update**, and the second one after the
updated MVD has started. `compare` refuses a first list from a version that first had to bring the
database up to date, and says so when both lists count rights by the same rules: then they show what
changed in the rights, and not what an update changes in how they are counted.

`list` writes down each action, each place and the mode (free, reports, asks first) for every
person, key, secret address and connected app that works now, and for each role somebody has by
itself, as MVD's own Concierge acts in one without a key. It also says what would hold if everybody
who is paused, and then each role that is off, were switched on again. It reads a private copy of the database, also
while MVD runs, and changes nothing in it; with MVD stopped, SQLite may leave two helper files
(`-wal`, `-shm`) beside it, so run it as the account that runs MVD. The file holds names of people,
agents and folders, never a key: only you can read it; remove it when you are done.

`compare` shows what is more or freer, and what is less or stricter. It ends with 1 when anything
is more, and with 2 when it cannot compare. A new way in and an action that a new version brings
count as more, and say so.

```bash
mvd rights plan --data DIR --out plan.md
```

`plan` is a dry run of the next steps of [ADR 0028](adr/0028-who-roles-connections.md): it writes down
what steps 3 to 5 would change and for whom, and marks where the maintainer has to choose. It reads
a private copy as `list` does, changes nothing, and its file holds names too. It says what the
decisions mean for who is there now; it is no proof of what the code of those steps does. For that,
make the two lists above before and after each step.

The list is about rights. Not in it, so a change there does not show:

- rules on top of a right: what comes through a role is never handed on, an order to a machine goes
  by the name of a role, some steps want a person as themselves, and what a risky action asks in the
  browser;
- who takes part in a conversation, and the policy on a machine itself;
- acting for somebody else: under a standing order, on a person's instruction, or with a short
  signed token of an agent.

## AI or program

Everybody under Who is a person, an AI, a program or a machine (ADR 0028 decision 1). An app that signs in
is an AI; with a key you choose while connecting, and later on its page under "AI or program". It says
where somebody stands in the list and gives no right. On the server: `mvd operator sort --data DIR
--admin NAME --agent agent-a --agent agent-b --as ai` (or `program`). In the API: `sort` when connecting,
and `PUT /api/core/principals/{id}/sort` `{"sort": "ai" or "program"}`, for a person in a strong sign-in.

## Display names

An agent and a role each have a technical name in lower case, which keys, scopes, machine policies
and the log's record use. Give either a **display name** on its page under Who or Roles and people read that one in
lists, tasks and the log; the exact text of a log entry keeps the name. In the API:
`PUT /api/core/principals/{id}/display-name` and `PUT /api/core/estate/roles/{id}/display-name`
with `{"display_name": text or null}`; `null` goes back to the name. It has at most 48 characters:
Latin letters, digits, spaces and `. & -`. An agent never gets what another agent or a person is
called, a role never what another role or a person is called; capitals, accents, spaces, punctuation
and look-alikes such as `I` and `l` make no difference. Words the pages use for something else ("Nobody",
"MVD itself", or a name that starts with "Role") are refused. Only a person sets it, in a strong sign-in and with the right to manage agents or
roles. `GET /api/core/display-names` gives them all, for whoever may read those lists.

## What to call a role

A role says what someone does (`finance`, `devops`, `web-admin`); a name says who it is. A role can
have an **alias**, a second name it answers to, such as that of the agent that fills it. Change
both under Roles › the role › **Name and alias**, with `PUT /api/core/estate/roles/{id}`
`{"name", "alias", "description"}`, or with `mvd operator role --data DIR --admin NAME --name
agent-a --rename devops --alias agent-a`.

Rights, assignments and keys stay, and with the old name as the alias, commands keep finding the
role. The old name stays reserved for this role: no other role can get it, because a machine or a
service may still mean this one by it. What to look at first:

- A machine's own policy ([ADR 0016](adr/0016-machine-access.md)) names the role by its name, not
  its alias. Change `[role.<name>]` there at the same moment and keep `account`; until then the
  machine refuses that role. Open sessions and waiting orders of the role end.
- An agent that asks a proof for `role:<name>` ([agent-identity.md](agent-identity.md)) names the
  role by its own name; an alias is refused there.
- A service that reads `mvd_role` from an agent's proof sees the new name; `sub` stays the same.
- MVD refuses the rename while a right or key is limited to `role:<old name>` or `role:<new name>`, and always for the
  `concierge` role, which it finds by that name (an alias is fine). Whoever fills a role does not
  rename it.
- Older entries in the log keep the old name.

The way back is the same step with the old name.

## Several roles on one connection

A connection can fill several roles at once, for example *web editor* and *personal
assistant* side by side. Pick them on the consent page, or give the connection another role
later on its page under Who: you may do that for a connection you made yourself (the same exception as
connecting it), and anyone may who could give that role to any agent. The rights add up; each
role ends with its own assignment. Ending the role the connection was made with ends the
connection. A connection's roles never let it hand rights on.

Some things rest on one role alone. A decision as the Concierge uses only the concierge role's
rights and is recorded as that role. A signed agent token (token exchange) and its
introspection use only the token's own role. The audit names the token's role first and the
other roles after it (`role:web-editor via agent:helper-a with role:assistant`). Ending a
key or a sign-in ends no role: roles, tasks and conversations belong to the agent, and do nothing
until it has a way in again.

## Packages of rights

Besides one action by itself, you give a **package**: one part of MVD (tasks, wiki, vault...) up to one level, looking, working or managing. Each level has the ones before it (ADR 0028 decision 12).

- A risky action is never in a package: tick it by name. The same goes for what decides about others.
- A package can be for one place, such as `board:garden`. A place that the part does not have is refused.
- A right keeps what was in the package when it was given. When a new version of MVD adds an action, the right says "New in this package", and the action gives nothing until somebody who could give it now says yes.
- Over the API a package is a right with `"role": "package:tasks.work"`; `GET /api/core/packages` lists them, and `POST /api/core/grants/{id}/new` with `{"actions": [...]}` is the yes.
- Two choices still give everything at once, also what MVD adds later: the administrator (everything except risky actions) and the viewer (sees everything). Rights from before the packages stay as they were given.

## Until when: ways in, roles and single rights

A way in (a key, a secret address or the sign-in of an app), a role somebody has and a single right can end by themselves (ADR 0028 decisions 26, 28, 29 and 32). While giving one you choose how long: 1 hour, 1 day, 30 days, 90 days, through a day
you choose, or no end. A single right can have a note that says why it is there.

- **What ended gives nothing from the next call on.** It stays on the page with "expired on", to extend or to take away. A person extends it, after a fresh strong sign-in, and only when they
  could give it at that moment. What somebody took away by hand does not come back this way.
- **Nobody gives something for longer than they have it themselves**, and nobody changes how long they have something themselves. The right of the first administrator has no end.
- **An end never leaves something freer.** When a right asks first or reports, and a freer right covers the same, the strict one cannot end before the freer one. MVD refuses that end, and also
  every later change that would lead to it.
- **The earliest end counts.** Connecting asks twice how long: for the way in, and for all the roles and single rights together. On the agent's page each has its own end afterwards.
- **A key or sign-in lasts 90 days and a secret address 30 when you choose nothing**, a key ten years at most and an address one year, and an address always has an end. One that ran out works again after you
  extend it; one that was revoked or replaced never does. An app may ask you to sign in again anyway: some throw their sign-in away once it was refused.
- **A key that renews itself keeps its end** ([Renewing an agent's token](agent-identity.md#renewing-an-agents-token)). A shorter end also holds for a key it replaced that still works for a while.
- **Each can also stop after a number of days without use**; nothing does unless you choose it. Use is an action that succeeded and that this right, role or way in was needed for: signing in or
  asking for the list of tools is none. When several give the same, it counts for each. The days start when you give it and again with each use, and never go past the end you chose. The page shows
  the day it stops as things are now. Nothing of a machine or of MVD's own agent stops this way. What an AI does for somebody else counts as use of what it has itself, not of what that person has. Do not choose it for a job that runs once a year: it would fail at the moment it is needed.
- **MVD tells it once beforehand**: a week before, or a day before when it lasts less than two weeks, and nothing for what lasts a day or less. That is a case of the Concierge
  ([cases](domains/concierge.md)), one per person or agent for everything of it that stops then; it closes when the end moves or has passed.
- The rights inside a role have no end of their own: the role ends for whoever has it.
- **Extending a role that ended brings back what hung on it:** its keys and sign-ins of an app, and a standing order for it until the end of the order itself. End an order that should not come back.
- Whoever holds something until a day gives nothing for longer. So a person whose own administrator role has an end gives no roles, rights or keys without an end.

On the API: `hours`, `days` or `ends_at` with `POST /api/core/principals/{id}/grants` (also `note`) and `POST /api/core/estate/roles/{id}/assignments`, none for no end; and the same body with
`PUT /api/core/grants/{id}/end`, `PUT /api/core/estate/assignments/{id}/end`, `PUT /api/core/tokens/{id}/end` and `PUT /api/core/oauth/connections/{id}/end` for what is there already.
A new or renewed key takes the same three, and `no_end` for none, because there nothing said is the usual time. `unused_days` (1 to 365) goes with any of them. `gets_end` holds the end of what somebody gets while connecting.

## A public entrance for agents, a private consent page

When MVD itself is private (for example only on a tailnet) but AI services on the internet
must reach `/mcp`, give MVD both addresses and say where people decide:

```
mvd serve --origin https://mvd.example.test --origin https://agents.example.test \
  --consent-origin https://mvd.example.test
```

On the public address the proxy opens only what a client needs:

- `/mcp`, and `POST` on `/` for who leaves `/mcp` out (the rest of `/` is the page, for people)
- `/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`
- `/.well-known/oauth-authorization-server`
- `/oauth/authorize`, `/oauth/token`, `/oauth/register`, `/oauth/revoke`

`/oauth/authorize` sends the browser on to the consent page on the `--consent-origin`
address, where your passkey works; the request keeps the public address as its issuer, so
the codes and tokens are valid there and only there. An address
that sends people on like this answers `/.well-known/openid-configuration` too, but leaves out `scopes_supported`: people do not sign in there, and an
AI service that reads it would ask for `openid`.

## A public entrance (ADR 0013)

To use MVD from anywhere, without the tailnet, give it a public address under the private one
and mark it public:

```
mvd serve --origin https://mvd.example.test \
  --origin https://connect.mvd.example.test=mvd.example.test \
  --public-origin https://connect.mvd.example.test \
  --public-listen 127.0.0.1:8791 \
  --consent-origin https://connect.mvd.example.test
```

- `URL=DOMAIN` sets the passkey domain (RP ID) of that address to a parent domain of its
  host, so the passkeys made on `mvd.example.test` work on `connect.mvd.example.test` too.
  MVD refuses a domain that is not a parent of the host or has a single label.
- A public entrance serves the same MVD, the whole portal and MCP, through two front doors
  only: people sign in with a passkey, or with name, password and second step; agents use
  `/mcp` (OAuth, or a role token in the `Authorization` header) and the token exchange.
- Closed there, whatever the proxy passes on (`mvd/core/public.py`): pasting a token on the
  sign-in page, one-time sign-in links and recovery by mail, MCP with the secret in the URL
  (`/mcp/u/…`), and bearer tokens on `/api/*` and `/openapi.json`. These answer 403.
- Every successful sign-in through a public entrance mails the person (time and address), and
  so does every lockout after five wrong tries. The audit marks public sign-ins with
  `entrance=public`.
- The public entrance has its own listener (`--public-listen`), and only the public proxy
  points at it. Every request on that listener follows the public rules, whatever its `Host`,
  so a caller cannot name a private host to get around them. The private listener applies the
  same rules to the public host, in case a proxy sends it there.
- At least one address stays private: that is where recovery, links and tokens work.
- Opening a public entrance (DNS, proxy, flag) is an operator step with the maintainer's yes.

## The HTTP API

An agent with a token can also use MVD's HTTP API on a private address. `GET /openapi.json`
describes every `/api` route (OpenAPI), so no hand-written list is needed. It answers only
signed-in callers; an agent sends the same token as for the API itself:

```
curl -H "Authorization: Bearer $MVD_TOKEN" https://mvd.example.test/openapi.json
```

The description lists what exists, not what you may do: every call is still checked against
your own rights. On a public entrance a token reaches MCP only, so there an agent uses the
MCP tools; a person who is signed in can open the description there.

## Without OAuth

A service that cannot do OAuth gets a role token or a secret MCP address, made on the Agents
page (shown once). Prefer OAuth: nothing long-lived has to be copied.
