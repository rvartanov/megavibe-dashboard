# ADR 0028: Who, role and right: access that a person can read

- Status: proposed, 27-12-2026; nothing is built. The choices below wait for the maintainer
- Changes: [ADR 0003](0003-roles-and-entities.md) decisions 1, 2, 3, 9 and 19 (see "What changes in ADR 0003")
- Belongs with: [ADR 0027](0027-modules.md) (modules, and which services one sees), [ADR 0012](0012-vault-by-role.md) (vault by role),
  ADR 0003 decision 11 (machine access)
- Nederlands: [0028-who-roles-connections.nl.md](0028-who-roles-connections.nl.md)

## Why

The model of the maintainer is simple: **a role is a set of rights, and an entity has one or more roles, single rights, or both.** MVD does something else today,
and its pages make it harder to see:

- **Single rights often do not count.** An AI that signs in with a key for a role has the rights of its roles only. Single rights on the same AI are
  shown, but do nothing with that key. They do count for a key without a role.
- **Names say little.** Connecting makes a new agent each time with whatever name was typed, and choosing separate rights while connecting also makes a new role with
  the same name. So a list fills with names nobody recognises, and one name is both an agent and a role.
- **Rights are codes.** MVD has 135 actions. A role shows them one by one.
- **Everything without a face is an "agent"**: an AI, a script with a key, an account taken over from an older vault. A machine is told apart by its name only.
- **An end is hard to find.** A key and a role can have an end date today. A single right cannot, and nothing can stop because it is not used.
- **Nothing answers the two questions a person has**: what may this one do, and who can reach this? Only the vault answers the second.

## The model

| Word on the screen | What it is | Example |
| --- | --- | --- |
| **Who** | a person, an AI, a program or a machine, with a name | `person-a`, `assistant-a-phone`, `backup-script`, `server-a` |
| **Role** | a set of rights with a name and a description. It never signs in | "Keeps the wiki" |
| **Way in** | how one of them gets in: signing in, a sign-in from an app, a key or a secret address. It belongs to exactly one who and has no rights of its own | the key of `backup-script` |

What somebody may do = all their roles together + their single rights. There is no second list beside it: an AI app that is connected **is** a who, with a name.

## Choices for the maintainer

| | Question | Advice | Other way |
| --- | --- | --- | --- |
| 1 | Do roles and single rights add up? | **Yes, always.** What does not count today starts counting only after a yes | As today: a role hides the single rights |
| 2 | An AI app or program that is connected | **Is one who with a name of its own, and has its own rights.** What belongs together can stand under one heading; that gives no rights | One AI with several connections under it, each with a smaller choice |
| 3 | Single rights | **An exception with a reason, and an end of 90 days filled in**; "no end" is a choice you make | No end asked |
| 4 | How rights are shown | **Packages per part, in three levels**: look, work, manage. Risky ones are always ticked by name | Codes, as today |
| 5 | Conversations | **One right to take part; being a member decides where.** No rights per conversation | A right per conversation, as today |
| 6 | Groups | **Take no new ones, and drop them when there are still none after the change-over** | Give them a page |
| 7 | Not used for a while | **A warning after 90 days, and per key, role or right you can choose that it stops by itself** after a number of days you set | Everything stops by itself after 90 days |
| 8 | What is filled in when connecting | **The key 90 days, a role no end of its own, a single right 90 days.** You can change each before saving. A secret address: 30 days | Nothing filled in: you choose each time |
| 9 | Which three ways in are meant | **An account that signs in, an app that signs in through MCP, and a key or a secret address given out beforehand** | Two: an account, and an MCP connection by sign-in, key or secret address. The model stays the same |

## Decision

### A. The model

1. **Four sorts of who**: person, AI, program, machine. The sort decides where someone stands on the screen and gives no right. How somebody signs in and which safety rules hold
   stay as they are now. The maintainer can change AI to program and back; a person or a machine never changes sort.
2. **A role is a set of rights** with a name and a description that is filled in. It is for a job, never for one app: connecting makes no role any more. New names
   are used once over roles and everyone else together. Names that are double today keep working until the maintainer renames one.
3. **Rights add up.** Roles and single rights count together, for a person and for an AI. Where several cover the same thing the strictest mode wins
   (ADR 0003 decision 6), so an added role can also make something ask for approval. The page says so before saving. There are no rights that forbid; what somebody should not have is not given.
4. **A single right is an exception.** It has a reason, and an end unless the maintainer chooses none (part F). What comes with
   a machine or with MVD itself is no exception and is shown as "comes with it". From five single rights on, the page offers to make a role of them.
5. **What came through a role is not handed on**, as now. Three checks lean today on "acts without a role", and each gets a name of its own, so that adding up opens nothing:
   - *A person in their own session.* An action that a person decides still asks for approval when the right comes through a role.
   - *A right of one's own.* Only single rights count for approving somebody else's proposal, for giving, and for changing a mode.
   - *An AI never gives* rights, roles or keys, whatever its way in. Asking and proposing stay.

   Nobody gives themselves anything. A risky right is given by its exact name, by a person.

### B. Ways in

6. **Three ways in, and each belongs to exactly one who:**

   | | Way in | For |
   | --- | --- | --- |
   | a | an account that signs in itself | a person |
   | b | an app that signs in through MCP: the maintainer signs in and says yes (OAuth) | an AI app that can do that |
   | c | a key or a secret address given out beforehand | a program, or an app that cannot sign in |

   With b and c the app or program is the who. **The name is asked while connecting**: MVD fills in a proposal, such as the name of the app and the device, and it can be
   changed later. A name that is in use is refused. The log names this who, and by which role or single right.
7. **One screen for all three**: the name, one or more roles, single rights, the services of ADR 0027, and how long (part F). Rights are checked in core at every entrance: MCP, the
   API and the exchange for a signed token. The choice of services belongs to the same who, narrows and never gives a right, and works as ADR 0027 says. For a person's account
   the screen leaves out the services.
8. **Replacing a key, address or sign-in keeps the who**: the same name, rights, tasks and conversations. The old one stops at once, or after 24 hours at most when you choose that. When an app
   connects again, the screen first asks whether it is one that exists; the new sign-in then takes the place of the old. So an AI or program has one way in at a time.
   A person can have several passkeys, as now.
9. **A secret address is a key itself.** It is shown once, never in the log or in an error, and can be replaced or revoked at any time. MVD offers it only for a client that
   takes nothing else. Nothing is ticked beforehand, risky rights are not offered with it, and it always has an end: 30 days filled in, a year at most. What works today keeps working (decision 22).
10. **Belongs together** is what is left of "connection of" (ADR 0003 decision 19). It puts, for example, the phone and the laptop of one AI under one heading. **It never gives, widens or passes
    on a right**, and an end of the one does not touch the others. Today it does more than show, and that stays:
    - a task for one counts for all of them, each as far as it may read the board;
    - pausing the first on its page pauses the others.

    One thing is new, and it only narrows: **they are one party** wherever a rule says "not yourself", "not what you made" or "not a role you fill". One never approves what another
    asked; MVD compares single accounts there today. Taking somebody out of the group therefore takes a strong sign-in, as now.
11. **Conversations stay with the one that has them.** Putting names under one heading does not show one what another reads.

### C. Readable rights

12. **Packages.** Each part of MVD has at most three levels, each including the one before. Risky actions stand apart and never come along with a level.

    | Part | Look | Work | Manage | Always by name |
    | --- | --- | --- | --- | --- |
    | Conversations | read | write, start, ask | members, assigning | reading along where you are no member |
    | Tasks | read | make, change, move, close | boards | |
    | Wiki and registers | read | propose | write and decide | |
    | Vault | names and folders | | make folders | reading a value, changing, moving, GitHub |
    | Machines | state | | check, expected state, stop an order | adding and removing a machine, actions, SSH, sudo, root |
    | Addresses and DNS | read | preview | apply, roll back | publish |
    | Monitoring | status, incidents | run a check, close | | the register |
    | Files | | send, fetch | drop boxes | |
    | Modules (ADR 0027) | per module | per module | | per action |
    | Concierge and AI | cases and its state | ask, stop the AI | cases | let the AI go on again |
    | MVD itself | who and roles | | requests and proposals | accounts, rights, roles and what they are told, keys, settings |
    | One's own account | always, for everyone | always, for everyone | | |

    - A package can be limited to a place: a folder, a machine, a space, a module.
    - "Always by name" is marked in the code, also for an action that is not marked risky today, such as ending a key or managing accounts.
    - The codes are behind "Show details". Today's templates become these packages, and the word "template" goes from the screen.
    - A test checks that every action is in exactly one place in this table. **An action that a new version of MVD adds never slips into a package somebody already has**: it
      shows as "new in this package", and counts after a yes.
13. **One answer, one place.** Core gets one function that says for a who, an action and a place: allowed or not, in which mode, and because of what. The check at
    each call and the pages use that same function, so a page cannot say something else than what happens. For a machine it also asks
    the machine's own policy, and it says "only through a role" there: orders to a machine go by the exact name of a role, which the policy names too. It gives nothing and is itself only shown to who may see rights.
14. **Taking part in a conversation** is one right on the space, and membership decides which conversations. MVD asks both today already. Reading along where you are no
    member and managing members keep a place of their own. **An old right on one conversation never turns into a right on the space by itself**: that would add starting
    conversations and wake memberships that sleep now. It stays, shown at the conversation, until the maintainer replaces or removes it.

### D. The pages

15. **One page "Who"** in place of Agents and People, with four headings: people, AIs, programs, machines. Machines lead to their own page. Old addresses keep working.

    ```text
    Who                                   [ Add ]
    PEOPLE
      Person A          Administrator        now
    AIs
      Assistant A
        Phone           Keeps the wiki +1    2 min ago
        Laptop          Keeps the wiki       3 days ago
      Assistant B       Reads along          95 days ago  ! not used
    PROGRAMS
      Backup script     Vault: 1 folder      today
    > Off or expired (14)
    ```

16. **One page per who**, which answers "what may this one do?" and says "through what?" with each line.

    ```text
    Assistant A, phone                    AI, active
    MAY DO
      Wiki          Work       through: Keeps the wiki
      Tasks         Work       through: Keeps the wiki
      Vault         1 value    exception, until 27-03-2027
        "Needs this key for the nightly build"
      > Show details (12 actions)
    ROLES           Keeps the wiki               [ Add ]
    EXCEPTIONS      1                            [ Add ]
    WAY IN          signs in from the app
      until 27-03-2027, stops after 30 days unused
                    [ Replace ]  [ Change end ]
    BELONGS WITH    Assistant A, laptop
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
    warning with "Turn off" and "Keep". A paused AI or program can be removed for good. MVD knows use per who. Per right it only knows it from the moment it starts counting; until then it says "not known".
20. **Groups have no page today, and get none.** The commands take no new ones. When there are still none after the change-over, groups and umbrella groups leave the model.

### E. The change-over

21. **Nobody gets more, nobody is locked out unseen.** Before and after, a command that only reads writes down for every person, key and app sign-in: each action, each place and
    the mode. The change-over stops at anything wider. This comparison runs before and after each of steps 3, 4 and 5. Anything narrower or stricter is on a list that the maintainer sees first.
22. **Everybody that exists keeps their name, their way in and exactly what they can do now.** A limit that is on a key today (actions, a place, moved things) stays on it. Single rights that
    sleep today stay asleep: they show as "does not count yet", to be removed or switched on. A role that a person has but does not act with today waits for a yes in the same way.
23. **An AI or program with several live ways in is split by hand.** Where they can do the same, the maintainer picks the one that stays. Where they differ, each extra one becomes a who of its own with
    exactly what it can do now, and gets a name from the maintainer; its key keeps working. Until then both work and the page says so. "Connection of" becomes "belongs together", without a change in rights.
    The page shows once which names say little, with a field for a better one.
24. **Names, ids and keys keep working**, so the log, tasks, conversations and rights on folders keep pointing at something. Accounts from an older vault
    become programs; expired and revoked ones fold away until the maintainer removes them.
25. **A back-up first**, tried on a copy with made-up and real shapes of data, never first on a running installation.

### F. How long

26. **Three things can have an end**: a way in (key, address or sign-in of an app), a role somebody has, and a single right. You choose each on its own: 1 hour, 1 day, 30 days, 90 days, a date, or no end.
27. **Each of the three can also stop after a number of days without use.** This is off unless you choose it. *Use* is an action that succeeded and that this right was needed for; connecting or
    asking for the list of tools is not. When several roles or rights cover an action, it counts for each. A role is used when one of its rights is. The days start when it was given or
    when you turned this on, whichever is later.
28. **The earliest end counts.** Whoever has a role until March and a key until January is out in January.
29. **What ended stops at the next call and stays visible**, with "expired on" and a button **Extend**. Only a person extends, in a fresh strong sign-in, when they could give it now. A key that ended works
    again after that; a key that was revoked never does. Ends can be changed later on the page of whoever has it, without connecting again.
30. **One notice beforehand**, a week before, or a day before when it lasts less than two weeks; nothing for what lasts a day or less. It goes to the maintainer through the usual messages and is not repeated.
31. **Machines and what comes with MVD never stop for not being used.** Programs only when you choose so: a yearly job would otherwise fail at the moment it is needed.
32. **An end never makes something looser.** A right in mode "ask first" or "report" gets no end while another right covers the same, because the freer one would then remain. Ending such a
    right or role by hand is checked as a loosening. And nobody gives a right for longer than they hold it themselves.

| | Exists today | New |
| --- | --- | --- |
| Key | an end, always | "no end", 1 hour, not used, Extend |
| App that signs in | an end | the same choices as a key |
| Role somebody has | an end | not used, Extend, shown everywhere |
| Single right | nothing | end, not used, reason |
| Use | last seen, per account | also per role and right |
| Secret address | shown once, can be renewed and revoked, an end | risky rights not offered with it, 30 days filled in |

## What changes in ADR 0003

| Decision | Now | Becomes |
| --- | --- | --- |
| 1 | An AI has no rights of its own; an assignment is the only way | Roles and exceptions, for everyone |
| 2 | Acts as one role or as itself, never both | Acts as itself, with everything together |
| 1, 3 | Groups and umbrella groups | Take no new ones, later gone |
| 9 | An MCP connection is an entity, in three ways | Stays. The name is asked, and each has one way in at a time |
| 19 | "Connection of" is about names only | "Belongs together": names, tasks, and one party for "not yourself" |

The rules for approvals, proposals, delegation, standing orders and "only a person decides" stay. What they are tied to changes: an approval, a proposal, a standing order and an
order to a machine belong to **one who**, not to a role they have. Deciding as the Concierge rests on that role alone. A signed token (ADR 0007) still names one role, chosen from the roles of that who, and counts the rights of that role only; without a role there is no such token for a service that asks for one.

## Order

Each step is its own change. Steps 1 and 3 to 5 touch access and get a review by someone who did not build them.

1. **The one answer** (decision 13), with the calculation of today, and the reading command of decision 21. Nothing changes in what anybody may do.
2. **The pages**, on that answer: Who, per who, per role, who can reach this; packages for showing. This already takes away most of the confusion.
3. **One party** (decision 10), then **sorts, names and the one screen for connecting**, with the services of ADR 0027. Splitting (decision 23) starts here, with the comparison.
   Until step 4, connecting works on a role as it does now.
4. **Adding up**, in the same release as the first who that connects without a role, and part F: ends, not used, and the reason with a single right.
5. **Packages for giving**, conversations without rights per conversation, and the end of groups. The comparison runs again.

Machine access per role (ADR 0003 decision 11) and the vault by role (ADR 0012) use this same answer and these pages, and get none of their own.

## Not chosen

- **Only new pages, with the calculation as it is.** Then a page has to explain why a right that is there does not count.
- **Rights that forbid.** They make every answer depend on the order; the exceptions inside one right (a folder except one part) stay.
- **One AI with connections under it, each with a smaller choice.** Then there are two lists to read, what the AI may do and what this connection may do, and one more word to learn.
- **Switching roles during a session.** One more thing to understand; a second who with less does the same.
- **Turning everything off after 90 days by itself.** A yearly job would then fail at the moment it is needed. You choose it per key, role or right.

## Consequences

- Every line in the list has a name somebody chose, and "through what" stands with each right.
- An AI on two devices is two lines with rights of their own. A role gives both the same; a single right has to be given to each. A stolen key reaches only what that one may do.
- Adding up is easier to understand and gives more than hiding does. That is why the change-over compares, and why sleeping rights stay asleep.
- Ends per key, role and right mean that something can stop on a day nobody thinks of. That is why there is one notice, and why the page says until when with each line.
- Until step 4 the page has to say with a sleeping right that it does not count.
