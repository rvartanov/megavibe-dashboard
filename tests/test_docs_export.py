"""The daily copy of the wiki to plain files (ADR 0013 decision 11). Synthetic data only."""

from __future__ import annotations

import errno
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from mvd.app import build_core
from mvd.cli import main
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.docs import export as export_module
from mvd.docs.export import MANIFEST, ExportProblem, export
from mvd.docs.log import Log
from mvd.docs.pages import Pages
from mvd.docs.registers import Registers
from mvd.docs.values import Values

# Built from parts so the repository holds no real-looking identifier.
DOC_IP = ".".join(["203", "0", "113", "7"])


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = build_core(tmp_path / "data")
    yield built
    built.store.close()


def keeper(core: Core) -> Principal:
    return core.identities.add("keeper-a", Kind.PERSON)


def fill_wiki(core: Core) -> Principal:
    who = keeper(core)
    pages = Pages(core.store)
    pages.write(who, "start", "# Start\n\nBackups are kept {{ retention }}.", 0)
    pages.write(who, "services/backups", "# Backups\n\nOn {{host}}, port {{port}}.\n", 0)
    pages.write(who, "services/mail/relay", "# Relay\r\n\nSee {{nowhere}}.\r\n", 0)
    values = Values(core.store)
    values.set(who, "retention", "30 days")
    values.set(who, "port", "8080")
    values.set(who, "host", DOC_IP)  # kept, but looks private: never filled in
    registers = Registers(core.store)
    registers.define(
        who,
        "components",
        "Components",
        [
            {"name": "purpose", "type": "text", "required": True},
            {"name": "owner", "type": "participant"},
        ],
        about="What runs, kept {{retention}}.",
    )
    registers.put(who, "components", "backup", {"purpose": "a | b", "owner": who.id}, 0)
    registers.put(who, "components", "old", {"purpose": "gone"}, 0, retired=True)
    log = Log(core.store)
    log.add(who, "note", "First note", day="2026-06-01")
    log.add(who, "decision", "Keep {{retention}}", page="start", day="2026-06-02")
    return who


def tree(out: Path) -> dict[str, bytes]:
    return {str(p.relative_to(out)): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}


def test_pages_registers_log_and_readme_in_the_hub_layout(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    out = tmp_path / "copy"
    done = export(core, out)
    assert sorted(tree(out)) == [
        MANIFEST,
        "README.md",
        "hub-log.md",
        "registers/components.json",
        "registers/components.md",
        "services/backups.md",
        "services/mail/relay.md",
        "start.md",
    ]
    assert done["pages"] == 3
    assert done["registers"] == 1
    assert done["log"] == 2
    assert (out / "start.md").read_text() == "# Start\n\nBackups are kept 30 days.\n"
    assert (out / "services/mail/relay.md").read_bytes() == b"# Relay\n\nSee {{nowhere}}.\n"
    table = (out / "registers/components.md").read_text()
    assert table == (
        "# Components\n\nWhat runs, kept 30 days.\n\n"
        "| key | purpose | owner |\n| --- | --- | --- |\n"
        "| backup | a \\| b | keeper-a |\n"
    )
    rows = json.loads((out / "registers/components.json").read_text())
    assert rows == [
        {"key": "backup", "version": 1, "data": {"purpose": "a | b", "owner": "keeper-a"}}
    ]
    log = (out / "hub-log.md").read_text().splitlines()
    assert log[0] == "# Log"
    assert log[-2:] == [
        "- 02-06-2026 · keeper-a · decision · start: Keep 30 days",
        "- 01-06-2026 · keeper-a · note: First note",
    ]
    assert "mvd docs export" in (out / "README.md").read_text()


def test_a_private_looking_value_is_never_filled_in(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    out = tmp_path / "copy"
    done = export(core, out)
    backups = (out / "services/backups.md").read_text()
    assert backups == "# Backups\n\nOn {{host}}, port 8080.\n"
    assert all(DOC_IP not in text.decode() for text in tree(out).values())
    assert (done["filled"], done["withheld"], done["missing"]) == (2, 1, 1)


def test_without_values_every_placeholder_stays(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    out = tmp_path / "copy"
    done = export(core, out, with_values=False)
    assert "{{ retention }}" in (out / "start.md").read_text()
    assert "{{port}}" in (out / "services/backups.md").read_text()
    assert "kept {{retention}}" in (out / "registers/components.md").read_text()
    assert "30 days" not in "".join(t.decode() for t in tree(out).values())
    assert (done["filled"], done["withheld"], done["missing"]) == (0, 0, 0)


def test_a_second_run_is_byte_identical_and_changes_nothing(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    out = tmp_path / "copy"
    export(core, out)
    before = tree(out)
    again = export(core, out)
    assert again["changed"] == 0
    assert again["removed"] == 0
    assert tree(out) == before
    # A fresh directory gets the very same bytes too.
    assert export(core, tmp_path / "fresh")["changed"] == len(before)
    assert tree(tmp_path / "fresh") == before


def test_a_page_that_is_gone_loses_its_file_and_others_are_left_alone(
    tmp_path: Path,
) -> None:
    out = tmp_path / "copy"
    first = build_core(tmp_path / "one")
    try:
        fill_wiki(first)
        export(first, out)
    finally:
        first.store.close()
    (out / "services" / "notes.txt").write_text("kept")
    (out / "mine.md").write_text("kept too")
    second = build_core(tmp_path / "two")
    try:
        who = keeper(second)
        Pages(second.store).write(who, "start", "# Start\n", 0)
        done = export(second, out)
    finally:
        second.store.close()
    # Two pages and the register's two files are gone; the empty folder too.
    assert done["removed"] == 4
    assert not (out / "services" / "backups.md").exists()
    assert not (out / "services" / "mail").exists()
    assert not (out / "registers").exists()
    assert (out / "services" / "notes.txt").read_text() == "kept"
    assert (out / "mine.md").read_text() == "kept too"
    assert json.loads((out / MANIFEST).read_text())["files"] == [
        "README.md",
        "hub-log.md",
        "start.md",
    ]


def test_a_manifest_never_removes_a_file_outside_the_copy(core: Core, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("stays")
    out = tmp_path / "copy"
    out.mkdir()
    (out / MANIFEST).write_text(json.dumps({"files": ["../outside.md", "/etc/x.md", ".a.md"]}))
    assert export(core, out)["removed"] == 0
    assert outside.read_text() == "stays"


def test_a_page_named_like_an_export_file_stops_the_export(core: Core, tmp_path: Path) -> None:
    who = keeper(core)
    Pages(core.store).write(who, "hub-log", "# Mine\n", 0)
    out = tmp_path / "copy"
    with pytest.raises(ExportProblem):
        export(core, out)
    assert not out.exists()
    last = core.audit.entries()[-1]
    assert (last.action, last.outcome) == ("docs.export", "failed")


def test_a_page_named_readme_is_the_readme_of_the_copy(core: Core, tmp_path: Path) -> None:
    who = keeper(core)
    Pages(core.store).write(who, "readme", "# Our handbook\n", 0)
    out = tmp_path / "copy"
    export(core, out, with_values=False)
    names = set(tree(out))
    assert "readme.md" in names
    assert "README.md" not in names
    assert (out / "readme.md").read_text() == "# Our handbook\n"


def test_one_audit_entry_with_counts_only(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    before = len(core.audit.entries())
    export(core, tmp_path / "copy")
    entries = core.audit.entries()[before:]
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.actor, entry.action, entry.outcome) == ("operator:cli", "docs.export", "ok")
    assert entry.target.startswith("wiki pages=3 registers=1 log=2 values=on")
    for text in ("30 days", "8080", DOC_IP, "keeper-a", "backups", "retention", "start"):
        assert text not in entry.target


def test_the_command_line_writes_the_copy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    built = build_core(data)
    try:
        fill_wiki(built)
    finally:
        built.store.close()
    out = tmp_path / "copy"
    assert main(["docs", "export", "--data", str(data), "--out", str(out), "--no-values"]) == 0
    printed = capsys.readouterr().out
    assert "3 pages" in printed
    assert "{{port}}" in (out / "services/backups.md").read_text()
    assert main(["docs", "export", "--data", str(data), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "1 values that look private, 1 without a value" in printed
    assert DOC_IP not in printed
    assert "port 8080" in (out / "services/backups.md").read_text()


def test_a_file_mvd_did_not_write_is_never_replaced(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    out = tmp_path / "copy"
    out.mkdir()
    (out / "README.md").write_text("my own notes")
    with pytest.raises(ExportProblem):
        export(core, out)
    assert (out / "README.md").read_text() == "my own notes"
    assert not (out / "start.md").exists()
    # Once it is moved away the export runs, and owns the file from then on.
    (out / "README.md").unlink()
    export(core, out)
    Pages(core.store).write(keeper_of(core), "start", "# Start again\n", 1)
    assert export(core, out)["changed"] >= 1


def keeper_of(core: Core) -> Principal:
    found = core.identities.by_name("keeper-a")
    assert found is not None
    return found


def test_a_field_called_key_or_version_keeps_the_entry_s_own(core: Core, tmp_path: Path) -> None:
    who = keeper(core)
    registers = Registers(core.store)
    fields = [{"name": "key", "type": "text"}, {"name": "version", "type": "text"}]
    registers.define(who, "odd", "Odd", fields)
    registers.put(who, "odd", "entry-a", {"key": "display", "version": "label"}, 0)
    out = tmp_path / "copy"
    export(core, out)
    rows = json.loads((out / "registers/odd.json").read_text())
    assert rows == [
        {"key": "entry-a", "version": 1, "data": {"key": "display", "version": "label"}}
    ]
    assert "| entry-a | display | label |" in (out / "registers/odd.md").read_text()


def test_a_link_in_the_directory_never_leads_a_write_outside(core: Core, tmp_path: Path) -> None:
    fill_wiki(core)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    out = tmp_path / "copy"
    out.mkdir()
    (out / "services").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ExportProblem):
        export(core, out)
    assert list(elsewhere.iterdir()) == []
    assert not (out / "start.md").exists()


def test_a_left_temporary_name_is_neither_followed_nor_truncated(
    core: Core, tmp_path: Path
) -> None:
    fill_wiki(core)
    victim = tmp_path / "victim.txt"
    victim.write_text("intact")
    out = tmp_path / "copy"
    out.mkdir()
    (out / ".README.md.tmp").symlink_to(victim)
    export(core, out)
    assert victim.read_text() == "intact"
    assert (out / ".README.md.tmp").is_symlink()
    assert not (out / "README.md").is_symlink()


def test_an_export_that_stopped_halfway_does_not_block_the_next(
    core: Core, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = fill_wiki(core)
    out = tmp_path / "out"
    real = export_module._write

    def full(path: Path, text: str) -> bool:
        if path.name == "start.md":
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, text)

    monkeypatch.setattr(export_module, "_write", full)
    with pytest.raises(OSError, match="No space"):
        export(core, out)
    monkeypatch.setattr(export_module, "_write", real)
    assert (out / "services" / "backups.md").exists()
    # The page changes before the next night: the half copy is still MVD's own.
    Pages(core.store).write(who, "services/backups", "# Backups\n\nMoved.\n", 1)
    export(core, out)
    assert "Moved." in (out / "services" / "backups.md").read_text()
    assert (out / "start.md").exists()
