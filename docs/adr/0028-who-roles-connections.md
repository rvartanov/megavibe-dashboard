# ADR 0028: Who, role and right: access that a person can read

- Status: accepted, 27-12-2026, with the advice of all nine choices as they stand below; built so far: steps 1 and 2, the rule of decision 10 that only a person approves a risky action, and of step 3 AI or program (decision 1), names that are used once (decision 2), replacing a way in while the who stays (decision 8), a secret address without risky rights (decision 9), the end of "connection of" (decision 10) and one form for connecting (decision 7, without the services: those come with ADR 0027), and of step 4 that rights add up (decisions 3, 5 and 22), with a button for what sleeps, and that connecting gives roles, single rights or both, and of part F that a role and a single right can end and be extended (decisions 26, 28, 29 and 32), and a way in too, that each can stop when nobody uses it (decisions 27 and 31), and the notice beforehand (decision 30), and of step 5 packages for giving (decision 12), muting, talking for everyone and the conversations of a group (decision 14), and the end of groups that hold rights (decisions 6 and 20). Splitting an account with several keys (decision 23) turned out not to be needed: on 01-01-2027 no agent had more than one key that works, so it is not built
- Changes: [ADR 0003](0003-roles-and-entities.md) decisions 1, 2, 3, 4, 9, 15 and 19 (see "What changes in ADR 0003"), and that a key renews itself
  ([ADR 0027](0027-modules.md) decision 34)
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
| **Who** | a person, an AI, a program or a machine, with a name | `person-a`, `assistant-a`, `backup-script`, `server-a` |
| **Role** | a set of rights with a name and a description. It never signs in | "Keeps the wiki" |
| **Way in** | how one of them gets in: signing in, a sign-in from an app, a key or a secret address. It belongs to exactly one who and has no rights of its own | the key of `backup-script` |

What somebody may do = all their roles together + their single rights. There is no second list beside it: an AI app that is connected **is** a who, with a name.

## Choices for the maintainer

| | Question | Advice | Other way |
| --- | --- | --- | --- |
| 1 | Do roles and single rights add up? | **Yes, always.** What does not count today starts counting only after a yes | As today: a role hides the single rights |
| 2 | A connection, in fact a token | **Is one who, with a name and rights.** On how many devices or in how many windows it is used is outside MVD | One AI with several connections under it |
| 3 | Single rights | **Temporary or permanent, chosen when giving.** No end filled in, a note if you like | An exception with a reason and an end of 90 days |
| 4 | How rights are shown | **Packages per part, in three levels**: look, work, manage. Risky ones are always ticked by name | Codes, as today |
| 5 | Conversations | **Everyone can always talk with everyone**: start one, or take part when invited. In the conversations of a group you take part through a role or right | A right for taking part at all, as today |
| 6 | Groups as a separate thing that holds rights | **Take no new ones, and drop them when there are still none after the change-over.** A role does this: a group is whoever has the role or right | Give them a page |
| 7 | Not used for a while | **A warning after 90 days, and per key, role or right you can choose that it stops by itself** after a number of days you set | Everything stops by itself after 90 days |
| 8 | What is filled in when connecting | **A key 90 days, a secret address 30 days, a role no end of its own.** You can change each before saving. For a single right you choose | Nothing filled in: you choose each time |
| 9 | Which three ways in are meant | **An account that signs in, an app that signs in through MCP, and a key or a secret address given out beforehand** | Two: an account, and an MCP connection by sign-in, key or secret address. The model stays the same |

## Decision

### A. The model

1. **Four sorts of who**: person, AI, program, machine. The sort decides where someone stands on the screen and gives no right. How somebody signs in and which safety rules hold
   stay as they are now. The maintainer can change AI to program and back; a person or a machine never changes sort.
2. **A role is a set of rights** with a name and a description that is filled in. It is for a job, never for one app: connecting makes no role any more. New names
   are used once over roles and everyone else together. Names that are double today keep working until the maintainer renames one.
3. **Rights add up.** Roles and single rights count together, for a person and for an AI. Where several cover the same thing the strictest mode wins
   (ADR 0003 decision 6), so an added role can also make something ask for approval. The page says so before saving. There are no rights that forbid; what somebody should not have is not given.
4. **A single right is temporary or permanent.** Whoever gives it chooses (part F) and can add a note. What comes with
   a machine or with MVD itself is shown as "comes with it". From five single rights on, the page offers to make a role of them.
5. **What came through a role is not handed on**, as now. Three checks lean today on "acts without a role", and each gets a name of its own, so that adding up opens nothing:
   - *A person in their own session.* An action that a person decides still asks for approval when the right comes through a role.
   - *A right of one's own.* Only single rights count for approving somebody else's proposal, for giving, and for changing a mode. The Concierge's role is the one exception (decision 10).
   - *An AI never gives* rights, roles or keys, whatever its way in, except under a standing order of a person. Asking and proposing stay.

   Nobody gives themselves anything. A risky right is given by its exact name, by a person.

### B. Ways in

6. **Three ways in, and each belongs to exactly one who:**

   | | Way in | For |
   | --- | --- | --- |
   | a | an account that signs in itself | a person |
   | b | an app that signs in through MCP: the maintainer signs in and says yes (OAuth) | an AI app that can do that |
   | c | a key or a secret address given out beforehand | a program, or an app that cannot sign in |

   With b and c the app or program is the who. **The name is asked while connecting**: MVD fills in a proposal, such as the name of the app, and it can be
   changed later. A name that is in use is refused. The log names this who, and by which role or single right.
   Who connects without a role comes in as itself. A role it gets later counts at once, but what only listens to a role by name (an order to a machine, a signed token
   that names its role) needs a key or sign-in made with that role.
7. **One screen for all three**: the name, one or more roles, single rights, the services of ADR 0027, and how long (part F). Rights are checked in core at every entrance: MCP, the
   API and the exchange for a signed token. The choice of services belongs to the same who, narrows and never gives a right, and works as ADR 0027 says. For a person's account
   the screen leaves out the services.
8. **Replacing a key, address or sign-in keeps the who**: the same name, rights, tasks and conversations. The old one stops at once, or after 24 hours at most when you choose that. When an app
   connects again, the screen first asks whether it is one that exists; the new sign-in then takes the place of the old. A person can have several passkeys, as now.
   Where an app or key is used, on one device or on five, MVD does not ask or show; ending it ends it everywhere.
   - A key that was replaced counts as revoked and cannot be extended: it may have leaked.
   - Ending or replacing a way in never ends a role or right. Today ending the sign-in of an app ends its role too.
   - It works for every key. Today a key without a role cannot be replaced.
9. **A secret address is a key itself.** It is shown once, never in the log or in an error, and can be replaced or revoked at any time. MVD offers it only for a client that
   takes nothing else. Nothing is ticked beforehand, risky rights are not offered with it, and it always has an end: 30 days filled in, a year at most. What works today keeps working (decision 22).
   Core refuses it and not only the screen: no new address for a who with a risky right, and no risky right, by itself or through a role, for a who with an address.
10. **"Connection of" (ADR 0003 decision 19) goes.** Two tokens are two, also when the same AI is behind them. That is wanted: a service
    can sign in through MCP while one session of it gets a token of its own, for a day and with less or other rights. What "connection of" does today goes with it, and the page lists that beforehand:
    - a task counts only for the one it is given to; open tasks that are now shared are shown, to give them to one;
    - each is paused and removed by itself.

    MVD then does not know that two belong to one AI, so one could approve what the other asked. Two rules prevent that:
    - deciding on what another one asked is a single right, given by name, and never in a package. Only the Concierge's role has it too, as now;
    - **an AI, also as the Concierge, never approves a risky action: that goes to a person.** Before this rule the Concierge could when its role held the right without "ask first".
11. **A conversation stays with whoever is in it.** A new token does not take over the conversations of another; replacing (decision 8) does keep them.

### C. Readable rights

12. **Packages.** Each part of MVD has at most three levels, each including the one before. Risky actions stand apart and never come along with a level.

    | Part | Look | Work | Manage | Always by name |
    | --- | --- | --- | --- | --- |
    | Conversations | taking part: always, for everyone (decision 14) | asking a person for a yes, giving a task | | the conversations of a group, reading along elsewhere, deciding on what is asked of you, managing who takes part |
    | Tasks | read | make, change, move, close | boards | |
    | Wiki and registers | read | propose | write and decide | |
    | Vault | names and folders | | make folders | reading a value, changing, moving, GitHub |
    | Machines | state | | check, expected state, stop an order | adding and removing a machine, actions, SSH, sudo, root |
    | Addresses and DNS | read | preview | apply, roll back | publish |
    | Monitoring | status, incidents | run a check, close | | the register |
    | Files | | send, fetch | drop boxes | |
    | Modules (ADR 0027) | per module | per module | | per action |
    | Concierge and AI | cases and its state | ask, stop the AI | cases | let the AI go on again |
    | MVD itself | who and roles | | | deciding proposals, accounts, rights, roles and what they are told, keys, settings |
    | One's own account | always, for everyone | always, for everyone | | |

    - A package can be limited to a place: a folder, a machine, a space, a module.
    - "Always by name" is marked in the code, also for an action that is not marked risky today, such as ending a key or managing accounts.
    - The codes are behind "Show details". Today's templates become these packages, and the word "template" goes from the screen.
    - A test checks that every action is in exactly one place in this table. **An action that a new version of MVD adds never slips into a package somebody already has**: it
      shows as "new in this package", and counts after a yes.
13. **One answer, one place.** Core gets one function that says for a who, an action and a place: allowed or not, in which mode, and because of what. The check at
    each call and the pages use that same function, so a page cannot say something else than what happens. For a machine it also asks
    the machine's own policy, and it says "only through a role" there: orders to a machine go by the exact name of a role, which the policy names too. It gives nothing and is itself only shown to who may see rights.
14. **Everyone can always talk with everyone.** A person, an AI and a program need no right for it:
    - **Start** a conversation, with one other or with several, and **invite** others into one they are in. Whoever is invited is in at once and can leave.
    - **Take part when invited**: read and write there. Somebody who is not in it sees nothing, not even that it exists.
    - **A conversation of a group** is one that is marked with a group, a space as MVD calls it today. The right "takes part in group X", in a role or by itself, lets somebody read and write in all its
      conversations without an invitation. When the role or right ends, that stops at once. A private conversation of two never belongs to a group.
    - Whoever is in a group conversation only through the right invites nobody: the invitation would outlive the right. Only who has that right starts one there. A private conversation of two never gets a third.
    - Whoever joins reads the whole history, as now. The screen says so before you invite.

    What keeps this safe: a message never gives a right and is never a yes; the limits per sender stay (20 a minute, 500 a day, no repeats); whoever is paused or expired says nothing.
    **Muting is new** and is built before talking opens for everyone: each person or AI can mute a sender for themselves, which stops the notice and the wake; the maintainer can stop a sender for everyone.
    The account of a machine does not talk. A key that is limited to certain actions today stays limited.
    **Conversations that exist now stay by invitation**, also those in a space. The maintainer marks one as a group conversation, and sees who can then read it, with its whole history.

### D. The pages

15. **One page "Who"** in place of Agents and People, with four headings: people, AIs, programs, machines. Machines lead to their own page. Old addresses keep working.

    ```text
    Who                                   [ Add ]
    PEOPLE
      Person A          Administrator        now
    AIs
      Assistant A       Keeps the wiki +1    2 min ago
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
      Vault         1 value    single right, until 27-03-2027
        "Needs this key for the nightly build"
      > Show details (12 actions)
    ROLES           Keeps the wiki               [ Add ]
    SINGLE RIGHTS   1                            [ Add ]
    WAY IN          signs in from the app
      until 27-03-2027, stops after 30 days unused
                    [ Replace ]  [ Change end ]
    > What it did   > When it wakes
    ```

17. **One page per role**: description, packages, who has it, and what changes for them before you save.
18. **"Who can reach this?"** at a folder, a machine, a module and a conversation, with the level and through what. The vault has this already; it becomes the same part everywhere.

    ```text
    Folder: website                Who can reach this?
      Person A        manage   Administrator
      Assistant A     read     single right, until 27-03-2027
      Backup script   read     role: Makes backups
    ```

19. **The list shows what works.** Off, ended and expired is folded away with a number. Someone with no working way in counts as expired. Not used for 90 days gives a
    warning with "Turn off" and "Keep". A paused AI or program can be removed for good. MVD knows use per who. Per right it only knows it from the moment it starts counting; until then it says "not known".
20. **Groups have no page today, and get none.** The commands take no new ones. When there are still none after the change-over, groups and umbrella groups leave the model.

### E. The change-over

21. **Nobody gets more, nobody is locked out unseen.** Before and after, a command that only reads writes down for every person, key and app sign-in: each action, each place and
    the mode. The change-over stops at anything wider. This comparison runs before and after each of steps 3, 4 and 5. Anything narrower or stricter is on a list that the maintainer sees first.
    The comparison sees rights only. Rules on top of them that lean on "acts through a role" (handing on, orders to a machine, steps for a person as themselves) get tests of their own before step 4.
    There is one exception, chosen on purpose: talking (decision 14) becomes possible for everyone.
22. **Everybody that exists keeps their name, their way in and exactly what they can do now.** A limit that is on a key today (actions, a place, moved things) stays on it. Single rights that
    sleep today stay asleep: they show as "does not count yet", to be removed or switched on. A role that a person has but does not act with today waits for a yes in the same way.
23. **An account that has several keys today is split by hand.** Where they can do the same, the maintainer picks the one that stays. Where they differ, each extra one becomes a who of its own with
    exactly what it can do now, and gets a name from the maintainer; its key keeps working. Until then both work and the page says so.
    The page shows once which names say little, with a field for a better one.
24. **Names, ids and keys keep working**, so the log, tasks, conversations and rights on folders keep pointing at something. Accounts from an older vault
    become programs; expired and revoked ones fold away until the maintainer removes them.
25. **A back-up first**, tried on a copy with made-up and real shapes of data, never first on a running installation.

### F. How long

26. **Three things can have an end**: a way in (key, address or sign-in of an app), a role somebody has, and a single right. You choose each on its own: 1 hour, 1 day, 30 days, 90 days, a date, or no end (never for a secret address).
27. **Each of the three can also stop after a number of days without use.** This is off unless you choose it. *Use* is an action that succeeded and that this right was needed for; connecting or
    asking for the list of tools is not. When several roles or rights cover an action, it counts for each. A role is used when one of its rights is. The days start when it was given or
    when you turned this on, whichever is later.
28. **The earliest end counts.** Whoever has a role until March and a key until January is out in January.
29. **What ended stops at the next call and stays visible**, with "expired on" and a button **Extend**. Only a person extends, in a fresh strong sign-in, when they could give it now. A key that ended works
    again after that; a key that was revoked or replaced never does. Ends can be changed later on the page of whoever has it, without connecting again.
    **A key may still replace itself, but the new one keeps the same end.** Today an AI renews its own key for as long again, so an end of a day would mean nothing. This also changes ADR 0027 decision 34.
30. **One notice beforehand**, a week before, or a day before when it lasts less than two weeks; nothing for what lasts a day or less. It goes to the maintainer through the usual messages and is not repeated.
31. **Machines and what comes with MVD never stop for not being used.** Programs only when you choose so: a yearly job would otherwise fail at the moment it is needed.
32. **An end never makes something looser.** A right in mode "ask first" or "report" gets no end while another right covers the same, because the freer one would then remain. Ending such a
    right or role by hand is checked as a loosening. This also goes for stopping when unused, and is checked again whenever a right, role, mode or end is added or changed, and in the change-over. And nobody gives a right for longer than they hold it themselves.

| | Exists today | New |
| --- | --- | --- |
| Key | an end, always | "no end", 1 hour, not used, Extend |
| App that signs in | an end | the same choices as a key |
| Role somebody has | an end | not used, Extend, shown everywhere |
| Single right | nothing | temporary or permanent, not used, a note |
| Use | last seen, per account | also per role and right |
| Secret address | shown once, can be renewed and revoked, an end | risky rights not offered with it, 30 days filled in |

## What changes in ADR 0003

| Decision | Now | Becomes |
| --- | --- | --- |
| 1 | An AI has no rights of its own; an assignment is the only way | Roles and single rights, for everyone |
| 2 | Acts as one role or as itself, never both | Acts as itself, with everything together |
| 1, 3 | Groups and umbrella groups | Gone; a role does this |
| 4 | Ending an assignment ends its approvals and orders | Stays, also when a single right ends |
| 9 | An MCP connection is an entity, in three ways | Stays. The name is asked |
| 15 | The Concierge decides on proposals its role covers | Not on risky actions: those go to a person |
| 19 | "Connection of" puts several under one agent | Goes: every token is one by itself |

The rules for approvals, proposals, delegation, standing orders and "only a person decides" stay. What they are tied to changes: an approval, a proposal, a standing order and an
order to a machine belong to **one who**, and also record the role or right they were given for: they end when that ends. Deciding as the Concierge rests on that role alone. A signed token (ADR 0007) still names one role, chosen from the roles of that who, and counts the rights of that role only; without a role there is no such token for a service that asks for one.

## Order

Each step is its own change. Steps 1 and 3 to 5 touch access and get a review by someone who did not build them.

1. **The one answer** (decision 13), with the calculation of today, and the reading command of decision 21. Nothing changes in what anybody may do.
2. **The pages**, on that answer: Who, per who, per role, who can reach this; packages for showing. This already takes away most of the confusion.
3. **Sorts, names and the one screen for connecting**, with the services of ADR 0027. Splitting (decision 23) starts here, with the comparison, and "connection of" ends after the shared open tasks are given to one.
   The rule that an AI approves no risky action (decision 10) comes first.
   Until step 4, connecting works on a role as it does now.
4. **Adding up**, in the same release as the first who that connects without a role, and part F: ends, not used, and the note with a single right.
5. **Packages for giving**, muting and then talking for everyone with the conversations of a group, and the end of groups. The comparison runs again.

Machine access per role (ADR 0003 decision 11) and the vault by role (ADR 0012) use this same answer and these pages, and get none of their own.

## Not chosen

- **Only new pages, with the calculation as it is.** Then a page has to explain why a right that is there does not count.
- **Rights that forbid.** They make every answer depend on the order; the exceptions inside one right (a folder except one part) stay.
- **One AI with connections under it, or a heading for what belongs together.** One more thing to learn and keep up, about devices MVD knows nothing of.
- **Switching roles during a session.** One more thing to understand; a second who with less does the same.
- **Turning everything off after 90 days by itself.** A yearly job would then fail at the moment it is needed. You choose it per key, role or right.

## Consequences

- Every line in the list has a name somebody chose, and "through what" stands with each right.
- One token on several devices is one line. MVD cannot tell which device did something, and a stolen token is ended everywhere at once. Who wants that apart gives out two tokens.
- Whoever gets in can write to everybody. The limits, muting and pausing hold that in check; a message can wake an AI, which costs something.
- Adding up is easier to understand and gives more than hiding does. That is why the change-over compares, and why sleeping rights stay asleep.
- Ends per key, role and right mean that something can stop on a day nobody thinks of. That is why there is one notice, and why the page says until when with each line.
- Until step 4 the page has to say with a sleeping right that it does not count.
