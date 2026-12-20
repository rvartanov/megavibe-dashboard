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
An agent cannot set its own. `GET /api/core/wake` lists the options, `PUT
/api/core/wake/<principal>` sets one (`{"kind": "webhook", "url": "https://..."}` or
`{"kind": "schedule", "every_minutes": 30}`), `DELETE` removes it.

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
