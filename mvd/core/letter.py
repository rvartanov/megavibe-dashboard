"""How a mail of MVD about a case, a problem or a task looks: first what it comes down to in one
sentence, then short blocks with a heading, as plain text and as HTML next to it.

What an agent wrote is data. It is read as plain text, cut to a few lines, loses its web
addresses and is escaped in the HTML; it never becomes markup, a link or a word of MVD's own. A
note can name the blocks it is meant for (``Cause:``, ``Solution:``, see :data:`LABELS`), in
either language; what stands under no name goes to the block that fits the mail.

The HTML has inline styles because mail programs ignore stylesheets and design-system variables;
the values are the design-system tokens of the light and dark theme.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from mvd.core import i18n
from mvd.core.care import Act, without_addresses

# Of one block at most this many characters and lines; the rest is in MVD.
MOST_WORDS, MOST_LINES = 400, 8
# Of the notes a problem was closed with (a case and its tasks each have one): the newest.
MOST_NOTES = 3
# A paragraph longer than this is split between two sentences.
PARAGRAPH = 220
BULLET = "\N{BULLET} "

TODO, WAS, CAUSE, FIX, LAST = "todo", "was", "cause", "fix", "last"
LABELS = (TODO, WAS, CAUSE, FIX)

# For the tools an agent closes something with.
FORM = (
    "People get the closing note as a mail in blocks, so keep it short and give each part a line"
    " of its own that begins with its name: 'What was wrong:', 'Cause:', 'Solution:' (or 'Wat was"
    " er:', 'Oorzaak:', 'Oplossing:'), and first 'What you have to do:' ('Wat jij moet doen:') when"
    " a person has to do something. Plain text; web addresses are left out."
)

MARK_TEXT = {
    "bad": "\N{BLACK CIRCLE} ",
    "worse": "\N{BLACK UP-POINTING TRIANGLE} ",
    "still": "\N{BLACK CIRCLE} ",
    "ok": "\N{CHECK MARK} ",
    "you": "\N{BLACK RIGHT-POINTING TRIANGLE} ",
}
TONE = {
    "bad": ("bad", "#fff0f1", "#a32632", "#a32632"),
    "worse": ("bad", "#fff0f1", "#a32632", "#a32632"),
    "still": ("bad", "#fff0f1", "#a32632", "#a32632"),
    "ok": ("ok", "#ecfbf1", "#169d43", "#117934"),
    "you": ("bad", "#fff0f1", "#a32632", "#a32632"),
}


@dataclass(frozen=True)
class Block:
    """A heading with a few lines; ``steps`` numbers them."""

    title: str
    lines: tuple[str, ...]
    steps: bool = False


@dataclass(frozen=True)
class Item:
    mark: str
    title: str
    lines: list[str]
    link: str | None = None
    blocks: tuple[Block, ...] = ()


@dataclass(frozen=True)
class Mail:
    subject: str
    head: str
    when: str
    items: list[Item]
    link: str | None
    footer: str
    language: str
    text: tuple[str, ...] = ()
    # Catalogue keys: who writes, and what the button and its line in the plain text say.
    brand: str = "mail.brand"
    button: str = "mail.link"
    address: str = "mail.text.status_page"


# -- what a note says ---------------------------------------------------------------------


def _label_pattern() -> tuple[re.Pattern[str], list[str]]:
    """The names as groups, and the label of each. Which group matched says which name it is: the
    text itself can be written with other letters than the name (a dotted capital I)."""
    names = {
        i18n.translate(f"mail.block.{label}", language).casefold(): label
        for language in i18n.LANGUAGES
        for label in LABELS
    }
    longest = sorted(names, key=len, reverse=True)
    words = "|".join(f"({re.escape(n)})" for n in longest)
    # At the start of a line or of a sentence, bare or as a heading of Markdown.
    pattern = rf"(?:^|(?<=[.!?])[ \t]+)[ \t#*_-]*(?:{words})[*_]*[ \t]*:[*_]*[ \t]*"
    return re.compile(pattern, re.IGNORECASE | re.MULTILINE), [names[n] for n in longest]


_LABEL, _NAMES = _label_pattern()
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\u00c0-\u00de])")
_POINT = re.compile(r"^(?:[-*\u2022]|\d{1,2}[.)])\s+")
_MARKUP = re.compile(r"^#{1,6}\s+|\*\*|__|`")


def parts(text: str) -> dict[str, str]:
    """A note by the blocks it names; what comes before the first name is under ``""``."""
    text = re.sub(r"[ \t]+", " ", text)
    found = list(_LABEL.finditer(text))
    out: dict[str, str] = {}
    start = found[0].start() if found else len(text)
    pieces = [("", text[:start])]
    for n, match in enumerate(found, 1):
        end = found[n].start() if n < len(found) else len(text)
        pieces.append((_NAMES[(match.lastindex or 1) - 1], text[match.end() : end]))
    for name, piece in pieces:
        if piece.strip():
            text = piece.strip()
            text = text[0].upper() + text[1:] if name else text  # it no longer follows a colon
            out[name] = f"{out[name]}\n{text}" if name in out else text
    return out


def _paragraphs(line: str) -> list[str]:
    """A long line in pieces of a few sentences."""
    out: list[str] = []
    for sentence in _SENTENCE.split(line):
        if out and len(out[-1]) + len(sentence) < PARAGRAPH:
            out[-1] += f" {sentence}"
        else:
            out.append(sentence)
    return out


def readable(text: str, language: str) -> tuple[str, ...]:
    """Somebody's words as short lines, a point with a :data:`BULLET`, cut where it gets long."""
    # The markup first: what is left without it can be an address.
    text = "\n".join(_MARKUP.sub("", raw.strip()) for raw in text.splitlines())
    lines: list[str] = []
    for line in without_addresses(text, i18n.translate("mail.story.link", language)).splitlines():
        point = _POINT.match(line)
        if point:
            lines.append(BULLET + line[point.end() :])
        elif line:
            lines += _paragraphs(line)
    out: list[str] = []
    room = MOST_WORDS
    for line in lines:
        if len(out) == MOST_LINES or room <= 0:
            return (*out, i18n.translate("mail.story.more", language))
        if len(line) > room:
            kept = ""
            for sentence in _SENTENCE.split(line):
                if len(kept) + len(sentence) >= room:
                    break
                kept = f"{kept} {sentence}".strip()
            if not kept and not out:  # one endless sentence
                kept = line[:room].rsplit(" ", 1)[0].rstrip(" ,;:") + "\N{HORIZONTAL ELLIPSIS}"
            return (*out, *([kept] if kept else []), i18n.translate("mail.story.more", language))
        out.append(line)
        room -= len(line)
    return tuple(out)


def _notes(acts: Iterable[Act]) -> list[Act]:
    """The words to tell: those the work was closed with, else the last about work, else the
    last at all."""
    wrote = [a for a in acts if a.text.strip()]
    final = [a for a in wrote if a.final and a.did]
    if final:
        newest = {a.text.strip(): a for a in final}  # the same word at a case and its task
        return sorted(newest.values(), key=lambda a: a.at)[-MOST_NOTES:]
    return ([a for a in wrote if a.did] or wrote)[-1:]


@dataclass(frozen=True)
class Tale:
    """What is told about one problem. ``rest``: the block for words that name none."""

    acts: tuple[Act, ...] = ()
    rest: str = LAST
    was: str = ""  # what MVD itself saw
    began: datetime | None = None
    ended: datetime | None = None
    zone: str = "UTC"


def blocks(tale: Tale, language: str) -> tuple[Block, ...]:
    """The blocks of a problem, what the reader has to do first; an empty one is left out."""

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, language, **params)

    notes = _notes(tale.acts)
    words: dict[str, str] = {}
    for note in notes:
        for name, text in parts(note.text).items():
            key = name or tale.rest
            words[key] = f"{words[key]}\n{text}" if key in words else text
    out = []
    for key in (TODO, WAS, CAUSE, FIX, LAST):
        own = (tale.was,) if key == WAS and tale.was else ()
        lines = (*own, *readable(words.get(key, ""), language))
        if lines:
            steps = key == TODO and len(lines) > 1
            if steps:
                lines = tuple(line.removeprefix(BULLET) for line in lines)
            title = "now" if key == WAS and tale.ended is None else key
            out.append(Block(t(f"mail.block.{title}"), lines, steps))
    who = list(dict.fromkeys([*(a.by for a in tale.acts if a.did), *(n.by for n in notes)]))
    if who:
        wrote = t("mail.story.elsewhere")
        if notes:
            wrote = t("mail.story.wrote", who=", ".join(dict.fromkeys(n.by for n in notes)))
        out.append(Block(t("mail.block.who"), (", ".join(who), wrote)))
    times = [
        t(f"mail.story.{key}", when=at.astimezone(ZoneInfo(tale.zone)).strftime("%d-%m-%Y %H:%M"))
        for key, at in (("began", tale.began), ("ended", tale.ended))
        if at is not None
    ]
    if times:
        out.append(Block(t("mail.block.when"), tuple(times)))
    return tuple(out)


# -- plain text ---------------------------------------------------------------------------


def render_text(mail: Mail) -> str:
    def t(key: str, **params: object) -> str:
        return i18n.translate(key, mail.language, **params)

    out = [f"{mail.head}, {mail.when}" if mail.when else mail.head, ""]
    for line in mail.text:
        out += [line, ""]
    for it in mail.items:
        prefix = MARK_TEXT[it.mark] + (t("mail.text.worse") if it.mark == "worse" else "")
        out += [prefix + it.title] + ["  " + x for x in it.lines]
        for block in it.blocks:
            out += ["", block.title.upper()]
            out += [f"{n}. {x}" if block.steps else x for n, x in enumerate(block.lines, 1)]
        if it.blocks and it.link:
            out.append("")
        if it.link:
            out.append(("" if it.blocks else "  ") + t("mail.text.problem", url=it.link))
        out.append("")
    if mail.link:
        out += [t(mail.address, url=mail.link), ""]
    out.append(mail.footer)
    return "\n".join(out)


# -- HTML ---------------------------------------------------------------------------------


def _esc(x: object) -> str:
    return html.escape(str(x), quote=True)


LINE_STYLE = "font-size:14px;line-height:1.5;color:#48606a;"
WORDS_STYLE = "font-size:16px;line-height:1.5;color:#172b35;overflow-wrap:anywhere;"
FONT = "font-family:system-ui,-apple-system,'Segoe UI',sans-serif;"
HTML_HEAD = (
    '<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<meta name="color-scheme" content="light dark">'
    '<meta name="supported-color-schemes" content="light dark">'
    "<style>@media (prefers-color-scheme: dark){{.pg{{background:#101b22!important}}"
    ".card{{background:#182932!important;border-color:#223c44!important}}"
    ".ink{{color:#eff5f5!important}}.sec{{color:#b5c8cd!important}}"
    ".t-bad{{background:#43272e!important;border-color:#ffb2ba!important}}"
    ".t-ok{{background:#1b3925!important;border-color:#259349!important}}"
    ".w-bad{{color:#ffb2ba!important}}.w-ok{{color:#24bb56!important}}"
    ".btn{{background:#73d9bd!important;color:#102c27!important}}}}</style></head>"
)


def _block_html(block: Block) -> str:
    head = (
        f'<h2 class="ink" style="margin:16px 0 4px;font-size:16px;line-height:1.35;'
        f'color:#172b35;">{_esc(block.title)}</h2>'
    )
    out: list[str] = []
    points: list[str] = []

    def close() -> None:
        if points:
            tag = "ol" if block.steps else "ul"
            items = "".join(f'<li style="margin:0 0 4px;">{_esc(p)}</li>' for p in points)
            style = f"margin:0 0 8px;padding:0 0 0 24px;{WORDS_STYLE}"
            out.append(f'<{tag} class="ink" style="{style}">{items}</{tag}>')
            points.clear()

    for line in block.lines:
        if block.steps or line.startswith(BULLET):
            points.append(line.removeprefix(BULLET))
        else:
            close()
            out.append(f'<p class="ink" style="margin:0 0 8px;{WORDS_STYLE}">{_esc(line)}</p>')
    close()
    return head + "".join(out)


def render_html(mail: Mail) -> str:
    def t(key: str) -> str:
        return i18n.translate(key, mail.language)

    parts = [
        f'<h1 class="ink" style="margin:0 0 4px;font-size:20px;line-height:1.35;'
        f'color:#172b35;overflow-wrap:anywhere;">{_esc(mail.head)}</h1>',
        f'<p class="sec" style="margin:0 0 16px;font-size:14px;line-height:1.5;'
        f'color:#48606a;">{_esc(mail.when)}</p>'
        if mail.when
        else "",
        *(f'<p class="ink" style="margin:0 0 8px;{WORDS_STYLE}">{_esc(x)}</p>' for x in mail.text),
    ]
    for it in mail.items:
        cls, tint, edge, word = TONE[it.mark]
        lines = "".join(f'<div class="sec" style="{LINE_STYLE}">{_esc(x)}</div>' for x in it.lines)
        link = ""
        if it.link:
            link = (
                f'<div style="{LINE_STYLE}margin-top:8px;"><a class="w-{cls}" '
                f'href="{_esc(it.link)}" style="display:inline-block;padding:8px 0;'
                f'font-weight:600;color:{word};">{_esc(t("mail.item.link"))}</a></div>'
            )
        parts.append(
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            'style="margin:0 0 12px;"><tr>'
            f'<td class="t-{cls}" style="background:{tint};border-left:4px solid {edge};'
            'border-radius:8px;padding:12px 14px;">'
            f'<div class="w-{cls}" style="font-size:12px;font-weight:700;letter-spacing:.04em;'
            f'text-transform:uppercase;color:{word};">{_esc(t(f"mail.mark.{it.mark}"))}</div>'
            '<div class="ink" style="font-size:16px;line-height:1.5;font-weight:600;'
            f'color:#172b35;">{_esc(it.title)}</div>{lines}{"" if it.blocks else link}'
            "</td></tr></table>"
        )
        parts += [_block_html(b) for b in it.blocks]
        if it.blocks:
            parts.append(link)
    if mail.link:
        parts.append(
            f'<p style="margin:20px 0 0;"><a class="btn" href="{_esc(mail.link)}" '
            'style="display:inline-block;background:#006b5b;color:#ffffff;font-size:16px;'
            "font-weight:600;line-height:1.25;padding:12px 18px;border-radius:8px;"
            f'text-decoration:none;">{_esc(t(mail.button))}</a></p>'
        )
    return (
        HTML_HEAD.format(lang=_esc(mail.language))
        + f'<body class="pg" style="margin:0;padding:0;background:#f4f6f5;{FONT}">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
        '<td align="center" style="padding:16px 12px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:560px;{FONT}">'
        '<tr><td class="sec" style="padding:0 4px 8px;font-size:12px;font-weight:700;'
        f'letter-spacing:.06em;text-transform:uppercase;color:#48606a;">{_esc(t(mail.brand))}'
        "</td></tr>"
        '<tr><td class="card" style="background:#ffffff;border:1px solid #e9f0ee;'
        'border-radius:12px;padding:20px;">' + "".join(parts) + "</td></tr>"
        '<tr><td class="sec" style="padding:12px 4px 0;font-size:12px;line-height:1.5;'
        f'color:#48606a;">{_esc(mail.footer)}</td></tr>'
        "</table></td></tr></table></body></html>"
    )
