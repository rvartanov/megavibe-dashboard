"""The AI layer: every function that asks a model comes through here (ADR 0029). It knows the
providers and where their keys are; the function names only its choice."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mvd.ai import claude
from mvd.core.aiport import Answer, Choice, Message, Source
from mvd.core.settings import Settings

ANTHROPIC = "anthropic"
# The setting of the Concierge from before the layer: a key that is saved keeps its place.
KEYS = {ANTHROPIC: "concierge.ai.anthropic_key"}


class Layer:
    """The :class:`~mvd.core.aiport.AiPort` of MVD."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def key_setting(self, provider: str) -> str:
        return KEYS[provider]

    def source(self, choice: Choice) -> Source | None:
        key = self._settings.secret(KEYS[choice.provider]) if choice.provider in KEYS else None
        return Source(choice, key) if key else None

    def most(self, choice: Choice, size: int) -> int:
        return claude.most(choice.model, size)

    def ask(
        self,
        source: Source,
        *,
        system: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]],
        messages: Sequence[Message],
        last: bool,
        may_go_on: Callable[[], bool],
    ) -> Answer:
        return claude.ask(
            source.key,
            source.choice.model,
            by=source.name,
            level=source.choice.level,
            system=system,
            tools=tools,
            messages=messages,
            last=last,
            may_go_on=may_go_on,
        )

    def check(self, source: Source) -> str:
        return claude.check(source.key, source.choice.model)
