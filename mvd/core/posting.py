"""One post to an address outside MVD: no receiver can hold the caller, or fill the memory, with
the way it answers."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine, Mapping
from typing import Any, TypeVar

import httpx

T = TypeVar("T")


class TooLarge(Exception):
    """The answer is larger than the caller takes."""


def _in_time(work: Coroutine[Any, Any, T], seconds: float) -> T:
    """``TimeoutError`` after ``seconds`` in all, from the name lookup on: httpx's own limits
    count per read, so a service that drips its answer would never reach them. Not for a thread
    that runs an event loop."""

    async def timed() -> T:
        async with asyncio.timeout(seconds):
            return await work

    # Its own loop, not asyncio.run: that waits for a name lookup that is still busy.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(timed())
    except TimeoutError:
        raise TimeoutError(f"no answer within {seconds:g} seconds") from None
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())  # an answer that was not read out
        loop.close()


def post_status(
    url: str,
    *,
    seconds: float,
    headers: Mapping[str, str] | None = None,
    content: bytes | None = None,
    data: Mapping[str, str] | None = None,
) -> int:
    """The HTTP status of the answer. Its body is never read and a redirect is not followed."""

    async def post() -> int:
        async with (
            httpx.AsyncClient(timeout=None, follow_redirects=False) as client,  # noqa: S113 (above)
            client.stream("POST", url, headers=headers, content=content, data=data) as response,
        ):
            return response.status_code

    return _in_time(post(), seconds)


def post_read(
    url: str, *, seconds: float, limit: int, headers: Mapping[str, str], content: bytes
) -> tuple[int, bytes]:
    """The HTTP status and the body, as it was sent: of a 200 only, and at most ``limit`` bytes
    (:class:`TooLarge`). A redirect is not followed and a compressed answer is not unpacked."""
    return _in_time(_read("POST", url, limit, headers, content), seconds)


def get_read(url: str, *, seconds: float, limit: int) -> tuple[int, bytes]:
    """As :func:`post_read`, for something that is only fetched."""
    return _in_time(_read("GET", url, limit, {"Accept": "application/json"}, None), seconds)


async def _read(
    method: str, url: str, limit: int, headers: Mapping[str, str], content: bytes | None
) -> tuple[int, bytes]:
    async with (
        httpx.AsyncClient(timeout=None, follow_redirects=False) as client,  # noqa: S113 (_in_time)
        client.stream(
            method, url, headers={**headers, "Accept-Encoding": "identity"}, content=content
        ) as response,
    ):
        body = bytearray()
        if response.status_code == httpx.codes.OK:
            async for part in response.aiter_raw():
                body += part
                if len(body) > limit:
                    raise TooLarge
        return response.status_code, bytes(body)
