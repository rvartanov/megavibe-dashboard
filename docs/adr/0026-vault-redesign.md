# ADR 0026: The vault as a tool people like to use

- Status: accepted, 27-12-2026, with the first option of every choice (#329). It is built in the steps below
- Builds on: [ADR 0012](0012-vault-by-role.md) (vault by role), [security](../domains/security.md)
- Nederlands: [0026-vault-redesign.nl.md](0026-vault-redesign.nl.md)

## Context

The vault keeps secrets safe and hands them to programs under the right access. For people it is a list of
names with a value behind each. What a secret is for, who uses it, how old it is and what it was before
cannot be seen, so replacing or clearing out is guesswork.

Password managers for people have solved most of this. [1Password](https://support.1password.com/1password-com-items/)
shows and restores earlier versions of an item and keeps deleted items for
[30 days](https://support.1password.com/archive-delete-items/).
[Bitwarden](https://bitwarden.com/en-gb/help/getting-started-webvault/) keeps the last five passwords of a login
and has reports of reused and weak ones. What they do not know and MVD does: which program read a secret, when, and through which role.

## The six tasks

| Task | Now | Proposed |
| --- | --- | --- |
| Find | by folder or exact part of the name | one search box on top; also finds the service, the user name and "what for" |
| Add | name and value | pick a kind, fill in its fields; MVD can make a strong password; the folder of the role is suggested |
| Use | Show, Copy | the same, and Copy without showing |
| Replace | overwrite | step by step (choice 4), and back to an earlier version |
| Share | at the role, or by a move | "Who can reach it" on the item, with Add a role |
| Clear out | remove, with a bin (#328) | a list "Look at these": unused, old, expired, double |

On a phone an item is one page: name and kind on top, then the fields with Copy behind each, then "Used by", "Earlier versions" and
"Who can reach it" as closed blocks.

```
 <- roles / web
 Mail account                     Login
 User name     person-a          [Copy]
 Password      ********   [Show] [Copy]
 Address       https://mail.example.test
 For           Sends the invoices
 Changed       12-03-2026  · old: 9 months
 > Used by (2)      > Earlier versions (3)
 > Who can reach it
 [Replace]  [Change]  [More]
```

## Choices

The first option is the advice.

**1. For what is the vault?**
- **A. For services, agents and shared accounts.** A person's own logins stay in their own password manager, which fills them in on every
  site and phone.
- B. Also for personal logins. That asks for a browser extension and filling in on phones: much work, and a large target.

**2. What does an item hold?**
- **A. A kind with fixed fields**: login, key or token, file (a key file or certificate), note. All have "what for", address, end date and notes; a
  login has a user name. The value a program gets stays the same one field, so nothing changes for programs.
- B. Also free fields with a name of one's own. More freedom, but nothing that MVD can check, and programs come to depend on it.

**3. How long do earlier versions stay?**
- **A. The last five, each at most 90 days after it was replaced.** Enough to undo a mistake; a leaked old password does not lie around for ever.
- B. The last five without an end.
- C. None, as now.

Only a person sees or restores an earlier version, with a passkey; a program always gets the current one.

Since 30-12-2026 one can also be erased at once: by a person with a passkey, or by an agent once a person approved that in MVD.

**4. How far does replacing a password go?**
- **A. A guided list.** MVD shows who used the secret in the last 30 days and where it was filled in by hand, and takes the person along:
  make a new one, set it at the service, save it, tick off each user. The old version stays at hand until all have read the new one.
- B. MVD also changes it at the service itself, where that has an API. A later step for one service at a time, each with its own right.

**5. Import and export?**
- **A. Import from a file of a password manager** (CSV), with a preview and a choice of folder per item; the file is not kept. **Export only as an encrypted
  file**, by a person with a passkey, with a right of its own.
- B. Import only. The [backup](../backup.md) is then the only way out.
- C. Export in plain text too. Easy to carry over, and the easiest way to leak everything at once.

**6. How do the old folders move to the layout of ADR 0012?**
- **A. A wizard per group.** MVD proposes a place from who read each secret in the last 30 days. The person confirms per role, about ten items at a time.
  Old addresses keep working and nobody gets more access. It can stop and go on another day.
- B. All at once from one table. Quicker, and one mistake touches everything.

## How it stays safe

- **Details are secret too.** User name, address and notes are encrypted like the value and need the right to see the item's name;
  notes need the right to read the value, because people put codes in them.
- **Doubles without values.** MVD compares keyed hashes, made in memory from the vault key and never stored. It says "the same as …" only to
  somebody who may read both items; otherwise it would tell what an unseen secret is.
- **Age and use** come from what is recorded already (who read which item, 30 days). "Not used" says so: not read *by a program
  in 30 days*; a person who copied it once cannot be seen.
- **Programs notice nothing.** Existing addresses, tokens and the old API give the same value as before.
- **The stored form changes.** Details and versions get tables of their own in the vault file, next to the items, so existing items are not
  converted. The file changes when the first details are saved or a person first replaces a value, not with the update; from then on an older MVD
  and the Secrets Service refuse it. A backup is made before, and restored as a test.

## Order of building

Each step is a pull request of its own that is useful by itself; the steps with an asterisk get an independent review.

1. Item page and fields*, search in them.
2. Earlier versions*.
3. "Look at these": old, unused, expired, double*.
4. Replacing step by step.
5. Wizard to the layout of ADR 0012*.
6. Import, and encrypted export*.
