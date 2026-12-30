"""The daily copy of the wiki for readers without an MVD account (ADR 0013 decision 11).

``mvd docs export --data DIR --out OUT [--no-values]`` renders the wiki to plain files in the
layout of the hub's handbook export, so the daily Git copy keeps its file names:

- ``<path>.md``: the current text of every page, at its path (``services/backups.md``);
- ``registers/<name>.md`` and ``registers/<name>.json``: every register's entries in use, as a
  Markdown table and as JSON, a principal shown by name;
- ``hub-log.md``: every decision and the last 500 lines of the log, newest first;
- ``README.md``: what the directory is, unless the wiki has a page ``readme``: that page is
  then the directory's readme and keeps its own file (``readme.md``, as in the hub's copy);
- ``.mvd-export.json``: the files this export wrote, so the next one removes only its own.

With values (the default) a ``{{placeholder}}`` is filled from the wiki's values, except a
value that looks private (an IP address, a tailnet name, an e-mail address): its placeholder
stays and is counted. With ``with_values=False`` every placeholder stays, for a copy that
leaves the machine. The files hold no timestamps and come in a fixed order, so a commit of
the directory shows a difference only when the wiki changed. Each file is written next to its
final name and renamed into place; a file of a page or register that is gone is removed, and
a file MVD did not write is never touched. One audit entry holds counts only.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable, Iterable
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

from mvd.core import i18n
from mvd.core.context import Core
from mvd.docs.log import Log
from mvd.docs.pages import Pages
from mvd.docs.privacy import findings
from mvd.docs.registers import Registers
from mvd.docs.values import Values

ACTOR = "operator:cli"
AUDIT_ACTION = "docs.export"
MANIFEST = ".mvd-export.json"
README = "README.md"
LOG_FILE = "hub-log.md"
REGISTERS_DIR = "registers"
RECENT_LOG = 500
PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.-]{1,64})\s*\}\}")
_SUFFIXES = (".md", ".json")


class ExportProblem(ValueError):
    """The wiki cannot be written out as asked; nothing was written."""


class Filler:
    """Fills placeholders from the values it may show, and counts what it left."""

    def __init__(self, values: dict[str, str] | None) -> None:
        self._values: dict[str, str] = {}
        self._private: set[str] = set()
        for key, value in (values or {}).items():
            if findings(value):
                self._private.add(key)
            else:
                self._values[key] = value
        self.active = values is not None
        self.filled: set[str] = set()
        self.withheld: set[str] = set()
        self.missing: set[str] = set()

    def __call__(self, text: str) -> str:
        if not self.active:
            return text

        def sub(match: re.Match[str]) -> str:
            key = match.group(1)
            if key in self._values:
                self.filled.add(key)
                return self._values[key]
            (self.withheld if key in self._private else self.missing).add(key)
            return match.group(0)

        return PLACEHOLDER.sub(sub, text)


def _text(body: str) -> str:
    """Unix newlines and one newline at the end, so a reader's diff stays quiet."""
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    return body.rstrip("\n") + "\n"


def _cell(value: Any) -> str:
    if isinstance(value, list):
        value = ", ".join(str(x) for x in value)
    return str(value if value is not None else "").replace("|", "\\|").replace("\n", " ")


def _fill_data(value: Any, fill: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return fill(value)
    if isinstance(value, list):
        return [_fill_data(x, fill) for x in value]
    return value


def _day(iso: str) -> str:
    try:
        return date.fromisoformat(iso[:10]).strftime("%d-%m-%Y")
    except ValueError:
        return iso


def _registers(core: Core, fill: Filler, files: dict[str, str]) -> int:
    registers = Registers(core.store)
    names = {p.id: p.name for p in core.identities.all(removed=True)}
    listed = registers.registers()
    for summary in listed:
        name = str(summary["name"])
        register = registers.register(name)
        fields = [str(f["name"]) for f in register.fields]
        people = {
            str(f["name"]) for f in register.fields if "participant" in (f.get("type"), f.get("of"))
        }
        rows: list[dict[str, Any]] = []
        for entry in registers.entries(name):
            data: dict[str, Any] = {}
            for key, value in entry.data.items():
                if key in people:
                    value = (
                        [names.get(x, x) for x in value]
                        if isinstance(value, list)
                        else names.get(value, value)
                    )
                data[key] = _fill_data(value, fill)
            # The entry's own key and version stay apart from its fields: a field may be
            # called "key" or "version" too.
            rows.append({"key": entry.key, "version": entry.version, "data": data})
        lines = [
            f"# {fill(register.title)}",
            "",
            fill(register.about),
            "",
            "| key | " + " | ".join(fields) + " |",
            "| --- |" + " --- |" * len(fields),
        ]
        lines += [
            "| " + " | ".join([_cell(r["key"]), *(_cell(r["data"].get(k)) for k in fields)]) + " |"
            for r in rows
        ]
        files[f"{REGISTERS_DIR}/{name}.md"] = "\n".join(lines) + "\n"
        files[f"{REGISTERS_DIR}/{name}.json"] = (
            json.dumps(rows, indent=2, ensure_ascii=False) + "\n"
        )
    return len(listed)


def _log(core: Core, fill: Filler, lang: str) -> tuple[str, int]:
    lines = Log(core.store).for_export(RECENT_LOG)
    out = [
        "# " + i18n.translate("docs.export.log_title", lang),
        "",
        i18n.translate("docs.export.log_about", lang, count=RECENT_LOG),
        "",
    ]
    out += [
        f"- {_day(x.day)} · {x.author_name} · {x.kind}{' · ' + x.page if x.page else ''}:"
        f" {fill(x.text)}"
        for x in lines
    ]
    return "\n".join(out) + "\n", len(lines)


def _readme(lang: str) -> str:
    def t(key: str) -> str:
        return i18n.translate(f"docs.export.readme_{key}", lang)

    return (
        f"# {t('title')}\n\n{t('about')}\n\n"
        f"- {t('pages')}\n- {t('registers')}\n- {t('log')}\n- {t('placeholders')}\n"
    )


def _write(path: Path, text: str) -> bool:
    """Write ``text`` to ``path`` when it differs; True when the file changed."""
    data = text.encode("utf-8")
    try:
        if path.read_bytes() == data:
            return False
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    # A fresh, exclusively created name next to the target: an existing file or link by
    # that name is never followed or truncated.
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as temporary:
            temporary.write(data)
        os.chmod(name, 0o640)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return True


def _listing(names: Iterable[str]) -> str:
    return json.dumps({"files": sorted(names)}, indent=2, ensure_ascii=False) + "\n"


def _ours(name: object) -> PurePosixPath | None:
    """A file named in an earlier manifest, when it is one this export could have written."""
    if not isinstance(name, str) or "\\" in name:
        return None
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or path.suffix not in _SUFFIXES:
        return None
    if path.name.startswith(".") or not path.parts:
        return None
    return path


def _remove_stale(out: Path, before: list[object], keep: set[str]) -> int:
    removed = 0
    for name in before:
        relative = _ours(name)
        if relative is None or str(relative) in keep:
            continue
        path = out.joinpath(*relative.parts)
        if not path.resolve().is_relative_to(out.resolve()):
            continue
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed += 1
            # Folders the export made for nested pages go when they are empty.
            parent = path.parent
            while parent != out and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
    return removed


def render(
    core: Core, *, with_values: bool = True, lang: str = i18n.DEFAULT_LANGUAGE
) -> tuple[dict[str, str], dict[str, int]]:
    """The files of the copy (relative path to text) and their counts; writes nothing."""
    values = {v.key: v.value for v in Values(core.store).values() if v.value is not None}
    fill = Filler(values if with_values else None)
    files: dict[str, str] = {}
    registers = _registers(core, fill, files)
    files[LOG_FILE], log_lines = _log(core, fill, lang)
    pages = Pages(core.store)
    listed = pages.pages()
    # The hub's handbook had its own page ``readme``; it is the readme of the copy then.
    if not any(f"{page.path}.md".casefold() == README.casefold() for page in listed):
        files[README] = _readme(lang)
    taken = {name.casefold() for name in (*files, MANIFEST)}
    clashes = 0
    for page in listed:
        name = f"{page.path}.md"
        if name.casefold() in taken:
            clashes += 1
            continue
        files[name] = fill(_text(pages.version(page.path).body))
    if clashes:
        raise ExportProblem(
            f"{clashes} pages have the name of a file the export writes (hub-log or a"
            " register's file); rename them first"
        )
    counts = {
        "pages": len(listed),
        "registers": registers,
        "log": log_lines,
        "filled": len(fill.filled),
        "withheld": len(fill.withheld),
        "missing": len(fill.missing),
    }
    return dict(sorted(files.items())), counts


def export(
    core: Core, out: Path, *, with_values: bool = True, lang: str = i18n.DEFAULT_LANGUAGE
) -> dict[str, int]:
    """Write the copy into ``out``; answers counts only, and audits them."""
    outcome = "failed"
    changed = removed = 0
    counts = dict.fromkeys(("pages", "registers", "log", "filled", "withheld", "missing"), 0)
    try:
        files, counts = render(core, with_values=with_values, lang=lang)
        manifest = out / MANIFEST
        try:
            before = json.loads(manifest.read_text(encoding="utf-8")).get("files", [])
            if not isinstance(before, list):
                before = []
        except (FileNotFoundError, ValueError, AttributeError):
            before = []
        # Every file lands inside the directory: no folder on the way may lead out of it,
        # and no target may be a link. Checked for all before writing any.
        root = out.resolve()
        outside = [
            name
            for name in [*files, MANIFEST]
            if (target := out.joinpath(*PurePosixPath(name).parts)).is_symlink()
            or not target.parent.resolve().is_relative_to(root)
        ]
        if outside:
            raise ExportProblem(
                f"{len(outside)} files would be written through a link or outside the"
                " directory; remove the link first"
            )
        # A file MVD did not write is never replaced: check them all before writing any.
        ours = {str(name) for name in before}
        foreign = [
            name
            for name, text in files.items()
            if name not in ours
            and (target := out.joinpath(*PurePosixPath(name).parts)).exists()
            and (not target.is_file() or target.read_bytes() != text.encode("utf-8"))
        ]
        if foreign:
            raise ExportProblem(
                f"{len(foreign)} files in the directory were not written by an earlier export"
                " and would be replaced; move them away first"
            )
        out.mkdir(parents=True, exist_ok=True)
        # First the list with the new names in it: an export that stops halfway (a full disk)
        # leaves files that the next one knows as its own.
        listed = _write(manifest, _listing(ours | set(files))) if set(files) - ours else False
        for name, text in files.items():
            changed += _write(out.joinpath(*PurePosixPath(name).parts), text)
        removed = _remove_stale(out, before, set(files))
        changed += _write(manifest, _listing(files)) or listed
        outcome = "ok"
    finally:
        core.audit.append(
            ACTOR,
            AUDIT_ACTION,
            f"wiki pages={counts['pages']} registers={counts['registers']}"
            f" log={counts['log']} values={'on' if with_values else 'off'}"
            f" filled={counts['filled']} withheld={counts['withheld']}"
            f" missing={counts['missing']} changed={changed} removed={removed}",
            outcome,
        )
    return {**counts, "changed": changed, "removed": removed}
