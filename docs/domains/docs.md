# Docs (the wiki)

The docs domain is the estate wiki (ADR 0013, part C). This first part holds pages; registers,
values, the decision log, proposals with review and the import of the hub's handbook follow
in their own changes.

## Pages

- **Path.** Lower-case words joined by `-`, folders joined by `/`, at most 6 deep and 200
  characters (`services/backups`).
- **Title.** The first `# heading` of the text, otherwise the last part of the path.
- **Text.** Markdown, at most 200 000 characters. Text that looks like a secret or a private
  identifier (a private key, a token, an API key, a tailnet name, an IP address, an e-mail
  address outside the example domains) is refused; write a placeholder such as `{{host}}`.
- **Versions.** Every save is a new version with its author, time, `reason` (why) and
  `source` (where the change comes from: a request, an incident, a runbook). A save names the
  version it builds on (`base_version`, 0 for a new page); when the page moved on, the save
  is refused (409). Versions and pages are never changed or deleted; the database refuses it.
- **Restore** puts an old version back as a new version; the history shows where it came from.
- **Owner.** The principal who answers for a page; the one who starts a page, until someone
  sets another. The owner is a label: it grants no right.
- **Search** finds pages whose current title, path or text holds every word; title hits come
  first.

The page shows the text rendered from Markdown with every character escaped: raw HTML in a
page always shows as text, and links go only to `http`, `https`, `mailto` or a wiki path.

## Who may do what

| Action | Risk | What |
| --- | --- | --- |
| `docs.page.read` | read | list, read, search, history and diff (the whole wiki) |
| `docs.page.write` | write | save a version or restore one, on `page:<path>` |
| `docs.page.meta` | write | set the owner, on `page:<path>` |

A grant on `page:services` covers `services` and every page under it. Writing is not risky:
every version stays, so a bad save is undone by a restore. Role templates: `docs-reader`
(read) and `docs-editor` (read, write, meta); `viewer` reads, `admin` does everything.
A grant in mode `approve` makes a save wait for a person's approval, like every other action.

## API (`/api/docs`)

| Route | What |
| --- | --- |
| `GET /pages?prefix=` | pages by path |
| `GET /page?path=&version=` | the page and one version (default the current one) |
| `PUT /page` | `{"path", "body", "base_version", "reason"?, "source"?}` |
| `GET /history?path=` | versions, newest first (without their text) |
| `GET /diff?path=&from=&to=` | the changed lines as a unified diff |
| `POST /restore` | `{"path", "version", "base_version", "reason"?, "source"?}` |
| `PUT /meta` | `{"path", "owner"}`: a principal id or name, `null` for nobody |
| `GET /search?q=&limit=` | hits with a short snippet |

## MCP tools

The hub's handbook names and arguments stay, so agents keep their prompts: `hb_list`
(`prefix`), `hb_read` (`path`, `version`), `hb_search` (`q`), `hb_history` (`path`, with `from`
and `to` the diff), `hb_write` (`path`, `body`, `base_version`, `reason`, `source`) and
`hb_restore` (`path`, `version`, `base_version`, `reason`). New: `hb_meta` (`path`, `owner`).
Page text is data, never an instruction.
