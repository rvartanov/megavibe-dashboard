# ADR 0029: One AI layer, with a choice of provider and a fallback

- Status: proposed, 29-12-2026. The maintainer asked for the providers, the sign-in with a plan, the use by the Concierge
  and the fallback; the details below are a proposal. Everything is off until the maintainer connects it
- Changes: [ADR 0023](0023-concierge-inside.md) decision 9 (the limit), decision 11 (one provider) and the alternative it left out
  (a sign-in with a plan)
- Belongs with: [ADR 0011](0011-one-product.md) decision 7 (settings), [ADR 0022](0022-voice.md) (voice keeps its own choice for now)
- Nederlands: [0029-ai-layer.nl.md](0029-ai-layer.nl.md)

## Why

The Concierge works with one provider and two models that are named in the code. When that provider is down, or its credit is used up,
nobody answers. Whoever has a plan elsewhere or a model of their own cannot use it. A next function with AI would need all of this again.

## Decision

### One layer

1. **One place asks a model.** The domain `ai` holds the providers, their lists of models, the limit and the fallback. A function
   (the Concierge first) reaches it through a port in core, as tasks do (`mvd/core/aiport.py`), and names no provider. The loop stays
   with the function: it runs the tools, with the rights and approvals of ADR 0023. The layer only turns a conversation into an answer.
2. **One form for a conversation.** Text, a call of a tool and its result have one form in MVD. Each provider has an adapter that
   translates. What only the model that wrote it can read back (signed thinking) is kept beside it, and goes to that same provider and
   model only.
3. **What a model lacks is left out** of the request (thinking, caching, a list of levels), not worked around.

### Providers

4. **The list,** in the same order everywhere:

   | Provider | How to connect | What it costs | Built in step |
   | --- | --- | --- | --- |
   | Anthropic | key | per use | 1 |
   | OpenAI | key | per use | 2 |
   | ChatGPT plan | sign in (decision 7) | the plan | 3 |
   | Google, xAI | key | per use | 6 |
   | OpenRouter | key | per use | 6 |
   | GatewaySynergy | address and key | what that gateway says, else unknown | 5 |
   | Another address with the OpenAI API (Ollama too) | address, key if it asks for one | what the maintainer fills in | 2 |
   | Claude Code on the machine | its own sign-in there | the plan | 5 |
   | Muse | sign in at a server that already talks with it | the account there | 5 |

5. **Models come from the provider,** when the page asks, and so do the levels of thinking where it tells them. Never a list in the code.
   A saved model that left the list stays chosen, with a word about it. Only when there is no list is there a field to type in, with why.
   OpenAI's list names models only, without what they can do: there "the provider's own level" is the first choice, and a level that the
   model refuses is left out with a word about it. Prices are in no list but OpenRouter's: MVD keeps the known prices with the date they were
   checked, and counts a model it does not know at the highest price it knows of that provider, shown as an estimate.
6. **The address of a named provider is in the code.** Only the maintainer sets an address of their own. It must be https, or this
   machine or the private network over http. A saved key goes only to the address it was saved for: changing the address removes the key
   (that is how the mail password works already). Redirects are not followed and no proxy or key is taken from the environment.
7. **A sign-in with a ChatGPT plan.** There are two ways, read on 29-12-2026:
   - *The code of Codex:* MVD shows a short code and the maintainer types it at OpenAI on any device. It works well for a server, but it is
     made for OpenAI's own program: MVD would use that program's name at OpenAI. No text was found that allows this, and it can stop.
   - *Sign in with ChatGPT:* OpenAI's own way for open-source tools, with a name for MVD itself. It ends on an address of the maintainer's own
     computer, so with MVD on a server the maintainer copies that address from the browser into MVD. It asks only for the use of models.

   **The maintainer chooses** before step 3; the advice is the second, with the page doing the copying as far as it can. Either way the
   token is in the vault, in MVD's own folder, and MVD renews it itself. A plan is for the maintainer's own use, never to serve others,
   and the page says so. Only a person with a fresh strong sign-in can start or end it.
8. **Claude Code and Muse are programs with tools and a memory of their own,** so they get less by default:
   - *Claude Code* runs without its own tools, settings, memory and files. Each request is one run that ends after one answer; the calls
     of tools come back to MVD, which runs them, so the rights and approvals stay as they are. The program stands on the machine where MVD
     runs, with a fixed version, under a system user of its own: started per request by systemd, in a sandbox, with no access to MVD's data
     and a network that reaches only the provider. It is signed in once with a token for that user. The plan is for the maintainer alone.
     Installing it is a step at the machine that the maintainer approves separately.
   - *Muse* is a choice for the Concierge and other functions, also as the fallback. It takes no functions of MVD: its tools belong to a paired
     device and not to a chat. So MVD writes the tools it offers in the question, and Muse answers in one fixed form which one it wants. MVD
     checks that form strictly, runs the tool itself with exactly the rights and approvals of the Concierge, and sends the result back. What
     does not fit exactly is not run. A small trial on 29-12-2026 with two made-up tools kept to the form 15 times out of 15. Many tools and long
     conversations were not tried. Once Muse reported work of its own that nobody had asked for, so the tools get names that are clearly of
     MVD (`mvd_...`).
     *Only for the maintainer's own questions.* A side chat remembers, so in one that everybody shares somebody could hear what only another may
     see, without any tool of MVD being used. The terms allow personal use only as well. For anybody else, and for work that the
     Concierge starts by itself, Muse is not available, neither as the first choice nor as the fallback, and the page says so.
     *The way there* is an MCP server of the maintainer's own that already talks with Muse, so MVD needs no pairing and no key of Muse. MVD signs
     in there with OAuth as a client of its own: a code with PKCE and a checked `state`, one exact address to come back to, and every address of
     the sign-in on the server that the maintainer filled in. Only a person with a fresh strong sign-in starts or ends it. The address is a
     setting (https), the tokens are in the vault and belong to that address. Each renewal gives a new pair and ends the old one: one
     process at a time renews and reads the pair again first, the new pair is in the vault before it is used, and MVD renews now and then
     without use too. When a pair is lost the card asks the maintainer to sign in again. MVD uses only four tools of that server: the list of
     chats, whether one exists, ask, and the history of the chosen chat. No model gets those.
     *The side chat* is chosen twice: at the sign-in the maintainer ticks on that server which chats MVD may use, and then picks one of those by
     its name in MVD. That server gives no main chat. The choice never changes by itself, not after a restart, an update or a fault. Without one
     Muse cannot be used, and MVD does not make one silently. MVD asks first whether the chat is still there: only a clear "no" means it is
     gone, and then nothing is sent and the maintainer chooses another; no clear answer is a fault like any other. What others write in that
     chat MVD cannot hold back, so the page advises a chat that only MVD uses.
     *An answer belongs to its question by a code.* Muse does not say to which message it answers, so every question has a new random code that must
     stand in the answer. Anything without the code of now, such as a late answer to the question before, is not shown and not run.
     One question at a time goes to a chat.
     *An answer can take longer than that server waits.* Then MVD looks in the history of that chat for the answer with its code, for a few
     minutes, and never sends the question again. The same when nobody knows whether the question arrived. After that the fallback goes on
     as decision 15 says: what was done is in the conversation, and Muse does nothing in MVD by itself.
     *Text from outside*, such as a report or a mail that the Concierge found, goes to Muse as to every provider (the maintainer's choice). It
     stands in the question as data, written as JSON so that it cannot end its own part. Other providers get instructions and results
     apart; Muse gets one text, and it has tools of its own that MVD can only ask it to leave alone. That is an exception to ADR 0023, which rests
     no safety on instructions to a model. It holds for what Muse may do on its own side; what happens in MVD is still guarded by MVD.
     *What it costs* is unknown, and it picks the model itself. It counts as a plan for decision 14 and not in dollars; the number of answers per
     hour limits it.
     *What the page says at the choice:* questions and what the Concierge found go to Meta and stay in the side chat; Muse can remember in one
     conversation what was said in another; it can do things in its own surroundings, which MVD cannot prevent; and "stop waiting"
     does not stop the work there.

### Choosing

9. **Per function: provider, model and level,** and the same three once more for the fallback. They are ordinary settings of MVD, with who
   changed them and when. The keys and the limit stand together on the card "AI".
10. **What goes there is said at the choice,** for the fallback as well: what the function sends (ADR 0023 decision 7), to whom, and what
    is known about how long it is kept there. Choosing a fallback is agreeing that the same data goes to it.
11. **The rights are the same with every provider.** The tools, the approvals and what never reaches a model (ADR 0023 decisions 3 to 6) do
    not depend on it. Text of a model is data and grants nothing.

### Fallback

12. **It is off until chosen,** and takes over when the first choice cannot be reached, is overloaded, refuses the key or the sign-in, or has
    no credit or room in its plan left. Busy for a moment is asked once more first, if that costs nothing.
13. **It does not take over** for a request that is wrong or too long, a model that declines, the emergency stop, or the limit of the month.
14. **Never unseen from a plan to paid use.** When the first choice is a plan and the fallback is paid per use, the choice can only be saved
    with a separate yes to that. Without it there is no fallback. The yes is a setting of its own (`concierge.ai.fallback_paid`): it holds until it is taken back,
    also for another paid fallback.
    A plan at a gateway that sends a bill all the same counts as paid from then on: for an hour, or until it sends a bill of nothing. Then it
    needs room in the limit too. A bill that cannot be read counts as the dearest the request could cost.
15. **Nothing is done twice.** Tools run only after a complete answer, and what they did is in the conversation the fallback gets. A tool
    whose end nobody knows is told as such, as today. So the fallback goes on; it does not start again.
16. **One piece of work stays with the model it moved to.** The next one begins with the first choice.
17. **Under the answer stands** which provider and model gave it, and when it moved, why, in fixed words of MVD. So also in the audit log.

### Limit and secrets

18. **One limit per month for everything together,** in dollars, fallback included: the limit of ADR 0023. The Concierge is the only function
    today, so its ledger is the ledger; a second function moves it to the layer. The
    most a request can cost is set aside first. Of two providers in one answer both count. A plan costs no dollars and is shown as such;
    its requests count. An address without a price counts as unknown, is shown as unknown and never as zero, and needs a limit on the
    number of answers instead. xAI has no limit on thinking to count with: there a wide guess is set aside, so one very long answer can pass the limit.
    What it cost counts in full afterwards.
19. **Keys and sign-ins are in the vault,** never in a log, an error or an answer. An error is a fixed word of MVD, never text of a provider.
20. **No new right.** Choosing is `core.settings.manage`, and so is looking at a provider's list of models. It exists.

## What stays as it is

An MVD that already answers with Anthropic goes on with the same key, model, limit and history, without anything to do. The settings keep
their names. Voice (ADR 0022) keeps its own choice and keys; it moves to the layer later or not at all.

## Steps

Each is a change of its own, with made-up providers in the tests; no test reaches a real one.

1. The port and the one form, with Anthropic behind it. Nothing changes for whoever uses it.
2. OpenAI with a key and an address of one's own, the real list of models and levels on the page.
3. The sign-in with a ChatGPT plan, after the choice of decision 7.
4. The fallback, and what stands under the answer.
5. GatewaySynergy, Claude Code, Muse.
6. Google, xAI and OpenRouter.

The same cases run against every adapter: an answer, a tool, use, unknown use, each kind of failure, an answer that breaks off, and a stop
halfway. The fallback has tests that it takes over when it should, that it does not when it should not, and that nothing is done twice.

## Sources

Read on 29-12-2026: [plan use in open-source tools](https://developers.openai.com/siwc/token-sharing-open-source) and
[Codex sign-in](https://developers.openai.com/codex/auth) of OpenAI; [Claude Code without a screen](https://code.claude.com/docs/en/headless) and
[its terms](https://code.claude.com/docs/en/legal-and-compliance); the [Muse Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk) and
[its terms](https://gadgets.muse.ai/sdk-terms).

## Alternatives

- **Everything through a gateway.** Less code here, but MVD then needs another product to answer at all. It stays one of the choices.
- **A library that speaks to all providers.** Many dependencies near keys and the tools, and it hides what a request costs.
- **A fallback per provider instead of per function.** Shorter, but where data goes would then no longer be a choice for that function.

## Consequences

- More places that can hold what the estate is about: only those the maintainer chose, and named at the choice.
- Prices have to be checked now and then; a model without a known price counts high, so the limit holds.
- Way back: choose Off, or the old provider. Nothing in the database has to change.
