"""The audit chain detects a changed entry, a removed entry, a broken link and a cut tail."""

from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from mvd.core import audit
from mvd.core.audit import AuditChain, Checkpoint, verify_file
from mvd.core.storage import Store


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "state" / "gateway.db"


@pytest.fixture
def chain(db: Path) -> Iterator[AuditChain]:
    store = Store(db, [audit.SCHEMA])
    chain = AuditChain(store)
    for n in range(1, 6):
        chain.append("person:demo", "thing.label.set", f"thing:example-host-{n}", "ok")
    yield chain
    store.close()


def _tamper(db: Path, *statements: str) -> None:
    """Write to the file directly, as an attacker with file access would."""
    conn = sqlite3.connect(db)
    try:
        conn.execute("DROP TRIGGER audit_log_no_update")
        conn.execute("DROP TRIGGER audit_log_no_delete")
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _kinds(result: audit.VerifyResult) -> set[tuple[str, int]]:
    return {(p.kind, p.seq) for p in result.problems}


def test_an_intact_chain_verifies(chain: AuditChain, db: Path) -> None:
    head = chain.head()
    assert head.count == 5
    result = chain.verify([Checkpoint(3, chain.entries()[2].hash), head])
    assert result.ok
    assert result.head == head
    assert verify_file(db, [head]).ok


def test_an_empty_chain_verifies(tmp_path: Path) -> None:
    with Store(tmp_path / "empty.db", [audit.SCHEMA]) as store:
        chain = AuditChain(store)
        assert chain.head() == Checkpoint(0, audit.GENESIS)
        assert chain.verify([Checkpoint(0, audit.GENESIS)]).ok


def test_entries_link_to_each_other(chain: AuditChain) -> None:
    entries = chain.entries()
    assert entries[0].prev_hash == audit.GENESIS
    for before, after in itertools.pairwise(entries):
        assert after.prev_hash == before.hash
        assert after.seq == before.seq + 1


def test_the_table_refuses_update_and_delete(chain: AuditChain, db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE audit_log SET outcome = 'refused' WHERE seq = 2")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM audit_log WHERE seq = 2")
    finally:
        conn.close()


def test_a_changed_entry_is_detected(chain: AuditChain, db: Path) -> None:
    _tamper(db, "UPDATE audit_log SET outcome = 'refused' WHERE seq = 3")
    result = verify_file(db)
    assert not result.ok
    assert ("hash_mismatch", 3) in _kinds(result)


def test_a_changed_entry_with_a_recomputed_hash_breaks_the_link(
    chain: AuditChain, db: Path
) -> None:
    entry = chain.entries()[2]
    new_hash = audit.entry_hash(
        entry.seq, entry.time, entry.actor, entry.action, entry.target, "refused", entry.prev_hash
    )
    _tamper(db, f"UPDATE audit_log SET outcome = 'refused', hash = '{new_hash}' WHERE seq = 3")
    assert ("broken_link", 4) in _kinds(verify_file(db))


def test_a_removed_entry_is_detected(chain: AuditChain, db: Path) -> None:
    _tamper(db, "DELETE FROM audit_log WHERE seq = 2")
    kinds = _kinds(verify_file(db))
    assert ("missing_entry", 2) in kinds
    assert ("broken_link", 3) in kinds


def test_a_removed_entry_with_renumbering_is_detected(chain: AuditChain, db: Path) -> None:
    _tamper(
        db,
        "DELETE FROM audit_log WHERE seq = 2",
        "UPDATE audit_log SET seq = seq - 1 WHERE seq > 2",
    )
    kinds = _kinds(verify_file(db))
    assert ("hash_mismatch", 2) in kinds


def test_a_broken_link_is_detected(chain: AuditChain, db: Path) -> None:
    entry = chain.entries()[3]
    forged_prev = "f" * 64
    forged_hash = audit.entry_hash(
        entry.seq, entry.time, entry.actor, entry.action, entry.target, entry.outcome, forged_prev
    )
    _tamper(
        db,
        f"UPDATE audit_log SET prev_hash = '{forged_prev}', hash = '{forged_hash}' WHERE seq = 4",
    )
    kinds = _kinds(verify_file(db))
    assert ("broken_link", 4) in kinds
    assert ("broken_link", 5) in kinds


def test_a_cut_tail_is_found_only_with_a_checkpoint(chain: AuditChain, db: Path) -> None:
    head = chain.head()
    _tamper(db, "DELETE FROM audit_log WHERE seq >= 4")
    assert verify_file(db).ok, "without a checkpoint a cut tail looks like a shorter chain"
    result = verify_file(db, [head])
    assert ("truncated", 5) in _kinds(result)


def test_a_chain_rewritten_whole_is_found_with_a_checkpoint(tmp_path: Path) -> None:
    db = tmp_path / "gateway.db"
    with Store(db, [audit.SCHEMA]) as store:
        chain = AuditChain(store)
        for n in range(3):
            chain.append("person:demo", "thing.label.set", f"thing:{n}", "ok")
        checkpoint = chain.head()
    db.unlink()
    for side in tmp_path.glob("gateway.db-*"):
        side.unlink()
    with Store(db, [audit.SCHEMA]) as store:
        chain = AuditChain(store)
        for n in range(4):
            chain.append("person:demo", "thing.label.set", f"forged:{n}", "ok")
        assert chain.verify().ok
        assert ("checkpoint_mismatch", 3) in _kinds(chain.verify([checkpoint]))


def test_checkpoint_json_round_trip() -> None:
    cp = Checkpoint(4, "a" * 64)
    assert Checkpoint.from_json(cp.to_json()) == cp
    for bad in ({"count": -1, "digest": "a" * 64}, {"count": 1}, {"count": 1, "digest": "xyz"}):
        with pytest.raises(ValueError, match="checkpoint"):
            Checkpoint.from_json(bad)


def test_empty_fields_are_refused(chain: AuditChain) -> None:
    with pytest.raises(ValueError, match="actor"):
        chain.append("", "thing.label.set", "thing:x", "ok")


def test_reordered_entries_are_detected(chain: AuditChain, db: Path) -> None:
    """Entries 2 and 3 swap places: each keeps its own fields under the other seq."""
    two, three = chain.entries()[1:3]

    def as_seq(seq: int, e: audit.Entry) -> str:
        return (
            f"INSERT INTO audit_log VALUES ({seq}, '{e.time}', '{e.actor}', '{e.action}', "
            f"'{e.target}', '{e.outcome}', '{e.prev_hash}', '{e.hash}')"
        )

    _tamper(
        db,
        "DELETE FROM audit_log WHERE seq IN (2, 3)",
        as_seq(2, three),
        as_seq(3, two),
    )
    kinds = _kinds(verify_file(db))
    assert ("hash_mismatch", 2) in kinds
    assert ("hash_mismatch", 3) in kinds
    assert ("broken_link", 2) in kinds
