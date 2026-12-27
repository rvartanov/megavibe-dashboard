"""What people note with a vault item (ADR 0026): its kind, user name, address, what it is for
and when it ends. Whoever may see the item's name may see these; the notes, where people put
codes, need the right to read the value and are kept apart (:meth:`mvd.security.vault.Vault.notes`).
A program never needs any of this: the value stays the same one field.
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date
from urllib.parse import urlsplit

KINDS = ("login", "key", "file", "note")
MAX_USER, MAX_ADDRESS, MAX_ABOUT, MAX_NOTES = 256, 512, 500, 8000


@dataclass(frozen=True)
class Facts:
    """Every field is a text, empty when it is not filled in; ``expires`` is ``YYYY-MM-DD``."""

    kind: str = ""
    user: str = ""
    address: str = ""
    about: str = ""
    expires: str = ""

    def changed(self, changes: Mapping[str, str]) -> Facts:
        """With these fields in place of its own, checked as a whole; ``ValueError`` says what
        is wrong."""
        if unknown := sorted(set(changes) - {f.name for f in fields(self)}):
            raise ValueError(f"no such field: {', '.join(unknown)}")
        found = Facts(**{**asdict(self), **{k: _line(k, v) for k, v in changes.items()}})
        if found.kind and found.kind not in KINDS:
            raise ValueError(f"kind is one of: {', '.join(KINDS)}")
        if found.user and found.kind != "login":
            raise ValueError("only a login has a user name")
        if "://" in found.address and "@" in _netloc(found.address):
            raise ValueError("no user name or password in the address")
        if found.expires:
            try:
                right = date.fromisoformat(found.expires).isoformat() == found.expires
            except ValueError:
                right = False
            if not right:
                raise ValueError("expires is a date: YYYY-MM-DD")
        return found

    def pack(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True).encode("utf-8")

    @classmethod
    def unpack(cls, raw: bytes) -> Facts:
        return cls(**json.loads(raw))


_LONGEST = {"user": MAX_USER, "address": MAX_ADDRESS, "about": MAX_ABOUT}


def _hidden(text: str) -> bool:
    # Control characters, and marks that hide text or turn it around.
    return any(unicodedata.category(c).startswith("C") for c in text)


def _line(field: str, value: object) -> str:
    longest = _LONGEST.get(field, 32)
    if not isinstance(value, str) or len(value) > longest or _hidden(value):
        raise ValueError(f"{field} is one line of at most {longest} characters")
    return value.strip()


def _netloc(address: str) -> str:
    try:
        return urlsplit(address).netloc
    except ValueError:
        raise ValueError("the address is not usable") from None


def check_notes(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) > MAX_NOTES
        or _hidden(value.replace("\n", "").replace("\r", "").replace("\t", ""))
    ):
        raise ValueError(f"the notes are a text of at most {MAX_NOTES} characters")
    return value
