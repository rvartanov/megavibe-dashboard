# ADR 0020: Files with a message or a task, and a drop box

- Status: accepted for building, 22-12-2026; all steps are built
- Issue: #156, carried over from the hub
- Builds on: [ADR 0003](0003-roles-and-entities.md) (rights),
  [ADR 0013](0013-entrances-hub-and-wiki.md) (conversations, public entrances),
  [ADR 0015](0015-tasks.md) (tasks)
- Nederlands: [0020-files.nl.md](0020-files.nl.md)

## Context

A screenshot, a log or a document has to go along with a message or a task, for people and for
agents. And someone must be able to hand over a file without seeing what others left there.
Today people paste text or use another service, outside MVD's rights and audit.

A file is the most dangerous thing MVD would store: it can hold a page that attacks the reader's
browser, text that tries to instruct an agent, or something private in a place that is copied
every night.

## Decision

### A. What a file is

1. **A file belongs to one thing**: a message, a task or a drop box. It has a name, a size, a
   recognised type, who added it and when. It is never changed: a new version is a new file.
2. **One small part in core** (`mvd/core/files.py`) stores and serves files. Core knows no
   conversations or tasks: a domain registers a **file host** for its kind of thing, which
   answers two questions, "may this caller read it" and "may this caller add to it".

### B. Who may read

3. **The same right as the message or task, checked on every request.** Whoever loses access to
   the conversation or the board loses the file. Knowing an id or an address gives nothing, and
   a refusal looks like "no such file". There are no public or signed links.
4. **Adding is part of writing.** Attaching to a message needs the right to write in that
   conversation, to a task the right to change it. No separate permission to forget.
5. **Upload first, attach after.** An upload is a draft that only its uploader can read. Sending
   the message with the file's id attaches it, in the same transaction; a draft that is never
   attached is removed after 24 hours.
6. A **link** to a message or task elsewhere (ADR 0015) never passes its files on.

### C. Serving without danger

7. **Always a download, never a page on MVD's own address.** Every file goes out as
   `application/octet-stream` with `Content-Disposition: attachment`, `nosniff` and a content
   security policy that allows nothing and sandboxes it.
8. **One exception: a picture in the page.** A PNG, JPEG, GIF or WebP, recognised by its first
   bytes and never by its name, is served with that image type so MVD can show it in an `<img>`.
   The other headers stay, so opening its address still downloads it. SVG, HTML and PDF are
   only ever downloads.
9. **Names and contents are untrusted data.** A name is cleaned (no path, no control or
   direction characters, at most 200 characters), shown as text, and never used as a path on
   disk. Neither name nor contents go into the audit; it holds the id, the size and the thing it
   belongs to. An agent gets a file's text as data, never as an instruction.
10. **No virus scan, and MVD says so** next to a download from someone else. A scanner such as
    ClamAV needs a gigabyte of memory or more and catches little of what is aimed at one estate. It
    can be added later between upload and attach.

### D. Limits

11. Defaults, on the Settings page: 25 MB per file, 10 files per message or task, 1 GB per
    person or agent and 5 GB in all. An upload also stops when the disk would get below 10% free.
    The limit is counted while the file streams in, not taken from what the sender says.
12. Any type may be stored: a list of allowed types gives false safety when nothing is opened on
    MVD's address.
13. **Kept until someone removes it.** The uploader, or whoever may manage the conversation or
    board, removes a file: the contents go, and a line stays with who removed it and when. A
    drop box empties itself (19). Nothing else is removed by itself; a full quota asks a person.

### E. At rest and in the backup

14. **Outside the database, encrypted.** Contents are files with a random name under
    `files/` in the data directory, mode 0600; the database holds the rest. Each file has its own
    random key and is encrypted with AES-256-GCM in pieces of 1 MB, each bound to the file, its
    place and whether it is the last one, so pieces cannot be swapped or cut off.
15. **Its own master key**, a systemd credential `files-master` under the same rules as the vault
    key, that wraps the file keys. It is not the vault key: a fault in one does not open the
    other. Without the key files are switched off and Settings says so. A key inside the data
    directory would protect nothing, as the backup would hold both.
16. **Backup: first the database, then `files/`.** Contents are written before the row that names
    them, and removed contents stay on disk for seven days, so every row in the copy has its
    file. `mvd files check` compares the two and can decrypt a sample, also on a restored copy.
    The master key is backed up elsewhere, like the vault key.

### F. The drop box

17. A **drop box** has a name, a line on what it is for, and receivers (a person, a role or a
    group). Two actions with the scope `dropbox:<name>`: `files.drop.send` and
    `files.drop.read`; a third, `files.drop.manage`, makes and changes boxes.
    Reading counts as a change, so that a look-only role does not have it. The receivers of a
    box are who is told; that gives no right, and each must be able to read.
18. **One way.** A sender sees a receipt of their own deliveries (when, size, whether it was
    fetched), not the contents again, and not that others left anything. The receivers see all.
    There is no list, count or error that tells a sender about somebody else's delivery.
19. A delivery is told to the receivers like a task is (wake or push, without the name or text),
    every download is recorded in the audit, and a delivery is removed 30 days after all its
    files were fetched. One that nobody fetched stays, with a Concierge case after 14 days.
20. **Only people and agents with an MVD account send.** A box for outsiders needs a public
    upload address and is a decision of its own, not a setting. For a password or key the box
    points to the vault.

### G. API and tools

21. `POST /api/core/files` streams the raw body (name in a header, no form parser), then
    `GET` and `DELETE /api/core/files/{id}`. Messages and tasks take a list `files`.
22. MCP: `file_add` (contents in base64, up to 1 MB), `file_read` (text up to 100 kB in parts, a
    picture as a picture, otherwise name, size and the address to fetch it with the agent's own
    token), `file_remove`, `dropbox_send` and `dropbox_list`. The same checks as the API.
23. Files are not on a public entrance beyond what MCP gives, and the hub's `/v0` listener
    names them only: the hub never had them.

## Alternatives

- **Contents in the database.** One thing to back up, but every nightly copy and check then
  carries every file, and a large write holds up everything else.
- **A separate file service or object storage.** Another sign-in, another set of rights and
  another backup for a few gigabytes.
- **A second address for untrusted contents.** What large sites do to show any file safely. It
  needs a second name and certificate and sign-in across the two; downloads only make it
  unnecessary. It is the way to go if documents must ever open inside MVD.
- **A drop box the server cannot read** (sealed to the receiver's own key). Stronger, but a lost
  key loses the files, and an agent or a role has no private key to keep. Not now.
- **Removing files after a fixed time.** Keeps the disk small but loses the screenshot under an
  old decision without anyone choosing that.

## Consequences

- One more key to set up, keep and restore; an install without it works, without files.
- The data directory can grow by 5 GB, and the backup chain with it.
- A leak of the data directory or the backup alone shows sizes and names of files, not contents.
  Names stay readable in the database, like message text.
- A person with the right to read can always save a copy; removing a file does not undo that.

## Build order

Each step is its own pull request; steps 1, 2 and 4 need an independent review.

1. Core: encrypted storage, key, limits, drafts, `mvd files check`, serving headers.
2. Files with messages, API, tools and page; then the same for tasks.
3. Settings (limits, status of the key) and the backup and restore steps in the docs, with one
   rehearsed restore.
4. The drop box.
