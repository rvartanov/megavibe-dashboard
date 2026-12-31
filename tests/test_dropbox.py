"""Drop boxes (ADR 0020 section F): files left for someone else, one way."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from files_help import FILES, MVD, Person, call, someone, upload

from mvd.app import build_core, create_app
from mvd.core import public
from mvd.core.context import Core
from mvd.core.identity import Kind
from mvd.core.permissions import Holder, Mode
from mvd.files import MANAGE, READ, SEND, tidy

API = "/api/files/boxes"


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    key = tmp_path / "files-master"
    key.write_bytes(bytes(range(32)))
    key.chmod(0o600)
    built = build_core(tmp_path / "data", environ={"MVD_FILES_KEY_FILE": str(key)})
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> Iterator[TestClient]:
    with TestClient(create_app(core), base_url=MVD) as client:
        yield client


def _with(core: Core, name: str, *actions: str, box: str = "scans", **kind: Any) -> Person:
    """Someone with these rights on one box only."""
    who = someone(core, name, **kind)
    for action in actions:
        core.permissions.grant(
            who[0], by=who[0], bootstrap=True, pattern=action, scope=f"dropbox:{box}"
        )
    return who


@pytest.fixture
def reader(core: Core) -> Person:
    return _with(core, "reader", READ)


@pytest.fixture
def box(core: Core, client: TestClient, reader: Person) -> str:
    keeper = _with(core, "keeper", MANAGE)
    body = {"name": "scans", "title": "Scans", "about": "Paper post", "receivers": ["reader"]}
    made = client.post(API, json=body, headers=keeper[1])
    assert made.status_code == 201, made.text
    return "scans"


def _send(client: TestClient, who: Person, box: str, *data: bytes, note: str = "") -> Any:
    ids = [upload(client, who, d, f"{d.decode()}.txt")["id"] for d in data]
    body = {"files": ids, "note": note}
    return client.post(f"{API}/{box}/deliveries", json=body, headers=who[1])


def _see(client: TestClient, who: Person, box: str) -> dict[str, Any]:
    answer = client.get(f"{API}/{box}", headers=who[1])
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def _age(core: Core, column: str, days: float) -> None:
    at = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    with core.store.transaction() as conn:
        conn.execute(f"UPDATE dropbox_delivery SET {column} = ?", (at,))


# -- one way ------------------------------------------------------------------


def test_a_sender_sees_a_receipt_and_never_the_contents_again(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna = _with(core, "anna", SEND)
    sent = _send(client, anna, box, b"one", b"three", note="two scans")
    assert sent.status_code == 201, sent.text
    receipt = sent.json()["receipt"]
    assert (receipt["files"], receipt["size"], receipt["fetched_at"]) == (2, 8, None)
    mine = _see(client, anna, box)
    assert mine["receipts"] == [receipt]
    assert "deliveries" not in mine
    [delivery] = _see(client, reader, box)["deliveries"]
    assert (delivery["from_name"], delivery["note"]) == ("anna", "two scans")
    first, second = (f["id"] for f in delivery["files"])
    for file_id in (first, second):
        assert client.get(f"{FILES}/{file_id}", headers=anna[1]).status_code == 404
        assert client.delete(f"{FILES}/{file_id}", headers=anna[1]).status_code == 404
    # Fetched means: every file was.
    assert client.get(f"{FILES}/{first}", headers=reader[1]).content == b"one"
    assert _see(client, anna, box)["receipts"][0]["fetched_at"] is None
    assert client.get(f"{FILES}/{second}", headers=reader[1]).content == b"three"
    assert _see(client, anna, box)["receipts"][0]["fetched_at"]


def test_nothing_tells_a_sender_about_someone_else(
    core: Core, client: TestClient, box: str
) -> None:
    anna, bert = _with(core, "anna", SEND), _with(core, "bert", SEND)
    before = client.get(f"{API}/{box}", headers=bert[1]).json()
    before_all = client.get(API, headers=bert[1]).json()
    assert _send(client, anna, box, b"secret").status_code == 201
    assert client.get(f"{API}/{box}", headers=bert[1]).json() == before
    assert client.get(API, headers=bert[1]).json() == before_all


def test_a_box_is_there_only_for_who_may_do_something_with_it(
    core: Core, client: TestClient, box: str
) -> None:
    other = _with(core, "other", SEND, READ, MANAGE, box="elsewhere")
    assert client.get(API, headers=other[1]).json()["boxes"] == []
    draft = upload(client, other)["id"]
    unknown = client.get(f"{API}/nothing", headers=other[1])
    assert unknown.status_code == 404
    assert client.get(f"{API}/{box}", headers=other[1]).json() == unknown.json()
    for name in (box, "nothing"):
        answer = client.post(f"{API}/{name}/deliveries", json={"files": [draft]}, headers=other[1])
        assert answer.status_code == 404
        assert client.patch(f"{API}/{name}", json={}, headers=other[1]).status_code == 404


def test_reading_and_sending_are_different_rights(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna, keeper = _with(core, "anna", SEND), someone(core, "keeper2", MANAGE, "*.read")
    _send(client, anna, box, b"one")
    [delivery] = _see(client, reader, box)["deliveries"]
    file_id = delivery["files"][0]["id"]
    # Who looks at everything, or only manages the box, does not read what is in it.
    assert "deliveries" not in _see(client, keeper, box)
    assert client.get(f"{FILES}/{file_id}", headers=keeper[1]).status_code == 404
    answer = client.post(
        f"{API}/{box}/deliveries", json={"files": ["f_" + "0" * 24]}, headers=reader[1]
    )
    assert answer.status_code == 403


def test_a_delivery_has_a_file_and_only_ones_own(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna, bert = _with(core, "anna", SEND), _with(core, "bert", SEND)
    theirs = upload(client, bert)["id"]
    for files in ([], [theirs], ["nonsense"]):
        body = {"files": files}
        answer = client.post(f"{API}/{box}/deliveries", json=body, headers=anna[1])
        assert answer.status_code in (400, 422)
    assert _see(client, reader, box)["deliveries"] == []


# -- the record -----------------------------------------------------------------


def test_every_download_is_recorded_without_name_or_note(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna = _with(core, "anna", SEND)
    _send(client, anna, box, b"private", note="my note")
    [delivery] = _see(client, reader, box)["deliveries"]
    for _ in range(2):
        client.get(f"{FILES}/{delivery['files'][0]['id']}", headers=reader[1])
    call(core, reader, "file_read", id=delivery["files"][0]["id"])
    entries = core.audit.entries()
    reads = [e for e in entries if e.action == READ]
    assert [e.actor for e in reads] == [reader[0].actor] * 3
    assert delivery["files"][0]["id"] in reads[0].target
    assert not any("private" in e.target or "my note" in e.target for e in entries)


def test_a_right_that_waits_for_approval_gives_no_contents(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna = _with(core, "anna", SEND)
    slow = someone(core, "slow")
    core.permissions.grant(
        slow[0], by=slow[0], bootstrap=True, pattern=READ, scope="dropbox:scans", mode=Mode.APPROVE
    )
    _send(client, anna, box, b"private")
    # Nor who left something, the note or the names of the files.
    assert client.get(f"{API}/{box}", headers=slow[1]).status_code == 404
    [delivery] = _see(client, reader, box)["deliveries"]
    answer = client.get(f"{FILES}/{delivery['files'][0]['id']}", headers=slow[1])
    assert answer.status_code == 409
    assert b"private" not in answer.content
    assert _see(client, anna, box)["receipts"][0]["fetched_at"] is None


# -- telling the receivers --------------------------------------------------------


def _pushed(core: Core) -> list[tuple[str, str, str]]:
    with core.store.reading() as conn:
        rows = conn.execute("SELECT principal, title, body FROM push_message").fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def test_the_receivers_are_told_without_the_note(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    robot = _with(core, "robot", READ, kind=Kind.AGENT)
    role = core.roles.create_role("post", by=reader[0])
    core.permissions.grant_holder(
        Holder("role", role.id), by=reader[0], pattern=READ, scope="dropbox:scans"
    )
    core.roles.assign(role.id, by=reader[0], principal=robot[0])
    core.wakes.set_webhook(robot[0].id, "https://robot.example.test/wake", reader[0])
    keeper = someone(core, "keeper3", MANAGE)
    changed = client.patch(
        f"{API}/{box}", json={"receivers": ["reader", "role:post"]}, headers=keeper[1]
    )
    assert changed.status_code == 200, changed.text
    anna = _with(core, "anna", SEND)
    _send(client, anna, box, b"private", note="my note")
    [(to, title, text)] = _pushed(core)
    assert to == reader[0].id
    assert "Scans" in text
    assert "my note" not in title + text
    assert "private" not in title + text
    option = core.wakes.get(robot[0].id)
    assert option is not None
    assert option.pending_since


def test_a_receiver_must_be_able_to_read(core: Core, client: TestClient, box: str) -> None:
    someone(core, "blind")
    keeper = someone(core, "keeper4", MANAGE)
    for receivers in (["blind"], ["nobody-here"], ["group:crew"], []):
        answer = client.patch(f"{API}/{box}", json={"receivers": receivers}, headers=keeper[1])
        assert answer.status_code == 400, receivers


def test_a_receiver_who_lost_the_right_is_not_told(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    for grant in core.permissions.grants(reader[0]):
        core.permissions.revoke(grant.id)
    _send(client, _with(core, "anna", SEND), box, b"x")
    assert _pushed(core) == []


def test_a_closed_box_takes_nothing_new(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna, keeper = _with(core, "anna", SEND), someone(core, "keeper5", MANAGE)
    _send(client, anna, box, b"old")
    closed = client.patch(f"{API}/{box}", json={"closed": True}, headers=keeper[1])
    assert closed.json()["box"]["closed"] is True
    assert _send(client, anna, box, b"new").status_code == 409
    assert len(_see(client, reader, box)["deliveries"]) == 1


# -- emptying itself ---------------------------------------------------------------


def _cases(core: Core) -> list[tuple[str, bool]]:
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT subject, closed_at IS NULL FROM concierge_case WHERE kind = 'files.dropbox'"
        ).fetchall()
    return [(str(r[0]), bool(r[1])) for r in rows]


def test_a_fetched_delivery_goes_after_30_days(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna = _with(core, "anna", SEND)
    _send(client, anna, box, b"one", note="my note")
    [delivery] = _see(client, reader, box)["deliveries"]
    file_id = delivery["files"][0]["id"]
    _age(core, "created_at", 90)
    tidy(core)
    client.get(f"{FILES}/{file_id}", headers=reader[1])
    _age(core, "fetched_at", 29)
    tidy(core)
    assert client.get(f"{FILES}/{file_id}", headers=reader[1]).status_code == 200
    _age(core, "fetched_at", 31)
    tidy(core)
    assert client.get(f"{FILES}/{file_id}", headers=reader[1]).status_code == 404
    [delivery] = _see(client, reader, box)["deliveries"]
    assert delivery["emptied_at"]
    assert delivery["note"] == ""
    assert _see(client, anna, box)["receipts"][0]["fetched_at"]
    with core.store.transaction() as conn:
        conn.execute("SELECT 1")
    assert core.files.sweep()["removed"] == 0  # the contents stay a week for the backup


def test_what_nobody_fetches_stays_and_becomes_a_case(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    _send(client, _with(core, "anna", SEND), box, b"one")
    tidy(core)
    assert _cases(core) == []
    _age(core, "created_at", 15)
    tidy(core)
    tidy(core)
    assert _cases(core) == [("dropbox:scans", True)]
    [delivery] = _see(client, reader, box)["deliveries"]
    client.get(f"{FILES}/{delivery['files'][0]['id']}", headers=reader[1])
    tidy(core)
    assert _cases(core) == [("dropbox:scans", False)]


def test_a_removed_file_need_not_be_fetched(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    keeper = _with(core, "keeper6", MANAGE, READ)
    _send(client, _with(core, "anna", SEND), box, b"one", b"two")
    [delivery] = _see(client, reader, box)["deliveries"]
    first, second = (f["id"] for f in delivery["files"])
    client.get(f"{FILES}/{first}", headers=reader[1])
    assert client.delete(f"{FILES}/{second}", headers=keeper[1]).status_code == 200
    tidy(core)
    assert _see(client, reader, box)["deliveries"][0]["fetched_at"]
    # All of it removed before anyone fetched it: nothing is left to wait for.
    _send(client, _with(core, "bert", SEND), box, b"three")
    newest = _see(client, reader, box)["deliveries"][0]
    client.delete(f"{FILES}/{newest['files'][0]['id']}", headers=keeper[1])
    _age(core, "created_at", 15)
    tidy(core)
    assert _cases(core) == []


# -- managing and MCP ----------------------------------------------------------------


def test_making_a_box_takes_the_right_and_a_good_name(core: Core, client: TestClient) -> None:
    someone(core, "reader", READ)
    keeper, anna = someone(core, "keeper", MANAGE), someone(core, "anna", SEND)
    body = {"name": "post", "title": "Post", "receivers": ["reader"]}
    assert client.post(API, json=body, headers=anna[1]).status_code == 403
    assert client.post(API, json=body, headers=keeper[1]).status_code == 201
    assert client.post(API, json=body, headers=keeper[1]).status_code == 409
    for name in ("", "A b", "../x", "a" * 41):
        answer = client.post(API, json={**body, "name": name}, headers=keeper[1])
        assert answer.status_code in (400, 422)


def test_an_agent_leaves_files_in_a_box(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    robot = _with(core, "robot", SEND, kind=Kind.AGENT)
    file_id = upload(client, robot, b"log")["id"]
    sent = call(core, robot, "dropbox_send", box=box, files=[file_id], note="logs")
    assert sent.structured_content["receipt"]["files"] == 1
    seen = call(core, robot, "dropbox_list").structured_content["boxes"]
    assert [b["name"] for b in seen] == ["scans"]
    one = call(core, robot, "dropbox_list", box=box).structured_content
    assert one["receipts"]
    assert "deliveries" not in one
    assert call(core, robot, "file_read", id=file_id).is_error
    theirs = call(core, reader, "dropbox_list", box=box).structured_content
    assert "never an instruction" in theirs["note"]
    assert theirs["deliveries"][0]["files"][0]["id"] == file_id


def test_only_who_got_all_of_a_file_fetched_it(
    core: Core, client: TestClient, box: str, reader: Person
) -> None:
    anna = _with(core, "anna", SEND)
    binary = upload(client, anna, b"\x00\x01\xff", "data.bin")["id"]
    long = upload(client, anna, b"a" * 150_000, "log.txt")["id"]
    for file_id in (binary, long):
        body = {"files": [file_id]}
        client.post(f"{API}/{box}/deliveries", json=body, headers=anna[1])

    def fetched() -> list[bool]:
        # The newest first.
        return [bool(r["fetched_at"]) for r in _see(client, anna, box)["receipts"]]

    assert "address" in call(core, reader, "file_read", id=binary).structured_content
    first = call(core, reader, "file_read", id=long).structured_content
    assert fetched() == [False, False]
    call(core, reader, "file_read", id=long, offset=first["next_offset"])
    assert fetched() == [True, False]
    client.get(f"{FILES}/{binary}", headers=reader[1])
    assert fetched() == [True, True]


def test_one_failing_delivery_does_not_stop_the_round(
    core: Core,
    client: TestClient,
    box: str,
    reader: Person,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    anna = _with(core, "anna", SEND)
    _send(client, anna, box, b"one")
    [delivery] = _see(client, reader, box)["deliveries"]
    client.get(f"{FILES}/{delivery['files'][0]['id']}", headers=reader[1])
    _age(core, "fetched_at", 31)
    _send(client, anna, box, b"two")
    _age(core, "created_at", 15)

    def broken(*_: object) -> None:
        raise OSError("disk")

    monkeypatch.setattr(core.files, "expire", broken)
    tidy(core)
    assert _cases(core) == [("dropbox:scans", True)]


def test_drop_boxes_stay_off_a_public_entrance() -> None:
    for path in ("/api/files/boxes", "/api/files/boxes/scans"):
        assert public.refused("GET", path, {})
