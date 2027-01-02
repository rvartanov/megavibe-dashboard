# ADR 0027: Tools of the estate as modules of MVD

- Status: accepted, 27-12-2026, with the advice of all fourteen choices. Step 1 is built ([modules.md](../modules.md)); the choice per connection is there for modules and for MVD's own parts and tools ([how](../connect-ai.md#what-a-connection-sees)).
  Part G (decisions 32 to 43) and choices 10 to 14 came later that day and change choices 2 and 3
- Builds on: [ADR 0002](0002-connections.md) (manifest, credentials), [ADR 0005](0005-single-sign-on.md) (sign-in),
  [ADR 0007](0007-agent-identity.md) (short tokens), [ADR 0012](0012-vault-by-role.md) (vault by role),
  [ADR 0020](0020-files.md) (files), [ADR 0024](0024-vault-after-restart.md) (a closed vault)
- Changes: ADR 0002, 0007, 0008, 0013 and 0018, see [What changes in earlier decisions](#what-changes-in-earlier-decisions)
- Changed by: [ADR 0028](0028-who-roles-connections.md), decision 34: a key that renews itself keeps its end;
  [ADR 0030](0030-module-keys-and-notices.md): how long a module keeps a secret (decision 22), and no sealed copy for now (choice 5, decision 23)
- Nederlands: [0027-modules.nl.md](0027-modules.nl.md)

## Context

An estate has tools of its own next to MVD. Each brings a sign-in, a place for its keys and an address for
agents. The maintainer wants every such tool to be able to become a module of MVD. Three things are fixed: a
module uses MVD's sign-in, uses MVD's vault, and is reached by agents through the one MCP address of MVD. It
may also get a workspace for documents, and access to the wiki.

Much of this exists: the service registry, sign-in for people, short tokens for agents, secrets per role and
checks. Missing are a description of what a tool can do, and MVD passing a call on.

"Module" here is a program outside MVD. The parts of MVD itself stay "domains" (ADR 0001 decision 2).

## The choices

The first option of each is the advice.

| | Question | Advice | Other option |
| --- | --- | --- | --- |
| 1 | What is a module? | **A program of its own**, with its own address, system user, data and backup | Code inside MVD, or its page in a frame. A fault or leak in one tool then reaches the sign-in and the vault |
| 2 | How do agents reach it? | **MVD passes the call on**: one address, one place for rights and approvals | MVD only hands out a token and the agent calls the module. Less depends on MVD, but every AI needs a connection per tool |
| 3 | What does an agent see? | **A tool per action**, only those it may use; since part G on the address of the module, and found through a search on the general one | One general "call a module" tool. A shorter list, but an AI app then cannot tell looking from changing |
| 4 | What goes through MVD? | **Only managing and short look-ups**, such as usage and status. The module's own traffic goes straight to it | Everything. MVD becomes a bottleneck, and every tool stops with it |
| 5 | A module restarts while the vault cannot be reached | **It waits**, with a sealed copy for the secrets the maintainer points out; for a gateway that is wise | A sealed copy of everything: always up, but more secrets lie outside the vault |
| 6 | A module's description changes | **Every change except the version number waits for a yes** | Only when it asks for more. Changed text could then mislead an AI unnoticed |
| 7 | Wiki | **Later**, once reading can be limited to a part | Now: a module can then read the whole wiki |
| 8 | Workspace | **Later**, with the first module that needs one | Now, without a user to try it on |
| 9 | First step | **One module, looking only** | Changing things from the start |
| 10 | One MCP address or more? | **Both**: the general one, and one per module or toolset, with one engine behind them | Only the general one. Simpler, but an AI in the cloud then gets an address with everything |
| 11 | Choosing services while connecting | **Ticks on the consent page**, kept in MVD and to be changed there | Only through separate addresses |
| 12 | Many tools on the general address | **MVD's own tools in the list; modules are found first**, with looking and changing apart and risky ones never that way | Everything in the list. Nothing to search, but each conversation of an AI gets heavier with every module |
| 13 | A module that already speaks MCP | **MVD takes over its tool list after approval**; no tool is offered before the maintainer has given it a risk | It builds its actions again over HTTP |
| 14 | Questions to a model through MVD | **No, direct** (decision 43) | As a stream through MVD |

## Decision

### A. What a module is

1. **A module is a registered service (ADR 0005) with a manifest.** There is no second registry. It keeps its own
   address, system user, data, backup and updates. MVD runs no code of it, builds and hosts nothing, and
   shows no page of it in a frame. Its address is never MVD's own host.
2. **It also runs without MVD.** Two settings of the module choose its sign-in and the source of its secrets: `mvd` or
   `local`. With `local` the operator gives the secrets as systemd credentials and uses the module's own sign-in.
   Joining MVD is a change of settings, not another version.
3. **The contract has a number, `mvd: 1`, and is small.** For contract 1 a module offers:

   | What | How |
   | --- | --- |
   | Manifest | `GET /.well-known/mvd-module.json`, no secrets in it |
   | Health | an address that answers in MVD's one status shape: `status`, `reason`, `time` |
   | Actions | `POST /mvd/v1/actions/<action>`, JSON in and JSON out; or its own MCP address (decision 37) |
   | Sign-in | OpenID Connect, or forward sign-in through the proxy; as built |
   | Secrets | read with MVD's existing vault API; as built |

   Fields may be added to contract 1; an unknown field is shown and has no effect. Anything that breaks a
   module gets a new number, and MVD then serves both for a time. Plain HTTP was chosen over MCP
   between MVD and the module: it is easier to build and test, and a new MCP version touches MVD only. A module that has MCP already may use that instead (decision 37).

### B. The manifest

4. **It asks and never grants.** An example:

   ```json
   {
     "mvd": 1,
     "name": "modulea",
     "version": "1.4.0",
     "label": {"en": "Module A", "nl": "Module A"},
     "open": "/",
     "health": "/healthz",
     "actions": [
       {"name": "usage_read", "risk": "read", "label": "trusted", "text": "Usage per day and per key.",
        "input": {"type": "object", "properties": {"days": {"type": "integer"}}, "additionalProperties": false}}
     ],
     "secrets": [
       {"name": "provider-x", "why": "To call provider X", "without_mvd": "wait"}
     ],
     "search": [
       {"kind": "reports", "label": "own", "text": "Monthly reports, by title and text."}
     ],
     "workspace": false,
     "wiki": []
   }
   ```

   MVD accepts at most 256 kB, 250 actions and the fields above. All text is shown as text. The menu is one
   link, under "Modules", for whoever may use the module; the rest of its menu is in the module itself.
   A module's name is 2 to 16 lower-case letters and digits, an action's name also has `_` and is at most 32 long.
5. **A person registers it.** They type the address; MVD fetches the manifest and shows what it asks. `modules.module.manage`
   is risky, takes a fresh strong sign-in, and is never proposed and never for an agent. The yes is for exactly that text, kept with
   its SHA-256. What it asks for is offered as ordinary grants, each of which the person can leave out.
   - Everything of the module is on the one origin that was approved: manifest, health and actions are paths on it. MVD uses https only,
     follows no redirects, and has a size limit and one deadline. It is never MVD's own host.
6. **A change waits.** MVD looks again when a person asks. A version number may change by itself. For every other change
   MVD keeps using the approved text, shows the difference and asks for a yes. This holds for descriptions too, because an AI
   reads those and acts on them.
7. **A name is used once.** Turning a module off stops its sign-ins, its actions and the vault reads of its role at once, and can be
   undone. For this MVD keeps with the module which role is its own. Removing it also ends every grant on it and keeps the name reserved,
   so an old grant never reaches another program.

### C. One MCP address

8. **MVD offers the actions as tools**, named `<module>_<action>`, with the approved text and marked as looking or
   changing. A list shows only the actions the caller may do. A prefix belongs to one module; MVD refuses one that a tool of its own uses,
   and an input field that starts with `mvd_`.
9. **Rights are the ordinary ones, with one stricter rule.** There are three fixed actions, `modules.action.read`, `.write` and `.risky`,
   on the scope `module:<name>/<action>`. One grant covers a module or one action.
   - **Only a grant that names a module counts here.** A grant without a scope, a wildcard or the templates viewer and admin
     give nothing. Otherwise everyone with a wide right to look would have every new module at once. Whoever holds
     `modules.module.manage` gives these grants, also without having them; whoever only has one does not hand it on.
     That keeps managing and using apart in the list, but it is no wall: who manages can give an agent a right and connect that agent.
   - The manifest states the risk; the maintainer can raise it, never lower it. When the risk goes up, an old grant for the lower one
     no longer covers the action.
   - The modes free, report and approve work for changing. Looking is always free in MVD, so an action that shows private things, such as
     the text of questions to an AI, is stated as `write`.
   - An agent cannot propose these actions in contract 1.
10. **MVD checks, then passes on with a token of its own.** The caller's token never goes to the module. MVD signs a
    token of a type of its own, `mvd-call+jwt`, that every existing check of a sign-in token refuses. It has the module as audience,
    the role and the entity that act, and:
    `mvd_action` (the one action it is for), `mvd_call` (the number of this call) and a hash of the body. It lasts 60 seconds. The module checks
    all of these and does a number once, also after a restart. The addresses of decision 3 accept no other token. The module
    need not ask MVD again before a risky step: MVD checked it a moment ago.
11. **The acting agent is always named**, also when it carries out a person's instruction. A person who uses MCP in their own name
    can use modules from step 2 on; ADR 0007 has no tokens for people yet.
12. **An approval is for one call**: the module, the action, the arguments and the hash of the approved manifest. MVD first records the
    use of the approval and the entry "asked", then calls, then writes "done". So an approval stays used when the call fails. The
    ordinary way does the action and its entry in one transaction; for a call to elsewhere this has to be built, as for GitHub (ADR 0002).
13. **Limits.** 64 kB in, 256 kB out, 30 seconds, and a limit per module on calls at the same time, so a slow module does not hold up MVD.
    MVD never repeats a call that changes something: with no clear answer it says that the outcome is unknown.
14. **The answer is data, not an instruction**, and is marked so. An action never takes or gives a secret. A gateway therefore gives out its keys
    for programs on its own screen only. MVD cannot check this, so it belongs in the review of a module.
15. **Every passed call is in the audit log**, looking too: the module, the action, the caller and the outcome, and no arguments or
    answers. One that changes something has two entries, asked and done.
16. **The module's own traffic does not pass through MVD.** For a gateway that is the model calls of programs: they go straight
    to it, with its own keys for programs. A question to a model often does not fit the limits of decision 13 either.
    - This traffic may also use MCP, on an address of the module itself, so that a program can put a question to a model. That address
      offers no action of the manifest to anyone but MVD, manages nothing and gives no secret. So it is no way around the rights per action, and
      agents still manage everything through MVD.
17. **What a person does on the module's own screens is not checked per action by MVD.** In contract 1 whoever holds `core.service.use`
    on a module is its administrator, so give that by name. The module accepts no direct agent tokens elsewhere, or says so on
    its page: otherwise that is a way around the rights per action.
18. **Private entrances only at first.** On a public entrance MVD refuses module actions, as it does files, until the maintainer
    turns them on for one module.

### D. Secrets

19. **The module has a role of its own**, and its secrets are in `roles/<module>/` (ADR 0012). A program with its own MVD
    token fills that role and may read only the items the maintainer said yes to, one by one, not the folder. The token is in a file that only the
    module's user can read, and is renewed by the existing timer. Later a key made on that machine replaces it (ADR 0007 decision 9, not
    built yet).
20. **In this order:**
    1. MVD makes the request itself, where that fits: few calls, one fixed address.
    2. MVD hands out a short credential, where the provider can make one.
    3. The module reads the value. This is needed for a gateway: many calls, and providers with long-lived keys only.
21. **Reading the value is an export in the sense of ADR 0002.** The word "loan" would promise too much: a program that has
    seen a key can keep it, and taking the grant away does not change that. What differs is how long an honest module holds it:

    | | Reading at start (this ADR) | Handing over a key (ADR 0002) |
    | --- | --- | --- |
    | Where it is | in the memory of the module, not on disk, in a log or in a backup | wherever the receiver puts it |
    | After replacing it in the vault | the module has the new one within an hour | someone has to bring it |
    | Seen in MVD | each read, and which modules hold it | the handover only |
    | After a leak or removal | replace it at the provider | replace it at the provider |

    So it takes the same yes, by name of the secret, and the page of the module lists what to replace when it goes.
22. **How long** (changed by [ADR 0030](0030-module-keys-and-notices.md): after a 401 the module keeps its values for 24 hours, not until it restarts). The module reads at start and then every hour; more often would set off the vault's own alarm for many reads.
    - MVD says the right is gone (403) or the item is gone (404): the module forgets that value at once.
    - Anything else (token expired, too many reads, vault closed, no answer): it keeps what is in memory until it restarts, and its health
      says `warning`. An expired token must not stop a gateway.
    - Contract 1 only reads. A sign-in whose key changes at each use cannot be kept in the vault this way yet.
23. **A sealed copy, per secret and off by default** (not for now, also not for a gateway: [ADR 0030](0030-module-keys-and-notices.md)). With `"without_mvd": "sealed"` and the maintainer's yes, the module keeps
    a copy encrypted with AES-256-GCM. Its key is a systemd credential of that machine, sealed by the TPM where there is one, and
    not in the backup. The copy is used only when MVD cannot be reached or the vault is closed, is at most 7 days old, and goes on a 403 or 404.
    It protects a stolen backup, not a stolen machine (ADR 0024). **For a gateway the advice is a sealed copy**: otherwise a restart while
    MVD is down stops the AI of every program.

### E. When MVD is down

| | MVD down | MVD up, vault closed |
| --- | --- | --- |
| Module that is running | goes on with the secrets in memory | the same |
| Module that restarts | waits and says so in its health; goes on with a sealed copy | the same |
| Its own traffic (decision 16) | goes on | goes on |
| Person who is signed in | OpenID Connect: until the session ends, at most an hour. Forward sign-in: stops | goes on |
| New sign-in | only the emergency door ([emergency door](../emergency-door.md)) | goes on |
| Agents through MCP | stop | go on, unless the action needs a secret the module does not have |
| Checks and notices about it | stop; a watcher outside MVD is needed | go on |

24. **There is no emergency door for agents.** A second MCP address for managing, with its own keys, would be the way around every right
    and approval. An address for the module's own traffic (decision 16) is something else and goes on. Urgent work is done by a person on the machine, with the module's own command.
25. **There is one for secrets, for a long outage**: the operator sets the secret as a systemd credential, turns the module's source to
    `local` and restarts it. The value comes from the password manager, not from MVD. The card of the emergency door gets a
    line for this, and it is tried once before the old way goes.
26. **MVD never needs a module to start**, to sign someone in or to open the vault. So a module that needs MVD and a
    Concierge that uses that module do not keep each other waiting: everything works without AI (ADR 0001 decision 8).

### F. Data, wiki and workspace, later

27. **Data stays with the module.** MVD keeps at most a reference: the module, the kind, the item's number and its path on the module's
    address. It keeps no title and no text, because those can be private and grow old; whoever opens the reference gets them from the module,
    with its rights. A module that is down gives no answer, and MVD says so instead of showing an old copy.
28. **The manifest says what can be searched.** `search` has at most 10 kinds, each with a name, a line of text and a label. The field is
    in contract 1 now, because adding it later means asking every module again. MVD shows it and does nothing with it yet: how a question
    is passed on, and the right for it, get a design of their own. A kind is never searched because the manifest names it; that takes a grant.
29. **A label says where data may go**, on a kind and also on an action, because an action can give the same data:

    | Label | The data may go to |
    | --- | --- |
    | `own` | AI on the maintainer's own hardware only |
    | `trusted` | also providers the maintainer trusts |
    | `free` | any provider |

    No label or an unknown one counts as `own`. The maintainer can make a label stricter in MVD, never looser. **Until MVD enforces
    labels they protect nothing**, and the page of the module says so: what counts until then is who has the right.
30. **Wiki.** Proposing already goes per page: a module gets `docs.page.propose` on `page:modules/<name>`, and a person decides.
    Reading covers the whole wiki today, and that holds more than a module should know. So a module gets no reading
    until `docs.page.read` can be limited to a part, also in search and history.
31. **Workspace.** A place for documents that people and the module share, not the module's database: that stays with the module.
    It is a third file host on ADR 0020: a file is never changed, a new version is a new file, and everything goes out as a download.
    - It is a thing of its own with a number of its own, and the module is linked to it. So it can later become part of a space per subject,
      with more than one module or none, without moving files or rights. That space is not designed here.
    - Rights: `modules.file.read` and `modules.file.write` on `workspace:<number>`, not on the module. The module gets them for its own only.
    - Quota: 1 GB per module and 5 GB for all modules, counted apart from messages and tasks.
    - Backup: with MVD's database and `files/`. This is why the quota is small.
    - When the module goes, the workspace becomes read-only and stays until the maintainer downloads or erases it. Nothing goes on a timer.

### G. One engine, more addresses

**Why.** The maintainer wants MVD to pass on the tools of every connected service, to offer an MCP address of its own per service or set
of tools, to choose services while connecting, and to keep it all light. The measure today, without any module: all 136 tools of MVD take about 120,000
characters in the list, of which 45,000 are the same five `mvd_` fields, repeated at 70 tools. A role with 80 tools gets about 73,000. An AI app
reads that list in every conversation.

32. **There is one notion: the selection.** A selection is a list of what a connection sees: whole modules, parts of MVD, or single tools.
    - A **toolset** is a selection with a name, made by the maintainer, over one or more modules and MVD itself.
    - Each module is a toolset by itself, under its own name.
    - `/mcp` stays the general address. `/mcp/<name>` shows one toolset. All addresses share one engine: sign-in, rights, approvals and audit log.
    - Names of modules and toolsets come from one list: 2 to 16 lower-case letters and digits. So `/mcp/u/<secret>` keeps working, and `mvd`, `mcp`, `all` and
      `new` are reserved. A name is used once here too (decision 7).
33. **A selection narrows and never gives a right.** What a connection may use is what its role may do (or, with an instruction, what that person may
    do), within the toolset of the address, within the selection of the connection. MVD checks this at every call and not only for the list; a tool outside it is an unknown tool.
    - It also holds inside tools that cover several parts: `mvd_search` searches the selected parts only, `mvd_my_requests` shows only requests of this
      connection for selected tools, and `mvd_whoami` names only what the selection allows. The last two are always there.
34. **Choosing while connecting.** The consent page asks for the role as now, and then which modules or toolset this connection gets. It shows only what the role may use.
    - MVD keeps the choice with the connection and not in the token. The maintainer changes it on the page of the agent, without connecting again. Taking
      away works at the next call, also for a token that is in use. Adding takes a strong sign-in, because it widens what a stolen token can do. An agent never changes it.
    - A new module is off for every existing connection. Existing connections keep all of MVD's own tools, as now, and get no module by themselves.
    - A connection with a fixed key or a secret address gets the same choice on its page. **A fixed key also works on the API of MVD, past any
      selection.** So a key with a selection works on MCP only, and apart from that can only read its own end date, renew itself and revoke itself. MVD says so when the
      selection is made. The selection stays with a renewed key. Keys without one keep working as they do.
    - The token exchange (ADR 0013) would be another way around. A connection with a selection, by key or by sign-in, gets no token there for a service or
      a role, unless that one is ticked too; the check of such a token looks at this again.
35. **Each address is a resource of its own for sign-in.** The MCP rules ask for it: each has its own metadata, at
    `/.well-known/oauth-protected-resource/mcp/<name>`, and a token made for one address is refused at another. Existing connections were made for `/mcp` and stay
    valid there. A fixed key is not made for one address; it can be tied to one.
    - Before sign-in MVD answers the same for every well-formed name, also for one that does not exist or is closed: in the metadata, the refusal and the start of the
      sign-in. Only the consent page says that a name is unknown, so the addresses do not tell which services there are.
    - A client that names no address asks for `/mcp`, as today. The bare address of MVD is the same as `/mcp`, and never the address of a module. The consent page therefore shows the full address. At the exchange of the code, at each renewal and at
      each call the address has to be the one the connection was made for.
36. **What is shown directly, and what is found.** Every address can have tools in the list and tools that are found first. Three tools of MVD do the finding:

    | Tool | What it does |
    | --- | --- |
    | `mvd_find` | searches what this connection may use; gives up to 5 tools with their description and input |
    | `mvd_look` | runs a found tool that only looks; refuses any other |
    | `mvd_change` | runs a found tool with risk `write` |

    - On `/mcp` MVD's own tools stay in the list and modules are found. The maintainer can pin up to 10 tools of modules per connection.
    - On `/mcp/<name>` the tools are in the list, up to the measure of decision 39; the rest is found. Risky tools take their place first. One that does not
      fit cannot be called there, and the page says so before the maintainer approves.
    - So an AI app still sees looking and changing apart. It does lose the difference between one change and another: who allows `mvd_change` for good in the app
      allows every `write` in the selection. So **a `risky` tool is never run through `mvd_change`**: it has to be in the list, pinned or on the address of its module.
    - `mvd_look` and `mvd_change` take the name of the tool and its input, with the `mvd_` fields beside them; inside the input those are refused. MVD first checks the
      selection, the address and the entrance for the connection that signed in, then an instruction, then the rights.
    - Rights, the audit log, and the digest of an approval or a proposal are all about the inner tool and its input. So the approval shows that name, and the approved call can be sent
      again directly or through `mvd_change`. Risk and selection are read again at every call, also with an approval.
    - The three are in the list as soon as there is a module to search, also when this connection has none yet. So a module that is ticked later works at once.
37. **A module that speaks MCP already does not build its tools again.** In the manifest it gives `"mcp": "/mcp"` in place of `actions`. MVD reads its tool list when a
    person asks, and that list becomes the actions of decision 4.
    - **There is no second way for rights**: from there on everything is the same, and only the last step differs, an MCP call in place of an HTTP
      call. The address is for MVD only and accepts nothing but `mvd-call+jwt`; the module's own traffic (decision 16) uses another
      path with other keys. The hash is over the body as sent, and the tool named in it has to be the `mvd_action` of the token. To read the list MVD signs a token for
      `tools/list` only, which can call nothing.
    - A server says itself which tools only look. That is a hint, not a fact: MVD shows it, and offers no tool until the maintainer has given it a
      risk. They can do that for many tools at once. After that decision 9 holds: up, never down.
    - Each tool has its own hash, over everything MVD passes on, with its risk and label; an approval of a call is tied to that hash. So a tool that changed or is new
      waits, and the others and their approvals go on. Fields outside the hash are dropped.
    - MVD keeps the exact name of the server next to an action name that fits decision 4. One that clashes or does not fit waits for the maintainer.
    - It has to be MCP without sessions (revision 2026-07-28), and a server that can check MVD's token. A server of someone else, with only a
      key of its own, does not fit: MVD would then call with one key for everybody, and the server could not tell who asks. That needs a design of its own.
38. **Limits per module.** At most 250 actions and 256 kB of manifest, in place of 20 and 64 kB. The number is no longer what keeps lists short; the measure below is.
39. **A measure, watched by a test.** Counted is the list as it goes over the line, for a connection that has everything the address offers.

    | What | Now | At most |
    | --- | --- | --- |
    | All modules together on `/mcp`, without pins | none yet | 3,000 characters, however many there are |
    | The pinned tools of a connection together | none yet | 15,000 |
    | One tool of a module | none yet | 4,000, or it is refused at the approval |
    | The list on `/mcp/<name>` | none yet | 40,000 |
    | MVD's own 136 tools on `/mcp` | 120,000 | 90,000 after the shorter fields, 85,000 once descriptions are shorter too; no growth without a reason in the change |
    | An answer of `mvd_find` | none yet | 6,000: whole tools, at least 1 and at most 5, and how many are left |

    The test uses a made-up module with 120 actions, and fails when a number is passed. Four characters are roughly one token, so 40,000 is about 10,000 tokens.
40. **Shorter without losing anything.**
    - The five `mvd_` fields stay at each tool, because agents use them, but their explanation is given once, in the text a client gets when it
      connects and in `mvd_whoami`. That saves roughly 30,000 of the 120,000 characters, and can be built before the first module.
    - A description says in one or two sentences what the tool is for; details are at the fields.
    - An answer is short by default: a list gives at most 20 rows and a `next` to ask on. This is asked of new actions; tools of an existing MCP server stay as they are.
41. **An app can hold an old list.** The rules of MCP let a client keep the list for a time that the server states. MVD states 5 minutes, and marks the list as private to the caller.
    Users report apps that keep it until they connect again. Taking away always works at once, because of the check at each call. The page of the connection says
    of an added tool: "Not visible in your app yet? Refresh the tools there or connect again." What is found needs no refresh.
42. **A public entrance is opened per address**, off by default, for module addresses and toolsets. A service in the cloud can then get only the one address it
    needs. On a public `/mcp` modules stay out, unless that module is opened too; finding and running a found tool follow the same rule. MVD's own tools on it stay as they are.
43. **A long answer is not passed on as a stream.** The advice is to leave questions to a model direct (decision 16).

    | | Direct | A stream through MVD |
    | --- | --- | --- |
    | For | goes on when MVD is down; MVD stays small | one sign-in, also for an AI in the cloud |
    | Against | a key and an address of its own | each question holds a connection of MVD for minutes; an update of MVD cuts it off; the private text passes through MVD |

    Whoever needs it through MVD all the same can do it without a stream: one action starts the question and gives a number, a second asks for the answer. Each stays within decision 13.

## What changes in earlier decisions

| Decision | Stays | Changes |
| --- | --- | --- |
| ADR 0008 (what MVD is for) | Where a good product exists, MVD connects to it and does not copy it | MVD grows from managing systems to systems and the maintainer's own data (direction chosen 27-12-2026). This ADR only leaves room for it; an ADR of its own follows |
| ADR 0008 (focus) | The core of MVD, the test for a new domain or page, and no copy of another product's screen | A tool that fails the test can join as a module: MVD then gives sign-in, secrets, actions over MCP and a link |
| ADR 0018, 4 | MVD builds, hosts and versions no apps; no foreign code on its address | "No store for their data or media": a module can get a small workspace |
| ADR 0018, 5 | Own address, system user, data and backup | It can also use the vault, MCP, the workspace and the wiki |
| ADR 0018, 6 | A token from MVD as proof | MVD does pass actions on, through the manifest and rights of ADR 0002, as it foresaw |
| ADR 0018, 7 | A shared template outside MVD can still come | The wait for two such apps ends |
| ADR 0018, other | Podcasts and message channels | Nothing |
| ADR 0002, 1 | A manifest asks and never grants | It gets the form above, and any change of text takes a yes |
| ADR 0002, 3 | The vault is where secrets are kept and replaced | A module may hold a sealed copy (decision 23) and its own keys for programs (decision 16) |
| ADR 0002, 4 | Reading a long-lived key is an export | It is allowed at start under decisions 20 to 23 |
| ADR 0007 | Everything for direct calls | A second type of token for a passed call, without asking again before a risky step |
| ADR 0003, 9 | A connection is an entity with a role; three ways to connect | It also has a selection, and can be made for one address (decisions 32 to 35) |
| ADR 0013, A | The two front doors of a public entrance | Module actions are off there until turned on per module |

**RelaySynergy (#53).** The design note and the migration plan that #53 asks for are in [ADR 0022](0022-voice.md):
speech came to MVD, the voice screen did not, and RelaySynergy stays a separate product. This ADR keeps that. Step 4
there, `mvd-speech`, is not built, so #53 is closed. If live calls are wanted after all, RelaySynergy can join as a module
like any other tool.

## Rights: what the first module needs

A rights design is planned for January. The first module does not wait for it. It needs what exists (roles, grants with scope, the
three modes, exceptions, approvals) and four new actions: `modules.module.manage` and the three of decision 9.
The one new rule is that a grant has to name the module (decision 9).
A yes with an end date, a yes per package and using a secret without seeing it can come later; they then work for modules
too, because modules have no rights system of their own.

**Watch out at rollout:** `mvd init --top-up` gives the first administrator every new risky action, all or nothing.
For `modules.module.manage` that needs the maintainer's own yes, named in the rollout. `modules.action.risky` without a module gives nothing.

## Order

Each step is small, can be merged by itself, and steps 1 to 3 get a security review by someone who did not build them.

- **Before the first module, without one:** the shorter `mvd_` fields of decision 40.

0. **No code.** The first tool, `modulea`, becomes a registered service with MVD's sign-in, a role that reads its own secrets, a check and an
   emergency card. This proves sign-in and vault before anything is built.
1. **Manifest and looking.** Registering, approving, turning off, a tool list that can change while MVD runs, and passing on
   actions with risk `read`, for agents, on private entrances. With it the selection per connection. Its tools are in the list, at most 10.
   Done when an agent asks `modulea` something through MVD's MCP, an agent without the right does not see the tool, and
   `modulea` keeps doing its own work while MVD is stopped.
2. **Changing.** Actions with risk `write` and `risky`, approvals, the two audit entries; people who use MCP themselves.
3. **A small library and a recipe** for the module's side, next to `mvd-verify`: checking the call, reading secrets, the sealed copy.
4. **The menu** and a page per module: what it may do, which secrets it holds, what changed; the switch for a public entrance.
5. The second tool, with its existing MCP server (decision 37); finding, pins and the test of decision 39; and addresses per module and toolset, closed on a public entrance from the same change on. What does not fit then changes contract 1 before more follow.
6. Reading a part of the wiki; the workspace; searching in modules and enforcing labels. Each when it is needed, the last two after a design of their own.

## Not chosen

- **Each action of a module as an action of MVD itself** (`modulea.usage.read`): the list of actions is fixed when MVD starts, and
  grants would point at nothing when a module is off.
- **Passing the caller's own token on**: the module could then act as the caller everywhere in MVD.
- **MVD as proxy for all traffic of a module**: see choice 4.
- **A module that registers itself**: a program would then decide what an AI is told.
- **A store or installer for modules**: installing stays work for the operator.

## Consequences

- One sign-in, one vault, one MCP address and one place to see who may do what, also for tools outside MVD.
- MVD matters more: when it is down agents cannot manage any module. Part E limits that to managing.
- A module that is taken over can misuse the secrets it holds and can lie in its answers. It cannot act as someone
  else in MVD, reach other secrets or change what an AI is told about it.
- A tool needs some work to join: the sign-in, a manifest, one address per action and reading secrets.
- More tools in the list make an AI choose less well. Showing only what is allowed, the selection per connection and searching for modules keep it down.
