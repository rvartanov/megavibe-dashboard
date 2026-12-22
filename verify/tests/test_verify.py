"""mvd_verify checks an MVD agent token offline and asks MVD before risky steps (ADR 0007
step 3). Tokens here are signed with a key made in the test. Synthetic data only."""

from __future__ import annotations

import base64
import json
import time
import urllib.request
from collections.abc import Callable
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from mvd_verify import (
    MAX_KEY_AGE,
    Introspector,
    InvalidToken,
    KeySet,
    Unavailable,
    Verifier,
)

ISSUER = "https://mvd.example.test"
JWKS = ISSUER + "/oidc/jwks"
AUDIENCE = "service:svc"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class Keys:
    """A fake MVD key set: keys by id, fetch counting, and a switch to fail."""

    def __init__(self) -> None:
        self.private: dict[str, Ed25519PrivateKey] = {}
        self.published: list[str] = []
        self.fetches = 0
        self.down = False

    def add(self, kid: str) -> Ed25519PrivateKey:
        key = Ed25519PrivateKey.generate()
        self.private[kid] = key
        self.published.append(kid)
        return key

    def fetch(self, request: urllib.request.Request) -> bytes:
        assert request.full_url == JWKS
        self.fetches += 1
        if self.down:
            raise Unavailable("down")
        keys = []
        for kid in self.published:
            raw = self.private[kid].public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
            keys.append({"kty": "OKP", "crv": "Ed25519", "x": b64u(raw), "kid": kid})
        return json.dumps({"keys": keys}).encode()


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def claims(**changes: Any) -> dict[str, Any]:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "role-id",
        "client_id": "entity-id",
        "act": {"sub": "entity-id", "name": "agent-a"},
        "mvd_role": "director",
        "mvd_assignment": "assignment-id",
        "name": "director (agent-a)",
        "iat": now,
        "exp": now + 300,
        "jti": "jti-1",
    }
    base.update(changes)
    return {k: v for k, v in base.items() if v is not None}


def sign(key: Ed25519PrivateKey, body: dict[str, Any], *, kid: str = "k1", **header: Any) -> str:
    head = {"alg": "EdDSA", "typ": "at+jwt", "kid": kid, **header}
    head = {k: v for k, v in head.items() if v is not None}
    first = b64u(json.dumps(head).encode()) + "." + b64u(json.dumps(body).encode())
    return first + "." + b64u(key.sign(first.encode()))


@pytest.fixture
def keys() -> Keys:
    made = Keys()
    made.add("k1")
    return made


def verifier(keys: Keys, clock: Clock | None = None) -> Verifier:
    keyset = KeySet(JWKS, fetch=keys.fetch, clock=clock or Clock())
    return Verifier(ISSUER, AUDIENCE, keyset)


def test_a_good_token_names_the_role_and_the_entity(keys: Keys) -> None:
    agent = verifier(keys).verify(sign(keys.private["k1"], claims()))
    assert agent.subject == "role-id"
    assert agent.actor == "entity-id"
    assert agent.actor_name == "agent-a"
    assert agent.role == "director"
    assert agent.assignment == "assignment-id"
    assert agent.name == "director (agent-a)"
    assert agent.token_id == "jti-1"


def test_an_agent_acting_as_itself_has_no_actor(keys: Keys) -> None:
    body = claims(act=None, mvd_role=None, mvd_assignment=None, sub="entity-id", name="agent-a")
    agent = verifier(keys).verify(sign(keys.private["k1"], body))
    assert agent.subject == "entity-id"
    assert agent.actor is None
    assert agent.role is None


# The claims are made when the test runs, not when pytest collects it: a long run would
# otherwise let the five-minute tokens expire first and refuse them for the wrong reason.
@pytest.mark.parametrize(
    ("changes", "why"),
    [
        (lambda: {"iss": "https://other.example.test"}, "wrong issuer"),
        (lambda: {"aud": "service:other"}, "wrong audience"),
        (lambda: {"aud": ["service:svc", "service:other"]}, "wrong audience"),
        (lambda: {"exp": int(time.time()) - 120}, "expired"),
        (lambda: {"iat": int(time.time()) + 600}, "issued in the future"),
        (lambda: {"nbf": int(time.time()) + 600}, "not valid yet"),
        (lambda: {"exp": "soon"}, "no exp"),
        (lambda: {"exp": True}, "no exp"),
        (lambda: {"sub": ""}, "no sub"),
        (lambda: {"jti": None}, "no jti"),
        (lambda: {"act": {"name": "agent-a"}}, "no sub"),
    ],
)
def test_claims_that_do_not_fit_are_refused(
    keys: Keys, changes: Callable[[], dict[str, Any]], why: str
) -> None:
    with pytest.raises(InvalidToken, match=why):
        verifier(keys).verify(sign(keys.private["k1"], claims(**changes())))


def test_an_audience_list_of_just_this_service_is_accepted(keys: Keys) -> None:
    token = sign(keys.private["k1"], claims(aud=[AUDIENCE]))
    assert verifier(keys).verify(token).audience == AUDIENCE


@pytest.mark.parametrize(
    ("header", "why"),
    [
        ({"alg": "none"}, "wrong algorithm"),
        ({"alg": "HS256"}, "wrong algorithm"),
        ({"typ": "JWT"}, "typ"),
        ({"typ": None}, "typ"),
        ({"crit": ["exp"]}, "unsupported header"),
        ({"jku": "https://evil.example.test/jwks"}, "unsupported header"),
        ({"kid": None}, "no key id"),
    ],
)
def test_headers_that_do_not_fit_are_refused(keys: Keys, header: dict[str, Any], why: str) -> None:
    with pytest.raises(InvalidToken, match=why):
        verifier(keys).verify(sign(keys.private["k1"], claims(), **header))


def test_an_id_token_type_in_upper_case_is_still_an_access_token(keys: Keys) -> None:
    token = sign(keys.private["k1"], claims(), typ="AT+JWT")
    assert verifier(keys).verify(token).subject == "role-id"


def test_a_token_signed_by_another_key_is_refused(keys: Keys) -> None:
    stranger = Ed25519PrivateKey.generate()
    with pytest.raises(InvalidToken, match="bad signature"):
        verifier(keys).verify(sign(stranger, claims()))


def test_a_changed_claim_breaks_the_signature(keys: Keys) -> None:
    token = sign(keys.private["k1"], claims())
    head, _, signature = token.split(".")
    forged = b64u(json.dumps(claims(mvd_role="admin")).encode())
    with pytest.raises(InvalidToken, match="bad signature"):
        verifier(keys).verify(f"{head}.{forged}.{signature}")


@pytest.mark.parametrize("token", ["", "a.b", "a.b.c.d", "x" * 5000, "!!.??.##"])
def test_garbage_is_refused(keys: Keys, token: str) -> None:
    with pytest.raises(InvalidToken):
        verifier(keys).verify(token)


def test_padding_is_not_base64url(keys: Keys) -> None:
    token = sign(keys.private["k1"], claims())
    head, body, signature = token.split(".")
    with pytest.raises(InvalidToken):
        verifier(keys).verify(f"{head}==.{body}.{signature}")


def test_the_key_set_is_kept_and_fetched_again_when_old(keys: Keys) -> None:
    clock = Clock()
    check = verifier(keys, clock)
    token = sign(keys.private["k1"], claims())
    check.verify(token)
    check.verify(token)
    assert keys.fetches == 1
    clock.now += MAX_KEY_AGE
    check.verify(token)
    assert keys.fetches == 2


def test_a_new_key_id_fetches_the_set_again_but_not_too_often(keys: Keys) -> None:
    clock = Clock()
    check = verifier(keys, clock)
    check.verify(sign(keys.private["k1"], claims()))
    keys.add("k2")
    assert check.verify(sign(keys.private["k2"], claims(), kid="k2")).subject == "role-id"
    assert keys.fetches == 2
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(sign(keys.private["k2"], claims(), kid="k3"))
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(sign(keys.private["k2"], claims(), kid="k4"))
    assert keys.fetches == 2  # a burst of unknown ids does not hammer MVD
    clock.now += 31
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(sign(keys.private["k2"], claims(), kid="k5"))
    assert keys.fetches == 3


def test_a_withdrawn_key_stops_working_within_the_key_age(keys: Keys) -> None:
    clock = Clock()
    check = verifier(keys, clock)
    token = sign(keys.private["k1"], claims())
    check.verify(token)
    keys.published.remove("k1")
    keys.add("k2")
    clock.now += MAX_KEY_AGE
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(token)


def test_without_a_fresh_key_set_every_token_is_refused(keys: Keys) -> None:
    clock = Clock()
    check = verifier(keys, clock)
    token = sign(keys.private["k1"], claims())
    check.verify(token)
    keys.down = True
    clock.now += 60
    check.verify(token)  # still fresh enough
    clock.now += MAX_KEY_AGE
    with pytest.raises(Unavailable):
        check.verify(token)
    keys.down = False
    assert check.verify(token).subject == "role-id"


def test_a_failed_refetch_for_a_new_key_keeps_the_fresh_copy(keys: Keys) -> None:
    clock = Clock()
    check = verifier(keys, clock)
    token = sign(keys.private["k1"], claims())
    check.verify(token)
    keys.down = True
    clock.now += 40
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(sign(keys.private["k1"], claims(), kid="k9"))
    assert check.verify(token).subject == "role-id"


def test_keys_of_another_type_in_the_set_are_ignored(keys: Keys) -> None:
    def fetch(request: urllib.request.Request) -> bytes:
        raw = keys.private["k1"].public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return json.dumps(
            {
                "keys": [
                    {"kty": "RSA", "kid": "k1", "n": "x", "e": "AQAB"},
                    {"kty": "OKP", "crv": "Ed25519", "x": b64u(raw), "kid": "k1", "use": "enc"},
                ]
            }
        ).encode()

    check = Verifier(ISSUER, AUDIENCE, KeySet(JWKS, fetch=fetch, clock=Clock()))
    with pytest.raises(InvalidToken, match="unknown key"):
        check.verify(sign(keys.private["k1"], claims()))


@pytest.mark.parametrize(
    "url",
    ["http://mvd.example.test/oidc/jwks", "https://user:pw@mvd.example.test/x", "file:///x"],
)
def test_the_key_set_address_must_be_https(url: str) -> None:
    with pytest.raises(ValueError, match="https"):
        KeySet(url)


def test_the_key_age_cannot_exceed_five_minutes() -> None:
    with pytest.raises(ValueError, match="max_age"):
        KeySet(JWKS, max_age=MAX_KEY_AGE + 1)


def test_the_audience_must_be_a_service_or_a_role(keys: Keys) -> None:
    with pytest.raises(ValueError, match="audience"):
        Verifier(ISSUER, "svc", KeySet(JWKS, fetch=keys.fetch))


# -- introspection -----------------------------------------------------------------------


class Mvd:
    def __init__(self, answer: object) -> None:
        self.answer = answer
        self.requests: list[urllib.request.Request] = []

    def fetch(self, request: urllib.request.Request) -> bytes:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer).encode()


def introspector(mvd: Mvd) -> Introspector:
    return Introspector(
        ISSUER + "/oidc/introspect",
        "client:a",
        "s3cret/=",
        issuer=ISSUER,
        audience=AUDIENCE,
        fetch=mvd.fetch,
    )


def test_introspection_sends_the_client_credential_and_the_token() -> None:
    mvd = Mvd({"active": True, **claims()})
    agent = introspector(mvd).check("the-token")
    assert agent.role == "director"
    request = mvd.requests[0]
    assert request.get_method() == "POST"
    assert request.data == b"token=the-token"
    basic = request.get_header("Authorization")
    assert basic is not None
    pair = base64.b64decode(basic.removeprefix("Basic ")).decode()
    assert pair == "client%3Aa:s3cret%2F%3D"  # form-encoded first (RFC 6749 2.3.1)


@pytest.mark.parametrize(
    "answer",
    [
        {"active": False},
        {"active": "true", **claims()},
        {"active": True, **claims(aud="service:other")},
        {"active": True, **claims(iss="https://other.example.test")},
    ],
)
def test_introspection_refuses_anything_not_active_for_this_service(answer: object) -> None:
    with pytest.raises(InvalidToken):
        introspector(Mvd(answer)).check("the-token")


@pytest.mark.parametrize("answer", [Unavailable("down"), ["active"]])
def test_introspection_that_fails_means_refuse_the_risky_step(answer: object) -> None:
    with pytest.raises(Unavailable):
        introspector(Mvd(answer)).check("the-token")


def test_introspection_needs_a_client_secret() -> None:
    with pytest.raises(ValueError, match="secret"):
        Introspector(ISSUER + "/oidc/introspect", "client", "", issuer=ISSUER, audience=AUDIENCE)


def test_a_deeply_nested_header_is_an_invalid_token(keys: Keys) -> None:
    head = b64u(("[" * 3000 + "]" * 3000).encode())
    with pytest.raises(InvalidToken):
        verifier(keys).verify(f"{head}.e30.c2ln")


def test_deeply_nested_answers_from_mvd_mean_unavailable() -> None:
    def nested(request: urllib.request.Request) -> bytes:
        return ("[" * 100_000 + "]" * 100_000).encode()

    check = Verifier(ISSUER, AUDIENCE, KeySet(JWKS, fetch=nested, clock=Clock()))
    with pytest.raises(Unavailable):
        check.verify(sign(Ed25519PrivateKey.generate(), claims()))
    live = Introspector(
        ISSUER + "/oidc/introspect", "c", "s", issuer=ISSUER, audience=AUDIENCE, fetch=nested
    )
    with pytest.raises(Unavailable):
        live.check("the-token")


def test_a_cut_off_answer_means_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    import mvd_verify

    class Cut:
        status = 200

        def __enter__(self) -> Cut:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int) -> bytes:
            raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr(mvd_verify._OPENER, "open", lambda *a, **k: Cut())
    with pytest.raises(Unavailable):
        KeySet(JWKS, clock=Clock()).key("k1")
