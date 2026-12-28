# MVD's manifesto

**Status: draft, not in force.** It takes effect when the maintainer approves it. *(proposal)* marks
what was filled in while writing; *(planned)* is decided and not built; *(direction)* is chosen and
not designed. The rest sums up earlier choices.

## 0. What this page is for *(proposal)*

It says why MVD exists and what that rules in and out, so that a person and an AI reach the same
answer before anything is built.

- **Who uses it, and when.** The maintainer, when choosing what comes next. An agent, before it writes a
  design or an issue. A reviewer, when asking whether a change belongs here at all.
- **What it must settle.** Does this belong in MVD: as a part, as a module, or somewhere else? May an agent
  do it alone, or does it take a person? Which goal gives way when two pull apart?
- **What does not belong here.** Rules that hold for any app, how something is built, plans and dates, and
  anything about one installation.
- **Next to the other texts.** This page says why, and where MVD ends. An [ADR](adr/) chooses how, and names
  the goal it serves. [AGENTS.md](../AGENTS.md) says how the work is done. An issue is one piece of work for
  one goal. When an ADR and this page disagree, nobody picks quietly: the maintainer decides which one
  changes. Until then the ADR holds.
- **How we notice that it works.** Of the next ten choices in dispute, at least eight are settled by pointing
  at one line here. A line that has settled nothing in half a year is sharpened or goes.

It changes only with the maintainer's yes, with the date and the reason at the bottom.

## 1. What MVD is for

Somebody has servers and apps of their own, and AI agents of different makers who look after them.
**MVD is where those agents do that work, and where the person stays in charge of it:** they see what
happens, decide what is risky, hand work over and take it back, and can stop it.

It is made for one person's estate. More people can take part, but MVD is no service for customers.

It will also be the place where that person's documents and the memory of their agents live, whichever AI
they use *(direction)*.

## 2. Why have it

- Agents of different makers do not know of each other. Without MVD the person carries messages between them.
- An agent that can work on a server needs a key to it. Without MVD that key lies in a file or a chat, and
  nobody can say afterwards which agent did what.
- Questions from agents get lost in ten separate chats. Here they are one list.
- Every tool brings its own sign-in, rights and place for keys. Here there is one of each.
- Changing AI provider otherwise means starting over: new connections, lost history.

## 3. Goals: how it works, and how it does not

The order is a *(proposal)*; it counts when goals pull apart (section 4).

### Goal 1. Agents do the work, the person stays in charge

*Sub-goals: ask one role for something anywhere in the estate; choose per role what goes by itself; stop it.*

**So it works like this**
- The person asks the Concierge to look into something or arrange it. The one built into MVD then reaches no more than
  both that person and its own role may, stays under a monthly limit on its cost, and stops at one switch. What it
  starts by itself stays within its role.
- The person chooses per role and action: free, told afterwards, or ask first. They may leave even full
  control of a machine free. That is a choice made beforehand, by name, and the machine itself can allow less.
- Some steps are for a person only, whatever a role may do: erasing a secret before its time is up, and
  starting the machines again after "Stop all".
- Deleting a repository or making it public takes a person's yes for each step. If the role has it free or told
  afterwards, an agent may pass on a yes given elsewhere. MVD cannot check that one, and records the words and the place.
- After "Stop all" MVD gives out no new order to any machine. An order that is already there stops at that machine's
  next contact, or at its own time limit.

**And not like this**
- Being told "yes" in a conversation gives an agent a right it did not have.
- One AI approves the risky step of another, also when it is the Concierge *(planned)*.

### Goal 2. The person looks only when something needs them

*Sub-goals: one list of what waits; agents try first; silence means that all is well.*

**So it works like this**
- A question from an agent, an approval and a case stand in one list, on a phone, with the answer or a link
  to where it must be given.
- A check fails at night. The agents get it first, if the person chose that. The person hears that it is
  solved, that only they can go on, or that nobody took it up or the work went silent.
- Only the most serious kind of fault breaks the quiet hours. The rest waits until morning.

**And not like this**
- A page the person has to keep an eye on, or a part with a waiting list of its own.
- A machine that stopped reporting looks healthy because its last report was good.
- An agent asks what it could have looked up, or asks the same thing in two places.

### Goal 3. The person and all agents work as one team

*Sub-goals: reach each other without a go-between; hand over work; find a decision back; swap one AI for another.*

**So it works like this**
- An agent of one maker leaves a task half done. One of another maker takes it up from the task, the
  conversation and the wiki, without the person telling the story again.
- Another AI takes over a role. The role keeps its rights, its history and its log; only who fills it changes.
- A message or task wakes the agent it is for, once a way to wake it is set. Nobody has to pass it on.
- Everyone can start a conversation with everyone, without a right for it *(planned)*. Who joins one reads all of it, and
  the screen says so before the invitation. A private conversation of two never gets a third.
- A decision goes in the wiki's log, and whoever writes it down adds who decided and where. It is not left behind
  in a conversation.
- An AI app in the cloud can take part through a public entrance. There is none until the person opens it, it
  takes strong sign-ins only, and a module is not on it until the person adds that module *(planned)*.

**And not like this**
- What was agreed exists only in the memory of one AI app.
- MVD becomes a chat app for friends, or takes orders from an outside message channel.
- MVD becomes a studio for speech or images. Speaking is another way to type here.

### Goal 4. Keys are safe and still usable

*Sub-goals: see who can reach a key; use it without handing it out; replace it before it ends.*

**So it works like this**
- An agent needs to do something at GitHub. MVD does it for them, or gives a key that ends soon. Other providers follow
  *(proposal)*. Handing out the lasting key is the last choice, one key at a time.
- An item shows which programs and agents read it in the last 30 days, and when it ends if that is filled in. What a person
  looked at is in the log only, and MVD does not see copies made by hand. Replacing goes step by step, and the earlier value stays for a while in case something still used it.
- A key, role or right that is not used for a while gives a warning. It stops by itself only when the person
  chose that for this one, because a yearly job must not fail unseen *(planned)*.
- What is thrown away can be put back for a while, and then goes by itself. Only a person can erase it sooner. That holds
  for an item, and should hold for one earlier value too *(proposal)*. Back-ups keep it until they end.

**And not like this**
- A key in a task, a message, a wiki page or a log.
- MVD as the place for a person's own logins on websites. A password manager fills those in.
- A program that needs one key gets the whole folder.

### Goal 5. Servers and apps can be reached, keep running and are worth keeping

*Sub-goals: see what runs where; one sign-in for all of it; know whether it is healthy, used and what it uses up.*

**So it works like this**
- A new address for an app: MVD shows what will change, applies it on that machine, and can go one step back.
- An app of one's own keeps its own data and address, and lets people sign in through MVD.
- MVD shows whether anybody uses a public site, and warns before an AI allowance runs out. Totals only: it follows no visitor.
- MVD is down. An app with a sign-in of its own goes on for whoever is in, until
  their session ends. An app that lets MVD guard its door is closed to
  everyone, except through an emergency door that the maintainer opens on the machine.

**And not like this**
- The daily traffic of an app runs through MVD, such as the questions a program puts to a model.
- MVD builds or hosts apps, or runs their code.
- MVD copies a provider's console. It links to it, or an agent uses it with a right.

### Goal 6. Data and memory stay the person's own *(direction)*

*Sub-goals: find it with or without AI; every AI works from the same documents; take it all along.*

**So it will work like this**
- Two AIs of different makers get the same question, and answer from the same document, with its source.
- An agent proposes to remember something. It is kept after the person's yes, and they can change or remove it.
- Health stays in the health app and money in the money app. MVD asks them, and keeps at most a pointer.
- Everything can be taken out in formats other programs read, with its source, its links and whose it is.

**And not like this**
- One large copy of everything, that grows old and is one prize for a thief.
- Private documents come in before the vault, the rights and a practised restore are in order.
- Private text goes to a provider without the person having allowed that provider for it.

## 4. When goals pull apart *(proposal)*

1. **In charge before quick.** An agent waits for a yes, even when that costs a night. Who does not want that
   gives the right beforehand, by name, except for the steps that always take a person.
2. **Safe keys before convenience.** A shorter way that shows a lasting key to one more party is not taken when a
   longer way exists.
3. **Running before managing.** An app does its own work without MVD, even if it is then not managed for a while. Only
   signing in and fetching a key may need MVD.
4. **Fewer questions before more insight.** A new notice needs something the person can do about it, or tells how a problem
   ended. What is only good to know stands on a page and calls nobody.
5. **Small before complete.** What serves none of the six goals stays out, also when it is easy to build. A tool that needs
   MVD's sign-in, vault and way in for agents becomes a module. A tool that needs none of them stays outside.

The maintainer may choose otherwise. MVD then says what it means, and the choice goes in an ADR.

## 5. What serves which goal

**Core** is what every part needs and none may do again by itself. A **part** is built in: it shares the
core, the database and the release. A **module** *(planned, [ADR 0027](adr/0027-modules.md))* is a program of its own
that uses MVD's sign-in, vault and address for agents.

| | Kind | Goal | State |
| --- | --- | --- | --- |
| Sign-in, names, roles and rights, approvals, log | core | 1, 5 | there; simpler rights partly, rights that end *(planned, [ADR 0028](adr/0028-who-roles-connections.md))* |
| Notices and waking | core | 2, 3 | there |
| Reception, with the list of what waits | part | 2 | there |
| Concierge: watches, answers, proposes, arranges | part | 1, 2 | there; a person or any agent can fill the role |
| Conversations, tasks, wiki, files | parts | 3 | there |
| Vault | part | 4 | there; ordering it by role is under way |
| Machines, addresses, certificates | part | 5, 1 | there |
| Program on each machine | separate, same release | 5, 1 | there |
| Monitoring, with visitors and use of AI services | part | 5, 2 | there |
| Speech | part | 3 | there, optional |
| Tools of one's own that join | modules | 4, 5 | *(planned)* |
| Library, memory, search across modules | not decided | 6 | *(direction)* |

A new part names its goal here first.

| Date | Change | Reason |
| --- | --- | --- |
| | | |
