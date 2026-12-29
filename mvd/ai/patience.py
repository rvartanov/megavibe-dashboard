"""Waiting for a model without being stuck with it (ADR 0029): the request runs in a thread of its
own that only does the network, and whoever asked can stop waiting at any second."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable

from mvd.core.aiport import Answer, ModelError, Stopped

SECONDS = 300.0  # for one request, start to end
LOOK_AGAIN = 1.0  # how often is looked whether a running request must stop


def patiently(
    request: Callable[[threading.Event], Answer],
    may_go_on: Callable[[], bool],
    *,
    seconds: float | None = None,
    look_again: float | None = None,
) -> Answer:
    """What ``request`` answers. It gets an event that is set once nobody waits any more."""
    done: queue.Queue[Answer | ModelError] = queue.Queue(1)
    given_up = threading.Event()

    def run() -> None:
        try:
            done.put(request(given_up))
        except ModelError as exc:
            done.put(exc)
        except Exception:  # noqa: BLE001 (its text could hold the conversation)
            done.put(ModelError("provider_failed"))

    end = time.monotonic() + (seconds or SECONDS)
    threading.Thread(target=run, name="ai-request", daemon=True).start()
    try:
        while True:
            try:
                got = done.get(timeout=look_again or LOOK_AGAIN)
            except queue.Empty:
                if time.monotonic() > end:
                    raise ModelError("provider_unreachable") from None
                if not may_go_on():
                    raise Stopped from None
                continue
            if isinstance(got, ModelError):
                raise got
            return got
    finally:
        given_up.set()
