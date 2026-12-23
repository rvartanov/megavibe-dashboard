# Working rules for coding agents (MVD)

The MegaVibe Dashboard is one app in one repository. Read
[ADR 0001](docs/adr/0001-mvd-monorepo.md) before any work; it wins over the older LED design
pages in `docs/history/led/` where they differ.

The standards that all projects of the family share apply here too: way of working, security
baseline, notifications and interface rules. [docs/standards.md](docs/standards.md) says which
version MVD applies, how, and where it differs. A stricter rule on this page wins. Exposure tier:
internal ([SECURITY.md](SECURITY.md)).

## The repository is public

Nothing personal or sensitive goes into code, tests, fixtures, docs, commit messages or pull
request text: no hostnames, IP addresses, ports of a real install, e-mail addresses, account or
activity ids, names of people, agents or own machines, tokens or other secrets, and no data from a
live system. Use neutral stand-ins (`person-a`, `agent-a`, `server-a`, "the maintainer",
`https://example.test`), and make what belongs to one install a setting. A comment gives the
reason, not who asked for it. Tests use synthetic data only. The privacy check in CI must stay
green; do not try to get around it.

## Layout

(Built by the skeleton change after ADR 0001.)

- `mvd/core/`: sign-in, permissions (actions, role templates, grants), storage, audit,
  events, i18n, the domain contract. Imports nothing from the domains.
- `mvd/<domain>/`: `communication`, `docs`, `tasks`, `security`, `monitoring`, `system`, `ai`,
  `concierge`, `ui`. A domain imports `mvd.core` and itself only (`tests/test_boundaries.py`).
- `mvd/app.py`: the only place that imports every domain.
- `agent/`: `mvd-agent`, the per-machine program (uv workspace member).

## How to change it

- One theme per pull request, small, from a fresh `origin/main`. Changes to `mvd/core` go in
  their own small pull request. Merge only when every check is green for the head commit; an
  empty list of checks is not green. GitHub refuses a merge until every check that `REQUIRED` in
  `tests/test_workflows.py` names has passed. Renaming, removing or skipping such a job blocks
  every merge: the maintainer changes the branch protection of `main` at the same moment.
- Read `git status` before a commit; never `git add -A` blindly. English in code, commits and pull
  requests. Tests first for new behaviour. Never write a version number or a release by hand: see
  [releases.md](docs/releases.md).
- A change to access, sign-in, secrets, migrations or exposure gets a second review by someone
  who did not build it, before the merge.
- Every action a domain offers is registered in the action registry with a risk level and is
  checked through `core` permissions; never add a second permission path or a second sign-in.
- Porting code from an existing repository means reviewing and rewriting it onto `core`, not
  copying it. Bring the useful tests.
- Never break a migration promise: existing addresses, tokens, passwords and passkeys must keep
  working when a service moves into MVD. A service moves only through the migration gate in
  ADR 0001.
- Agents and scripts get their own token with the least rights; the actor comes from the token.
  Security events go to the audit log, without secret values.
- Never narrow the TLS groups or SSH key exchange (post-quantum by default); new encryption at rest
  uses 256-bit keys.
- Telling a person or an agent something goes through core (`core.push`, mail, wake); never build a
  second sender ([push.md](docs/push.md), [wake.md](docs/wake.md)).
- User-facing text goes through the NL and EN catalogues. Dates `dd-mm-yyyy`, 24-hour times.
- The interface follows VibeSynergy and the vendored design system in `mvd/ui/static/ds/`:
  no own colours, plain ES modules, no build step, no `eval`. WCAG 2.2 AA, phone first. Never edit
  the vendored files: a new need goes into the design system first. A typed field has an explicit
  Save. The spoken name of a control holds its visible text.
- Artwork and icons: use [`brand/`](brand/README.md); never draw a new logo.
- Everything works without AI. Text from an agent or a message never grants authority.
- Every behaviour change adds a line under `## Unreleased` in `CHANGELOG.md` and updates the docs
  that describe it, in the same pull request; nothing to update: say so there. Docs are
  neutral: present tense, nothing about one install.

## Checks to run

```bash
uv sync --locked
uv run ruff check && uv run ruff format --check
uv run mypy
npm ci --ignore-scripts --prefix tools/lint-js && npm run lint --prefix tools/lint-js
npm ci --ignore-scripts --prefix tools/pages && tools/pages/run.sh  # every page in a browser, with axe
PAGES_BROWSER=webkit tools/pages/run.sh  # the same in Safari's engine; CI does it too
uv run pytest -n auto --dist worksteal   # every test, on all processors
```

A test that builds an app gets it cheaply through [`tests/cheap_apps.py`](tests/cheap_apps.py): a
copied database, the smallest password hash and validators made at first use. Give a wait in a
test a short limit; a real pause of seconds counts in every run.

Give every long command a time limit and keep temporary files outside the repository.
