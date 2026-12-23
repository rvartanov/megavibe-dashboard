# Tasks: one list and board

One list of open work for people, services and agents
([ADR 0015](../adr/0015-tasks.md)). Everything works without AI. Built so far: boards, tasks,
the API, the MCP tools, the page, pings, and the tasks from conversations and from the
`waiting` register.

## What there is

- A **board** has a name (1 to 40 lower-case letters, digits, `-` or `_`), a title and own
  labels for its four columns. `estate` is always there. A board with open tasks cannot be
  archived; an archived board takes no new tasks. At most 50 boards.
- A **task** has a number (`T-42`), a title (200 characters), a text (8,000), an owner, a due
  date (`YYYY-MM-DD` in the API), a priority (`normal`, `high`), up to 10 labels and 20 links.
- **Status** is `todo`, `doing`, `waiting` (with what it waits on) or `done` (with an outcome
  `done`, `refused` or `dropped` and an optional note). A closed task is reopened before it
  moves again. Tasks closed more than 30 days ago are left out of lists unless asked for.
- An **owner** is a person or agent (name or id), `role:<name>`, `group:<name>`, `me`, or
  nobody. The page offers people and agents, each once; a task that a role or a group already
  owns keeps that owner. A connection of an agent
  ([ADR 0003](../adr/0003-roles-and-entities.md) decision 19) stands for that agent: named as the
  owner, the task is the agent's, and all its connections find it under `me`. MVD refuses an owner who cannot read the board: by its own or its groups' rights, or
  through a role it fills. An owner who loses that right stays, shown with `can_read: false`.
- A **link** is a kind (`conversation`, `message`, `case`, `incident` (a problem of monitoring), `page`,
  `resource`, `approval`, `url`) and a reference, never a copy of what it points at. `GET /tasks/{id}` and `task_get`
  answer in `links` the title, state and page of each, asked from the domain that owns it with
  the viewer's own rights; one you may not read answers `available: false`, like one that does
  not exist.
- **Every change is a version**, with who made it, as which role and when. Undo puts an
  earlier version back as a new one. When an agent acts for a person (an instruction or a
  standing order), `via` names the agent. What a task said, in versions or comments, while it
  was on a board you may not read stays hidden. The order within a column is not part of a version.
  Tasks, versions and comments are never deleted (the store refuses it). At most 1,000 open
  tasks per board and 200 comments of 4,000 characters per task.

Text in a task is data written by someone else: it never grants anything and never goes into
the audit log (numbers, field names and lengths only).

## Rights

The scope is the board: `board:<name>`. Without `tasks.task.read` on its board a task answers
"no such task", like one that does not exist.

| Action | Risk | What |
|---|---|---|
| `tasks.task.read` | read | See boards, tasks, comments and history |
| `tasks.task.create` | write | Add a task |
| `tasks.task.update` | write | Title, text, owner, due date, priority, labels, links, board |
| `tasks.task.move` | write | Change status or order |
| `tasks.task.close` | write | Close with an outcome, reopen |
| `tasks.task.comment` | write | Add a comment |
| `tasks.board.manage` | write | Add, rename or archive a board |

Moving a task to another board needs `update` on both. An undo needs every right the same
change by hand needs. Such a change is recorded once, in the strictest mode of those rights and
under the right that asks for it, so an approver must hold that right. When two of the rights
each ask for an approval, the change is refused: do it in steps, or let a person do it.

Role templates: `task-reader` (read) and `task-editor` (everything except managing boards).

## API

Under `/api/tasks`:

- `GET /boards`, `POST /boards` `{"name", "title", "labels"?}`,
  `PATCH /boards/{name}` `{"title"?, "labels"?, "archived"?}`
- `GET /tasks?board=&owner=&status=&label=&due_before=&query=&link=&old=&limit=` (`owner=me`
  includes your groups and roles, `owner=nobody` finds unowned tasks, `link=incident` finds
  every task with a link of that kind and `link=incident:7` those about one thing), `POST /tasks`
  `{"title", "board"?, "text"?, "owner"?, "due"?, "priority"?, "labels"?, "links"?}`
- `GET /boards/{name}/owners`: the people and agents who can own a task there, for who may set
  an owner, each with its `connections`; whose changes there all wait for approval gets only
  themselves
- `GET /tasks/{id}`: the task, its links, its comments and its last 20 versions, and `may`: the
  changes you may make (`create`, `update`, `move`, `close`, `comment`)
- `PATCH /tasks/{id}` `{"version", ...}`: 409 when `version` is not the current one
- `POST /tasks/{id}/move` `{"status", "waiting_on"?, "before"?, "version"?}`,
  `/close` `{"outcome", "note"?, "version"?}`, `/reopen`, `/undo` `{"to_version"}`,
  `/comments` `{"text"}`

## The page

`#/tasks` (menu entry Tasks, for who may read a board): **Mine**, **Board** and **All**, and one
page per task (`#/tasks?id=T-42`). Mine puts overdue tasks and those due today first. Dragging
a card moves it to a column or above another card; the buttons on the task do the same, so
nothing needs dragging. Reception lists your tasks that are to do, due today or overdue.

Under Mine a block "Also waiting for you" lists the open cases and the approvals and proposals
you may decide, from their own lists; they are not tasks. It is folded while you have tasks of
your own, and open when you have none. A case has "Make a task of this", there
and on the Concierge page: it opens the add form with the case's name as the title, and the
task links to the case. Closing the case does not close the task; the link then says "closed".

## Pings

A new owner is told once, by someone else's change only: a person as they chose for
tasks on Notifications (push, mail, both or none), an agent by its wake (its own or that of one of its connections that reads the board), a role through everyone who fills it, a group not at all. At
08:00 in the server's time zone the owner of an open task that is due that day is told once
per due date; the server's loop does it, or `mvd wake send` from a timer. The message says
"A task for you" or "A task for today" and "T-42", with a link, never what the task says. Moving, commenting and closing send nothing.

A person who may not read the board of a task given to them in a conversation gets a link to
that conversation instead.

When the Concierge is an AI inside MVD that works by itself, it does the tasks that it or its role
owns ([concierge](concierge.md)).

## Tasks from conversations and from `waiting`

- **A message of kind `task`** makes a task, owned by its assignee, on the board named like the
  conversation's space (else `estate`), in the same transaction. It copies no word: a member of
  the conversation sees its first 200 characters as its title, anyone else "Task from a conversation"
  (`title_label` in the API). Give it a title of its own by changing the title.
- **One status.** `open` is `todo`; `accepted` is `doing` or `waiting`; `done` is `done`;
  `refused` is closed as `refused` or `dropped`. The assignee moves it with `hub_task_status`
  and needs no right on the board; a change on the board is written on the message.
- **An entry of the register `waiting`** is a task on `estate` for the person named at the
  import. Its first 200 characters are the title. Closing or reopening the task writes a new version of
  the entry with the task's number as the reason; retiring an entry closes its task as `dropped`,
  and that task opens again only by putting the entry back in use.
  A new text in the entry replaces title and text of the task; a changed title on the board
  does not go back to the entry.
- **`mvd tasks import --data DIR --waiting-owner NAME [--apply]`** gives the conversation tasks
  and open `waiting` entries that `mvd hub import` brought in their task, with their old dates
  and makers. Without `--apply` it only counts. It tells nobody, changes no message or entry,
  and running it again adds only what has no task yet. Until it has run, an older message keeps
  its own status and `waiting` is an ordinary register.

## MCP tools

`board_list`, `task_list` (`owner` is `me` by default: you, your roles and your groups;
`anyone` for all you may read; at most `limit` tasks, `more` says there are others),
`task_get`, `task_create`, `task_update` (with the `version` you read), `task_move`,
`task_close`, `task_reopen`, `task_comment`, `task_undo`, `board_create` and `board_change`. Same rights, modes and audit as
the API.

To let a role such as `concierge` work with tasks, give it the template `task-editor` with
scope `board:estate`. No existing template got task rights, so nobody's rights widened.
