"""Encrypted file contents on disk (ADR 0020 section E).

Every file has its own random key and is encrypted with AES-256-GCM in pieces of 1 MB. The
nonce of a piece is its number and whether it is the last one, and the file's id is bound to
every piece, so pieces cannot be swapped, repeated, cut off or moved to another file. The
file key is wrapped with a key derived from the master key and kept in the database row.

A file's name on disk is random and separate from its id. Contents are written to
``<name>.part``, flushed to disk and renamed, so a name without ``.part`` is always whole.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import stat
import time
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mvd.core.paths import ensure_private_dir

KEY_BYTES = 32
PIECE = 1024 * 1024
TAG = 16
NONCE = 12
MAGIC = b"MVDF\x01"
PART = ".part"
BLOB = re.compile(r"[0-9a-f]{32}")
HEAD = 16  # the first bytes, enough to recognise a picture


class TooLarge(Exception):
    """More bytes arrived than this upload may hold."""


class NoKey(Exception):
    """There is no master key, so contents cannot be written or read."""


class Damaged(Exception):
    """The contents are missing, changed, or encrypted with another key."""


@dataclass(frozen=True)
class Written:
    """A finished file: its name on disk, its size, its wrapped key and its first bytes."""

    blob: str
    size: int
    wrapped: bytes
    head: bytes


def stored_size(size: int) -> int:
    """How many bytes a file of ``size`` bytes takes on disk."""
    pieces = max(1, -(-size // PIECE))
    return len(MAGIC) + size + pieces * TAG


def _nonce(index: int, last: bool) -> bytes:
    return index.to_bytes(NONCE - 1, "big") + (b"\x01" if last else b"\x00")


def _bound(file_id: str) -> bytes:
    return b"mvd file contents v1|" + file_id.encode()


class Draft:
    """One upload being written. Call :meth:`finish` or :meth:`abort`; not thread safe."""

    def __init__(self, store: FileStore, file_id: str, limit: int) -> None:
        self._store = store
        self.file_id = file_id
        self._limit = limit
        self._key = AESGCM.generate_key(256)
        self._cipher = AESGCM(self._key)
        self._buffer = bytearray()
        self._index = 0
        self._head = b""
        self.size = 0
        self.blob = secrets.token_hex(16)
        self._part = store.directory / (self.blob + PART)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(self._part, flags, 0o600)
        os.fchmod(fd, 0o600)
        self._out: BinaryIO = os.fdopen(fd, "wb")
        self._out.write(MAGIC)

    def write(self, data: bytes) -> None:
        self.size += len(data)
        if self.size > self._limit:
            raise TooLarge
        if len(self._head) < HEAD:
            self._head += bytes(data[: HEAD - len(self._head)])
        self._buffer += data
        # The last piece carries a mark, so a full piece waits until more follows.
        while len(self._buffer) > PIECE:
            self._seal(bytes(self._buffer[:PIECE]), last=False)
            del self._buffer[:PIECE]

    def _seal(self, piece: bytes, *, last: bool) -> None:
        nonce = _nonce(self._index, last)
        self._out.write(self._cipher.encrypt(nonce, piece, _bound(self.file_id)))
        self._index += 1

    def finish(self) -> Written:
        self._seal(bytes(self._buffer), last=True)
        self._buffer.clear()
        self._out.flush()
        os.fsync(self._out.fileno())
        self._out.close()
        os.rename(self._part, self._store.directory / self.blob)
        fd = os.open(self._store.directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return Written(self.blob, self.size, self._store.wrap(self.file_id, self._key), self._head)

    def abort(self) -> None:
        """Drop the upload, finished or not; harmless when done twice."""
        self._buffer.clear()
        with contextlib.suppress(OSError):
            self._out.close()
        self._part.unlink(missing_ok=True)
        self._store.remove(self.blob)


class FileStore:
    """The encrypted files in one private directory."""

    def __init__(self, directory: Path, master: bytes | None) -> None:
        """Without a ``master`` key files can be listed and removed, not written or read."""
        self.directory = Path(directory)
        self._cipher: AESGCM | None = None
        if master is None:
            return
        if len(master) != KEY_BYTES:
            raise ValueError(f"the master key is exactly {KEY_BYTES} bytes")
        derived = HKDF(SHA256(), KEY_BYTES, None, b"mvd file keys v1").derive(master)
        self._cipher = AESGCM(derived)

    # -- keys -------------------------------------------------------------

    @property
    def _wrapper(self) -> AESGCM:
        if self._cipher is None:
            raise NoKey
        return self._cipher

    @staticmethod
    def _wrapped_for(file_id: str) -> bytes:
        return b"mvd file key v1|" + file_id.encode()

    def wrap(self, file_id: str, key: bytes) -> bytes:
        nonce = secrets.token_bytes(NONCE)
        return nonce + self._wrapper.encrypt(nonce, key, self._wrapped_for(file_id))

    def _unwrap(self, file_id: str, wrapped: bytes) -> bytes:
        try:
            return self._wrapper.decrypt(
                wrapped[:NONCE], wrapped[NONCE:], self._wrapped_for(file_id)
            )
        except (InvalidTag, ValueError):
            raise Damaged("the key of this file does not open") from None

    def opens(self, file_id: str, wrapped: bytes) -> bool:
        """Whether this master key is the one the file was stored with."""
        try:
            self._unwrap(file_id, wrapped)
        except Damaged:
            return False
        return True

    # -- contents ---------------------------------------------------------

    def _path(self, blob: str) -> Path:
        if not BLOB.fullmatch(blob):
            raise ValueError("not a stored file name")
        return self.directory / blob

    def begin(self, file_id: str, *, limit: int) -> Draft:
        """Start an upload of at most ``limit`` bytes."""
        if self._cipher is None:
            raise NoKey
        ensure_private_dir(self.directory)
        return Draft(self, file_id, limit)

    def read(self, file_id: str, blob: str, wrapped: bytes) -> Generator[bytes]:
        """The contents in pieces, each checked before it is given out. Raises
        :class:`Damaged` when a piece is not what was written; what came before it was."""
        path = self._path(blob)
        cipher = AESGCM(self._unwrap(file_id, wrapped))
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        try:
            fd = os.open(path, flags)
        except OSError:
            raise Damaged("the contents are missing") from None
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or source.read(len(MAGIC)) != MAGIC:
                raise Damaged("not a stored file")
            index = 0
            piece = source.read(PIECE + TAG)
            while True:
                following = source.read(PIECE + TAG)
                try:
                    clear = cipher.decrypt(_nonce(index, not following), piece, _bound(file_id))
                except (InvalidTag, ValueError):
                    raise Damaged("the contents were changed") from None
                yield clear
                if not following:
                    return
                piece, index = following, index + 1

    def remove(self, blob: str) -> None:
        self._path(blob).unlink(missing_ok=True)

    def has(self, blob: str) -> bool:
        return self._path(blob).is_file()

    def names(self) -> set[str]:
        """The names of the finished files on disk."""
        try:
            return {p.name for p in self.directory.iterdir() if BLOB.fullmatch(p.name)}
        except FileNotFoundError:
            return set()

    def sweep_parts(self, *, older_than: float) -> int:
        """Remove uploads that stopped halfway more than ``older_than`` seconds ago."""
        done = 0
        now = time.time()
        for part in self.directory.glob("*" + PART):
            if not BLOB.fullmatch(part.name[: -len(PART)]):
                continue
            with contextlib.suppress(FileNotFoundError):
                if now - part.lstat().st_mtime > older_than:
                    part.unlink()
                    done += 1
        return done
