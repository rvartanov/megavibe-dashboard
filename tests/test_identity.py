"""Principals and tokens: digests compatible with the hub, expiry and revocation."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd.core import identity
from mvd.core.identity import Identities, IdentityError, Kind, token_hash
from mvd.core.storage import Store


@pytest.fixture
def ids(tmp_path: Path) -> Identities:
    return Identities(Store(tmp_path / "state" / "mvd.db", [identity.SCHEMA]))


def test_a_token_is_shown_once_and_stored_as_its_digest(ids: Identities) -> None:
    agent = ids.add("agent-a", Kind.AGENT)
    _, token = ids.issue_token(agent.id, "test")
    assert token.startswith("mvd_")
    assert ids.authenticate(token) == agent
    assert ids.authenticate(token + "x") is None


def test_an_imported_hub_digest_keeps_working(ids: Identities) -> None:
    agent = ids.add("agent-b", Kind.AGENT)
    old = "hub_" + "A" * 43  # made-up token in the hub's format
    ids.import_token_hash(agent.id, hashlib.sha256(old.encode()).hexdigest(), "from hub", None)
    assert ids.authenticate(old) == agent


def test_an_imported_token_keeps_its_expiry_and_revocation(ids: Identities) -> None:
    agent = ids.add("agent-c", Kind.AGENT)
    past = datetime.now(UTC) - timedelta(days=1)
    for n, (expires, revoked) in enumerate([(past, None), (None, past)]):
        token = f"hub_{n}" + "B" * 42
        ids.import_token_hash(agent.id, token_hash(token), "old", expires, revoked)
        assert ids.authenticate(token) is None
    with pytest.raises(IdentityError, match="time zone"):
        ids.import_token_hash(agent.id, "0" * 64, "x", datetime(2030, 1, 1))


def test_a_stored_time_without_zone_counts_as_expired(ids: Identities) -> None:
    agent = ids.add("agent-d", Kind.AGENT)
    token_id, token = ids.issue_token(agent.id, "t")
    with ids._store.transaction() as conn:
        conn.execute(
            "UPDATE token SET expires_at = '2999-01-01T00:00:00' WHERE id = ?", (token_id,)
        )
    assert ids.authenticate(token) is None


def test_tokens_always_expire_and_need_an_active_owner(ids: Identities) -> None:
    agent = ids.add("agent-e", Kind.AGENT)
    with pytest.raises(IdentityError):
        ids.issue_token(agent.id, "t", days=0)
    ids.set_active(agent.id, False)
    with pytest.raises(IdentityError, match="active"):
        ids.issue_token(agent.id, "t")


def test_revoked_or_inactive_means_no_access(ids: Identities) -> None:
    person = ids.add("person-a", Kind.PERSON)
    token_id, token = ids.issue_token(person.id, "t")
    ids.set_active(person.id, False)
    assert ids.authenticate(token) is None
    ids.set_active(person.id, True)
    assert ids.revoke_token(token_id)
    assert ids.authenticate(token) is None


def test_a_token_taken_back_is_told_apart_from_one_that_ran_out(ids: Identities) -> None:
    agent = ids.add("agent-a", Kind.AGENT)
    ran_out = ids.import_token_hash(
        agent.id, token_hash("mvd_old"), "old", datetime.now(UTC) - timedelta(days=1)
    )
    token_id, token = ids.issue_token(agent.id, "t")
    who = ids.authenticate(token)
    assert who is not None
    assert who.token == token_id
    assert not ids.token_revoked(token_id)
    assert not ids.token_revoked(ran_out)
    ids.revoke_token(token_id)
    assert ids.token_revoked(token_id)
    assert ids.token_revoked("t_unknown")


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
