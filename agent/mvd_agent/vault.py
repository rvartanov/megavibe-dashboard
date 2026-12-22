"""Reading one secret from MVD's vault, for a check that has to sign in to a device.

The machine's own token never reads the vault (ADR 0006 decision 2). A check that needs a
secret uses a second token, from its own private file: a token of a role that may read that
one vault folder (ADR 0012), so ending the assignment stops the next read. Every read passes
the normal permission check and is audited by MVD. A secret is used for at most
:data:`KEEP_SECONDS` after it was read, is never written to disk and never appears in an error
or a log.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from mvd_agent.client import AgentError, call, check_url, read_token

KEEP_SECONDS = 3600.0
REFUSED_SECONDS = 300.0  # what stays refused is asked again this often at most
MAX_PART = 128


def split_reference(reference: object) -> tuple[str, str]:
    """``folder/name`` (the folder may have parts of its own) as ``(folder, name)``."""
    if isinstance(reference, str) and reference.isprintable():
        folder, _, name = reference.rpartition("/")
        if all(folder.split("/")) and 0 < len(name) <= MAX_PART and len(folder) <= MAX_PART:
            return folder, name
    raise ValueError("a vault reference is folder/name")


class VaultReader:
    """Reads vault items by reference and keeps them in memory for a while."""

    def __init__(
        self, url: str, token_file: Path, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._base = check_url(url)
        self._token_file = token_file
        self._clock = clock
        self._kept: dict[str, tuple[float, str]] = {}
        self._denied: dict[str, tuple[float, str, dict[str, object]]] = {}

    def read(self, reference: str) -> str:
        """The value; :class:`ValueError` for a bad reference, :class:`AgentError` when MVD
        does not give it."""
        folder, name = split_reference(reference)
        now = self._clock()
        self._kept = {r: k for r, k in self._kept.items() if now - k[0] < KEEP_SECONDS}
        if reference in self._kept:
            return self._kept[reference][1]
        denied = self._denied.pop(reference, None)
        if denied is not None and now - denied[0] < REFUSED_SECONDS:
            self._denied[reference] = denied
            # Each refusal is an audit entry in MVD: do not pile them up.
            raise AgentError(denied[1], **denied[2])
        try:
            answer = call(
                self._base,
                "POST",
                "/api/security/secrets/read",
                {"folder": folder, "name": name},
                token=read_token(self._token_file),
            )
        except AgentError as exc:
            if exc.params.get("status") in (401, 403, 404):
                self._denied[reference] = (now, exc.key, exc.params)
            raise
        value = answer.get("value") if isinstance(answer, dict) else None
        if not isinstance(value, str):
            raise AgentError("error.vault_answer")
        self._kept[reference] = (self._clock(), value)
        return value

    def forget(self, reference: str) -> None:
        """Read it again next time: the device refused it, so it may have been changed. One
        read less than :data:`REFUSED_SECONDS` ago stays, so a lasting mismatch does not read
        the vault at every measurement."""
        kept = self._kept.get(reference)
        if kept is not None and self._clock() - kept[0] >= REFUSED_SECONDS:
            del self._kept[reference]
