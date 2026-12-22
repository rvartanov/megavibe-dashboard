// What the Conversations page shows first and what it folds (ADR 0013 decision 8). Only
// logic, no page and no imports, so tests run it in Node (tests/test_conversations_view.py).
// Plain ES module, no build step.

// The list in three groups: something for me (an unread mention or private message, or an
// open task, also when its message was read), then unread, then the rest. Within a group the
// server's order stays: newest activity first. ``items`` is the attention list; ``waiting``
// is how much waits in the conversation.
export function groupConversations(conversations, items) {
  const waits = new Map();
  for (const item of items) {
    waits.set(item.conversation, (waits.get(item.conversation) || 0) + (item.count || 1));
  }
  const groups = { for_you: [], unread: [], rest: [] };
  for (const c of conversations) {
    const waiting = waits.get(c.id) || c.direct;
    groups[waiting ? "for_you" : c.unread ? "unread" : "rest"].push({ ...c, waiting });
  }
  return Object.entries(groups)
    .filter(([, found]) => found.length)
    .map(([key, found]) => ({ key, conversations: found }));
}

// Messages in parts: one message on its own, or a run of two or more messages between agents
// to fold. Never folded: a question or a task, a message with a request on it (its id is in
// ``requests``), a message by or for a person (a mention, a
// reply, or the first one after a person wrote), and anything in a conversation with only
// one other member. An author who is not a known agent counts as a person.
export function foldRuns(messages, conversation, me, requests = []) {
  const agents = new Set(conversation.members.filter((m) => m.kind === "agent").map((m) => m.id));
  const authors = new Map(messages.map((m) => [m.id, m.author]));
  const others = conversation.members.filter((m) => m.id !== me).length;
  const between = (m, previous) =>
    !conversation.private && others > 1 && m.kind === "normal" && !requests.includes(m.id) && agents.has(m.author)
    && m.mentions.every((id) => agents.has(id) && id !== me)
    && !(authors.has(m.reply_to) && !agents.has(authors.get(m.reply_to)))
    && !(previous && !agents.has(previous.author));
  const parts = [];
  messages.forEach((m, i) => {
    const folded = between(m, messages[i - 1]);
    const last = parts[parts.length - 1];
    if (folded && last?.folded) last.messages.push(m);
    else parts.push({ folded, messages: [m] });
  });
  return parts.map((p) => ({ folded: p.folded && p.messages.length > 1, messages: p.messages }));
}

// The first message that waits on me: an open task for me, or the oldest of my ``unread``
// unread mentions (or private messages); "" when nothing waits.
export function firstWaiting(messages, conversation, me, unread) {
  const direct = messages.filter(
    (m) => m.author !== me && m.assignee !== me && (conversation.private || m.mentions.includes(me)),
  );
  const waiting = new Set(unread > 0 ? direct.slice(-unread) : []);
  return messages.find((m) => waiting.has(m) || (m.assignee === me && m.status === "open"))?.id || "";
}
