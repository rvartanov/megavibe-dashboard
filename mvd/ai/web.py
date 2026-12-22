"""The voice routes, under ``/api/ai/voice`` (ADR 0022). Never on a public entrance
(:mod:`mvd.core.public`), never with a token and not on MCP."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool

from mvd.ai.voice import MAX_BYTES, MAX_SECONDS, NAMES, RATE, USE, Voice, VoiceError
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.web import caller, perform

SOUND = "application/octet-stream"
LANGUAGE = re.compile(r"[a-z]{2}")
MAX_LANGUAGES = 3
STATUS = {
    "too_long": status.HTTP_413_CONTENT_TOO_LARGE,
    "too_short": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "bad_sound": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "source_changed": status.HTTP_409_CONFLICT,
    "no_key": status.HTTP_409_CONFLICT,
    "busy": status.HTTP_429_TOO_MANY_REQUESTS,
    "hour_limit": status.HTTP_429_TOO_MANY_REQUESTS,
    "day_limit": status.HTTP_429_TOO_MANY_REQUESTS,
}


def refusal(code: str) -> HTTPException:
    # What the provider does wrong is a 502: MVD itself works.
    return HTTPException(
        STATUS.get(code, status.HTTP_502_BAD_GATEWAY),
        {"code": code, "message": "no text from this sound"},
    )


def own_session(request: Request) -> Principal:
    """The person of a full browser session, by cookie. A token, an agent, a role or someone
    acting for a person is refused, whatever its grants cover."""
    who = caller(request)
    if (
        request.headers.get("authorization") is not None
        or who.kind is not Kind.PERSON
        or who.restriction is not None
        or who.assignment is not None
        or who.standing is not None
        or who.via is not None
    ):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "browser_only", "message": "voice works only for a person in the browser"},
        )
    return who


PersonDep = Annotated[Principal, Depends(own_session)]


async def _sound(request: Request) -> bytes:
    """The body, read no further than the limit."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BYTES:
            raise refusal("too_long")
    return bytes(raw)


def router(core: Core) -> APIRouter:
    api = APIRouter()
    voice = Voice(core)

    def may(who: Principal) -> bool:
        """Voice waits for nobody: a grant that asks for an approval gives no voice, because
        the sound would have to be kept until someone decides."""
        mode = core.permissions.mode(who, USE)
        return mode is not None and mode is not Mode.APPROVE

    @api.get("/voice")
    def state(who: PersonDep) -> dict[str, Any]:
        """What this person can use: where speech goes (none without the right), and the form
        of the sound."""
        source = voice.source() if may(who) else None
        return {
            # Under whose name the page keeps the yes to a provider, in this browser.
            "person": who.id,
            "listen": None if source is None else {"source": source, "name": NAMES[source]},
            "rate": RATE,
            "max_seconds": MAX_SECONDS,
        }

    @api.post("/voice/listen")
    async def listen(
        request: Request,
        who: PersonDep,
        source: Annotated[str, Query(max_length=40)],
        language: Annotated[list[str] | None, Query(max_length=MAX_LANGUAGES)] = None,
    ) -> dict[str, str]:
        """The words in one spoken turn. The body is the sound (:data:`mvd.ai.voice.RATE`);
        ``source`` is the one the person agreed to, ``language`` what they may speak."""
        languages = tuple(dict.fromkeys(language or ()))
        if not all(LANGUAGE.fullmatch(code) for code in languages):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "a language is two letters")
        if request.headers.get("content-type") != SOUND:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, f"send {SOUND}")
        # Before the sound is read, so nobody without the right makes the server hold it.
        if not await run_in_threadpool(may, who):
            await run_in_threadpool(_refuse, who)
        sound = await _sound(request)

        def run() -> str:
            try:
                return voice.listen(who, sound, source, languages)
            except VoiceError as exc:
                raise refusal(exc.code) from None

        return {"text": await run_in_threadpool(run)}

    def _refuse(who: Principal) -> None:
        if core.permissions.mode(who, USE) is None:
            perform(core, who, USE, lambda: None)  # records the refusal and answers 403
        core.audit.append(who.actor, USE, "ai listen", "denied")
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {USE}")

    return api
