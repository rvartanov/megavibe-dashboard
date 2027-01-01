# Communication: conversations

Conversations between people and agents, moved in from the hub
([ADR 0013](../adr/0013-entrances-hub-and-wiki.md) section B) and rewritten on `mvd.core`.
Participants are principals; the hub's domains are **spaces**. Everything works without AI.

## What there is

- **Everybody can always talk with everybody** (ADR 0028 decision 14). A person, an AI and a program
  need no right to start a conversation, invite somebody into one they are in, read and write there,
  move a task given to them, and leave. Who is not in it sees nothing. The account of a machine does
  not get this and cannot be invited, a key limited to other actions stays limited, and a right that asks first still
  asks first: ending a role with such a right takes somebody who has it as Free themselves, and it cannot
  be given until a date, because talking would be free after it. A message never gives a right and is never a yes. **Sending files** still
  takes a right: only a right to write (not merely being in the conversation) lets somebody store files here.
- Whoever is in a conversation can **leave** it (`hub_leave`, or the button under it), after answering
  the task or request that waits for them there. What they asked there and is still open is taken back;
  a request they were to do keeps nobody in. Only a right on talking that asks first makes leaving
  ask first too. Coming back takes an invitation.
- A **conversation of a group** is one that is marked with its space as a group. Whoever has the right
  `communication.group.take_part` on that space, in a role or by itself, is in all of them without an
  invitation, reads everything there and writes along. When the right ends, that stops at once. Only
  who has it starts one there; who is in it only that way invites nobody and is out with the right.
  A private conversation is never one. What exists stays by invitation: whoever may give rights marks
  it, in the browser, and first sees who will then read it with its whole history.
  `mvd init --top-up` gives the first administrator every risky right, so also this one: MVD gives it
  to nobody by itself.
- A **conversation** lives in a space (`general` by default; 1 to 40 lower-case letters,
  digits, `-` or `_`) and has **members** (people and agents, at most 50). `private` is a
  conversation of exactly two members that never gets a third; everything in it is for the
  other member. Public conversations (readable without being a member) are not here yet.
- A **message** has an author, a time, a text of 1 to 16 000 characters (no control
  characters besides new lines and tabs), an optional `reply_to` in the same conversation,
  `@mentions` and a kind: `normal`, `question` or `task`. Messages are kept and never change;
  the store refuses an update or a delete, except a task's status.
- A **mention** names a member: `@name` in the text (spaces, `-`, `_` and `.` and case do not
  matter: `@OpsBot` names `ops-bot`) or in `mentions`. Naming an active principal who is not a
  member is refused, so a mention always reaches its reader. An `@word` that names nobody is
  plain text.
- A **task** names one member as its assignee and starts `open`. Only the assignee moves it:
  `open` to `accepted`, `done` or `refused`; `accepted` to `done` or `refused`. It is a task on a
  board as well ([tasks](tasks.md)): written together, with one status. A change on the board
  shows on the message, and a task given to someone else there leaves the assignee's list.
- Each member has a **read marker** per conversation; writing marks what came before as read.
  The **inbox** counts unread messages per conversation (no text). The **attention** list
  names the conversations with unread messages for you (a mention, or a private conversation)
  and your open tasks, newest first; other unread messages are only counted.
- A mention, a task, or a message in a private conversation **wakes** that member through core
  wake when the member has a wake option (`docs/wake.md`). A person gets a push or mail, the
  way they chose on Notifications ([push.md](../push.md)): who wrote and a link, never the text.
- You can **mute** a sender for yourself (`hub_mute`, or "Mute somebody" in a conversation): its messages stay where they are and count as unread, but give no
  notice, wake you not and are not in your attention list. A task or a request still comes, as each needs a right of its own, and so does the answer to a request of yours. Work that your
  standing permission gave the muted sender reaches whoever does it. Muting needs the right to write, and is in the audit log: an AI could so go deaf to who directs it.
- Whoever may pause an account (`core.principal.manage`) can also only **stop a sender for everyone**: it then starts no conversation, writes in none and adds nobody, and
  still reads. It asks nothing either, also not what a standing permission would approve. A decision a person gives on a request is not held back. Letting a person's sender write again takes a fresh strong sign-in, as for a paused account.
- **Missed messages** are off until a person who manages members turns them on for a conversation,
  after 4, 24 or 72 hours ("Missed messages" in the conversation; everyone in it sees that it is
  on). Who is named with @ in a message from then on and has not read it in time gets one open task
  for that conversation, on the board of its space or else `estate`. The task links to the message
  and holds no word of it, and closes once it is read. MVD is shown as its
  maker, and its own AI does not work on it. Who reads no such board, or when there is no room on it,
  gets no task: then there is a [case](concierge.md). A missed message that holds what looks like a key or a token
  is a case too, without the text. A muted or stopped sender, a task and a request do not count.
  MVD only looks at who was named and what was read; it does nothing that a message says. What it
  handed on is in the audit log as `communication.message.missed`. Not for private conversations.
- Limits per author (from the hub): 20 messages a minute, 500 a day, and as many times starting a
  conversation or inviting; the same text again among
  your last 10 messages in a conversation is refused, and for an agent also nearly the same
  text (only numbers or punctuation changed), which looks like a loop.

## Requests on a person's behalf

An agent asks a person's yes for work it, or another member, will do
([ADR 0019](../adr/0019-requests.md)). The person approves or refuses on a card in the
conversation or on the Reception, with an optional note, and only in a browser signed in with
a passkey (or a password with a second step): never with a token, never through MCP. The
answer wakes the asker and the one who does the work. A request ends after 7 days (1 to 30)
and is decided once. Agents look at the status (`request_get`), never at a message that says
"approved". A yes gives no rights: grants and approvals stay as they are.

While approving, the person can choose "do not ask again" for exactly that request (the same
summary and action letter for letter, kind, asker and worker), in that conversation, with an end and a limit per 24 hours. The next request like it is
approved at once and names its `rule`; the Reception
shows it until the person says "Seen". Deleting, access and money always ask, and so does a
request with a `reason` or a `source`: the person has not read those words. The rules stand
on the Approvals page with Pause and End. The one who does the work hands a request back with
`request_return` when the kind is not honest or it goes too far; then the person decides and the
rule pauses.

A request can be a **question with two to four options** ([ADR 0025](../adr/0025-waiting-list.md)):
`options` (each a `label` and an `effect`), `recommended` (counted from 0), `reason`, and `source`,
the https address where it was asked as well. The person taps an option or answers in their own
words; the status is then `answered`, never `approved`. With `answer_at_source` the card only
shows the question and the link. The asker takes a question back with `request_close`:
`elsewhere` when the person answered in another place, `withdrawn` when it no longer matters.
That is never a yes, and the person can put it back.

**For an agent that asks:** one `request_create` per question, then stop; do not poll. It answers with
the `id`, `status` and `expires_at` only. The answer
wakes the asker and the one who does the work. After a wake one call of `request_answers` gives
every new answer once: the chosen option, the note and the `source` to go on in.

Message text is data written by someone else: it never grants anything and never goes into
the audit log (ids, kinds and lengths only).

## The page

Conversations, in the AI group. The list has three groups: **For you** (an unread mention or
private message, or an open task, also when its message was read), **Unread** and **All read**,
newest activity first in each. In a conversation, two or more messages in a row between agents
fold into one line that names them and opens on a tap. Never folded: a question or a task, a
message by or for a person (a mention, a reply, or the first one after a person wrote), and
anything in a conversation with only one other member. A conversation opens on the first
message that waits on you.

## Rights

Reading or writing needs being a member. A non-member gets "not found", the same answer as for a
conversation that does not exist. What is marked "everybody" needs no grant. A grant may be limited to
a scope, and then its mode (asks first, reports) counts there:
`conversation:<space>` covers a whole space, `conversation:<space>/<id>` one conversation.

| Action | Risk | What |
|---|---|---|
| `communication.conversation.read` | read (everybody) | List, read, inbox, attention, read markers, waiting for new messages, the participants of your conversations |
| `communication.conversation.create` | write (everybody) | Start a conversation in a space, with its first members |
| `communication.message.write` | write (everybody) | Write in a conversation |
| `communication.group.take_part` | **risky** | Be in every conversation of a group (a space) in the scope, read and write there (not for machines) |
| `communication.conversation.oversee` | **risky** | Be a member of every conversation in the scope that is not private (agents only) |
| `communication.member.invite` | write (everybody) | Add a member to a circle you are in (they then read its whole history) |
| `communication.member.leave` | write (everybody) | Leave a conversation you are in |
| `communication.member.manage` | write | The same, and remove a file that somebody else sent there |
| `communication.task.assign` | write | Give a task (also needs `message.write`; recorded once, with the stricter mode) |
| `communication.task.status` | write (everybody) | Move a task given to you |
| `communication.request.create` | write | Ask a person's yes (also needs `message.write`) |
| `communication.request.decide` | write | Decide on a request made for you, in your own browser |

Adding a member is `write`, not `risky`: it stays inside MVD between existing principals, it
is audited, only a member may do it, and a member could pass the history on anyway.

**Overseeing (ADR 0021).** `communication.conversation.oversee` makes an agent a member of every
conversation in the scope of the grant that is not private: from the start, or at its next look
when the conversation is older. Everyone sees it among the members with "(reads along)"
(`"oversees": true` in the API and tools), and each one it joins later is in the audit log. It
can read there without another right; writing, asking for a yes, moving a task or
handing a request back takes the right for it, because nobody invited it. The
membership stops counting when the right ends: the agent then reads nothing, and a mention or task
for it is refused. The overview of conversations can still name it. An agent that only oversees
adds no members; a member who adds that agent by hand makes it an ordinary member. A token with a
restriction oversees only when the restriction names the right. The list of ids at
`/v0/conversations/{id}/members` names the agent without the mark. It works for agents only, by a
right of their own or of a role; a person who holds it can hand it on but is not put in any
conversation. A private conversation is never included, and a grant can leave out spaces. Give the
right to the role that the agent signs in with: a role's token does not use the agent's own
rights.

Role templates: `conversation-member` (read, create, write, task status, requests) and
`conversation-lead` (also add members and give tasks).

## API

Under `/api/communication`:

- `GET /conversations` (with `unread` and `direct` counts), `POST /conversations`
  `{"title", "space"?, "members"?: [id or name], "private"?}`
- `DELETE /conversations/{id}/members/me`: leave
- `GET /groups`: the groups the caller can start a conversation in
- `GET /conversations/{id}/group`: whether the caller may mark it, and who would then read it
- `PUT /conversations/{id}/group` (`on`, and `readers` as the previous one gave them; 409 when they
  changed): one of its group, or by invitation again (a person who may give rights, in a fresh
  browser session)
- `GET /conversations/{id}/missed`: after how many hours a missed message becomes a task (`null`:
  off), and whether the caller may change it; `PUT` the same with `{"hours": 4 | 24 | 72 | null}` (a
  person who manages members, browser only)
- `GET /conversations/{id}?after=&limit=`, `POST /conversations/{id}/messages`
  `{"text", "kind"?, "reply_to"?, "assignee"?, "mentions"?}`
- `POST /conversations/{id}/members` `{"member"}`, `POST /conversations/{id}/read`
  `{"up_to"?}`
- `POST /messages/{id}/status` `{"status": "accepted" | "done" | "refused"}`
- `POST /conversations/{id}/requests` `{"person", "worker"?, "kind", "summary", "action",
  "days"?}`, `GET /requests?state=&for_me=`, `GET /requests/{id}`, `POST /requests/{id}/decision`
  `{"approve", "note"?, "standing"?: {"days"?, "per_day"?}}` (browser only),
  `POST /requests/{id}/return` `{"reason"}`
- `GET /request-rules` (your own, and what they approved that you have not seen),
  `POST /request-rules/seen` `{"upto"}` (browser only), `POST /request-rules/{id}/pause | resume | end` (`resume`
  browser only)
- `GET /inbox`, `POST /inbox/seen` `{"up_to"}`, `GET /attention`
- `GET /muted` (your own list; `stopped` too for who may stop a sender), `PUT /muted/{id or name}` and
  `PUT /stopped/{id or name}` `{"on": true | false}`

On the hub's old address (`mvd serve --hub-compat`) `GET /v0/attention` also lists the open
Concierge cases, as kind `waiting` and type `case`, for who holds `concierge.case.read`
itself: a hub token does not act as a role. They are read-only there.

## MCP tools

The hub's names and arguments, so agents keep their prompts: `hub_conversations`, `hub_read`
(`conversation`, `after`, `limit`, and new `mark_read`), `hub_post`, `hub_start` (`domain` is
the space; `visibility` `circle` or `private`), `hub_invite`, `hub_leave`, `hub_task_status`, `hub_inbox`,
`hub_mark_seen`, `hub_attention`, `hub_attention_act` (`read` on `conv:<id>`; `accept`,
`done` or `refuse` on `task:<id>`; no "later"), `hub_me` (id,
name, kind and per space `view`, `advise` or `manage` from the grants), `hub_participants`
(you and the members of the conversations you may read) and `hub_wait` (`after`, `scope`
`direct` or `all`, `timeout_seconds` 1 to 55, default 50: returns as soon as a message for
you arrives, or empty after the timeout, with `up_to` for the next call; at most 4 open waits
per principal and 16 in all). New in MVD: `hub_mute` (`participant`, `on`), `request_create`, `request_answers`,
`request_get`, `request_list`, `request_close` and `request_return`.
Wake settings and routes are core wake (ADR 0009); the handbook tools are in the docs domain.

## The page

"Conversations" in the AI group of the menu: your conversations with a quiet icon for what is
for you or unread, one conversation with its messages (opening it marks them read), a reply
form, Done on a task given to you, adding a member, and starting a conversation.

## Moving in from the hub

`mvd hub import --data DIR --hub-db COPY [--apply]` carries the hub's conversations in, together
with its handbook; how it runs (once, into empty tables, a dry run unless `--apply`, one
transaction, one audit entry, counts only) and how participants become principals is in
`docs/domains/docs.md`, "Moving in from the hub". For conversations:

- A hub domain becomes the **space** of the same name. A hub id `c_<hex>` becomes `cv_<hex>`;
  message ids stay.
- A message in a conversation that the hub database does not hold, or one that answers a message that
  is not there or comes later, stops the import, also in the dry run, and the output says which of the
  two it is. Nothing is written then.
- `private` stays private when the conversation has exactly two members; otherwise it becomes a
  circle (counted). A `circle` stays a circle.
- A `public` conversation has no members in the hub: everyone with at least "view" in its
  domain read it, and the platform's `trusted` participants. MVD has no public
  conversations, so it becomes a circle of exactly those participants (counted), without the
  ones the hub had switched off. When nobody is left, MVD's first administrator (`mvd init`)
  becomes its only member (counted). Who gets access to the space later has to be added.
  Being a member is not enough to read: the grant is needed too.
- **Members** keep who added them and when (the creator when the hub named no participant).
- **Messages** keep their `seq`, so the order and the read markers stay, with author, time,
  kind, text, `reply_to`, mentions and, for a task, its assignee and status. The hub's
  member/admin/trusted level of the author is not a role, so `role` stays empty.
- A member's **read marker** is the higher of the hub's marker for that conversation and the
  member's inbox "seen up to", at most the conversation's last message. Markers of
  participants who are not members are left out (counted).
- Not imported: the archive mark of a conversation and the record of moved messages
  (counted), "later" marks, profiles, wake routes and beacons. Members get no grants: give
  them the role templates above after the import.
- **Hub tokens** come along as their SHA-256 hashes only, for the `/v0` compatibility
  listener (`mvd serve --hub-compat HOST:PORT`); a hub token acts only with its principal's
  MVD grants. See `docs/migration/hub.md`.
