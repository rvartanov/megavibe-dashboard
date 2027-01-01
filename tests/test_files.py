"""Files that belong to a message or a task (ADR 0020 sections A, B, D): drafts, rights,
limits, removal and the check. A made-up file host stands in for a domain."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mvd.app import build_core, files_check
from mvd.core.context import Core
from mvd.core.file_store import FileStore
from mvd.core.files import (
    FileHost,
    FileNotFound,
    NotConfigured,
    OverLimit,
    TooManyUploads,
    check_files,
    clean_name,
    recognise,
)
from mvd.core.identity import Kind, Principal, Restriction

READ = "docs.page.read"
WRITE = "docs.page.write"
MANAGE = "docs.page.meta"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(20)


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "files-master"
    path.write_bytes(bytes(range(32)))
    path.chmod(0o600)
    return path


def _host() -> FileHost:
    def scope(_: Principal, ref: str) -> str | None:
        return None if ref == "gone" else f"docs:{ref}"

    return FileHost("thing", (WRITE,), READ, WRITE, MANAGE, scope)


@pytest.fixture
def core(tmp_path: Path, key: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data", environ={"MVD_FILES_KEY_FILE": str(key)})
    # The things of the made-up host: "gone" is there for nobody.
    built.files.register(_host())
    yield built
    built.store.close()


def _someone(core: Core, name: str, *actions: str, kind: Kind = Kind.PERSON) -> Principal:
    who = core.identities.add(name, kind)
    for action in actions:
        core.permissions.grant(who, by=who, bootstrap=True, pattern=action)
    return who


@pytest.fixture
def anna(core: Core) -> Principal:
    return _someone(core, "anna", READ, WRITE)


@pytest.fixture
def bert(core: Core) -> Principal:
    return _someone(core, "bert", READ, WRITE)


def _add(core: Core, who: Principal, data: bytes = b"hello", name: str = "note.txt") -> str:
    with core.files.upload(who, name) as upload:
        upload.write(data)
        return str(upload.finish()["id"])


def _read(core: Core, who: Principal, file_id: str) -> bytes:
    return b"".join(core.files.open(who, file_id)[1])


def _age(core: Core, column: str, file_id: str, **ago: float) -> None:
    at = (datetime.now(UTC) - timedelta(**ago)).isoformat(timespec="microseconds")
    with core.store.transaction() as conn:
        conn.execute("DROP TRIGGER IF EXISTS file_fixed")
        conn.execute(f"UPDATE file SET {column} = ? WHERE id = ?", (at, file_id))


# -- drafts -----------------------------------------------------------------


def test_a_draft_is_there_for_its_uploader_only(
    core: Core, anna: Principal, bert: Principal
) -> None:
    file_id = _add(core, anna)
    assert _read(core, anna, file_id) == b"hello"
    with pytest.raises(FileNotFound) as refused:
        core.files.open(bert, file_id)
    with pytest.raises(FileNotFound) as unknown:
        core.files.open(bert, "f_" + "0" * 24)
    assert str(refused.value) == str(unknown.value)


def test_a_narrower_credential_does_not_see_the_persons_other_drafts(
    core: Core, anna: Principal
) -> None:
    file_id = _add(core, anna)
    narrowed = replace(anna, restriction=Restriction(("docs.*",)))
    acting = replace(anna, restriction=Restriction(("*",)), via="agent:one instruction=x")
    for who in (narrowed, acting):
        with pytest.raises(FileNotFound):
            core.files.open(who, file_id)
        with pytest.raises(FileNotFound):
            core.files.attach(who, [file_id], "thing", "open")
        with pytest.raises(FileNotFound):
            core.files.remove(who, file_id, core.perform)


def test_uploading_needs_the_right_to_add_somewhere(core: Core) -> None:
    reader = _someone(core, "reader", READ)  # writes in its conversations, as everybody
    with pytest.raises(PermissionError):
        core.files.upload(reader, "x")


def test_a_draft_ends_after_a_day(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    _age(core, "created_at", file_id, hours=24, seconds=1)
    with pytest.raises(FileNotFound):
        core.files.open(anna, file_id)
    with pytest.raises(FileNotFound):
        core.files.attach(anna, [file_id], "thing", "open")
    core.files.sweep()
    assert len(core.files.contents.names()) == 1  # an upload just attached is never swept
    _age(core, "created_at", file_id, hours=26)
    core.files.sweep()
    assert core.files.contents.names() == set()


def test_an_upload_that_stops_leaves_nothing(core: Core, anna: Principal) -> None:
    with pytest.raises(RuntimeError), core.files.upload(anna, "x") as upload:  # noqa: PT012
        upload.write(b"half")
        raise RuntimeError
    assert list(core.files.contents.directory.iterdir()) == []


# -- attaching ----------------------------------------------------------------


def test_an_attached_file_follows_the_right_on_its_thing(
    core: Core, anna: Principal, bert: Principal
) -> None:
    file_id = _add(core, anna)
    core.files.attach(anna, [file_id], "thing", "open")
    assert _read(core, bert, file_id) == b"hello"
    stranger = _someone(core, "stranger")
    with pytest.raises(FileNotFound):
        core.files.open(stranger, file_id)
    # The uploader too, once the right is gone.
    for grant in core.permissions.grants(anna):
        core.permissions.revoke(grant.id)
    with pytest.raises(FileNotFound):
        core.files.open(anna, file_id)


def test_a_file_of_a_thing_the_caller_cannot_see_is_not_there(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    core.files.attach(anna, [file_id], "thing", "gone")
    with pytest.raises(FileNotFound):
        core.files.open(anna, file_id)


def test_a_file_is_attached_once_and_only_by_its_uploader(
    core: Core, anna: Principal, bert: Principal
) -> None:
    file_id = _add(core, anna)
    with pytest.raises(FileNotFound):
        core.files.attach(bert, [file_id], "thing", "open")
    core.files.attach(anna, [file_id], "thing", "open")
    with pytest.raises(FileNotFound):
        core.files.attach(anna, [file_id], "thing", "other")


def test_attaching_joins_the_callers_transaction(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    with pytest.raises(RuntimeError), core.store.atomic():  # noqa: PT012
        core.files.attach(anna, [file_id], "thing", "open")
        raise RuntimeError
    assert core.files.of(anna, "thing", ["open"]) == {}
    core.files.attach(anna, [file_id], "thing", "open")


def test_all_files_are_attached_or_none(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    with pytest.raises(FileNotFound):
        core.files.attach(anna, [file_id, "f_" + "0" * 24], "thing", "open")
    assert core.files.of(anna, "thing", ["open"]) == {}


def test_the_database_keeps_a_file_as_it_was(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    core.files.attach(anna, [file_id], "thing", "open")
    for change in ("name = 'x'", "owner = 'x'", "host_ref = 'x'", "size = 1", "type = 'x'"):
        with pytest.raises(sqlite3.IntegrityError), core.store.transaction() as conn:
            conn.execute(f"UPDATE file SET {change}")


# -- limits -------------------------------------------------------------------


def _limit(core: Core, name: str, value: int) -> None:
    core.settings.save(f"core.files.{name}", value, "test")


def test_one_file_has_a_limit(core: Core, anna: Principal) -> None:
    _limit(core, "max_mb", 1)
    with pytest.raises(OverLimit) as over:
        _add(core, anna, bytes(1024 * 1024 + 1))
    assert over.value.code == "file"
    with pytest.raises(OverLimit):
        core.files.upload(anna, "x", declared=1024 * 1024 + 1)
    assert core.files.contents.names() == set()


def test_a_thing_holds_so_many_files(core: Core, anna: Principal) -> None:
    _limit(core, "per_thing", 2)
    ids = [_add(core, anna) for _ in range(3)]
    core.files.attach(anna, ids[:2], "thing", "open")
    with pytest.raises(OverLimit) as over:
        core.files.attach(anna, ids[2:], "thing", "open")
    assert over.value.code == "thing"


def test_each_person_and_the_whole_have_a_quota(
    core: Core, anna: Principal, bert: Principal
) -> None:
    _limit(core, "owner_mb", 1)
    first = _add(core, anna, bytes(700_000))
    with pytest.raises(OverLimit) as over:
        _add(core, anna, bytes(700_000))
    assert over.value.code == "owner"
    _add(core, bert, bytes(700_000))
    # A removed file counts until its contents are gone.
    core.files.attach(anna, [first], "thing", "open")
    core.files.remove(anna, first, core.perform)
    with pytest.raises(OverLimit):
        _add(core, anna, bytes(700_000))
    _limit(core, "owner_mb", 5)
    _limit(core, "total_mb", 1)
    with pytest.raises(OverLimit) as over:
        _add(core, anna, b"x")
    assert over.value.code == "total"


def test_uploads_stop_before_the_disk_is_full(
    core: Core, anna: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("mvd.core.files.free_share", lambda _: 0.09)
    with pytest.raises(OverLimit) as over:
        _add(core, anna)
    assert over.value.code == "disk"


def test_few_uploads_at_once(core: Core, anna: Principal, bert: Principal) -> None:
    with core.files.upload(anna, "1"), core.files.upload(anna, "2"):
        with pytest.raises(TooManyUploads):
            core.files.upload(anna, "3")
        _add(core, bert)
    _add(core, anna)


def test_few_drafts_at_once(core: Core, anna: Principal, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mvd.core.files.MAX_DRAFTS", 2)
    _add(core, anna)
    _add(core, anna)
    with pytest.raises(OverLimit) as over:
        _add(core, anna)
    assert over.value.code == "drafts"


# -- removing -----------------------------------------------------------------


def test_the_uploader_or_a_manager_removes_a_file(
    core: Core, anna: Principal, bert: Principal
) -> None:
    file_id = _add(core, anna)
    core.files.attach(anna, [file_id], "thing", "open")
    with pytest.raises(FileNotFound):
        core.files.remove(bert, file_id, core.perform)
    boss = _someone(core, "boss", READ, MANAGE)
    core.files.remove(boss, file_id, core.perform)
    with pytest.raises(FileNotFound):
        core.files.open(anna, file_id)
    shown = core.files.of(anna, "thing", ["open"])["open"]
    assert len(shown) == 1
    assert shown[0]["removed_by"] == "boss"
    assert shown[0]["removed_at"]
    assert "name" not in shown[0]
    assert "size" not in shown[0]


def test_removed_contents_stay_a_week_for_the_backup(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    core.files.attach(anna, [file_id], "thing", "open")
    core.files.remove(anna, file_id, core.perform)
    core.files.sweep()
    assert len(core.files.contents.names()) == 1
    _age(core, "removed_at", file_id, days=7, minutes=1)
    core.files.sweep()
    assert core.files.contents.names() == set()
    with core.store.reading() as conn:
        row = conn.execute("SELECT name, blob, wrapped FROM file").fetchone()
    assert tuple(row) == ("", None, None)
    assert core.files.of(anna, "thing", ["open"])["open"][0]["removed_by"] == "anna"


def test_a_removed_draft_is_gone_at_once(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna)
    core.files.remove(anna, file_id, core.perform)
    assert core.files.contents.names() == set()


def test_the_audit_holds_no_name_and_no_contents(core: Core, anna: Principal) -> None:
    file_id = _add(core, anna, b"synthetic contents", "a-private-name.txt")
    core.files.attach(anna, [file_id], "thing", "open")
    core.files.remove(anna, file_id, core.perform)
    with core.store.reading() as conn:
        lines = [" ".join(map(str, r)) for r in conn.execute("SELECT * FROM audit_log")]
    about = [line for line in lines if file_id in line]
    assert len(about) == 2
    assert "size=18" in about[0]
    assert not any("private-name" in line or "synthetic" in line for line in lines)


# -- names, types, key ----------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\temp\\a.txt", "a.txt"),
        ("a\x00b\nc\u202egnp.exe", "abcgnp.exe"),
        ("  .. ", "file"),
        ("", "file"),
        ("x" * 300 + ".png", "x" * 196 + ".png"),
        ("caf\u00e9 \u4e2d.txt", "caf\u00e9 \u4e2d.txt"),
        ("a\ud800b", "ab"),
    ],
)
def test_a_name_is_cleaned(given: str, kept: str) -> None:
    assert clean_name(given) == kept


def test_only_the_first_bytes_make_a_picture() -> None:
    assert recognise(PNG) == "image/png"
    assert recognise(b"\xff\xd8\xff\xe0" + bytes(12)) == "image/jpeg"
    assert recognise(b"GIF89a" + bytes(10)) == "image/gif"
    assert recognise(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    for other in (b"<svg xmlns=", b"<html>", b"%PDF-1.7", b"", b"RIFF\x00\x00\x00\x00WAVE"):
        assert recognise(other) == "application/octet-stream"


def test_without_a_key_files_are_off(tmp_path: Path) -> None:
    core = build_core(tmp_path / "bare", environ={})
    core.files.register(_host())
    anna = _someone(core, "anna", WRITE)
    assert not core.files.enabled
    assert core.files.status().state == "not_used"
    with pytest.raises(NotConfigured):
        core.files.upload(anna, "x")
    core.files.sweep()
    core.store.close()


def test_the_status_says_what_is_wrong_with_the_key(core: Core, anna: Principal, key: Path) -> None:
    assert core.files.status().state == "works"
    _add(core, anna)
    key.write_bytes(bytes(32))
    status = core.files.status()
    assert (status.state, status.reason) == ("problem", "settings.status.files.other_key")
    key.write_bytes(b"short")
    assert core.files.status().reason == "settings.status.files.bad_key"
    key.write_bytes(bytes(32))
    key.chmod(0o644)
    assert core.files.status().reason == "settings.status.files.bad_key"
    assert not core.files.enabled


# -- the check --------------------------------------------------------------------


def _check(core: Core, decrypt: int | None = None) -> dict[str, int]:
    with core.store.reading() as conn:
        return check_files(conn, core.files.contents, decrypt=decrypt)


def test_the_check_compares_the_database_with_the_disk(core: Core, anna: Principal) -> None:
    ids = [_add(core, anna, bytes([n]) * 50) for n in range(4)]
    core.files.attach(anna, ids[:3], "thing", "open")
    clean = _check(core, 10)
    assert clean["files"] == 4
    assert clean["decrypted"] == 4
    assert clean["problems"] == 0
    with core.store.reading() as conn:
        blobs = {str(r[0]): str(r[1]) for r in conn.execute("SELECT id, blob FROM file")}
    disk = core.files.contents.directory
    (disk / blobs[ids[0]]).unlink()  # attached and gone: a problem
    (disk / blobs[ids[3]]).unlink()  # a draft that is gone: not one
    (disk / blobs[ids[1]]).write_bytes(b"cut")
    raw = bytearray((disk / blobs[ids[2]]).read_bytes())
    raw[9] ^= 1
    (disk / blobs[ids[2]]).write_bytes(bytes(raw))
    (disk / ("0" * 32)).write_bytes(b"nobody names me")
    found = _check(core, 10)
    assert (found["missing"], found["wrong_size"], found["damaged"]) == (1, 1, 1)
    assert found["unnamed"] == 1
    assert found["problems"] == 3
    assert (disk / ("0" * 32)).exists()  # reported, never removed


def test_the_check_needs_a_key_only_to_read_contents(
    core: Core, anna: Principal, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    core.files.attach(anna, [_add(core, anna)], "thing", "a")
    monkeypatch.setenv("MVD_FILES_KEY_FILE", str(tmp_path / "not-there"))
    data = core.store.path.parent
    assert files_check(data, decrypt=0)["problems"] == 0
    with pytest.raises(NotConfigured):
        files_check(data, decrypt=1)


def test_a_file_that_goes_away_during_the_check_is_missing(
    core: Core, anna: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    core.files.attach(anna, [_add(core, anna)], "thing", "a")
    names = core.files.contents.names()
    for blob in names:
        core.files.contents.remove(blob)
    monkeypatch.setattr(FileStore, "names", lambda _: names)
    assert _check(core)["missing"] == 1


def test_a_draft_whose_contents_are_gone_is_not_attached(core: Core, anna: Principal) -> None:
    """After a restore: the draft was dropped between the two copies."""
    made = _add(core, anna)
    for blob in core.files.contents.names():
        core.files.contents.remove(blob)
    with pytest.raises(FileNotFound):
        core.files.attach(anna, [made], "thing", "a")


def test_the_rights_are_asked_once_per_thing(
    core: Core, anna: Principal, monkeypatch: pytest.MonkeyPatch
) -> None:
    core.files.attach(anna, [_add(core, anna) for _ in range(5)], "thing", "a")
    asked: list[str] = []
    allowed = core.permissions.allowed

    def counted(who: Principal, action: str, scope: str) -> bool:
        asked.append(action)
        return allowed(who, action, scope)

    monkeypatch.setattr(core.permissions, "allowed", counted)
    assert len(core.files.of(anna, "thing", ["a"])["a"]) == 5
    assert len(asked) <= 2
