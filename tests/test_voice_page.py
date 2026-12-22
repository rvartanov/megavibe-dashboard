"""The sums of a spoken turn in the page (``mvd/ui/static/voice_sound.js``), in Node, and what
the page may never do with speech (ADR 0022 decisions 3 and 6)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.ui
from mvd.ai.web import STATUS

NODE = shutil.which("node")
STATIC = Path(mvd.ui.__file__).parent / "static"
needs_node = pytest.mark.skipif(NODE is None, reason="needs node")


def _run(tmp_path: Path, expression: str) -> Any:
    module = tmp_path / "sound.mjs"
    module.write_text((STATIC / "voice_sound.js").read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"import * as m from {json.dumps(module.as_uri())};"
        f"console.log(JSON.stringify({expression}));"
    )
    done = subprocess.run(
        [str(NODE), "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@needs_node
def test_samples_become_16_bit_little_endian(tmp_path: Path) -> None:
    found = _run(tmp_path, "[...new Uint8Array(m.pcm16([0, 1, -1, 2, NaN]))]")
    assert found == [0, 0, 0xFF, 0x7F, 0x00, 0x80, 0xFF, 0x7F, 0, 0]


@needs_node
@pytest.mark.parametrize(
    ("levels", "why", "after"),
    [
        ([0.1] * 60, "full", 45),
        ([0.0] * 60, "nothing", 8),
        ([0.1, 0.1, 0.0, 0.0, 0.0, 0.0], "silence", 5),
        ([0.1, 0.0, 0.0, 0.1, 0.0, 0.0, 0.1], "", 7),
    ],
)
def test_when_a_recording_ends(tmp_path: Path, levels: list[float], why: str, after: int) -> None:
    """One second per piece: a pause is fine, a silence after words ends the turn."""
    found = _run(
        tmp_path,
        "(() => { const next = m.follow(45); let n = 0;"
        f" for (const level of {json.dumps(levels)}) {{ n += 1; const why = next(level, 1);"
        " if (why) return [why, n]; } return ['', n]; })()",
    )
    assert found == [why, after]


@needs_node
def test_the_words_go_in_at_the_cursor(tmp_path: Path) -> None:
    assert _run(tmp_path, "m.putIn('', 0, 0, 'hello')") == {"value": "hello", "cursor": 5}
    assert _run(tmp_path, "m.putIn('ab cd', 2, 3, 'x')") == {"value": "ab x cd", "cursor": 4}
    assert _run(tmp_path, "m.putIn('ab\\n', 3, 3, 'x')") == {"value": "ab\nx", "cursor": 4}


def test_the_page_never_sends_a_turn_as_a_message_and_uses_no_browser_recognition() -> None:
    source = (STATIC / "voice.js").read_text(encoding="utf-8")
    assert "/api/concierge" not in source
    assert "requestSubmit" not in source
    assert ".submit(" not in source
    assert "SpeechRecognition" not in source
    assert "localService" in source


def test_every_reason_and_text_of_voice_is_there() -> None:
    source = (STATIC / "voice.js").read_text(encoding="utf-8")
    found = re.search(r"const CODES = \[(.*?)\]", source)
    assert found is not None
    codes = set(re.findall(r'"([a-z_]+)"', found.group(1)))
    # The sound the page makes itself is never malformed, so that one has no own text.
    own = {"bad_sound", "no_text", "text_too_long"}  # an answer to read always has a text
    assert set(STATUS) - own <= codes
    assert "voice.aloud.error.text_too_long" in source
    keys = set(re.findall(r'"(voice\.[a-z_.]+)"', source)) | {f"voice.error.{c}" for c in codes}
    folder = STATIC.parents[1] / "core" / "i18n"
    for lang in ("en", "nl"):
        catalogue = json.loads((folder / f"{lang}.json").read_text(encoding="utf-8"))
        assert sorted(k for k in keys if k not in catalogue) == [], lang
        unused = {k for k in catalogue if k.startswith("voice.")} - keys
        assert unused == set(), lang
