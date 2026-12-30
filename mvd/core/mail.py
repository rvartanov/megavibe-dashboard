"""Mail from MVD itself: codes, recovery links and security notices (ADR 0010).

The settings are server settings (Settings > Mail, ADR 0011 decision 7): saved from the page,
or set in the environment (``MVD_MAIL_<NAME>``), which wins and locks them. Without an SMTP
host MVD sends no mail and the mail parts of sign-in say they are unavailable. The password
is write only: a file (``MVD_MAIL_SMTP_PASSWORD_FILE``), the systemd credential
``smtp-password``, or set on the page and kept in the vault (``mvd/mail-smtp-password``).

- ``SMTP_HOST``, ``SMTP_PORT``, ``SMTP_USER``, ``SENDER`` (the From address)
- ``SMTP_SECURITY``: ``tls`` (default, port 465) or ``starttls`` (port 587); both check the
  server certificate, there is no unencrypted mode.
"""

from __future__ import annotations

import os
import smtplib
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr
from pathlib import Path
from typing import TYPE_CHECKING

from mvd.core.settings import Kind, Setting

if TYPE_CHECKING:
    from mvd.core.settings import Settings

PREFIX = "MVD_MAIL_"
DEFAULT_PORTS = {"tls": 465, "starttls": 587}

HOST = "core.mail.smtp_host"
PORT = "core.mail.smtp_port"
SECURITY = "core.mail.smtp_security"
USER = "core.mail.smtp_user"
SENDER = "core.mail.sender"
PASSWORD = "core.mail.smtp_password"  # noqa: S105 - a setting key, not a secret

SETTINGS = (
    Setting(
        HOST,
        Kind.TEXT,
        "settings.mail.smtp_host",
        "mail",
        env=(PREFIX + "SMTP_HOST",),
        required=True,
        hint="settings.mail.smtp_host.hint",
    ),
    Setting(
        SECURITY,
        Kind.CHOICE,
        "settings.mail.smtp_security",
        "mail",
        default="tls",
        env=(PREFIX + "SMTP_SECURITY",),
        choices=tuple(DEFAULT_PORTS),
        hint="settings.mail.smtp_security.hint",
    ),
    Setting(
        PORT,
        Kind.NUMBER,
        "settings.mail.smtp_port",
        "mail",
        env=(PREFIX + "SMTP_PORT",),
        minimum=1,
        maximum=65535,
        hint="settings.mail.smtp_port.hint",
    ),
    Setting(
        USER,
        Kind.TEXT,
        "settings.mail.smtp_user",
        "mail",
        env=(PREFIX + "SMTP_USER",),
        required=True,
    ),
    Setting(
        PASSWORD,
        Kind.SECRET,
        "settings.mail.smtp_password",
        "mail",
        env=(PREFIX + "SMTP_PASSWORD_FILE",),
        credential="smtp-password",
        required=True,
        # Where the password goes: set on the server, these are locked too; changing one
        # clears a password saved on the page (it must be entered again for the new server).
        tied=(HOST, PORT, SECURITY, USER),
    ),
    Setting(
        SENDER,
        Kind.EMAIL,
        "settings.mail.sender",
        "mail",
        env=(PREFIX + "SENDER",),
        required=True,
        hint="settings.mail.sender.hint",
    ),
)


class MailError(RuntimeError):
    """Mail settings that do not work, or a send that failed. Never carries a secret."""


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    user: str
    sender: str
    password_file: Path | None
    security: str = "tls"
    # Reads the password at send time (a vault secret); wins over ``password_file``.
    password_reader: Callable[[], str | None] | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> MailSettings | None:
        """The mail settings in force (environment, saved, default), or None while one that
        is needed is missing or invalid: then MVD sends no mail and Settings says why."""
        if settings.invalid("mail"):
            return None
        host, user, sender = (settings.text(k) for k in (HOST, USER, SENDER))
        security = settings.text(SECURITY) or "tls"
        if not host or not user or not sender or security not in DEFAULT_PORTS:
            return None
        if not settings.resolved(PASSWORD).present:
            return None
        try:
            port = int(settings.value(PORT) or DEFAULT_PORTS[security])
        except (TypeError, ValueError):
            return None
        return cls(
            host,
            port,
            user,
            sender,
            None,
            security,
            password_reader=lambda: settings.secret(PASSWORD),
        )

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> MailSettings | None:
        env = os.environ if environ is None else environ

        def get(name: str) -> str:
            return env.get(PREFIX + name, "").strip()

        if not get("SMTP_HOST"):
            return None
        password = get("SMTP_PASSWORD_FILE")
        if not password and env.get("CREDENTIALS_DIRECTORY"):
            password = str(Path(env["CREDENTIALS_DIRECTORY"]) / "smtp-password")
        security = get("SMTP_SECURITY") or "tls"
        if security not in DEFAULT_PORTS:
            raise MailError("MVD_MAIL_SMTP_SECURITY is tls or starttls")
        if not password or not get("SMTP_USER") or not get("SENDER"):
            raise MailError(
                "mail needs MVD_MAIL_SMTP_USER, MVD_MAIL_SENDER and a password file or credential"
            )
        try:
            port = int(get("SMTP_PORT") or DEFAULT_PORTS[security])
        except ValueError:
            raise MailError("MVD_MAIL_SMTP_PORT is a number") from None
        return cls(
            get("SMTP_HOST"), port, get("SMTP_USER"), get("SENDER"), Path(password), security
        )


# A sender takes (recipient, subject, plain text) and, for a mail that has one, the same as HTML
# (:mod:`mvd.core.letter`). Tests pass their own.
Sender = Callable[..., None]


def deliver(settings: MailSettings, msg: EmailMessage) -> None:
    """Send one prepared message with these settings; the From address is set here. Raises
    :class:`MailError` (never with a secret in it). Monitoring's notices go through here too."""
    if msg["From"] is None:
        msg["From"] = settings.sender
    if msg["Message-ID"] is None:
        msg["Message-ID"] = make_msgid(domain=parseaddr(settings.sender)[1].rsplit("@", 1)[-1])
    accepted = False
    try:
        if settings.password_reader is not None:
            password = settings.password_reader() or ""
        elif settings.password_file is not None:
            password = settings.password_file.read_text().strip()
        else:
            password = ""
        if not password:
            raise MailError("no SMTP password")
        context = ssl.create_default_context()
        if settings.security == "starttls":
            with smtplib.SMTP(settings.host, settings.port, timeout=30) as smtp:
                smtp.starttls(context=context)
                smtp.login(settings.user, password)
                smtp.send_message(msg)
                accepted = True
        else:
            with smtplib.SMTP_SSL(
                settings.host, settings.port, context=context, timeout=30
            ) as smtp:
                smtp.login(settings.user, password)
                smtp.send_message(msg)
                accepted = True
    except (OSError, smtplib.SMTPException) as exc:
        if accepted:  # only the goodbye failed: sending it again would deliver it twice
            return
        raise MailError(f"sending failed: {type(exc).__name__}") from exc


def smtp_sender(settings: MailSettings) -> Sender:
    def send(recipient: str, subject: str, text: str, html: str = "") -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.sender
        msg["To"] = recipient
        msg["Auto-Submitted"] = "auto-generated"  # no out-of-office replies (RFC 3834)
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
        deliver(settings, msg)

    return send


def sender_from(settings: Settings) -> Sender | None:
    """The sender for the mail settings in force now, or None when mail is not set up."""
    found = MailSettings.from_settings(settings)
    return smtp_sender(found) if found else None
