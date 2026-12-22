"""Monitor type `tls`: is the certificate valid, for the right name, and not about to expire.

Settings: host (required), port (443), warn_days (30), fail_days (7), timeout_seconds (10,
the total time).
The certificate is checked the way a browser would: trusted chain and matching name.
A certificate that fails that check is failed, whatever its dates.

A certificate is normally renewed with a third of its lifetime left. The day limits do not
fit one that is renewed later than ``warn_days`` before its end (an internal CA gives 12
hours, some public ones 6 or 45 days): it would warn although nothing is wrong. Such a one is
judged by its own lifetime, as the system domain does: a warning in its last sixth.
"""

from __future__ import annotations

import ssl
from datetime import UTC, datetime

from mvd.monitoring.model import Observation, Status
from mvd.monitoring.monitors import net
from mvd.monitoring.monitors.common import (
    EXPIRY_FIELDS,
    Field,
    plain_error,
    port_field,
    result,
    setting_int,
    timeout,
    timeout_field,
)
from mvd.monitoring.registry import Check

FIELDS = (
    Field("host", "text", required=True),
    port_field(443),
    *EXPIRY_FIELDS,
    timeout_field(),
)
RENEWAL_SHARE = 3  # renewed with this share of the lifetime left
SHORT_LIVED_SHARE = 6  # a short-lived certificate warns in this last share of its lifetime


def validate(check: Check) -> None:
    host = check.settings.get("host")
    if not isinstance(host, str) or not host or "/" in host:
        raise ValueError(f"check {check.id}: host must be a plain host name")
    warn = setting_int(check, "warn_days", 30)
    fail = setting_int(check, "fail_days", 7)
    if not 0 <= fail < warn:
        raise ValueError(f"check {check.id}: need 0 <= fail_days < warn_days")


def limits(lifetime_days: float | None, warn_days: int, fail_days: int) -> tuple[float, float]:
    """The days left at which this certificate warns and fails: the settings, or for a
    short-lived one the last sixth of its lifetime, with failed in the same proportion."""
    # A "90-day" certificate lives a second less, so a day of room.
    if (
        lifetime_days is None
        or lifetime_days <= 0
        or lifetime_days + 1 >= RENEWAL_SHARE * warn_days
    ):
        return warn_days, fail_days
    warn = lifetime_days / SHORT_LIVED_SHARE
    return warn, warn * fail_days / warn_days


def _lifetime(cert: dict[str, object], expires: datetime) -> float | None:
    """The whole lifetime in days; None when the certificate does not say its start."""
    if "notBefore" not in cert:
        return None
    starts = ssl.cert_time_to_seconds(str(cert["notBefore"]))
    return (expires.timestamp() - starts) / 86400


def judge(days_left: float, warn_days: float, fail_days: float) -> Status:
    if days_left <= fail_days:
        return Status.FAILED
    if days_left <= warn_days:
        return Status.DEGRADED
    return Status.HEALTHY


def _issuer(cert: dict[str, object]) -> str:
    for rdn in cert.get("issuer", ()):  # type: ignore[attr-defined]
        for key, value in rdn:
            if key in ("organizationName", "commonName"):
                return str(value)
    return "unknown"


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    host = str(check.settings["host"])
    port = setting_int(check, "port", 443)
    warn = setting_int(check, "warn_days", 30)
    fail = setting_int(check, "fail_days", 7)
    context = ssl.create_default_context()
    deadline = net.Deadline(timeout(check))
    try:
        sock = net.connect(host, port, deadline)
        try:
            with net.watchdog(sock, deadline):
                sock.settimeout(deadline.remaining())
                with context.wrap_socket(sock, server_hostname=host) as tls:
                    cert = tls.getpeercert()
        finally:
            sock.close()
    except ssl.SSLCertVerificationError as exc:
        reason = exc.verify_message or "verification failed"
        return result(
            check,
            now,
            Status.FAILED,
            f"Certificate not trusted: {reason}",
            f"Certificaat niet vertrouwd: {reason}",
        )
    except (OSError, ssl.SSLError) as exc:
        en, nl = plain_error(exc)
        return result(check, now, Status.FAILED, en, nl, facts={"error": type(exc).__name__})
    if not cert or "notAfter" not in cert:
        return result(
            check, now, Status.UNKNOWN, "No certificate details", "Geen certificaatgegevens"
        )
    expires = datetime.fromtimestamp(ssl.cert_time_to_seconds(str(cert["notAfter"])), tz=UTC)
    left = (expires - now).total_seconds() / 86400
    days = round(left, 1)
    lifetime = _lifetime(dict(cert), expires)
    own = limits(lifetime, warn, fail)
    status = judge(days if own == (warn, fail) else left, *own)
    if own == (warn, fail) or left >= 3:
        en, nl = f"{days:.0f} days", f"nog {days:.0f} dagen"
    else:  # hours matter here
        hours = round(left * 24)
        en, nl = f"{hours} hour{'' if hours == 1 else 's'}", f"nog {hours} uur"
    date = expires.date().isoformat()
    return result(
        check,
        now,
        status,
        f"Certificate valid until {date} ({en})",
        f"Certificaat geldig tot {date} ({nl})",
        metrics={"days_left": days},
        facts={"expires": date, "issuer": _issuer(dict(cert))},
    )
