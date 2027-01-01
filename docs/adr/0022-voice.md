# ADR 0022: Voice in MVD: what comes over from RelaySynergy

- Status: accepted by the maintainer, 22-12-2026. Steps 1 to 3, 5 and 6 are built ([ai](../domains/ai.md)).
  Step 4, local speech models (`mvd-speech`, decision 4), is not built: speech to text stays with
  the outside provider (maintainer, 01-01-2027)
- Issue: #53
- Builds on: [ADR 0002](0002-connections.md), [ADR 0004](0004-concierge.md),
  [ADR 0008](0008-focus.md), [ADR 0011](0011-one-product.md)
- Amends: [ADR 0001](0001-mvd-monorepo.md) decisions 1 and 10 (`mvd-agent` is the only part
  installed separately); ADR 0002, which expected the whole voice relay to move into MVD
- Nederlands: [0022-voice.nl.md](0022-voice.nl.md)

## Context

RelaySynergy is a voice studio for one person: speak, let an AI agent answer, hear the answer. It
has its own sign-in, key store, preferences, audit log, list of agents and MCP server. MVD has
all of those already. What MVD does not have is speech: turning a spoken turn into text and
reading an answer aloud. ADR 0008 keeps voice out of the core and allows it later, with low
priority, as the voice of MVD and the Concierge.

The Concierge is not a model that MVD runs. A message waits in a thread until the agent that
fills the role reads it, which can take minutes (ADR 0004). A phone-like call does not fit that.

**What this changes for the maintainer:** issue #53 asks for RelaySynergy's voice screen as an MVD
page. This design brings the speech over, but not the screen and not talking straight to a chosen
AI model. The maintainer chose this on 22-12-2026.

## Decision

1. **Voice is another way to type and read.** A microphone button stands next to the text field,
   first in the Concierge panel and page, later in Conversations. Speech becomes text in that
   field; an answer can be read aloud. There are no voice threads, no list of agents for voice and
   no way to call a model's API from it. Who answers is decided by roles, as today.
2. **The `ai` domain does speech only.** It turns sound into text and text into sound, and knows
   nothing of threads. The page puts the text in the existing field and sends it over the existing
   route, so rights, limits and the audit log of a message do not change, and no domain imports
   another.
3. **The person sees the text before sending it.** A silence ends the recording but never sends.
   So a spoken message is the same as a typed one, and can be an instruction (ADR 0004 decision
   6): the person read the words and tapped Send. An approval is given on the screen, never by
   voice.
4. **The speech models run in a separate process, `mvd-speech`.** It ships from this repository
   and is optional. It runs faster-whisper (speech to text) and Piper (text to speech) under its
   own system user, without access to MVD's database, vault or the internet. Only MVD can reach
   it, over a Unix socket on the same machine that is open to MVD's group alone. It keeps no sound
   and no text. This keeps large packages and memory use out of MVD, and a crash in a model does
   not stop MVD. Piper has a GPL licence and is started as a separate program. The operator
   downloads models with a command that checks a checksum; the running service never does.
5. **Outside providers are off by default.** OpenAI (both directions) and ElevenLabs (reading
   aloud) can be turned on in Settings. Their keys are write-only settings in the vault (ADR 0011
   decision 8), separate from the keys that read usage. MVD makes the request itself, to a fixed
   address, so neither the browser nor `mvd-speech` sees a key. A provider is never a silent
   fallback.
6. **Sending sound or text outside is each person's own choice.** An answer of the Concierge can
   hold private matters, and otherwise its text does not leave MVD for a speech provider. Before
   the first use of a provider on a device, the page names it and says what goes there; without a
   yes nothing goes. The request names the source the person chose, and MVD uses no other. Reading
   aloud starts with a voice on the device; of those, only voices that the browser reports as
   local are offered. In Conversations the text is written by others, so reading aloud through a
   provider is off there until a setting for the installation allows it. The browser's own speech
   recognition is not used, because it can send sound to the browser's maker without MVD knowing.
7. **One right, `ai.voice.use`, for people only.** Risk `write`, not proposable, and used only
   from a person's own browser session: no token, no MCP tool; the route enforces this, also when
   a wide grant covers the right. MVD checks the right, counts the turn and logs its start first,
   makes the call outside the database transaction, and logs the outcome as a second entry. So a
   slow provider never blocks other work. The audit log has the person, the provider, the length
   and the outcome, never sound or text.
8. **Limits.** A turn is at most 45 seconds and one at a time per person. Settings hold a limit
   per person per hour and one for the installation per day, and a longest text to read aloud,
   because providers charge for use. Sound has one fixed format and a largest size in bytes,
   checked by the server, and is held in memory for the request only.
9. **Capture and playback stay within the current page rules.** Sound is recorded and played with
   Web Audio and a script from MVD itself, so the content security policy does not change. A turn
   is one ordinary request, not an open connection. Recording and reading aloud start with a tap,
   because an answer that comes minutes later may not play by itself. Playback has a stop button.
   Recording shows that it is on and stops when the page is hidden. Everything heard is also on
   the screen as text, and typing always works.
10. **Private entrances only.** On a private entrance `Permissions-Policy` becomes
    `microphone=(self)` while voice is on; this covers the whole portal, which is one document.
    Otherwise it stays `microphone=()`. A public entrance refuses the voice addresses, as it does
    files, until its use there is decided; a voice on the device can still read aloud there.
11. **Choices stay in the browser.** Input, voice, language and reading aloud differ per device,
    so they are kept there, like the state of the panel.

## Migration gate (ADR 0001)

The maintainer has no running installation of RelaySynergy, so there is no cutover.

| Point of the gate | What happens |
| --- | --- |
| Credentials, passwords, sessions | None come over. MVD sign-in and roles apply |
| Passkeys | Not moved: they belong to RelaySynergy's own address |
| Speech keys (OpenAI, ElevenLabs) | Entered again in Settings, as two write-only settings. No import of the old key store |
| Keys for models (Claude, GPT, Hermes) | Not moved: MVD calls no model that answers |
| Muse (MCP secret, pairing) and other outgoing MCP tools | Not moved. Muse takes part as an agent with its own role |
| Outgoing OAuth clients and their callback | Not moved; the registrations are withdrawn |
| Sign-in key, second-factor seed | Not moved; deleted with the state folder |
| Preferences | Chosen again; there are only a few |
| Incoming MCP | The old address and token are not served by MVD. Agents use MVD's MCP |
| Addresses and deliveries | None to keep |
| Data and rollback | No data moves. Rollback is turning voice off |

Keys that only RelaySynergy used are withdrawn at the provider. After that an old copy of its
state folder is deleted, on the maintainer's word. The RelaySynergy repository stays a separate
product with fixes only, for whoever runs it, because its live calls and its choice of agents do
not come over.

## Build order

Each step is its own small pull request that can be merged safely without the next.

1. In core: a public entrance refuses the voice addresses.
2. In `ai`: the settings, the right with its limits, speech to text with OpenAI, and the
   microphone header that follows the setting. Independent review: this uses a key, and sound
   leaves the server.
3. In the page: the microphone button at the Concierge and reading aloud with a voice on the
   device.
4. Not built, see the status above: `mvd-speech` with faster-whisper, its systemd unit and a line in the setup checklist; then
   Piper. First measure which model size the server can carry; on a small server the outcome can
   be that local speech runs elsewhere, which needs its own decision.
5. Reading aloud with ElevenLabs. Independent review: private text leaves the server. Not with
   OpenAI, as decision 5 still names: its speech address and models end on 06-01-2027, and what
   replaces them is a live connection, which this ADR does not use.
6. The button in Conversations.

Step 4 can come before the provider in step 2 if no sound may go outside.

## Not chosen

- **Moving RelaySynergy in as it is**: a second sign-in, key store, audit log and MCP server.
- **Its direct line to AI models**: MVD neither runs nor calls a model that answers (ADR 0004). An
  agent takes part by filling a role or joining a conversation.
- **Live calls (OpenAI Realtime, Muse Live)**: the Concierge does not answer within seconds, and a
  relay model in between may change words. Look again when an agent that fills a role can answer
  that fast.
- **Hands-free use, where a silence sends the turn**: nobody has read the words, and a radio may
  have spoken them. It also fits live calls better than a thread.
- **Own or compatible speech addresses**: a fixed address per provider keeps a key from being sent
  to the wrong place. `mvd-speech` is the local choice.
- **Speech models inside the MVD process**: heavy, and a fault there would stop everything.
- **A page of its own for voice**: it would show the same threads a second time.

## Consequences

- Without a source for speech to text (`mvd-speech` or OpenAI) there is no microphone button.
  Reading aloud with a local voice still works.
- `mvd-speech` is a second part that is installed separately, with its own updates to follow.
- The shared list of AI providers (relaysynergy#49) is not needed for this: MVD needs two keys,
  for speech only.
