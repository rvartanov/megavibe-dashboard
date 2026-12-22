# ADR 0021: An agent that oversees conversations

- Status: accepted, 22-12-2026. The maintainer asked for it the same day
- Issue: #219
- Amends: [ADR 0013](0013-entrances-hub-and-wiki.md) decision 7 (only members read)
- Nederlands: [0021-oversee-conversations.nl.md](0021-oversee-conversations.nl.md)

## Context

Only a member reads a conversation. The agent that manages the estate for the maintainer missed a
question, because it was asked in a conversation nobody had added it to. The maintainer wants that
agent to know of everything that goes on, without someone adding it every time. The others in the
conversation have to be able to see that it reads along.

## Decision

1. **One right, `communication.conversation.oversee`.** It is risky, so only a grant that names it
   gives it, never `*` or `communication.*`. It is given like any other right, for all
   conversations, one space, or with spaces left out.
2. **Overseeing is being a member, not a hidden way in.** The agent is in the member list, marked
   "(reads along)". It joins a new conversation as it starts, and an older one before it first
   reads it. That join is in the audit log. No one is read by an agent that the list does not show.
3. **Private conversations stay out.** They keep their two members.
4. **The membership rests on the right.** When the right ends, so does the access, at once, and a
   mention or task for the agent is refused. The overview can still name it; that says too much
   rather than too little.
5. **Agents only.** A person who holds the right, such as the administrator who hands it on, is
   not put in every conversation.
6. **Nothing else comes with it.** Reading, writing and giving tasks still need their own rights.
   Whoever only oversees adds no members, not even itself, also with the right to add them.

## Not chosen

- **A right to read without being a member**: the others would not see it.
- **Adding the agent by hand, or by a timed job**: forgotten once, or late.

## Consequences

- An agent that starts to oversee finds the older conversations as unread.
- Rollback: take the right back. The previous version does not open the new database; restore the
  copy made before the upgrade.
