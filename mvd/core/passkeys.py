"""Passkeys for people (WebAuthn), with the py_webauthn library.

A person adds a passkey while signed in and from then on signs in with it.
Agents and MCP clients keep bearer tokens.

- Relying parties: the server is started with a list of public https origins.
  The RP ID of a request is the host of the request's ``Origin``, and only an
  origin in that list counts. Each passkey stores the RP ID it was registered
  with and is verified against that one only, so passkeys moved in from
  another service keep their original RP ID (ADR 0001, migration gate).
- Each passkey owns a token row (a random secret that is never shown). A
  session started with the passkey is bound to that token, so removing the
  passkey revokes the token and ends its sessions.
- A challenge is single use: stored as SHA-256, valid for five minutes, bound
  to its purpose, its RP ID and (for sign-in) to a cookie of the browser that
  asked, and deleted as soon as an answer names it, also when the check then
  fails. The number of open challenges is capped per purpose: when the sign-in
  cap is full the oldest sign-in challenge is dropped (anonymous callers cannot
  starve anyone), registration refuses instead.
- The last way to sign in stays: a passkey is removed only while the person keeps another
  passkey or a password that works (:mod:`mvd.core.last_method`, issue 5). Recovery by mail
  or ``mvd link`` is a way back in, not a sign-in method, so it does not count.
- Sign-in answers must carry the user handle of the passkey (discoverable
  credentials) and it must equal the stored one. A credential id is unique per
  RP ID.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import re
import secrets
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import (
    base64url_to_bytes,
    bytes_to_base64url,
    parse_authentication_credential_json,
    parse_client_data_json,
    parse_registration_credential_json,
)
from webauthn.helpers.cose import COSEAlgorithmIdentifier
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from mvd.core.identity import Identities, Kind, Principal
from mvd.core.last_method import WorkingMethods
from mvd.core.sessions import SessionError, Sessions, digest, end_token_sessions, iso
from mvd.core.storage import Migration, Schema, Store, utc_now

CHALLENGE_MINUTES = 5
NAME_MAX = 60
MAX_PER_PERSON = 10
CREDENTIAL_MAX = 20_000  # a real answer is a few kB
OPEN_CHALLENGES_MAX = 1000  # unanswered challenges at once per purpose, for everyone
RP_NAME = "MVD"
ALGORITHMS = [
    COSEAlgorithmIdentifier.ECDSA_SHA_256,
    COSEAlgorithmIdentifier.EDDSA,
    COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256,
]
LOGIN, REGISTER = "login", "register"
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")  # one part of a host name

SCHEMA = Schema(
    "passkeys",
    (
        Migration(
            1,
            "passkeys and challenges",
            (
                """CREATE TABLE passkey (
                    id            TEXT PRIMARY KEY,
                    principal     TEXT NOT NULL REFERENCES principal(id),
                    credential_id TEXT NOT NULL,
                    public_key    BLOB NOT NULL,
                    sign_count    INTEGER NOT NULL DEFAULT 0,
                    user_handle   BLOB NOT NULL,
                    rp_id         TEXT NOT NULL,
                    name          TEXT NOT NULL,
                    token         TEXT NOT NULL REFERENCES token(id),
                    created_at    TEXT NOT NULL,
                    last_used_at  TEXT,
                    UNIQUE (rp_id, credential_id)
                ) STRICT""",
                "CREATE INDEX passkey_principal ON passkey (principal)",
                """CREATE TABLE passkey_challenge (
                    hash       TEXT PRIMARY KEY,
                    purpose    TEXT NOT NULL CHECK (purpose IN ('login', 'register')),
                    principal  TEXT,
                    binding    TEXT,
                    rp_id      TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                ) STRICT""",
                "CREATE INDEX passkey_challenge_expires ON passkey_challenge (expires_at)",
            ),
        ),
    ),
)


class OriginError(ValueError):
    """A configured origin is not a public https origin with a host name; it is the text."""


@dataclass(frozen=True)
class RelyingParty:
    """A configured origin and the RP ID that goes with it: its host, or a parent domain of
    it (``--origin URL=RPID``) so passkeys made on that domain work here too."""

    origin: str
    rp_id: str
    # A public entrance (``--public-origin``, ADR 0013 A): the same MVD, through two front
    # doors only (``mvd.core.public``).
    public: bool = False


def _rp_id(text: str, host: str) -> str:
    """The RP ID for ``host``: the host itself, or a parent domain of it with at least two
    labels (WebAuthn: a registrable suffix of the origin's host)."""
    rp_id = text.strip().lower().rstrip(".")
    labels = rp_id.split(".")
    if (rp_id == host or (host.endswith("." + rp_id) and len(labels) >= 2 and all(labels))) and all(
        _LABEL.fullmatch(label) for label in labels
    ):
        return rp_id
    raise OriginError(text)


def normalize_origin(value: str, schemes: tuple[str, ...] = ("https",)) -> str | None:
    """``scheme://host[:port]`` in lower case, or None when it is not a plain origin."""
    try:
        parts = urlsplit(value.strip())
        port = parts.port
        host = parts.hostname
    except ValueError:
        return None
    if (
        parts.scheme not in schemes
        or not host
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        return None
    if ":" in host:  # an IPv6 address keeps its brackets
        host = f"[{host}]"
    if port is None or (parts.scheme, port) in (("https", 443), ("http", 80)):
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


def https_host(host: str) -> str:
    """The host an https request was sent to, in lower case and without the default port:
    ``name:443`` and ``name`` are one address (RFC 9110 section 4.2.3), and some proxies
    write the port. Any other port stays, so it never equals the plain name."""
    name = host.lower()
    bare = name.removesuffix(":443")
    return bare if ":" not in bare or bare.endswith("]") else name


def _local_origin(text: str) -> str:
    """An https origin on the home network: a private IP address or a ``.local`` name. No
    other name counts, so a name that anyone can register never ends up here."""
    origin = normalize_origin(text)
    host = (urlsplit(origin).hostname if origin else None) or ""
    if origin is None:
        raise OriginError(text)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if labels[-1] == "local" and len(labels) >= 2 and all(_LABEL.fullmatch(x) for x in labels):
            return origin
        raise OriginError(text) from None
    if (
        not address.is_private
        or address.is_unspecified
        or address.is_loopback
        or address.is_multicast
        or address.is_link_local
        or getattr(address, "ipv4_mapped", None) is not None
    ):
        raise OriginError(text)
    # A browser writes an IPv6 address in its shortest form.
    return origin.replace(host, address.compressed, 1)


class Origins:
    """The public https origins this server answers for. Empty means no passkeys.

    ``local`` are the addresses of a local entrance (``--local-origin``, ADR 0013 A.5). They
    are kept apart: such an address has no relying party, so nothing that asks for an origin
    to build on (a passkey, a link, an OAuth issuer) can pick one up."""

    def __init__(
        self,
        origins: Iterable[str] = (),
        consent: str | None = None,
        public: Iterable[str] = (),
        local: Iterable[str] = (),
    ) -> None:
        self._rps: dict[str, RelyingParty] = {}
        for text in origins:
            address, _, rp_text = text.partition("=")
            origin = normalize_origin(address)
            host = urlsplit(origin).hostname if origin else None
            if origin is None or host is None:
                raise OriginError(text)
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                raise OriginError(text)
            rp_id = _rp_id(rp_text, host) if rp_text else host
            self._rps[origin] = RelyingParty(origin, rp_id)
        for text in public:
            normal = normalize_origin(text)
            if normal is None or normal not in self._rps:
                raise OriginError(text)
            self._rps[normal] = replace(self._rps[normal], public=True)
        if self._rps and all(rp.public for rp in self._rps.values()):
            # Someone has to be able to make a passkey and use the rest of MVD.
            raise OriginError(", ".join(public))
        self._local = frozenset(_local_origin(text) for text in local)
        if self._local and not self._rps:
            # Passkeys, links and OAuth need a real address next to it.
            raise OriginError(", ".join(sorted(self._local)))
        self._consent: str | None = None
        if consent is not None:
            normal = normalize_origin(consent)
            if normal is None or normal not in self._rps:
                raise OriginError(consent)
            self._consent = normal

    @property
    def consent(self) -> str | None:
        """The origin where a person decides on an OAuth request, when it is not the
        address the client used (a private address behind a public agent entrance)."""
        return self._consent

    @property
    def agents(self) -> str | None:
        """The origin an AI service connects to, when one is plainly meant for that: the only
        public entrance, or else, with a consent address set, the only other address. None
        when there is no such one: the pages then show the address the person is on."""
        public = [origin for origin, rp in self._rps.items() if rp.public]
        if public:
            return public[0] if len(public) == 1 else None
        if self._consent is None:
            return None
        others = [origin for origin in self._rps if origin != self._consent]
        return others[0] if len(others) == 1 else None

    @property
    def enabled(self) -> bool:
        return bool(self._rps)

    def __contains__(self, origin: object) -> bool:
        return isinstance(origin, str) and normalize_origin(origin) in self._rps

    def match(self, origin: str | None) -> RelyingParty | None:
        """The relying party for a request's ``Origin`` header, if it is configured."""
        normal = normalize_origin(origin) if origin else None
        return self._rps.get(normal) if normal else None

    def all(self) -> tuple[str, ...]:
        return tuple(self._rps)

    def rp_ids(self) -> frozenset[str]:
        return frozenset(rp.rp_id for rp in self._rps.values())

    def at(self, host: str | None) -> RelyingParty | None:
        """The configured origin a request with this ``Host`` header was sent to, if any."""
        wanted = https_host(host or "")
        for rp in self._rps.values():
            if urlsplit(rp.origin).netloc == wanted:
                return rp
        return None

    def public_host(self, host: str | None) -> bool:
        """Whether ``host`` (a ``Host`` header) names a public entrance. Only a hint on the
        private listener: what makes a request public is the listener it came in on
        (``mvd serve --public-listen``), never a header the caller chooses."""
        rp = self.at((host or "").strip())
        return rp is not None and rp.public

    def local_host(self, host: str | None) -> str | None:
        """The local entrance that ``host`` (a ``Host`` header) names, if any."""
        origin = f"https://{https_host((host or '').strip())}"
        return origin if origin in self._local else None

    def on_local(self, host: str | None) -> bool:
        """Whether a request with this ``Host`` header follows the local rules: once there is
        a local entrance, every host but the usual addresses. The home network reaches MVD
        then, so a made-up header must not open more ways in."""
        return bool(self._local) and self.at((host or "").strip()) is None


class PasskeyError(Exception):
    """Base class for passkey failures."""


class PasskeyFailed(PasskeyError):
    """The device's answer does not check out. No details go out."""

    def __init__(self, principal: Principal | None = None) -> None:
        super().__init__("the passkey could not be checked")
        self.principal = principal  # who it was meant for, when known (for the audit log)


class OtherPerson(PasskeyError):
    """A good passkey, but not of the person whose step it was to confirm."""

    def __init__(self, principal: Principal) -> None:
        super().__init__("the passkey belongs to somebody else")
        self.principal = principal  # whose it is, for the audit log


class PasskeyNotAllowed(PasskeyError):
    """Only people have passkeys."""


class PasskeyInvalid(PasskeyError):
    """The request is not acceptable (limit, size, duplicate)."""


class PasskeyNotFound(PasskeyError):
    """The person has no such passkey."""


class PasskeyLast(PasskeyError):
    """Removing this passkey would leave the person without a way to sign in."""

    def __init__(self) -> None:
        super().__init__(
            "this is your last way to sign in: add another passkey or a password first"
        )


def _check_size(credential: Any) -> str:
    text = credential if isinstance(credential, str) else json.dumps(credential)
    if len(text) > CREDENTIAL_MAX:
        raise PasskeyInvalid("credential too large")
    return text


def _person(who: Principal) -> None:
    if who.kind is not Kind.PERSON:
        raise PasskeyNotAllowed("passkeys are for people; agents use tokens")


class Passkeys:
    """Passkeys and their challenges in one store."""

    def __init__(
        self,
        store: Store,
        identities: Identities,
        sessions: Sessions,
        working: WorkingMethods,
    ) -> None:
        if SCHEMA.name not in {s.name for s in store.schemas}:
            raise ValueError("the store was opened without the passkeys schema")
        self._store = store
        self._identities = identities
        self._sessions = sessions
        self._working = working

    # -- challenges -------------------------------------------------------

    def _new_challenge(
        self, purpose: str, rp_id: str, principal_id: str | None, binding: str | None
    ) -> bytes:
        challenge = secrets.token_bytes(32)
        expires = iso(datetime.now(UTC) + timedelta(minutes=CHALLENGE_MINUTES))
        with self._store.transaction() as conn:
            conn.execute("DELETE FROM passkey_challenge WHERE expires_at < ?", (utc_now(),))
            (open_now,) = conn.execute(
                "SELECT COUNT(*) FROM passkey_challenge WHERE purpose = ?", (purpose,)
            ).fetchone()
            if open_now >= OPEN_CHALLENGES_MAX:
                if purpose != LOGIN:
                    raise PasskeyInvalid("too many passkey requests at once; try again in a minute")
                # Sign-in challenges come from anyone: make room by dropping the oldest.
                conn.execute(
                    "DELETE FROM passkey_challenge WHERE hash IN (SELECT hash FROM"
                    " passkey_challenge WHERE purpose = ? ORDER BY rowid LIMIT ?)",
                    (purpose, open_now - OPEN_CHALLENGES_MAX + 1),
                )
            conn.execute(
                "INSERT INTO passkey_challenge (hash, purpose, principal, binding, rp_id,"
                " expires_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    digest(challenge.hex()),
                    purpose,
                    principal_id,
                    digest(binding) if binding else None,
                    rp_id,
                    expires,
                ),
            )
        return challenge

    def _take_challenge(
        self,
        client_data: bytes,
        purpose: str,
        rp_id: str,
        principal_id: str | None,
        binding: str | None,
    ) -> bytes:
        """The challenge named in an answer, if it is ours, still valid and for this
        purpose, RP ID and person or browser. Always deleted once found."""
        try:
            challenge = parse_client_data_json(client_data).challenge
        except (WebAuthnException, ValueError, KeyError, TypeError):
            raise PasskeyFailed from None
        key = digest(challenge.hex())
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT purpose, principal, binding, rp_id, expires_at FROM passkey_challenge"
                " WHERE hash = ?",
                (key,),
            ).fetchone()
            if row is None:
                raise PasskeyFailed
            conn.execute("DELETE FROM passkey_challenge WHERE hash = ?", (key,))
        if (
            row[0] != purpose
            or row[3] != rp_id
            or row[4] < utc_now()
            or (purpose == REGISTER and (principal_id is None or row[1] != principal_id))
            or (purpose == LOGIN and (not binding or row[2] != digest(binding)))
        ):
            raise PasskeyFailed
        return challenge

    # -- registration -----------------------------------------------------

    def register_options(self, who: Principal, rp: RelyingParty) -> dict[str, Any]:
        """Options for ``navigator.credentials.create()``: a discoverable passkey."""
        _person(who)
        existing = self._credential_ids(who.id, rp.rp_id)
        if self._count(who.id) >= MAX_PER_PERSON:
            raise PasskeyInvalid(f"at most {MAX_PER_PERSON} passkeys per person")
        challenge = self._new_challenge(REGISTER, rp.rp_id, who.id, None)
        options = generate_registration_options(
            rp_id=rp.rp_id,
            rp_name=RP_NAME,
            user_id=who.id.encode(),
            user_name=who.name,
            user_display_name=who.name,
            challenge=challenge,
            timeout=CHALLENGE_MINUTES * 60 * 1000,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED,
            ),
            supported_pub_key_algs=ALGORITHMS,
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(c)) for c in existing
            ],
        )
        out: dict[str, Any] = json.loads(options_to_json(options))
        return out

    def register(
        self, who: Principal, rp: RelyingParty, credential: Any, name: str
    ) -> dict[str, Any]:
        """Check the device's answer and keep the passkey with the RP ID it was made for."""
        _person(who)
        name = (name or "").strip()[:NAME_MAX] or "Passkey"
        text = _check_size(credential)
        try:
            parsed = parse_registration_credential_json(text)
        except (WebAuthnException, ValueError, KeyError, TypeError):
            raise PasskeyFailed from None
        challenge = self._take_challenge(
            parsed.response.client_data_json, REGISTER, rp.rp_id, who.id, None
        )
        try:
            checked = verify_registration_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=rp.rp_id,
                expected_origin=rp.origin,
                require_user_verification=True,
                supported_pub_key_algs=ALGORITHMS,
            )
        except WebAuthnException:
            raise PasskeyFailed from None
        cred_id = bytes_to_base64url(checked.credential_id)
        if self._exists(rp.rp_id, cred_id) or self._count(who.id) >= MAX_PER_PERSON:
            raise PasskeyInvalid("this passkey is already added, or the limit is reached")
        # The passkey's own token: a secret nobody ever sees. It lives as long as a token can.
        token_id, _unused = self._identities.issue_token(who.id, f"passkey: {name}", 3650)
        pk_id = "pk_" + secrets.token_hex(8)
        now = utc_now()
        try:
            with self._store.transaction() as conn:
                if not self._working.has_any(conn, who.id):
                    self._working.drop_pending(conn, who.id)
                conn.execute(
                    "INSERT INTO passkey (id, principal, credential_id, public_key, sign_count,"
                    " user_handle, rp_id, name, token, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pk_id,
                        who.id,
                        cred_id,
                        checked.credential_public_key,
                        checked.sign_count,
                        who.id.encode(),
                        rp.rp_id,
                        name,
                        token_id,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            self._identities.revoke_token(token_id)
            raise PasskeyInvalid("this passkey is already added") from None
        return {"id": pk_id, "name": name, "created_at": now, "rp_id": rp.rp_id}

    # -- sign-in ----------------------------------------------------------

    def login_options(self, rp: RelyingParty) -> tuple[dict[str, Any], str]:
        """Options for ``navigator.credentials.get()`` and the browser binding value."""
        binding = secrets.token_urlsafe(32)
        challenge = self._new_challenge(LOGIN, rp.rp_id, None, binding)
        options = generate_authentication_options(
            rp_id=rp.rp_id,
            challenge=challenge,
            timeout=CHALLENGE_MINUTES * 60 * 1000,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        out: dict[str, Any] = json.loads(options_to_json(options))
        return out, binding

    def login(
        self,
        rp: RelyingParty,
        credential: Any,
        binding: str | None,
        *,
        remember: bool = False,
        device: str = "",
        replaces: str | None = None,
        confirms: str | None = None,
    ) -> tuple[str, Principal, datetime]:
        """Check a sign-in answer: ``(session id, person, session expiry)``. With ``confirms``
        (a principal id) only that person's passkey counts: for anybody else's no session
        starts (:class:`OtherPerson`), so the one that is there stays."""
        text = _check_size(credential)
        try:
            parsed = parse_authentication_credential_json(text)
        except (WebAuthnException, ValueError, KeyError, TypeError):
            raise PasskeyFailed from None
        challenge = self._take_challenge(
            parsed.response.client_data_json, LOGIN, rp.rp_id, None, binding
        )
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT id, principal, public_key, sign_count, user_handle, rp_id, token"
                " FROM passkey WHERE rp_id = ? AND credential_id = ?",
                (rp.rp_id, bytes_to_base64url(parsed.raw_id)),
            ).fetchone()
        if row is None:
            raise PasskeyFailed
        owner = self._identities.get(str(row[1]))
        # A passkey is only checked against the RP ID it was registered with.
        if owner is None or row[5] != rp.rp_id:
            raise PasskeyFailed(owner)
        try:
            checked = verify_authentication_response(
                credential=parsed,
                expected_challenge=challenge,
                expected_rp_id=str(row[5]),
                expected_origin=rp.origin,
                credential_public_key=bytes(row[2]),
                credential_current_sign_count=int(row[3]),
                require_user_verification=True,
            )
        except WebAuthnException:
            raise PasskeyFailed(owner) from None
        handle = parsed.response.user_handle
        # Discoverable credentials always answer with the user handle: require it.
        if not handle or not hmac.compare_digest(handle, bytes(row[4])):
            raise PasskeyFailed(owner)
        with self._store.transaction() as conn:
            # Only if nobody signed in with this passkey meanwhile: the counter we
            # checked against must still be the stored one (clone detection).
            moved = conn.execute(
                "UPDATE passkey SET sign_count = ?, last_used_at = ? WHERE id = ?"
                " AND sign_count = ?",
                (checked.new_sign_count, utc_now(), row[0], row[3]),
            ).rowcount
        if moved != 1:
            raise PasskeyFailed(owner)
        if confirms is not None and owner.id != confirms:
            raise OtherPerson(owner)
        try:
            return self._sessions.start(
                str(row[6]), remember=remember, device=device, replaces=replaces
            )
        except SessionError:
            raise PasskeyFailed(owner) from None

    # -- own passkeys -----------------------------------------------------

    def list_own(self, who: Principal) -> list[dict[str, Any]]:
        """The person's passkeys; ``last_method`` marks one that may not be removed now."""
        _person(who)
        mail = self._working.mail()
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT id, name, rp_id, created_at, last_used_at FROM passkey"
                " WHERE principal = ? ORDER BY created_at",
                (who.id,),
            ).fetchall()
            last = {str(r[0]) for r in rows if self._is_last(conn, who.id, str(r[0]), mail)}
        keys = ("id", "name", "rp_id", "created_at", "last_used_at")
        return [dict(zip(keys, r, strict=True)) | {"last_method": r[0] in last} for r in rows]

    def remove(self, who: Principal, pk_id: str) -> str:
        """Remove one of your own passkeys: its token is revoked, its sessions end.

        Refused with :class:`PasskeyLast` when no other working passkey or password
        remains (:mod:`mvd.core.last_method`). Returns the passkey's name.
        """
        _person(who)
        mail = self._working.mail()
        with self._store.transaction() as conn:
            row = conn.execute(
                "SELECT token, name FROM passkey WHERE id = ? AND principal = ?",
                (pk_id, who.id),
            ).fetchone()
            if row is None:
                raise PasskeyNotFound("no such passkey")
            if self._is_last(conn, who.id, pk_id, mail):
                raise PasskeyLast
            conn.execute(
                "UPDATE token SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (utc_now(), row[0]),
            )
            end_token_sessions(conn, str(row[0]))
            conn.execute("DELETE FROM passkey WHERE id = ?", (pk_id,))
        return str(row[1])

    def owns_token(self, token_id: str) -> bool:
        """Whether a passkey signs in on this token. Such a token goes with its passkey
        (:meth:`remove`), which keeps the last method and sends the notice."""
        with self._store.reading() as conn:
            row = conn.execute("SELECT 1 FROM passkey WHERE token = ?", (token_id,)).fetchone()
        return row is not None

    # -- helpers ----------------------------------------------------------

    def _is_last(self, conn: sqlite3.Connection, principal_id: str, pk_id: str, mail: bool) -> bool:
        # A passkey that does not work takes no way in with it, so it may always go.
        only = self._working.passkeys(conn, principal_id) == {pk_id}
        return only and not self._working.password(conn, principal_id, mail)

    def _count(self, principal_id: str) -> int:
        with self._store.reading() as conn:
            (count,) = conn.execute(
                "SELECT COUNT(*) FROM passkey WHERE principal = ?", (principal_id,)
            ).fetchone()
        return int(count)

    def _exists(self, rp_id: str, credential_id: str) -> bool:
        with self._store.reading() as conn:
            row = conn.execute(
                "SELECT 1 FROM passkey WHERE rp_id = ? AND credential_id = ?",
                (rp_id, credential_id),
            ).fetchone()
        return row is not None

    def _credential_ids(self, principal_id: str, rp_id: str) -> list[str]:
        with self._store.reading() as conn:
            rows = conn.execute(
                "SELECT credential_id FROM passkey WHERE principal = ? AND rp_id = ?",
                (principal_id, rp_id),
            ).fetchall()
        return [str(r[0]) for r in rows]
