import pytest
from hypothesis import given
from hypothesis import strategies as st

from cockpit.tui.widgets import tickets_screen, worktree_table


@pytest.mark.covers("table.truncate~1")
@pytest.mark.parametrize(
    "ellipsize", [worktree_table._ellipsize, tickets_screen._ellipsize]
)
@given(st.text(max_size=40), st.integers(0, 30))
def test_ellipsize_keeps_short_text_and_caps_long_text(ellipsize, text, limit):
    out = ellipsize(text, limit)
    if len(text) <= limit + 1:
        assert out == text  # one over the limit passes whole: "…" saves nothing
    else:
        assert out == text[:limit] + "…"
        assert len(out) == limit + 1
