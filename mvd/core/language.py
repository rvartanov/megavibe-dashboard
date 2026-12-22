"""The language a person reads MVD in (docs/design/product.md section 2.12).

A person picks Dutch or English on Account or in the account menu and every browser they sign
in with follows. No row means: follow the browser. It is a preference, not a secret.
"""

from __future__ import annotations

from mvd.core.i18n import LANGUAGES
from mvd.core.identity import Principal
from mvd.core.storage import Migration, Schema, Store, utc_now

SCHEMA = Schema(
    "core_language",
    (
        Migration(
            1,
            "the language of each person",
            (
                """CREATE TABLE person_language (
                    principal TEXT PRIMARY KEY REFERENCES principal(id),
                    language  TEXT NOT NULL,
                    set_at    TEXT NOT NULL
                ) STRICT""",
            ),
        ),
    ),
)


def language_of(store: Store, who: Principal) -> str | None:
    """The language this person picked, or None to follow the browser."""
    with store.reading() as conn:
        row = conn.execute(
            "SELECT language FROM person_language WHERE principal = ?", (who.id,)
        ).fetchone()
    return str(row[0]) if row is not None and row[0] in LANGUAGES else None


def set_language(store: Store, who: Principal, language: str | None) -> None:
    """Keep the choice; None goes back to following the browser."""
    if language is not None and language not in LANGUAGES:
        raise ValueError(f"unknown language: {language}")
    with store.transaction() as conn:
        if language is None:
            conn.execute("DELETE FROM person_language WHERE principal = ?", (who.id,))
        else:
            conn.execute(
                "INSERT INTO person_language (principal, language, set_at) VALUES (?, ?, ?)"
                " ON CONFLICT (principal) DO UPDATE SET language = excluded.language,"
                " set_at = excluded.set_at",
                (who.id, language, utc_now()),
            )
