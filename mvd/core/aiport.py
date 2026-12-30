"""The port between a function that asks a model and the providers that have one (ADR 0029).

The ``ai`` domain implements :class:`AiPort`; ``mvd.app`` wires it. The loop with the tools stays
with the function: the port only turns a conversation into an answer. It checks no permission and
keeps no conversation.

A conversation is a list of messages: ``{"role": "user" | "assistant", "content": ...}`` with a
text, or a list of blocks: ``{"type": "text", "text"}``, ``{"type": "tool_use", "id", "name",
"input"}`` and ``{"type": "tool_result", "tool_use_id", "content", "is_error"}``. An answer goes
back as :meth:`Answer.message`, which also carries it as its own model gave it: only that provider
and model get that back, every other one gets the blocks.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

Message = Mapping[str, Any]


class ModelError(Exception):
    """The provider gave no answer; ``code`` says why, never with its words or the key.
    ``free``: the provider refused it, or it never got there, so nothing is charged."""

    def __init__(self, code: str, *, free: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.free = free


class Stopped(Exception):
    """The request was broken off because it may not go on. What it cost is not known."""


@dataclass(frozen=True)
class Answer:
    stop_reason: str  # end_turn, tool_use, max_tokens, refusal, or another word of the provider
    # What the model said and asked as the provider gave it, for that model only.
    content: Any
    text: str
    calls: tuple[tuple[str, str, Any], ...]  # (id, tool, arguments)
    cost: int | None  # in millionths of a dollar; None when the provider does not say
    input_tokens: int
    output_tokens: int
    by: str = ""  # provider and model, as in Source.name

    def message(self) -> dict[str, Any]:
        """This answer as the next message of the conversation."""
        blocks: list[dict[str, Any]] = [{"type": "text", "text": self.text}] if self.text else []
        blocks += [
            # What is no object was refused already; another model gets it as one.
            {"type": "tool_use", "id": id_, "name": name, "input": _object(given)}
            for id_, name, given in self.calls
        ]
        own = {"by": self.by, "content": self.content}
        return {"role": "assistant", "content": blocks, "own": own}


def as_given(messages: Sequence[Message], by: str) -> list[dict[str, Any]]:
    """The messages for the model ``by``: its own answers as it gave them, others as blocks."""
    ready = []
    for message in messages:
        own = message.get("own")
        content = own["content"] if own and own["by"] == by else message["content"]
        ready.append({"role": message["role"], "content": content})
    return ready


def renumber(messages: Sequence[dict[str, Any]]) -> None:
    """New numbers for the calls so far, before another model gets them: not every program gives
    each its own, and a provider can refuse those of another. The answers have the same order."""
    ids: list[str] = []
    made = 0
    for message in messages:
        blocks = message["content"]
        if isinstance(blocks, str):
            continue
        now = iter(ids)
        ids, ready = [], []
        for block in blocks:
            if block["type"] == "tool_use":
                made += 1
                ids.append(f"call_moved_{made}")
                block = {**block, "id": ids[-1]}
            elif block["type"] == "tool_result":
                block = {**block, "tool_use_id": next(now)}
            ready.append(block)
        message["content"] = ready


def _object(given: Any) -> dict[str, Any]:
    return given if isinstance(given, dict) else {"text": str(given)}


def size(*parts: Any) -> int:
    """How large the parts of a request are, in bytes: text in any script counts for enough."""
    return sum(len(json.dumps(p, ensure_ascii=False, default=str).encode()) for p in parts)


@dataclass(frozen=True)
class Listed:
    """A model in the provider's own list; ``levels``: how much it can be told to think, empty when
    the provider does not say."""

    id: str
    name: str
    levels: tuple[str, ...] = ()


@dataclass(frozen=True)
class Choice:
    """What a function asks: a provider, one of its models and how much that thinks."""

    provider: str
    model: str
    level: str = ""  # empty: the provider's own


@dataclass(frozen=True)
class Source:
    """A provider that can be asked now, with the key as it is."""

    choice: Choice
    key: str = field(repr=False)
    # Where the key goes, read together with it: it never goes to an address filled in later.
    address: str = ""
    # The id of the one person whose questions may go there, for a provider that remembers and so
    # could tell one person about another; empty: everybody's. Whoever asks checks it.
    person: str = ""
    # Its sign-in has ended: asking says so, and nothing else until that person signs in again.
    over: bool = False

    @property
    def name(self) -> str:
        return f"{self.choice.provider}/{self.choice.model}"


class AiPort(Protocol):
    def missing(self, provider: str) -> tuple[str, ...]:
        """The settings this provider still needs a value for."""

    def about(self, choice: Choice) -> str:
        """Changes with the choice and with every setting it uses: what was found out about it
        before says nothing any more."""

    def models(self, provider: str) -> list[Listed]:
        """The models of the provider, asked now; :class:`ModelError` when it gives no list."""

    def source(self, choice: Choice) -> Source | None:
        """The provider with its key, or None while something is missing."""

    def most(self, choice: Choice, size: int) -> int:
        """The most a request of this size (:func:`size`) can cost, in millionths of a dollar."""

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
        """One answer. ``last``: no tool may be asked for. ``may_go_on`` is asked every second;
        at a no nobody waits any more (:class:`Stopped`). Else :class:`ModelError`."""

    def tend(self) -> None:
        """What a sign-in at a provider needs to stay good, also when nobody asks anything.
        Called every few seconds; most of the time there is nothing to do."""

    def check(self, source: Source) -> str:
        """Whether the provider takes this key for this model: empty, or the code why not. Free."""


class AiBridge:
    """Holds the port; None without an ``ai`` domain."""

    def __init__(self) -> None:
        self.port: AiPort | None = None
