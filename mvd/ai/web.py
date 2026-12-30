"""The voice routes, under ``/api/ai/voice`` (ADR 0022), and those for the settings of the AI
layer: the models of a provider and the sign-in at Muse (ADR 0029). Never on a public entrance
(:mod:`mvd.core.public`), never with a token and not on MCP."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field

from mvd.ai import claude
from mvd.ai.layer import ANTHROPIC, MUSE, PROVIDERS, Layer
from mvd.ai.muse_sign_in import CODE, SIGN_IN, STATE, SignIn
from mvd.ai.voice import (
    ALOUD_NAMES,
    MAX_BYTES,
    MAX_CHARACTERS,
    MAX_SECONDS,
    NAMES,
    RATE,
    USE,
    Voice,
    VoiceError,
)
from mvd.core.aiport import ModelError
from mvd.core.context import Core
from mvd.core.identity import Kind, Principal
from mvd.core.permissions import Mode
from mvd.core.settings import MANAGE, NoSecretStore
from mvd.core.web import caller, perform
from mvd.core.web_settings import strong_session

SOUND = "application/octet-stream"
BACK = "/api/ai/muse/back"  # where the browser comes back after signing in
NO = {"card": "concierge", "muse": "no"}
LANGUAGE = re.compile(r"[a-z]{2}")
MAX_LANGUAGES = 3
# A character is at most twelve bytes in JSON (two escapes), and a little around it.
MAX_TEXT_BYTES = MAX_CHARACTERS * 12 + 100
STATUS = {
    "too_long": status.HTTP_413_CONTENT_TOO_LARGE,
    "too_short": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "bad_sound": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "text_too_long": status.HTTP_413_CONTENT_TOO_LARGE,
    "no_text": status.HTTP_422_UNPROCESSABLE_CONTENT,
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
        {"code": code, "message": "this turn did not go through"},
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


async def _body(request: Request, limit: int, code: str) -> bytes:
    """The body, read no further than the limit."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > limit:
            raise refusal(code)
    return bytes(raw)


def _text(raw: bytes) -> str:
    """The text in ``{"text": "..."}``; the answer to anything else never repeats it."""
    try:
        text = json.loads(raw)["text"]
        if isinstance(text, str):
            text.encode()  # half a character, which no provider can be sent
            return text
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise HTTPException(status.HTTP_400_BAD_REQUEST, 'send {"text": "..."}')


class CameBack(BaseModel):
    state: str = Field(pattern=f"^{STATE.pattern}$")
    code: str = Field(min_length=1, max_length=1000)


def router(core: Core) -> APIRouter:
    api = APIRouter()
    voice = Voice(core)

    @api.get("/models")
    def models(
        who: PersonDep, provider: Annotated[str, Query(pattern="^[a-z_]{1,40}$")]
    ) -> dict[str, Any]:
        """The models of a provider, from its own list with the key that is saved. For the page
        with the settings: whoever may change those."""
        if provider not in PROVIDERS or core.ai.port is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such provider")
        if core.permissions.mode(who, MANAGE) is None:
            core.audit.append(who.actor, MANAGE, f"ai models of {provider}", "denied")
            raise HTTPException(status.HTTP_403_FORBIDDEN, "this needs core.settings.manage")
        if provider == MUSE and isinstance(core.ai.port, Layer):
            # The names of somebody's chats are for that person.
            pair = core.ai.port.muse.pair()
            if pair is not None and pair.person != who.id:
                return {"models": [], "why": "only_own", "first": ""}
        # The model that counts while nobody chose one, if this provider has it.
        first = claude.OPUS if provider == ANTHROPIC else ""
        try:
            found = core.ai.port.models(provider)
        except ModelError as exc:
            return {"models": [], "why": exc.code, "first": first}
        return {
            "models": [{"id": m.id, "name": m.name, "levels": m.levels} for m in found[:500]],
            "why": "" if found else "no_list",
            "first": first,
        }

    # -- signing in at the server that talks with Muse (ADR 0029 decision 8) ------------

    def sign_in(who: Principal, request: Request, what: str) -> SignIn:
        """Only a person with a fresh strong sign-in, who may change the settings."""
        strong_session(core, request, who, f"key={SIGN_IN} {what}")
        if core.permissions.mode(who, MANAGE) is not Mode.FREE:
            # Not one to approve later: the code counts once and only now, and stays here.
            core.audit.append(who.actor, MANAGE, f"key={SIGN_IN} {what}", "denied")
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {MANAGE}")
        if not isinstance(core.ai.port, Layer):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such provider")
        return core.ai.port.muse

    def recorded(who: Principal, what: str) -> Callable[[Callable[[], None]], None]:
        return lambda run: perform(core, who, MANAGE, run, detail=f"key={SIGN_IN} {what}")

    def cannot(exc: Exception) -> HTTPException:
        code = exc.code if isinstance(exc, ModelError) else "needs_vault"
        return HTTPException(
            status.HTTP_409_CONFLICT, {"code": code, "message": "the sign-in did not go through"}
        )

    @api.post("/muse/start")
    def muse_start(who: PersonDep, request: Request) -> dict[str, str]:
        """Where the browser goes. It comes back at this same address of MVD."""
        there = sign_in(who, request, "start")
        # The strong session was checked against this header, so it is an address of MVD.
        back = f"{request.headers['origin'].rstrip('/')}{BACK}"
        try:
            return {"go": there.begin(who.id, back)}
        except (ModelError, NoSecretStore) as exc:
            raise cannot(exc) from None

    @api.get("/muse/back")
    def muse_back(
        state: Annotated[str, Query(max_length=200)] = "",
        code: Annotated[str, Query(max_length=1000)] = "",
    ) -> RedirectResponse:
        """Hands what came back to the page, which has the session of the person; nothing is
        done here. After a # it stays in the browser."""
        good = STATE.fullmatch(state) is not None and CODE.fullmatch(code) is not None
        with_it = urlencode({"card": "concierge", "muse": state, "code": code} if good else NO)
        return RedirectResponse(
            f"/#/settings?{with_it}",
            status.HTTP_303_SEE_OTHER,
            {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @api.post("/muse/finish")
    def muse_finish(who: PersonDep, request: Request, came: CameBack) -> dict[str, bool]:
        there = sign_in(who, request, "sign in")
        try:
            pair = there.exchange(who.id, came.state, came.code)
            there.keep(pair, recorded(who, "sign in"))
        except (ModelError, NoSecretStore) as exc:
            raise cannot(exc) from None
        return {"signed_in": True}

    @api.post("/muse/end")
    def muse_end(who: PersonDep, request: Request) -> dict[str, bool]:
        there = sign_in(who, request, "sign out")
        try:
            return {"ended_there": there.end(recorded(who, "sign out"))}
        except (ModelError, NoSecretStore) as exc:
            raise cannot(exc) from None

    def may(who: Principal) -> bool:
        """Voice waits for nobody: a grant that asks for an approval gives no voice, because
        the sound would have to be kept until someone decides."""
        mode = core.permissions.mode(who, USE)
        return mode is not None and mode is not Mode.APPROVE

    @api.get("/voice")
    def state(who: PersonDep) -> dict[str, Any]:
        """What this person can use: where speech goes and where a text to read aloud goes (none
        without the right), and the form of the sound."""
        allowed = may(who)
        source = voice.source() if allowed else None
        reader = voice.reader() if allowed else None
        return {
            # Under whose name the page keeps the yes to a provider, in this browser.
            "person": who.id,
            "listen": None if source is None else {"source": source, "name": NAMES[source]},
            "aloud": None
            if reader is None
            else {
                "source": reader,
                "name": ALOUD_NAMES[reader],
                "max_characters": voice.longest(),
            },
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
            await run_in_threadpool(_refuse, who, "listen")
        sound = await _body(request, MAX_BYTES, "too_long")

        def run() -> str:
            try:
                return voice.listen(who, sound, source, languages)
            except VoiceError as exc:
                raise refusal(exc.code) from None

        return {"text": await run_in_threadpool(run)}

    @api.post("/voice/aloud", response_class=Response)
    async def aloud(
        request: Request,
        who: PersonDep,
        source: Annotated[str, Query(max_length=40)],
    ) -> Response:
        """A text as sound (MP3). The body is ``{"text": "..."}``; ``source`` is the one the
        person agreed to."""
        if request.headers.get("content-type") != "application/json":
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "send application/json")
        if not await run_in_threadpool(may, who):
            await run_in_threadpool(_refuse, who, "aloud")
        text = _text(await _body(request, MAX_TEXT_BYTES, "text_too_long"))

        def run() -> bytes:
            try:
                return voice.aloud(who, text, source)
            except VoiceError as exc:
                raise refusal(exc.code) from None

        return Response(await run_in_threadpool(run), media_type="audio/mpeg")

    def _refuse(who: Principal, what: str) -> None:
        if core.permissions.mode(who, USE) is None:
            perform(core, who, USE, lambda: None)  # records the refusal and answers 403
        core.audit.append(who.actor, USE, f"ai {what}", "denied")
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"not allowed: {USE}")

    return api
