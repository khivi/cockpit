"""turn_in_flight through real JSONL files under a temporary home."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

TMP_HOME = tempfile.mkdtemp(prefix="b10_home_")
os.environ["HOME"] = TMP_HOME

import pytest  # noqa: E402

from cockpit.lib import transcript  # noqa: E402


@pytest.fixture
def project(tmp_path):
    projects = transcript.CLAUDE_PROJECTS_DIR
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(cwd.resolve()))
    proj = projects / slug
    created: list[Path] = []

    def write(session, *records, age_seconds=0.0, mtime=None):
        proj.mkdir(parents=True, exist_ok=True)
        path = proj / f"{session}-{tmp_path.name}.jsonl"
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
        )
        created.append(path)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        elif age_seconds:
            import time

            stamp = time.time() - age_seconds
            os.utime(path, (stamp, stamp))
        return path

    yield cwd, write
    for p in created:
        p.chmod(0o644)
    shutil.rmtree(proj, ignore_errors=True)


def tool_use(call_id, name="Bash"):
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": call_id, "name": name}],
        },
    }


def tool_result(call_id):
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": call_id}],
        },
    }


def text_rec(body="done"):
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": body}]},
    }


def test_an_answered_call_is_not_in_flight(project):
    cwd, write = project
    write("s1", tool_use("c1"), tool_result("c1"), text_rec())
    assert transcript.turn_in_flight(cwd) is False


def test_an_unanswered_call_is_in_flight(project):
    cwd, write = project
    write("s1", tool_use("c1"), tool_result("c1"), tool_use("c2"))
    assert transcript.turn_in_flight(cwd) is True


def test_a_pending_permission_reads_as_in_flight(project):
    cwd, write = project
    write("s1", tool_use("c1", name="AskUserQuestion"))
    assert transcript.turn_in_flight(cwd) is True


def test_no_transcript_cannot_be_told(project):
    cwd, _ = project
    assert transcript.turn_in_flight(cwd) is None


def test_a_transcript_past_the_live_window_cannot_be_told(project):
    cwd, write = project
    write(
        "s1",
        tool_use("c1"),
        tool_result("c1"),
        age_seconds=transcript.LIVE_WINDOW_SECONDS + 60,
    )
    assert transcript.turn_in_flight(cwd) is None


def test_a_sibling_session_in_flight_answers_for_the_whole_worktree(project):
    import time

    cwd, write = project
    now = time.time()
    write("s_busy", tool_use("c1"), mtime=now - 10)
    write("s_quiet", tool_use("c2"), tool_result("c2"), text_rec(), mtime=now)
    assert transcript.turn_in_flight(cwd) is True
