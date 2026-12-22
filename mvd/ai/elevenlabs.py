"""Text to speech at ElevenLabs (ADR 0022 decision 5). Request form checked against the
provider's documentation on 22-12-2026."""

from __future__ import annotations

import re

from mvd.ai import provider
from mvd.ai.provider import ProviderError

URL = "https://api.elevenlabs.io/v1/text-to-speech/"
# Speaks Dutch and English, hears from the text which one it is, and costs less than the largest
# model.
MODEL = "eleven_flash_v2_5"
# About 8 kB a second, so a long answer is still small on a phone. Every browser decodes it.
FORMAT = "mp3_44100_64"
# Room for the longest text (5000 characters, about six minutes).
MAX_SOUND = 4 * 1024 * 1024
# The id of a voice goes into the address, so it is nothing but letters and digits.
VOICE = re.compile(r"[A-Za-z0-9]{8,64}")


def speak(key: str, voice: str, text: str) -> bytes:
    """``text`` as an MP3."""
    if not VOICE.fullmatch(voice):
        raise ProviderError("voice_unknown")
    try:
        sound = provider.post(
            URL + voice,
            {"xi-api-key": key, "Accept": "audio/mpeg"},
            end=provider.deadline(),
            limit=MAX_SOUND,
            params={"output_format": FORMAT},
            json={"text": text, "model_id": MODEL},
        )
    except ProviderError as exc:
        raise ProviderError("voice_unknown" if exc.code == "not_found" else exc.code) from None
    # An MP3 starts with a tag or with a frame; anything else is not given to the browser.
    if not (sound.startswith(b"ID3") or (len(sound) > 1 and sound[0] == 0xFF and sound[1] >= 0xE0)):
        raise ProviderError("provider_failed")
    return sound
