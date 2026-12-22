# ADR 0015: Tasks, one list and board for people, services and agents

- Status: accepted, 22-12-2026 (the maintainer's choice; issue #20)
- Builds on: [ADR 0001](0001-mvd-monorepo.md) (decision 8: text grants nothing),
  [ADR 0003](0003-roles-and-entities.md) (principals, roles, groups, modes),
  [ADR 0008](0008-focus.md) (a task list is part of MVD), [ADR 0009](0009-concierge-watches.md)
  (cases, core wake), [ADR 0011](0011-one-product.md) and [product.md](../design/product.md)
  ("Tasks" in the AI group), [ADR 0013](0013-entrances-hub-and-wiki.md) (the hub and the wiki
  in MVD), [ADR 0014](0014-app-and-push.md) (push)
- Changes: product.md "Parked", Kanban: cases and proposals show in their own block on the page,
  not as cards on the board (decision 10)
- Nederlands: [0015-tasks.nl.md](0015-tasks.nl.md)

## Context

Work for the estate is spread over four places today: a conversation message of kind `task`
(assignee, status `open`, `accepted`, `done`, `refused`; communication domain), the wiki
register `waiting` imported from the hub ("open points for the decider"), Concierge cases
(ADR 0009) and monitoring incidents. None of them is a list that a person, a coding agent, the
Concierge and an assistant on a headset can all pick up, move and close. ADR 0008 puts a task
list in MVD. The risk is a fifth place that copies the other four.

## Decisions

### A. What a task is

1. **A task** has: a short number per estate (`T-42`), a board, a title (at most 200
   characters), a text (at most 8,000), a status, an owner, an optional "waiting on", an
   optional due date, a priority (`normal` or `high`), up to 10 labels, links, comments, who
   made it and when, and a version number. Dates are stored as ISO dates and always shown
   `dd-mm-yyyy`; a due date has no time.
2. **Status is a fixed set**: `todo`, `doing`, `waiting`, `done`. `done` carries an outcome:
   `done`, `refused` or `dropped`, with an optional note. `waiting` names whom or what it waits
   on (a principal or a short text). A board shows these four as its columns; a board may
   rename a column's label, never add or remove one, so every agent, tool and import speaks
   the same four words.
3. **The owner is one principal**: a person, an agent entity, a role (`role:director`) or a
   group (ADR 0003), or nobody ("unowned"). A role as owner means "whoever fills it"; a new
   entity on that role finds the task without a hand-over. The owner must be able to read the
   board; MVD refuses an owner who cannot (a conversation task is the exception, decision 12).
   An owner who loses that right later stays on the task, marked "cannot read this board".
4. **Links are typed references, never copies**: `conversation`, `message`, `case`,
   `incident` (a problem of monitoring, added 22-12-2026), `page` (wiki), `resource` (a node in the resource tree: machine, service, domain), `approval` and
   `url` (for example a pull request). A link stores kind and id only. Its title and
   state (a case: open or closed) come from the domain that owns it, asked with the
   viewer's own rights through a small link resolver in core, so REST and MCP answer the same;
   a link the viewer may not read shows as "not available to you", without a title.
5. **Every change is a version**, kept with who made it, as which role and when. Undo puts
   back an earlier version as a new version and needs every right that making that change by
   hand would need (putting back a status needs `move` or `close`, with its mode). A task is
   never deleted; closed tasks leave the board after 30 days and stay findable in the list and
   through MCP. At most 1,000 open tasks per board, 200 comments per task.
6. **Text is data.** A title, text, comment or link from anyone never grants anything, never
   becomes an instruction for MVD, and never goes into the audit log (ids, fields changed and
   lengths only). An agent that reads a task reads someone else's words.

### B. Boards

7. **One estate board by default, more when needed.** Every install has the board `estate`.
   A person with `tasks.board.manage` can add a board (for example `household`, or one per
   hub space) with a name, a title and the four column labels, and archive it; nothing else
   is configurable. A board is the scope of its tasks: `board:<name>`, so a role sees and
   changes only the boards its grants cover (a grant without a scope covers all boards).
   Moving a task to another board needs `tasks.task.update` on both.
8. **List and board are two views of the same tasks.** No separate "list" object exists.

### C. Where it lives, and what it does not duplicate

9. **A new small domain `tasks`.** It imports `mvd.core` and itself only, like every domain.
   The communication, concierge and docs domains do not import it and it does not import
   them: links are references, and cross-domain steps go through a core port (decision 12), not
    through core events: an event whose handler fails is only logged, and open work may not get
    lost that way.
10. **Concierge cases and monitoring incidents stay where they are.** The Tasks page shows
    open cases, proposals and approvals for me in a collapsed "From elsewhere" block,
    composed in the browser from their own lists (as Reception does); incidents show through
    their case, never twice. They are not stored as tasks. "Make a task of this" on a case
    creates a task with a link to the case; closing the case does not close the task, the
    link shows "closed".
11. **Approvals stay a core thing.** A task never approves anything. A risky step that a task
    describes is still done through its own registered action with its own mode.
12. **Conversation tasks become tasks.** Posting a message of kind `task` (also through
    `hub_post` and the hub's `/v0` API) creates a task on the board named like its space, or on
    `estate`, with the assignee as owner and a link to the message, through a small `TaskPort`
    in core that the tasks domain implements and `mvd.app` wires (the pattern of the
    `SecretStore` port, product.md 3.2). Message and task are written in one transaction: both
    or neither.
    - **Nothing leaks.** A conversation is for its members only, a board is not. The task
      therefore copies no word of the message: its title is the link's title (decision 4).
      A member sees the first line; anyone else who may read the board sees "Task from a
      conversation", the owner and the status.
    - **One state.** The message shows the task's status. `hub_task_status`, `hub_attention`
      and `/v0` keep their ids and words: `todo` shows as `open`, `doing` and `waiting` as
      `accepted`, `done`/done as `done`, `done`/refused and `done`/dropped as `refused`. The
      other way `accepted` sets `doing`, and `done` and `refused` close with that outcome.
    - **Rights stay as they are.** Through the hub's tools the assignee needs
      `communication.task.status` and membership, as today, and no grant on the board; a
      person or agent that works on the board needs the board's own rights.
    - Every change of status also writes the old column on the message (in the hub's words), so
      going back to the old way loses no state.
13. **The `waiting` register moves into tasks.** Its open entries become tasks on `estate`
    (decision 20). The register then stays as a door, not as a second list: `reg_write` on
    `waiting` goes through the same `TaskPort`, in the same transaction (a new open entry makes
    a task for the same owner, status `done` closes it), and `reg_list` shows each entry with
    its task's status, until the maintainer ends this bridge.

### D. Rights

14. **Actions**, each checked through core permissions with scope `board:<name>`:

    | Action | Risk | What |
    |---|---|---|
    | `tasks.task.read` | read | see tasks, comments and history |
    | `tasks.task.create` | write | add a task |
    | `tasks.task.update` | write | title, text, owner, due date, priority, labels, links, board |
    | `tasks.task.move` | write | change status or order |
    | `tasks.task.close` | write | close with an outcome, reopen |
    | `tasks.task.comment` | write | add a comment |
    | `tasks.board.manage` | write | add, rename or archive a board |

    No task action is `risky`: a task changes no estate state. The maintainer may still set a
    mode per role (ADR 0003 decision 6), for example `report` for an agent that closes tasks.
15. **Requested changes by AI apply at once and visibly**: in the task's history, with undo,
    and in the audit with role and entity. No approval queue for tasks. Role templates:
    `task-reader` and `task-editor` (every task action except `tasks.board.manage`). The role
    `concierge` gets `task-editor` in mode `free` on `board:estate` by a grant, not through its
    existing template, which would widen rights already given; a new agent role gets none until
    granted.

### E. Agents and services

16. **One API for everyone**: REST under `/api/tasks/` and these MCP tools, each checked
    per action:
    - `task_list(board?, owner? = "me", status?, label?, due_before?, query?)`: "me" includes
      my roles and groups;
    - `task_get(id)`: the task, its comments and the last 20 versions;
    - `task_create(title, board? = "estate", text?, owner?, due?, priority?, labels?, links?)`;
    - `task_update(id, version, fields...)`: refused with the current task when `version` is
      old, so two agents never overwrite each other unseen;
    - `task_move(id, status, waiting_on?, before?)`;
    - `task_close(id, outcome, note?)` and `task_reopen(id)`;
    - `task_comment(id, text)`;
    - `task_undo(id, to_version)` (rights: decision 5);
    - `board_list()`.
    The hub tools keep their names (ADR 0013 decision 9) and reach the same tasks.
17. **Assignment wakes or pings the new owner**, once per change, never for one's own change:
    an agent entity through core wake (ADR 0009 decision 5), a role through `wake_role` and a
    push to each person filling it, a person through core push (ADR 0014) within its limits
    and quiet hours; a group gets no ping (its members see it under "Mine"). A due date sends
    one ping to the owner at 08:00 on that day. The ping says only "task T-42 for you" with a
    link; the text is shown after sign-in.

### F. The page

18. **Nav "Tasks" in the AI group.** By default, on phone width: **Mine** (owned by me, my
    roles and my groups), overdue and due first, then by status; each row a status icon with
    its accessible name, title, due date, owner. One "Add task" button opens a sheet with only
    the title; owner, due date, board and the rest sit behind "More". A switch shows **Board**
    (the four columns; on phone one column at a time with the column names as tabs) and
    **All** (every task I may read, with filters).
19. **Behind a tap**: the task sheet with text, links, comments, history with undo, and
    "Move to", "Close" and "Assign" as buttons (dragging works on desktop but is never the only
    way). Reception's "Waits on you" gains tasks for me that are new, due today or overdue,
    and they count in the badge. NL and EN, design system only, WCAG 2.2 AA.

### G. Moving the hub's work in

20. **One import, rehearsed first.** `mvd tasks import --waiting-owner NAME [--apply]` runs on
    a copy first, then for real, after `mvd hub import` (ADR 0013 decision 13); a dry run
    unless `--apply`, counts only in its output. It skips a message or entry that already has a
    task, so running it again is safe. Every conversation message of kind `task` becomes a task
    (status mapped as in decision 12, created time and author kept, link to the message, no
    text). Every `waiting` entry with status `open` becomes a `todo` task on `estate`, owned by
    the person named in `--waiting-owner`, `raised_by` kept as the task's maker, `since` as its
    created date, its page as a link; entries with status `done` stay in the register's history
    only. The import sends no pings. Until it has run, a message without a task shows its own
    stored status.

## What this ADR does not decide

- Recurring tasks, sync with GitHub issues, and estimates or time tracking: later, each its own
  small design.
- Acting on a task: a task is never a trigger for an agent to run an action without its own
  grant and mode.

## Consequences

- One place for open work; cases, incidents and approvals keep their own home and only show.
- A small `TaskPort` and a link resolver in core. The communication domain keeps its old status
  column for messages that are not imported yet and as the way back, but no longer decides by it.
- Agents need no prompt change: `hub_*`, `reg_list` and `reg_write` keep working, the new
  `task_*` tools are there for those that want them.
- Two pings for one assignment are impossible by design: the tasks domain is the only sender,
  so the communication domain stops waking the assignee of a task itself.

## Build order

1. This ADR (accepted 22-12-2026).
2. Tasks domain: storage, boards, tasks, versions, comments, the actions, REST, audit, the
   `estate` board; tests for every action without its grant and for an old `version`.
3. Link resolver in core, MCP tools and the grant for `concierge`.
4. Page: Mine, Board, All, the task sheet; Reception's "Waits on you". Phone-width check.
5. Pings on assignment and due date (core wake and push).
6. `TaskPort` in core, conversation tasks through it, the `waiting` bridge, `mvd tasks import`,
   rehearsed on a copy. Sensitive (migration): independent review before merge.
7. "Make a task of this" on cases and the "From elsewhere" block.

## The maintainer's choice

- **One list** (chosen 22-12-2026): conversation tasks and the open points that wait
  for the maintainer move into Tasks, and the message or register only points there (decisions
  12, 13 and 20). Not chosen: both stay where they are and the Tasks page only shows them.
  This is the one part that is hard to turn back once people and agents work with it.

## Choices made in this design

These can change later without losing data, so they are settled here (22-12-2026):

- **Columns:** four fixed statuses with labels a board may rename, not free columns per board:
  agents and imports then need no mapping per board. More statuses can be added later.
- **Boards:** one board `estate`, more added by hand, not one per hub space automatically: that
  would start with mostly empty boards.
