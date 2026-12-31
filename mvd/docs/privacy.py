"""Checks that keep secrets and private identifiers out of wiki text.

Every version of a page is kept forever and the wiki is copied out daily, so a slip cannot
be cleaned up later. Values that must stay private are written as placeholders such as
``{{host}}``. Rewritten from the hub's handbook guard.
"""

from __future__ import annotations

import ipaddress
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
    # Every MVD credential prefix (mvd_, OAuth mvda_/mvdr_/mvdc_, OIDC mvdo*_/mvdss_/...)
    # and the hub's.
    ("a token", re.compile(r"\b(?:mvd[a-z]{0,4}|oidr|hub)_[A-Za-z0-9_-]{20,}")),
    (
        "an API key",
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})"),
    ),
    # From the fixed part, not from the name before it: see ``_EMAIL``.
    ("a tailnet name", re.compile(r"(?<=[a-z0-9-])\.ts\.net\b", re.IGNORECASE)),
    ("an IP address", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
)
# Candidates for an IPv6 address, bare or as a bracketed URL host; ``ipaddress`` decides.
_IPV6 = re.compile(
    r"(?<![0-9A-Za-z:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f.]{0,15}(?![0-9A-Za-z:])"
)
_SAFE_IPV6 = frozenset({"::1", "::"})
# Starts at the ``@``: a pattern that starts at the name before it tries again from every
# character, and a long text without an ``@`` then takes minutes (the whole server waits).
_EMAIL = re.compile(r"(?<=[A-Za-z0-9._%+-])@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_LONGEST_NAME = 64  # of the part before the ``@``
# Loopback, the any-address and well-known public resolvers are not private.
_SAFE_IPS = frozenset(
    {"127.0.0.1", "0.0.0.0", "1.1.1.1", "1.0.0.1", "8.8.8.8", "8.8.4.4", "9.9.9.9"}  # noqa: S104 (text, not a bind address)
)


# A short code per label, for interfaces that word it from their catalogues.
CODES = {
    "a private key": "private_key",
    "a token": "token",
    "an API key": "api_key",
    "a tailnet name": "tailnet",
    "an IP address": "ip",
    "an e-mail address": "email",
}


def _version_like(text: str, match: re.Match[str]) -> bool:
    """``v1.2.3.4`` or ``version 1.2.3.4`` is a version number, not an address."""
    before = text[max(0, match.start() - 8) : match.start()].lower()
    return before.endswith(("v", "version ", "versie "))


def _is_ipv6(candidate: str) -> bool:
    try:
        address = ipaddress.IPv6Address(candidate)
    except ValueError:
        return False
    return address.compressed not in _SAFE_IPV6


def _has_name(text: str, match: re.Match[str]) -> bool:
    """Whether a name stands before the ``@``, and not only signs, as in ``--@x.y``."""
    before = text[max(0, match.start() - _LONGEST_NAME) : match.start()].rstrip(".%+-")
    return before[-1:].isalnum() or before.endswith("_")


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
    if "an IP address" not in found and any(
        _is_ipv6(match.group(0)) for match in _IPV6.finditer(text)
    ):
        found.append("an IP address")
    for match in _EMAIL.finditer(text):
        domain = match.group(1).lower()
        if _has_name(text, match) and not any(
            domain == d or domain.endswith("." + d) for d in _EXAMPLE_DOMAINS
        ):
            found.append("an e-mail address")
            break
    return found
