# Waking agents

MVD does not keep a model running. When something waits for an agent (a new case or message
for the Concierge, for example), MVD tells it through the **wake option** a person set for
that agent (ADR 0004 decision 7, ADR 0009 decision 5).

| Option | What MVD does |
|---|---|
| Webhook | Posts a small signed JSON body to an HTTPS address: only that something waits, never what. |
| Claude: a scheduled task | Calls the address of a Claude Code scheduled task with the task's own key; only kinds and numbers go along. |
| Scheduled round | Nothing; the agent looks by itself every 5 to 1440 minutes. MVD shows the round. |
| None | Nothing; the agent looks when it is opened. |

Setting an option needs `core.wake.manage` (risky, decided by a person, asked for by name).
An agent cannot set its own, and a person does it in a fresh browser session after a strong
sign-in (see [sign-in](sign-in.md)), not with a bearer token. `GET /api/core/wake` lists the options, `PUT
/api/core/wake/<principal>` sets one (`{"kind": "webhook", "url": "https://..."}` or
`{"kind": "schedule", "every_minutes": 30}`), `DELETE` removes it. `POST
/api/core/wake/<principal>/test` calls the webhook now (once per ten seconds) and answers whether
it arrived; that wake carries `"test": true` and changes nothing about what waits.

## The webhook

```http
POST /your/address
content-type: application/json
webhook-id: msg_...
webhook-timestamp: 1700000000
webhook-signature: v1,<base64 HMAC-SHA256>

{"type":"mvd.wake","entity":"<principal id>","reminder":false,"time":"..."}
```

The signature follows the Standard Webhooks scheme: HMAC-SHA256 over
`<webhook-id>.<webhook-timestamp>.<body>` with the secret (`whsec_` + base64). The secret is
in the answer to `PUT` only; MVD does not store it (it is derived from MVD's private
wrapping key), and setting the option again gives a new one. Check the signature and the
timestamp, then call MVD (MCP or API) to see what waits.

The address may be an internal one on purpose: setting it needs a risky right and a strong
sign-in, and a redirect is not followed.

- One wake per change and at most one a minute per agent.
- When the agent has not called MVD an hour after a wake, it is reminded once.
- A proposal filed for the concierge (ADR 0003 decision 15) wakes whoever fills `concierge`:
  the agent it is assigned to and the members of an assigned group or umbrella group.
- A failed delivery (anything but 2xx, or no status within 5 seconds in all) is tried again,
  as the same wake or reminder, after a growing pause, at most an hour; the option shows the
  failures and the last error.
- A paused agent is not called, except by "Send a test". What waits for it goes as one wake when it is on again, if any of
  it still waits then; a retry or reminder that was due goes then too.
- MVD reads only the status of the answer, not its text.
- A delivery is claimed before it is sent. If the process stops in between, the claim lapses
  after two minutes and the delivery is sent then.

The server sends due wakes every 20 seconds. `mvd wake send --data DIR` does the same once,
for a timer when the server does not run.

## A Claude Code session

A cloud session of Claude Code cannot take a webhook, but a
[scheduled task](https://code.claude.com/docs/en/routines) with an API trigger can be called. Such
a call always starts a **new** session that knows only the text of the task, also when the task is
tied to an existing session (tried 22-12-2026). So let the task say everything, in one of two ways:

- **The new session does the work**: say where MVD is, how it signs in, what to look at, and to
  end quietly when nothing waits.
  MVD sends what waits along as `text`, in fixed words: `MVD: answer 1, case 2`. The kinds are
  `answer`, `case`, `message` and `other`; never a text or an id.
- **It passes the wake on**: the task of a Claude project can post one fixed line in that project
  ("something waits in MVD", with the kinds and numbers of the `text`) and stop. That wakes the project's coordinator, the conversation that
  knows everything, within seconds. The line is visible to whoever reads the project. Such a
  session has fewer tools than a thread of the project: say exactly which one to use, and that it
  does nothing else. Starting a second task that is tied to the conversation is not reliable:
  the safety check of an unattended session can refuse it.

Give every agent (every project) a task and a key of its own.

1. At Claude, make a scheduled task without a schedule. For a project, ask Claude in that
   project to make it.
2. Open the task on the web, add the trigger **API** and make a token. It is shown once.
3. In MVD: Who › the agent › Change waking › "Claude: a scheduled task", with the address
   (`https://api.anthropic.com/v1/claude_code/routines/<task>/fire`) and the token as key. Then
   "Send a test".

Over the API: `PUT /api/core/wake/<principal>` with `{"kind": "claude", "url": "...", "key":
"sk-ant-..."}`. On the server: `mvd operator wake --data DIR --admin NAME --agent NAME --url URL
--key-file PATH`, run with the vault's settings; delete the file afterwards.

- The key is kept in the vault folder `mvd/` (item `wake-<principal id>`). It is never shown
  again and is in no log. It leaves the vault when the option is changed or removed. Without a
  vault the option cannot be set, changed or removed.
- MVD accepts only Anthropic's address, so the key goes nowhere else. With the key one can only
  start that one task.
- At most one call per five minutes per agent, retries, reminders and tests included; what
  comes in meanwhile is in the next one. When a person's answer to a request waits, that is two
  minutes ([ADR 0025](adr/0025-waiting-list.md)). A task takes 30 calls an hour, an account 100. A test
  really starts the task.
- The reminder after an hour, the retries and the shown failures are as for a webhook (15
  seconds instead of 5). A call that timed out may have arrived and is tried again, so the task
  must not mind being woken twice.
- Going back to a release without this option: set waking to "None" first. An older release
  takes the task for a plain webhook, which Claude refuses, and leaves the key in the vault.
- A wake uses the plan of the Claude account. Keep a slow round as a safety net.

## What wakes whom

- A new case, or a new signal on an open case, wakes whoever fills `concierge`, five minutes later
  (severity 1 at once). The same state told again by a timer wakes nobody.
- Right before a call, a reminder too, MVD looks whether the reason still stands: the case is open
  and nobody (the built-in Concierge included) wrote a note on it since the signal, the message is unread, the answer was not fetched.
  When nothing is left, nobody is called. Other reasons (a task, a proposal, a drop box) always call.
- A message in a thread with the Concierge wakes whoever fills `concierge`; the Concierge's
  reply wakes the thread's own agent, when it has a webhook.
- A filed proposal wakes whoever fills `concierge`. People who can approve it hear of it by mail or push
  (their choice for approvals) when it is risky, when the Concierge passes it on, or when no AI in that role can come in.
- A person's answer to a request wakes the asker and the one who does the work;
  one call of `request_answers` then gives the new answers.
- Something left in a drop box wakes the agents among its receivers that may read it.

The page of an agent (Agents) shows how it is woken and whether that fails; whoever holds
`core.wake.manage` changes it there and sees a webhook's secret once and can send a test.

## A service that cannot take a webhook

For an AI service that only listens in a chat, run a small bridge next to it: it takes the
webhook, checks the signature and puts a fixed line ("something waits in MVD", with the kinds and numbers of the `text`) in that chat. The
chat and the service's own secret stay with the bridge; MVD knows only its address.
