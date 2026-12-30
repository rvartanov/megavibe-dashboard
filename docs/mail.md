# Mail to a person through MVD

Nederlands: [mail.nl.md](mail.nl.md). Short messages to a phone: [push.md](push.md).

An agent or a person can mail someone who has an MVD account, without knowing their address.

## Sending

- MCP tool `mail_person` with `to` (a person's name), `subject` (one line, at most 150
  characters), `text` (plain text, at most 5000), optional `link` (one `https://` link) and
  `urgent`.
- `POST /api/core/mail/send` with the same fields.
- Needs `core.mail.send` on `principal:<id>` (or unscoped); `urgent` also needs
  `core.push.urgent` for that person. In mode `approve` the person who decides sees the whole
  mail. No role template has it: give it by name.
- At most 10 mails per sender per person per hour; more are refused with `429`.
- Refused with `422`: someone who is not an active person, a person without a confirmed mail
  address, or a server without mail (Settings › Mail). The answer never has an address.

## What the person gets

- The mail goes only to the address they confirmed in MVD, looked up again when it is sent.
- The subject starts with who sent it (`agent:agent-a via MVD: ...`). The mail opens with a
  fixed line in Dutch and English that names the sender; everything below the line is theirs.
- When the sender is blocked or loses the right before the mail goes out, it is dropped.
- During the quiet hours of **Notifications** a mail waits until they end, unless it is urgent.

## How it works

- The server's loop sends waiting mail every 20 seconds. A mail that fails is tried up to
  eight times, with growing pauses (at most an hour), and then dropped.
- When it is sent or dropped, its subject, text and link are blanked in the queue. The audit
  log has ids and the length only. An approval request keeps the text it was decided on.
- A mail that the mail server accepted counts as sent, also when closing the connection fails.
- If the server stops exactly between sending a mail and recording that, the mail goes again
  after ten minutes.
