"""Voice: a spoken turn becomes text (ADR 0022). Made-up sound and keys; no network."""

from __future__ import annotations

import wave
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_settings import ORIGIN, bearer, person, strong

from mvd.ai import openai, voice
from mvd.app import build_core, create_app
from mvd.core.context import Core
from mvd.core.identity import Principal
from mvd.core.permissions import Mode
from mvd.core.settings import SettingError

KEY = "made-up-key-for-voice"
SECOND = b"\x01\x00" * voice.RATE
LISTEN = "/api/ai/voice/listen"
HEADERS = {"Origin": ORIGIN, "Content-Type": "application/octet-stream"}


class Provider:
    """OpenAI, as far as MVD can tell."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.answer: Callable[[], httpx.Response] = lambda: httpx.Response(
            200, json={"text": " Is the backup done? ", "languages": [{"code": "en"}]}
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.asked.append(request)
        return self.answer()


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    made = Provider()
    monkeypatch.setattr(openai, "TRANSPORT", httpx.MockTransport(made))
    return made


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    key = tmp_path / "voice.key"
    key.write_text(KEY + "\n")
    environ = {"MVD_AI_VOICE_OPENAI_KEY_FILE": str(key)}
    built = build_core(tmp_path / "data", origins=[ORIGIN], environ=environ)
    built.settings.save(voice.LISTEN, voice.OPENAI, "person:admin-a")
    yield built
    built.store.close()


@pytest.fixture
def client(core: Core) -> TestClient:
    return TestClient(create_app(core), base_url=ORIGIN)


@pytest.fixture
def speaker(core: Core, client: TestClient) -> Principal:
    who = person(core, "person-a", voice.USE)
    strong(core, client, who)
    return who


def say(client: TestClient, sound: bytes = SECOND, **params: Any) -> Any:
    params.setdefault("source", "openai")
    return client.post(LISTEN, params=params, content=sound, headers=HEADERS)


def log_of(core: Core) -> list[tuple[str, str, str]]:
    with core.store.reading() as conn:
        rows = conn.execute(
            "SELECT actor, target, outcome FROM audit_log WHERE action = ? ORDER BY seq",
            (voice.USE,),
        ).fetchall()
    return [(str(r[0]), str(r[1]), str(r[2])) for r in rows]


def test_a_spoken_turn_becomes_text(
    core: Core, client: TestClient, speaker: Principal, provider: Provider
) -> None:
    answer = say(client, language=["nl", "en", "nl"])
    assert answer.status_code == 200
    assert answer.json() == {"text": "Is the backup done?"}
    assert answer.headers["cache-control"] == "no-store"
    (asked,) = provider.asked
    assert str(asked.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert asked.headers["authorization"] == f"Bearer {KEY}"
    body = asked.content
    assert b'name="model"\r\n\r\ngpt-transcribe\r\n' in body
    assert body.count(b'name="languages[]"') == 2
    with wave.open(BytesIO(body[body.index(b"RIFF") :])) as sent:
        assert (sent.getnchannels(), sent.getsampwidth(), sent.getframerate()) == (1, 2, 16_000)
        assert sent.readframes(voice.RATE) == SECOND
    # The start before the call and the outcome after it, without a word of what was said.
    assert log_of(core) == [
        ("person:person-a", "ai listen openai seconds=1.0", "ok"),
        ("person:person-a", "ai listen openai seconds=1.0 answer=heard", "ok"),
    ]


def test_the_longest_turn_fits_and_a_longer_one_does_not(
    client: TestClient, speaker: Principal, provider: Provider
) -> None:
    assert say(client, SECOND * voice.MAX_SECONDS).status_code == 200
    refused = say(client, SECOND * voice.MAX_SECONDS + b"\x00\x00")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (413, "too_long")
    for sound, code in (
        (b"", "too_short"),
        (SECOND[:100], "too_short"),
        (b"x" * 9999, "bad_sound"),
    ):
        refused = say(client, sound)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, code)
    assert len(provider.asked) == 1


def test_only_a_person_in_their_own_browser_speaks(
    core: Core, client: TestClient, provider: Provider
) -> None:
    other = TestClient(create_app(core), base_url=ORIGIN)
    boss = person(core, "admin-a", "*")
    with_token = {**HEADERS, **bearer(core, boss)}
    for answer in (
        other.post(LISTEN, params={"source": "openai"}, content=SECOND, headers=with_token),
        other.get("/api/ai/voice", headers=with_token),
    ):
        assert (answer.status_code, answer.json()["detail"]["code"]) == (403, "browser_only")
    assert say(other).status_code == 401
    # Another site cannot make the browser speak.
    strong(core, client, boss)
    foreign = {**HEADERS, "Origin": "https://other.example.test"}
    answer = client.post(LISTEN, params={"source": "openai"}, content=SECOND, headers=foreign)
    assert answer.status_code == 403
    assert say(client).status_code == 200
    assert len(provider.asked) == 1


def test_without_the_right_there_is_no_voice(
    core: Core, client: TestClient, provider: Provider
) -> None:
    who = person(core, "person-b")
    strong(core, client, who)
    assert client.get("/api/ai/voice").json()["listen"] is None
    assert say(client).status_code == 403
    assert log_of(core) == [("person:person-b", "ai", "denied")]
    assert provider.asked == []


def test_a_right_that_waits_for_approval_gives_no_voice(
    core: Core, client: TestClient, provider: Provider
) -> None:
    who = person(core, "person-b")
    boss = core.identities.by_name("boss")
    assert boss is not None
    core.permissions.grant(who, by=boss, bootstrap=True, pattern=voice.USE, mode=Mode.APPROVE)
    strong(core, client, who)
    assert client.get("/api/ai/voice").json()["listen"] is None
    assert say(client).status_code == 403
    assert core.approvals.history(10) == []
    assert provider.asked == []


def test_the_page_hears_where_speech_goes(
    core: Core, client: TestClient, speaker: Principal
) -> None:
    assert client.get("/api/ai/voice").json() == {
        "person": speaker.id,
        "listen": {"source": "openai", "name": "OpenAI"},
        "rate": 16_000,
        "max_seconds": 45,
    }
    assert "microphone=(self)" in client.get("/").headers["permissions-policy"]


def test_off_means_off(
    core: Core, client: TestClient, speaker: Principal, provider: Provider
) -> None:
    core.settings.save(voice.LISTEN, voice.OFF, "person:admin-a")
    assert client.get("/api/ai/voice").json()["listen"] is None
    assert "microphone=()" in client.get("/").headers["permissions-policy"]
    refused = say(client)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "source_changed")
    assert provider.asked == []


def test_only_the_source_the_person_agreed_to_is_used(
    core: Core, client: TestClient, speaker: Principal, provider: Provider
) -> None:
    for other in ("local", "openai seconds=9.9 answer=heard", "a\nb"):
        refused = say(client, source=other)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "source_changed")
    assert log_of(core) == []  # nothing of what was sent is written down
    assert say(client, language=["dutch"]).status_code == 400
    wrong = client.post(
        LISTEN,
        params={"source": "openai"},
        content=SECOND,
        headers={**HEADERS, "Content-Type": "audio/wav"},
    )
    assert wrong.status_code == 415
    assert provider.asked == []


def test_voice_is_off_by_default_and_says_when_the_key_is_missing(tmp_path: Path) -> None:
    built = build_core(tmp_path / "data", origins=[ORIGIN], environ={})
    try:
        held = voice.Voice(built)
        assert (held.source(), held.status().state) == (None, "not_used")
        built.settings.save(voice.LISTEN, voice.OPENAI, "person:admin-a")
        assert (held.source(), held.status().state) == (None, "problem")
        with pytest.raises(SettingError):
            built.settings.save(voice.LISTEN, "elsewhere", "person:admin-a")
    finally:
        built.store.close()


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "key_refused"),
        (429, "provider_limit"),
        (500, "provider_failed"),
        (302, "provider_failed"),
    ],
)
def test_a_provider_that_refuses(
    core: Core, client: TestClient, speaker: Principal, provider: Provider, status: int, code: str
) -> None:
    headers = {"Location": "https://other.example.test/"}
    provider.answer = lambda: httpx.Response(status, text=f"about {KEY}", headers=headers)
    refused = say(client)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (502, code)
    assert KEY not in refused.text
    assert len(provider.asked) == 1  # a redirect is not followed
    assert log_of(core)[-1][1:] == (f"ai listen openai seconds=1.0 answer={code}", "failed")
    # The turn is over: the next one is not "busy".
    assert say(client).status_code == 502


def test_a_provider_that_does_not_answer_or_answers_nonsense(
    client: TestClient, speaker: Principal, provider: Provider
) -> None:
    def down() -> httpx.Response:
        raise httpx.ConnectError("no route")

    provider.answer = down
    assert say(client).json()["detail"]["code"] == "provider_unreachable"
    for text in ("no json", "[]", '{"text": 5}', '{"text": "' + "x" * openai.MAX_ANSWER + '"}'):
        provider.answer = partial(httpx.Response, 200, text=text)
        assert say(client).json()["detail"]["code"] == "provider_failed"
    provider.answer = lambda: httpx.Response(200, json={"text": "  "})
    assert say(client).json() == {"text": ""}


def test_the_limits_per_person_and_for_everyone(
    core: Core, speaker: Principal, provider: Provider
) -> None:
    clock = [datetime(2026, 12, 1, 9, 0, tzinfo=UTC)]
    held = voice.Voice(core, now=lambda: clock[0])
    second = person(core, "person-b", voice.USE)
    core.settings.save(voice.PER_HOUR, 2, "person:admin-a")
    core.settings.save(voice.PER_DAY, 3, "person:admin-a")

    def turn(who: Principal) -> str:
        try:
            return held.listen(who, SECOND, "openai", ()) and "heard"
        except voice.VoiceError as exc:
            return exc.code

    assert [turn(speaker) for _ in range(3)] == ["heard", "heard", "hour_limit"]
    assert [turn(second), turn(second)] == ["heard", "day_limit"]
    clock[0] += timedelta(hours=2)
    assert turn(speaker) == "day_limit"
    clock[0] += timedelta(hours=23)
    assert turn(speaker) == "heard"
    with core.store.reading() as conn:  # what is older than a day is gone
        assert conn.execute("SELECT COUNT(*) FROM ai_voice_turn").fetchone() == (1,)
    assert len(provider.asked) == 4


def test_one_turn_at_a_time(core: Core, speaker: Principal, provider: Provider) -> None:
    held = voice.Voice(core)
    second = person(core, "person-b", voice.USE)
    inside: list[str] = []

    def answer() -> httpx.Response:
        if not inside:
            inside.append("first")
            with pytest.raises(voice.VoiceError, match="busy"):
                held.listen(speaker, SECOND, "openai", ())
            inside.append(held.listen(second, SECOND, "openai", ()))
        return httpx.Response(200, json={"text": "done"})

    provider.answer = answer
    assert held.listen(speaker, SECOND, "openai", ()) == "done"
    assert inside == ["first", "done"]


def test_a_turn_that_never_ended_does_not_block_for_long(
    core: Core, speaker: Principal, provider: Provider
) -> None:
    clock = [datetime(2026, 12, 1, 9, 0, tzinfo=UTC)]
    held = voice.Voice(core, now=lambda: clock[0])
    held._begin(speaker, "openai")
    with pytest.raises(voice.VoiceError, match="busy"):
        held.listen(speaker, SECOND, "openai", ())
    clock[0] += voice.LEASE + timedelta(seconds=1)
    assert held.listen(speaker, SECOND, "openai", ())


def test_a_slow_way_out_ends(
    client: TestClient, speaker: Principal, provider: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(openai, "SECONDS", -1.0)
    assert say(client).json()["detail"]["code"] == "provider_unreachable"
    assert provider.asked == []


def test_the_key_and_the_words_never_reach_a_log(
    client: TestClient, speaker: Principal, provider: Provider, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    assert say(client).status_code == 200
    provider.answer = lambda: httpx.Response(500, text="backup")
    assert say(client).status_code == 502
    assert caplog.text
    assert KEY not in caplog.text
    assert "backup" not in caplog.text
    assert KEY not in repr(voice.Turn(1, KEY))
