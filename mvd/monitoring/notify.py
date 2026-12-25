"""Notices: one mail per run, plain text and HTML.

Notices go through core mail (Settings > Mail) to the people on Settings > Notices (ADR 0011,
design section 3.3); the service builds one :class:`MailConfig` per recipient from those.

The older settings of monitoring's own still work and win when set (an existing install keeps
running unchanged): the environment, or a TOML file outside the repository named by
``MVD_MONITORING_MAIL_FILE``; the environment wins. No secret is ever read from the registry
or kept in code: the password comes from a file (a systemd credential called
``smtp-password`` when no file is named).

Older settings (file key, or environment variable ``MVD_MONITORING_<NAME>``):

- ``smtp_host`` (``SMTP_HOST``), ``smtp_port`` (``SMTP_PORT``), ``smtp_user``
  (``SMTP_USER``), ``sender`` (``MAIL_SENDER``), ``recipient`` (``MAIL_RECIPIENT``)
- ``smtp_security`` (``SMTP_SECURITY``): ``tls`` (TLS from the first byte, default port 465;
  the default) or ``starttls`` (STARTTLS on a plain connection, default port 587). Both check
  the server certificate; there is no unencrypted mode.
- ``password_file`` (``SMTP_PASSWORD_FILE``)
- ``status_page`` (``STATUS_URL``, optional link in the mail)
- ``language`` (``MAIL_LANGUAGE``, ``nl`` or ``en``; default ``nl``)

Without ``smtp_host`` no mail is sent. The HTML uses inline
styles because mail programs ignore stylesheets and design-system variables; the values are
the design-system tokens of the light and dark theme.
"""

from __future__ import annotations

import html
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mvd.core import i18n, mail
from mvd.core.care import Act, shortened, without_addresses
from mvd.monitoring.first import How, Story
from mvd.monitoring.registry import Registry
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.runner import Outcome

PREFIX = "MVD_MONITORING_"
DEFAULT_LANGUAGE = "nl"
PAGE = "#/monitoring"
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
# Of what was written about a problem: the newest, each cut to this many characters.
MOST_ACTS, MOST_WORDS = 5, 1500


def problem_page(incident: int | None) -> str:
    """The page of one problem inside MVD; the Monitoring page for a notice without one."""
    return PAGE if incident is None else f"{PAGE}/problem/{incident}"


class NotifyError(RuntimeError):
    pass


DEFAULT_PORTS = {"tls": 465, "starttls": 587}


@dataclass(frozen=True)
class MailConfig:
    host: str
    port: int
    user: str
    sender: str
    recipient: str
    password_file: Path | None
    status_page: str | None = None
    language: str = DEFAULT_LANGUAGE
    security: str = "tls"
    # Reads the password at send time (core mail, a vault secret); wins over the file.
    password_reader: Callable[[], str | None] | None = None


def config_from_environment(environ: Mapping[str, str] | None = None) -> MailConfig | None:
    """The mail settings, or None when mail is not set up (no ``smtp_host``)."""
    env = os.environ if environ is None else environ
    table: dict[str, Any] = {}
    file = env.get(PREFIX + "MAIL_FILE")
    if file:
        try:
            with Path(file).open("rb") as fh:
                table = tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise NotifyError(f"cannot read the mail file ({type(exc).__name__})") from exc
    names = {
        "smtp_host": "SMTP_HOST",
        "smtp_port": "SMTP_PORT",
        "smtp_security": "SMTP_SECURITY",
        "smtp_user": "SMTP_USER",
        "sender": "MAIL_SENDER",
        "recipient": "MAIL_RECIPIENT",
        "password_file": "SMTP_PASSWORD_FILE",
        "status_page": "STATUS_URL",
        "language": "MAIL_LANGUAGE",
    }
    for key, name in names.items():
        if env.get(PREFIX + name):
            table[key] = env[PREFIX + name]
    if not table.get("smtp_host"):
        return None
    return config_from_table(table, env)


def config_from_table(table: Mapping[str, Any], env: Mapping[str, str]) -> MailConfig:
    password = str(table.get("password_file") or "")
    if not password and env.get("CREDENTIALS_DIRECTORY"):
        password = str(Path(env["CREDENTIALS_DIRECTORY"]) / "smtp-password")
    if not password:
        raise NotifyError("mail settings need password_file or a systemd credential")
    try:
        language = str(table.get("language") or DEFAULT_LANGUAGE)
        if language not in i18n.LANGUAGES:
            raise ValueError(language)
        security = str(table.get("smtp_security") or "tls")
        if security not in DEFAULT_PORTS:
            raise ValueError(security)
        return MailConfig(
            host=str(table["smtp_host"]),
            port=int(table.get("smtp_port") or DEFAULT_PORTS[security]),
            user=str(table["smtp_user"]),
            sender=str(table["sender"]),
            recipient=str(table["recipient"]),
            password_file=Path(password),
            status_page=str(table["status_page"]) if table.get("status_page") else None,
            language=language,
            security=security,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise NotifyError(f"mail settings are incomplete or invalid: {exc!r}") from exc


@dataclass(frozen=True)
class Item:
    mark: str
    title: str
    lines: list[str]
    link: str | None = None


@dataclass(frozen=True)
class Mail:
    subject: str
    head: str
    when: str
    items: list[Item]
    link: str | None
    footer: str
    language: str


def _mark(outcome: Outcome, story: Story | None = None) -> str:
    if story is not None and story.how is How.NEEDS_YOU:
        return "you"
    if Event.RECOVERED in outcome.events:
        return "ok"
    if Event.WORSENED in outcome.events:
        return "worse"
    return "bad" if outcome.events else "still"


def _said(act: Act, language: str) -> list[str]:
    """What someone wrote, with who it was: their words, never as if MVD says it."""
    about = i18n.translate("mail.story.link", language)
    text = without_addresses(shortened(act, MOST_WORDS).text, about)
    if not text:
        return [i18n.translate("mail.story.elsewhere", language, who=act.by)]
    head, *rest = [line.strip() for line in text.splitlines() if line.strip()]
    return [f"{act.by}: {head}", *rest]


def _tell(story: Story, now: str, language: str) -> list[str]:
    """The story of a problem in lines; ``now`` is what the check says at this moment."""

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, language, **params)

    bad = story.bad[language == "nl"] if story.bad else ""
    if story.how is How.NEEDS_YOU:
        asked = _said(story.needs, language) if story.needs else []
        return [t("mail.story.needs_you"), *asked, t("mail.story.problem", what=bad or now)]
    acts = [line for act in story.acts[-MOST_ACTS:] for line in _said(act, language)]
    if story.how in (How.SOLVED, How.PASSED):
        lines = [t("mail.story.was", what=bad)] if bad else []
        if story.how is How.PASSED:
            lines.append(t("mail.story.passed"))
        elif not acts:
            lines.append(t("mail.story.no_words"))
    else:
        lines = [now, t(f"mail.story.{story.how}")]
    return [*lines, *([t("mail.story.said")] if acts else []), *acts]


def build(
    outcomes: list[Outcome],
    registry: Registry,
    now: datetime,
    policy: Policy,
    link: str | None = None,
    language: str = DEFAULT_LANGUAGE,
    stories: Mapping[int | None, Story] | None = None,
) -> Mail | None:
    """``stories``, by incident: what people are told when agents look first."""

    def t(key: str, **params: object) -> str:
        return i18n.translate(key, language, **params)

    chosen = [o for o in outcomes if o.notify]
    if not chosen:
        return None
    items = []
    for o in chosen:
        # A notice may be about something that was removed since.
        found = registry.systems.get(o.check.system)
        system = o.check.system if found is None else found.name
        story = (stories or {}).get(o.incident.id) if o.incident else None
        now_says = o.observation.summary(language)
        lines = [
            *(_tell(story, now_says, language) if story else [now_says]),
            t("mail.line.check", check=o.check.id, type=o.check.type),
        ]
        mark = _mark(o, story)
        if mark != "ok":
            lines.append(t("mail.line.status", status=t(f"mail.status.{o.observation.status}")))
        # Only from MVD's own page: an address set on the server may be another one.
        page = None
        if link and link.endswith("/" + PAGE) and o.incident is not None:
            page = link.removesuffix(PAGE) + problem_page(o.incident.id)
        items.append(Item(mark, system, lines, page))
    only = next(iter((stories or {}).values()), None) if len(items) == 1 else None
    bad = sum(1 for i in items if i.mark != "ok")
    good = len(items) - bad
    if only is not None and only.how in (How.NEEDS_YOU, How.SOLVED):
        head = t(f"mail.head.{only.how}", name=items[0].title)
    elif bad and good:
        head = t("mail.head.mixed", bad=bad, good=good)
    elif bad:
        head = (
            t(
                "mail.head.one_still" if items[0].mark == "still" else "mail.head.one_bad",
                name=items[0].title,
            )
            if bad == 1
            else t("mail.head.bad", count=bad)
        )
    else:
        head = (
            t("mail.head.one_ok", name=items[0].title)
            if good == 1
            else t("mail.head.ok", count=good)
        )
    local = now.astimezone(ZoneInfo(policy.timezone))
    footer = t("mail.footer" if stories is None or not stories else "mail.footer.agents_first")
    if policy.quiet_start != policy.quiet_end:  # the same time twice: there are no quiet hours
        start, end = policy.quiet_start.strftime("%H:%M"), policy.quiet_end.strftime("%H:%M")
        footer += " " + t("mail.footer.quiet", start=start, end=end)
    return Mail(
        subject=t("mail.subject", head=head),
        head=head,
        when=local.strftime("%d-%m-%Y %H:%M"),
        items=items,
        link=link,
        footer=footer,
        language=language,
    )


def render_text(mail: Mail) -> str:
    def t(key: str, **params: object) -> str:
        return i18n.translate(key, mail.language, **params)

    out = [f"{mail.head}, {mail.when}", ""]
    for it in mail.items:
        prefix = MARK_TEXT[it.mark] + (t("mail.text.worse") if it.mark == "worse" else "")
        out += [prefix + it.title] + ["  " + x for x in it.lines]
        if it.link:
            out.append("  " + t("mail.text.problem", url=it.link))
        out.append("")
    if mail.link:
        out += [t("mail.text.status_page", url=mail.link), ""]
    out.append(mail.footer)
    return "\n".join(out)


def _esc(x: object) -> str:
    return html.escape(str(x), quote=True)


LINE_STYLE = "font-size:14px;line-height:1.5;color:#48606a;"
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


def render_html(mail: Mail) -> str:
    def t(key: str) -> str:
        return i18n.translate(key, mail.language)

    parts = [
        f'<h1 class="ink" style="margin:0 0 4px;font-size:20px;line-height:1.35;'
        f'color:#172b35;">{_esc(mail.head)}</h1>',
        f'<p class="sec" style="margin:0 0 16px;font-size:14px;line-height:1.5;'
        f'color:#48606a;">{_esc(mail.when)}</p>',
    ]
    for it in mail.items:
        cls, tint, edge, word = TONE[it.mark]
        lines = "".join(f'<div class="sec" style="{LINE_STYLE}">{_esc(x)}</div>' for x in it.lines)
        if it.link:
            lines += (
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
            f'color:#172b35;">{_esc(it.title)}</div>{lines}</td></tr></table>'
        )
    if mail.link:
        parts.append(
            f'<p style="margin:20px 0 0;"><a class="btn" href="{_esc(mail.link)}" '
            'style="display:inline-block;background:#006b5b;color:#ffffff;font-size:16px;'
            "font-weight:600;line-height:1.25;padding:12px 18px;border-radius:8px;"
            f'text-decoration:none;">{_esc(t("mail.link"))}</a></p>'
        )
    return (
        HTML_HEAD.format(lang=_esc(mail.language))
        + f'<body class="pg" style="margin:0;padding:0;background:#f4f6f5;{FONT}">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
        '<td align="center" style="padding:16px 12px;">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="max-width:560px;{FONT}">'
        '<tr><td class="sec" style="padding:0 4px 8px;font-size:12px;font-weight:700;'
        f'letter-spacing:.06em;text-transform:uppercase;color:#48606a;">{_esc(t("mail.brand"))}'
        "</td></tr>"
        '<tr><td class="card" style="background:#ffffff;border:1px solid #e9f0ee;'
        'border-radius:12px;padding:20px;">' + "".join(parts) + "</td></tr>"
        '<tr><td class="sec" style="padding:12px 4px 0;font-size:12px;line-height:1.5;'
        f'color:#48606a;">{_esc(mail.footer)}</td></tr>'
        "</table></td></tr></table></body></html>"
    )


def send(notice: Mail, cfg: MailConfig) -> None:
    """Send one notice mail to ``cfg.recipient`` through core mail's transport."""
    msg = EmailMessage()
    msg["Subject"] = notice.subject
    msg["From"] = cfg.sender
    msg["To"] = cfg.recipient
    msg.set_content(render_text(notice))
    msg.add_alternative(render_html(notice), subtype="html")
    transport = mail.MailSettings(
        cfg.host,
        cfg.port,
        cfg.user,
        cfg.sender,
        cfg.password_file,
        cfg.security,
        password_reader=cfg.password_reader,
    )
    try:
        mail.deliver(transport, msg)
    except mail.MailError as exc:
        raise NotifyError(str(exc)) from exc
