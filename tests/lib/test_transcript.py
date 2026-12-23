"""`lib.transcript` — real JSONL on tmp_path, per the leaf-module rule.

The records are the shapes Claude Code actually writes (verified against a live
session): an assistant message whose content carries a `tool_use` block, and a
user message whose content carries the answering `tool_result`.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from cockpit.lib import transcript


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Point `CLAUDE_PROJECTS_DIR` at tmp_path and hand back a writer.

    Patched on `lib.transcript`, which imported the name — patching `lib.cache`
    would leave this module's own reference bound to the real home directory.
    """
    monkeypatch.setattr(transcript, "CLAUDE_PROJECTS_DIR", tmp_path / "projects")
    cwd = tmp_path / "worktree"
    cwd.mkdir()

    def write(session: str, *records: dict, age_seconds: float = 0.0) -> None:
        proj = (tmp_path / "projects") / transcript._claude_project_slug(cwd)
        proj.mkdir(parents=True, exist_ok=True)
        path = proj / f"{session}.jsonl"
        path.write_text(
            "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
        )
        if age_seconds:
            stamp = time.time() - age_seconds
            os.utime(path, (stamp, stamp))

    return cwd, write


def _tool_use(call_id: str, name: str = "Bash") -> dict:
    return {
        "type": "assistant",
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": call_id, "name": name}],
        },
    }


def _tool_result(call_id: str) -> dict:
    return {
        "type": "user",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": call_id}],
        },
    }


def _text(body: str = "done") -> dict:
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": body}]},
    }


def test_an_answered_call_is_not_in_flight(project):
    cwd, write = project
    write("s1", _tool_use("c1"), _tool_result("c1"), _text())
    assert transcript.turn_in_flight(cwd) is False


def test_an_unanswered_call_is_in_flight(project):
    cwd, write = project
    write("s1", _tool_use("c1"), _tool_result("c1"), _tool_use("c2"))
    assert transcript.turn_in_flight(cwd) is True


def test_a_pending_permission_reads_as_in_flight(project):
    """A prompt awaiting the user is an unanswered `tool_use` like any other.

    Verified live: the id stayed unanswered for the whole window an
    `AskUserQuestion` was on screen. This is why the transcript must never feed
    the send gate — it cannot tell this from an ordinary running call.
    """
    cwd, write = project
    write("s1", _tool_use("c1", name="AskUserQuestion"))
    assert transcript.turn_in_flight(cwd) is True


def test_no_transcript_cannot_be_told(project):
    cwd, _ = project
    assert transcript.turn_in_flight(cwd) is None


def test_a_transcript_past_the_live_window_cannot_be_told(project):
    """Nothing has run here recently enough to have an opinion.

    Reported as None rather than False: the caller must not read the absence of
    a recent session as evidence that one is at rest.
    """
    cwd, write = project
    write(
        "s1",
        _tool_use("c1"),
        _tool_result("c1"),
        age_seconds=transcript.LIVE_WINDOW_SECONDS + 60,
    )
    assert transcript.turn_in_flight(cwd) is None


def test_a_sibling_session_in_flight_answers_for_the_whole_worktree(project):
    """The union, not the newest by mtime.

    A `use_worktree: false` repo hosts several sessions at one cwd. Picking by
    mtime reported at-rest while a sibling was mid-turn — observed on a live
    worktree, which is what this rule is for. `s_busy` is written first so it is
    the OLDER file, i.e. the one an mtime pick would discard.
    """
    cwd, write = project
    write("s_busy", _tool_use("c1"))
    time.sleep(0.01)
    write("s_quiet", _tool_use("c2"), _tool_result("c2"), _text())
    assert transcript.turn_in_flight(cwd) is True


def test_every_session_quiet_is_not_in_flight(project):
    cwd, write = project
    write("s1", _tool_use("c1"), _tool_result("c1"))
    write("s2", _tool_use("c2"), _tool_result("c2"))
    assert transcript.turn_in_flight(cwd) is False


def test_a_half_written_last_line_is_skipped_not_fatal(project):
    """The file is appended live, so the tail can be a partial record."""
    cwd, write = project
    write("s1", _tool_use("c1"), _tool_result("c1"))
    path = next((transcript.CLAUDE_PROJECTS_DIR).glob("*/s1.jsonl"))
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"type": "assistant", "message": {"content": [{"type": "too')
    assert transcript.turn_in_flight(cwd) is False


def test_an_id_less_block_decides_nothing(project):
    cwd, write = project
    malformed = {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "tool_use"}]},
    }
    write("s1", _tool_use("c1"), _tool_result("c1"), malformed)
    assert transcript.turn_in_flight(cwd) is False


def test_records_without_a_content_list_are_ignored(project):
    """The corpus carries `system`, `mode`, `attachment` and friends, none of
    which have a message content list at all."""
    cwd, write = project
    write(
        "s1",
        {"type": "system", "subtype": "turn_duration", "durationMs": 1200},
        {"type": "mode", "mode": "normal"},
        {"type": "summary", "message": {"content": "a plain string"}},
        _tool_use("c1"),
        _tool_result("c1"),
    )
    assert transcript.turn_in_flight(cwd) is False


def test_an_unreadable_session_cannot_be_told(project):
    cwd, write = project
    write("s1", _tool_use("c1"), _tool_result("c1"))
    path = next((transcript.CLAUDE_PROJECTS_DIR).glob("*/s1.jsonl"))
    path.chmod(0o000)
    try:
        assert transcript.turn_in_flight(cwd) is None
    finally:
        path.chmod(0o644)


def test_in_flight_outranks_an_unreadable_sibling(project):
    """A definite yes needs no second opinion — and refusing is what both
    answers lead to anyway, so the certain one is reported."""
    cwd, write = project
    write("s_busy", _tool_use("c1"))
    write("s_broken", _tool_use("c2"), _tool_result("c2"))
    path = next((transcript.CLAUDE_PROJECTS_DIR).glob("*/s_broken.jsonl"))
    path.chmod(0o000)
    try:
        assert transcript.turn_in_flight(cwd) is True
    finally:
        path.chmod(0o644)


# ── submitted_body: what actually reached the composer ──────────────────────


def _user_text(text: str) -> dict:
    return {
        "type": "user",
        "timestamp": "2026-09-29T12:00:00.000Z",
        "message": {"role": "user", "content": [{"type": "text", "text": text}]},
    }


def _queued(text: str, *, at: str = "2026-09-29T12:00:00.000Z") -> dict:
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "timestamp": at,
        "content": text,
    }


def _queued_attachment(text: str) -> dict:
    return {
        "timestamp": "2026-09-29T12:00:00.000Z",
        "attachment": {"type": "queued_command", "prompt": text},
    }


def test_submitted_body_reads_a_plain_user_turn(project):
    cwd, write = project
    write("s1", _user_text("hello there, this is the body"))
    assert transcript.submitted_body(cwd, "hello there") == (
        "hello there, this is the body"
    )


def test_submitted_body_reads_a_body_queued_mid_turn(project):
    """The shape the garbled prompt actually arrived as: typed into a session
    whose turn was still running, so Claude Code queued it rather than
    starting it."""
    cwd, write = project
    write("s1", _queued("hello there, this is the body"))
    assert transcript.submitted_body(cwd, "hello there") == (
        "hello there, this is the body"
    )


def test_submitted_body_reads_a_queued_command_attachment(project):
    cwd, write = project
    write("s1", _queued_attachment("hello there, this is the body"))
    assert transcript.submitted_body(cwd, "hello there") == (
        "hello there, this is the body"
    )


def test_submitted_body_is_none_when_nothing_matches(project):
    cwd, write = project
    write("s1", _user_text("an unrelated turn"))
    assert transcript.submitted_body(cwd, "hello there") is None


def test_submitted_body_is_none_with_no_transcript_at_all(project):
    cwd, _ = project
    assert transcript.submitted_body(cwd, "hello there") is None


def test_submitted_body_returns_the_newest_match(project):
    """A re-delivery must not be judged against an older copy of itself."""
    cwd, write = project
    write(
        "s1",
        _queued("hello there, the old one", at="2026-09-29T11:00:00.000Z"),
        _queued("hello there, the new one", at="2026-09-29T12:00:00.000Z"),
    )
    assert transcript.submitted_body(cwd, "hello there") == ("hello there, the new one")


def test_submitted_body_surfaces_a_garbled_body(project):
    """The regression this exists for: the first 24 characters land intact and
    chunks go missing after them, so a prefix check passes while the session
    acts on a corrupted prompt."""
    cwd, write = project
    sent = "You are starting a fresh task on branch dat-340. Rename the branch."
    write("s1", _queued("You are starting a fresh task on branch dat-3ame the branch."))
    assert transcript.submitted_body(cwd, sent[:24]) != sent


def test_submitted_body_skips_an_unparsable_line(project):
    cwd, write = project
    proj = transcript.CLAUDE_PROJECTS_DIR / transcript._claude_project_slug(cwd)
    proj.mkdir(parents=True, exist_ok=True)
    (proj / "s1.jsonl").write_text(
        "{half written\n" + json.dumps(_queued("hello there, intact")) + "\n",
        encoding="utf-8",
    )
    assert transcript.submitted_body(cwd, "hello there") == "hello there, intact"


def _reply(text: str, **extra) -> dict:
    return {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
        **extra,
    }


def test_turns_since_reports_each_recent_session_with_its_end_state(project):
    cwd, write = project
    write("old", _reply("ancient"), age_seconds=7200)
    write("done", _reply("Opened PR #4.\nDetails follow."), age_seconds=60)
    write("busy", _reply("Running tests"), _tool_use("t1"), age_seconds=30)
    write("dead", _reply("API Error: overloaded", isApiErrorMessage=True))
    write("silent", _tool_result("t9"))

    got = transcript.turns_since(cwd, time.time() - 3600)

    assert got == [
        ("error", "API Error: overloaded"),
        ("running", "Running tests"),
        ("idle", "Opened PR #4."),
    ]


def test_turns_since_without_a_project_dir_is_empty(project):
    cwd, _ = project
    assert transcript.turns_since(cwd, 0.0) == []


def test_has_conversation_true_for_any_age_jsonl(project, tmp_path):
    cwd, write = project
    projects = tmp_path / "projects"
    assert transcript.has_conversation(cwd, projects) is False
    write("s1", _tool_use("a"), age_seconds=10 * transcript.LIVE_WINDOW_SECONDS)
    (projects / transcript._claude_project_slug(cwd) / "notes.txt").write_text("x")
    assert transcript.has_conversation(cwd, projects) is True
    assert transcript.has_conversation(tmp_path / "other", projects) is False


def test_has_reply_needs_an_assistant_record_not_just_a_transcript(project, tmp_path):
    cwd, write = project
    projects = tmp_path / "projects"
    assert transcript.has_reply(cwd, projects) is False
    typed = {"role": "user", "content": '/color blue "assistant"'}
    write("s1", {"type": "user", "message": typed})
    assert transcript.has_conversation(cwd, projects) is True
    assert transcript.has_reply(cwd, projects) is False
    write("s2", _reply("hello"), age_seconds=10 * transcript.LIVE_WINDOW_SECONDS)
    assert transcript.has_reply(cwd, projects) is True


def test_has_reply_remembers_a_true_without_rereading(project, tmp_path, monkeypatch):
    monkeypatch.setattr(transcript, "_replied_dirs", set())
    cwd, write = project
    projects = tmp_path / "projects"
    write("s1", _reply("hello"))
    assert transcript.has_reply(cwd, projects) is True
    for path in projects.glob("*/*.jsonl"):
        path.unlink()
    assert transcript.has_reply(cwd, projects) is True


def test_has_reply_does_not_remember_a_false(project, tmp_path, monkeypatch):
    monkeypatch.setattr(transcript, "_replied_dirs", set())
    cwd, write = project
    projects = tmp_path / "projects"
    assert transcript.has_reply(cwd, projects) is False
    write("s1", _reply("hello"))
    assert transcript.has_reply(cwd, projects) is True


def _session(projects, launch, *records, age_seconds=0.0, name="s"):
    """A transcript filed under `launch`'s slug, as Claude Code files it."""
    proj = projects / transcript._claude_project_slug(launch)
    proj.mkdir(parents=True, exist_ok=True)
    path = proj / f"{name}.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    if age_seconds:
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
    return path


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_session_cwds_reads_newest_record_that_carries_a_cwd(tmp_path):
    """The last line is often a snapshot or cost record with no `cwd`; the
    session's current folder is the newest record that has one."""
    projects, a, b = tmp_path / "p", tmp_path / "a", tmp_path / "b"
    _session(
        projects,
        a,
        {"type": "user", "cwd": str(a)},
        {"type": "assistant", "cwd": str(b)},
        {"type": "file-history-snapshot"},
    )
    assert transcript.session_cwds(projects) == {
        transcript._claude_project_slug(a): [b]
    }


def test_session_cwds_tail_read_drops_the_partial_first_line(tmp_path):
    """A transcript past the tail window is read from mid-line; the cut line is
    dropped and the cwd still comes from the newest complete record."""
    projects, a, b = tmp_path / "p", tmp_path / "a", tmp_path / "b"
    pad = "x" * (transcript._TAIL_BYTES * 2)
    _session(
        projects,
        a,
        {"type": "user", "cwd": str(a), "pad": pad},
        {"type": "assistant", "cwd": str(b)},
    )
    assert transcript.session_cwds(projects) == {
        transcript._claude_project_slug(a): [b]
    }


def test_session_cwds_keeps_every_session_under_one_host(tmp_path):
    """Two sessions launched from one folder are two answers, not one."""
    projects, a, b = tmp_path / "p", tmp_path / "a", tmp_path / "b"
    _session(projects, a, {"cwd": str(a)}, name="one")
    _session(projects, a, {"cwd": str(b)}, name="two")
    got = transcript.session_cwds(projects)
    assert got is not None
    assert sorted(got[transcript._claude_project_slug(a)]) == sorted([a, b])


@pytest.mark.covers("spawn.held-elsewhere-own~1")
def test_session_cwds_skips_transcripts_past_the_hold_window(tmp_path):
    projects, a, b = tmp_path / "p", tmp_path / "a", tmp_path / "b"
    _session(
        projects,
        a,
        {"cwd": str(b)},
        age_seconds=transcript.HOLD_WINDOW_SECONDS + 60,
    )
    _session(projects, a, {"type": "summary"}, name="no-cwd")
    assert transcript.session_cwds(projects) == {}


@pytest.mark.covers("spawn.held-elsewhere-unreadable~1")
def test_session_cwds_none_when_projects_dir_cannot_be_listed(tmp_path):
    """`None` is "couldn't ask"; a missing dir is "no sessions"."""
    not_a_dir = tmp_path / "file"
    not_a_dir.write_text("")
    assert transcript.session_cwds(not_a_dir) is None
    assert transcript.session_cwds(tmp_path / "missing") == {}


def _held(tmp_path, session_cwd, *, launch=None, host_cwd=None):
    a = tmp_path / "a"
    wt = tmp_path / "wt"
    for d in (a, wt):
        d.mkdir(exist_ok=True)
    launch = a if launch is None else launch
    sessions = {transcript._claude_project_slug(launch): [session_cwd]}
    hosts = [a if host_cwd is None else host_cwd]
    return transcript.held_by(wt, sessions, hosts), a, wt


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_held_by_names_the_open_host_of_a_session_inside_the_worktree(tmp_path):
    got, a, _ = _held(tmp_path, tmp_path / "wt" / "sub")
    assert got == a.resolve()


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_held_by_releases_once_the_host_workspace_closes(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    got, _, _ = _held(tmp_path, tmp_path / "wt", host_cwd=other)
    assert got is None


@pytest.mark.covers("spawn.held-elsewhere-own~1")
def test_held_by_ignores_a_session_rooted_at_the_worktree(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    got, _, _ = _held(tmp_path, wt, launch=wt, host_cwd=wt)
    assert got is None


@pytest.mark.covers("spawn.held-elsewhere~1")
def test_held_by_is_not_fooled_by_a_sibling_sharing_the_name_prefix(tmp_path):
    """`/x/wt-other` is not under `/x/wt`: the test is path ancestry, never a
    string prefix."""
    sibling = tmp_path / "wt-other"
    sibling.mkdir()
    got, _, _ = _held(tmp_path, sibling)
    assert got is None


@pytest.mark.covers("spawn.held-elsewhere-own~1")
def test_held_by_ignores_own_session_when_an_open_workspace_shares_its_slug(
    tmp_path,
):
    """`wt.b` and `wt-b` slug alike; the worktree's own session must not read
    as held by the unrelated workspace at `wt.b`."""
    wt, lookalike = tmp_path / "wt-b", tmp_path / "wt.b"
    wt.mkdir()
    lookalike.mkdir()
    sessions = {transcript._claude_project_slug(wt): [wt]}
    assert transcript.held_by(wt, sessions, [lookalike]) is None
