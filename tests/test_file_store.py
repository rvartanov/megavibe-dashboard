"""Encrypted file contents on disk (ADR 0020 section E). Synthetic data only."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from mvd.core.file_store import (
    PIECE,
    Damaged,
    FileStore,
    NoKey,
    TooLarge,
    Written,
    stored_size,
)
from mvd.core.paths import InsecurePathError

KEY = bytes(range(32))
FILE = "f_" + "a" * 24


@pytest.fixture
def store(tmp_path: Path) -> FileStore:
    return FileStore(tmp_path / "files", KEY)


def _put(store: FileStore, data: bytes, file_id: str = FILE, step: int = 700_001) -> Written:
    draft = store.begin(file_id, limit=len(data))
    for at in range(0, len(data), step):
        draft.write(data[at : at + step])
    return draft.finish()


def _get(store: FileStore, done: Written, file_id: str = FILE) -> bytes:
    return b"".join(store.read(file_id, done.blob, done.wrapped))


@pytest.mark.parametrize("size", [0, 1, PIECE - 1, PIECE, PIECE + 1, 2 * PIECE])
def test_contents_come_back_as_written(store: FileStore, size: int) -> None:
    data = os.urandom(size)
    done = _put(store, data)
    assert done.size == size
    assert _get(store, done) == data
    assert (store.directory / done.blob).stat().st_size == stored_size(size)


def test_without_a_master_key_files_can_only_be_listed_and_removed(
    store: FileStore, tmp_path: Path
) -> None:
    done = _put(store, b"one")
    bare = FileStore(tmp_path / "files", None)
    assert bare.names() == {done.blob}
    with pytest.raises(NoKey):
        _get(bare, done)
    with pytest.raises(NoKey):
        bare.begin(FILE, limit=1)
    bare.remove(done.blob)
    assert store.names() == set()


def test_the_file_on_disk_is_private_named_at_random_and_unreadable(
    store: FileStore, tmp_path: Path
) -> None:
    done = _put(store, b"a synthetic secret line " * 50)
    path = tmp_path / "files" / done.blob
    assert [p.name for p in (tmp_path / "files").iterdir()] == [done.blob]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert FILE[2:] not in done.blob
    assert b"synthetic" not in path.read_bytes()


def test_the_limit_counts_what_arrives_and_leaves_nothing_behind(
    store: FileStore, tmp_path: Path
) -> None:
    draft = store.begin(FILE, limit=10)
    draft.write(b"12345")
    with pytest.raises(TooLarge):
        draft.write(b"678901")
    draft.abort()
    assert list((tmp_path / "files").iterdir()) == []


def _pieces(raw: bytes) -> tuple[bytes, list[bytes]]:
    head, rest, size = raw[:5], raw[5:], PIECE + 16
    return head, [rest[i : i + size] for i in range(0, len(rest), size)]


@pytest.mark.parametrize("how", ["swap", "cut", "flip", "extra", "empty"])
def test_changed_contents_are_refused(store: FileStore, tmp_path: Path, how: str) -> None:
    done = _put(store, os.urandom(2 * PIECE + 5))
    path = tmp_path / "files" / done.blob
    head, pieces = _pieces(path.read_bytes())
    if how == "swap":
        pieces[0], pieces[1] = pieces[1], pieces[0]
    elif how == "cut":
        pieces.pop()
    elif how == "flip":
        pieces[1] = bytes([pieces[1][0] ^ 1]) + pieces[1][1:]
    elif how == "extra":
        pieces.append(pieces[-1])
    else:
        head, pieces = b"", []
    path.write_bytes(head + b"".join(pieces))
    with pytest.raises(Damaged):
        _get(store, done)


def test_a_file_key_opens_only_its_own_file(store: FileStore) -> None:
    other = "f_" + "b" * 24
    done = _put(store, b"one")
    with pytest.raises(Damaged):
        _get(store, done, other)


def test_another_master_key_opens_nothing(store: FileStore, tmp_path: Path) -> None:
    done = _put(store, b"one")
    wrong = FileStore(tmp_path / "files", bytes(32))
    with pytest.raises(Damaged):
        _get(wrong, done)
    assert store.opens(FILE, done.wrapped)
    assert not wrong.opens(FILE, done.wrapped)


def test_a_missing_file_is_damaged_and_a_name_is_never_a_path(store: FileStore) -> None:
    done = _put(store, b"one")
    with pytest.raises(Damaged):
        list(store.read(FILE, "0" * 32, done.wrapped))
    for name in ("../mvd.db", "", "x" * 32, "/etc/hostname"):
        with pytest.raises(ValueError, match="not a stored file name"):
            list(store.read(FILE, name, done.wrapped))
        with pytest.raises(ValueError, match="not a stored file name"):
            store.remove(name)


def test_a_link_in_place_of_a_file_is_not_followed(store: FileStore, tmp_path: Path) -> None:
    done = _put(store, b"one")
    path = tmp_path / "files" / done.blob
    path.rename(tmp_path / "elsewhere")
    path.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(Damaged):
        _get(store, done)


def test_remove_twice_is_fine(store: FileStore) -> None:
    done = _put(store, b"one")
    store.remove(done.blob)
    store.remove(done.blob)
    assert store.names() == set()


def test_only_old_unfinished_uploads_are_swept(store: FileStore, tmp_path: Path) -> None:
    done = _put(store, b"one")
    old, new = store.begin(FILE, limit=5), store.begin(FILE, limit=5)
    parts = sorted((tmp_path / "files").glob("*.part"))
    assert len(parts) == 2
    os.utime(tmp_path / "files" / f"{old.blob}.part", (1, 1))
    assert store.sweep_parts(older_than=3600) == 1
    assert store.names() == {done.blob}
    assert [p.name for p in (tmp_path / "files").glob("*.part")] == [f"{new.blob}.part"]
    old.abort()
    new.abort()


def test_a_directory_open_to_others_is_refused(tmp_path: Path) -> None:
    (tmp_path / "files").mkdir(mode=0o755)
    os.chmod(tmp_path / "files", 0o755)  # noqa: S103 - the point of the test
    with pytest.raises(InsecurePathError):
        FileStore(tmp_path / "files", KEY).begin(FILE, limit=1)


def test_the_master_key_is_exactly_32_bytes(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="exactly 32 bytes"):
        FileStore(tmp_path / "files", b"short")
