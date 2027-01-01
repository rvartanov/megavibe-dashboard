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

## What MVD keeps

The log has every call that was passed on: who, which action, the number of the call and whether it
worked. Never the input or the answer. An agent gets the answer with the name of the module and a
note that it is data, not an instruction.
