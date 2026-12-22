# Wiki: propose a change and decide on it

Short design for issue #157 (ADR 0013 decision 10). How it works for a user of MVD is in
[the docs domain](../domains/docs.md).

**Purpose.** Someone who may not write a wiki page still gets a better text to the person who
may, and that person decides on what they see: the changed lines.

## What it is

- A **proposal** is a new text for one page (or a new page), with a reason, built on a version
  of that page. It is data and grants nothing.
- Its **steps** are kept forever: proposed, revised, commented, changes asked, accepted,
  rejected, withdrawn. Each has who, when and a note; a text is never replaced, a revision is
  a new step.
- States: `open` (waits for a decision), `changes` (waits for the proposer), `accepted`,
  `rejected`, `withdrawn`.

## Who may do what: no second permission path

| Step | Core action, on `page:<path>` |
| --- | --- |
| see proposals | `docs.page.read` |
| propose, revise, comment, withdraw your own | `docs.page.propose` (new) |
| accept, reject, ask for changes | `docs.page.write` |

So whoever may write the page decides, in the mode of their grant: with mode `approve` the
decision itself waits for a person, as a direct save would. Nobody decides on their own
proposal. The generic core proposals (`mvd_propose`) stay for every other action; they bind one
exact request for a week, which does not fit a text that people discuss and revise.

## Never overwriting newer text

Accepting saves through the same check as every save: a proposal on an older version is shown
as outdated and cannot be accepted (409). The proposer builds the text on the current version
and revises. The page shows the proposer what changed there first. Accepting a text that was
revised names the revision, so it is never accepted unseen.

## Where it lives

- **Reception, "Waits on you":** the open proposals this person may decide on.
- **Wiki, tab Proposals:** what is open, and the decided ones behind a link.
- **A proposal:** who, why, and the changed lines first; the whole text and the steps behind a
  tap; one note field with the buttons accept, ask for changes, reject and comment.
- **A page:** its open proposals as a link. Who may not save gets "Propose this change" in the
  same editor.
- **MCP:** the hub's names and arguments: `hb_propose`, `hb_proposals`, `hb_review`. New are
  `id` on `hb_propose` (revise), the decisions `changes` and `comment`, and `revision`.
- **The proposer hears about it:** a wake for an agent (ADR 0009). A push for people comes with
  issue #153.

## Left out

The hub's own open proposals are still not imported, and the `/v0` listener does not serve
proposals: both stay as they are for the cutover.
