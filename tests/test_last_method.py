"""Only a sign-in method that works now counts as the one that stays (issue 5). Synthetic
data only."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from test_credentials import MVD, ORIGIN, browser, give_passkey, ready
from test_credentials_mail import ADDRESS, PASSWORD, Outbox

from mvd.app import build_core
from mvd.core.context import Core
from mvd.core.credentials import CredentialError
from mvd.core.identity import Kind
from mvd.core.passkeys import PasskeyLast


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", origins=[MVD])
    yield built
    built.store.close()


def revoke(core: Core, pk_id: str) -> None:
    with core.store.reading() as conn:
        (token,) = conn.execute("SELECT token FROM passkey WHERE id = ?", (pk_id,)).fetchone()
    assert core.identities.revoke_token(str(token))


def move(core: Core, pk_id: str) -> None:
    """The passkey was made for an address this server no longer answers for."""
    with core.store.transaction() as conn:
        conn.execute("UPDATE passkey SET rp_id = 'old.example.test' WHERE id = ?", (pk_id,))


@pytest.mark.parametrize("dead", [revoke, move])
def test_a_dead_passkey_does_not_stand_in_for_the_last_one(core: Core, dead) -> None:  # type: ignore[no-untyped-def]
    who = core.identities.add("person-a", Kind.PERSON)
    give_passkey(core, who, "a")
    give_passkey(core, who, "b")
    dead(core, "pk_b")
    assert {p["id"]: p["last_method"] for p in core.passkeys.list_own(who)} == {
        "pk_a": True,
        "pk_b": False,
    }
    with pytest.raises(PasskeyLast):
        core.passkeys.remove(who, "pk_a")
    core.passkeys.remove(who, "pk_b")  # the dead one may go


@pytest.mark.parametrize("dead", [revoke, move])
def test_a_dead_passkey_does_not_let_the_password_go(core: Core, dead) -> None:  # type: ignore[no-untyped-def]
    who, _ = ready(core)
    give_passkey(core, who)
    assert not core.credentials.status(who).password_last
    dead(core, "pk_a")
    assert core.credentials.status(who).password_last
    with pytest.raises(CredentialError, match="last way to sign in"):
        core.credentials.remove_password(who)


def test_a_password_without_a_working_second_step_does_not_count(tmp_path: Path) -> None:
    data = tmp_path / "data"
    with_mail = build_core(data, origins=[MVD], mail_sender=Outbox())
    who = with_mail.identities.add("person-a", Kind.PERSON)
    _, code = with_mail.credentials.email_begin(who, ADDRESS)
    with_mail.credentials.email_confirm(who, code)
    with_mail.credentials.set_password(who, PASSWORD)
    give_passkey(with_mail, who)
    assert [p["last_method"] for p in with_mail.passkeys.list_own(who)] == [False]
    with_mail.store.close()
    # The same data on a server that sends no mail: the password cannot be finished.
    without = build_core(data, origins=[MVD], mail_sender=None)
    try:
        with pytest.raises(PasskeyLast):
            without.passkeys.remove(who, "pk_a")
    finally:
        without.store.close()


def test_the_account_page_learns_what_may_go(core: Core) -> None:
    who, _ = ready(core)
    client = browser(core)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    assert client.get("/api/core/account/sign-in").json()["password_last"] is True
    give_passkey(core, who)
    assert client.get("/api/core/account/sign-in").json()["password_last"] is False
    assert client.get("/api/core/passkeys").json()[0]["last_method"] is False


@pytest.mark.parametrize("dead", [revoke, move])
def test_a_lone_dead_passkey_may_go(core: Core, dead) -> None:  # type: ignore[no-untyped-def]
    who = core.identities.add("person-a", Kind.PERSON)
    give_passkey(core, who)
    dead(core, "pk_a")
    assert [p["last_method"] for p in core.passkeys.list_own(who)] == [False]
    core.passkeys.remove(who, "pk_a")
    assert core.passkeys.list_own(who) == []


def test_the_token_of_your_own_passkey_goes_only_with_the_passkey(core: Core) -> None:
    who = core.identities.add("person-a", Kind.PERSON)
    give_passkey(core, who)
    own_id, _ = core.identities.issue_token(who.id, "script", 1)
    passkey_token = next(
        str(t["id"]) for t in core.identities.tokens(who.id) if t["label"] == "passkey: test"
    )
    client = browser(core)
    link = core.sessions.new_link(who.id)
    assert client.post("/api/core/session/link", json={"secret": link}, headers=ORIGIN).is_success
    refused = client.delete(f"/api/core/tokens/{passkey_token}", headers=ORIGIN)
    assert refused.status_code == 409
    assert [p["last_method"] for p in core.passkeys.list_own(who)] == [True]
    # Any other token of your own still goes without a grant.
    assert client.delete(f"/api/core/tokens/{own_id}", headers=ORIGIN).json() == {"revoked": True}
