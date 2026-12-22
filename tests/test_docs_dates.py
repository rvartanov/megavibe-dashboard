"""Dates in registers that come up become cases (issue #165). Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from mvd.app import build_core, create_app
from mvd.concierge.cases import MAX_OPEN, Case, Cases
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.storage import utc_now
from mvd.docs.dates import MAX_TOLD, TEMPLATES, tell, warn_days
from mvd.docs.registers import RegisterError, Registers, check_fields

API = "/api/docs"
DAY = date(2026, 6, 15)
FIELDS: list[dict[str, Any]] = [
    {"name": "what", "type": "text"},
    {"name": "expires", "type": "date", "due": True},
    {"name": "seen", "type": "date"},
]
SUBJECT = "register:keys.mail-key.expires"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", mail_sender=None)
    yield built
    built.store.close()


@pytest.fixture
def who(core: Core) -> Principal:
    person = core.identities.add("keeper-a", Kind.PERSON)
    for role in ("docs-keeper", "concierge-keeper"):
        core.permissions.grant(person, by=person, bootstrap=True, role=role)
    return person


def put(core: Core, who: Principal, day: date | None, base: int = 0, **more: Any) -> None:
    data = {"what": "private words"} | ({"expires": day.isoformat()} if day else {})
    Registers(core.store).put(who, "keys", "mail-key", data, base, **more)


def cases(core: Core) -> dict[str, Case]:
    found = Cases(core.store).all(open_only=True)
    assert all(c.kind == "docs.date" for c in found)
    return {c.subject: c for c in found}


def signals(core: Core) -> list[tuple[str, int]]:
    book = Cases(core.store)
    return [
        (e.body["key"].removeprefix("case.signal."), e.body["data"]["within"])
        for c in reversed(book.all(open_only=False))
        for e in book.entries(c.id)
        if e.source == "signal"
    ]


def test_a_date_warns_at_30_7_and_1_days_and_once_passed(core: Core, who: Principal) -> None:
    Registers(core.store).define(who, "keys", "Keys", FIELDS)
    put(core, who, DAY)
    assert tell(core, "t", DAY - timedelta(days=31)) == 0
    assert cases(core) == {}
    for left in (30, 29, 8, 7, 6, 2, 1, 0, -1, -2):
        tell(core, "t", DAY - timedelta(days=left))
        tell(core, "t", DAY - timedelta(days=left))
    assert signals(core) == [
        ("date_due", 30),
        ("date_due", 7),
        ("date_due_1", 1),
        ("date_passed", 0),
    ]
    last = cases(core)[SUBJECT].last
    assert last is not None
    # Names and the date only: no other field of the entry.
    assert last.body["data"] == {
        "register": "keys",
        "key": "mail-key",
        "field": "expires",
        "day": DAY.isoformat(),
        "within": 0,
    }


def test_the_case_closes_when_the_date_moves_or_is_out_of_use(core: Core, who: Principal) -> None:
    book = Registers(core.store)
    book.define(who, "keys", "Keys", FIELDS)
    near, now = DAY, DAY - timedelta(days=5)
    changes: list[Any] = [
        lambda v: put(core, who, DAY + timedelta(days=365), v),
        lambda v: put(core, who, None, v),
        lambda v: put(core, who, near, v, retired=True),
        lambda v: book.define(who, "keys", "Keys", FIELDS[:1]),
        lambda v: book.define(who, "keys", "Keys", [FIELDS[0], {**FIELDS[1], "warn_days": []}]),
    ]
    for n, change in enumerate(changes):
        book.define(who, "keys", "Keys", FIELDS)
        latest = book.history("keys", "mail-key")[0] if n else None
        if latest is None or latest.retired or latest.data.get("expires") != near.isoformat():
            put(core, who, near, latest.version if latest else 0)
        tell(core, "t", now)
        assert list(cases(core)) == [SUBJECT]
        change(book.history("keys", "mail-key")[0].version)
        tell(core, "t", now)
        assert cases(core) == {}


def test_a_case_closed_by_hand_stays_closed_until_the_next_warning(
    core: Core, who: Principal
) -> None:
    Registers(core.store).define(who, "keys", "Keys", FIELDS)
    put(core, who, DAY)
    tell(core, "t", DAY - timedelta(days=20))
    Cases(core.store).close(who, cases(core)[SUBJECT].id, "ordered")
    tell(core, "t", DAY - timedelta(days=19))
    assert cases(core) == {}
    tell(core, "t", DAY - timedelta(days=7))
    assert list(cases(core)) == [SUBJECT]


def test_a_date_long_past_opens_no_case(core: Core, who: Principal) -> None:
    Registers(core.store).define(who, "keys", "Keys", FIELDS)
    put(core, who, DAY)
    assert tell(core, "t", DAY + timedelta(days=1)) == 0
    assert cases(core) == {}
    assert [c["code"] for c in Registers(core.store).checks(DAY + timedelta(days=1))] == ["passed"]


def test_a_long_register_does_not_crowd_out_other_cases(core: Core, who: Principal) -> None:
    book = Registers(core.store)
    book.define(who, "keys", "Keys", FIELDS)
    for n in range(MAX_TOLD + 5):
        # Old dates do not take the place of dates to come.
        day = DAY + timedelta(days=3) if n else DAY - timedelta(days=30)
        book.put(who, "keys", f"key-{n:03}", {"expires": day.isoformat()}, 0)
    assert tell(core, "t", DAY) == MAX_TOLD + 4
    assert len(cases(core)) == MAX_TOLD < MAX_OPEN


def test_the_days_can_be_set_per_register(core: Core, who: Principal) -> None:
    fields = check_fields([{**FIELDS[1], "warn_days": [3, 60, 3]}])
    assert fields[0]["warn_days"] == [60, 3]
    assert warn_days(check_fields([FIELDS[1]])[0]) == [30, 7, 1]
    assert warn_days(check_fields([FIELDS[2]])[0]) == []
    Registers(core.store).define(who, "keys", "Keys", fields)
    Registers(core.store).put(who, "keys", "mail-key", {"expires": DAY.isoformat()}, 0)
    tell(core, "t", DAY - timedelta(days=60))
    tell(core, "t", DAY - timedelta(days=30))
    tell(core, "t", DAY - timedelta(days=3))
    assert signals(core) == [("date_due", 60), ("date_due", 3)]


@pytest.mark.parametrize("days", [[0], [366], [True], ["7"], 7, [1, 2, 3, 4, 5, 6]])
def test_warning_days_are_checked(days: Any) -> None:
    with pytest.raises(RegisterError):
        check_fields([{**FIELDS[1], "warn_days": days}])


def test_warning_days_need_a_due_date() -> None:
    with pytest.raises(RegisterError):
        check_fields([{**FIELDS[2], "warn_days": [7]}])


def test_the_template_makes_a_register_that_warns_at_once(core: Core, who: Principal) -> None:
    auth = {"Authorization": f"Bearer {core.identities.issue_token(who.id, 't')[1]}"}
    reader = core.identities.add("reader-a", Kind.PERSON)
    core.permissions.grant(reader, by=who, bootstrap=True, role="docs-reader")
    seen = {"Authorization": f"Bearer {core.identities.issue_token(reader.id, 't')[1]}"}
    with TestClient(create_app(core)) as client:
        offered = client.get(f"{API}/register-templates", headers=seen).json()["templates"]
        assert [(x["name"], x["exists"], x["may_define"]) for x in offered] == [
            ("expiry", False, False)
        ]
        made = client.put(
            f"{API}/registers/expiry",
            json={
                "title": offered[0]["title"]["nl"],
                "about": offered[0]["about"]["nl"],
                "fields": offered[0]["fields"],
            },
            headers=auth,
        )
        assert made.status_code == 200, made.text
        assert made.json()["register"]["fields"] == TEMPLATES[0]["fields"]
        offered = client.get(f"{API}/register-templates", headers=auth).json()["templates"]
        assert (offered[0]["exists"], offered[0]["may_define"]) == (True, True)
        today = date.fromisoformat(utc_now()[:10])
        data = {
            "what": "Mail key",
            "used_in": "server-a",
            "renewed_by": "keeper-a",
            "vault_item": "mail/key",
        }
        for base, days, subjects in ((0, 5, ["register:expiry.mail-key.expires"]), (1, 90, [])):
            data["expires"] = (today + timedelta(days=days)).isoformat()
            saved = client.put(
                f"{API}/registers/expiry/entries/mail-key",
                json={"data": data, "base_version": base},
                headers=auth,
            )
            assert saved.status_code == 200, saved.text
            assert list(cases(core)) == subjects
