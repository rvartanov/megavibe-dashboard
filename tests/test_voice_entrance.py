"""Where voice may be used (ADR 0022 decision 10): the microphone and the voice addresses."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mvd.app import DOMAINS, build_core, create_app
from mvd.core import public
from mvd.core.context import Core

MVD = "https://mvd.example.test"
CONNECT = "https://connect.mvd.example.test"
OFF = "camera=(), microphone=(), geolocation=()"
ON = "camera=(), microphone=(self), geolocation=()"


class Voice:
    on = True


@pytest.fixture
def voice() -> Voice:
    return Voice()


@pytest.fixture
def core(tmp_path: Path, voice: Voice) -> Iterator[Core]:
    built = build_core(
        tmp_path / "data",
        domains=[
            replace(d, microphone=lambda _: voice.on) if d.name == "ai" else d for d in DOMAINS
        ],
        origins=[MVD, f"{CONNECT}=mvd.example.test"],
        consent_origin=CONNECT,
        public_origins=[CONNECT],
    )
    yield built
    built.store.close()


def test_the_page_may_use_the_microphone_only_while_voice_is_on(core: Core, voice: Voice) -> None:
    client = TestClient(create_app(core), base_url=MVD)
    page = client.get("/")
    assert page.headers["permissions-policy"] == ON
    # Only the page has a policy that counts.
    assert client.get("/health").headers["permissions-policy"] == OFF
    assert client.get("/static/app.js").headers["permissions-policy"] == OFF
    # Off again, also for a browser that kept the page.
    voice.on = False
    again = client.get("/", headers={"If-None-Match": page.headers.get("etag", "")})
    assert again.headers["permissions-policy"] == OFF


def test_the_microphone_stays_off_when_no_domain_asks(tmp_path: Path) -> None:
    built = build_core(
        tmp_path / "data",
        domains=[replace(d, microphone=None) for d in DOMAINS],
        origins=[MVD],
    )
    try:
        page = TestClient(create_app(built), base_url=MVD).get("/")
        assert page.headers["permissions-policy"] == OFF
    finally:
        built.store.close()


def test_a_public_entrance_has_no_microphone_and_no_voice(core: Core) -> None:
    listener = TestClient(create_app(core, public_listener=True), base_url=CONNECT)
    spoofed = TestClient(create_app(core, public_listener=True), base_url=MVD)
    by_host = TestClient(create_app(core), base_url=CONNECT)
    for client in (listener, spoofed, by_host):
        assert client.get("/").headers["permissions-policy"] == OFF
        assert client.get("/api/ai/voice").status_code == 403
        assert client.post("/api/ai/voice/listen", content=b"x").status_code == 403


def test_only_the_voice_addresses_are_refused() -> None:
    assert public.refused("GET", "/api/ai/voice", {})
    assert public.refused("POST", "/api/ai/voice/listen", {})
    assert not public.refused("GET", "/api/ai/voices", {})
