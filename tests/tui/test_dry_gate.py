"""The TUI's outward row keys must refuse under --dry."""

import pytest

from cockpit.tui.app import CockpitApp
from cockpit.tui.widgets.worktree_table import WorktreeTable


def _app(dry):
    return CockpitApp(
        slow_tick=lambda *a, **k: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=dry,
    )


class _Acted(Exception):
    """Raised by any patched outward step: reaching it means the gate leaked."""


def _acted(*_a, **_k):
    raise _Acted


# Every row action that reaches outside cockpit. Each one's first step past the
# gate is `query_one` or `_focus_worktree`, both patched to raise.
_GATED = {
    "f": lambda app: app.action_focus_row(),
    "enter/double-click": lambda app: app.on_worktree_table_focus_request(
        WorktreeTable.FocusRequest("/wt")
    ),
    "a": lambda app: app.action_ask_row(),
    "A": lambda app: app.action_ask_snoozed(),
    "h": lambda app: app.action_hide_repo(),
    "n": lambda app: app.action_new_workspace(),
}


@pytest.mark.covers("dry.row-keys~1")
@pytest.mark.parametrize("act", list(_GATED.values()), ids=list(_GATED))
def test_outward_row_actions_do_nothing_under_dry(monkeypatch, act):
    seen: list[str] = []
    monkeypatch.setattr(CockpitApp, "notify", lambda self, m, **k: seen.append(m))
    monkeypatch.setattr(CockpitApp, "query_one", _acted)
    monkeypatch.setattr(CockpitApp, "_focus_worktree", _acted)
    act(_app(True))
    assert len(seen) == 1 and "disabled under --dry" in seen[0]


@pytest.mark.covers("row.focus~1")
def test_enter_focuses_the_row_when_not_dry(monkeypatch):
    focused: list[str] = []
    monkeypatch.setattr(
        CockpitApp, "_focus_worktree", lambda self, p: focused.append(p)
    )
    _app(False).on_worktree_table_focus_request(WorktreeTable.FocusRequest("/wt"))
    assert focused == ["/wt"]
