"""Typed references from one domain to a thing in another (ADR 0015 decision 4).

Who keeps a reference stores its kind and id only. What it is called and whether it is still
open comes from the domain that owns the thing, asked each time with the viewer's own rights,
so a reference never shows more than the viewer may read, and the API and the MCP tools
answer the same. A domain names the kinds it owns in ``Domain.links``; core itself resolves
``url`` and ``approval``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mvd.core.approvals import Approvals
from mvd.core.identity import Principal

log = logging.getLogger(__name__)

STATES = ("open", "closed", "")


@dataclass(frozen=True)
class Target:
    """What a reference points at, for one viewer. ``title`` is data (shown as text only),
    ``label`` an i18n key for what goes in front of it, ``state`` whether the thing is still
    ``open`` or ``closed`` (empty: it has no such state) and ``href`` the page that shows it."""

    title: str
    href: str
    label: str = ""
    state: str = ""

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"unknown link state: {self.state}")


# Finds what an id points at. None when it does not exist or the viewer may not read it: the
# two answers must be the same, so a reference tells nobody that something exists.
LinkResolver = Callable[[Principal, str], Target | None]


def _url(_: Principal, ref: str) -> Target | None:
    """A web address is its own title; anything else is never offered as something to open."""
    return Target(ref, ref) if ref.startswith(("https://", "http://")) else None


class Links:
    """The resolvers of every kind of reference, collected from the domains."""

    def __init__(self, approvals: Approvals) -> None:
        self._approvals = approvals
        self._resolvers: dict[str, LinkResolver] = {
            "url": _url,
            "approval": self._approval,
        }

    def register(self, resolvers: Mapping[str, LinkResolver]) -> None:
        for kind, resolver in resolvers.items():
            if kind in self._resolvers:
                raise ValueError(f"two domains resolve links of kind {kind}")
            self._resolvers[kind] = resolver

    def show(self, who: Principal, kind: str, ref: str) -> dict[str, Any]:
        """The reference as JSON. ``available`` is False, without anything else about the
        thing, when it does not exist, the viewer may not read it, or nobody owns the kind."""
        shown: dict[str, Any] = {"kind": kind, "ref": ref, "available": False}
        resolver = self._resolvers.get(kind)
        try:
            found = resolver(who, ref) if resolver and who.active else None
        except Exception:
            # A fault in one domain must not hide the list that holds the reference.
            log.exception("resolving a link of kind %s failed", kind)
            return shown
        if found is None:
            return shown
        return {
            **shown,
            "available": True,
            "title": found.title,
            "label": found.label,
            "state": found.state,
            "href": found.href,
        }

    def _approval(self, who: Principal, ref: str) -> Target | None:
        """For who asked for it and who may decide it, like the approvals page. That goes by who
        somebody is and not by a right, so not for work done within another one's rights."""
        if who.within is not None:
            return None
        found = self._approvals.get(ref)
        if found is None:
            return None
        if found.principal != who.id and not self._approvals.may_decide(who, found):
            return None
        return Target(
            title=found.scope or "",
            href=f"#/approvals?id={found.id}",
            label=f"action.{found.action}",
            state="open" if found.is_open else "closed",
        )
