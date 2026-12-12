# 04 Concierge

[Back to the design index](README.md)

The Concierge is LED's own AI: it watches the estate, explains what it sees, and helps steer. It has a chat window on every page. LED works fully without it.

## What it is, technically

- A separate process, `led-concierge`, with no rights of its own. It holds one LED agent token, issued and limited by the owner like any other agent's.
- It reads and acts **only through LED's own API tool surface**, the same one other agents use ([05](05-api-mcp.md)). There is no back door. What the Concierge can do is exactly what its token's scopes and the policy allow, and it is audited the same way.
- It never receives a secret value, has no reveal tool, cannot approve anything, cannot change people, tokens or its own limits, and cannot publish a public route.
- It holds no provider credential and has no network access. It hands each model request to `led-egress`, which adds the credential the vault releases for that provider's registered destination and makes the call ([03](03-modules.md#using-a-secret-without-seeing-it)). A misled or broken model loop therefore has nothing to leak and nowhere to send it.
- Its token carries an explicit list of scopes: the read scopes, `reception:ask`, `hub:task:create`, and one `actions:run:<action>` per action the owner has put on its list. There is no wildcard.

## What it does

| Job | Example | Needs |
|---|---|---|
| **Explain** | "Why is the backup tile orange?" "What changed since yesterday?" "What does this incident affect?" | Read scopes |
| **Watch** | Notices that three incidents share one cause; that a certificate, a token and a subscription all end next week; that an agent has held a task for two days | Read scopes, the event stream |
| **Brief** | The morning briefing in Reception, in plain sentences with links to the facts | Read scopes |
| **Triage** | Puts a clear question in "Needs you" instead of ten raw alerts; drafts a task for the right agent | `reception:ask`, `hub:task:create` |
| **Propose** | "Restart this service?" with the preview, as a card the owner approves or declines | Mode "Propose" |
| **Act** | Performs an allow-listed, reversible action and reports it | Mode "Autonomous for listed actions" |

## Modes

One setting, four modes. Raising the mode, or adding an action to the autonomous list, needs a passkey confirmation. Lowering is immediate.

| Mode | The Concierge may | What reaches the outside world |
|---|---|---|
| **Off** | Nothing | Nothing |
| **Explain** | Read and answer | Nothing |
| **Propose** (default) | Also write drafts: a needs-you item, a task that is not yet sent, an action card | Nothing until a person sends the draft or approves the card. An approved card then runs through the normal action path, as that person's approved act |
| **Autonomous for listed actions** | Also run actions of class **low** that are on its list, each with limits the owner set (which objects, how often per day), and report each one in Activity at once | Only those listed actions. Everything else is still a proposal |

Never, in any mode: secrets, people, tokens, policy, public exposure, deleting data, spending beyond its budget, medium or high actions without a person, messaging anyone outside LED.

**Pause** is one switch in the header of the chat and in Settings. It takes effect at once: the model loop stops, queued proposals are frozen and marked "paused", background triggers are dropped, and nothing new starts. An action that is already running in a worker finishes (actions are short and journaled) and is reported. Resuming does not replay dropped triggers.

## Providers and models

The owner connects one or more providers under Agents → Models and providers.

- **Kinds**: hosted providers through their official API; any OpenAI-compatible endpoint; local runtimes for open-weight models. No provider is required and none is preferred by the code.
- **Connection**: an API key (stored in the vault), or OAuth where the provider officially offers sign-in for third-party applications (tokens stored in the vault, refreshed by `led-egress` through the broker). Each connection is a vault consumer bound to the provider's exact destination. LED does not reuse a consumer chat login or automate a provider's website.
- **Roles**: the owner assigns models to roles: *conversation*, *background watch* (cheap, frequent), *fallback*. A role can point to a local model.
- **Capabilities are tested, not assumed**: when a model is connected, LED runs a short check (tool calls, structured answers, context size) and records the result. A model that cannot call tools reliably can explain but cannot propose actions.
- **Data policy per provider**: which kinds of estate data may be sent. Default for hosted providers: resource names, statuses, metrics and redacted log lines; never secrets (it has none), never vault metadata, never message bodies of threads it is not part of. Resources can be marked "local model only".
- **Budgets**: tokens and cost per day and per month, per role. At the limit the Concierge stops background work, says so in Reception, and keeps answering direct questions only if the owner allows. Usage is shown with the provider's own numbers where reported; otherwise as "not reported".
- **No silent switching**: if the chosen model is down, the Concierge says so. It moves to the fallback only if the owner configured one, and shows which model answered.

## The chat window

- A panel that opens from the header on every page, and a full page for longer conversations. On a phone it is a full-screen sheet with its own address: the back button closes it and returns to where you were, an unsent draft is kept, and the conversation is there when you come back.
- The outcome of every card stays in the conversation: approved, declined, expired, done, failed, with the time and a link to the action record.
- **It knows where you are**: opened on a resource, incident or task, that item is attached as context and shown as a chip the owner can remove.
- **Answers point to facts**: each claim about the estate links to the resource, observation or audit record it came from, with its time. If a fact is stale or unknown, the answer says so.
- **Action cards**: a proposal appears as a card with the plain-words preview, the risk class, the undo, and Approve and Decline. Approving goes through the normal approval path. The chat text itself can never trigger an action.
- **Streaming** answers, a stop button, and a plain "I could not reach the model" state.
- **Its notes are visible**: what the Concierge remembers about the estate (preferences, known quirks, standing instructions) is a list the owner can read, edit and delete. There is no hidden memory.
- Conversations are stored in LED with a retention the owner sets; they can be deleted one by one.
- Wording follows the house rule: advice first, in plain language, with as few caveats as honesty allows (a safety warning is never dropped to keep it short); the evidence sits in a closed section underneath. The interface calls it "Concierge" and does not show model names in running text; the model that answered is in the message details.

## Triggers for background work

The Concierge does not poll the whole estate with a model. LED's own checks do the watching. The Concierge wakes on events: an incident opened or grouped, an approval waiting longer than a set time, a task stuck, a daily briefing time, a direct question. Events are deduplicated and rate-limited; routine status changes and its own messages never wake it. Quiet hours apply.

## Safety

| Risk | Control |
|---|---|
| Prompt injection through logs, page content, thread messages or tool results | All such text is passed to the model as marked, untrusted data. Rights come only from the token and policy. A tool result cannot add a tool, a scope or an approval |
| A misled Concierge tries something harmful | It can only request typed actions on registered objects. Medium and high always need a person. Secrets, access and exposure are outside its reach by construction |
| Data leaves the estate | Per-provider data policy, redaction before the model call, "local only" marks, and a log of what categories were sent to whom |
| Runaway cost or loops | Budgets, event deduplication, a cap on tool calls per turn and per hour, no self-wake |
| Wrong answers believed | Every factual claim links to its source and time; unknown and stale are said out loud; the Concierge never reports an action as done until LED's action record says so |
| The owner cannot tell what it did | Every proposal and act is in Activity and in the audit chain, marked as the Concierge's |

## How it is tested

- A **reference model** that answers deterministically drives the full loop in CI against the synthetic estate: questions, proposals, refusals, budget stops.
- A suite of **injection cases**: observations, log lines and messages that try to make it reveal, approve, widen its scope or act; all must fail closed.
- A **local open-weight model** runs the same suite before each release, so LED never depends on one vendor's behaviour.
- Replay: a recorded day of synthetic events must produce the same triage twice.
