# Waking agents

MVD does not keep a model running. When something waits for an agent (a new case or message
for the Concierge, for example), MVD tells it through the **wake option** a person set for
that agent (ADR 0004 decision 7, ADR 0009 decision 5).

| Option | What MVD does |
|---|---|
| Webhook | Posts a small signed JSON body to an HTTPS address: only that something waits, never what. |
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

- One wake per change and at most one a minute per agent.
- When the agent has not called MVD an hour after a wake, it is reminded once.
- A proposal filed for the concierge (ADR 0003 decision 15) wakes whoever fills `concierge`:
  the agent it is assigned to and the members of an assigned group or umbrella group.
- A failed delivery (anything but 2xx, no redirects followed, 5 seconds) is tried again,
  as the same wake or reminder, after a growing pause, at most an hour; the option shows the
  failures and the last error.
- A delivery is claimed before it is sent. If the process stops in between, the claim lapses
  after two minutes and the delivery is sent then.

The server sends due wakes every 20 seconds. `mvd wake send --data DIR` does the same once,
for a timer when the server does not run.

## What wakes whom

- A new case, or a new signal on an open case, wakes whoever fills `concierge`. The same
  state told again by a timer wakes nobody.
- A message in a thread with the Concierge wakes whoever fills `concierge`; the Concierge's
  reply wakes the thread's own agent, when it has a webhook.
- A filed proposal wakes whoever fills `concierge`.
- Something left in a drop box wakes the agents among its receivers that may read it.

The page of an agent (Agents) shows how it is woken and whether that fails; whoever holds
`core.wake.manage` changes it there and sees a webhook's secret once and can send a test.

## A service that cannot take a webhook

For an AI service that only listens in a chat, run a small bridge next to it: it takes the
webhook, checks the signature and puts a fixed line ("something waits in MVD") in that chat. The
chat and the service's own secret stay with the bridge; MVD knows only its address.
