"""What people note with a vault item (ADR 0026): its kind, user name, address, what it is for
and when it ends. Whoever may see the item's name may see these; the notes, where people put
codes, need the right to read the value and are kept apart (:meth:`mvd.security.vault.Vault.notes`).
A program never needs any of this: the value stays the same one field.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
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
        """With these fields, from :func:`check`, in place of its own."""
        return replace(self, **changes)

    def pack(self) -> bytes:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True).encode("utf-8")

    @classmethod
    def unpack(cls, raw: bytes) -> Facts:
        """``ValueError`` when it is not in this form. A new field takes a new schema of the
        vault file: an older MVD would drop it."""
        found = json.loads(raw)
        if (
            not isinstance(found, dict)
            or set(found) != {f.name for f in fields(cls)}
            or not all(isinstance(v, str) for v in found.values())
        ):
            raise ValueError("not the details of an item")
        return cls(**found)


def check(changes: Mapping[str, object]) -> dict[str, str]:
    """The fields to change, usable, or ``ValueError`` with what is wrong. It looks at what is
    sent only, so a refusal never tells what is there."""
    if unknown := sorted(set(changes) - {f.name for f in fields(Facts)}):
        raise ValueError(f"no such field: {', '.join(unknown)}")
    found = {k: _line(k, v) for k, v in changes.items()}
    kind = found.get("kind")
    if kind and kind not in KINDS:
        raise ValueError(f"kind is one of: {', '.join(KINDS)}")
    if found.get("user") and kind != "login":
        raise ValueError("only a login has a user name: send kind login with it")
    if kind is not None and kind != "login":
        found["user"] = ""  # what is no login keeps none
    address = found.get("address", "")
    if _PASSWORD.search(address) or ("://" in address and "@" in _netloc(address)):
        raise ValueError("no user name or password in the address")
    if "?" in address:
        raise ValueError("the address without what comes after the question mark")
    if found.get("expires"):
        try:
            right = date.fromisoformat(found["expires"]).isoformat() == found["expires"]
        except ValueError:
            right = False
        if not right:
            raise ValueError("expires is a date: YYYY-MM-DD")
    return found


# ``name:password@``, with or without a scheme in front.
_PASSWORD = re.compile(r":[^/@\s]+@")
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
