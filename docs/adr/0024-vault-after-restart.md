# ADR 0024: How the vault opens after a restart

- Status: proposed, 23-12-2026. Nothing is built. The maintainer chooses whether an install at home
  uses the default (A) or starts locked (B); B is built only after the move to the home server (#98)
- Issue: #171
- Builds on: [ADR 0011](0011-one-product.md) decision 8 (MVD's own secrets in the vault), [the move
  to the home server](../migration/home-server.md) decision 4 (the vault key)
- Nederlands: [0024-vault-after-restart.nl.md](0024-vault-after-restart.nl.md)

## Context

The vault is encrypted and its key is not stored next to it. After a restart the machine gives MVD
the key by itself, so the machine must hold something that leads to the key. How safe that is
depends on where the machine keeps it:

| Who has what | A key file of the machine (today) | A: the machine's TPM | B: starts locked |
| --- | --- | --- | --- |
| The backup, or one disk (sold, replaced under warranty) | **opens**, if it holds the whole system | closed | closed |
| The whole machine, stolen | **opens** | **opens**, with some knowledge | closed |
| Root on the running machine | opens | opens | opens while the vault is open |

- On the second row A does not hold: a thief starts the machine from a USB stick, and the TPM gives
  the key to a system the thief controls. Tying the key to a measured start (PCRs) does not repair
  that while the disk is not encrypted: the system on it can be changed.
- B protects the vault only. The database with the wiki and MVD's sign-in keys lie on the same disk,
  readable. So do the secrets set as a credential on the server, such as the key of the files
  (`files-master`).
- Nothing here helps against someone who takes over the running machine.

**How often it happens.** Every update restarts MVD. In a busy week of development that is about six
times a day, while the machine itself restarts once or twice a month: a new kernel or a power cut.
If only the memory of the MVD process held the key, a person would have to open the vault after
every update. The monitoring run is also a process of its own, every minute, and needs the vault
too. So the key has to outlive a restart of MVD, and not a restart of the machine.

## Decision

1. **Default: A, the vault opens by itself, with the key sealed by the TPM** where the machine has
   one. A restart asks nothing of anyone. As now, a small unit opens the encrypted credential at the
   start and puts the key in a directory in memory that only the user of MVD can read. Two things
   change. That directory is a mount of its own without swap (`tmpfs` with `noswap`, Linux 6.4 or
   newer), because `/run` itself can be swapped out, and then the key is on the disk after all. And
   MVD starts without the key too (`Wants=` instead of `Requires=`): when the TPM refuses, the vault
   is closed and says so, and the rest works.
2. **B, starting locked, is a choice per install**, for who also wants the vault closed when the
   whole machine is stolen. Decisions 3 to 10 say how it then works. Without that choice nothing
   changes.
3. **The key stays in memory until the machine restarts**, in the same directory as with A; only now
   a person puts it there. An update or a crash of MVD does not close the vault, and the monitoring
   run and the commands on the server find the key as they do now. MVD first checks that the
   directory is private and has no swap, and otherwise refuses; it writes the key in one step, after
   checking that it opens the vault. The units get `MemorySwapMax=0` and `LimitCORE=0`.
4. **Opening takes one tap.** After a restart of the machine everybody who may open the vault gets
   an urgent push with a link, also at night, and once more after an hour; a restart of MVD sends
   none. Push does not need the vault. The push and the page say which machine restarted and when,
   and the page asks to open only after a restart you can explain: a stolen machine that is turned
   on asks the same. The link opens the Vault page; the person confirms with their passkey and the
   vault is open. Three ways:
   - **With a passkey.** The passkey gives a secret of its own (the WebAuthn PRF extension) that
     opens a copy of the vault key, encrypted with AES-256-GCM. That copy is in MVD's database, so
     also in the backup, and worth nothing without the passkey. Not every passkey can do this; the
     page tries it when it is set up.
   - **With the key itself**, pasted from the password manager, after a strong sign-in. This also
     works when the passkey is gone.
   - **On the server**, `mvd vault open` asks for the key without showing it, for when nobody can
     sign in.
5. **Who.** `security.vault.open`: risky, decided by a person, never proposed, never for an agent or
   on an instruction. Only on the private entrance, in the person's own browser, with a passkey
   confirmed for this one opening; with the key itself, a strong sign-in of at most five minutes
   ago. The key and the passkey's secret are never logged, and every attempt is in the audit log.
   The same right closes the vault at once (**Lock now**), for example when something is wrong.
6. **Locked is not broken, and says so.** The API answers 503 with the code `vault_locked` and
   `Retry-After`; the MCP tools say in words that a person has to open the vault and that trying
   again sooner does not help. The old Secrets Service API keeps its answer (503 `unavailable`).
   Settings shows a saved secret as "saved, the vault is locked", not as missing, and does not let
   it be replaced. The Vault page and the start page show it on top, with the button for who may
   open it.
7. **Nothing is lost while it is locked.** What needs the vault waits, does not count as a failed
   attempt, and goes out as soon as the vault opens. Today it would go wrong: a mail is dropped
   after eight tries, about three hours. A wake is kept, but can come up to an hour after the
   opening.
8. **One notice.** Monitoring reports one problem, "the vault is locked". Checks that cannot be done
   for that reason are `unknown` with that reason, and send no notice of their own.
9. **What has to go on while the vault is locked is set on the server**, as a credential, which
   already works for the mail password and the GitHub App. For mail this is the advice: it carries
   the notices, the push that did not arrive and the codes for signing in. For a key with much
   power, such as the GitHub App, it is not: whoever steals the machine then has it. Settings >
   Vault lists what stops while the vault is locked.
10. **Turning it on should lock nobody out.** The Vault card in Settings asks three things while the
    vault is still open: open it once with the passkey, once with the key from the password manager,
    and have a second way to sign in that works without the vault (a password with an
    authenticator). Only then does it say that the install is ready. The operator takes the stored
    key off the server and turns on the locked start in one step. The way back is one step too:
    store the key again; the copies for passkeys are then deleted.

## What a restart of the machine means

| | A | B |
| --- | --- | --- |
| Asked of a person | nothing | one push, one tap, a face or fingerprint |
| How often | never | about once or twice a month: a new kernel, a power cut |
| An update of MVD | nothing | nothing |
| Power cut at night | everything runs again by itself | the vault is closed until somebody opens it |

What happens in B until then:

| Goes on | Waits or stops |
| --- | --- |
| Signing in, also to other services (codes by mail only when the mail password is on the server) | Reading and changing secrets, for people and agents |
| Tasks, conversations, wiki, cases, files | The Concierge AI and speech (their keys are in the vault) |
| Monitoring of sites, machines and backups, and its notices | Checks that need a secret: AI usage; GitHub when its key is in the vault |
| Push, and mail when its password is on the server | Waking agents that are started with a key; other wakes go on |
| Agents, with the secrets they already have | Changing DNS; GitHub tokens when that key is in the vault |
| Backups, which copy the closed vault | Checks of network devices over SNMP, after an hour: the agent then has to read the sign-in again |

Two rules keep this usable. A planned restart is done when somebody who may open the vault is there,
and the one who restarts says so beforehand. A program that must start by itself has its own
credential and does not wait for the vault.

## Not chosen

- **The key only in the memory of the MVD process**, as the issue asks: an opening after every update,
  and the monitoring run would have no key.
- **A password for the vault**, from which the key is made: weaker than the key, and one more to
  remember.
- **Another machine that gives the key at the start** (network-bound, such as Tang): no work for
  anyone, and a stolen machine outside the house gets nothing. But the vault then waits for that
  machine, and a thief who starts it on the private network still gets the key. It can come later as
  a fourth way to open, without changing the rest.
- **Encrypting the whole disk.** That protects everything on the machine and not only the vault, and
  is the better answer to theft. With a password at the start, everything on the machine waits, also
  what has nothing to do with MVD, and it cannot be done from a phone. It is a choice for the
  machine, outside MVD.
- **B as the default**: every power cut would stop the agents until somebody wakes up.

## Consequences

- **A** needs no code in MVD, only setup: the TPM's libraries (`systemd-analyze has-tpm2` has to say
  `yes`, `partial` is not enough), the credential sealed again, the mount without swap and the
  changed unit. A new mainboard, or clearing the TPM (sometimes part of a firmware update), makes
  the credential useless: the key then comes from the password manager and is sealed again.
- After theft of the whole machine with A, treat every secret in the vault as leaked: take the
  machine's access to the private network away and replace the secrets, the most powerful first.
- After theft with B: take that access away too, and do not open the vault when that machine asks.
- **B** is roughly four small pull requests: the locked state and its answers; waiting instead of
  failing; opening with the key and `mvd vault open`; opening with a passkey and the setup in
  Settings. It touches the vault key, so each gets a security review by someone who did not build
  it. The passkey way is tried on real devices before it counts.
- The copy of the key for a passkey changes two promises: "the key is in no backup" (decision 4 of
  the move) and "never in MVD's own database" ([security](../domains/security.md)). With B both hold
  a copy that only that passkey opens. Removing the passkey removes the copy, but not from older
  backups. MVD cannot give the vault another key yet, so whoever has the passkey and such a backup
  can read the secrets that were in it: replace those when a passkey falls into other hands.
