"""Property tests for the cycle's workspace dedupe."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st

import cockpit.orchestrators.cycle as cycle
from cockpit.lib.git import Worktree

# Never created: `resolve()` on a missing path is lexical, so no symlink (macOS
# `/tmp`) can make two of these compare equal.
_ROOT = Path("/cockpit-prop")
_REPO = _ROOT / "repo"
_WTS = [_ROOT / f"wt{i}" for i in range(3)]
_IN_REPO_NO_WT = [_REPO, _REPO / "gone0", _REPO / "gone1"]
_FOREIGN = [_ROOT / "other-repo" / "feat", Path("/elsewhere")]

_workspaces = st.dictionaries(
    keys=st.integers(min_value=1, max_value=500),
    values=st.tuples(
        st.sampled_from(["[n] a", "[n] b", "[n] c"]),
        st.sampled_from([*_WTS, *_IN_REPO_NO_WT, *_FOREIGN, None]),
    ),
    max_size=12,
)


def _expected(workspaces: dict[int, tuple[str, Path | None]]) -> tuple[set, set]:
    """Oracle: a workspace on a live feature worktree groups by that path, any
    other in-repo workspace by name, and an out-of-repo one never groups. The
    lowest pid in each group survives."""
    groups: dict[object, list[int]] = {}
    for pid, (name, cwd) in workspaces.items():
        if cwd is None or cwd in _FOREIGN:
            continue
        groups.setdefault(cwd if cwd in _WTS else name, []).append(pid)
    keep = {f"workspace:{min(p)}" for p in groups.values()}
    closed = {f"workspace:{x}" for p in groups.values() for x in p if x != min(p)}
    return keep, closed


@pytest.mark.covers(
    "cycle.dedupe.lowest-pid~1",
    "cycle.dedupe.path-before-name~1",
    "cycle.dedupe.other-repo-untouched~1",
)
@given(_workspaces)
def test_dedupe_keeps_one_lowest_pid_per_group_and_never_touches_foreign(workspaces):
    ctx = cycle.RepoCycle(
        cfg={},
        repo_path=_REPO,
        owner="o",
        name="n",
        self_user="me",
        wts=[Worktree(path=_REPO, branch="main", is_primary=True)]
        + [Worktree(path=p, branch=f"me/{p.name}") for p in _WTS],
        prs=[],
        tracked={},
        names={f"workspace:{pid}": name for pid, (name, _) in workspaces.items()},
        cwds={
            f"workspace:{pid}": cwd
            for pid, (_, cwd) in workspaces.items()
            if cwd is not None
        },
        merged_branches={},
        merged_branches_deep={},
        pill_state={},
        dry=False,
        headless=False,
    )
    with patch.object(cycle, "cmux_close_workspace_best_effort") as close:
        keep = cycle._dedupe_workspaces(ctx)

    closed = [c.args[0] for c in close.call_args_list]
    want_keep, want_closed = _expected(workspaces)
    assert keep == want_keep
    assert sorted(closed) == sorted(want_closed)
    assert len(closed) == len(set(closed))  # no workspace closed twice
