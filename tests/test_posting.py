"""What MVD posts to others: a time limit over the whole of it, and only the status is read."""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from mvd.core import push, wake

LIMIT = 0.5
AMPLE = 8.0  # for an answer that is good: a busy machine must not fail it
HEAD = b"HTTP/1.1 200 OK\r\nX-Slow: "  # the status, and headers that never end
BODY = b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n\r\n"  # a body that never ends

SENDERS = [
    pytest.param(lambda url: wake.http_send(url, {}, b"{}"), id="wake"),
    pytest.param(lambda url: push.http_post(url, {}, b"{}"), id="push"),
]


@pytest.fixture
def dripping(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[bytes], str]]:
    """A local receiver that says ``start`` and then a byte every 0.1 seconds."""
    monkeypatch.setattr(wake, "TIMEOUT", LIMIT)
    monkeypatch.setattr(push, "TIMEOUT", LIMIT)
    stop = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    # A backstop, so that a missing deadline fails the test instead of hanging it.
    backstop = threading.Timer(12, stop.set)
    backstop.start()

    def serve(start: bytes) -> str:
        def drip() -> None:
            conn, _ = listener.accept()
            with conn, contextlib.suppress(OSError):
                conn.sendall(start)
                while not stop.wait(0.1):
                    conn.sendall(b"x")

        threading.Thread(target=drip, daemon=True).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}/"

    yield serve
    stop.set()
    backstop.cancel()
    listener.close()


@pytest.mark.parametrize("send", SENDERS)
def test_an_answer_that_never_gets_going_is_cut_off(
    dripping: Callable[[bytes], str], send: Callable[[str], object]
) -> None:
    began = time.monotonic()
    with pytest.raises(TimeoutError, match="no answer within"):
        send(dripping(HEAD))
    assert time.monotonic() - began < 6


@pytest.mark.parametrize("send", SENDERS)
def test_the_body_of_an_answer_is_not_waited_for(
    dripping: Callable[[bytes], str],
    send: Callable[[str], object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for sender in (wake, push):
        monkeypatch.setattr(sender, "TIMEOUT", AMPLE)
    began = time.monotonic()
    assert send(dripping(BODY)) in (None, 200)
    assert time.monotonic() - began < AMPLE - 1
