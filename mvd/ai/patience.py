"""Waiting for a model without being stuck with it (ADR 0029): the request runs in a thread of its
own that only does the network, and whoever asked can stop waiting at any second."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import TypeVar

from mvd.core.aiport import ModelError, Stopped

SECONDS = 300.0  # for one request, start to end
T = TypeVar("T")
LOOK_AGAIN = 1.0  # how often is looked whether a running request must stop


def patiently(
    request: Callable[[threading.Event], T],
    may_go_on: Callable[[], bool],
    *,
    seconds: float | None = None,
    look_again: float | None = None,
) -> T:
    """What ``request`` answers. It gets an event that is set once nobody waits any more."""
    done: queue.Queue[T | ModelError] = queue.Queue(1)
    given_up = threading.Event()

    def run() -> None:
        try:
            done.put(request(given_up))
        except ModelError as exc:
            done.put(exc)
        except Exception:  # noqa: BLE001 (its text could hold the conversation)
            done.put(ModelError("provider_failed"))

    seconds = seconds or SECONDS
    end = time.monotonic() + seconds
    threading.Thread(target=run, name="ai-request", daemon=True).start()
    try:
        while True:
            try:
                got = done.get(timeout=min(seconds, look_again or LOOK_AGAIN))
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
