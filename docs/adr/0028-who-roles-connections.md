# ADR 0028: Who, role and connection: rights that a person can read

- Status: proposed, 27-12-2026; nothing is built. The choices below wait for the maintainer
- Changes: [ADR 0003](0003-roles-and-entities.md) decisions 1, 2, 9 and 19 (see "What changes in ADR 0003")
- Belongs with: [ADR 0027](0027-modules.md) (modules, and what a connection sees), [ADR 0012](0012-vault-by-role.md) (vault by role),
  ADR 0003 decision 11 (machine access)
- Nederlands: [0028-who-roles-connections.nl.md](0028-who-roles-connections.nl.md)

## Why

The model of the maintainer is simple: **a role is a set of rights, and an entity has one or more roles, single rights, or both.** MVD does something else today,
and its pages make it harder to see:

- **Single rights often do not count.** An AI that signs in with a key for a role has the rights of its roles only. Single rights on the same AI are
  shown, but do nothing with that key. They do count for a key without a role.
- **Each connection is an account.** Connecting makes a new agent each time, and choosing separate rights while connecting also makes a new role with
  the same name. So one AI stands in the list several times, and one name is both an agent and a role.
- **Rights are codes.** MVD has 135 actions. A role shows them one by one.
- **Everything without a face is an "agent"**: an AI, a script with a key, an account taken over from an older vault. A machine is told apart by its name only.
- **Nothing answers the two questions a person has**: what may this one do, and who can reach this? Only the vault answers the second.

## The model

| Word on the screen | What it is | Example |
| --- | --- | --- |
| **Who** | a person, an AI, a program or a machine | `person-a`, `assistant-a`, `backup-script`, `server-a` |
| **Role** | a set of rights with a name and a description. It never signs in | "Keeps the wiki" |
| **Connection** | a way in for one of them: a sign-in from an app, a key, an address. Always under its owner | "Assistant A on the phone" |

What somebody may do = all their roles together + their single rights. What a connection may do = that, or less.

## Choices for the maintainer

| | Question | Advice | Other way |
| --- | --- | --- | --- |
| 1 | Do roles and single rights add up? | **Yes, always.** What does not count today starts counting only after a yes | As today: a role hides the single rights |
| 2 | One AI, several connections | **One line in the list, connections under it.** A connection can have less, never more | Each connection an account, as today |
| 3 | Single rights | **An exception with a reason, and an end date of 90 days filled in**; "no end" is a choice you make | No end date asked |
| 4 | How rights are shown | **Packages per part, in three levels**: look, work, manage. Risky ones are always ticked by name | Codes, as today |
| 5 | Conversations | **One right to take part; being a member decides where.** No rights per conversation | A right per conversation, as today |
| 6 | Groups | **Take no new ones, and drop them when there are still none after the change-over** | Give them a page |
| 7 | Not used for 90 days | **A warning only.** Nothing turns itself off | Turn off by itself |

## Decision

### A. The model

1. **Four sorts of who**: person, AI, program, machine. The sort decides where someone stands on the screen and gives no right. How somebody signs in and which safety rules hold
   stay as they are now. The maintainer can change AI to program and back; a person or a machine never changes sort.
2. **A role is a set of rights** with a name and a description that is filled in. It is for a job, never for one connection: connecting makes no role any more. New names
   are used once over roles and everyone else together. Names that are double today keep working until the maintainer renames one.
3. **Rights add up.** Roles and single rights count together, for a person and for an AI. Where several cover the same thing the strictest mode wins
   (ADR 0003 decision 6), so an added role can also make something ask for approval. The page says so before saving. There are no rights that forbid; what somebody should not have is not given.
4. **A single right is an exception.** It has a reason, and an end date unless the maintainer chooses none. After the end it stops by itself. What comes with
   a machine or with MVD itself is no exception and is shown as "comes with it". From five single rights on, the page offers to make a role of them.
5. **What came through a role is not handed on**, as now. Nobody gives themselves anything. A risky right is given by its exact name, by a person.

### B. Connections

6. **A connection belongs to one owner and has no rights of its own.** It has a name, a way in, an end, when it was last used, and one choice: everything its owner
   may, or only the roles, packages and single rights that are ticked. The check at each call is: the owner may do it, and the choice covers it.
   The mode is the strictest of all rights of the owner that cover it, also of those that are not ticked. So a connection is never wider or looser than its owner.
7. **This is the same choice as in ADR 0027** (part G, proposed): one list per connection for rights, modules and tools, on one page. There is no second one.
8. **Connecting asks two things**: who is this (one that exists, or a new one), and what does this connection get. If it needs something its owner does not have, the same
   screen gives the owner a role or an exception first, to the rules of decisions 3 to 5.
9. **A new role or right does not reach a connection with a choice by itself.** The form that gives it shows the connections with a tick for each. A connection set to "everything" gets it at once.
10. **The log keeps both names**: who, through which connection, and by which role or exception. Ending a connection leaves the others alone.
11. **Conversations and tasks stay with the connection that has them.** Putting connections under one AI does not show one what another reads. Joining them is a step of its own, for the maintainer.

### C. Readable rights

12. **Packages.** Each part of MVD has at most three levels, each including the one before. Risky actions stand apart and never come along with a level.

    | Part | Look | Work | Manage | Always by name |
    | --- | --- | --- | --- | --- |
    | Conversations | read | write, start, ask | members, assigning | reading along where you are no member |
    | Tasks | read | make, change, move, close | boards | |
    | Wiki and registers | read | propose | write and decide | |
    | Vault | names and folders | | make folders | reading a value, changing, moving, GitHub |
    | Machines | state | preview and ask | check, expected state | actions, SSH, sudo, root |
    | Addresses and DNS | read | preview | apply, roll back | publish |
    | Monitoring | status, incidents | run a check, close | | the register |
    | Files | | send, fetch | drop boxes | |
    | Modules (ADR 0027) | per module | per module | | per action |
    | MVD itself | who and roles | | requests and proposals | rights, roles, keys, settings |

    - A package can be limited to a place: a folder, a machine, a space, a module.
    - The codes are behind "Show details". Today's templates become these packages, and the word "template" goes from the screen.
    - A test checks that every action is in exactly one place in this table. **An action that a new version of MVD adds never slips into a package somebody already has**: it
      shows as "new in this package", and counts after a yes.
13. **One answer, one place.** Core gets one function that says for a person or connection, an action and a place: allowed or not, in which mode, and because of what. The check at
    each call and the pages use that same function, so a page cannot say something else than what happens. It gives nothing and is itself only shown to who may see rights.
14. **Taking part in a conversation** is one right on the space, and membership decides which conversations. MVD asks both today already; a right per conversation is
    then not needed. Such old rights are not shown as exceptions but at the conversation, until they are gone.

### D. The pages

15. **One page "Who"** in place of Agents and People, with four headings: people, AIs, programs, machines. Machines lead to their own page. Old addresses keep working.

    ```text
    Who                                   [ Add ]
    PEOPLE
      Person A          Administrator        now
    AIs
      Assistant A       Keeps the wiki +1    2 min ago
        3 connections                          >
      Assistant B       Reads along          95 days ago  ! not used
    PROGRAMS
      Backup script     Vault: 1 folder      today
    > Off or expired (14)
    ```

16. **One page per who**, which answers "what may this one do?" and says "through what?" with each line.

    ```text
    Assistant A                           AI, active
    MAY DO
      Wiki          Work       through: Keeps the wiki
      Tasks         Work       through: Keeps the wiki
      Vault         1 value    exception, until 27-03-2027
        "Needs this key for the nightly build"
      > Show details (12 actions)
    ROLES           Keeps the wiki               [ Add ]
    EXCEPTIONS      1                            [ Add ]
    CONNECTIONS
      Phone         everything       2 min ago
      Laptop        only: Wiki       3 days ago
      Old key       expired          [ Remove ]
    > What it did   > When it wakes
    ```

17. **One page per role**: description, packages, who has it, and what changes for them before you save.
18. **"Who can reach this?"** at a folder, a machine, a module and a conversation, with the level and through what. The vault has this already; it becomes the same part everywhere.

    ```text
    Folder: website                Who can reach this?
      Person A        manage   Administrator
      Assistant A     read     exception, until 27-03-2027
      Backup script   read     role: Makes backups
    ```

19. **The list shows what works.** Off, ended and expired is folded away with a number. Someone with no working way in counts as expired. Not used for 90 days gives a
    warning with "Turn off" and "Keep". MVD knows this per connection. Per right it only knows it from the moment it starts counting; until then it says "not known".
20. **Groups have no page today, and get none.** The commands take no new ones. When there are still none after the change-over, groups and umbrella groups leave the model.

### E. The change-over

21. **Nobody gets more, nobody is locked out unseen.** Before and after, a command that only reads writes down for every person, key and app sign-in: each action, each place and
    the mode. The change-over stops at anything wider. Anything narrower or stricter is on a list that the maintainer sees first.
22. **Each existing key and app sign-in becomes a connection whose choice is exactly what it can do now.** So single rights that sleep today stay asleep: they show as "no connection uses
    this", to be removed or ticked. A role that a person has but does not act with today waits for a yes in the same way.
23. **Putting accounts together is by hand and per AI.** The AI then holds what its connections held together; each connection keeps its own choice. A new connection starts with nothing ticked. Where modes
    differ the strictest counts from then on, and the list of decision 21 shows it.
24. **Names, ids and keys keep working.** The record of a connection stays, so the log, tasks, conversations and rights on folders keep pointing at something. Accounts from an older vault
    become programs; expired and revoked ones fold away and are not deleted.
25. **A back-up first**, tried on a copy with made-up and real shapes of data, never first on a running installation.

## What changes in ADR 0003

| Decision | Now | Becomes |
| --- | --- | --- |
| 1 | An AI has no rights of its own; an assignment is the only way | Roles and exceptions, for everyone |
| 2 | Acts as one role or as itself, never both | Acts as itself, with everything together; a connection can have less |
| 1, 3 | Groups and umbrella groups | Take no new ones, later gone |
| 9 | A connection is an entity | A connection belongs to an entity |
| 19 | "Connection of" is about names only | It is the model |

Approvals, proposals, delegation, standing orders and "only a person decides" do not change.

## Order

Each step is its own change. Steps 1 and 3 to 5 touch access and get a review by someone who did not build them.

1. **The one answer** (decision 13), with the calculation of today, and the reading command of decision 21. Nothing changes in what anybody may do.
2. **The pages**, on that answer: Who, per who, per role, who can reach this; packages for showing. This already takes away most of the confusion.
3. **Sorts, connections and the choice per connection**; connecting makes no role any more. Together with the choice of ADR 0027.
4. **Adding up**, single rights with reason and end, and the change-over with the comparison.
5. **Packages for giving**, conversations without rights per conversation, and the end of groups.

Machine access per role (ADR 0003 decision 11) and the vault by role (ADR 0012) use this same answer and these pages, and get none of their own.

## Not chosen

- **Only new pages, with the calculation as it is.** Then a page has to explain why a right that is there does not count.
- **Rights that forbid.** They make every answer depend on the order; the exceptions inside one right (a folder except one part) stay.
- **A right to switch roles during a session.** One more thing to understand; a connection with a smaller choice does the same.
- **Turning things off after 90 days.** A yearly job would then fail at the moment it is needed.

## Consequences

- One AI is one line, and "through what" stands with each right.
- An AI with several connections holds more in total than each connection. A stolen key still reaches only the choice of that connection.
- Adding up is easier to understand and gives more than hiding does. That is why the change-over compares, and why sleeping rights stay asleep.
- Until step 4 the page has to say with a sleeping right that it does not count.
