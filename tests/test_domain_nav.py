"""A menu entry shows for its read action or any of its other read actions."""

from __future__ import annotations

from mvd.core.domain import NavItem


def test_one_action() -> None:
    item = NavItem("/x", "domain.x", "server", "x.page.read")
    assert item.visible({"x.page.read"})
    assert not item.visible({"x.other.read"})
    assert not item.visible(set())


def test_any_of_the_other_actions() -> None:
    item = NavItem("/x", "domain.x", "server", "x.page.read", also=("x.part.read", "x.more.read"))
    assert item.visible({"x.part.read"})
    assert item.visible(["x.more.read"])
    assert item.visible({"x.page.read"})
    assert not item.visible({"x.unrelated.read"})
