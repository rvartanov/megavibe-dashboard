"""What a connection was given to see (ADR 0027 decision 34). Made-up data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from test_agent_tokens import _admin, _role_token

from mvd.app import build_core
from mvd.core import choices, removal
from mvd.core.context import Core
from mvd.core.identity import Kind


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def _put(core: Core, connection: str, *places: str) -> None:
    with core.store.unit() as conn:
        choices.put_modules(conn, connection, places)


def test_nothing_is_chosen_by_itself(core: Core) -> None:
    assert choices.of(core.store, "t_1") == frozenset()
    assert choices.of(core.store, None) == frozenset()


def test_a_place_holds_what_is_in_it() -> None:
    places = frozenset({"module:one", "module:two/a"})
    assert choices.chosen(places, "module:one/x")
    assert choices.chosen(places, "module:two/a")
    for other in ("module:two/b", "module:two/ab", "module:onemore/x", "module:two"):
        assert not choices.chosen(places, other)


def test_the_last_choice_counts(core: Core) -> None:
    _put(core, "t_1", "module:one", "module:two")
    _put(core, "t_2", "module:one")
    _put(core, "t_1", "module:two")
    assert choices.of(core.store, "t_1") == {"module:two"}
    assert choices.of(core.store, "t_2") == {"module:one"}
    with pytest.raises(ValueError, match="at most"):
        _put(core, "t_1", *(f"module:m{n}" for n in range(choices.MAX_PLACES + 1)))


def test_what_is_gone_is_chosen_nowhere(core: Core) -> None:
    _put(core, "t_1", "module:one", "module:one/a", "module:one_more", "module:onemore")
    with core.store.unit() as conn:
        choices.forget(conn, "module:one")
    assert choices.of(core.store, "t_1") == {"module:one_more", "module:onemore"}


def test_a_renewed_key_keeps_it(core: Core) -> None:
    found = core.identities.lookup(_role_token(core))
    assert found is not None
    _put(core, found[0], "module:one")
    new, token, _ = core.identities.rotate_token(found[0], grace=timedelta(hours=1))
    again = core.identities.lookup(token)
    assert again is not None
    assert again[1].token == new
    assert choices.of(core.store, new) == choices.of(core.store, found[0]) == {"module:one"}


def test_it_goes_with_the_agent(core: Core) -> None:
    agent = core.identities.add("agent-a", Kind.AGENT)
    key = core.identities.issue_token(agent.id, "t")[0]
    _put(core, key, "module:one")
    with core.store.unit() as conn:
        removal._clear(conn, agent.id, _admin(core))
    assert choices.of(core.store, key) == frozenset()


def test_the_rights_on_a_place_that_is_gone_end(core: Core) -> None:
    admin = _admin(core)
    agent = core.identities.add("agent-z", Kind.AGENT)
    for scope in ("service:one", "service:one/a", "service:onemore"):
        core.permissions.grant(
            agent, by=admin, bootstrap=True, pattern="core.service.use", scope=scope
        )
    assert core.permissions.drop_place("service:one") == 2
    assert [g.scope for g in core.permissions.grants(agent)] == ["service:onemore"]
