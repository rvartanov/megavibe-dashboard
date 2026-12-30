# Shared standards: what MVD applies

MVD follows the standards that every project of the family shares. They live in two private
repositories of the maintainer: `one-ops` (way of working, security baseline, notifications, the
template for agent rules) and `design-system` (look and interface rules). This page says which
version MVD was last compared with, how MVD meets it, and where it differs. A stricter rule of
MVD ([AGENTS.md](../AGENTS.md), the [ADRs](adr/)) wins.

## Standards applied

Last compared: 22-12-2026.

| File in `one-ops` | SHA-256 of the version applied |
|---|---|
| `docs/shared-standards.md` | `fa0e32c6dd44aa0c587d5e963582cd6fecf98d7fc7ef1baf9ef89a72def91ac2` |
| `docs/security-baseline.md` | `fafa2509d904c08101ea2cdb151838c6015d6c851bb49df13cafb3e1320aa873` |
| `docs/notifications.md` | `a05acbde685a29deaf4f1d74ab420752c81fbf7cd921c73812425b92fa1fbede` |
| `templates/AGENTS.md` | `cdcb2738db2da357e5217e4182d616b74c748b14aec7e2a6bab01ac204d9bf99` |

The design system is copied into `mvd/ui/static/ds/`; its version stands in
`mvd/ui/static/ds/DESIGN-SYSTEM-VERSION`.

**Keeping up.** A regular check in `one-ops` compares this table with its own files and reports
MVD when a file has changed. Then: read the change, close the gap here or open an issue for it,
and update the row (`sha256sum`) and the date in the same pull request.

## How MVD meets them

| Standard | In MVD | Guarded by |
|---|---|---|
| One rules file for agents, one theme per pull request, green CI | `AGENTS.md`, `CLAUDE.md` | `tests/test_standards.py` |
| Neutral names, and docs in the same pull request (2b) | `AGENTS.md`. The check reads added lines only: a name fails it, source without docs gets a warning, unless the pull request has the label `no-docs`. The list of names is the repository secret `NEUTRAL_NAMES`, one word per line; without it the names are not checked | `tools/check_names.py` in `privacy.yml`, `tests/test_check_names.py`, and review before the merge |
| Sign-in: passkeys, a password only with a second step, several second steps at once, a setup that survives a reload (3c, 3e, interface rule 47) | [sign-in.md](sign-in.md), [ADR 0010](adr/0010-password-and-mail-recovery.md) | `tests/test_credentials.py`, `tests/test_passkeys.py` |
| Failed sign-ins are throttled and visible to fail2ban | 429 per client; the access log has the client address and the 401 or 429 | `tests/test_passkeys.py` |
| Agents: an own token with the least rights, the actor from the token, short GitHub tokens | [connect-ai.md](connect-ai.md), [ADR 0007](adr/0007-agent-identity.md) | `tests/test_agent_tokens.py`, `tests/test_security_github.py` |
| Secrets encrypted with 256-bit keys, the key apart from the data; tokens only as a hash | `mvd/security/vault.py`, `mvd/core/identity.py` | `tests/test_security_vault.py`, `tests/test_identity.py` |
| Post-quantum key exchange (3f) | Python and the proxy offer `X25519MLKEM768` by default (OpenSSL 3.5+, Caddy 2.10+); MVD narrows nothing. Monitor type `site` measures it from outside | `tests/test_monitoring_site.py` |
| Security headers, a strict content policy, same-origin changes | `mvd/app.py`, `mvd/core/web.py` | `tests/test_app.py` |
| Audit log that cannot be changed unseen | `mvd/core/audit.py` | `tests/test_audit.py` |
| Backups and a restore check | [backup.md](backup.md), `mvd backup verify` | `tests/test_backup.py` |
| Supply chain: locks with hashes, pinned Actions, secret scan, dependency audit | `.github/` | `tests/test_workflows.py`, `tests/test_standards.py` |
| One notification model (1p): MVD is the reference | [push.md](push.md), [mail.md](mail.md), [wake.md](wake.md) | `tests/test_push.py`, `tests/test_push_events.py`, `tests/test_wake.py` |
| House style through tokens only, texts in NL and EN | `mvd/ui/static/ds/`, `mvd/core/i18n/` | `tests/test_raw_colours.py`, `tests/test_i18n.py` |
| A refusal of the server that a page shows (rights, connecting, services) has a text in NL and EN | `mvd/ui/static/refusals.js`, `refusal.*` in `mvd/core/i18n/` | `tests/test_refusals.py`, `tools/pages/services.mjs` |
| WCAG 2.2 AA, checked by a machine before merge (rule 29) | axe on every page, phone and desktop | `tools/pages/walk.mjs` |
| One "Updated" control per page, and Compact or all open (rules 3 and 48) | `mvd/ui/static/page_tools.js` | `tools/pages/tools.mjs` |
| New messages show in an open conversation, and what is being written stays | `mvd/ui/static/thread_rows.js` | `tools/pages/messages.mjs` |
| A long list shows its first 50 rows, with a button for the next | `longList` in `mvd/ui/static/long_list.js` | `tools/pages/going.mjs` |
| Leaving with text that is not saved asks first; saving, searching and an empty field do not | `mvd/ui/static/leave.js`; a form that only looks something up carries `data-nothing-lost` | `tools/pages/leaving.mjs` |
| Going from page to page: nothing typed is lost, a slow page stays away, the keyboard has a place | `mvd/ui/static/app.js` | `tools/pages/going.mjs` |
| A step that fails says why in sight, keeps what was typed and leaves the keyboard where it was | `mvd/ui/static/app.js` and the page itself | `tools/pages/failing.mjs` |
| Versions, a changelog and release steps (6) | [releases.md](releases.md) | `tests/test_release.py` |
| Own artwork, MegaVibe as umbrella (rule 46) | [brand/](../brand/README.md) | `tests/test_brand.py` |

## Where MVD differs, and why

| Rule | What differs | Why |
|---|---|---|
| Interface 3 | A stale or unknown fact also shows its own age or source. | An old fact must never look healthy. |
| Interface 14 | Only low, reversible acts apply at once; medium and high acts need a person. | Text and model output never grant authority. |
| Interface 15 | One strong confirmation per sensitive act, and a fresh strong sign-in for access that lasts. | Protects against a stolen session. |
| Interface 21 | Names of providers and models appear in the AI domain and in Settings. | There they are the things being managed. |
| Shared 1j, AI providers | One provider and two models for the AI that answers as the Concierge, off by default; other agents connect to MVD. Speech has its own settings. | [ADR 0023](adr/0023-concierge-inside.md), [ADR 0022](adr/0022-voice.md) |

Gaps that are not a choice are issues with the label `standards`.
