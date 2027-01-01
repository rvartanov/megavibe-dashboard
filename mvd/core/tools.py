"""Tools: what a domain offers over the MCP server (ADR 0001 decision 6, ADR 0003 decision 9).

A tool is a thin entry point onto a registered action, like an API route. Its handler gets
the authenticated principal and the arguments, and does its work through
:meth:`Core.perform`, so every call is checked against the grants, audited, and follows the
grant's mode. The tool list only decides what a caller is shown: a tool appears when the
caller may do its action on some object. Hiding a tool is never the check itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from mvd.core.identity import Principal

Handler = Callable[[Principal, Mapping[str, Any]], Any]


@dataclass(frozen=True)
class Instruction:
    """A person's instruction that a tool call may carry out (ADR 0004 decision 6): the
    person's principal id, and how the audit names the instruction (for example
    ``concierge:th_0123456789abcdef#3``)."""

    person: str
    ref: str


# Checks an instruction reference for the caller: the instruction, or None when the caller
# may not carry out this reference (unknown, not marked, expired, someone else's role).
InstructionCheck = Callable[[Principal, str], Instruction | None]


class ToolError(Exception):
    """A tool call that cannot be done as asked; the message goes back to the caller."""


@dataclass(frozen=True)
class Picture:
    """What a tool gives back to show a picture: its bytes and type, and the facts about it."""

    data: bytes
    mime_type: str
    about: Mapping[str, Any]


@dataclass(frozen=True)
class Tool:
    """One MCP tool. ``action`` is the registered action it does (None: a tool about the
    caller itself, shown to everyone signed in). ``schema`` is the JSON schema of its
    arguments; it must be an object schema. ``large``: a call may be more than 64 kB (a file);
    such a call carries no approval or proposal."""

    name: str
    description: str
    handler: Handler
    action: str | None = None
    schema: Mapping[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}, "additionalProperties": False}
    )
    read_only: bool = True
    large: bool = False
    # For a tool without one action of its own, or that is not for every kind of caller: whether
    # it is shown to a caller (it is still the handler that checks).
    shown: Callable[[Principal], bool] | None = None
    # Other actions that reach it too: who may do one of them is shown it as well, such as a key
    # that is limited to one. Which of them counts, the handler decides.
    also: tuple[str, ...] = ()
    # Where it belongs for a connection whose reach was chosen (:mod:`mvd.core.choices`). Left
    # out: the domain that offers it, which the MCP server fills in.
    place: str = ""

    def __post_init__(self) -> None:
        if self.schema.get("type") != "object":
            raise ValueError(f"tool {self.name}: the argument schema must be an object")
