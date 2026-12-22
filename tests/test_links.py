"""References between domains (ADR 0015 decision 4): what a viewer sees of one."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from mvd.app import DOMAINS, build_core
from mvd.core.context import Core
from mvd.core.domain import Domain
from mvd.core.identity import Kind, Principal
from mvd.core.links import Target

HIDDEN = {"available": False}


def _resolve(who: Principal, ref: str) -> Target | None:
    if ref == "broken":
        raise RuntimeError("synthetic fault")
    if ref != "1" or who.name != "reader":
        return None
    return Target("Thing one", "#/things?id=1", label="thing.kind", state="open")


THINGS = Domain("things", "domain.things", "box", links=lambda core: {"thing": _resolve})


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", domains=(*DOMAINS, THINGS))
    yield built
    built.store.close()


def test_a_link_is_shown_with_the_rights_of_the_viewer(core: Core) -> None:
    reader = core.identities.add("reader", Kind.PERSON)
    other = core.identities.add("other", Kind.PERSON)
    assert core.links.show(reader, "thing", "1") == {
        "kind": "thing",
        "ref": "1",
        "available": True,
        "title": "Thing one",
        "label": "thing.kind",
        "state": "open",
        "href": "#/things?id=1",
    }
    # Not allowed, not there, a kind nobody owns and a fault all look the same.
    for who, kind, ref in (
        (other, "thing", "1"),
        (reader, "thing", "2"),
        (reader, "unknown", "1"),
        (reader, "thing", "broken"),
    ):
        assert core.links.show(who, kind, ref) == {"kind": kind, "ref": ref, **HIDDEN}


def test_a_url_shows_itself_and_nothing_else_opens(core: Core) -> None:
    who = core.identities.add("reader", Kind.PERSON)
    shown = core.links.show(who, "url", "https://example.test/pull/1")
    assert (shown["title"], shown["href"]) == ("https://example.test/pull/1",) * 2
    assert not core.links.show(who, "url", "javascript:alert(1)")["available"]


def test_an_approval_shows_to_who_asked_and_who_decides(core: Core) -> None:
    admin = core.identities.add("admin", Kind.PERSON)
    core.permissions.grant(admin, by=admin, bootstrap=True, role="admin")
    asker = core.identities.add("agent-a", Kind.AGENT)
    other = core.identities.add("other", Kind.PERSON)
    with core.store.unit() as conn:
        conn.execute(
            "INSERT INTO approval (id, principal, actor, action, scope, summary, digest, status,"
            " created_at, expires_at) VALUES ('ap_1', ?, 'agent-a', 'core.principal.manage',"
            " NULL, '', 'x', 'pending', '2026-01-01T00:00:00+00:00', '2999-01-01T00:00:00+00:00')",
            (asker.id,),
        )
    for who in (asker, admin):
        shown = core.links.show(who, "approval", "ap_1")
        assert (shown["label"], shown["state"]) == ("action.core.principal.manage", "open")
    assert not core.links.show(other, "approval", "ap_1")["available"]
    with core.store.unit() as conn:
        conn.execute("UPDATE approval SET expires_at = '2026-01-02T00:00:00+00:00'")
    assert core.links.show(asker, "approval", "ap_1")["state"] == "closed"


def test_two_domains_cannot_own_one_kind(tmp_path: Path) -> None:
    twice = Domain("more", "domain.more", "box", links=lambda core: {"thing": _resolve})
    with pytest.raises(ValueError, match="kind thing"):
        build_core(tmp_path / "data", domains=(*DOMAINS, THINGS, twice))
