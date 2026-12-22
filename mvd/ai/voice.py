"""Voice: a spoken turn becomes text (ADR 0022). The page puts that text in the field a person
types in; nothing here knows of conversations.

- **One right**, ``ai.voice.use``, for a person in their own browser session. The route refuses
  every token, also when a wide grant covers the right.
- **Off by default.** Settings > Voice names where speech goes. The request names the source the
  person agreed to, and no other is used.
- **Counted first.** The right, the limits and the first audit entry are one transaction; the
  provider is called after it, and the outcome is a second entry. A turn that fails counts too,
  because a provider may charge for it.
- **Nothing is kept.** Sound and text are in memory for the request only and never in the audit
  log. The table holds who used voice and when, for a day, for the limits.
"""

from __future__ import annotations

import logging
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from mvd.ai import openai
from mvd.core.actions import Action, Risk
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.settings import Kind, Setting, TopicStatus
from mvd.core.storage import Migration, Schema

log = logging.getLogger(__name__)

USE = "ai.voice.use"
ACTION = Action(USE, Risk.WRITE, "action.ai.voice.use", proposable=False)

LISTEN = "ai.voice.listen"
OPENAI_KEY = "ai.voice.openai_key"
PER_HOUR = "ai.voice.turns_per_hour"
PER_DAY = "ai.voice.turns_per_day"
OFF = "off"
OPENAI = "openai"
NAMES = {OPENAI: "OpenAI"}

SETTINGS = (
    Setting(
        LISTEN,
        Kind.CHOICE,
        "settings.voice.listen",
        "voice",
        default=OFF,
        choices=(OFF, OPENAI),
        hint="settings.voice.listen.hint",
    ),
    Setting(
        OPENAI_KEY,
        Kind.SECRET,
        "settings.voice.openai_key",
        "voice",
        env=("MVD_AI_VOICE_OPENAI_KEY_FILE",),
        hint="settings.voice.openai_key.hint",
    ),
    Setting(
        PER_HOUR,
        Kind.NUMBER,
        "settings.voice.turns_per_hour",
        "voice",
        default=60,
        minimum=1,
        maximum=1000,
        hint="settings.voice.turns_per_hour.hint",
    ),
    Setting(
        PER_DAY,
        Kind.NUMBER,
        "settings.voice.turns_per_day",
        "voice",
        default=300,
        minimum=1,
        maximum=10_000,
        hint="settings.voice.turns_per_day.hint",
    ),
)

SCHEMA = Schema(
    "ai",
    (
        Migration(
            1,
            "who used voice and when, for a day, for the limits",
            (
                """CREATE TABLE ai_voice_turn (
                    id         INTEGER PRIMARY KEY,
                    principal  TEXT NOT NULL,
                    at         TEXT NOT NULL,
                    busy_until TEXT
                ) STRICT""",
                "CREATE INDEX ai_voice_turn_at ON ai_voice_turn (at)",
            ),
        ),
    ),
)

# The one form of sound: 16-bit little-endian samples, one channel, 16,000 a second, no header.
RATE = 16_000
WIDTH = 2
MAX_SECONDS = 45
MIN_SECONDS = 0.3
MAX_BYTES = RATE * WIDTH * MAX_SECONDS
MAX_TEXT = 10_000
# A turn whose process stopped does not keep the person out for longer than this.
# Clearly above what one turn can take (:data:`mvd.ai.openai.SECONDS` and one last wait).
LEASE = timedelta(minutes=4)
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class VoiceError(Exception):
    """Why a turn did not go through: a code the page has a text for."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Turn:
    id: int
    key: str = field(repr=False)


def wav(sound: bytes) -> bytes:
    """The sound as a WAV file, with a header made here and never one from the browser."""
    return (
        struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(sound),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            RATE,
            RATE * WIDTH,
            WIDTH,
            WIDTH * 8,
            b"data",
            len(sound),
        )
        + sound
    )


def seconds(sound: bytes) -> float:
    return len(sound) / (RATE * WIDTH)


def check_sound(sound: bytes) -> None:
    if len(sound) > MAX_BYTES:
        raise VoiceError("too_long")
    if len(sound) % WIDTH:
        raise VoiceError("bad_sound")
    if seconds(sound) < MIN_SECONDS:
        raise VoiceError("too_short")


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds")


class Voice:
    def __init__(self, core: Core, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._core = core
        self._now = now

    # -- what is on ---------------------------------------------------------------

    def source(self) -> str | None:
        """Where speech goes now, or None: off, or the key is not there."""
        settings = self._core.settings
        chosen = settings.text(LISTEN)
        if chosen == OPENAI and settings.resolved(OPENAI_KEY).present:
            return OPENAI
        return None

    def status(self) -> TopicStatus:
        if self._core.settings.text(LISTEN) == OFF:
            return TopicStatus("voice", "not_used", "settings.status.voice.off")
        source = self.source()
        if source is None:
            return TopicStatus(
                "voice", "problem", "settings.status.voice.no_key", missing=(OPENAI_KEY,)
            )
        return TopicStatus(
            "voice", "works", "settings.status.voice.on", values={"name": NAMES[source]}
        )

    # -- a turn ---------------------------------------------------------------------

    def listen(self, who: Principal, sound: bytes, source: str, languages: tuple[str, ...]) -> str:
        """The words in ``sound``. Never call it inside a transaction: the provider may take
        many seconds."""
        check_sound(sound)
        if source not in NAMES:  # never into the audit log as it came
            raise VoiceError("source_changed")
        length = f"{seconds(sound):.1f}"
        turn = self._core.perform(
            who, USE, lambda: self._begin(who, source), detail=f"listen {source} seconds={length}"
        )
        outcome = "failed"
        said = "error"
        try:
            text = openai.transcribe(turn.key, wav(sound), languages)[:MAX_TEXT].strip()
            outcome, said = "ok", "heard" if text else "nothing"
            return text
        except openai.ProviderError as exc:
            said = exc.code
            raise VoiceError(exc.code) from None
        finally:
            self._end(who, turn, f"ai listen {source} seconds={length} answer={said}", outcome)

    def _begin(self, who: Principal, source: str) -> Turn:
        settings = self._core.settings
        if source != self.source():
            raise VoiceError("source_changed")
        key = settings.secret(OPENAI_KEY)
        if not key:
            raise VoiceError("no_key")
        now = self._now()
        with self._core.store.unit() as conn:
            conn.execute("DELETE FROM ai_voice_turn WHERE at <= ?", (_iso(now - DAY),))
            (busy,) = conn.execute(
                "SELECT COUNT(*) FROM ai_voice_turn WHERE principal = ? AND busy_until > ?",
                (who.id, _iso(now)),
            ).fetchone()
            if busy:
                raise VoiceError("busy")
            (own,) = conn.execute(
                "SELECT COUNT(*) FROM ai_voice_turn WHERE principal = ? AND at > ?",
                (who.id, _iso(now - HOUR)),
            ).fetchone()
            if own >= int(settings.value(PER_HOUR)):
                raise VoiceError("hour_limit")
            (everyone,) = conn.execute("SELECT COUNT(*) FROM ai_voice_turn").fetchone()
            if everyone >= int(settings.value(PER_DAY)):
                raise VoiceError("day_limit")
            made = conn.execute(
                "INSERT INTO ai_voice_turn (principal, at, busy_until) VALUES (?, ?, ?)",
                (who.id, _iso(now), _iso(now + LEASE)),
            ).lastrowid
        return Turn(int(made or 0), key)

    def _end(self, who: Principal, turn: Turn, target: str, outcome: str) -> None:
        with self._core.store.atomic() as conn:
            conn.execute("UPDATE ai_voice_turn SET busy_until = NULL WHERE id = ?", (turn.id,))
            self._core.audit.append(who.actor, USE, target, outcome)
