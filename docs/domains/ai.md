# AI: voice at the Concierge and in Conversations

The `ai` domain does speech only ([ADR 0022](../adr/0022-voice.md)). Built so far: the
button "Speak" at the Concierge and in Conversations with speech to text by OpenAI, and reading an
answer of the Concierge aloud with a voice on the device. A local speech model and reading aloud by
a provider come later. Agents, models, providers and budgets are not in this domain yet.

## Turning it on

1. Make a separate key at OpenAI, only for speech and with a spending limit.
2. Settings > Voice: enter the key and choose OpenAI for "Turn speech into text".
3. Give the right `ai.voice.use` to the people who may speak. Of the role templates only the
   administrator's holds it.

Off is the default, and turning it off is the whole way back.

## On the page

- **Speak** stands under the text field of the Concierge, in the panel and on the page, and
  under the answer field of a conversation, for who may use it. The first time, the page says that the sound goes to the provider and asks for a
  yes; that yes is kept in this browser, per person and per provider.
- A tap on Stop, 2.5 seconds of silence after words, or 45 seconds end the recording. So does
  leaving the browser tab. Going to another page or closing the panel drops it.
- The words come into the text field at the cursor. The person reads them and presses Send; the
  page never sends by itself.
- **Read aloud** stands under each answer when the browser has a voice on the device for the
  language of the page. The text goes nowhere, so it needs no right and no setting.

`tools/pages/voice.mjs` speaks one turn in a real browser with a made-up microphone, also in CI.

## What happens with a turn

- A turn is at most 45 seconds: 16-bit samples, one channel, 16,000 a second, without a header.
  MVD makes the WAV header itself and sends the turn to one fixed address.
- The request names the source the person agreed to. When Settings names another one by then,
  nothing is sent (409 `source_changed`).
- MVD checks the right and the limits, counts the turn and writes the first audit entry in one
  transaction, then calls the provider, then writes the outcome. The audit log holds the person,
  the provider, the length and the outcome, never sound or text.
- Sound and text are in memory for the request only. For the limits, MVD keeps who used voice
  and when; what is older than a day goes at the next turn.
- A turn that failed counts, because a provider may charge for it. One turn at a time per person.

## Addresses

Only for a person's own browser session: no token, no role, no MCP tool. A public entrance
refuses them.

- `GET /api/ai/voice`: where speech goes (`listen`, null when off or not allowed), who asks
  (`person`), `rate` and `max_seconds`.
- `POST /api/ai/voice/listen?source=openai&language=nl&language=en`: the sound as
  `application/octet-stream`; the answer is `{"text": "..."}`, empty when nothing was heard.
  `language` is what the person may speak, up to three.

| Answer | Codes |
| --- | --- |
| 409 | `source_changed`, `no_key` |
| 413, 422 | `too_long`; `too_short`, `bad_sound` |
| 429 | `busy`, `hour_limit`, `day_limit` |
| 502 | `key_refused`, `provider_limit`, `provider_unreachable`, `provider_failed` |

The page may use the microphone (`Permissions-Policy: microphone=(self)`) only on a private
entrance and only while there is a source.
