# Plan: MVD and the vault to the home server

[Nederlands](home-server.nl.md)

Status: proposed (issue #98). The maintainer decided on 20-12-2026 that MVD and its vault move
in time from the production server on the internet to the server at home, reachable over the
private network only. This page is the plan and the runbook. Names are placeholders:
`prod-host`, `home-host`, `mvd.example.test`. The move itself is an operator step with the
maintainer's yes; nothing here happens by merging it.

## What changes and what does not

- **Moves:** the database, the vault with its key, the timers (monitoring, watch, exports,
  backup copy) and the compatibility listeners. Also what lies outside those directories:
  the settings under `/etc` (registry, mail settings, password files), changes to units that
  exist only on the server (`systemctl cat` shows them), every file a `*_KEY_FILE` or
  `*_PASSWORD_FILE` setting names, the device list of old vault clients and the deploy key of
  the daily export.
- **Stays the same:** every address, passkey, password, token, grant, OAuth connection, issuer
  and push subscription. They hang on the names and on the data, and both move along unchanged.
- **Stays on `prod-host`:** its other services, its `mvd-agent`, and the public agent entrance
  if the maintainer keeps it (decision 3). No vault data, database or key.

This replaces decision 1 of [the production plan](production.md) (MVD on the production
server). That plan chose the production server because monitoring from a home line fails when
the line drops; decision 2 below answers that.

## Decisions

1. **One install, one writer.** The database and the vault are never open for writing on two
   machines. During the move the old units are stopped and masked before the new ones start.
   Disabling is not enough: an install script that is also the way to update enables and
   starts them again.
2. **Monitoring measures from home, and an outside watch notices when home is gone.** Checks
   run where the database is. Two things make up for the home line:
   - `home-host` pings an outside dead man's switch every few minutes, as `prod-host` does now,
     and that service mails when the ping stays away. This works when the line, the power or MVD
     itself is down. `/health` alone is not enough: the ping also needs the monitoring timer to
     be active and its last round to have gone well. Each machine has a watch and a ping
     address of its own.
   - Checks of public sites fail together when only the home line is down. Until monitoring
     recognises that itself, the maintainer reads "home is gone" plus many failures as one
     problem. Whether that needs a change in MVD is decided from the rehearsal (see Open).
3. **The public agent entrance: a decision for the maintainer.** Services outside the private
   network reach `/mcp` and the sign-in for it through a public name on `prod-host`. Options:
   - **Keep it on `prod-host`** (proposed). Its proxy passes the same short list of paths over
     the private network to `home-host`. The home server opens nothing to the internet.
     `home-host` accepts that name only from the private address of `prod-host`, and serves it
     from MVD's own public listener ([a public entrance](../connect-ai.md)). The proxies keep
     the public name in `Host`, because the issuer of tokens comes from it, and pass on the
     caller's real address; each trusts only the hop before it. Otherwise MVD sees one address
     for everybody, and a stranger's wrong tokens slow every agent down. What stays exposed:
     whoever takes over `prod-host` can read the
     tokens and answers that pass there, so those roles get no vault rights they can do without.
   - **Close it.** Nothing on the internet reaches MVD. AI services that are not on the private
     network lose their connection.
4. **The vault key never travels with the vault, and is in no backup.** It goes to `home-host`
   separately, from the maintainer's own password manager or over an encrypted connection that
   leaves no file, and is stored there as an encrypted systemd credential.
   **Check the backup first:** a credential encrypted with the host key opens with
   `/var/lib/systemd/credential.secret`. A backup that holds `/etc` and all of `/var/lib` then
   holds the vault, the encrypted key and the key to that. Seal the credential with the TPM
   (`systemd-creds encrypt --with-key=host+tpm2`; `systemd-analyze has-tpm2` first has to say
   `yes`, `partial` means that something such as a library is missing), or leave
   `credential.secret` out of the backup. After a rebuild the key comes from the password manager.
5. **Fourteen days to go back**, as in the production plan. The old copy on `prod-host` goes
   away earlier only on the maintainer's word.

## Before the move

Ready means all of these. Each is done without touching the running install.

- [ ] Password and mail sign-in work (issue #5), and the maintainer has the vault key outside
      both machines and has tried it: `mvd backup verify --vault COPY --key-file FILE`.
- [ ] `home-host` has the system user `mvd`, private directories (0700) for data, vault and
      backup copies, and enough free space.
- [ ] The release that runs on `prod-host`, at the same commit, from the lock file. Upgrading
      is a separate day.
- [ ] The units of `prod-host`, with the same hardening, installed and **not enabled**: the
      server, the vault key, monitoring, watch, exports and the backup copy. Units and
      settings files are compared line by line, and every difference has a reason: a path, a
      listen address, or decision 3 (public listener, trusted proxy).
- [ ] The vault key is on `home-host` as a credential sealed by the TPM (decision 4), and its unit
      gives user `mvd` a key of 32 bytes in a `tmpfs` mounted with `noswap`. MVD starts without
      it too ([ADR 0024](../adr/0024-vault-after-restart.md) decision 1).
- [ ] The daily export has a new deploy key on `home-host`; the old one is revoked after the move.
- [ ] The proxy site for `mvd.example.test` on the private address only, with a certificate
      made by DNS challenge, and the security headers, body limit and streaming (`/mcp`,
      Server-Sent Events) of the present one.
- [ ] The local entrance ([signing in at home without internet](../sign-in.md#at-home-without-internet)):
      a fixed address on the home network, a certificate for it, `--local-origin` in the unit, and
      MVD's cookies taken out of requests to the other ports. The maintainer has a
      password and an authenticator app, and has signed in there with the internet cable out.
- [ ] The firewall lets the private network reach the proxy, and nobody the loopback ports.
      If decision 3 keeps the agent entrance, only `prod-host` reaches its port.
- [ ] `home-host` has its own outside watch. MVD's units can leave the watch of `prod-host`
      during the move, or that one reports a failure forever.
- [ ] Checks that measure a loopback address or something only `prod-host` can reach are listed,
      and have another way (its `mvd-agent`, or an address on the private network).
- [ ] Outgoing from `home-host`: mail, the DNS provider, GitHub, web push and the outside
      watch. A provider that accepts the key only from known addresses knows the new one.
- [ ] The list of everything that calls MVD by address instead of by name is empty: agents,
      health checks, forward sign-in of other proxies, vault clients, the backup job. Look too
      for names that are pinned to an address (`--resolve`, hosts files), such as in a timer
      that renews an agent's token on `prod-host`.
- [ ] The backup of `home-host` includes the new directories and follows decision 4. MVD's
      paths can leave the job that fetches copies from `prod-host`; the job stays for the other
      services there. The check on the age of MVD's copies moves along.
- [ ] The DNS record of `mvd.example.test` has a short lifetime (300 seconds) since a day.

## Rehearsal

On `home-host`, with last night's copies, on another loopback port, without timers. The copy
holds real push subscriptions, webhooks and mail settings: start it in a network namespace
without a way out, so that it can wake and mail nobody.

1. Check the copies: `mvd backup verify --database COPY --vault COPY --key-file FILE`.
2. Start `mvd serve` on the copy. Compare with production: number of people, agents, grants,
   folders and items, open incidents, and the head of the audit chain up to the time of the copy.
3. With a token over loopback: `GET /api/core/me`, the menu, a list of vault folders, and one
   value that was put in the vault for this test.
4. If other machines have services with forward sign-in: send one such request through both
   proxies to a stand-in on `home-host` that only shows the headers. MVD reads the original
   address from `X-Forwarded-Host`, and a second proxy that does not trust the first replaces
   it; MVD would then answer 403.
5. Stop it, copy the data back the same way to a scratch directory on `prod-host`, check it there
   and time both directions.
6. Remove both scratch copies and any key file made for this. Write down the times and what differed.

## The move

Pick a quiet hour outside the backup window. Expected standstill: a few minutes.

| # | Where | Step | Good when |
|---|---|---|---|
| 1 | MVD | Tell the people and agents. No open approvals, no paused machine change | the pages are empty |
| 2 | `prod-host` | Stop and mask the timers and then the server; leave the vault key unit running. Take MVD out of the watch there | nothing listens on its ports; no `mvd` process |
| 3 | `prod-host` | Copy database and vault with SQLite's backup, note the SHA-256, and check the copies as user `mvd` with the key in memory. Then stop and mask the vault key unit | `mvd backup verify` is good; the last number of the audit chain is noted |
| 4 | both | Copy over the private network into the empty directories on `home-host` | same SHA-256; owner `mvd`, 0600 |
| 5 | `home-host` | Start the vault key unit, run `mvd backup verify` as user `mvd` with the key in memory, then start the server | `/health` answers, same version |
| 6 | DNS | Point `mvd.example.test` and every other name of this MVD (old vault name, old monitoring name) at `home-host` | both machines and the phone see the new address |
| 7 | `prod-host` | If decision 3 keeps it: the public agent entrance passes to `home-host` | `/mcp` asks for a sign-in there; every other path is 404 |
| 8 | `home-host` | Enable the timers | Settings › Background work has no problem |
| 9 | all | The checks below | all good, or go back |

**Checks right after:**

- [ ] The maintainer signs in with a passkey on the phone and with password and second step on
      a computer.
- [ ] The Vault page opens and shows the test value; an old vault client gets it too.
- [ ] A test mail and a test push arrive.
- [ ] Each machine reports again within a few minutes (`mvd-agent` finds the new address by name).
- [ ] An agent calls a tool over MCP; an OAuth connection renews itself after 15 minutes.
- [ ] A service with single sign-on opens, also one with forward sign-in.
- [ ] Monitoring measures; stop its timer for a moment and see that the outside watch notices.
- [ ] From outside the private network `mvd.example.test` does not answer.
- [ ] The audit log goes on from the same chain: `mvd audit verify DATA/mvd.db` is good, and the
      entry noted in step 3 is still there.

**After 48 hours** without trouble: a backup of `home-host` made at night restores and passes
`mvd backup verify`, and the daily export runs. Old install and data stay on `prod-host`,
stopped and masked.

**After 14 days, on the maintainer's word:** remove from `prod-host` the data, vault, backup
copies, encrypted vault key, units, settings, password files, device list, checkout, proxy
sites and logs of MVD, and revoke the old deploy key. A certificate that other sites use too
stays. The backups made of `prod-host` still hold its vault and encrypted key until they
expire. From then on every copy is in one house: the maintainer accepts that, or first arranges
an encrypted copy elsewhere. Deleting a file on a rented disk is no proof
that it is gone, and `prod-host` had the vault key: replacing the most powerful secrets in the
vault then is the maintainer's choice.

## Going back

- **Before step 6:** stop and mask the server on `home-host`, unmask and start the units on
  `prod-host`. No work is lost, because nobody could reach it. Wakes and pushes that were
  waiting may arrive twice: the server at home sends them as soon as it starts.
- **After step 6, within 14 days:** the move in reverse. Stop and mask `home-host` first, copy its
  database and vault back, check them, start `prod-host` with the same release, point the names
  back. Everything made in the meantime comes along.
- **`home-host` is broken and cannot be read:** restore its last nightly backup on `prod-host`. What
  was made since that night is lost; the maintainer hears which hours. Only when there is no
  such backup does the stopped copy on `prod-host` start.
- Never start `prod-host` while `home-host` may still run: two installs would each wake agents,
  mail and accept vault changes. When `home-host` cannot be reached, take its access to the
  private network away first.

## What the maintainer should know

- When the internet at home is down, MVD and the vault cannot be reached from outside. At home
  they still work on the private network as long as names resolve.
- Programs elsewhere that fetch a secret from the vault at start need the line. Give those a
  copy of their own as a systemd credential, so a restart of `prod-host` never waits for home.
- Services with single sign-on on `prod-host` ask MVD: signing in there waits for home too.
- A power cut at home stops MVD. It must start by itself after a boot, without a person.
  Starting the vault locked would change that: [ADR 0024](../adr/0024-vault-after-restart.md).

## Open

- **Decision 3** (keep or close the public agent entrance) is the maintainer's.
- **Home line down:** should monitoring hold back checks of public sites while its own line is
  down (a check that shows it, and "unknown" instead of "failed")? To be judged from the rehearsal.
- **Order with the hub:** do not move the hub into MVD and MVD to `home-host` in the same week.
  The hub's address is public, so if the hub goes first, decision 3 covers it too.
