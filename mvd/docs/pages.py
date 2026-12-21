"""Wiki pages with versions that are kept forever (ADR 0013 decision 10).

Every save adds a version: who (principal and audit actor), when, why (``reason``) and where
the change comes from (``source``). Restoring an old version adds a new version with the old
text, so nothing is ever lost; the database refuses to change or delete a version. A save
names the version it builds on; if the page moved on meanwhile, the save is refused, so
nobody overwrites another's work unseen.

A page has an owner: the principal who answers for it. The owner is a label, not a right:
who may change a page comes from grants on ``docs.page.write`` only (scope ``page:<path>``,
which covers the pages under it too).

This module holds no permission logic: the routes and tools call :meth:`Core.perform`.
Rewritten from the hub's handbook onto ``mvd.core``.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass

from mvd.core.identity import Principal
from mvd.core.storage import Migration, Schema, Store, utc_now
from mvd.docs.privacy import findings

PAGE_READ = "docs.page.read"
PAGE_WRITE = "docs.page.write"
PAGE_META = "docs.page.meta"
SCOPE_PREFIX = "page:"

MAX_BODY = 200_000
MAX_NOTE = 500  # reason and source
MAX_TITLE = 200
MAX_PATH = 200
SEARCH_LIMIT = 50
SNIPPET = 60  # characters on each side of the first hit

PATH = re.compile(r"[a-z0-9][a-z0-9-]*(?:/[a-z0-9][a-z0-9-]*){0,5}")
_HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)

SCHEMA = Schema(
    "docs",
    (
        Migration(
            1,
            "wiki pages and their versions",
            (
                """CREATE TABLE docs_page (
                    path       TEXT PRIMARY KEY,
                    version    INTEGER NOT NULL,
                    owner      TEXT REFERENCES principal(id),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                ) STRICT""",
                """CREATE TABLE docs_version (
                    path          TEXT NOT NULL REFERENCES docs_page(path),
                    version       INTEGER NOT NULL,
                    title         TEXT NOT NULL,
                    body          TEXT NOT NULL,
                    reason        TEXT NOT NULL DEFAULT '',
                    source        TEXT NOT NULL DEFAULT '',
                    author        TEXT NOT NULL REFERENCES principal(id),
                    actor         TEXT NOT NULL,
                    restored_from INTEGER,
                    created_at    TEXT NOT NULL,
                    PRIMARY KEY (path, version)
                ) STRICT""",
                # Versions are kept forever, and so are the pages they belong to.
                "CREATE TRIGGER docs_version_fixed BEFORE UPDATE ON docs_version"
                " BEGIN SELECT RAISE(ABORT, 'a version is never changed'); END",
                "CREATE TRIGGER docs_version_kept BEFORE DELETE ON docs_version"
                " BEGIN SELECT RAISE(ABORT, 'a version is never deleted'); END",
                "CREATE TRIGGER docs_page_kept BEFORE DELETE ON docs_page"
                " BEGIN SELECT RAISE(ABORT, 'a page is never deleted'); END",
            ),
        ),
    ),
)


class PageError(ValueError):
    """A request about a page that cannot be done as asked. ``code`` names the reason for
    the interface (``docs.invalid.<code>`` in the catalogues); the message is for agents."""

    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


class PageNotFound(LookupError):
    """No such page or version."""


class Conflict(Exception):
    """The page moved on since the version the change builds on."""


@dataclass(frozen=True)
class Version:
    path: str
    version: int
    title: str
    body: str
    reason: str
    source: str
    author: str
    author_name: str
    actor: str
    restored_from: int | None
    created_at: str

    def to_json(self, *, body: bool = True) -> dict[str, object]:
        out: dict[str, object] = {
            "path": self.path,
            "version": self.version,
            "title": self.title,
            "reason": self.reason,
            "source": self.source,
            "author": self.author,
            "author_name": self.author_name,
            "actor": self.actor,
            "restored_from": self.restored_from,
            "created_at": self.created_at,
        }
        if body:
            out["body"] = self.body
        else:
            out["size"] = len(self.body)
        return out


@dataclass(frozen=True)
class Page:
    path: str
    title: str
    version: int
    owner: str | None
    owner_name: str | None
    created_at: str
    updated_at: str
    updated_by: str

    def to_json(self) -> dict[str, object]:
        return {
            "path": self.path,
            "title": self.title,
            "version": self.version,
            "owner": self.owner,
            "owner_name": self.owner_name,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "updated_by": self.updated_by,
        }


def check_path(path: object) -> str:
    """Lower-case words joined by ``-``, folders joined by ``/``, at most 6 deep."""
    if not isinstance(path, str) or len(path) > MAX_PATH or not PATH.fullmatch(path):
        raise PageError(
            "a page path is lower-case words with '-' and '/', like services/hub", "path"
        )
    return path


def scope(path: str) -> str:
    """The permission scope of a page; a grant on a folder covers the pages under it."""
    return SCOPE_PREFIX + check_path(path)


def clean(text: object, limit: int, field: str) -> str:
    """Text without control characters (newlines and tabs stay), at most ``limit`` long."""
    if not isinstance(text, str):
        raise PageError(f"{field} must be text", "not_text")
    text = text.replace("\r\n", "\n")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    if len(text) > limit:
        raise PageError(f"{field} is at most {limit} characters", "too_long")
    return text


def title_of(path: str, body: str) -> str:
    """The first ``# heading`` of the body, otherwise the last part of the path."""
    match = _HEADING.search(body)
    return (match.group(1) if match else path.rsplit("/", 1)[-1])[:MAX_TITLE]


def check_text(body: object, reason: object = "", source: object = "") -> tuple[str, str, str]:
    """A page text and its notes, cleaned; refuses an empty text and private data."""
    body = clean(body, MAX_BODY, "body")
    reason = clean(reason, MAX_NOTE, "reason").strip()
    source = clean(source, MAX_NOTE, "source").strip()
    if not body.strip():
        raise PageError("a page needs text", "empty")
    found = findings(body) + findings(reason) + findings(source)
    if found:
        raise PageError(
            "the text seems to hold "
            + ", ".join(sorted(set(found)))
            + "; write a placeholder like {{name}} instead",
            "private",
        )
    return body, reason, source


_VERSION_SELECT = """SELECT v.path, v.version, v.title, v.body, v.reason, v.source, v.author,
        p.name, v.actor, v.restored_from, v.created_at
    FROM docs_version v JOIN principal p ON p.id = v.author"""

_PAGE_SELECT = """SELECT d.path, v.title, d.version, d.owner, o.name, d.created_at,
        d.updated_at, a.name
    FROM docs_page d
    JOIN docs_version v ON v.path = d.path AND v.version = d.version
    JOIN principal a ON a.id = v.author
    LEFT JOIN principal o ON o.id = d.owner"""


def _version(row: sqlite3.Row | tuple[object, ...]) -> Version:
    return Version(
        path=str(row[0]),
        version=int(str(row[1])),
        title=str(row[2]),
        body=str(row[3]),
        reason=str(row[4]),
        source=str(row[5]),
        author=str(row[6]),
        author_name=str(row[7]),
        actor=str(row[8]),
        restored_from=None if row[9] is None else int(str(row[9])),
        created_at=str(row[10]),
    )


def _page(row: sqlite3.Row | tuple[object, ...]) -> Page:
    return Page(
        path=str(row[0]),
        title=str(row[1]),
        version=int(str(row[2])),
        owner=None if row[3] is None else str(row[3]),
        owner_name=None if row[4] is None else str(row[4]),
        created_at=str(row[5]),
        updated_at=str(row[6]),
        updated_by=str(row[7]),
    )


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _snippet(body: str, words: list[str]) -> str:
    lower = body.lower()
    hits = [i for i in (lower.find(w.lower()) for w in words) if i >= 0]
    if not hits:
        return body[: 2 * SNIPPET].strip()
    start = max(0, min(hits) - SNIPPET)
    text = " ".join(body[start : min(hits) + SNIPPET].split())
    return ("… " if start else "") + text + (" …" if min(hits) + SNIPPET < len(body) else "")


class Pages:
    """Pages and versions in the core store."""

    def __init__(self, store: Store) -> None:
        self._store = store

    # -- reading ----------------------------------------------------------

    def pages(self, prefix: str = "") -> list[Page]:
        """Every page whose path starts with ``prefix``, by path."""
        with self._store.reading() as conn:
            rows = conn.execute(
                _PAGE_SELECT + " WHERE substr(d.path, 1, ?) = ? ORDER BY d.path",
                (len(prefix), prefix),
            ).fetchall()
        return [_page(r) for r in rows]

    def page(self, path: str) -> Page:
        check_path(path)
        with self._store.reading() as conn:
            row = conn.execute(_PAGE_SELECT + " WHERE d.path = ?", (path,)).fetchone()
        if row is None:
            raise PageNotFound("no such page")
        return _page(row)

    def version(self, path: str, version: int | None = None) -> Version:
        """One version of a page; the current one when ``version`` is None."""
        check_path(path)
        with self._store.reading() as conn:
            if version is None:
                row = conn.execute(
                    _VERSION_SELECT + " JOIN docs_page d ON d.path = v.path"
                    " AND d.version = v.version WHERE v.path = ?",
                    (path,),
                ).fetchone()
            else:
                row = conn.execute(
                    _VERSION_SELECT + " WHERE v.path = ? AND v.version = ?", (path, version)
                ).fetchone()
        if row is None:
            raise PageNotFound("no such page" if version is None else "no such version")
        return _version(row)

    def history(self, path: str) -> list[Version]:
        """Every version of a page, newest first."""
        check_path(path)
        with self._store.reading() as conn:
            rows = conn.execute(
                _VERSION_SELECT + " WHERE v.path = ? ORDER BY v.version DESC", (path,)
            ).fetchall()
        if not rows:
            raise PageNotFound("no such page")
        return [_version(r) for r in rows]

    def diff(self, path: str, old: int, new: int) -> str:
        """The changed lines between two versions, as a unified diff."""
        a, b = self.version(path, old), self.version(path, new)
        return "\n".join(
            difflib.unified_diff(
                a.body.splitlines(),
                b.body.splitlines(),
                fromfile=f"{path} v{old}",
                tofile=f"{path} v{new}",
                lineterm="",
            )
        )

    def search(self, text: str, limit: int = 20) -> list[dict[str, object]]:
        """Pages whose current title, path or text holds every word; title hits first."""
        words = re.findall(r"\w+", text or "")[:8]
        if not words:
            raise PageError("give one or more words", "no_words")
        where = " AND ".join(
            "(v.title LIKE ? ESCAPE '\\' OR v.body LIKE ? ESCAPE '\\' OR d.path LIKE ? ESCAPE '\\')"
            for _ in words
        )
        args: list[object] = [p for w in words for p in (_like(w),) * 3]
        first = _like(words[0])
        # Fixed text only; every word is a parameter.
        query = (
            "SELECT d.path, v.title, v.body, d.version FROM docs_page d"  # noqa: S608
            " JOIN docs_version v ON v.path = d.path AND v.version = d.version"
            f" WHERE {where}"
            " ORDER BY v.title LIKE ? ESCAPE '\\' DESC, d.path LIMIT ?"
        )
        with self._store.reading() as conn:
            rows = conn.execute(query, (*args, first, max(1, min(limit, SEARCH_LIMIT)))).fetchall()
        return [
            {
                "path": str(r[0]),
                "title": str(r[1]),
                "version": int(r[3]),
                "snippet": _snippet(str(r[2]), words),
            }
            for r in rows
        ]

    # -- writing ----------------------------------------------------------

    def write(
        self,
        who: Principal,
        path: str,
        body: str,
        base_version: int | None,
        *,
        reason: str = "",
        source: str = "",
        restored_from: int | None = None,
    ) -> Version:
        """Save a new version. ``base_version`` is the version the text builds on (None or 0
        for a new page); a page that moved on is a :class:`Conflict`."""
        check_path(path)
        body, reason, source = check_text(body, reason, source)
        now = utc_now()
        with self._store.unit() as conn:
            row = conn.execute("SELECT version FROM docs_page WHERE path = ?", (path,)).fetchone()
            current = int(row[0]) if row else 0
            if (base_version or 0) != current:
                raise Conflict(
                    f"the page is at version {current}, not {base_version or 0}; read it again"
                )
            if row is not None:
                last = conn.execute(
                    "SELECT body FROM docs_version WHERE path = ? AND version = ?",
                    (path, current),
                ).fetchone()
                if str(last[0]) == body:
                    raise PageError("nothing changed", "unchanged")
                conn.execute(
                    "UPDATE docs_page SET version = ?, updated_at = ? WHERE path = ?",
                    (current + 1, now, path),
                )
            else:
                # The one who starts a page answers for it until someone sets another owner.
                conn.execute(
                    "INSERT INTO docs_page (path, version, owner, created_at, updated_at)"
                    " VALUES (?, 1, ?, ?, ?)",
                    (path, who.id, now, now),
                )
            conn.execute(
                "INSERT INTO docs_version (path, version, title, body, reason, source, author,"
                " actor, restored_from, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path,
                    current + 1,
                    title_of(path, body),
                    body,
                    reason,
                    source,
                    who.id,
                    who.actor[:900],
                    restored_from,
                    now,
                ),
            )
        return self.version(path, current + 1)

    def restore(
        self,
        who: Principal,
        path: str,
        version: int,
        base_version: int,
        *,
        reason: str = "",
        source: str = "",
    ) -> Version:
        """Put an old version back, as a new version."""
        old = self.version(path, version)
        return self.write(
            who,
            path,
            old.body,
            base_version,
            reason=reason or f"restore version {version}",
            source=source,
            restored_from=version,
        )

    def set_owner(self, path: str, owner: Principal | None) -> Page:
        """Name the principal who answers for a page (None: nobody)."""
        check_path(path)
        with self._store.unit() as conn:
            done = conn.execute(
                "UPDATE docs_page SET owner = ? WHERE path = ?",
                (owner.id if owner else None, path),
            )
            if done.rowcount == 0:
                raise PageNotFound("no such page")
        return self.page(path)

    def count(self) -> int:
        with self._store.reading() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM docs_page").fetchone()[0])
