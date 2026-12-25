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

Without ``smtp_host`` no mail is sent. How a mail looks is in :mod:`mvd.core.letter`.
"""

from __future__ import annotations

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
from mvd.core.letter import (
    FIX,
    LAST,
    TODO,
    Item,
    Mail,
    Tale,
    blocks,
    render_html,
    render_text,
)
from mvd.monitoring.first import How, Story
from mvd.monitoring.registry import Registry
from mvd.monitoring.rules import Event, Policy
from mvd.monitoring.runner import Outcome

__all__ = ["Item", "Mail", "MailConfig", "build", "render_html", "render_text", "send"]

PREFIX = "MVD_MONITORING_"
DEFAULT_LANGUAGE = "nl"
PAGE = "#/monitoring"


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


def _mark(outcome: Outcome, story: Story | None = None) -> str:
    if story is not None and story.how is How.NEEDS_YOU:
        return "you"
    if Event.RECOVERED in outcome.events:
        return "ok"
    if Event.WORSENED in outcome.events:
        return "worse"
    return "bad" if outcome.events else "still"


def _tale(outcome: Outcome, story: Story, now: str, zone: str, language: str) -> Tale:
    """What a person is told of a problem; ``now`` is what the check says at this moment."""
    bad = story.bad[language == "nl"] if story.bad else ""
    over = story.how in (How.SOLVED, How.PASSED)
    incident = outcome.incident
    began, ended = (incident.opened_at, incident.closed_at) if incident else (None, None)
    return Tale(
        (story.needs,) if story.needs else story.acts,
        TODO if story.how is How.NEEDS_YOU else FIX if story.how is How.SOLVED else LAST,
        bad if over else bad or now if story.how is How.NEEDS_YOU else now,
        datetime.fromisoformat(began) if began else None,
        datetime.fromisoformat(ended) if ended and over else None,
        zone,
    )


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
    items, names = [], []
    for o in chosen:
        # A notice may be about something that was removed since.
        found = registry.systems.get(o.check.system)
        system = o.check.system if found is None else found.name
        story = (stories or {}).get(o.incident.id) if o.incident else None
        now_says = o.observation.summary(language)
        lead = t(f"mail.story.{story.how}") if story else now_says
        # Alone in its mail a problem has its name above it already.
        title = lead if story and len(chosen) == 1 else system
        lines = [
            *([] if title is lead else [lead]),
            t("mail.line.check", check=o.check.id, type=o.check.type),
        ]
        mark = _mark(o, story)
        if mark != "ok":
            lines.append(t("mail.line.status", status=t(f"mail.status.{o.observation.status}")))
        # Only from MVD's own page: an address set on the server may be another one.
        page = None
        if link and link.endswith("/" + PAGE) and o.incident is not None:
            page = link.removesuffix(PAGE) + problem_page(o.incident.id)
        told = (
            blocks(_tale(o, story, now_says, policy.timezone, language), language) if story else ()
        )
        items.append(Item(mark, title, lines, page, told))
        names.append(system)
    only = next(iter((stories or {}).values()), None) if len(items) == 1 else None
    bad = sum(1 for i in items if i.mark != "ok")
    good = len(items) - bad
    if only is not None and only.how in (How.NEEDS_YOU, How.SOLVED):
        head = t(f"mail.head.{only.how}", name=names[0])
    elif bad and good:
        head = t("mail.head.mixed", bad=bad, good=good)
    elif bad:
        head = (
            t(
                "mail.head.one_still" if items[0].mark == "still" else "mail.head.one_bad",
                name=names[0],
            )
            if bad == 1
            else t("mail.head.bad", count=bad)
        )
    else:
        head = t("mail.head.one_ok", name=names[0]) if good == 1 else t("mail.head.ok", count=good)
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
