"""The net under "agents first": plain times, no AI. Synthetic data only."""

from __future__ import annotations

import random
import re
import time
from datetime import UTC, datetime, timedelta

import pytest

from mvd.core.care import Act, Care, due_at, merge, since, without_addresses

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("severity", "untaken", "silent"),
    [(1, HOUR / 4, HOUR), (2, HOUR, 4 * HOUR), (3, 24 * HOUR, 48 * HOUR)],
)
def test_the_times_per_severity(severity: int, untaken: timedelta, silent: timedelta) -> None:
    assert due_at(Care(), T0, severity) == T0 + untaken
    taken = Care(taken_at=T0 + HOUR / 6)
    assert due_at(taken, T0, severity) == T0 + HOUR / 6 + silent


def test_who_stopped_starts_the_clock_for_the_next() -> None:
    assert due_at(Care(left_at=T0 + 2 * HOUR), T0, 2) == T0 + 3 * HOUR


def test_waiting_until_a_date_is_quiet_but_not_for_ever_and_not_at_severity_1() -> None:
    week = Care(taken_at=T0, quiet_until=T0 + timedelta(days=7))
    assert due_at(week, T0, 3) == T0 + timedelta(days=7)
    assert due_at(week, T0, 1) == T0 + HOUR
    year = Care(taken_at=T0, quiet_until=T0 + timedelta(days=365))
    assert due_at(year, T0, 3) == T0 + timedelta(days=14)
    nobody = Care(quiet_until=T0 + timedelta(days=7))
    assert due_at(nobody, T0, 3) == T0 + timedelta(days=1)


def test_what_several_sources_know_is_put_together() -> None:
    first, second = Act(T0, "a", "one"), Act(T0 + HOUR, "b", "two", did=True)
    both = merge([Care(acts=(second,), taken_at=T0), Care(acts=(first,), needs=first)])
    assert both.acts == (first, second)
    assert (both.taken_at, both.needs, both.helped) == (T0, first, True)
    assert merge([]) == Care()


def test_what_was_said_before_the_problem_does_not_count() -> None:
    old, new = Act(T0, "a", "one"), Act(T0 + HOUR, "b", "two")
    before = Care(T0, T0, T0 + 9 * HOUR, old, (old, new))
    assert since(before, T0 + HOUR) == Care(acts=(new,))
    assert since(before, T0) == before


@pytest.mark.parametrize(
    "address",
    ["https://example.test/x?y=1", "www.example.test", "example.test/path", "example.test:8443/a"],
)
def test_a_web_address_does_not_go_along(address: str) -> None:
    assert without_addresses(f"look at {address} now", "[link]") == "look at [link] now"


def test_a_name_and_a_date_stay() -> None:
    text = "web-a.example.test was full on 11-12-2026; 3/4 is free now."
    assert without_addresses(text, "[link]") == text


# What counts as a web address, in one pattern: exact, but slow on a long word.
ADDRESS = re.compile(r"(?i)\S*://\S+|\bwww\.\S+|\b[\w-]+(\.[\w-]+)*\.[a-z]{2,}(:\d+)?/\S*")


def test_the_same_addresses_as_the_one_pattern_finds() -> None:
    pick = random.Random(7)  # noqa: S311 (texts for a test)
    parts = ["a", "B", "7", "-", "_", ".", "..", ":", "/", "://", "www.", "WWW.", ".nl", ".test/"]
    parts += [":80", ":80/", " ", "\n", "\u00a0", "(", "@", "é", "\u017f", "\u212a", "٣"]
    texts = ["", "http://", "see (https://example.test/a) and www.", "a..nl/ -a.nl/x .a.nl/"]
    texts += ["".join(pick.choices(parts, k=pick.randint(1, 14))) for _ in range(40_000)]
    found = 0
    for text in texts:
        expected = ADDRESS.sub("[link]", text)
        found += expected != text
        assert without_addresses(text, "[link]") == expected, ascii(text)
    assert 5_000 < found < 35_000  # both kinds are well represented


@pytest.mark.parametrize("piece", ["a-", "a.", "a", "www.", "a.nl:", "a.nl:1", "1", ":/", "-"])
def test_a_long_word_takes_no_long_time(piece: str) -> None:
    text = (piece * 20_000)[:20_000]
    began = time.monotonic()
    without_addresses(text, "[link]")
    assert time.monotonic() - began < 1
