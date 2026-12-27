"""Vault items as a KeePass file (KDBX 4), sealed with a passphrase.

An open format that KeePassXC and other password managers read, so the file opens without MVD:
Argon2id over the passphrase, AES-256 and an HMAC-SHA256 per block. Written here from the public
description of the format on the primitives of ``cryptography`` and ``argon2``; the tests open it
with a reader of somebody else.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import secrets
import struct
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from xml.etree import ElementTree as ET  # only written here, never read

from argon2.low_level import Type, hash_secret_raw
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.padding import PKCS7

from mvd.security.details import Facts

# The first bytes of every KDBX file, and version 4.0.
_START = struct.pack("<IIHH", 0x9AA2D903, 0xB54BFB67, 0, 4)
_AES256 = bytes.fromhex("31c1f2e6bf714350be5805216afc5aff")
_ARGON2ID = bytes.fromhex("9e298b1956db4773b23dfc3ec6f0a1e6")
_MEMORY_KIB, _ROUNDS, _LANES = 64 * 1024, 8, 4
_BLOCK = 1024 * 1024
_YEAR_ONE = datetime(1, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Entry:
    folder: str
    name: str
    value: str = field(repr=False)
    facts: Facts
    notes: str = field(default="", repr=False)


def seal(entries: Iterable[Entry], passphrase: str, title: str, now: datetime) -> bytes:
    seed, iv, salt = secrets.token_bytes(32), secrets.token_bytes(16), secrets.token_bytes(32)
    header = _START + b"".join(
        struct.pack("<BI", number, len(data)) + data
        for number, data in (
            (2, _AES256),
            (3, struct.pack("<I", 1)),  # gzip
            (4, seed),
            (7, iv),
            (11, _derivation(salt)),
            (0, b"\r\n\r\n"),
        )
    )
    composite = hashlib.sha256(hashlib.sha256(passphrase.encode("utf-8")).digest()).digest()
    derived = hash_secret_raw(composite, salt, _ROUNDS, _MEMORY_KIB, _LANES, 32, Type.ID)
    key = hashlib.sha256(seed + derived).digest()
    base = hashlib.sha512(seed + derived + b"\x01").digest()

    padder = PKCS7(128).padder()
    plain = padder.update(gzip.compress(_inside(entries, title, now))) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    sealed = cipher.update(plain) + cipher.finalize()

    out = [header, hashlib.sha256(header).digest(), _mac(base, 2**64 - 1, header)]
    blocks = [sealed[i : i + _BLOCK] for i in range(0, len(sealed), _BLOCK)]
    for number, block in enumerate([*blocks, b""]):  # an empty one ends it
        size = struct.pack("<I", len(block))
        out += [_mac(base, number, struct.pack("<Q", number) + size + block), size, block]
    return b"".join(out)


def _mac(base: bytes, number: int, data: bytes) -> bytes:
    key = hashlib.sha512(struct.pack("<Q", number) + base).digest()
    return hmac.digest(key, data, "sha256")


def _derivation(salt: bytes) -> bytes:
    """How the key comes from the passphrase, as the format's list of names and values."""
    rows = (
        (0x42, b"$UUID", _ARGON2ID),
        (0x42, b"S", salt),
        (0x04, b"P", struct.pack("<I", _LANES)),
        (0x05, b"M", struct.pack("<Q", _MEMORY_KIB * 1024)),
        (0x05, b"I", struct.pack("<Q", _ROUNDS)),
        (0x04, b"V", struct.pack("<I", 0x13)),
    )
    packed = b"".join(
        struct.pack("<BI", kind, len(name)) + name + struct.pack("<I", len(value)) + value
        for kind, name, value in rows
    )
    return struct.pack("<H", 0x0100) + packed + b"\x00"


def _inside(entries: Iterable[Entry], title: str, now: datetime) -> bytes:
    # Values are encrypted once more inside, so a reader can keep them so in its memory.
    stream_key = secrets.token_bytes(64)
    head = b"".join(
        struct.pack("<BI", number, len(data)) + data
        for number, data in ((1, struct.pack("<I", 3)), (2, stream_key), (0, b""))
    )
    return head + _document(entries, title, now, stream_key)


def _document(entries: Iterable[Entry], title: str, now: datetime, stream_key: bytes) -> bytes:
    digest = hashlib.sha512(stream_key).digest()
    nonce = bytes(4) + digest[32:44]
    stream = Cipher(algorithms.ChaCha20(digest[:32], nonce), mode=None).encryptor()

    root = ET.Element("KeePassFile")
    meta = ET.SubElement(root, "Meta")
    _text(meta, "Generator", "MVD")
    _text(meta, "DatabaseName", title)
    protection = ET.SubElement(meta, "MemoryProtection")
    for name in ("Title", "UserName", "Password", "URL", "Notes"):
        _text(protection, f"Protect{name}", str(name in ("Password", "Notes")))

    tree = _Folder()
    for entry in entries:
        at = tree
        for part in entry.folder.split("/"):
            at = at.inside.setdefault(part, _Folder())
        at.entries.append(entry)

    def write(parent: ET.Element, name: str, folder: _Folder) -> None:
        # In the order of the file: the stream that covers the values runs on through it.
        group = ET.SubElement(parent, "Group")
        _start(group, now)
        _text(group, "Name", name)
        for entry in folder.entries:
            _entry(group, entry, now, stream.update)
        for part, inner in sorted(folder.inside.items()):
            write(group, part, inner)

    write(ET.SubElement(root, "Root"), title, tree)
    return bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))


@dataclass
class _Folder:
    entries: list[Entry] = field(default_factory=list)
    inside: dict[str, _Folder] = field(default_factory=dict)


def _entry(group: ET.Element, entry: Entry, now: datetime, cover: Callable[[bytes], bytes]) -> None:
    facts = entry.facts
    made = ET.SubElement(group, "Entry")
    _start(made, now, facts.expires)
    for key, text, hide in (
        ("Title", entry.name, False),
        ("UserName", facts.user, False),
        ("Password", entry.value, True),
        ("URL", facts.address, False),
        ("Notes", entry.notes, True),
        *(("About", facts.about, False),) * bool(facts.about),
        *(("Kind", facts.kind, False),) * bool(facts.kind),
    ):
        one = ET.SubElement(made, "String")
        _text(one, "Key", key)
        value = ET.SubElement(one, "Value")
        if hide:
            value.set("Protected", "True")
            value.text = base64.b64encode(cover(text.encode("utf-8"))).decode("ascii")
        else:
            value.text = text


def _start(at: ET.Element, now: datetime, expires: str = "") -> None:
    _text(at, "UUID", base64.b64encode(uuid.uuid4().bytes).decode("ascii"))
    ends = datetime.combine(date.fromisoformat(expires), time(), UTC) if expires else now
    times = ET.SubElement(at, "Times")
    for name in ("LastModificationTime", "CreationTime", "LastAccessTime", "LocationChanged"):
        _text(times, name, _moment(now))
    _text(times, "ExpiryTime", _moment(ends))
    _text(times, "Expires", str(bool(expires)))
    _text(times, "UsageCount", "0")


def _moment(when: datetime) -> str:
    seconds = int((when - _YEAR_ONE).total_seconds())
    return base64.b64encode(struct.pack("<q", seconds)).decode("ascii")


def _text(parent: ET.Element, name: str, text: str) -> None:
    ET.SubElement(parent, name).text = text
