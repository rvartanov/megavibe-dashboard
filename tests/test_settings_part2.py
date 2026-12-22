"""Server settings, part 2 (ADR 0011; design section 3.3): the heartbeats of the background
work. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_settings import make

from mvd import app as mvd_app
from mvd.core import heartbeat
from mvd.core.context import Core


@pytest.fixture
def core(tmp_path: Path) -> Iterator[Core]:
    built = make(tmp_path)
    yield built
    built.store.close()


# -- background work --------------------------------------------------------------------


def test_wake_delivery_beats(core: Core) -> None:
    before = heartbeat.status(core, [heartbeat.WAKE])
    assert before.items[0]["state"] == "not_set_up"
    # Wake delivery is optional: never run does not make the card "not set up".
    assert before.state == "works"
    mvd_app.wake_send(core)
    after = heartbeat.status(core, [heartbeat.WAKE])
    assert after.items[0]["state"] == "works"
    assert after.items[0]["last_run_at"]
    late = heartbeat.status(core, [heartbeat.WAKE], now=datetime.now(UTC) + timedelta(hours=1))
    assert late.state == "problem"


def test_job_names_are_checked() -> None:
    with pytest.raises(ValueError, match=r"domain\.job"):
        heartbeat.Job("Bad Name", "x", "mvd x", timedelta(minutes=1))
