"""The order of the Conversations list and the folding of agent traffic
(``mvd/ui/static/conversations_view.js``), run in Node. Synthetic data only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import mvd.ui

NODE = shutil.which("node")
MODULE = Path(mvd.ui.__file__).parent / "static" / "conversations_view.js"
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")

ME = "pr_me"
KINDS = {ME: "person", "pr_other": "person", "pr_a": "agent", "pr_b": "agent"}


def _run(tmp_path: Path, function: str, *args: Any) -> Any:
    module = tmp_path / "view.mjs"
    module.write_text(MODULE.read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"import {{ {function} }} from {json.dumps(module.as_uri())};"
        f"console.log(JSON.stringify({function}(...{json.dumps(args)})));"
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


def _conversation(cid: str, unread: int = 0, direct: int = 0) -> dict[str, Any]:
    return {"id": cid, "unread": unread, "direct": direct}


def _message(seq: int, author: str = "pr_a", **more: Any) -> dict[str, Any]:
    return {
        "id": f"m_{seq}",
        "seq": seq,
        "author": author,
        "kind": "normal",
        "mentions": [],
        "assignee": None,
        "reply_to": None,
        "status": None,
        **more,
    }


def _conv(*members: str, private: bool = False) -> dict[str, Any]:
    return {
        "private": private,
        "members": [{"id": m, "name": m, "kind": KINDS[m]} for m in members],
    }


GROUP = _conv(ME, "pr_other", "pr_a", "pr_b")


def _shape(tmp_path: Path, messages: list[dict[str, Any]], conv: dict[str, Any] = GROUP) -> Any:
    """Each message seq on its own, or a list of seqs for a folded run."""
    parts = _run(tmp_path, "foldRuns", messages, conv, ME)
    return [
        [m["seq"] for m in p["messages"]] if p["folded"] else p["messages"][0]["seq"] for p in parts
    ]


def test_list_puts_what_is_for_me_first_then_unread_then_the_rest(tmp_path: Path) -> None:
    listed = [
        _conversation("read-new"),
        _conversation("unread-new", unread=3),
        _conversation("task", unread=1),
        _conversation("direct", unread=2, direct=1),
        _conversation("read-old"),
        _conversation("unread-old", unread=1),
    ]
    # An open task counts also after its message was read.
    tasks = [{"kind": "task", "conversation": "task"}, {"kind": "task", "conversation": "task"}]
    groups = _run(tmp_path, "groupConversations", listed, tasks)
    assert [(g["key"], [c["id"] for c in g["conversations"]]) for g in groups] == [
        ("for_you", ["task", "direct"]),
        ("unread", ["unread-new", "unread-old"]),
        ("rest", ["read-new", "read-old"]),
    ]
    assert [c["waiting"] for c in groups[0]["conversations"]] == [2, 1]


def test_unread_task_message_is_counted_once(tmp_path: Path) -> None:
    # The unread task message is in ``direct``; the attention list keeps tasks and mentions
    # apart, so its numbers are the ones that add up.
    listed = [_conversation("both", unread=2, direct=2)]
    items = [
        {"kind": "task", "conversation": "both"},
        {"kind": "mention", "conversation": "both", "count": 1},
    ]
    groups = _run(tmp_path, "groupConversations", listed, items)
    assert groups[0]["conversations"][0]["waiting"] == 2


def test_empty_groups_are_left_out(tmp_path: Path) -> None:
    assert _run(tmp_path, "groupConversations", [], []) == []
    groups = _run(tmp_path, "groupConversations", [_conversation("x")], [])
    assert [g["key"] for g in groups] == ["rest"]


def test_a_run_between_agents_folds(tmp_path: Path) -> None:
    messages = [_message(1), _message(2, "pr_b"), _message(3), _message(4, ME)]
    assert _shape(tmp_path, messages) == [[1, 2, 3], 4]


def test_one_agent_message_alone_is_not_folded(tmp_path: Path) -> None:
    assert _shape(tmp_path, [_message(1), _message(2, ME)]) == [1, 2]


@pytest.mark.parametrize(
    "visible",
    [
        {"mentions": [ME]},
        {"mentions": ["pr_other"]},
        {"kind": "question"},
        {"kind": "task", "assignee": "pr_b", "status": "open"},
        {"author": "pr_other"},
        {"author": "pr_unknown"},
    ],
)
def test_messages_for_people_questions_and_tasks_stay_visible(
    tmp_path: Path, visible: dict[str, Any]
) -> None:
    messages = [_message(1), _message(2, "pr_b"), _message(3, **visible)]
    assert _shape(tmp_path, messages) == [[1, 2], 3]


def test_an_answer_to_a_person_stays_visible(tmp_path: Path) -> None:
    # The first message after a person's, and a reply to a person's message further down.
    messages = [
        _message(1, ME),
        _message(2),
        _message(3, "pr_b"),
        _message(4),
        _message(5, "pr_b", reply_to="m_1"),
    ]
    assert _shape(tmp_path, messages) == [1, 2, [3, 4], 5]


def test_a_conversation_with_one_other_member_is_never_folded(tmp_path: Path) -> None:
    messages = [_message(1), _message(2), _message(3)]
    assert _shape(tmp_path, messages, _conv(ME, "pr_a")) == [1, 2, 3]
    assert _shape(tmp_path, messages, _conv(ME, "pr_a", private=True)) == [1, 2, 3]


def test_first_waiting_message(tmp_path: Path) -> None:
    messages = [
        _message(1, mentions=[ME]),
        _message(2, kind="task", assignee=ME, status="open"),
        _message(3, mentions=[ME]),
        _message(4),
        _message(5, mentions=[ME]),
    ]
    # Two unread mentions: 3 and 5; the open task before them comes first.
    assert _run(tmp_path, "firstWaiting", messages, GROUP, ME, 2) == "m_2"
    messages[1]["status"] = "done"
    assert _run(tmp_path, "firstWaiting", messages, GROUP, ME, 2) == "m_3"
    assert _run(tmp_path, "firstWaiting", messages, GROUP, ME, 0) == ""


def test_a_message_with_a_request_is_never_folded(tmp_path: Path) -> None:
    messages = [_message(1, "pr_a"), _message(2, "pr_b"), _message(3, "pr_a"), _message(4, "pr_b")]
    parts = _run(tmp_path, "foldRuns", messages, GROUP, ME, [messages[2]["id"]])
    assert [[m["seq"] for m in p["messages"]] for p in parts] == [[1, 2], [3], [4]]
