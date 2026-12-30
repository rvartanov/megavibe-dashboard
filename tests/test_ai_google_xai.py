"""Google and xAI as a choice of the AI layer (ADR 0029): what is different about them. No test
reaches a real one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_ai_providers import ASKED, SYSTEM, TOOLS, stream
from test_concierge_ai import core, maintainer

from mvd.ai import google, wire, xai
from mvd.ai.layer import Layer
from mvd.concierge.ai import PROVIDERS
from mvd.core.aiport import Answer, Choice, Listed, ModelError
from mvd.core.context import Core

__all__ = ["core", "maintainer"]

KEY = "made-up-key-of-a-provider"
SIGNED = {"google": {"thought_signature": "made-up-signature"}}


class There:
    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.status, self.said = 200, b"{}"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.sent.append(request)
        return httpx.Response(self.status, stream=httpx.ByteStream(self.said))

    def says(self, *events: Any) -> None:
        self.status, self.said = 200, stream(*events)

    def lists(self, body: Any, status: int = 200) -> None:
        self.status, self.said = status, json.dumps(body).encode()

    def body(self) -> Any:
        return json.loads(self.sent[-1].content)


@pytest.fixture
def there(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> There:
    file = tmp_path / "provider-key"
    file.write_text(KEY)
    file.chmod(0o600)
    monkeypatch.setenv("MVD_AI_GOOGLE_KEY_FILE", str(file))
    monkeypatch.setenv("MVD_AI_XAI_KEY_FILE", str(file))
    made = There()
    monkeypatch.setattr(wire, "TRANSPORT", httpx.MockTransport(made))
    return made


def ask(core: Core, provider: str, model: str, level: str = "", messages: Any = None) -> Answer:
    layer = Layer(core)
    source = layer.source(Choice(provider, model, level))
    assert source is not None
    more: dict[str, Any] = {"last": False, "may_go_on": lambda: True}
    return layer.ask(source, system=SYSTEM, tools=TOOLS, messages=messages or [ASKED], **more)


def test_they_are_a_choice() -> None:
    assert {"google", "xai"} <= set(PROVIDERS)


# -- xAI ---------------------------------------------------------------------------------


def completed(*output: Any, **usage: Any) -> dict[str, Any]:
    counts = {"input_tokens": 10, "output_tokens": 5, **usage}
    return {"type": "response.completed", "response": {"output": list(output), "usage": counts}}


def test_xai_says_what_it_cost_and_keeps_nothing(core: Core, there: There) -> None:
    text = {"type": "message", "content": [{"type": "output_text", "text": "Hello."}]}
    thought = {"type": "reasoning", "encrypted_content": "made-up", "summary": []}
    there.says(completed(thought, text, cost_in_usd_ticks=123_000_000))
    answer = ask(core, "xai", "grok-big", "high")
    assert (answer.text, answer.stop_reason, answer.cost) == ("Hello.", "end_turn", 12_301)
    [sent] = there.sent
    assert str(sent.url) == "https://api.grok.com/v1/responses"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    body = there.body()
    assert (body["store"], body["reasoning"]) == (False, {"effort": "high"})
    assert body["include"] == ["reasoning.encrypted_content"]
    ask(core, "xai", "grok-big", messages=[ASKED, answer.message(), ASKED])
    assert thought in there.body()["input"]
    there.says(completed(text))
    assert ask(core, "xai", "grok-big").cost is None


def test_the_list_of_xai_has_the_levels(core: Core, there: There) -> None:
    price = {"completion_text_token_price": 60_000}
    levels = {"capabilities": {"reasoning_effort": ["none", "low", "high", "new"]}}
    there.lists(
        {
            "data": [
                {"id": "grok-old", "created": 1, "aliases": ["grok-old-latest"], **price},
                {"id": "grok-big", "created": 2, **price, **levels},
                {"id": "grok-pictures", "created": 3, "image_price": 7},
            ]
        }
    )
    big, old = Listed("grok-big", "grok-big", ("low", "high")), Listed("grok-old", "grok-old")
    assert Layer(core).models("xai") == [big, old]
    assert xai.check(KEY, "grok-old-latest") == ""
    assert xai.check(KEY, "grok-gone") == "model_missing"


# -- Google --------------------------------------------------------------------------------


def called(*, signed: bool = True) -> list[dict[str, Any]]:
    function = {"name": "tasks_list", "arguments": "{}"}
    first: dict[str, Any] = {"index": 0, "id": "c1", "function": function}
    if signed:
        first["extra_content"] = SIGNED
    second = {"index": 1, "id": "c2", "function": function}
    return [
        {"choices": [{"delta": {"tool_calls": [first, second]}}]},
        {
            "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 10, "total_tokens": 1110},
        },
    ]


def results(*ids: str) -> dict[str, Any]:
    blocks = [{"type": "tool_result", "tool_use_id": i, "content": "none"} for i in ids]
    return {"role": "user", "content": blocks}


def test_the_signature_of_google_goes_back_with_the_result(core: Core, there: There) -> None:
    there.says(*called())
    answer = ask(core, "google", "gemini-4-neon")
    assert answer.stop_reason == "tool_use"
    # In: 1000 at 3 dollars and a quarter more; out: 110 at 15, for the thinking counts too.
    assert answer.cost == 3750 + 1650 + 1
    assert str(there.sent[0].url) == f"{google.ADDRESS}/chat/completions"
    ask(core, "google", "gemini-4-neon", messages=[ASKED, answer.message(), results("c1", "c2")])
    first, second = there.body()["messages"][2]["tool_calls"]
    assert first["extra_content"] == SIGNED
    assert "extra_content" not in second
    # A call that another model asked has none, and Google takes no question without.
    ask(core, "google", "gemini-helium", messages=[ASKED, answer.message(), results("c1", "c2")])
    first, second = there.body()["messages"][2]["tool_calls"]
    assert first["extra_content"] == google.UNSIGNED
    assert "extra_content" not in second


def test_what_google_costs() -> None:
    usage = {
        "prompt_tokens": 1000,
        "completion_tokens": 0,
        "prompt_tokens_details": {"cached_tokens": 1000},
    }
    assert google.cost(usage, "gemini-4-carbon") == 201
    assert google.cost(usage, "gemini-new") == 4001
    assert google.cost({}, "gemini-4-carbon") is None
    assert google.most("gemini-new", 10_000, 16_000) >= 5 * 6000 + 16_000 * 20


def test_the_list_of_google_has_what_talks(core: Core, there: There) -> None:
    talks = {"supportedGenerationMethods": ["generateContent"]}
    there.lists(
        {
            "models": [
                {"name": "models/gemini-helium", **talks},
                {"name": "models/gemini-3.8-flash-image", **talks},
                {"name": "models/gemini-embedding", "supportedGenerationMethods": ["embed"]},
                {"name": "../x", **talks},
                "odd",
            ]
        }
    )
    assert Layer(core).models("google") == [Listed("gemini-helium", "gemini-helium")]
    [sent] = there.sent
    assert sent.headers["x-goog-api-key"] == KEY
    assert KEY not in str(sent.url)
    assert google.check(KEY, "gemini-gone") == "model_missing"


@pytest.mark.parametrize("provider", ["google", "xai"])
@pytest.mark.parametrize(
    ("status", "error", "code"),
    [
        (400, {"message": "API key not valid. Please pass a valid API key."}, "key_refused"),
        (400, "Incorrect API key provided", "key_refused"),
        (400, {"message": "Billing is off", "status": "FAILED_PRECONDITION"}, "provider_limit"),
        (400, {"message": "This api key: odd question"}, "provider_failed"),
        (401, {"message": "x"}, "key_refused"),
        (403, "Your team does not have any credits yet", "provider_limit"),
        (429, {"code": "quota_exceeded", "message": "x"}, "provider_limit"),
        (429, {"code": 429, "message": "x", "status": "RESOURCE_EXHAUSTED"}, "provider_busy"),
        (404, {"message": "x"}, "model_missing"),
        (503, {"message": "x"}, "provider_busy"),
    ],
)
def test_a_refusal(
    core: Core, there: There, provider: str, status: int, error: Any, code: str
) -> None:
    said: Any = {"error": error}
    there.lists([said] if provider == "google" else said, status)
    with pytest.raises(ModelError) as refused:
        ask(core, provider, "some-model")
    assert (refused.value.code, refused.value.free) == (code, True)


@pytest.mark.parametrize("status", [400, 403])
def test_what_xai_declines_is_no_wrong_key_and_not_free(
    core: Core, there: There, status: int
) -> None:
    said = (
        "Content violates usage guidelines. API key ID: made-up, Failed check: SAFETY_CHECK_TYPE_X"
    )
    there.lists({"code": "permission-denied", "error": said}, status)
    answer = ask(core, "xai", "some-model")
    assert (answer.stop_reason, answer.cost) == ("refusal", 50_000)


def test_what_google_filters_is_a_refusal_with_its_count(core: Core, there: There) -> None:
    there.says(
        {"choices": [{"delta": {}, "finish_reason": "content_filter: RECITATION"}]},
        {"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 1}},
    )
    answer = ask(core, "google", "gemini-helium")
    assert (answer.stop_reason, answer.input_tokens) == ("refusal", 10)
    assert answer.cost


def test_the_model_of_xai_without_tools_is_no_choice(core: Core, there: There) -> None:
    rows = [{"id": f"grok-5{x}", "completion_text_token_price": 1} for x in ("", "-multi-agent")]
    there.lists({"data": rows})
    assert [m.id for m in Layer(core).models("xai")] == ["grok-5"]
    assert xai.check(KEY, "grok-5-multi-agent") == "model_missing"


@pytest.mark.parametrize("provider", ["google", "xai"])
def test_a_level_it_does_not_take_is_left_out(core: Core, there: There, provider: str) -> None:
    there.lists([{"error": {"code": 400, "message": "Thinking level is not supported"}}], 400)
    with pytest.raises(ModelError):
        ask(core, provider, "some-model", "xhigh")
    first, second = (json.loads(s.content) for s in there.sent)
    assert {"reasoning", "reasoning_effort"} & set(first)
    assert not {"reasoning", "reasoning_effort"} & set(second)
