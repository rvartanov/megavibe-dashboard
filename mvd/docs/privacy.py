"""Checks that keep secrets and private identifiers out of wiki text.

Every version of a page is kept forever and the wiki is copied out daily, so a slip cannot
be cleaned up later. Values that must stay private are written as placeholders such as
``{{host}}``. Rewritten from the hub's handbook guard.
"""

from __future__ import annotations

import re

_EXAMPLE_DOMAINS = (
    "example.com",
    "example.org",
    "example.net",
    "example.test",
    "users.noreply.github.com",
)

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("a token", re.compile(r"\b(?:mvd|hub)_[A-Za-z0-9_-]{20,}")),
    (
        "an API key",
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})"),
    ),
    ("a tailnet name", re.compile(r"\b[a-z0-9-]+\.ts\.net\b", re.IGNORECASE)),
    ("an IP address", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
# Loopback, the any-address and well-known public resolvers are not private.
_SAFE_IPS = frozenset(
    {"127.0.0.1", "0.0.0.0", "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"}  # noqa: S104 (text, not a bind address)
)


def _version_like(text: str, match: re.Match[str]) -> bool:
    """``v1.2.3.4`` or ``version 1.2.3.4`` is a version number, not an address."""
    before = text[max(0, match.start() - 8) : match.start()].lower()
    return before.endswith(("v", "version ", "versie "))


def findings(text: str) -> list[str]:
    """What in ``text`` looks like a secret or a private identifier (labels, no text)."""
    found: list[str] = []
    for label, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            if label == "an IP address" and (
                match.group(0) in _SAFE_IPS or _version_like(text, match)
            ):
                continue
            found.append(label)
            break
    for match in _EMAIL.finditer(text):
        domain = match.group(1).lower()
        if not any(domain == d or domain.endswith("." + d) for d in _EXAMPLE_DOMAINS):
            found.append("an e-mail address")
            break
    return found
