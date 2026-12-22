"""Monitor type `site`: is a public website set up safely, seen from the public side.

Settings: url (required, the https address of a page that answers 200), internal_names (names
that must not answer on the public addresses, default none), timeout_seconds (30, the total
time).

Checked: at least TLS 1.2, post-quantum key exchange, plain HTTP that only redirects to https,
the security headers of the page, the same over IPv4 and IPv6 when the site has both, and that no
internal name answers. A gap is degraded, an
internal name that answers is failed, and a part that could not be measured makes the result
unknown (unless something failed). The site must resolve to public addresses, or this would
not be the public side.
"""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import re
import secrets
import socket
import ssl
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime

from mvd.monitoring.model import Observation, Status, worst
from mvd.monitoring.monitors import handshake, net
from mvd.monitoring.monitors.common import Field, plain_error, result, timeout, timeout_field
from mvd.monitoring.registry import Check

HTTP_PORT = 80
CONNECT_SECONDS = 3.0
PART_SECONDS = 5.0
PAGE_SECONDS = 10.0
MAX_BODY = 64 * 1024
MAX_INTERNAL_NAMES = 20
FIELDS = (
    Field("url", "text", required=True),
    Field("internal_names", "list"),
    timeout_field(30.0),
)
SETTINGS = frozenset(f.name for f in FIELDS)
MIN_HSTS_SECONDS = 365 * 24 * 3600
USER_AGENT = "mvd-monitoring/0"
# At least two labels, and the last one is not a number (that would be an address).
NAME_RE = re.compile(r"(?=.{1,253}\Z)([a-z0-9_-]{1,63}\.)+(?![0-9]+\Z)[a-z0-9-]{1,63}\Z")
# A frame-ancestors source that lets every site in, with or without a scheme and a port.
ANY_SOURCE_RE = re.compile(r"(https?:)?(//)?(\*(:[0-9*]+)?)?/?\Z")
# Refused outright: forbidden, or "not a name of mine" (misdirected request).
REFUSALS = frozenset({403, 421})
WEAK_REFERRER = frozenset({"unsafe-url", "no-referrer-when-downgrade"})
REFERRER_POLICIES = WEAK_REFERRER | {
    "no-referrer",
    "same-origin",
    "origin",
    "strict-origin",
    "origin-when-cross-origin",
    "strict-origin-when-cross-origin",
}


# What tells one answer from another: status, redirect target, header names, body digest.
Seen = tuple[int, str, tuple[str, ...], str]


class Unreachable(OSError):
    """This machine has no route to the address, so nothing is known about it."""


@dataclass
class Findings:
    """What is wrong or could not be measured, each as ``(status, en, nl)``."""

    items: list[tuple[Status, str, str]] = field(default_factory=list)

    def add(self, status: Status, en: str, nl: str) -> None:
        self.items.append((status, en, nl))

    def gap(self, en: str, nl: str) -> None:
        self.add(Status.DEGRADED, en, nl)

    def unmeasured(self, en: str, nl: str) -> None:
        self.add(Status.UNKNOWN, f"Not measured: {en}.", f"Niet gemeten: {nl}.")


def _context() -> ssl.SSLContext:
    """How the site itself is visited: a trusted certificate for the right name, TLS 1.2 up.
    Replaced in tests."""
    return ssl.create_default_context()


def _any_certificate() -> ssl.SSLContext:
    """For asking whether an internal name answers at all: any answer counts, also one with a
    certificate that a browser would refuse. Nothing but the question itself is sent."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def validate(check: Check) -> None:
    timeout(check)
    unknown = sorted(set(check.settings) - SETTINGS)
    if unknown:  # a mistyped internal_names would silently switch that part off
        raise ValueError(f"check {check.id}: unknown setting {unknown[0]!r}")
    url = check.settings.get("url")
    try:
        parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
        fits = parts.scheme == "https" and parts.username is None and parts.port != 0
        host = parts.hostname or ""
    except ValueError:
        fits, host = False, ""
    if not fits or not NAME_RE.match(host):
        raise ValueError(f"check {check.id}: url must be an https:// address with a host name")
    names = check.settings.get("internal_names", [])
    if not isinstance(names, list) or len(names) > MAX_INTERNAL_NAMES:
        raise ValueError(
            f"check {check.id}: internal_names must be a list of at most {MAX_INTERNAL_NAMES}"
        )
    for name in names:
        if not isinstance(name, str) or not NAME_RE.match(name.lower()):
            raise ValueError(f"check {check.id}: internal_names must hold plain host names")
        if name.lower() == host:
            raise ValueError(f"check {check.id}: the site itself cannot be an internal name")


# -- the headers of the page -----------------------------------------------------------------


def _policies(value: str) -> list[dict[str, list[str]]]:
    """The policies of a Content-Security-Policy header. A browser enforces all of them, and
    of a directive that is repeated within one policy only the first."""
    policies = []
    for policy in value.lower().split(","):
        directives: dict[str, list[str]] = {}
        for part in policy.split(";"):
            words = part.split()
            if words:
                directives.setdefault(words[0], words[1:])
        if directives:
            policies.append(directives)
    return policies


def _blocks_eval(policy: dict[str, list[str]]) -> bool:
    sources = policy.get("script-src", policy.get("default-src"))
    return sources is not None and "'unsafe-eval'" not in sources


def _limits_framing(policy: dict[str, list[str]]) -> bool:
    sources = policy.get("frame-ancestors")
    return sources is not None and not any(ANY_SOURCE_RE.match(s) for s in sources)


def _words(value: str) -> list[str]:
    return [w.strip().lower() for w in value.split(",") if w.strip()]


def judge_headers(headers: dict[str, str], findings: Findings) -> None:
    """Add a finding for every security header that is missing or too weak."""
    # Only the first header counts for a browser (RFC 6797); a comma cannot be inside one.
    hsts = headers.get("strict-transport-security", "").split(",")[0]
    age = re.search(r'(?:^|;)\s*max-age\s*=\s*"?(\d{1,12})"?\s*(?:;|$)', hsts, re.IGNORECASE)
    if age is None or int(age[1]) < MIN_HSTS_SECONDS:
        findings.gap(
            "Strict-Transport-Security is missing or shorter than a year.",
            "Strict-Transport-Security ontbreekt of is korter dan een jaar.",
        )
    policies = _policies(headers.get("content-security-policy", ""))
    if not policies:
        findings.gap("Content-Security-Policy is missing.", "Content-Security-Policy ontbreekt.")
    elif not any(_blocks_eval(p) for p in policies):
        findings.gap(
            "Content-Security-Policy allows unsafe-eval.",
            "Content-Security-Policy staat unsafe-eval toe.",
        )
    frames = _words(headers.get("x-frame-options", ""))
    if not any(_limits_framing(p) for p in policies) and not (
        # Browsers skip X-Frame-Options when the policy has frame-ancestors of its own.
        frames
        and set(frames) <= {"deny", "sameorigin"}
        and not any("frame-ancestors" in p for p in policies)
    ):
        findings.gap(
            "Other sites can show this page in a frame.",
            "Andere sites kunnen deze pagina in een frame tonen.",
        )
    if _words(headers.get("x-content-type-options", ""))[:1] != ["nosniff"]:
        findings.gap("X-Content-Type-Options is missing.", "X-Content-Type-Options ontbreekt.")
    # A browser uses the last value it knows.
    known = [w for w in _words(headers.get("referrer-policy", "")) if w in REFERRER_POLICIES]
    if not known or known[-1] in WEAK_REFERRER:
        findings.gap(
            "Referrer-Policy is missing or too weak.", "Referrer-Policy ontbreekt of is te zwak."
        )


# -- the entrance itself ---------------------------------------------------------------------


def _open(address: str, port: int, deadline: net.Deadline) -> bool:
    """Whether the address takes connections on this port; :class:`Unreachable` when this
    machine cannot tell (no IPv6 here)."""
    part = deadline.within(CONNECT_SECONDS)
    try:
        net.connect(address, port, part).close()
    except OSError as exc:
        if exc.errno in (errno.ENETUNREACH, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT):
            raise Unreachable from exc
        deadline.remaining()  # out of time altogether is not an answer
        return False
    return True


def _check_tls(
    host: str, address: str, port: int, deadline: net.Deadline, findings: Findings
) -> dict[str, str | int | float | bool]:
    facts: dict[str, str | int | float | bool] = {}
    try:
        old = handshake.old_tls(host, address, port, deadline.within(PART_SECONDS))
        facts["old_tls"] = old
        if old:
            findings.gap("Accepts TLS older than 1.2.", "Accepteert TLS ouder dan 1.2.")
    except OSError:
        findings.unmeasured("the oldest TLS version", "de oudste TLS-versie")
    try:
        quantum = handshake.post_quantum(host, address, port, deadline.within(PART_SECONDS))
        facts["post_quantum"] = quantum
        if not quantum:
            findings.gap(
                "No post-quantum key exchange (X25519MLKEM768).",
                "Geen post-quantum sleuteluitwisseling (X25519MLKEM768).",
            )
    except OSError:
        findings.unmeasured("the post-quantum key exchange", "de post-quantum sleuteluitwisseling")
    return facts


def _get(
    url: str,
    address: str,
    deadline: net.Deadline,
    context: ssl.SSLContext,
    seconds: float = PART_SECONDS,
) -> net.Response:
    return net.get(
        url,
        deadline.within(seconds),
        headers={"User-Agent": USER_AGENT},
        max_bytes=MAX_BODY,
        context=context,
        address=address,
    )


def _to_https(answer: net.Response) -> bool:
    target = answer.headers.get("location", "").strip().lower()
    return answer.status in net.REDIRECT_CODES and target.startswith("https://")


def _check_plain_http(host: str, address: str, deadline: net.Deadline, findings: Findings) -> None:
    try:
        if not _open(address, HTTP_PORT, deadline):
            return  # no plain HTTP at all is fine too
        answer = _get(f"http://{host}:{HTTP_PORT}/", address, deadline, _any_certificate())
    except ConnectionError:
        return
    except OSError:
        findings.unmeasured("plain HTTP", "gewoon HTTP")
        return
    if not _to_https(answer):
        findings.gap(
            "Plain HTTP does not redirect to https.", "Gewoon HTTP stuurt niet door naar https."
        )


# -- internal names --------------------------------------------------------------------------


def _seen(answer: net.Response, name: str) -> Seen:
    """What of an answer says which page it is, with the name that was asked taken out."""

    def plain(text: str) -> str:
        return text.lower().replace(name, "")

    body = answer.body.decode("latin-1")
    return (
        answer.status,
        plain(answer.headers.get("location", "")),
        tuple(sorted(answer.headers)),
        hashlib.sha256(plain(body).encode()).hexdigest() if body else "",
    )


def _shown(name: str, address: str, port: int, deadline: net.Deadline) -> Seen | None:
    """The answer to a name, None when the server refuses it."""
    secure = port != HTTP_PORT
    url = f"{'https' if secure else 'http'}://{name}:{port}/"
    try:
        answer = _get(url, address, deadline, _any_certificate())
    except (ConnectionError, ssl.SSLError):
        return None
    if answer.status in REFUSALS:
        return None
    # On to https, which is asked separately. A redirect to anywhere else is an answer.
    if not secure and _to_https(answer):
        return None
    return _seen(answer, name)


def answers(
    name: str, address: str, port: int, deadline: net.Deadline, site: Seen | None = None
) -> bool:
    """Whether a server gives a name of ours more than a refusal.

    An error, a redirect or an empty page is a refusal when a made-up name next to it gets
    exactly the same. A real page or a sign-in is always an answer, also when every name gets
    it (the default may be the internal app), unless it is the public ``site`` itself.
    """
    shown = _shown(name, address, port, deadline)
    if shown is None or shown == site:
        return False
    status, _location, _headers, body = shown
    if status == 401 or (200 <= status < 300 and body):
        return True
    made_up = f"mvd-{secrets.token_hex(6)}.{name.split('.', 1)[1]}"
    return _shown(made_up, address, port, deadline) != shown


def _check_internal(
    names: list[str],
    addresses: list[str],
    port: int,
    deadline: net.Deadline,
    findings: Findings,
    site: Seen | None,
) -> None:
    known: dict[tuple[str, int], bool] = {}

    def exposed(name: str) -> bool:
        try:
            own = net.resolve(name, port, deadline.within(PART_SECONDS))
        except socket.gaierror as exc:
            if exc.errno == socket.EAI_AGAIN:
                raise
            own = []  # no public DNS for an internal name is as it should be
        unsure: OSError | None = None
        for address in dict.fromkeys([*addresses, *(a for a in own if net.is_public(a))]):
            for at in (port, HTTP_PORT):
                try:
                    if (address, at) not in known:
                        known[address, at] = _open(address, at, deadline)
                    if known[address, at] and answers(name, address, at, deadline, site):
                        return True
                except OSError as exc:
                    unsure = exc  # another address may still give a clear answer
        if unsure is not None:
            raise unsure
        return False

    found, unsure = [], []
    for name in names:
        try:
            if exposed(name):
                found.append(name)
        except OSError:
            unsure.append(name)
    if found:
        listed = ", ".join(found)
        findings.add(
            Status.FAILED,
            f"Internal name answers on the public side: {listed}.",
            f"Interne naam antwoordt aan de publieke kant: {listed}.",
        )
    if unsure:
        listed = ", ".join(unsure)
        findings.unmeasured(f"internal names {listed}", f"interne namen {listed}")


# -- the check -------------------------------------------------------------------------------


@dataclass
class Side:
    """What was seen over IPv4 or over IPv6."""

    label: str
    findings: Findings = field(default_factory=Findings)
    facts: dict[str, str | int | float | bool] = field(default_factory=dict)
    page: net.Response | None = None


def _look(
    url: str, host: str, port: int, side: Side, addresses: list[str], total: net.Deadline
) -> None:
    """Judge the site over one address family, at its first address that connects."""
    findings = side.findings
    try:
        for address in addresses:
            if _open(address, port, total):
                break
        else:
            # The reason, from the address itself.
            address = addresses[0]
            net.connect(address, port, total.within(CONNECT_SECONDS)).close()
        side.page = _get(url, address, total, _context(), PAGE_SECONDS)
    except ssl.SSLCertVerificationError as exc:
        reason = exc.verify_message or "verification failed"
        findings.add(
            Status.FAILED,
            f"Certificate not trusted: {reason}.",
            f"Certificaat niet vertrouwd: {reason}.",
        )
        return
    except Unreachable:
        findings.unmeasured(
            f"{side.label}, this machine has none", f"{side.label}, deze machine heeft dat niet"
        )
        return
    except OSError as exc:
        findings.add(Status.FAILED, *plain_error(exc))
        side.facts["error"] = type(exc).__name__
        return
    side.facts["status_code"] = side.page.status
    if side.page.status == 200:
        judge_headers(side.page.headers, findings)
    else:
        findings.unmeasured(
            f"the headers, because the page answered {side.page.status}",
            f"de headers, want de pagina antwoordde {side.page.status}",
        )
    side.facts |= _check_tls(host, address, port, total, findings)
    _check_plain_http(host, address, total, findings)


def _merge(sides: list[Side]) -> Findings:
    """One list: what holds for every side once, the rest with the side it holds for."""
    merged = Findings()
    for side in sides:
        for item in side.findings.items:
            if all(item in other.findings.items for other in sides):
                if item not in merged.items:
                    merged.items.append(item)
            else:
                status, en, nl = item
                merged.add(status, f"{side.label}: {en}", f"{side.label}: {nl}")
    pages = [s.page for s in sides if s.page is not None]
    if len({(p.status, p.headers.get("content-type")) for p in pages}) > 1:
        merged.gap(
            "IPv4 and IPv6 do not give the same answer.",
            "IPv4 en IPv6 geven niet hetzelfde antwoord.",
        )
    return merged


def run(check: Check, now: datetime) -> Observation:
    validate(check)
    url = str(check.settings["url"])
    parts = urllib.parse.urlsplit(url)
    host, port = str(parts.hostname), parts.port or 443
    names = list(dict.fromkeys(str(n).lower() for n in check.settings.get("internal_names", [])))
    deadline = net.Deadline(timeout(check, 30.0))
    try:
        addresses = net.resolve(host, port, deadline.within(PART_SECONDS))
    except OSError as exc:
        en, nl = plain_error(exc)
        return result(check, now, Status.FAILED, en, nl, facts={"error": type(exc).__name__})
    if not all(net.is_public(a) for a in addresses):
        # Measured from inside, so nothing can be said about the public side.
        en, nl = plain_error(net.NotPublic())
        return result(check, now, Status.UNKNOWN, en, nl)

    sides = []
    for label, version in (("IPv4", 4), ("IPv6", 6)):
        family = [a for a in addresses if ipaddress.ip_address(a).version == version]
        if family:
            side = Side(label)
            _look(url, host, port, side, family, deadline)
            sides.append(side)
    findings = _merge(sides)
    facts: dict[str, str | int | float | bool] = {}
    for side in sides:
        for fact, value in side.facts.items():
            worse = fact == "old_tls"  # the flag that is bad when true
            if isinstance(value, bool) and fact in facts:
                both = (value, bool(facts[fact]))
                facts[fact] = any(both) if worse else all(both)
            else:
                facts.setdefault(fact, value)
    facts["ipv6"] = any(s.label == "IPv6" for s in sides)
    if names:
        page = next((s.page for s in sides if s.page is not None), None)
        site = _seen(page, host) if page is not None and parts.path in ("", "/") else None
        _check_internal(names, addresses, port, deadline, findings, site)
    if not findings.items:
        return result(check, now, Status.HEALTHY, "Set up safely", "Veilig ingesteld", facts=facts)
    items = sorted(findings.items, key=lambda i: i[0].rank, reverse=True)
    return result(
        check,
        now,
        worst([i[0] for i in items]),
        " ".join(i[1] for i in items),
        " ".join(i[2] for i in items),
        metrics={"findings": len(items)},
        facts=facts,
    )
