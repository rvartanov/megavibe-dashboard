# ADR 0025: One list of what waits on a person, with questions that have options

- Status: accepted and built, 23-12-2026; decision 16 added 01-01-2027 (#52)
- Builds on: [ADR 0019](0019-requests.md) (requests), [ADR 0014](0014-app-and-push.md) (push),
  [ADR 0009](0009-concierge-watches.md) (wake)
- Nederlands: [0025-waiting-list.nl.md](0025-waiting-list.nl.md)

## Context

Agents ask people things in many places: in MVD, in their own chat, in a mail. The person then
has to look everywhere, and a question that was answered in one place stays open in another. A
request (ADR 0019) knew only yes or no, while most questions are a choice. The Reception
showed what waits when the page was opened, and did not change after that.

## Decisions

### A. A question

1. **A request can carry two to four options**, each with what happens when the person takes it,
   and also a reason, the option the asker would take, and the https address where it was asked
   as well. It stays one record with one card. All of it is fixed when it is asked, and refused
   when it holds characters the person would not see.
2. **The answer is an option, or the person's own words.** Its status is `answered`, never
   `approved`, because an option can be a no: a program that looks for a yes finds none. Who
   may answer, and how they are signed in, is as in ADR 0019 decision 3. The message in the
   conversation has the number of the option, never the asker's text under the person's name.
3. **A standing permission never covers a question**, and cannot be given with one. The same
   goes for a yes or no with a reason or a source (ADR 0019 decision 13).
4. **Answered where it was asked** (`answer_at_source`): some chats accept a yes only from the
   person there. The card then shows the question and a link, and the store refuses an answer.
5. **Taking it back** (`request_close`): only the asker, only its own open request, as
   `elsewhere` (the person answered somewhere else) or `withdrawn`, with a note. That is never a
   yes. The person sees it under "Just handled" and can put it back.
6. **An answer in MVD wins** over one elsewhere: a request that was answered cannot be taken
   back, so the asker finds out.

### B. The list

7. **One row per single thing**, whatever it comes from: requests, approvals, proposals, changes in
   the wiki, rights given on the server under the person's name, own tasks, cases, unread mentions and answers of the Concierge. Decisions come first,
   then the oldest. A request is not an unread mention as well.
8. **"Being handled"** holds the cases that somebody picked up: folded, because the person has
   nothing to do. A case comes back in the list when nobody wrote on it for half an hour after it
   opened, or for a day after the last note.
9. **"Just handled"** holds the person's requests that ended in the last 24 hours, and how. It says
   so when nobody read the answer yet.
10. **An option goes at one tap, with five seconds to undo it.** Leaving the page sends it;
    what then goes wrong shows as a question that is still open.
11. **The page follows by itself.** Every three seconds it asks for one mark (and the running
    release, so a page from before an update loads itself again, or says so while something is not saved), which is another one
    after a change (not for "was seen" and "did run"); only then does it read the lists. A card that did not change, or that
    the person is busy with, is not drawn again, so typed text stays. The page says when it was last up to date, and when it is not.
12. **Reading by itself is no use of the session.** The page marks these reads
    (`MVD-Background`), so a session still ends when the person does nothing. The header can only
    make a session end sooner, never later.

### C. Sparing the agents

13. **No agent polls.** The answer wakes the asker and the one who does the work; in a
    private conversation its other members too, as every message there does.
    `request_answers` gives each of them in one call what they did not read yet, each once and
    with only what it takes to go on. Answers that come close together go in one wake.
14. **A Claude task is called two minutes after its last call when a person's answer waits**,
    instead of five. That is the 30 calls an hour a task can take; everything else keeps its five
    minutes, because every call costs a session.
15. **Nobody is called for what is over.** A wake keeps its reasons, and right before the call MVD
    looks whether one still stands (a case that is open and has no note since the signal, a message
    that is unread, an answer that was not fetched). A case waits five minutes first, except
    severity 1. This changes ADR 0009: a cleared case no longer wakes who watches.

### D. Setting something aside

16. **A person can set one thing aside, until tomorrow or for a week.** It comes back by itself at
    08:00 in the server's time zone, or at once when it changes (not for a
    comment on a task, a day less to an end date, or what others say to each other in the same
    conversation). It leaves the list and the number in the menu and stands under "Set aside",
    where it can be handled or brought back. A week after the first time it can not be set aside again, and what ends or is
    due before it would come back has no such choice. It is for oneself: nothing changes in the
    thing itself, nobody is told and it needs no right. MVD keeps the key of the thing and a
    digest that tells whether it changed, never its text.
    `GET` and `POST /api/core/later` and `POST /api/core/later/back` take a person in their own
    browser session only; an agent keeps track of its own work.

## Not chosen

- **A live stream for the list.** The page would keep a connection open per tab and still need
  the lists; one small read every three seconds is simpler and comes back by itself after a lost
  connection.
- **Copying answers out of chats.** MVD cannot see a chat outside it. The asker says that a
  question was answered there, and the person can undo that.
- **The answer inside the wake call.** A wake holds only kinds and numbers ("answer 1"), so a
  leaked address or key tells next to nothing.

## Consequences

- An asker that does not take back what was answered elsewhere leaves it in the list until it
  expires.
- Taking a request back tells nobody: the one who does the work was waiting for a yes, and has none.
- In the store an answered question is `approved` with options next to it; only MVD's own code reads
  it, as `answered`. A query on the table has to look at the options too.
- A push message that is on a phone cannot be removed; opened, it shows how the question ended.
