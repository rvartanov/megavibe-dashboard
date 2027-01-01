"""Text that holds a key or a token: for what never belongs on a page or in a conversation."""

from __future__ import annotations

import re

SECRETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    # Every MVD credential prefix (mvd_, OAuth mvda_/mvdr_/mvdc_, OIDC mvdo*_/mvdss_/...)
    # and the hub's.
    ("a token", re.compile(r"\b(?:mvd[a-z]{0,4}|oidr|hub)_[A-Za-z0-9_-]{20,}")),
    (
        "an API key",
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})"),
    ),
)


def holds_secret(text: str) -> bool:
    return any(pattern.search(text) for _, pattern in SECRETS)
