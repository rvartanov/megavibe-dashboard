"""The AI layer: every function that asks a model comes through here (ADR 0029). It knows the
providers and where their keys are; the function names only its choice."""

from __future__ import annotations

import ipaddress
import json
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mvd.ai import (
    claude,
    claude_code,
    compatible,
    gateway,
    google,
    muse,
    openai_models,
    openrouter,
    xai,
)
from mvd.ai import muse_sign_in as at_muse
from mvd.core.aiport import Answer, Choice, Listed, Message, ModelError, Source
from mvd.core.context import Core
from mvd.core.settings import Kind, Setting, SettingError

ANTHROPIC, OPENAI, COMPATIBLE = "anthropic", "openai", "compatible"
GATEWAY, OPENROUTER = "gateway", "openrouter"
CLAUDE_CODE = "claude_code"
GOOGLE, XAI = "google", "xai"
MUSE = "muse"  # its "model" is the one side chat that is chosen for this use
# The setting of the Concierge from before the layer: a key that is saved keeps its place.
ANTHROPIC_KEY = "concierge.ai.anthropic_key"
OPENAI_KEY = "ai.openai.key"
ADDRESS = "ai.compatible.address"
ADDRESS_KEY = "ai.compatible.key"
CENTS_IN, CENTS_OUT = "ai.compatible.cents_in", "ai.compatible.cents_out"
OPENROUTER_KEY = "ai.openrouter.key"
GOOGLE_KEY, XAI_KEY = "ai.google.key", "ai.xai.key"
# The socket of the program on this machine. It has its own sign-in, so there is no key here.
CLAUDE_CODE_SOCKET = "ai.claude_code.socket"
GATEWAY_ADDRESS, GATEWAY_KEY = "ai.gateway.address", "ai.gateway.key"
PROVIDERS = (
    ANTHROPIC,
    CLAUDE_CODE,
    OPENAI,
    GOOGLE,
    XAI,
    OPENROUTER,
    GATEWAY,
    MUSE,
    COMPATIBLE,
)
KEYS = {
    ANTHROPIC: ANTHROPIC_KEY,
    OPENAI: OPENAI_KEY,
    GOOGLE: GOOGLE_KEY,
    XAI: XAI_KEY,
    OPENROUTER: OPENROUTER_KEY,
    GATEWAY: GATEWAY_KEY,
    COMPATIBLE: ADDRESS_KEY,
}
ADDRESSES = {COMPATIBLE: ADDRESS, GATEWAY: GATEWAY_ADDRESS}
NEEDS: Mapping[str, tuple[str, ...]] = {
    ANTHROPIC: (ANTHROPIC_KEY,),
    OPENAI: (OPENAI_KEY,),
    GOOGLE: (GOOGLE_KEY,),
    XAI: (XAI_KEY,),
    OPENROUTER: (OPENROUTER_KEY,),
    COMPATIBLE: (ADDRESS, CENTS_IN, CENTS_OUT),  # a program of one's own often asks for no key
    GATEWAY: (GATEWAY_ADDRESS, GATEWAY_KEY),
    CLAUDE_CODE: (CLAUDE_CODE_SOCKET,),
    MUSE: (at_muse.ADDRESS, at_muse.SIGN_IN),
}
_HOME = re.compile(r"[a-z0-9-]+|([a-z0-9-]+\.)+(local|lan|internal|home\.arpa)")
_NUMBER = re.compile(r"(.*\.)?(0x[0-9a-f]*|[0-9]+)")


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
        # A number is an address too (134744072 is 8.8.8.8), and not one that shows what it is.
        return _HOME.fullmatch(host) is not None and not _NUMBER.fullmatch(host)
    if isinstance(at, ipaddress.IPv6Address) and (at.sixtofour or at.teredo or at.ipv4_mapped):
        return False  # it goes to the address inside
    return at.is_loopback or (at.is_private and not at.is_link_local and not at.is_unspecified)


# They stand on the card of the function that uses them, once their provider is chosen there.
SETTINGS = (
    Setting(
        CLAUDE_CODE_SOCKET,
        Kind.PATH,
        "settings.ai.claude_code_socket",
        "concierge",
        env=("MVD_AI_CLAUDE_CODE_SOCKET",),
        hint="settings.ai.claude_code_socket.hint",
        only=CLAUDE_CODE,
        editable=False,
    ),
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
        GOOGLE_KEY,
        Kind.SECRET,
        "settings.ai.google_key",
        "concierge",
        env=("MVD_AI_GOOGLE_KEY_FILE",),
        hint="settings.ai.google_key.hint",
        only=GOOGLE,
    ),
    Setting(
        XAI_KEY,
        Kind.SECRET,
        "settings.ai.xai_key",
        "concierge",
        env=("MVD_AI_XAI_KEY_FILE",),
        hint="settings.ai.xai_key.hint",
        only=XAI,
    ),
    Setting(
        OPENROUTER_KEY,
        Kind.SECRET,
        "settings.ai.openrouter_key",
        "concierge",
        env=("MVD_AI_OPENROUTER_KEY_FILE",),
        hint="settings.ai.openrouter_key.hint",
        only=OPENROUTER,
    ),
    Setting(
        ADDRESS,
        Kind.TEXT,
        "settings.ai.address",
        "concierge",
        env=("MVD_AI_COMPATIBLE_ADDRESS",),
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
        GATEWAY_ADDRESS,
        Kind.TEXT,
        "settings.ai.gateway_address",
        "concierge",
        env=("MVD_AI_GATEWAY_ADDRESS",),
        check=_address,
        hint="settings.ai.gateway_address.hint",
        only=GATEWAY,
    ),
    Setting(
        GATEWAY_KEY,
        Kind.SECRET,
        "settings.ai.gateway_key",
        "concierge",
        env=("MVD_AI_GATEWAY_KEY_FILE",),
        hint="settings.ai.gateway_key.hint",
        tied=(GATEWAY_ADDRESS,),
        only=GATEWAY,
    ),
    Setting(
        at_muse.ADDRESS,
        Kind.TEXT,
        "settings.ai.muse_address",
        "concierge",
        check=at_muse.address,
        hint="settings.ai.muse_address.hint",
        only=MUSE,
    ),
    Setting(
        at_muse.SIGN_IN,
        Kind.SECRET,
        "settings.ai.muse_sign_in",
        "concierge",
        hint="settings.ai.muse_sign_in.hint",
        tied=(at_muse.ADDRESS,),
        only=MUSE,
        made=True,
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

CHARGED = 3600.0  # how long a bill for a model that is free by its name counts for the next one


class Layer:
    """The :class:`~mvd.core.aiport.AiPort` of MVD."""

    def __init__(self, core: Core) -> None:
        self._settings = core.settings
        # Models of the gateway that are free by their name, and were charged for all the same.
        self._charged: dict[str, float] = {}
        self.muse = at_muse.SignIn(core.settings, core.store.path.parent)

    def missing(self, provider: str) -> tuple[str, ...]:
        if provider == MUSE and self._there(at_muse.ADDRESS) and self.muse.pair() is None:
            return (at_muse.SIGN_IN,)  # also when what is kept belongs to another address
        return tuple(k for k in NEEDS[provider] if not self._there(k))

    def _there(self, key: str) -> bool:
        return self._settings.resolved(key).present

    def about(self, choice: Choice) -> str:
        if choice.provider == MUSE:
            # The sign-in changes with every renewal, and stays the same one by its client.
            pair = self.muse.pair()
            client = pair.client if pair else "none"
            return f"{MUSE} {client} {choice.model}"
        needs = NEEDS[choice.provider]
        used = dict.fromkeys((KEYS.get(choice.provider, needs[0]), *needs))
        saved = " ".join(self._settings.resolved(key).set_at or "server" for key in used)
        # As it was before there was more than one provider, so what is known stays known.
        about = f"{saved} {choice.model}"
        return about if choice.provider == ANTHROPIC else f"{choice.provider} {about}"

    def source(self, choice: Choice) -> Source | None:
        if choice.provider not in NEEDS or self.missing(choice.provider) or not choice.model:
            return None
        if choice.provider == MUSE:
            pair = self.muse.pair()
            if pair is None:
                return None
            return Source(choice, "", pair.address, person=pair.person, over=pair.over)
        found = self._where(choice.provider)
        return None if found is None else Source(choice, found[1], found[0])

    def _keyless(self, provider: str, key: str) -> bool:
        """Whether a key is needed and there is none: its file on the server is gone or empty."""
        return KEYS.get(provider) in NEEDS[provider] and not key

    def _where(self, provider: str) -> tuple[str, str] | None:
        """The address and its key, or None while somebody is just changing them: a key goes only
        to the address it was saved for."""
        where = ADDRESSES.get(provider)
        address = self._settings.text(where) if where else ""
        key = self._settings.secret(KEYS[provider]) or "" if provider in KEYS else ""
        if where and self._settings.text(where) != address:
            return None
        return address, key

    def _program(self) -> Path:
        where = self._settings.path(CLAUDE_CODE_SOCKET)
        if not where:
            raise ModelError("no_program", free=True)
        return Path(where)

    def _price(self) -> tuple[float, float]:
        cents = [int(self._settings.value(key) or 0) for key in (CENTS_IN, CENTS_OUT)]
        return cents[0] / 100, cents[1] / 100

    def _was_charged(self, model: str) -> bool:
        """Lately: without room in the month nothing is asked, so no bill could lift it."""
        at = self._charged.get(model)
        return at is not None and time.monotonic() - at < CHARGED

    def most(self, choice: Choice, size: int) -> int:
        if choice.provider in (CLAUDE_CODE, MUSE):
            return 0  # a plan
        if choice.provider == OPENAI:
            return openai_models.most(choice.model, size)
        if choice.provider == GOOGLE:
            return google.most(choice.model, size, compatible.MAX_TOKENS)
        if choice.provider == XAI:
            return xai.most(size, openai_models.MAX_TOKENS)
        if choice.provider == OPENROUTER:
            return openrouter.most(choice.model, size)
        if choice.provider == COMPATIBLE:
            return compatible.most(self._price(), size)
        if choice.provider == GATEWAY:
            # What it cost is known afterwards. Until then: the price of the model behind the
            # name, and of one that is not known here as much as the dearest.
            if gateway.free(choice.model) and (not size or not self._was_charged(choice.model)):
                return 0  # without a size: what kind it is, and that stays a plan
            model = gateway.behind(choice.model)
            if model in claude.PRICES:
                return claude.most(model, size)
            return openai_models.most(model, size)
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
        if self._keyless(choice.provider, source.key):
            raise ModelError("key_refused", free=True)
        asked: dict[str, Any] = {
            "system": system,
            "tools": tools,
            "messages": messages,
            "last": last,
            "may_go_on": may_go_on,
        }

        def billed(_: Any, bill: Any) -> int | None:
            cost = gateway.cost(bill)
            if not gateway.free(choice.model) or bill is None:
                return cost
            if cost == 0:
                self._charged.pop(choice.model, None)
                return cost
            # Not what the name says. Of a bill that cannot be read: as much as the dearest.
            self._charged[choice.model] = time.monotonic()
            size = len(json.dumps([system, tools, messages], default=str))
            return openai_models.most("", size) if cost is None else cost

        def one(level: str) -> Answer:
            try:
                return its(level)
            except ModelError as exc:
                if exc.code == "model_missing" and choice.provider == OPENROUTER:
                    # It says the same when nobody fits what MVD asks of a provider.
                    raise ModelError("no_provider", free=exc.free) from None
                if exc.code != "refused":
                    raise
                # Somebody before the model did not want the question: the same as when it says so.
                free = xai.DECLINED if choice.provider == XAI else 0
                return Answer("refusal", None, "", (), free if exc.free else None, 0, 0)

        def its(level: str) -> Answer:
            if choice.provider == MUSE:
                return muse.ask(self.muse, source.person, choice.model, by=source.name, **asked)
            if choice.provider == CLAUDE_CODE:
                return claude_code.ask(
                    self._program(), choice.model, level=level, by=source.name, **asked
                )
            if choice.provider == OPENAI:
                return openai_models.ask(
                    source.key, choice.model, level=level, by=source.name, **asked
                )
            if choice.provider == XAI:
                return openai_models.ask(
                    source.key,
                    choice.model,
                    level=level,
                    by=source.name,
                    address=xai.ADDRESS,
                    extra=xai.MORE,
                    cost=xai.cost,
                    **asked,
                )
            if choice.provider == GOOGLE:
                return compatible.ask(
                    google.ADDRESS,
                    source.key,
                    choice.model,
                    level=level,
                    price=None,
                    by=source.name,
                    cost=lambda usage, _: google.cost(usage, choice.model),
                    unsigned=google.UNSIGNED,
                    **asked,
                )
            if choice.provider == OPENROUTER:
                return compatible.ask(
                    openrouter.ADDRESS,
                    source.key,
                    choice.model,
                    level="",
                    price=None,
                    by=source.name,
                    extra=openrouter.more(choice.model, level),
                    cost=lambda usage, _: openrouter.cost(usage),
                    **asked,
                )
            if choice.provider in ADDRESSES:
                own = choice.provider == GATEWAY
                return compatible.ask(
                    source.address,
                    source.key,
                    choice.model,
                    level=level,
                    price=None if own else self._price(),
                    more=gateway.headers() if own else None,
                    cost=billed if own else None,
                    **asked,
                )
            return claude.ask(source.key, choice.model, level=level, by=source.name, **asked)

        try:
            return one(choice.level)
        except ModelError as exc:
            # The model cannot be told how much to think: then as much as it does by itself.
            if exc.code != "level_refused":
                raise
            if not choice.level or not exc.free:
                raise ModelError("provider_failed", free=exc.free) from None
        try:
            return one("")
        except ModelError as exc:
            code = "provider_failed" if exc.code == "level_refused" else exc.code
            raise ModelError(code, free=exc.free) from None

    def models(self, provider: str) -> list[Listed]:
        if missing := set(self.missing(provider)) - {CENTS_IN, CENTS_OUT}:
            where = {ADDRESS, GATEWAY_ADDRESS, at_muse.ADDRESS}
            raise ModelError("no_address" if missing & where else "no_key", free=True)
        if provider == MUSE:
            pair = self.muse.pair()
            if pair is None:
                raise ModelError("no_key", free=True)
            return muse.chats(self.muse, pair.person)
        if (found := self._where(provider)) is None:
            raise ModelError("no_address", free=True)
        address, key = found
        if self._keyless(provider, key):
            raise ModelError("no_key", free=True)
        if provider == CLAUDE_CODE:
            return claude_code.models(self._program())
        if provider == OPENAI:
            return openai_models.models(key)
        if provider == GOOGLE:
            return google.models(key)
        if provider == XAI:
            return xai.models(key)
        if provider == OPENROUTER:
            return openrouter.models(key)
        if provider == COMPATIBLE:
            return compatible.models(address, key)
        if provider == GATEWAY:
            return gateway.models([m.id for m in compatible.models(address, key)])
        return claude.models(key)

    def tend(self) -> None:
        self.muse.tend()

    def check(self, source: Source) -> str:
        choice = source.choice
        if self._keyless(choice.provider, source.key):
            return "key_refused"
        if choice.provider == CLAUDE_CODE:
            return claude_code.check(self._program(), choice.model)
        if choice.provider == MUSE:
            return muse.check(self.muse, source.person, choice.model)
        if choice.provider == OPENAI:
            return openai_models.check(source.key, choice.model)
        if choice.provider == GOOGLE:
            return google.check(source.key, choice.model)
        if choice.provider == XAI:
            return xai.check(source.key, choice.model)
        if choice.provider == OPENROUTER:
            return openrouter.check(source.key, choice.model)
        if choice.provider in ADDRESSES:
            return compatible.check(source.address, source.key, choice.model)
        return claude.check(source.key, choice.model)
