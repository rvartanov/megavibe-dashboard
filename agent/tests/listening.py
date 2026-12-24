"""A server thread for a test, that is really gone when the test ends."""

from __future__ import annotations

import contextlib
import socket
import threading
from collections.abc import Callable, Iterator


@contextlib.contextmanager
def answering(listener: socket.socket, serve: Callable[[], object]) -> Iterator[threading.Thread]:
    """Run ``serve``, which accepts from ``listener`` until that is closed, and see it end.

    Closing alone is not enough. A thread on its way into ``accept`` already holds the number of
    the socket, and the next test's socket can get that number: the old server then takes a
    connection that was meant for the new one.
    """
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield thread
    finally:
        with listener:
            listener.shutdown(socket.SHUT_RDWR)  # wakes an ``accept``; closing does not
        thread.join(10)
        assert not thread.is_alive(), "the server of this test is still there"
