"""Tests for cockpit/footer_fields.py — the field table and its statusline_hide gate.

The field printers themselves are covered in tests/lib/test_footer.py.
"""

from __future__ import annotations

import pytest

import cockpit.footer_fields as footer_fields

_EXPECTED_FIELDS = [
    "context",
    "session-time",
    "bg-tasks",
    "rate-limit",
    "model",
    "cost",
    "permission-mode",
    "repo",
    "branch-identity",
    "worktree-status",
    "ticket",
    "pr-state",
    "pr-num",
    "pr-comments",
    "pr-checks",
    "pr-title",
    "pr-muted",
]


def test_the_table_covers_every_documented_field():
    assert list(footer_fields.FIELDS) == _EXPECTED_FIELDS


@pytest.mark.parametrize("name", _EXPECTED_FIELDS)
def test_field_prints_its_printers_value(monkeypatch, name):
    monkeypatch.setitem(footer_fields.FIELDS, name, lambda *a, **k: f"<<{name}>>")
    assert footer_fields.field(name, set(), "S", "/w") == f"<<{name}>>"


def test_field_routes_sid_to_session_fields_and_cwd_to_worktree_fields(monkeypatch):
    seen: dict[str, tuple] = {}
    monkeypatch.setitem(
        footer_fields.FIELDS, "model", lambda *a, **k: seen.update(model=(a, k)) or "m"
    )
    monkeypatch.setitem(
        footer_fields.FIELDS, "repo", lambda *a, **k: seen.update(repo=(a, k)) or "r"
    )
    footer_fields.field("model", set(), "S", "/w")
    footer_fields.field("repo", set(), "S", "/w")
    assert seen == {"model": (("S",), {}), "repo": (("/w",), {})}


@pytest.mark.parametrize("name", _EXPECTED_FIELDS)
def test_hidden_field_never_calls_its_printer(monkeypatch, name):
    calls = {"n": 0}

    def _tracked(*a, **k):
        calls["n"] += 1
        return "should never be seen"

    monkeypatch.setitem(footer_fields.FIELDS, name, _tracked)
    assert footer_fields.field(name, {name}, "S", "/w") == ""
    assert calls["n"] == 0


def test_a_failing_printer_prints_nothing(monkeypatch):
    def boom(*_a):
        raise RuntimeError("x")

    monkeypatch.setitem(footer_fields.FIELDS, "cost", boom)
    assert footer_fields.field("cost", set(), "S", "/w") == ""


def test_an_unknown_field_prints_nothing():
    assert footer_fields.field("nope", set(), "S", "/w") == ""
