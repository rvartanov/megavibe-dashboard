"""Files that belong to one thing in a domain: a message, a task (ADR 0020).

Core keeps the row and the encrypted contents (:mod:`mvd.core.file_store`); it knows no
messages or tasks. A domain registers a :class:`FileHost` for its kind of thing, which names
the right that reading, writing and managing that thing takes. Every read asks again, so
whoever loses the thing loses its files, and a refusal is always "no such file".

An upload is a **draft** that only the uploader, through the same kind of sign-in, can read.
The domain attaches it with :meth:`Files.attach` in the transaction that writes the message.
A row never changes, apart from being attached once and removed once. Contents are written
before the row that names them and stay a week after a removal, so a copy of the database
followed by a copy of the files is whole.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import unicodedata
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mvd.core.audit import AuditChain
from mvd.core.file_store import (
    KEY_BYTES,
    Damaged,
    Draft,
    FileStore,
    NoKey,
    TooLarge,
    Written,
    stored_size,
)
from mvd.core.identity import Principal
from mvd.core.paths import InsecurePathError
from mvd.core.permissions import Permissions
from mvd.core.secret_file import read_secret_file
from mvd.core.settings import Kind, Setting, Settings, TopicStatus
from mvd.core.storage import Migration, Schema, Store, utc_now

log = logging.getLogger(__name__)

ENV_KEY_FILE = "MVD_FILES_KEY_FILE"
ENV_CREDENTIALS = "CREDENTIALS_DIRECTORY"
CREDENTIAL = "files-master"
DIRECTORY = "files"

MB = 1024 * 1024
FILE_ID = re.compile(r"f_[0-9a-f]{24}")
MAX_NAME = 200
MAX_EXTENSION = 20
DOWNLOAD = "application/octet-stream"
IMAGES = ("image/png", "image/jpeg", "image/gif", "image/webp")

DRAFT_HOURS = 24
# The sweep waits longer than a draft lives, so it never meets one that is being attached.
DRAFT_SWEEP_HOURS = 25
KEEP_REMOVED_DAYS = 7
MAX_DRAFTS = 50
PART_SECONDS = 6 * 3600
MIN_FREE = 0.10
UPLOADS_EACH = 2
UPLOADS_ALL = 8

MAX_MB = "core.files.max_mb"
PER_THING = "core.files.per_thing"
OWNER_MB = "core.files.owner_mb"
TOTAL_MB = "core.files.total_mb"


def _limit(key: str, default: int, maximum: int) -> Setting:
    name = key.rsplit(".", 1)[1]
    return Setting(
        key,
        Kind.NUMBER,
        f"settings.files.{name}",
        "files",
        default=default,
        minimum=1,
        maximum=maximum,
        hint=f"settings.files.{name}.hint",
    )


SETTINGS = (
    _limit(MAX_MB, 25, 1024),
    _limit(PER_THING, 10, 50),
    _limit(OWNER_MB, 1024, 1024 * 1024),
    _limit(TOTAL_MB, 5 * 1024, 10 * 1024 * 1024),
)

SCHEMA = Schema(
    "core_files",
    (
        Migration(
            1,
            "files with a message or a task",
            (
                # ``acting`` is a digest of how the uploader was signed in (role, token
                # restriction, on whose behalf): a draft is for that same way only.
                """CREATE TABLE file (
                    id          TEXT PRIMARY KEY,
                    name        TEXT NOT NULL,
                    size        INTEGER NOT NULL CHECK (size >= 0),
                    type        TEXT NOT NULL,
                    blob        TEXT UNIQUE,
                    wrapped     BLOB,
                    owner       TEXT NOT NULL REFERENCES principal(id),
                    acting      TEXT NOT NULL,
                    created_at  TEXT NOT NULL,
                    host_kind   TEXT,
                    host_ref    TEXT,
                    attached_at TEXT,
                    removed_at  TEXT,
                    removed_by  TEXT REFERENCES principal(id),
                    CHECK ((host_kind IS NULL) = (host_ref IS NULL)),
                    CHECK ((host_kind IS NULL) = (attached_at IS NULL)),
                    -- Without a remover: MVD itself, when its time was over.
                    CHECK (removed_at IS NOT NULL OR removed_by IS NULL),
                    CHECK ((blob IS NULL) = (wrapped IS NULL)),
                    CHECK (blob IS NOT NULL OR removed_at IS NOT NULL)
                ) STRICT""",
                "CREATE INDEX file_by_host ON file (host_kind, host_ref)",
                "CREATE INDEX file_by_owner ON file (owner)",
                # A file is never changed: attached once, removed once, then emptied.
                """CREATE TRIGGER file_fixed BEFORE UPDATE ON file
                    WHEN NEW.id IS NOT OLD.id
                      OR NEW.size IS NOT OLD.size
                      OR NEW.type IS NOT OLD.type
                      OR NEW.owner IS NOT OLD.owner
                      OR NEW.acting IS NOT OLD.acting
                      OR NEW.created_at IS NOT OLD.created_at
                      OR (OLD.host_kind IS NOT NULL AND (NEW.host_kind IS NOT OLD.host_kind
                          OR NEW.host_ref IS NOT OLD.host_ref
                          OR NEW.attached_at IS NOT OLD.attached_at))
                      OR (OLD.removed_at IS NOT NULL AND (NEW.removed_at IS NOT OLD.removed_at
                          OR NEW.removed_by IS NOT OLD.removed_by))
                      OR (NEW.name IS NOT OLD.name AND NEW.blob IS NOT NULL)
                      OR (NEW.blob IS NOT OLD.blob AND NEW.blob IS NOT NULL)
                      OR (NEW.wrapped IS NOT OLD.wrapped AND NEW.wrapped IS NOT NULL)
                    BEGIN SELECT RAISE(ABORT, 'a file does not change'); END""",
            ),
        ),
    ),
)


class FileNotFound(LookupError):
    """No such file, or none the caller may know of: the two look the same."""

    def __init__(self) -> None:
        super().__init__("no such file")


class NotConfigured(Exception):
    """Files are switched off: there is no usable master key."""


class NotReadable(Exception):
    """The file is there but its contents are missing, damaged or of another key."""


class TooManyUploads(Exception):
    """The caller, or the server, has enough uploads running."""


class FileError(ValueError):
    """The request does not fit (a malformed list of files)."""


class OverLimit(Exception):
    """A limit is reached. ``code``: ``file``, ``thing``, ``owner``, ``total``, ``disk`` or
    ``drafts``; ``limit`` is the limit itself (MB, or a number of files)."""

    def __init__(self, code: str, limit: int = 0) -> None:
        text = {
            "file": f"a file is at most {limit} MB",
            "thing": f"at most {limit} files go with one message or task",
            "owner": f"your files take up the {limit} MB you may use",
            "total": f"all files together take up the {limit} MB set for them",
            "disk": "the disk of this server is almost full",
            "drafts": f"you have {limit} files that you did not send yet",
        }[code]
        super().__init__(text)
        self.code = code
        self.limit = limit


@dataclass(frozen=True)
class FileHost:
    """What a domain says about its kind of thing. ``add`` are the actions that attach a file
    (whoever may do one of them somewhere may upload); ``read``, ``write`` and ``manage`` the
    actions that reading a file, removing one's own and removing anybody's take. ``scope``
    finds the scope of a thing for a caller, or None when it is not there for them (it does
    not exist, or they are no member of the conversation). ``opened``, when given, checks and
    records each time that somebody opens a file (caller, file, ``perform``); what it gives
    back is called once they have all of it."""

    kind: str
    add: tuple[str, ...]
    read: str
    write: str
    manage: str
    scope: Callable[[Principal, str], str | None]
    opened: Callable[[Principal, File, Callable[..., Any]], Callable[[], None]] | None = None


class Contents(Iterator[bytes]):
    """The contents of a file in pieces. ``taken()`` says that the caller gave all of it on."""

    def __init__(self, pieces: Generator[bytes], taken: Callable[[], None] | None) -> None:
        self._pieces = pieces
        self._taken = taken

    def __next__(self) -> bytes:
        return next(self._pieces)

    def close(self) -> None:
        self._pieces.close()

    def taken(self) -> None:
        if self._taken is not None:
            self._taken()


@dataclass(frozen=True)
class File:
    id: str
    name: str
    size: int
    type: str
    owner: str
    acting: str
    created_at: str
    host_kind: str | None
    host_ref: str | None
    removed_at: str | None
    blob: str | None
    wrapped: bytes | None

    @property
    def is_image(self) -> bool:
        return self.type in IMAGES

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "size": self.size,
            "type": self.type,
            "image": self.is_image,
            "created_at": self.created_at,
        }


_SELECT = (
    "SELECT id, name, size, type, owner, acting, created_at, host_kind, host_ref, removed_at,"
    " blob, wrapped FROM file"
)


def _file(row: Sequence[Any]) -> File:
    return File(*row)


def clean_name(value: str) -> str:
    """A name that is safe to show and to save under: the last part of a path, without
    control, direction or other invisible characters, at most ``MAX_NAME`` long with its
    extension kept. A name with nothing left is ``file``."""
    last = re.split(r"[/\\]", value)[-1]
    last = "".join(c for c in last if unicodedata.category(c)[0] != "C")
    last = " ".join(last.split()).strip(" .")
    if len(last) > MAX_NAME:
        stem, dot, extension = last.rpartition(".")
        tail = dot + extension if stem and len(extension) <= MAX_EXTENSION else ""
        last = last[: MAX_NAME - len(tail)] + tail
    return last or "file"


def recognise(head: bytes) -> str:
    """The type by the first bytes: a picture that MVD shows, or a plain download. The name
    and what the sender says never count."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return DOWNLOAD


def check_ids(value: object) -> list[str]:
    """A list of file ids, each once."""
    if not isinstance(value, list | tuple) or not all(isinstance(i, str) for i in value):
        raise FileError("files is a list of file ids")
    if len(set(value)) != len(value):
        raise FileError("a file is named twice")
    if not all(FILE_ID.fullmatch(i) for i in value):
        raise FileNotFound
    return list(value)


def acting_as(who: Principal) -> str:
    """How ``who`` is signed in, as a digest: the role, the token's limits, and on whose
    behalf. A narrower credential of the same person is somebody else for a draft."""
    limit = who.restriction
    parts = [
        who.assignment,
        None if limit is None else [sorted(limit.patterns), limit.scope],
        who.via,
        None if who.standing is None else who.standing.order,
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


def free_share(path: Path) -> float:
    """The share of the disk under ``path`` that is still free."""
    usage = shutil.disk_usage(path)
    return usage.free / usage.total if usage.total else 0.0


def _ago(**amount: float) -> str:
    return (datetime.now(UTC) - timedelta(**amount)).isoformat(timespec="microseconds")


def key_from(environ: Mapping[str, str]) -> bytes | None:
    """The master key; None when none is set up. Raises :class:`NotConfigured` for one that
    cannot be used."""
    credentials = environ.get(ENV_CREDENTIALS)
    path = environ.get(ENV_KEY_FILE)
    if not path:
        if not credentials:
            return None
        path = str(Path(credentials) / CREDENTIAL)
        if not os.path.lexists(path):
            return None
    try:
        # One byte more, so that a file that is too long shows.
        limit = KEY_BYTES + 1
        master = read_secret_file(Path(path), credentials, limit=limit)
    except (OSError, InsecurePathError):
        raise NotConfigured("the key file cannot be read or is not private") from None
    if len(master) != KEY_BYTES:
        raise NotConfigured(f"the key file must hold exactly {KEY_BYTES} bytes")
    return master


class Upload:
    """One running upload; used with ``with``, so whatever is not finished is dropped."""

    def __init__(self, files: Files, who: Principal, name: str, draft: Draft) -> None:
        self._files = files
        self._who = who
        self._name = name
        self._draft = draft
        self._kept = False
        self._closed = False

    def __enter__(self) -> Upload:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Drop what was not finished and make room for another upload; once."""
        if self._closed:
            return
        self._closed = True
        try:
            if not self._kept:
                self._draft.abort()
        finally:
            self._files._give_back(self._who)

    def write(self, data: bytes) -> None:
        self._files._check_disk()
        try:
            self._draft.write(data)
        except TooLarge:
            raise OverLimit("file", self._files._number(MAX_MB)) from None

    def finish(self) -> dict[str, Any]:
        """Keep the file as a draft of its uploader."""
        done = self._files._keep(self._who, self._name, self._draft)
        self._kept = True
        return done


class Files:
    """The files of one MVD: rows in the core store, contents in ``<data>/files``."""

    def __init__(
        self,
        store: Store,
        directory: Path,
        permissions: Permissions,
        audit: AuditChain,
        settings: Settings,
    ) -> None:
        self._store = store
        self._directory = Path(directory)
        self._permissions = permissions
        self._audit = audit
        self._settings = settings
        self._hosts: dict[str, FileHost] = {}
        self._lock = threading.Lock()
        self._running: dict[str, int] = {}

    def register(self, host: FileHost) -> None:
        if host.kind in self._hosts:
            raise ValueError(f"two domains keep files of kind {host.kind}")
        self._hosts[host.kind] = host

    # -- the key ----------------------------------------------------------

    def _key(self) -> bytes | None:
        return key_from(self._settings.environ)

    @property
    def contents(self) -> FileStore:
        """The files on disk. Without a usable key they can be listed and removed only."""
        try:
            return FileStore(self._directory, self._key())
        except NotConfigured:
            return FileStore(self._directory, None)

    @property
    def enabled(self) -> bool:
        try:
            return self._key() is not None
        except NotConfigured:
            return False

    def status(self) -> TopicStatus:
        """The line on the Settings card: never a path or a name."""

        def problem(reason: str) -> TopicStatus:
            return TopicStatus("files", "problem", f"settings.status.files.{reason}")

        try:
            key = self._key()
        except NotConfigured:
            return problem("bad_key")
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, wrapped FROM file WHERE wrapped IS NOT NULL"
                " ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
        if key is None:
            if row is not None:
                return problem("no_key")
            return TopicStatus("files", "not_used", "settings.status.files.none")
        if row is not None and not FileStore(self._directory, key).opens(str(row[0]), row[1]):
            return problem("other_key")
        used, count = self._used()
        values = {"files": str(count), "mb": str(-(-used // MB))}
        return TopicStatus("files", "works", "settings.status.files.ready", values=values)

    # -- limits -----------------------------------------------------------

    def _number(self, key: str) -> int:
        return int(self._settings.value(key))

    def limits(self) -> dict[str, int]:
        """What the pages need to know before an upload."""
        return {"max_mb": self._number(MAX_MB), "per_thing": self._number(PER_THING)}

    def _used(self, owner: str | None = None) -> tuple[int, int]:
        """Bytes and files on disk, also those removed in the last week."""
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(size), 0), COUNT(*) FROM file"
                " WHERE blob IS NOT NULL AND (? IS NULL OR owner = ?)",
                (owner, owner),
            ).fetchone()
        return int(row[0]), int(row[1])

    def _check_room(self, who: Principal, extra: int) -> None:
        for code, key, owner in (("owner", OWNER_MB, who.id), ("total", TOTAL_MB, None)):
            limit = self._number(key)
            if self._used(owner)[0] + extra > limit * MB:
                raise OverLimit(code, limit)

    def _check_disk(self) -> None:
        if free_share(self._directory) < MIN_FREE:
            raise OverLimit("disk")

    # -- uploading --------------------------------------------------------

    def may_start(self, who: Principal) -> bool:
        """Whether ``who`` may add a file to anything at all. That everybody may write in their
        conversations is not enough: storing files here takes a right."""
        allowed = set(self._permissions.allowed_actions(who, given=True))
        return any(a in allowed for host in self._hosts.values() for a in host.add)

    def upload(self, who: Principal, name: str, declared: int = 0) -> Upload:
        """Start an upload. ``declared`` is the size the sender says, only good for refusing
        early. Raises ``PermissionError`` when ``who`` may not write anywhere."""
        if not self.may_start(who):
            raise PermissionError("not allowed to add files")
        contents = self.contents
        largest = self._number(MAX_MB)
        if declared > largest * MB:
            raise OverLimit("file", largest)
        with self._store.reading() as conn:
            drafts = conn.execute(
                "SELECT COUNT(*) FROM file WHERE owner = ? AND host_kind IS NULL", (who.id,)
            ).fetchone()[0]
        if drafts >= MAX_DRAFTS:
            raise OverLimit("drafts", MAX_DRAFTS)
        self._check_room(who, max(declared, 1))
        self._take(who)
        try:
            draft = contents.begin("f_" + secrets.token_hex(12), limit=largest * MB)
        except NoKey:
            self._give_back(who)
            raise NotConfigured("files are switched off on this server") from None
        except BaseException:
            self._give_back(who)
            raise
        return Upload(self, who, clean_name(name), draft)

    def _take(self, who: Principal) -> None:
        with self._lock:
            mine = self._running.get(who.id, 0)
            if mine >= UPLOADS_EACH or sum(self._running.values()) >= UPLOADS_ALL:
                raise TooManyUploads("too many uploads at once")
            self._running[who.id] = mine + 1

    def _give_back(self, who: Principal) -> None:
        with self._lock:
            left = self._running.get(who.id, 0) - 1
            if left > 0:
                self._running[who.id] = left
            else:
                self._running.pop(who.id, None)

    def _keep(self, who: Principal, name: str, draft: Draft) -> dict[str, Any]:
        done: Written = draft.finish()
        with self._store.atomic() as conn:
            # Counted again: other uploads may have finished meanwhile.
            self._check_room(who, done.size)
            conn.execute(
                "INSERT INTO file (id, name, size, type, blob, wrapped, owner, acting,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    draft.file_id,
                    name,
                    done.size,
                    recognise(done.head),
                    done.blob,
                    done.wrapped,
                    who.id,
                    acting_as(who),
                    utc_now(),
                ),
            )
            # Not an action of its own: a draft changes nothing for anybody else. The right
            # to write is checked above and again when a message or task takes the file.
            target = f"file={draft.file_id} size={done.size}"
            self._audit.append(who.actor, "core.file.upload", target, "ok")
            file = self._get(conn, draft.file_id)
        return file.to_json()

    # -- finding ----------------------------------------------------------

    @staticmethod
    def _get(conn: sqlite3.Connection, file_id: object) -> File:
        if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
            raise FileNotFound
        row = conn.execute(_SELECT + " WHERE id = ?", (file_id,)).fetchone()
        if row is None:
            raise FileNotFound
        return _file(row)

    @staticmethod
    def _own_draft(who: Principal, file: File) -> bool:
        return (
            file.host_kind is None
            and file.removed_at is None
            and file.owner == who.id
            and file.acting == acting_as(who)
            and file.created_at > _ago(hours=DRAFT_HOURS)
        )

    def may_read_some(self, who: Principal) -> bool:
        """Whether ``who`` may read things that files go with, so whether to offer it."""
        allowed = set(self._permissions.allowed_actions(who))
        return any(host.read in allowed for host in self._hosts.values())

    def may_remove_some(self, who: Principal) -> bool:
        allowed = set(self._permissions.allowed_actions(who))
        return any({host.write, host.manage} & allowed for host in self._hosts.values())

    def _right(self, who: Principal, file: File, which: str) -> tuple[str, str] | None:
        """The action (the host's ``read``, ``write`` or ``manage``) and the scope with which
        ``who`` may do that to what the file belongs to, or None."""
        host = self._hosts.get(file.host_kind or "")
        if host is None or file.host_ref is None or file.removed_at is not None:
            return None
        scope = host.scope(who, file.host_ref)
        action = {"read": host.read, "write": host.write, "manage": host.manage}[which]
        if scope is None or not self._permissions.allowed(who, action, scope):
            return None
        return action, scope

    def of(self, who: Principal, kind: str, refs: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
        """The files of each thing, oldest first, for a domain that already checked that
        ``who`` may read those things. ``mine`` says whether they added a file and
        ``can_remove`` whether they may remove it; a removed one shows only who did, and when."""
        wanted = list(dict.fromkeys(refs))
        rows: list[tuple[Any, ...]] = []
        with self._store.reading() as conn:
            for at in range(0, len(wanted), 500):
                part = wanted[at : at + 500]
                marks = ",".join("?" * len(part))
                rows += conn.execute(
                    "SELECT f.id, f.name, f.size, f.type, f.owner, f.acting, f.created_at,"  # noqa: S608
                    " f.host_kind, f.host_ref, f.removed_at, f.blob, f.wrapped, p.name"
                    " FROM file f LEFT JOIN principal p ON p.id = f.removed_by"
                    f" WHERE f.host_kind = ? AND f.host_ref IN ({marks})"
                    " ORDER BY f.attached_at, f.rowid",
                    (kind, *part),
                ).fetchall()
        # The rights are asked after the reading: a domain reads the store to answer.
        found: dict[str, list[dict[str, Any]]] = {}
        removable: dict[tuple[str | None, bool], bool] = {}
        for row in rows:
            file = _file(row[:12])
            shown: dict[str, Any] = {"id": file.id}
            if file.removed_at is None:
                shown = file.to_json()
                mine = file.owner == who.id
                if (file.host_ref, mine) not in removable:
                    removable[file.host_ref, mine] = self._removal(who, file) is not None
                shown["mine"] = mine
                shown["can_remove"] = removable[file.host_ref, mine]
            else:
                shown |= {"removed_at": file.removed_at, "removed_by": row[12]}
            found.setdefault(str(file.host_ref), []).append(shown)
        return found

    def describe(self, who: Principal, file_id: object) -> File:
        """The file, when ``who`` may read it."""
        with self._store.reading() as conn:
            file = self._get(conn, file_id)
        if file.host_kind is None:
            if not self._own_draft(who, file):
                raise FileNotFound
        elif self._right(who, file, "read") is None:
            raise FileNotFound
        return file

    def open(
        self, who: Principal, file_id: object, perform: Callable[..., Any] | None = None
    ) -> tuple[File, Contents]:
        """The file and its contents in pieces. The first piece is read here, so a file that
        cannot be opened is an error and not half an answer. ``perform`` is for a host that
        records who opens its files; the caller says ``contents.taken()`` when all was given."""
        file = self.describe(who, file_id)
        if file.blob is None or file.wrapped is None:
            raise FileNotFound
        pieces = self.contents.read(file.id, file.blob, file.wrapped)
        try:
            first = next(pieces)
        except NoKey:
            raise NotConfigured("files are switched off on this server") from None
        except Damaged as exc:
            log.error("file %s cannot be read: %s", file.id, exc)
            raise NotReadable("this file cannot be read any more") from None

        taken: Callable[[], None] | None = None
        host = self._hosts.get(file.host_kind or "")
        if host is not None and host.opened is not None:
            try:
                if perform is None:
                    raise FileNotFound
                taken = host.opened(who, file, perform)
            except BaseException:
                pieces.close()
                raise

        def all_pieces() -> Generator[bytes]:
            with contextlib.closing(pieces):
                yield first
                yield from pieces

        return file, Contents(all_pieces(), taken)

    # -- attaching and removing -------------------------------------------

    def attach(self, who: Principal, ids: object, kind: str, ref: str) -> list[str]:
        """Attach drafts of ``who`` to a thing, all or none, in the caller's transaction. The
        domain has already checked that ``who`` may write there."""
        wanted = check_ids(ids)
        if not wanted:
            return []
        if kind not in self._hosts:
            raise ValueError(f"no file host for {kind}")
        limit = self._number(PER_THING)
        with self._store.unit() as conn:
            there = conn.execute(
                "SELECT COUNT(*) FROM file WHERE host_kind = ? AND host_ref = ?"
                " AND removed_at IS NULL",
                (kind, ref),
            ).fetchone()[0]
            if there + len(wanted) > limit:
                raise OverLimit("thing", limit)
            for file in [self._get(conn, i) for i in wanted]:
                # After a restore a draft can be in the database without its contents.
                there_too = file.blob is not None and self.contents.has(file.blob)
                if not self._own_draft(who, file) or not there_too:
                    raise FileNotFound
            now = utc_now()
            for file_id in wanted:
                conn.execute(
                    "UPDATE file SET host_kind = ?, host_ref = ?, attached_at = ? WHERE id = ?",
                    (kind, ref, now, file_id),
                )
        return wanted

    def _removal(self, who: Principal, file: File) -> tuple[str, str] | None:
        """The right with which ``who`` may remove an attached file."""
        own = self._right(who, file, "write") if file.owner == who.id else None
        return own or self._right(who, file, "manage")

    def remove(self, who: Principal, file_id: object, perform: Callable[..., Any]) -> None:
        """Remove a file: one's own with the right to write there, anybody's with the right to
        manage there, checked and recorded by ``perform`` under that right."""
        with self._store.reading() as conn:
            file = self._get(conn, file_id)
        if file.host_kind is None:
            if not self._own_draft(who, file):
                raise FileNotFound
            self._drop(file, "f.host_kind IS NULL")
            return
        right = self._removal(who, file)
        if right is None:
            if self._right(who, file, "read") is not None:
                self._audit.append(who.actor, "core.file.remove", f"file={file.id}", "denied")
            raise FileNotFound

        def run() -> None:
            with self._store.unit() as conn:
                changed = conn.execute(
                    "UPDATE file SET removed_at = ?, removed_by = ?"
                    " WHERE id = ? AND removed_at IS NULL",
                    (utc_now(), who.id, file.id),
                ).rowcount
            if not changed:
                raise FileNotFound

        detail = f"{file.host_kind}={file.host_ref} remove file={file.id} size={file.size}"
        action, scope = right
        perform(who, action, run, scope=scope, detail=detail)

    def _drop(self, file: File, still: str) -> bool:
        """Delete a draft's row and then its contents. ``still`` is what must still hold."""
        with self._store.unit() as conn:
            gone = conn.execute(
                f"DELETE FROM file AS f WHERE f.id = ? AND {still}",  # noqa: S608 - fixed text
                (file.id,),
            ).rowcount
        if gone and file.blob is not None:
            self.contents.remove(file.blob)
        return bool(gone)

    # -- for a domain whose files end by themselves (a drop box) ------------

    def there(self, kind: str, refs: Iterable[str]) -> dict[str, set[str]]:
        """The ids of the files of each thing that are not removed."""
        found: dict[str, set[str]] = {ref: set() for ref in refs}
        with self._store.reading() as conn:
            for ref, ids in found.items():
                rows = conn.execute(
                    "SELECT id FROM file WHERE host_kind = ? AND host_ref = ?"
                    " AND removed_at IS NULL",
                    (kind, ref),
                )
                ids.update(str(r[0]) for r in rows)
        return found

    def expire(self, kind: str, ref: str) -> None:
        """Remove the files of a thing whose time is over; nobody removed them."""
        with self._store.unit() as conn:
            conn.execute(
                "UPDATE file SET removed_at = ? WHERE host_kind = ? AND host_ref = ?"
                " AND removed_at IS NULL",
                (utc_now(), kind, ref),
            )

    # -- cleaning up ------------------------------------------------------

    def sweep(self) -> dict[str, int]:
        """Drop drafts nobody sent, the contents of files removed a week ago and uploads that
        stopped halfway. A file on disk that no row names is never touched: after a restore
        it may belong to a newer copy of the database."""
        contents = self.contents
        with self._store.reading() as conn:
            drafts = conn.execute(
                _SELECT + " WHERE host_kind IS NULL AND created_at < ?",
                (_ago(hours=DRAFT_SWEEP_HOURS),),
            ).fetchall()
            removed = conn.execute(
                _SELECT + " WHERE host_kind IS NOT NULL AND blob IS NOT NULL AND removed_at < ?",
                (_ago(days=KEEP_REMOVED_DAYS),),
            ).fetchall()
        dropped = sum(self._drop(_file(row), "f.host_kind IS NULL") for row in drafts)
        for row in removed:
            file = _file(row)
            contents.remove(str(file.blob))
            with self._store.unit() as conn:
                conn.execute(
                    "UPDATE file SET blob = NULL, wrapped = NULL, name = ''"
                    " WHERE id = ? AND removed_at IS NOT NULL",
                    (file.id,),
                )
        parts = contents.sweep_parts(older_than=PART_SECONDS)
        return {"drafts": dropped, "removed": len(removed), "parts": parts}


def _size_on_disk(contents: FileStore, blob: str) -> int | None:
    try:
        return (contents.directory / blob).lstat().st_size
    except FileNotFoundError:
        return None  # cleaned up since the names were read


def in_audit(ids: Sequence[str]) -> str:
    """The files of one action in an audit line, which has a largest length: how many there
    are and the first ten. The rows say which files belong to a thing."""
    if not ids:
        return ""
    return " ".join(["", f"files={len(ids)}", *(f"file={i}" for i in ids[:10])])


def check_files(
    conn: sqlite3.Connection, contents: FileStore, *, decrypt: int | None = None
) -> dict[str, int]:
    """Compare the rows with the files on disk (``mvd files check``), also of a restored copy;
    counts only, nothing is changed. ``decrypt`` files, picked at random, are read whole."""
    rows = [_file(r) for r in conn.execute(_SELECT + " WHERE blob IS NOT NULL").fetchall()]
    there = contents.names()
    found = dict.fromkeys(
        ("files", "missing", "wrong_size", "decrypted", "damaged", "unnamed", "problems"), 0
    )
    found["files"] = len(rows)
    found["unnamed"] = len(there - {str(f.blob) for f in rows})
    whole = []
    for file in rows:
        size = _size_on_disk(contents, str(file.blob)) if file.blob in there else None
        if size is None:
            # A draft or a removed file may have been cleaned up after the database was copied.
            found["missing"] += file.host_kind is not None and file.removed_at is None
        elif size != stored_size(file.size):
            found["wrong_size"] += 1
        else:
            whole.append(file)
    if decrypt:
        for file in secrets.SystemRandom().sample(whole, min(decrypt, len(whole))):
            try:
                for _ in contents.read(file.id, str(file.blob), file.wrapped or b""):
                    pass
                found["decrypted"] += 1
            except Damaged:
                found["damaged"] += 1
    found["problems"] = found["missing"] + found["wrong_size"] + found["damaged"]
    return found
