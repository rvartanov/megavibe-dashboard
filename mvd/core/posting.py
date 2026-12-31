"""One post to an address outside MVD, for the loops that send to many: no receiver can hold
such a loop, or fill the memory, with the way it answers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import httpx


def post_status(
    url: str,
    *,
    seconds: float,
    headers: Mapping[str, str] | None = None,
    content: bytes | None = None,
    data: Mapping[str, str] | None = None,
) -> int:
    """The HTTP status of the answer. Its body is never read and a redirect is not followed.
    Raises ``TimeoutError`` after ``seconds`` in all, from the name lookup to the status: httpx's
    own limits count per read, so a service that drips its answer would never reach them. Not
    for a thread that runs an event loop."""

    async def post() -> int:
        async with (
            asyncio.timeout(seconds),
            httpx.AsyncClient(timeout=None, follow_redirects=False) as client,  # noqa: S113 (above)
            client.stream("POST", url, headers=headers, content=content, data=data) as response,
        ):
            return response.status_code

    # Its own loop, not asyncio.run: that waits for a name lookup that is still busy.
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(post())
    except TimeoutError:
        raise TimeoutError(f"no answer within {seconds:g} seconds") from None
    finally:
        loop.close()
