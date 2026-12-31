from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
from pathlib import Path

from cockpit.lib.git import Worktree


def make_bin_on_path(tmp_path: Path, monkeypatch, *names: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        f = bin_dir / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


def make_shim_on_path(tmp_path: Path, monkeypatch, name: str) -> Path:
    """Plant a shim for `name` that appends its argv to tmp_path/<name>.log
    on each call. PATH is prepended (not pinned) so system binaries remain
    available — required for shell-hook tests that exec the SUT script."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    log = tmp_path / f"{name}.log"
    shim = bin_dir / name
    shim.write_text(f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{log}"\n')
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def _git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)


def make_git_repo(
    tmp_path: Path,
    *,
    branch: str = "feature",
    ahead: int = 0,
    behind: int = 0,
    status: tuple[int, int, int] = (0, 0, 0),
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", branch)
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "f").write_text("x")
    _git(repo, "add", "f")
    _git(repo, "commit", "-q", "-m", "init")

    staged, unstaged, untracked = status
    if unstaged > 0:
        for i in range(unstaged):
            (repo / f"m{i}").write_text("orig")
            _git(repo, "add", f"m{i}")
        _git(repo, "commit", "-q", "-m", "tracked")

    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-q", "-b", branch, str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "-u", "origin", branch)

    if behind > 0:
        scratch = tmp_path / "scratch"
        _git(tmp_path, "clone", "-q", str(origin), str(scratch))
        _git(scratch, "config", "user.email", "t@t")
        _git(scratch, "config", "user.name", "t")
        for i in range(behind):
            (scratch / f"b{i}").write_text(str(i))
            _git(scratch, "add", f"b{i}")
            _git(scratch, "commit", "-q", "-m", f"b{i}")
        _git(scratch, "push", "-q", "origin", branch)
        _git(repo, "fetch", "-q", "origin")

    for i in range(ahead):
        (repo / f"a{i}").write_text(str(i))
        _git(repo, "add", f"a{i}")
        _git(repo, "commit", "-q", "-m", f"a{i}")

    if unstaged > 0:
        for i in range(unstaged):
            (repo / f"m{i}").write_text("dirty")
    for i in range(staged):
        (repo / f"s{i}").write_text(str(i))
        _git(repo, "add", f"s{i}")
    for i in range(untracked):
        (repo / f"u{i}").write_text(str(i))

    return repo


def setup_cockpit_config(tmp_path: Path, monkeypatch, cfg: dict):
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(cfg))

    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    return cockpit_config


# ── real-git helpers shared by test_git.py and test_git_spec.py ────────────


def _committer_env():
    import os

    return {
        **os.environ,
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
    }


def _run(repo, *args):
    """`git -C repo …` with a committer identity (CI runners have none)."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=_committer_env(),
    ).stdout.strip()


def _commit(repo, name, body="x\n"):
    (repo / name).write_text(body)
    _run(repo, "add", ".")
    _run(repo, "commit", "-qm", f"add {name}")


def _stack_repo(repo, base="khivi/fnox", top="khivi/stacked", base_n=3, top_n=2):
    """Build `base` (pushed, NOT merged to main) with `top` stacked on it.

    This is the shape that made every branch based on something other than the
    default branch unclosable: the base's commits are equally "not in main", so
    a `origin/<default>` baseline counted them as the top branch's own work.
    Leaves `top` checked out, fully pushed, with `origin/HEAD` → main.
    """
    _run(repo, "remote", "set-head", "origin", "main")
    for branch, n, start in ((base, base_n, "main"), (top, top_n, base)):
        _run(repo, "checkout", "-q", "-b", branch, start)
        for i in range(n):
            _commit(repo, f"{branch.replace('/', '-')}-{i}.txt", f"{i}\n")
        _run(repo, "push", "-q", "origin", branch)


def _behind_main(cockpit_repo):
    """Leave `cockpit_repo.repo` on `main`, one commit behind `origin/main`."""
    repo = cockpit_repo.repo
    _commit(repo, "ahead.txt")
    _run(repo, "push", "-q", "origin", "main")
    _run(repo, "reset", "-q", "--hard", "HEAD~1")
    return Worktree(path=repo, branch="main")


def _stop_mid_rebase(repo, tmp_path, *rebase_args):
    """Linked worktree on `feat` stopped on a conflicting `git rebase`."""
    wt = tmp_path / "wt-feat"
    _run(repo, "worktree", "add", "-b", "feat", str(wt))
    (wt / "README.md").write_text("feat side\n")
    _run(wt, "commit", "-qam", "feat change")
    (repo / "README.md").write_text("main side\n")
    _run(repo, "commit", "-qam", "main change")
    res = subprocess.run(
        ["git", "-C", str(wt), "rebase", *rebase_args, "main"],
        capture_output=True,
        text=True,
        env=_committer_env(),
    )
    assert res.returncode != 0, "precondition: the rebase must stop on a conflict"
    return wt
