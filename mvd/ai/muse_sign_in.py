"""The sign-in of MVD at the server that talks with Muse (ADR 0029 decision 8): OAuth as a client
of its own, for the one person who gave it. The pair of tokens is in the vault with the address it
belongs to. Every renewal gives a new pair and ends the old one, so one at a time renews: it reads
the pair again first, and keeps the new one before anything uses it."""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from mvd.ai import wire
from mvd.ai.patience import patiently
from mvd.core.aiport import ModelError
from mvd.core.paths import ensure_private_file
from mvd.core.settings import NoSecretStore, SettingError, Settings

log = logging.getLogger("mvd.ai")

ADDRESS = "ai.muse.address"
SIGN_IN = "ai.muse.sign_in"
LOCK_FILE = "ai-muse.lock"
PATIENCE = 20.0
LATE = 40.0  # for a new pair that comes after whoever asked stopped waiting; under LOCK_WAIT
LOCK_WAIT = 45.0  # above what a renewal of somebody else takes
SOON = 180  # an access that ends within this is renewed first: longer than a call can take
DAILY = 86_400  # also when nobody asks anything: an old pair ends after a while
LOOK = 3600.0  # how often is looked whether that day is over
MINUTES = 600  # to sign in and say yes there
STATE = re.compile(r"[A-Za-z0-9_-]{20,100}")
CODE = re.compile(r"[\x21-\x7e]{1,1000}")
_ENDS = {"invalid_grant", "invalid_client", "unauthorized_client"}


def address(text: str) -> str:
    """https only: the sign-in goes there too."""
    wrong = SettingError("an address as https://muse.example.test/mcp")
    try:
        parts = urlsplit(text)
        host, _ = parts.hostname, parts.port
    except ValueError:
        raise wrong from None
    if parts.scheme != "https" or not host or parts.username or parts.password:
        raise wrong
    if parts.query or parts.fragment or re.search(r"\s", text):
        raise wrong
    return f"https://{parts.netloc.lower()}{parts.path.rstrip('/') or '/mcp'}"


@dataclass(frozen=True)
class Pair:
    address: str
    client: str
    person: str  # the id of whoever signed in: only their questions go there
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    until: float  # when the access ends
    since: float  # when this pair was given
    ends: str = ""  # where it can be ended
    renews: str = ""
    over: bool = False  # that server does not take it any more: only whose it was still counts


@dataclass(frozen=True)
class _Asked:
    """A sign-in that somebody is doing in the browser now."""

    person: str
    address: str
    client: str
    back: str
    verifier: str = field(repr=False)
    token: str
    ends: str
    until: float


class SignIn:
    # Of a sign-in that is going on; a restart of MVD ends it, and then one starts again.
    asked: dict[str, _Asked]

    def __init__(
        self, settings: Settings, folder: Path, now: Callable[[], float] = time.time
    ) -> None:
        self._settings = settings
        self._folder = folder
        self._now = now
        self._looked = -LOOK
        self._unkept: Pair | None = None  # a new pair that the vault did not take yet
        self.asked = {}

    # -- the pair ---------------------------------------------------------------------

    def pair(self) -> Pair | None:
        """The sign-in for the address as it is now."""
        raw = self._settings.secret(SIGN_IN)
        try:
            found = Pair(**json.loads(raw)) if raw else None
        except (ValueError, TypeError):
            return None
        if found is None or found.address != self._settings.text(ADDRESS):
            return None
        new = self._unkept
        # Not when another process did it again meanwhile: then what is kept is the newer one.
        if new is not None and new.client == found.client and new.since > found.since:
            return new
        return found

    def fresh(self, person: str, used: str = "") -> Pair:
        """A pair with an access that works for a while. ``used``: one that was just refused."""
        pair = self.pair()
        if pair is None or pair.person != person or pair.over:
            raise ModelError("signed_out", free=True)
        if pair.access != used and pair.until - self._now() > SOON and self._unkept is None:
            return pair
        pair = self._renew(lambda p: p.access == used or p.until - self._now() <= SOON)
        if pair is None or pair.person != person or pair.over:
            raise ModelError("signed_out", free=True)
        return pair

    def tend(self) -> None:
        """Renew once a day, also without use."""
        if time.monotonic() - self._looked < LOOK:
            return
        self._looked = time.monotonic()

        def old(pair: Pair) -> bool:
            return self._now() - pair.since > DAILY

        pair = self.pair()
        if pair is not None and not pair.over and (old(pair) or self._unkept):
            try:
                self._renew(old)
            except ModelError as exc:
                log.warning("the sign-in at Muse was not renewed: %s", exc.code)

    def _renew(self, needed: Callable[[Pair], bool]) -> Pair | None:
        """Nobody waits long for it, but it goes on by itself and keeps the lock: a new pair that
        comes late is the only one that works then, so it may not get lost."""
        try:
            return patiently(lambda left: self._renewed(needed, left), _always, seconds=PATIENCE)
        except ModelError as exc:
            raise ModelError(exc.code, free=True) from None  # no question was in it

    def _renewed(self, needed: Callable[[Pair], bool], left: threading.Event) -> Pair | None:
        with self._alone():
            pair = self.pair()  # somebody else can have done it meanwhile
            if pair is not None and pair is self._unkept:
                self._keep_new(pair)
            if pair is not None:  # else the vault may not say it now: then what is held stays
                self._unkept = None
            if pair is None or pair.over or not needed(pair):
                return pair
            if left.is_set():  # it waited for the lock too long: signing out may be next in line
                raise ModelError("provider_unreachable", free=True)
            try:
                new = _tokens(
                    pair.renews,
                    {
                        "grant_type": "refresh_token",
                        "refresh_token": pair.refresh,
                        "client_id": pair.client,
                        "resource": pair.address,
                    },
                    LATE,
                )
            except ModelError as exc:
                if exc.code == "signed_out":
                    # It will never work again. Whose it was stays, so that everybody gets the
                    # fallback and the card asks for a new sign-in.
                    log.warning("the sign-in at Muse has ended")
                    try:
                        self._keep(replace(pair, access="", refresh="", over=True))
                    except Exception as why:  # noqa: BLE001 (the next question finds it again)
                        log.error("that could not be kept: %s", type(why).__name__)
                raise
            now, lasts = self._now(), new.pop("lasts")
            kept = replace(pair, **new, since=now, until=now + lasts)
            if self._settings.text(ADDRESS) != pair.address:  # changed just now
                _end(kept)
                raise ModelError("signed_out", free=True)
            self._keep_new(kept)
            return kept

    def _keep_new(self, pair: Pair) -> None:
        """The one before it does not work any more, so a pair that the vault does not take is
        held here and offered again, and not used before it is kept."""
        self._unkept = pair
        try:
            self._keep(pair)
        except Exception as exc:  # noqa: BLE001 (whatever the vault has: nothing may be lost)
            log.error("the new sign-in at Muse could not be kept: %s", type(exc).__name__)
            raise ModelError("provider_unreachable", free=True) from None
        self._unkept = None

    def _keep(self, pair: Pair) -> None:
        self._settings.save(SIGN_IN, json.dumps(asdict(pair)), pair.person)

    @contextmanager
    def _alone(self) -> Iterator[None]:
        path = ensure_private_file(self._folder / LOCK_FILE)
        fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | os.O_CLOEXEC)
        try:
            end = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise ModelError("provider_unreachable", free=True) from None
                    time.sleep(0.1)
            yield  # closing the file lets go of it
        finally:
            os.close(fd)

    # -- signing in ---------------------------------------------------------------------

    def begin(self, person: str, back: str) -> str:
        """Where the browser goes to sign in and say yes; it comes back at ``back``."""
        there = self._settings.text(ADDRESS)
        if not there:
            raise ModelError("no_address", free=True)
        if not self._settings.secrets_available():
            raise NoSecretStore(SIGN_IN)
        found = _places(there)
        made = _post(
            found["registration_endpoint"],
            body={
                "client_name": "MVD",
                "redirect_uris": [back],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        client = made.get("client_id")
        if not isinstance(client, str) or not CODE.fullmatch(client):
            raise ModelError("provider_failed", free=True)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = self._now()
        # One at a time for each person, and nothing that is over.
        self.asked = {k: a for k, a in self.asked.items() if a.until > now and a.person != person}
        self.asked[_digest(state)] = _Asked(
            person=person,
            address=there,
            client=client,
            back=back,
            verifier=verifier,
            token=found["token_endpoint"],
            ends=found.get("revocation_endpoint", ""),
            until=now + MINUTES,
        )
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        asks = {
            "response_type": "code",
            "client_id": client,
            "redirect_uri": back,
            "state": state,
            "code_challenge": challenge.rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "resource": there,
        }
        if found["scope"]:
            asks["scope"] = found["scope"]
        return f"{found['authorization_endpoint']}?{urlencode(asks)}"

    def exchange(self, person: str, state: str, code: str) -> Pair:
        """The pair for the code that came back, once, and only for who began. Not kept yet."""
        asked = self.asked.get(_digest(state))
        if asked is None or asked.person != person or asked.until < self._now():
            raise ModelError("not_asked", free=True)
        del self.asked[_digest(state)]
        if asked.address != self._settings.text(ADDRESS):
            raise ModelError("not_asked", free=True)
        new = _tokens(
            asked.token,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": asked.back,
                "client_id": asked.client,
                "code_verifier": asked.verifier,
                "resource": asked.address,
            },
        )
        now, lasts = self._now(), new.pop("lasts")
        return Pair(
            address=asked.address,
            client=asked.client,
            person=person,
            until=now + lasts,
            since=now,
            ends=asked.ends,
            renews=asked.token,
            **new,
        )

    def keep(self, pair: Pair, kept: Callable[[Callable[[], None]], None]) -> None:
        """Keep a new sign-in and end the one before it. ``kept`` runs the change with the right
        and the audit log around it."""
        ours, before = False, None  # whether it can still be the one that is kept here
        try:
            with self._alone():
                before = self.pair()

                def save() -> None:
                    if self._settings.text(ADDRESS) != pair.address:
                        raise ModelError("not_asked", free=True)
                    self._keep(pair)

                try:
                    kept(save)
                except BaseException:
                    ours = not self._put_back(pair, before)
                    raise
                self._unkept = None
        except BaseException:
            # Nobody has the other one here, so it must not stay open there.
            other = before if ours else pair
            if other is not None:
                _end(other)
            raise
        if before is not None:
            _end(before)

    def _put_back(self, pair: Pair, before: Pair | None) -> bool:
        """The vault can have taken ``pair`` before the rest failed. Whether it is not there."""
        if self.pair() != pair:
            return True
        try:
            if before is None:
                self._settings.clear(SIGN_IN)
            else:
                self._keep(before)
        except Exception as exc:  # noqa: BLE001 (then the new one is what works)
            log.error("the sign-in before could not be put back: %s", type(exc).__name__)
            return False
        return True

    def end(self, kept: Callable[[Callable[[], None]], None]) -> bool:
        """Forget the sign-in here, and end it there; False when that server did not say so."""
        with self._alone():
            before = self.pair()

            def forget() -> None:
                self._settings.clear(SIGN_IN)

            kept(forget)
            self._unkept = None
        return before is None or _end(before)


def _digest(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _end(pair: Pair) -> bool:
    if pair.over:
        return True
    if not pair.ends:
        return False
    try:
        _post(pair.ends, form={"token": pair.refresh, "client_id": pair.client})
    except ModelError as exc:
        log.warning("an earlier sign-in at Muse was not ended there: %s", exc.code)
        return False
    return True


def _places(there: str) -> dict[str, str]:
    """The addresses of the sign-in: all on the server that was filled in, or none."""
    parts = urlsplit(there)
    home = f"https://{parts.netloc}"
    said = wire.get(f"{home}/.well-known/oauth-authorization-server", "", PATIENCE)
    found = {"scope": ""}
    for name in (
        "authorization_endpoint",
        "token_endpoint",
        "registration_endpoint",
        "revocation_endpoint",
    ):
        place = said.get(name)
        if place is None and name == "revocation_endpoint":
            continue
        if not isinstance(place, str) or not _here(place, home):
            raise ModelError("other_address", free=True)
        found[name] = place
    scopes = said.get("scopes_supported")
    if isinstance(scopes, list):
        found["scope"] = " ".join(s for s in scopes[:10] if isinstance(s, str) and s.isascii())
    return found


def _here(place: str, home: str) -> bool:
    return re.fullmatch(re.escape(home) + r"/[A-Za-z0-9._~/-]*", place) is not None


def _tokens(place: str, form: Mapping[str, str], seconds: float | None = None) -> dict[str, Any]:
    said = _post(place, form=form, seconds=seconds)
    access, refresh = said.get("access_token"), said.get("refresh_token")
    lasts = said.get("expires_in")
    if not isinstance(lasts, int) or isinstance(lasts, bool) or not 0 < lasts <= 366 * DAILY:
        lasts = 3600
    for token in (access, refresh):
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{8,4000}", token):
            raise ModelError("provider_failed", free=True)
    return {"access": access, "refresh": refresh, "lasts": lasts}


def _post(
    place: str,
    *,
    form: Mapping[str, str] | None = None,
    body: Mapping[str, Any] | None = None,
    seconds: float | None = None,
) -> dict[str, Any]:
    """What the server answers, within ``PATIENCE`` (or ``seconds``) also when it sends a little at
    a time; its words never go further than this."""
    try:
        return patiently(
            lambda given_up: _posted(place, form, body, given_up, seconds or PATIENCE),
            _always,
            seconds=seconds or PATIENCE,
        )
    except ModelError as exc:
        raise ModelError(exc.code, free=True) from None  # no question was in it


def _always() -> bool:
    return True


def _posted(
    place: str,
    form: Mapping[str, str] | None,
    body: Mapping[str, Any] | None,
    given_up: threading.Event,
    patience: float,
) -> dict[str, Any]:
    try:
        with (
            wire._client(patience) as http,
            http.stream(
                "POST",
                place,
                data=dict(form) if form is not None else None,
                json=dict(body) if body is not None else None,
                headers={"Accept": "application/json", "Accept-Encoding": "identity"},
            ) as answer,
        ):
            raw = bytearray()
            for chunk in answer.iter_raw():
                raw += chunk
                if len(raw) > wire.MAX_REFUSAL or given_up.is_set():
                    raise ModelError("provider_failed", free=True)
            status = answer.status_code
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
        raise ModelError("provider_unreachable", free=True) from None
    try:
        said = json.loads(bytes(raw)) if raw else {}
    except (ValueError, RecursionError):
        said = {}
    said = said if isinstance(said, dict) else {}
    if status in (200, 201):
        return said
    if said.get("error") in _ENDS:
        raise ModelError("signed_out", free=True)
    raise ModelError(
        "provider_down" if status >= 500 else "provider_failed",
        free=True,
    )
