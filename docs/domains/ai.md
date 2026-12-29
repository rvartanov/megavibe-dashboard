# AI: voice, and the layer to the models

The `ai` domain is the one way to a model ([ADR 0029](../adr/0029-ai-layer.md)): it knows the
providers, asks them and works out what an answer cost. What the AI may do and which tools it gets
is not decided here but in the function that asks; so far that is the [Concierge](concierge.md).

It also does speech ([ADR 0022](../adr/0022-voice.md)). Built so far: the button
"Speak" at the Concierge and in Conversations with speech to text by OpenAI, and reading an answer
of the Concierge aloud with a voice on the device or with ElevenLabs. A local speech model comes
later. What follows here is about speech.

## Turning it on

1. Make a separate key at OpenAI, only for speech and with a spending limit.
2. Settings > Voice: enter the key and choose OpenAI for "Turn speech into text".
3. Give the right `ai.voice.use` to the people who may speak. Of the role templates only the
   administrator's holds it.

Reading aloud with ElevenLabs is a separate choice on the same card. It needs a key of its own
(only for text to speech, with a credit limit) and the id of a voice in that account. ElevenLabs
can keep the text and the sound in the history of the account.

Off is the default, and turning it off is the whole way back.

## On the page

- **Speak** stands under the text field of the Concierge, in the panel and on the page, and under
  the answer field of a conversation, for who may use it. The first time, the page says that the
  sound goes to the provider and asks for a yes; that yes is kept in this browser, per person and
  per provider.
- A tap on Stop, 2.5 seconds of silence after words, or 45 seconds end the recording. So does
  leaving the browser tab. Going to another page or closing the panel drops it.
- The words come into the text field at the cursor. The person reads them and presses Send; the
  page never sends by itself.
- **Read aloud** stands under each answer of the Concierge. A voice on the device needs no right
  and no setting, because the text goes nowhere. For who may use voice, and with ElevenLabs on,
  the page first asks which voice, and says that ElevenLabs gets the text. That choice is kept in
  this browser, per person; "Other voice" changes it and "Do not read aloud" takes it back.
- Reading aloud ends at Stop, when another answer is read, when the person speaks, leaves the page
  or closes the panel, and when the phone pauses the sound. A text that was already on its way to
  ElevenLabs is still made and counted.

`tools/pages/voice.mjs` speaks and reads aloud in a real browser with a made-up microphone and
made-up providers, also in CI.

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
- A text to read aloud goes the same way: the same right, limits, counting and audit log (with the
  number of characters), to one fixed address of ElevenLabs. It is at most as long as Settings say
  (2000 characters). The answer is an MP3 of at most 4 MB.
- A turn that failed counts, because a provider may charge for it. One turn at a time per person.

## Addresses

Only for a person's own browser session: no token, no role, no MCP tool. A public entrance
refuses them.

- `GET /api/ai/voice`: where speech goes (`listen`, null when off or not allowed), who asks
  (`person`), `rate` and `max_seconds`; and where a text to read aloud goes (`aloud`, or null)
  with `max_characters`.
- `POST /api/ai/voice/listen?source=openai&language=nl&language=en`: the sound as
  `application/octet-stream`; the answer is `{"text": "..."}`, empty when nothing was heard.
  `language` is what the person may speak, up to three.
- `POST /api/ai/voice/aloud?source=elevenlabs` with `{"text": "..."}`: the answer is the sound as
  `audio/mpeg`.

| Answer | Codes |
| --- | --- |
| 409 | `source_changed`, `no_key` |
| 413, 422 | `too_long`, `text_too_long`; `too_short`, `bad_sound`, `no_text` |
| 429 | `busy`, `hour_limit`, `day_limit` |
| 502 | `key_refused`, `provider_limit`, `provider_unreachable`, `provider_failed`, `voice_unknown` |

The page may use the microphone (`Permissions-Policy: microphone=(self)`) only on a private
entrance and only while speech has a source.
