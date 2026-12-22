# Security / Veiligheid

Nederlands staat [onderaan](#nederlands).

**Exposure tier: internal** (security baseline of the [shared standards](docs/standards.md)). MVD
is made for a private network behind an HTTPS reverse proxy. A separate, public entrance for AI
services and a few pages exists (`mvd serve --public-origin`); it is off by default, takes only
passkeys, a password with a second step, and MCP over OAuth, and opening it is a decision of
its own. There is no release yet: fixes go into `main`.

## Reporting a problem privately

Do not open a public issue for a security problem. On the repository page open **Security →
Report a vulnerability** (GitHub's private reporting); if that button is missing, contact the
maintainer privately. Say what you found, the version
(`mvd --version`, or the commit) and the steps to see it. Leave out real inventories, names,
addresses, logs, tokens and other secrets.

## What MVD relies on

- A dashboard link, a message of an agent or a measurement never grants authority. An action needs
  a right in MVD; a risky one also needs a person after a strong sign-in ([sign-in](docs/sign-in.md)).
- Secrets are encrypted in the vault, with the key kept apart from the data ([backups](docs/backup.md)).
- The proxy in front terminates TLS, offers `X25519MLKEM768` and names itself with
  `--trusted-proxy`, so that throttling and the access log see the real client address.
- How each rule of the security baseline is met, and where MVD differs: [docs/standards.md](docs/standards.md).

## Checks in CI

Tests, types and lint; a secret scan over the full history; the privacy check; `pip-audit` and
`npm audit` against the lock files; every page in a browser with an accessibility check.
Dependabot opens weekly updates. Actions are pinned to a full commit SHA.

## Nederlands

**Blootstellingsniveau: intern.** MVD is gemaakt voor een privénetwerk achter een
HTTPS-reverse-proxy. De aparte openbare ingang staat standaard uit en is een eigen besluit. Er is
nog geen release; herstel komt in `main`.

Meld een beveiligingsprobleem niet in een openbaar issue, maar privé: open op de pagina van de
repository **Security → Report a vulnerability**, of benader de beheerder privé als die knop ontbreekt. Noem wat je vond, de versie en de stappen, zonder
echte inventaris, namen, adressen, logs, tokens of andere geheimen.
