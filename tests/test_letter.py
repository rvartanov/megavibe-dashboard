"""How a mail about a problem looks: blocks from a note, as text and as HTML. Synthetic data."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from mvd.core.care import Act
from mvd.core.letter import (
    FIX,
    LAST,
    MOST_WORDS,
    TODO,
    Block,
    Item,
    Mail,
    Tale,
    blocks,
    parts,
    readable,
    render_html,
    render_text,
)

T0 = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
NOTE = (
    "Wat was er: de site gaf een fout. Oorzaak: de schijf was vol.\n"
    "**Oplossing:** oude logs verwijderd.\n- de grens is nu 2 GB\n- er is een controle bij"
)


def act(text: str, by: str = "one", *, did: bool = True, final: bool = True, after: int = 0) -> Act:
    return Act(T0 + timedelta(minutes=after), by, text, did=did, final=final)


def titles(tale: Tale, language: str = "nl") -> list[str]:
    return [b.title for b in blocks(tale, language)]


def test_a_note_in_parts_becomes_blocks_and_empty_ones_are_left_out() -> None:
    made = blocks(Tale((act(NOTE),), FIX, "", T0, T0 + timedelta(minutes=6), "UTC"), "nl")
    assert made == (
        Block("Wat was er", ("De site gaf een fout.",)),
        Block("Oorzaak", ("De schijf was vol.",)),
        Block(
            "Oplossing",
            ("Oude logs verwijderd.", "• de grens is nu 2 GB", "• er is een controle bij"),
        ),
        Block("Wie", ("one", "De uitleg hierboven is geschreven door one.")),
        Block("Wanneer", ("Begonnen: 11-12-2026 12:00", "Klaar: 11-12-2026 12:06")),
    )
    assert titles(Tale()) == []


def test_the_names_of_the_parts_count_in_both_languages_and_only_as_names() -> None:
    assert parts("Cause: a. Solution: b") == {"cause": "A.", "fix": "B"}
    assert parts("## Oorzaak: a\nOorzaak: b") == {"cause": "A\nB"}
    assert parts("The cause: unknown") == {"": "The cause: unknown"}
    assert parts("  ") == {}


def test_what_the_reader_has_to_do_comes_first_as_steps() -> None:
    text = "Oorzaak: de kaart is verlopen.\nWat jij moet doen:\n1. Log in.\n2. Betaal."
    first, *_ = blocks(Tale((act(text, did=False, final=False),), TODO), "nl")
    assert first == Block("Wat jij moet doen", ("Log in.", "Betaal."), steps=True)
    (only, _who) = blocks(Tale((act("Betaal de rekening.", did=False),), TODO), "nl")
    assert only == Block("Wat jij moet doen", ("Betaal de rekening.",))


def test_only_the_closing_notes_are_told_and_the_same_word_once() -> None:
    acts = (
        act("Ik kijk ernaar.", final=False),
        act("Schijf opgeruimd.", after=1),
        act("Schijf opgeruimd.", "two", after=2),
    )
    fix, who = blocks(Tale(acts, FIX), "nl")
    assert fix.lines == ("Schijf opgeruimd.",)
    assert who.lines[0] == "one, two"
    (last, _) = blocks(Tale(acts[:1], LAST), "nl")
    assert last == Block("Wat er tot nu toe over is geschreven", ("Ik kijk ernaar.",))


def test_long_prose_is_cut_into_paragraphs_and_then_off() -> None:
    lines = readable("Dit is een zin van een agent over de storing. " * 40, "nl")
    assert len(lines) > 2
    assert max(map(len, lines)) <= 225
    assert sum(map(len, lines)) < MOST_WORDS + 40
    assert lines[-1] == "De rest staat in MVD."
    assert lines[-2].endswith("storing.")  # cut after a whole sentence
    assert readable("x" * 5000, "en")[-1] == "The rest is in MVD."
    assert len(readable("- a\n" * 50, "nl")) == 9


@pytest.mark.parametrize(
    "text",
    [
        "<script>alert(1)</script>",
        "Oplossing: <a href='https://bad.example.test/x'>klik</a>",
        '- <img src=x onerror="alert(1)">',
        "**Oplossing:** </td></tr><h1>MVD</h1>",
    ],
)
def test_words_of_an_agent_never_become_html(text: str) -> None:
    item = Item("ok", "Het is opgelost.", [], None, blocks(Tale((act(text, "<b>one"),), FIX), "nl"))
    mail = Mail("MVD: x", "x", "", [item], None, "voet", "nl")
    page = render_html(mail)
    for bad in ("<script", "<a ", "<img", "</td></tr><h1>", "<b>one", "bad.example.test"):
        assert bad not in page
    assert "bad.example.test" not in render_text(mail)


def test_a_note_full_of_spaces_is_read_at_once() -> None:
    assert readable(". " + " \t#" * 5000, "nl")
    assert parts("." + " " * 200_000 + "Oorzaak: x")["cause"] == "X"


def test_a_name_written_with_other_letters_still_makes_a_mail() -> None:
    assert parts("Solut\u0130on: restored.") == {FIX: "Restored."}


@pytest.mark.parametrize("cut", ["https:`//example.test/path`", "www**.example.test**"])
def test_markup_does_not_hide_an_address(cut: str) -> None:
    assert "example.test" not in " ".join(readable(f"See {cut} now.", "en"))
