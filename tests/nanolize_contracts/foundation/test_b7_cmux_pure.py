from pathlib import Path

import pytest

import cockpit.lib.cmux as cmux_mod
from cockpit.lib.cmux import Answer, answers_by_cwd, rest_pending


@pytest.mark.parametrize(
    ("reason", "pending"),
    [
        (None, False),
        ("mid-turn", True),
        ("not at rest (Needs input)", True),
        ("not at rest (no Claude session)", True),
        ("parked", False),
        ("muted or snoozed", False),
    ],
)
def test_rest_pending_is_true_only_for_a_wait_that_ends_on_its_own(reason, pending):
    assert rest_pending(reason) is pending


def test_answers_by_cwd_keeps_the_newest_completed_answer_per_cwd(monkeypatch):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF")
    workspaces = [
        {"id": "W1", "current_directory": "/r/feat"},
        {"id": "W2", "current_directory": "/r/feat"},
        {"id": "W3", "current_directory": "/r/other"},
        {"id": "SELF", "current_directory": "/r/cockpit"},
    ]

    def n(ws, sub, body, ts, read):
        return {"workspace_id": ws, "subtitle": sub, "body": body,
                "created_at": ts, "is_read": read}

    notifications = [
        n("W1", "Completed in feat", "old", "2026-11-29T10:00:00Z", True),
        n("W2", "Completed in feat", "new", "2026-11-29T11:00:00Z", False),
        n("W1", "Waiting", "ping", "2026-11-29T12:00:00Z", False),
        n("W3", "Waiting", "ping", "2026-11-29T12:00:00Z", False),
        n("SELF", "Completed in cockpit", "x", "2026-11-29T12:00:00Z", False),
        n("GONE", "Completed in gone", "y", "2026-11-29T12:00:00Z", False),
    ]
    assert answers_by_cwd(notifications, workspaces) == {
        Path("/r/feat"): Answer("new", "2026-11-29T11:00:00Z", False)
    }


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ([], []),
        ([3000, 3001], [3000, 3001]),
        ([{"port": 5173, "pid": 1}, "3000", 3000], [3000, 5173]),
        (["x", None, True, 0, 70000, {"nope": 1}], []),
        (None, []),
    ],
)
def test_parse_ports_accepts_ints_strings_and_objects(raw, want):
    assert cmux_mod.parse_ports(raw) == want
