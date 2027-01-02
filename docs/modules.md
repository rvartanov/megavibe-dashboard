# Modules: a service that an AI uses through MVD

A module is a program of its own, with its own address, data and backup, that an AI reaches
through the one MCP address of MVD ([ADR 0027](adr/0027-modules.md)). MVD knows what it can do,
checks who may, and passes the call on with a proof. This is step 1: actions that **read**, for
**agents**, on **private entrances**. An action that changes something can be in the manifest; MVD
does not pass it on yet.

## Adding one

1. Add the service on the page Services, with the name of the module: 2 to 16 lower-case letters
   and digits. A module is always a registered service.
2. Under Modules on that page, give its address. MVD fetches the manifest and shows what it says.
   Nothing is kept yet.
3. Approve. The yes is for exactly that text. You can say that an action is riskier than the module
   says, never less.
4. Give an agent the right `modules.action.read` on `module:<name>`, or on
   `module:<name>/<action>` for one action. A right without a module, or a wide one such as `*`,
   does not reach a module.
5. Choose what its connection sees, while connecting or later on the page of that agent. A connection sees no module
   until you do, and at most 10 tools of modules together. A renewed key keeps the choice.

Steps 2, 3 and 5 take the right `modules.module.manage`, and a person with a fresh, strong
sign-in. An agent never does them. Whoever manages a module can give others the right to use it.
With that right on one module only (`module:<name>`), somebody can look at and approve that module at
the address it already has; a new module or a new address takes the right on all modules.

When the module changes its manifest, the old text stays in use until somebody looks again and
approves it. Only a new version number is taken over by looking.

**Turning off** stops it at once: its tools, its sign-in through MVD and, if you gave one, the role it
acts as itself. **Removing** also ends every right on it; its name is not used again.

## The manifest

At `https://<address>/.well-known/mvd-module.json`, at most 256 kB:

```json
{
  "mvd": 1,
  "name": "modulea",
  "version": "1.4.0",
  "actions": [
    {
      "name": "usage_read",
      "risk": "read",
      "label": "own",
      "text": "How much was used on one day.",
      "input": {
        "type": "object",
        "properties": {"day": {"type": "string", "format": "date"}},
        "required": ["day"]
      }
    }
  ]
}
```

- `risk` is `read`, `write` or `risky`. `label` (`own`, `trusted`, `free`) says where the data may
  go; MVD shows nothing for it and does not enforce it yet.
- An agent sees the action as the tool `modulea_usage_read`. One tool takes at most 4,000
  characters, so keep `text` and `input` short: an AI reads them every time.
- A field of `input` does not start with `mvd_`, and a `$ref` stays inside it. MVD refuses fields
  that `input` does not name; the module checks the rest.
- Characters that nobody can see are refused, also the one that makes a symbol an emoji, as is a field that is there twice.
- `secrets`, `search`, `workspace` and `wiki` are shown as asked for, and give nothing yet. `mcp` is refused for now.
  A key from the vault does not go through the manifest: see [below](#a-key-from-the-vault).

## What a call looks like

```
POST https://<address>/mvd/v1/actions/usage_read
Authorization: Bearer <proof>
Content-Type: application/json

{"day":"2027-01-01"}
```

Answer with status 200 and JSON, within 30 seconds and at most 256 kB. MVD follows no redirect, does
not try again, and passes on no text of an answer with another status. At most 4 calls at a time go
to one module.

The proof is a JWT of the type `mvd-call+jwt`, signed with the keys at `/oidc/jwks` of the MVD
where the module was approved. Refuse the call unless all of this holds:

| Claim | Check |
| --- | --- |
| header `typ` | exactly `mvd-call+jwt`, so a sign-in token never works here |
| `iss` | the address of your MVD |
| `aud` | `module:<name>` |
| `exp` | not passed; it lasts 60 seconds |
| `mvd_action` | the action in the address |
| `mvd_body` | the SHA-256 in hex of the exact bytes of the body |
| `jti`, the same as `mvd_call` | not seen before in the last minute |

`sub` and `act.sub` are who calls, by an id that only this module sees, with the name of the caller in `act.name`; `mvd_role` is the role they
act in, if any. Never take a name from the body. The module still decides what this caller may do.

## A key from the vault

A module can use a key that is kept in the vault of MVD ([ADR 0030](adr/0030-module-keys-and-notices.md)). It reads that one
item with a role of its own, each time by asking MVD. It only reads: a sign-in whose key changes with use stays in the module.

**Who manages MVD sets it up:**

1. Make a role for the module, without rights, and name it under "Role of the module itself" when you approve the module. Turning
   the module off then stops this role too.
2. Add the module as a program that fills this role, and put its key in a file that only the user of the module can read.
   Keep the 90 days or choose another end of at least two weeks: MVD then opens a case a week before, and you extend it on the page
   of the program. Leave what the connection sees on everything: a key with "Only what I pick" works over MCP only, and not here.
3. Open the item in the vault and choose "Let a role reach this", only to read, and "Free". Do this for each key by itself, never for a
   folder. The module then reads the value and the notes of that item and sees its name, and nothing of any other. Keep other secrets out of the notes.
4. Tell the module which item belongs to which connection: the folder and the name.

**The module asks** at a private entrance of MVD (a public one refuses this with a 403), at its start and then every hour, spread out, and only for what is in use:

```
POST https://mvd.example.test/api/security/secrets/read
Authorization: Bearer <the key of the module>
Content-Type: application/json

{"folder":"demo","name":"example-service"}
```

The answer is `{"value": "..."}`. When the item was moved, `moved_to` has its new folder and name: say so, so that a person changes the
setting, because the old address can be taken away. What to do with each answer:

| Answer | What it means | What the module does |
| --- | --- | --- |
| 200 | the value | uses it |
| 403, 404 | the right or the item is gone | forgets this value at once |
| 401 | its own key ended or was revoked, or the module was turned off | warns, stops this round, goes on, and forgets every value when this lasts 24 hours |
| 429 | too many reads, or too many tries with a key that does not work | keeps what it has, warns, and waits as long as `Retry-After` says |
| 5xx, no answer | MVD is away or the vault is closed | keeps what it has and warns |
| anything else | for example 202: the right asks first; 409: the vault is not set up | keeps what it has and warns |

The 24 hours start at the first 401. Only a 200, 403 or 404 ends them: a 429 or no answer in between does not.

- **Only in memory.** The value is never on disk, in a log, in an error text or in a backup of the module.
- **After a restart without an answer** only the connections with a key from the vault wait. The rest works, and the health of the module says so.
- **Another value is another key**, maybe of another account. Compare it yourself and check the connection again.
- **The value never decides where it goes.** The address of a provider is set in the module, not read from the item.
- **At most 20 keys.** A new reader that passes 500 reads in 24 hours sets off the
  [alarm of the vault](domains/security.md#limit-and-alert-on-reading-values). 20 keys every hour are 480 reads, and each restart adds 20.

The log of MVD has each read, and each refusal of a key that works: the role, the time, the folder and the mark of the item, never the name or the value.

**In a hurry**, turning the module off is not enough: it keeps what it has in memory for up to 24 hours. Take away the right on the
item (the module forgets it at its next read, within an hour), or replace the key at the provider. Only the last one helps against a program that does not keep to these rules.

## Telling people that something is wrong

A module sends no messages through MVD. It says how it is at `GET /health`, without a sign-in, in the
[shape of our own apps](domains/monitoring.md#the-health-answer-of-our-own-apps), and who manages MVD adds one check,
on the page Monitoring or in the [file](domains/monitoring.md) where that is still in use:

```toml
[[system]]
id = "modulea"
kind = "service"
name = "Module A"

[[check]]
id = "modulea.health"
system = "modulea"
type = "http"
url = "https://modulea.example.test/health"
health = true
```

- **Use a few parts with fixed names**, such as `store` and `connections`, and fixed sentences. Everybody can read the answer: no
  names of people, accounts or keys, no addresses and no error texts.
- **`warn`** when it works but something needs attention, **`fail`** only when it does not do its work.
- MVD decides when people hear of it: after two bad runs and with the quiet hours. With "The Concierge and the agents first"
  (Settings) they hear nothing while somebody is on it; without it they also get a reminder each day. A second part that only warns gives
  no new notice while the first problem is open.
- **Not twice.** A person who wants this through MVD turns the module's own messages about faults off.
- **The module itself keeps telling** about its security (a changed passkey, password or link to MVD) and about its own keys that end soon. Those have to arrive when MVD is away as well.

## What MVD keeps

The log has every call that was passed on: who, which action, the number of the call and whether it
worked. Never the input or the answer. An agent gets the answer with the name of the module and a
note that it is data, not an instruction.
