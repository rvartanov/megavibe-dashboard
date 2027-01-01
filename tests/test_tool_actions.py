"""A tool that more than one action reaches is shown to who may do any of them."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from mvd.core.mcp import visible
from mvd.core.tools import Tool


def _shown(allowed: list[str], **more: Any) -> bool:
    tool = Tool("x_add", "x", lambda who, args: None, **more)
    permissions = SimpleNamespace(allowed_actions=lambda who: allowed)
    core = SimpleNamespace(permissions=permissions)
    return bool(visible(cast(Any, core), cast(Any, SimpleNamespace(chosen=None)), {"x_add": tool}))


def test_any_of_its_actions_shows_it() -> None:
    both: dict[str, Any] = {"action": "x.member.invite", "also": ("x.member.manage",)}
    assert _shown(["x.member.invite"], **both)
    assert _shown(["x.member.manage"], **both)
    assert not _shown(["x.member.read"], **both)
    assert not _shown([], **both)


def test_one_action_and_a_caller_it_is_not_for() -> None:
    assert not _shown(["x.member.manage"], action="x.member.invite")
    assert not _shown(
        ["x.member.manage"],
        action="x.member.invite",
        also=("x.member.manage",),
        shown=lambda who: False,
    )
