"""The AI layer: every function that asks a model comes through here (ADR 0029). It knows the
providers and where their keys are; the function names only its choice."""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from mvd.ai import claude, compatible, openai_models
from mvd.core.aiport import Answer, Choice, Listed, Message, ModelError, Source
from mvd.core.settings import Kind, Setting, SettingError, Settings

ANTHROPIC, OPENAI, COMPATIBLE = "anthropic", "openai", "compatible"
# The setting of the Concierge from before the layer: a key that is saved keeps its place.
ANTHROPIC_KEY = "concierge.ai.anthropic_key"
OPENAI_KEY = "ai.openai.key"
ADDRESS = "ai.compatible.address"
ADDRESS_KEY = "ai.compatible.key"
CENTS_IN, CENTS_OUT = "ai.compatible.cents_in", "ai.compatible.cents_out"
PROVIDERS = (ANTHROPIC, OPENAI, COMPATIBLE)
KEYS = {ANTHROPIC: ANTHROPIC_KEY, OPENAI: OPENAI_KEY, COMPATIBLE: ADDRESS_KEY}
NEEDS: Mapping[str, tuple[str, ...]] = {
    ANTHROPIC: (ANTHROPIC_KEY,),
    OPENAI: (OPENAI_KEY,),
    COMPATIBLE: (ADDRESS, CENTS_IN, CENTS_OUT),  # a program of one's own often asks for no key
}
_HOME = re.compile(r"[a-z0-9-]+|([a-z0-9-]+\.)+(local|lan|internal|home\.arpa)")


def _address(text: str) -> str:
    """https anywhere, http only on this machine or the private network: the conversation and the
    key would travel in the open."""
    wrong = SettingError("an address as https://ai.example.test/v1, or http on your own network")
    try:
        parts = urlsplit(text)
        host, _ = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        raise wrong from None
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise wrong
    if parts.scheme not in ("http", "https") or re.search(r"\s", text):
        raise wrong
    if parts.scheme == "http" and not _own(host):
        raise wrong
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/') or '/v1'}"


def _own(host: str) -> bool:
    try:
        at = ipaddress.ip_address(host)
    except ValueError:
        return _HOME.fullmatch(host) is not None
    return at.is_loopback or (at.is_private and not at.is_link_local and not at.is_unspecified)


# They stand on the card of the function that uses them, once their provider is chosen there.
SETTINGS = (
    Setting(
        OPENAI_KEY,
        Kind.SECRET,
        "settings.ai.openai_key",
        "concierge",
        env=("MVD_AI_OPENAI_KEY_FILE",),
        hint="settings.ai.openai_key.hint",
        only=OPENAI,
    ),
    Setting(
        ADDRESS,
        Kind.TEXT,
        "settings.ai.address",
        "concierge",
        check=_address,
        hint="settings.ai.address.hint",
        only=COMPATIBLE,
    ),
    Setting(
        ADDRESS_KEY,
        Kind.SECRET,
        "settings.ai.address_key",
        "concierge",
        env=("MVD_AI_COMPATIBLE_KEY_FILE",),
        hint="settings.ai.address_key.hint",
        tied=(ADDRESS,),
        only=COMPATIBLE,
    ),
    Setting(
        CENTS_IN,
        Kind.NUMBER,
        "settings.ai.cents_in",
        "concierge",
        minimum=0,
        maximum=100_000,
        hint="settings.ai.cents.hint",
        only=COMPATIBLE,
    ),
    Setting(
        CENTS_OUT,
        Kind.NUMBER,
        "settings.ai.cents_out",
        "concierge",
        minimum=0,
        maximum=100_000,
        hint="settings.ai.cents.hint",
        only=COMPATIBLE,
    ),
)


class Layer:
    """The :class:`~mvd.core.aiport.AiPort` of MVD."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def missing(self, provider: str) -> tuple[str, ...]:
        return tuple(k for k in NEEDS[provider] if not self._there(k))

    def _there(self, key: str) -> bool:
        return self._settings.resolved(key).present

    def about(self, choice: Choice) -> str:
        used = dict.fromkeys((KEYS[choice.provider], *NEEDS[choice.provider]))
        saved = " ".join(self._settings.resolved(key).set_at or "server" for key in used)
        # As it was before there was more than one provider, so what is known stays known.
        return f"{saved} {choice.model}"

    def source(self, choice: Choice) -> Source | None:
        if choice.provider not in KEYS or self.missing(choice.provider) or not choice.model:
            return None
        # The address first: changing it removes the key.
        address = self._settings.text(ADDRESS) if choice.provider == COMPATIBLE else ""
        return Source(choice, self._settings.secret(KEYS[choice.provider]) or "", address)

    def _price(self) -> tuple[float, float]:
        cents = [int(self._settings.value(key) or 0) for key in (CENTS_IN, CENTS_OUT)]
        return cents[0] / 100, cents[1] / 100

    def most(self, choice: Choice, size: int) -> int:
        if choice.provider == OPENAI:
            return openai_models.most(choice.model, size)
        if choice.provider == COMPATIBLE:
            return compatible.most(self._price(), size)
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
        choice = source.choice
        asked: dict[str, Any] = {
            "by": source.name,
            "system": system,
            "tools": tools,
            "messages": messages,
            "last": last,
            "may_go_on": may_go_on,
        }

        def one(level: str) -> Answer:
            if choice.provider == OPENAI:
                return openai_models.ask(source.key, choice.model, level=level, **asked)
            if choice.provider == COMPATIBLE:
                return compatible.ask(
                    source.address,
                    source.key,
                    choice.model,
                    level=level,
                    price=self._price(),
                    **asked,
                )
            return claude.ask(source.key, choice.model, level=level, **asked)

        try:
            return one(choice.level)
        except ModelError as exc:
            # The model cannot be told how much to think: then as much as it does by itself.
            if exc.code != "level_refused" or not choice.level:
                raise
            return one("")

    def models(self, provider: str) -> list[Listed]:
        if missing := set(self.missing(provider)) - {CENTS_IN, CENTS_OUT}:
            raise ModelError("no_address" if ADDRESS in missing else "no_key", free=True)
        address = self._settings.text(ADDRESS)  # before the key, as above
        key = self._settings.secret(KEYS[provider]) or ""
        if provider == OPENAI:
            return openai_models.models(key)
        if provider == COMPATIBLE:
            return compatible.models(address, key)
        return claude.models(key)

    def check(self, source: Source) -> str:
        choice = source.choice
        if choice.provider == OPENAI:
            return openai_models.check(source.key, choice.model)
        if choice.provider == COMPATIBLE:
            return compatible.check(source.address, source.key, choice.model)
        return claude.check(source.key, choice.model)
