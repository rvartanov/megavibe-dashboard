"""The words for a password of words (issue #344): the strength counts on this list."""

import re
from itertools import pairwise

from mvd.security.passwords import weak
from mvd.ui import STATIC

SOUNDS = (("ij", "ei"), ("ou", "au"), ("ch", "g"), ("c", "k"), ("z", "s"), ("v", "f"))


def _words() -> list[str]:
    found = re.search(r"WORDS = `([^`]*)`", (STATIC / "vault_words.js").read_text("utf-8"))
    assert found
    return found[1].split()


def _sound(word: str) -> str:
    for one, other in SOUNDS:
        word = word.replace(one, other)
    return word.removesuffix("d") + "t" if word.endswith("d") else word


def test_there_are_2048_plain_words() -> None:
    words = _words()
    assert len(words) == len(set(words)) == 2048
    assert [w for w in words if not re.fullmatch("[a-z]{4,8}", w)] == []
    assert words == sorted(words)


def test_no_two_words_are_easily_mixed_up() -> None:
    words = _words()
    # Two words that differ by one letter (changed, added or left out) share a pattern.
    for form in (words, [_sound(w) for w in words]):
        seen: dict[str, str] = {}
        for word in form:
            for i in range(len(word)):
                assert seen.setdefault(f"{word[:i]}_{word[i + 1 :]}", word) == word
        assert len(set(form)) == len(form)
        shorter = {w[:i] + w[i + 1 :] for w in form for i in range(len(w))}
        assert shorter & set(form) == set()
    # Sorted, a word that begins with another comes right after it.
    assert [b for a, b in pairwise(words) if b.startswith(a)] == []


def test_mvd_does_not_call_such_a_password_weak() -> None:
    shortest = sorted(_words(), key=len)[:7]
    assert weak("-".join(shortest)) == ""
