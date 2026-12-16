import os
from cockpit.lib import run

from cockpit.orchestrators.teardown import (
    TeardownRequest,
    teardown,
    worktree_state_blockers,
)


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e.x",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@e.x")
    run(["git", "-C", str(cwd), *args], env=env)


def mkrepo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("a\n", encoding="utf-8")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "init")
    return r


def test_dirty_tree_blocks_even_when_merged(tmp_path):
    r = mkrepo(tmp_path)
    (r / "b.txt").write_text("b\n", encoding="utf-8")
    assert worktree_state_blockers(r, branch="main", pr_merged=True) == [
        "1 uncommitted file(s)"
    ]
    (r / "c.txt").write_text("c\n", encoding="utf-8")
    assert worktree_state_blockers(r, pr_merged=True, is_primary=True) == [
        "2 uncommitted file(s)"
    ]


def test_forced_teardown_refuses_dirty_and_keeps_tree(tmp_path):
    r = mkrepo(tmp_path)
    (r / "b.txt").write_text("b\n", encoding="utf-8")
    req = TeardownRequest(ref="r", worktree_path=r, repo_path=r, branch="main", forced=True)
    assert teardown(req, dry=True) == (False, ["1 uncommitted file(s)"])
    assert (r / "b.txt").exists()
