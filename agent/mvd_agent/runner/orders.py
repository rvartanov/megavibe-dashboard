"""An order from MVD: its form, its signature, and that it is new.

An order travels as JSON with two fields, both base64url without padding::

    {"payload": "...", "signature": "..."}

The signature is Ed25519 over ``CONTEXT`` followed by the payload's bytes, with a key that MVD
uses for nothing else. The payload is JSON with exactly these fields::

    {
      "version": 1,
      "machine": "server-a",
      "number": 1797944400000,        milliseconds since 1970, or one more than the last
      "signed_at": 1797944400,        seconds since 1970
      "role": "director",
      "right": "actions",
      "policy": "<sha-256 of the machine's policy file, hex>",
      "action": {"name": "restart-service", "digest": "<sha-256, hex>",
                 "parameters": {"service": "web-app.service"}}
    }
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import fcntl
import json
import os
import re
import stat
import tempfile
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from mvd_agent.runner import Refused, trusted

CONTEXT = b"mvd machine order v1\n"
MAX_ORDER = 128 * 1024
MAX_AGE = 60
CLOCK_SLACK = 5
MAX_NUMBER = 2**53
AHEAD_MS = 24 * 3600 * 1000
BASE64URL = re.compile(r"[A-Za-z0-9_-]*", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
FIELDS = {"version", "machine", "number", "signed_at", "role", "right", "policy", "action"}


@dataclass(frozen=True)
class Call:
    """The action an order asks for."""

    name: str
    digest: str
    parameters: Mapping[str, str]


@dataclass(frozen=True)
class Order:
    machine: str
    number: int
    signed_at: int
    role: str
    right: str
    policy: str
    action: Call


def load_key(path: Path, owner: int = trusted.ROOT) -> Ed25519PublicKey:
    """MVD's public key for orders, pinned on this machine: one line of base64."""
    text = trusted.read(path, "key_unusable", owner)
    try:
        return Ed25519PublicKey.from_public_bytes(base64.b64decode(text.strip(), validate=True))
    except ValueError:  # binascii.Error is one
        raise Refused("key_unusable") from None


def open_order(message: bytes, key: Ed25519PublicKey) -> Order:
    """The order in a message, once its signature is good. Nothing of the payload is looked at
    before that."""
    if len(message) > MAX_ORDER:
        raise Refused("order_malformed")
    outer = _json(message)
    if set(outer) != {"payload", "signature"}:
        raise Refused("order_malformed")
    payload, signature = _decoded(outer["payload"]), _decoded(outer["signature"])
    try:
        key.verify(signature, CONTEXT + payload)
    except InvalidSignature:
        raise Refused("signature_invalid") from None
    return _parse(_json(payload))


def _parse(raw: dict[str, Any]) -> Order:
    if type(raw.get("version")) is not int or raw["version"] != 1:
        raise Refused("order_version")  # a newer MVD: update this machine
    call = raw.get("action")
    if set(raw) != FIELDS or not isinstance(call, dict):
        raise Refused("order_malformed")
    parameters = call.get("parameters")
    texts = [raw["machine"], raw["role"], raw["right"], raw["policy"]]
    if (
        set(call) != {"name", "digest", "parameters"}
        or not all(isinstance(t, str) for t in [*texts, call["name"], call["digest"]])
        or not DIGEST.fullmatch(raw["policy"])
        or not DIGEST.fullmatch(call["digest"])
        or not _whole(raw["number"])
        or not _whole(raw["signed_at"])
        or not isinstance(parameters, dict)
        or not all(isinstance(v, str) for v in parameters.values())
    ):
        raise Refused("order_malformed")
    # A number far ahead would shut out every order after it.
    if raw["number"] > raw["signed_at"] * 1000 + AHEAD_MS:
        raise Refused("order_malformed")
    return Order(
        machine=raw["machine"],
        number=raw["number"],
        signed_at=raw["signed_at"],
        role=raw["role"],
        right=raw["right"],
        policy=raw["policy"],
        action=Call(call["name"], call["digest"], dict(parameters)),
    )


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_NUMBER


def _json(data: bytes) -> dict[str, Any]:
    """A JSON object in which no name appears twice, so that nobody can read it differently."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        found = dict(pairs)
        if len(found) != len(pairs):
            raise ValueError("a name twice")
        return found

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=once)
    except (ValueError, RecursionError):
        raise Refused("order_malformed") from None
    if not isinstance(value, dict):
        raise Refused("order_malformed")
    return value


def _decoded(value: object) -> bytes:
    if not isinstance(value, str) or not BASE64URL.fullmatch(value):
        raise Refused("order_malformed")
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except binascii.Error:
        raise Refused("order_malformed") from None


def check_fresh(order: Order, now: float) -> None:
    """Signed at most a minute ago, by clocks that may differ a few seconds."""
    if not -CLOCK_SLACK <= now - order.signed_at <= MAX_AGE + CLOCK_SLACK:
        raise Refused("order_expired")


class Numbers:
    """The last order number this machine took, in a private file. A number is written down
    before anything happens with its order, so an order is never taken twice, also when the
    clock goes back or the machine stops halfway. MVD numbers a machine's orders upwards.

    The file has to exist (:meth:`create`): when it is gone or unreadable no order is taken.
    """

    def __init__(self, path: Path, owner: int = trusted.ROOT) -> None:
        self._path = path
        self._owner = owner

    def create(self) -> None:
        """Start at 0; refuses to touch a file that is there."""
        try:
            fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise Refused("numbers_unusable") from None
        try:
            with os.fdopen(fd, "w", encoding="ascii") as file:
                file.write("0\n")
                file.flush()
                os.fsync(fd)
        except OSError:  # a full disk: no half file stays behind
            with contextlib.suppress(OSError):
                os.unlink(self._path)
            raise Refused("numbers_unusable") from None

    def take(self, number: int) -> None:
        """Take a number; ``Refused`` when it is not higher than the last one."""
        with self._locked():
            text = trusted.read(self._path, "numbers_unusable", self._owner)
            if not re.fullmatch(rb"[0-9]{1,16}\n", text):
                raise Refused("numbers_unusable")
            if number <= int(text):
                raise Refused("order_repeated")
            try:
                self._write(number)
            except OSError:
                raise Refused("numbers_unusable") from None

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One at a time, across threads and processes: the lock is on the folder, because the
        file itself is replaced."""
        trusted.check(self._path.parent, "numbers_unusable", self._owner)
        try:
            fd = os.open(self._path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            raise Refused("numbers_unusable") from None
        try:
            try:
                private = not stat.S_IMODE(os.fstat(fd).st_mode) & 0o077
                if private:  # otherwise others could hold the lock
                    fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError:
                private = False
            if not private:
                raise Refused("numbers_unusable")
            yield
        finally:
            os.close(fd)

    def _write(self, number: int) -> None:
        folder = self._path.parent
        fd, name = tempfile.mkstemp(prefix=".number-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as file:
                file.write(f"{number}\n")
                file.flush()
                os.fsync(fd)
            os.replace(name, self._path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
