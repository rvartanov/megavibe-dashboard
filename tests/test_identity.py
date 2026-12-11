"""Principals and tokens: digests compatible with the hub, expiry and revocation."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from mvd.core import identity
from mvd.core.identity import Identities, IdentityError, Kind
from mvd.core.storage import Store


@pytest.fixture
def ids(tmp_path: Path) -> Identities:
    return Identities(Store(tmp_path / "state" / "mvd.db", [identity.SCHEMA]))


def test_a_token_is_shown_once_and_stored_as_its_digest(ids: Identities) -> None:
    agent = ids.add("agent-a", Kind.AGENT)
    token = ids.issue_token(agent.id, "test")
    assert token.startswith("mvd_")
    assert ids.authenticate(token) == agent
    assert ids.authenticate(token + "x") is None


def test_an_imported_hub_digest_keeps_working(ids: Identities) -> None:
    agent = ids.add("agent-b", Kind.AGENT)
    old = "hub_" + "A" * 43  # made-up token in the hub's format
    ids.import_token_hash(agent.id, hashlib.sha256(old.encode()).hexdigest(), "from hub")
    assert ids.authenticate(old) == agent


def test_revoked_or_inactive_means_no_access(ids: Identities) -> None:
    person = ids.add("person-a", Kind.PERSON)
    token = ids.issue_token(person.id, "t")
    ids.set_active(person.id, False)
    assert ids.authenticate(token) is None
    ids.set_active(person.id, True)
    with ids._store.reading() as conn:
        token_id = conn.execute("SELECT id FROM token").fetchone()[0]
    ids.revoke_token(token_id)
    assert ids.authenticate(token) is None


@pytest.mark.parametrize("name", ["", "Upper", "a b", "x" * 49, "../etc"])
def test_names_are_plain(ids: Identities, name: str) -> None:
    with pytest.raises(IdentityError):
        ids.add(name, Kind.PERSON)


def test_names_are_unique(ids: Identities) -> None:
    ids.add("same", Kind.PERSON)
    with pytest.raises(IdentityError):
        ids.add("same", Kind.AGENT)


def test_empty_and_oversized_tokens_are_refused(ids: Identities) -> None:
    assert ids.authenticate("") is None
    assert ids.authenticate("x" * 500) is None
