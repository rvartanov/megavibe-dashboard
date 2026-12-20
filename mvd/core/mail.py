"""Mail from MVD itself: codes, recovery links and security notices (ADR 0010).

Settings come from the environment (``MVD_MAIL_<NAME>``); without ``MVD_MAIL_SMTP_HOST`` MVD
sends no mail and the mail parts of sign-in say they are unavailable. The password is read
from a file: ``MVD_MAIL_SMTP_PASSWORD_FILE``, or the systemd credential ``smtp-password``.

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
from email.utils import make_msgid
from pathlib import Path

PREFIX = "MVD_MAIL_"
DEFAULT_PORTS = {"tls": 465, "starttls": 587}


class MailError(RuntimeError):
    """Mail settings that do not work, or a send that failed. Never carries a secret."""


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    user: str
    sender: str
    password_file: Path
    security: str = "tls"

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


# A sender takes (recipient, subject, plain text). Tests pass their own.
Sender = Callable[[str, str, str], None]


def smtp_sender(settings: MailSettings) -> Sender:
    def send(recipient: str, subject: str, text: str) -> None:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = settings.sender
        msg["To"] = recipient
        msg["Message-ID"] = make_msgid(domain=settings.sender.rsplit("@", 1)[-1])
        msg.set_content(text)
        try:
            password = settings.password_file.read_text().strip()
            context = ssl.create_default_context()
            if settings.security == "starttls":
                with smtplib.SMTP(settings.host, settings.port, timeout=30) as smtp:
                    smtp.starttls(context=context)
                    smtp.login(settings.user, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP_SSL(
                    settings.host, settings.port, context=context, timeout=30
                ) as smtp:
                    smtp.login(settings.user, password)
                    smtp.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            raise MailError(f"sending failed: {type(exc).__name__}") from exc

    return send
