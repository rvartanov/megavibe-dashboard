# Concierge

The Concierge is the estate's main AI role ([ADR 0004](../adr/0004-concierge.md)): conversations
with it live in MVD, and it watches the estate ([ADR 0009](../adr/0009-concierge-watches.md)).
Everything here works without AI: a person filling the `concierge` role, or the maintainer,
uses the same page.

## Cases

Other domains publish events; the Concierge domain turns those that may need attention into a
**case** per kind and subject. One open case per kind and subject: a new signal is added to it.
A case closes by itself when its signal clears, or by hand with a note. A closed case can be opened
again with a note, unless a newer one about the same is open.

| Kind | Subject | Opens on | Closes on |
|---|---|---|---|
| `monitoring.incident` | `check:<id>` | `monitoring.incident.opened` | `monitoring.incident.closed` |
| `system.apply` | `machine:<name>` | `system.routes.apply_failed` (the machine is paused) | `system.routes.applied`, `system.routes.resumed` |
| `system.silent` | `machine:<name>` | `system.machine.silent` (no report for 15 minutes) | `system.machine.back` |
| `system.errors` | `machine:<name>` | `system.errors.new` (a new kind of error in the logs, or a clear jump) | `system.errors.settled` (marked as known, or gone) |
| `system.order_lost` | `machine:<name>` | `system.order.lost` (an order that never came back) | nothing; a person looks and closes it |
| `system.orders_differ` | `machine:<name>` | `system.orders.differ` (the machine's journal and the log of its orders differ) | nothing; a person looks and closes it |
| `system.orders_not_compared` | `machine:<name>` | `system.orders.not_compared` (no comparison for two days after an order ran) | `system.orders.compared` |
| `system.inventory` | `machine:<name>` | `system.inventory.new` (a service, timer, container or open port that was not there before) | `system.inventory.settled` (marked as expected, or gone) |
| `system.certificate` | `host:<name>@<machine>` | `system.certificate.expiring` (the last 14 days, or the last sixth of its lifetime when that is shorter) | `system.certificate.renewed` |
| `core.token` | `agent:machine.<name>` | `core.token.ending` (the last token of a machine's agent runs out within 7 days: enrol the machine again) | `core.token.renewed` |
| `core.ending` | `agent:<name>` or `person:<name>` | `core.access.ending` (a key, sign-in, role or single right stops within a week, or within a day when it lasts less than two weeks) | `core.access.checked` without it (extended, used, replaced or ended) |
| `docs.date` | `register:<name>.<key>.<field>` | `docs.date.due` (a due date in a register is 30, 7 or 1 days away, or the days in its `warn_days`) | `docs.dates.checked` without it (the date moved, the entry retired) |
| `security.vault_reads` | `agent:<name>` or `person:<name>` | `security.vault.reads_unusual` (a credential reaches the read limit, reads far more secrets than before, or makes many vault tokens) | by hand |
| `security.vault_removed` | `agent:<name>` | `security.vault.removed_asked` (an agent asks for a secret that is in the bin) | `security.vault.removed_settled` (it was restored or erased) |
| `communication.missed` | `conversation:<name>@<id>` | `communication.message.missed` (somebody did not read a message in time and there is no board with room that they read) | `communication.missed.checked` without it (read, or they left) |
| `communication.secret` | `conversation:<id>` | `communication.message.secret` (a missed message holds what looks like a key or a token) | by hand |
| `concierge.overflow` | `estate:all` | a new case while 200 are open | by hand |

Over the API and MCP a case has both: `kind` and `subject` as in the table, and `title`, the name
to use towards people ("Check down: web-a"), in English and with an agent's technical name. The push
or mail about a new case says it in both languages, without the subject to someone who may not read
cases. The pages, notifications and the hub's list show an agent under its display name.

A signal keeps the catalogue key of its text, our own text in both languages where the
publishing domain gives one (a monitoring summary), and short plain values from the event.
Signals and notes are data: they grant nothing. A `monitoring.incident` case gives the number of
its problem as `incident`, and the page links to it. The start page shows the open cases first; the
Concierge page lists them with a form to close one with a note.

The handlers run in the process that publishes the event, also `mvd monitoring run` from a
timer, so a case opens when the incident does. Silent machines, certificates, agent tokens and
register dates come from `mvd system watch --data DIR`, which looks at every enrolled machine's
last report, at what ends soon of every active person and agent and at the due dates in the registers; run
it from a timer (every five minutes is enough). The same state told again adds no entry to a
case. Each run also ends with `system.machines.checked`: cases about a machine that was removed
from MVD, and certificate cases of a name that the machine no longer serves, then close (not
`system.order_lost` and `system.orders_differ`, which somebody has to judge). A name that a
wildcard site covers is still served, and a report without any certificate, or one that the
agent may have shortened (500 names, or 64 KiB and more), says nothing about names. The run also tells how things
stand now: machines whose changes are paused, machines with nothing new left, and
(`monitoring.incidents.checked`) the problems that are open. So a case is put right that did not
open or close at the time, because MVD stopped or its database was busy: a machine that is paused gets one
at the next run, the others once the signal is ten minutes old. What someone closed or opened again by hand
stays so. A `docs.date` case closed by hand stays closed until the next warning for that date, and a
`core.ending` case until something else is about to stop.

```ini
# /etc/systemd/system/mvd-watch.timer (with an mvd-watch.service that runs the command as
# the MVD user)
[Timer]
OnCalendar=*:0/5
Persistent=true
```

| Action | Risk | What |
|---|---|---|
| `concierge.case.read` | read | List and read cases |
| `concierge.case.note` | write | Add a note to an open case |
| `concierge.case.close` | write | Close an open case with a note, or open a closed one again (the note's length is audited, not its text) |

API: `GET /api/concierge/cases[?closed=true]`, `GET /api/concierge/cases/{id}` (with its
entries), `POST /api/concierge/cases/{id}/notes` and `POST /api/concierge/cases/{id}/close`
with `{"note": "..."}` (409 when it is closed already). `POST /api/concierge/cases/{id}/reopen`
takes the same (409 when it is open, a newer case about the same is, or 200 cases are).

A note can carry a `state`: `working` says that whoever writes it is on it, `person` that only a
person can go on, and then the note begins with what they have to do. With
[the agents first](monitoring.md#the-concierge-and-the-agents-first) the first stops the clock
after which people are told, and the second tells them at once. A case that closed because its
signal cleared still takes a note without a state: what the cause was and what was done, for the
mail about how it ended. A closing note is short and names its parts (`What was wrong:`, `Cause:`,
`Solution:`, `What you have to do:`), because
[the mail is made of them](monitoring.md#the-concierge-and-the-agents-first). Its button opens the
case itself.

With the agents first a new case is no push any more. People hear of it when nobody took it up in an
hour, when whoever did is silent for four hours, or when only they can go on. Who got such a notice
also hears how it ended: by mail how it was solved and who did what, or that it passed by itself. Who
heard nothing of the case hears nothing of its end either; it stays on the Concierge page. When the
work was told as done and the case is seen again, that counts as a new problem. When every task that links to a case is closed, and one of them as done
with a word on what was done, the work counts as solved half an hour later, also while the case is
still open: who heard of the case gets that one mail, and there is no word that nobody took it up. A refused or dropped task,
or one closed without a word, does not count. A new signal, or a note that only a person can go on,
starts it again. These are plain rules of the server, without AI, and outside the quiet
hours of the person. Problems of monitoring follow the times of their severity; unusual reads of the
vault always go to a person at once. Cases from before the choice was made are not told again. When
the choice is turned off, a case that still waited is on the Concierge page only.

MCP tools: `concierge_cases`, `concierge_case`, `concierge_case_note`,
`concierge_case_close` and `concierge_case_reopen`, each behind the action above.

## The AI inside MVD

MVD can run the AI that answers as the Concierge itself
([ADR 0023](../adr/0023-concierge-inside.md)). Built so far are step 1, it answers what
people ask and looks things up for it, step 2, it does what they ask, and what is risky waits
for an approval, step 3: it looks at cases and does its own tasks by itself, and step 4: actions on
machines and what the other pages do. It is off by default.

### Turning it on

Step by step for each service, with what it costs: [setting up AI services](../ai-services.md).

1. Choose who runs the model ([ADR 0029](../adr/0029-ai-layer.md)): Anthropic, OpenAI,
   Google, xAI, OpenRouter, GatewaySynergy, Claude Code, Muse, or an AI server of your own that
   speaks the API of OpenAI (chat completions), such as Ollama. For a key, make a separate one for
   MVD, in a workspace or project of its own with a spending limit there too.
2. Settings > Concierge: choose the provider, enter the key, or choose it from the vault, and save.
   An address of your own needs its price per million tokens too (0 when it costs nothing), because
   the limit per month counts with it; a key only when it asks for one. Then choose a model: the
   list comes from the provider itself, with that key. Look at the limit per month and save. MVD
   asks the provider at once whether it takes the key for this model (that costs nothing), and the card says so when it does not. Within seconds the AI answers. The other
   settings are under "More choices"; none is needed to begin.

That is all: the role `concierge` and the agent that fills it come with MVD, with their rights
(next section), also on an install that was set up halfway before. Two things stay a choice of
their own: "Work on cases and tasks by itself" is off at first, and actions on a machine need the
right by name on that machine and the machine's own policy (below).

After an update of MVD, `mvd init --top-up` gives the first administrator the new risky right
`concierge.ai.resume`.

Turning it off is choosing Off for the provider.

### Google and xAI

Each needs only a key. At Google take a project with billing on: without it Google may learn from what
is asked. Google's list does not say how much a model can be told to think; a level that it refuses is left
out. What an answer cost is worked out from the prices of 30-12-2026, and a model that MVD does not know counts
as the dearest. xAI says in its list which levels a model takes, and with each answer what it cost. Its limit on
an answer does not count the thinking, so about 80 cents is set aside for each question until it says so. That is
a wide guess and no maximum: one very long answer can pass the limit of the month, and counts in full
afterwards. A question that xAI declines before a model saw it counts as 5 cents, which is what it takes for that.

### OpenRouter

One address and one key for the models of many providers. Its list says per model what it costs and how
much it can be told to think; it shows only models that can use tools, and none that picks another
model for each question. MVD asks only for providers that collect no data and that ask at most 40
dollars per million tokens in and 200 out; with nobody left it says so, and the fallback goes on. A
`:free` model has that soonest. That most is set aside until OpenRouter says what the answer cost, so with a limit per month below about
four dollars it gives no answers. A model that ends in `:free` costs nothing.

### Claude Code

The program Claude Code on the machine of MVD can be the choice too: it uses a Claude plan instead of a
key. **A plan is only for the person who has it,** so do not let others use the Concierge with it.
Every request is one run that ends after one answer. The program has no tools, settings, hooks or
memory of its own; it offers the model the tools of MVD, and a call comes back to MVD, which runs it with
the same rights and approvals as always. It stands in a corner of its own:

- A system user of its own, without rights and without a view on the files of MVD.
- systemd starts it for each connection to its socket and closes it in. It reaches only the addresses of
  Anthropic and the machine's own resolver.
- Its sign-in is a file that only root reads. MVD never has it.

**Installing** takes root on that machine:

1. Put the program at `/opt/mvd-claude/claude` and `mvd/ai/claude_code_door.py` beside it as `door.py`, both
   writable for root only. Take the version that MVD was tried with, 2.1.354; it does not update itself.
   After an update of either, and after a new token, ask the Concierge a question: only that shows whether it works.
2. Run `claude setup-token` as yourself, on a computer with a browser. Put the token in
   `/etc/mvd-claude/token`, owned by root, mode 0600. It lasts a year.
3. Install [`mvd-claude.socket`](../../examples/systemd/mvd-claude.socket) and
   [`mvd-claude@.service`](../../examples/systemd/mvd-claude@.service), with the group of MVD in the socket and
   the nameserver of `/etc/resolv.conf` in `IPAddressAllow`, and start the socket. With another nameserver
   there every question says that the provider cannot be reached.
4. Set `MVD_AI_CLAUDE_CODE_SOCKET=/run/mvd-claude/socket` for MVD and restart it. The unit of MVD must allow
   `AF_UNIX`.

Turn off extra paid use in the account at Anthropic. When Anthropic reports it, MVD throws the answer
away, but by then it may have cost money. MVD counts no dollars for a plan, so the limit per month does
not stop it; the number of answers per hour does. The list of models comes from the program and does not
show whether the sign-in still works: only a question does.

### Muse

Muse can be the choice through a server of your own that already talks with it and has the tools
`muse_chats`, `muse_chat_exists`, `muse_ask` and `muse_history` over MCP. MVD needs no key of Muse and pairs
with nothing.

1. Make a chat for the Concierge in Muse. MVD never makes one, and never uses your main chat.
2. Settings > Concierge: choose Muse, enter the address of that server and save.
3. Press "Sign in at Muse", sign in there and allow that one chat. The sign-in is kept in the vault; MVD
   renews it itself, and gives it to no other address. Sign out before you change the address: that ends it there too.
4. Choose the side chat and save. It stays the chosen one after a restart, an update or a new sign-in.
   When it is gone MVD sends nothing and asks you to choose another.

- **Only the questions of whoever signed in go there.** Muse remembers, and what it knows in one chat can come
  back in another. Somebody else gets the fallback, or a word that says why there is no answer; cases and tasks that
  the Concierge does by itself go to the fallback too.
- What the Concierge looks up goes along, as with every provider, also mails and reports. It goes to Meta and
  stays in the side chat.
- The tools stand in the question, because Muse takes none of MVD. MVD takes only an answer in the exact form,
  with the code of that question, and runs the tool itself with the same rights and approvals as always.
- One message holds at most 100,000 bytes. In a long conversation what tools gave earlier is left out first, then
  the oldest messages; both are marked, so the model can look something up again.
- An answer that takes longer is looked up in the chat, for four minutes. Nothing is sent twice. An answer
  that never comes counts as sent, so what was asked can still stand in the chat.
- Do not use the chat for something else at the same time: it handles one question at a time.
- It costs no dollars in MVD, so the limit per month does not stop it; the number of answers per hour does.

### GatewaySynergy

A gateway of your own in front of several providers can be the choice too; MVD works just as well
without it. Make an application for MVD there, with only the models it may use and a limit, and enter
its address and key. The Concierge gets no tools of the gateway. A model on a plan or on a machine of
your own costs no dollars; of the others the gateway says what an answer cost, and until then the
most it can cost is set aside. A model whose price MVD does not know counts as a dear one, so with a
limit per month below about four dollars it gives no answers. A level above
the highest that the application allows there shows here as a refused key. Let the gateway count in dollars: an
answer with a cost in another currency keeps the most it can have cost. It lets one question at a time
through for each key, and MVD gives up after a minute of silence and counts that question as perhaps paid. So
allow as many at once there as there are conversations at the same time, and let a question wait less than a
minute.

Muse can stand behind the gateway too, as `sub-muse-…`. Then you choose the side chat in the gateway, at the
application of MVD; without one MVD sends nothing and says so. MVD does not know whose Muse that is. So the
questions of everybody who talks with the Concierge go there, and also what it begins by itself. When only your
own questions may go to your Muse, choose [Muse](#muse) itself.

### A fallback

Under "More choices" you can choose a second provider with a model and level of its own; off until
you do. Its key and address stand with the first choice's, and what goes to it is the same.

- It takes over when the first one cannot be reached, is overloaded (after asking once more, unless it
  broke off halfway), has a fault, refuses the key, has no room or credit left, or when its side chat is gone.
- It does not for a request that is wrong or too long, a model that is not there or declines, the
  stop, or the limit of the month. That limit counts for both together.
- It goes on where the first one was: what a tool did is in the conversation it gets, so nothing is
  done twice. It keeps that piece of work to the end; the next one begins with the first choice.
  Turning the fallback off ends what it is working on, after the request that runs.
- The same model as the first choice does not count as a fallback, whatever its level.
- When the first choice costs no dollars (a plan, or a machine of your own) and the fallback does,
  it works only after a yes to that on the same card. Until then the card says that it waits.
- What costs no dollars goes on when the limit of the month is reached.
- A plan at GatewaySynergy that sends a bill after all counts as paid: for an hour, or until it sends
  an answer without costs, it needs room in the limit, and as a fallback behind a plan it needs that yes.
- Another first choice, or its key taken away, ends what runs, also when the fallback took it over.
- Under an answer in a thread stands which provider and model gave it, and when it moved, why. The
  audit log says it for cases and tasks too.

### What it does

- Its fixed words, such as why there is no answer, come in the language the person picked under
  Account. Whoever picked none gets the language of the page they wrote their last message on; MVD
  keeps that with the thread. A message without one, over MCP for example, leaves it as it was.
- It answers a person's newest message in their own thread, when it was written in the browser. A
  message sent with a token gets a fixed text; one from another agent waits, as before.
- It looks things up with the rights of the person who asks, and only what the role may see too.
  Which tools it gets is a list in `mvd/concierge/runner.py`; the same file names what stays away
  from it, with the reason: values of secrets, conversations between others, files and their names,
  approvals, the output of machine orders.
- It changes something only for a person who signed in with a passkey, or a password and a second
  step, and only what that person and the role may both change: tasks, notes on cases, wiki pages
  and proposals, registers, values, the decision log, DNS records that MVD manages, a mail or a
  notice to a person, and what is watched. The list is `CHANGES` in the same file. For pages,
  registers, values and tasks every earlier version is kept; a line in the log, a comment, a note
  and a mail stay. It closes a case, which can be opened again, and an incident: a problem that is
  still there opens a new one. What follows from a change
  happens as when the person does it: a new owner of a task hears about it, a new end date in
  a register closes its warning, and a page goes along in `mvd docs export`.
- It also changes routes and domains (a public route waits for an approval), runs one check now,
  makes and changes boards, makes a folder in the vault and moves an item there (with an approval).
  That something new on a machine belongs there, and the fields of a register, have no earlier
  version to go back to: these also wait for an approval (`ASK_FIRST`). It reads certificates, what a
  machine reported, visitors, services, roles, people and settings (of a secret only whether it is
  there).
- **What stays with a person,** on the page for it: rights, roles, people, keys and sign-in, services,
  settings, approvals and proposals, adding or removing a machine, starting again what was stopped,
  and the value of a secret. It also does not speak or decide in someone's own name (conversations,
  requests, the decision of a proposal). The tools it does not get are in `STAYS` and `LATER` in the
  same file, with the reason; a test fails for a new one that nobody decided about.
- **What waits for an approval:** every risky change (a public DNS record, what is watched), and
  every change for which the person or the role has the right in mode `approve`. MVD files the
  approval with the exact call, says so under the answer, and tells whoever may decide, as for any
  approval. Once it is approved MVD does exactly that call, once and without the model, and writes
  the result in the conversation; when that was closed, under the next answer in another one. The
  person who asked may approve it, with a strong sign-in, unless their own right is in mode
  `approve`: then someone else decides. The
  rights of the person and the role are checked again at that moment. Nothing is done when it is
  rejected, when nobody decides within a day, or when another agent took over the role; the
  conversation says so. A newer message or a closed conversation does not withdraw it: withdraw it
  under Approvals. While the emergency stop is on or the AI is off, an approved change waits, until
  the day is over.
- **Actions on machines:** it runs an action from a machine's own list
  ([ADR 0016](../adr/0016-machine-access.md)), never a free command, and **always after an
  approval of that exact action**. A machine takes orders from a role, so the log of the machine
  names the role `concierge`; the audit log also names the person it was for. All of these are
  needed: the role and the person have `system.machine.read` and `system.machine.actions` (or
  `system.machine.sudo`, for actions that need it), the role by name on that one machine, and the
  machine's own policy names the role `concierge`. MVD waits up to 20 seconds and writes the status
  and exit code under the answer; what the action wrote goes neither to the model nor into the
  conversation. The reason in the order says for whom and for which
  message it is, so whoever approves it sees that. The rights are checked again when the machine
  fetches the order and while it runs; when one of them ended, it does not start or it stops. It can
  stop an order that the same person asked for, but not everything at once: that is for a person.
- A mail or notice it sends carries no web address, also not one without `https://`, so a text it
  read cannot make it send a link to a page. Only the bare name of a site may stand in it. The
  list under the answer shows how the text begins.
- Under an answer MVD itself lists what was changed, also when the rest went wrong or the server
  restarted. At most 10 changes for one question, with those that wait for an approval.
- What it finds goes with the question to the provider you chose. Anthropic keeps it for 30 days.
  OpenAI is asked not to keep it, and can keep it for up to 30 days to look for abuse. At an address
  of your own, whoever runs it decides. What the Concierge may do is the same with every provider.
- The cost of a model of Anthropic or OpenAI comes from a price list in MVD; a model that is not in
  it counts as the dearest of today's models, so rather too much than too little. When a provider does not say what a request used, the most it can
  have cost stays counted.
- An answer is plain text; only the address of a page of MVD in it is a link, without a query. The page and the panel show that it is working and then the answer.
- For one question it gets at most 12 rounds, 8 tools per round and 200,000 characters.
- When something goes wrong, the person gets a fixed text and can ask again. MVD does not try again
  by itself, except once when the provider was only busy, and with a fallback (above).

### Cases and tasks, by itself

Settings > Concierge > "Work on cases and tasks by itself" is off until the maintainer chooses otherwise. The task it works on changes only through MVD:

| Choice | By itself | Waits for an approval |
|---|---|---|
| Off | nothing | |
| Every change waits for approval | makes a task, or a comment on one | every other change |
| It does what can be undone | also closes, moves and changes tasks, and writes wiki pages, registers, values and the decision log, and runs one check now | DNS records, routes and domains, actions on machines, what belongs on a machine, boards, the fields of a register, and what is watched |

- It looks at an open case about two minutes after its newest signal, so a case that clears by
  itself costs nothing. It looks once per signal, and at most three times a day at the same kind
  and subject.
- With a case comes what is known: the check now with its settings, the last notes of earlier cases
  on the same thing, and the tasks that name it, as far as the role may read them. For what
  someone decided to accept it makes no task. So write such a decision down where it looks: as an
  exception in the settings of the check, in the note that closes the case, or in the decision log.
- When one case or turn at a task has cost $0.30, it has to round off with what it has. That can go
  over by one request. One day (UTC) uses at most a tenth of what it may spend by itself in a
  month; what is left over waits for the next day. What MVD itself tells about a problem does not
  wait for that.
- Messages of people go first, then its own tasks, then cases. Tasks and cases together get at most half of the answers per hour and half of the limit
  per month. Nothing starts with less than two dollars of that left. The emergency stop counts
  for both.
- It works with the rights of the role alone, so give the role what it needs (`concierge.case.read`
  and `concierge.case.note` come with it; the note right must not be in mode `approve`). For the
  rest, a right of the role in mode `approve` always waits.
- What it finds is a note on the case, or a comment on the task, in the language chosen in Settings, with MVD's list of
  what was changed and what waits. **Everyone who may read the case or the board reads that.** So it does not
  get the names in the vault, the audit log, the named values, roles, people, services, settings or visitors here; a page, a task or a register
  that the role may read can end up in it.
- A look alone does not count as being on it. When only a person can go on, its note says so (`state`
  `person`), and when it makes a task for someone, it links that to the case and the incident.
- It sends no mail or notice of its own and does not close the case or an incident: it says in its note that it is solved. What MVD always tells
  still goes out: who gets a task hears about it, and who may approve something hears that it waits.
- An approved change still runs when the case closed meanwhile, or when this setting was turned off; the result goes on that case. After
  a stop or a restart it looks again. When something else goes wrong, a note says so and
  it waits for a new signal.
- **Its own tasks:** give it a task by making it, or the role `concierge`, the owner. It starts about
  two minutes after the last change or comment by someone else, and works on the task as it is
  then; a change or comment meanwhile ends that work, and it reads the task anew. It ends with a
  comment. MVD then closes the task when everything is done, else puts it on waiting, also while
  an approval is open; after that approval someone looks and closes it. To go on, add a comment, change the task
  or open it again. At most ten times a day at one task.
- For a task it does only what **everyone who wrote on it** may do as well: made it, changed it or
  commented. So a place on the board is not a way to the rights of the Concierge. It counts the
  rights of their account or role, not a narrower limit of the key they used. When one of them has
  no access any more, it leaves the task and says so.
- Closing its own task or putting it on waiting waits for no approval, whatever is chosen above.
- It leaves alone: a task that it gave itself, one that someone else put on waiting (until they
  comment), one from a conversation (its words are there), and a board where the role may not
  comment without an approval. It needs `tasks.task.read` and `tasks.task.comment`, and
  `tasks.task.close` and `tasks.task.move` to change the status.
- A role that follows the cases as well keeps being woken. End its `concierge.case.watch` when the
  Concierge should be the only one to look first.

### Stop and limits

- **Emergency stop:** "Stop the AI now" on the Concierge page, or on the server:

  ```bash
  mvd operator concierge --data DIR --admin NAME --stop     # and --resume
  ```

  What runs ends within a few seconds, and messages and approved changes wait. A mail or notice
  that already stands in MVD's queue still goes, also when the role loses the right meanwhile. Messages older than a day are not
  answered afterwards.
- **Per month:** before each request MVD counts the most it can cost, and does not make it when
  that would go over the limit. So it stops a little before the limit, and a limit below two
  dollars gives no answers. Settings and the page show what is spent.
  A request that never reached the provider, or that it refused, counts for nothing; one that broke
  off counts for the most it can have cost.
- **Per hour:** above the number of answers in Settings a message waits.

The audit log has the start and end of every answer and every look at a case or turn at a task (model, requests, changes,
cost) and every tool that ran, never a text.

| Action | Risk | What |
|---|---|---|
| `concierge.ai.read` | read | See its state and costs |
| `concierge.ai.stop` | write | Stop it |
| `concierge.ai.resume` | risky | Let it go on; a person decides, after a strong sign-in |

API: `GET /api/concierge/ai`, `POST /api/concierge/ai/stop`, `POST /api/concierge/ai/resume`. On the
server the key can also come from a file named in `MVD_CONCIERGE_AI_ANTHROPIC_KEY_FILE`.

## The Concierge role

The role `concierge` comes with MVD: the server makes it when it starts, and gives it each of these
rights once. What the maintainer takes away at Roles stays away.

| Right | Mode |
|---|---|
| role template `concierge-keeper` (threads and cases) | free |
| role template `concierge-ai` (read and change what MVD keeps: pages, registers, values, tasks, checks, routes, domains, DNS and notices) | free |
| `core.mail.send` | free |
| `monitoring.registry.manage`, `security.secret.move`, `system.dns.publish`, `system.route.publish` | approve |

The role is a ceiling: for what a person asks, the AI never does more than that person may do
themselves, and what is risky or has no way back waits for an approval. The value of a secret,
rights, keys, settings and other people's conversations are not in it. The list is `OWN` and `RIGHTS` in
`mvd/concierge/own.py`; a test holds it to what the tools of the AI ask.

The agent `concierge` is made when an AI is chosen, without a key. When that name is used by
someone else, or by an agent with a key, rights or other roles, it is `concierge-ai`. Give it no
key: whoever holds that key has the rights of the role outside the limits of the AI. Take it out of the role at Roles and the AI no longer answers.

A person or an agent with a key of its own can fill the role as well, or instead of the AI. Then MVD
gives the role no rights of its own accord, so an update never widens what someone else may do: the
AI works with the rights the role has, and gets the rest at the first start after the other left
the role. An agent whose key ended counts as well, since a key can be renewed. With the AI on, both answer.

## Other roles that follow the cases

A new case and news on one wake whoever fills the `concierge` role, five minutes after the signal
(severity 1 at once), and only when the case is still open and nobody wrote a note on it since, the
built-in Concierge included: who caused it is often at work on it. A case that is over wakes nobody. Another role can follow the cases too, for
example the role an operations agent fills: grant it `concierge.case.watch` by name (a
wildcard such as `concierge.*` does not count) and its holders are woken the same way, through
their own wake setting. To read and answer the cases it also needs `concierge.case.read` and
`concierge.case.note`; over MCP that is `concierge_cases`, `concierge_case` and
`concierge_case_note`.

```bash
mvd operator role --data DIR --admin NAME --name one \
  --grant concierge.case.watch --grant concierge.case.read --grant concierge.case.note
```

## Instructions: the Concierge acts for you

When a person writes to the Concierge in MVD itself, signed in with a passkey, in their own
thread, MVD marks that message as their instruction (ADR 0003 decision 18, ADR 0004
decision 6). The mark shows as a key icon next to the message. A message sent with a token, a
sign-in link, over MCP or by anyone else is never marked: it is data, and what it asks goes
the normal way (the Concierge's own rights, or a proposal).

The entity that fills the `concierge` role sees `instruction_ref` on a marked message when
it reads the thread (`concierge_read`). To carry the instruction out it sends that reference
as `mvd_instruction` on the tool that does the change. The call then runs with the writer's
current rights, never more, and is audited as
`role:concierge via … instruction=concierge:<thread>#<seq> on behalf of person:<name>`.

- An instruction counts while it is the writer's newest message in an open thread, and at
  most 24 hours. A newer message replaces it; closing the thread ends it.
- A risky change, or one only a person may decide (grants, assignments), waits for an
  approval even when you could do it freely yourself. You approve it yourself in the
  approvals screen, after a strong sign-in (a passkey, or a password with its second step)
  from the last 15 minutes; the approval binds the exact call and the instruction.
- On your behalf the Concierge never acts as you yourself: it cannot change grants,
  decide approvals or file proposals, and it only uses tools that change something.
