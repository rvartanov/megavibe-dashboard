"""The country of an address, from a local database in the MaxMind DB format (such as DB-IP
Country Lite). Nothing is asked over the network; the standard library is enough.

The format: a binary tree over the bits of the address, then the data, then the metadata after
a marker (https://maxmind.github.io/MaxMind-DB/).
"""

from __future__ import annotations

import ipaddress
import struct
from pathlib import Path
from typing import Any

MARKER = b"\xab\xcd\xefMaxMind.com"
MAX_BYTES = 128 * 1024 * 1024
MAX_DEPTH = 16
MAX_VALUES = 5000  # read for one answer; pointers to pointers would never end


class GeoError(Exception):
    pass


class Countries:
    def __init__(self, raw: bytes) -> None:
        at = raw.rfind(MARKER)
        if at < 0:
            raise GeoError
        try:
            about, _ = _Data(raw, at + len(MARKER)).read(at + len(MARKER))
            self._nodes = int(about["node_count"])
            self._bits = int(about["record_size"])
            self._v6 = int(about["ip_version"]) == 6
        except (KeyError, TypeError, ValueError, OverflowError, IndexError, struct.error) as exc:
            raise GeoError from exc
        size = self._nodes * self._bits // 4
        if self._bits not in (24, 28, 32) or self._nodes < 1 or size + 16 > at:
            raise GeoError
        self._raw = raw
        self._data = _Data(raw, size + 16)
        self._known: dict[int, str | None] = {}

    @classmethod
    def load(cls, path: Path) -> Countries:
        with path.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise GeoError
        return cls(raw)

    def _next(self, node: int, right: int) -> int:
        raw = self._raw
        if self._bits == 28:
            at = node * 7
            middle = raw[at + 3]
            if right:
                return (middle & 0x0F) << 24 | int.from_bytes(raw[at + 4 : at + 7], "big")
            return (middle >> 4) << 24 | int.from_bytes(raw[at : at + 3], "big")
        width = self._bits // 8
        at = node * width * 2 + right * width
        return int.from_bytes(raw[at : at + width], "big")

    def of(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> str | None:
        """The two capitals of the country, or None when the database does not know."""
        length = 128 if self._v6 else 32
        if address.max_prefixlen > length:
            return None
        node, value = 0, int(address)  # an IPv4 address sits under 96 zero bits
        for bit in range(length - 1, -1, -1):
            node = self._next(node, value >> bit & 1)
            if node >= self._nodes:
                break
        if node <= self._nodes:
            return None
        if node not in self._known:
            self._known[node] = self._country(node)
        return self._known[node]

    def _country(self, node: int) -> str | None:
        try:
            self._data.left = MAX_VALUES
            found, _ = self._data.read(self._data.start + node - self._nodes - 16)
            code = found["country"]["iso_code"]
        except (KeyError, TypeError, ValueError, IndexError, struct.error):
            return None
        good = isinstance(code, str) and len(code) == 2 and code.isascii() and code.isupper()
        return code if good else None


class _Data:
    def __init__(self, raw: bytes, start: int) -> None:
        self._raw = raw
        self.start = start
        self.left = MAX_VALUES

    def read(self, at: int, depth: int = 0) -> tuple[Any, int]:
        """The value at this place, and the place after it."""
        self.left -= 1
        if depth > MAX_DEPTH or self.left < 0:
            raise ValueError
        raw = self._raw
        control = raw[at]
        at += 1
        kind = control >> 5
        if kind == 1:  # a pointer to a value elsewhere in the data
            more = control >> 3 & 3
            value = int.from_bytes(raw[at : at + more + 1], "big")
            if more < 3:
                value |= (control & 7) << 8 * (more + 1)
                value += (0, 2048, 526336)[more]
            return self.read(self.start + value, depth + 1)[0], at + more + 1
        if kind == 0:
            kind = raw[at] + 7
            at += 1
        size = control & 31
        if size > 28:
            more = size - 28
            size = (29, 285, 65821)[more - 1] + int.from_bytes(raw[at : at + more], "big")
            at += more
        if kind == 7:
            return self._map(at, size, depth)
        if kind == 11:
            items = []
            for _ in range(size):
                item, at = self.read(at, depth + 1)
                items.append(item)
            return items, at
        if kind == 14:
            return bool(size), at
        part = raw[at : at + size]
        if len(part) != size:
            raise ValueError
        if kind == 2:
            return part.decode("utf-8"), at + size
        if kind == 3:
            return struct.unpack(">d", part)[0], at + size
        if kind == 15:
            return struct.unpack(">f", part)[0], at + size
        if kind in (5, 6, 9, 10):
            return int.from_bytes(part, "big"), at + size
        return part, at + size  # bytes, and the signed numbers that nobody reads here

    def _map(self, at: int, size: int, depth: int) -> tuple[dict[Any, Any], int]:
        found: dict[Any, Any] = {}
        for _ in range(size):
            key, at = self.read(at, depth + 1)
            found[key], at = self.read(at, depth + 1)
        return found, at
