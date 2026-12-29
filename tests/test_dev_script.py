"""Guard tests for dev.sh.

The happy path ends in `exec uv run cockpit watch`, a Textual TUI — deliberately
untested, same precedent as tests/test_cut_release.py. What is tested is the
isolation contract, because every one of these failing is silent: the sandbox
looks fine and the damage lands in your real state.

`--` + a non-`watch` subcommand is the seam these use: the script does all its
seeding before `exec`, so `-- --version` exercises the whole sandbox build and
then exits instead of opening a TUI. The assertions read the seeded files
rather than the exit status, since the `exec uv run` tail resolves an
environment the test does not control.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "dev.sh"

# pre-commit exports GIT_DIR / GIT_INDEX_FILE while running hooks, and a set
# GIT_DIR beats `git -C <tmp>` — so without scrubbing these, dev.sh's
# `git rev-parse --show-toplevel` retargets the developer's real checkout and
# `rm -rf .cockpit-dev` runs there. Same list tests/test_cut_release.py scrubs,
# and for the same reason: it happened.
_GIT_ENV_LEAKS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_COMMON_DIR",
    "GIT_CONFIG",
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def fake_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A git repo to run dev.sh in, plus a fake real COCKPIT_HOME to snapshot.

    The real home carries one repo entry with every write-enabling flag turned
    on, so the scrub assertions below have something to actually strip.
    """
    repo = tmp_path / "worktree"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "dev.sh").write_bytes(SCRIPT.read_bytes())
    (repo / "dev.sh").chmod(0o755)

    real_home = tmp_path / "real-cockpit-home"
    (real_home / "cache").mkdir(parents=True)
    (real_home / "config.json").write_text(
        json.dumps(
            {
                "tool": "cmux",
                "skills": {"plan": "/plan"},
                "repos": [
                    {
                        "name": "testrepo",
                        "path": str(repo),
                        "review_prs": True,
                        "dependabot": True,
                        "review_external": True,
                        "tickets": {
                            "provider": "linear",
                            "dev_done": "Dev Done",
                            "close_on_merge": True,
                            "start_label": "started",
                            "merge_done": "Done",
                        },
                    }
                ],
            }
        )
    )
    (real_home / "cache" / "testrepo__pr-7.json").write_text('{"number": 7}')
    (real_home / "cache" / "nudges").mkdir()
    (real_home / "cache" / "nudges" / "testrepo__7.json").write_text('{"muted": true}')
    return repo, real_home


def _run(repo: Path, real_home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_LEAKS}
    env["COCKPIT_HOME"] = str(real_home)
    return subprocess.run(
        ["./dev.sh", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        env=env,
    )


def _sandbox_config(repo: Path) -> dict:
    data: dict = json.loads((repo / ".cockpit-dev" / "config.json").read_text())
    return data


def test_refuses_setup(fake_repo):
    """`cockpit setup` bakes this worktree's .venv/bin/python into
    ~/.claude/settings.json — both OUTSIDE the
    sandbox, so COCKPIT_HOME does not contain the damage. It is the one
    irreversible mistake here (the "footer disappeared" bug), so it must be
    refused rather than merely not-suggested."""
    repo, real_home = fake_repo
    res = _run(repo, real_home, "--", "setup")
    assert res.returncode == 2
    assert "refusing to run" in res.stderr
    # Refused before seeding: nothing was written, so a refusal cannot be
    # mistaken for a sandbox that is ready to use.
    assert not (repo / ".cockpit-dev").exists()


@pytest.mark.parametrize("sub", ["new", "close"])
@pytest.mark.covers("dev-script.git-refusal~1")
def test_refuses_the_subcommands_that_mutate_through_git(fake_repo, sub):
    """`tool: none` and `--dry` are both backend-facing, and neither gates
    `git`. The sandbox config is a snapshot pointing at the REAL repos, so
    `cockpit new` runs `git worktree add` in one and `cockpit close` runs
    `git worktree remove` + `git branch -D` — damage the sandbox cannot
    contain, because it never went near the sandbox."""
    repo, real_home = fake_repo
    res = _run(repo, real_home, "--", sub, "khivi/whatever")
    assert res.returncode == 2
    assert "refusing to run" in res.stderr
    assert not (repo / ".cockpit-dev").exists()


def test_sandbox_forces_tool_none(fake_repo):
    """`tool: none` is what makes every cmux write a no-op — spawn, close,
    rename, set-color, workspace-group, and `send` into a live Claude session.
    The real config says cmux; the sandbox must override it, not inherit it."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    assert _sandbox_config(repo)["tool"] == "none"


def test_snapshot_scrubs_write_enabling_config(fake_repo):
    """--dry already gates these, but they are the irreversible class (a closed
    ticket, a labelled issue, a review agent spawned onto someone's PR) and the
    scrub also covers `./dev.sh -- <subcommand>` runs, which never go near the
    daemon's dry flag at all."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    cfg = _sandbox_config(repo)
    entry = cfg["repos"][0]

    assert entry["review_prs"] is False
    assert entry["dependabot"] is False
    assert entry["review_external"] is False
    assert "close_on_merge" not in entry["tickets"]
    assert "start_label" not in entry["tickets"]
    assert "merge_done" not in entry["tickets"]
    # Read-only values survive — the scrub targets writes, not fidelity. Strip
    # these and the sandbox stops rendering what it is supposed to show.
    assert entry["tickets"]["provider"] == "linear"
    assert entry["tickets"]["dev_done"] == "Dev Done"
    # `skills` is only slash-command *names* interpolated into seed prompts, so
    # it survives; the keys that actually start agents are covered by
    # test_scrub_drops_the_keys_that_actually_start_agents.
    assert cfg["skills"] == {"plan": "/plan"}
    # The repo itself still has to survive the scrub, or the table is empty and
    # snapshot mode is pointless.
    assert entry["name"] == "testrepo"


def test_snapshot_copies_pr_cache_but_not_nudge_prefs(fake_repo):
    """PR snapshots are what let the table render under --dry (which suppresses
    every cache write). Nudge prefs are excluded on purpose: a mute or snooze is
    a real decision about a real PR and a dev build has no business rewriting
    one."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    cache = repo / ".cockpit-dev" / "cache"

    assert (cache / "testrepo__pr-7.json").exists()
    assert not (cache / "nudges").exists()


def test_empty_mode_takes_no_repos_from_the_real_config(fake_repo):
    repo, real_home = fake_repo
    _run(repo, real_home, "--empty", "--", "--version")
    cfg = _sandbox_config(repo)

    assert cfg["repos"] == []
    assert cfg["tool"] == "none"
    assert not (repo / ".cockpit-dev" / "cache" / "testrepo__pr-7.json").exists()


def test_reseeds_from_scratch_each_run(fake_repo):
    """A snapshot drifts as soon as the real daemon ticks. Worse, a leftover
    file from a previous run is indistinguishable from live state, so stale
    rows read as a rendering bug in whatever you are working on."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    stale = repo / ".cockpit-dev" / "cache" / "testrepo__pr-999.json"
    stale.write_text('{"number": 999}')

    _run(repo, real_home, "--", "--version")
    assert not stale.exists()


def test_sandbox_isolates_the_runtime_dir_separately(fake_repo):
    """The pidfile and close-request queue do NOT follow COCKPIT_HOME — that is
    the point of the split, since COCKPIT_HOME is often synced and these are
    machine-local. So isolating COCKPIT_HOME alone would still leave the dev
    build claiming the installed daemon's pidfile and draining its real
    teardown queue."""
    repo, real_home = fake_repo
    res = _run(repo, real_home, "--", "--version")
    env_lines = dict(
        ln.removeprefix("dev.sh: ").split("=", 1)
        for ln in res.stdout.splitlines()
        if ln.startswith("dev.sh: COCKPIT_")
    )

    assert env_lines["COCKPIT_RUNTIME_DIR"] == str(repo / ".cockpit-dev" / "runtime")
    assert env_lines["COCKPIT_RUNTIME_DIR"] != env_lines["COCKPIT_HOME"]
    assert (repo / ".cockpit-dev" / "runtime").is_dir()


def test_sandbox_home_is_never_the_real_one(fake_repo):
    """The failure this whole script exists to prevent. A shared COCKPIT_HOME
    means the dev build fights the installed daemon for the pidfile and drains
    its close-request queue — tearing down real worktrees."""
    repo, real_home = fake_repo
    res = _run(repo, real_home, "--", "--version")
    reported = [
        ln.split("=", 1)[1]
        for ln in res.stdout.splitlines()
        if ln.startswith("dev.sh: COCKPIT_HOME=")
    ]

    assert reported == [str(repo / ".cockpit-dev")]
    assert not (real_home / "cockpit.pid").exists()


def test_watch_always_gets_dry_even_when_named_explicitly(fake_repo):
    """`./dev.sh -- watch` is a form the help advertises. Without --dry the
    daemon acts for real, and `tool: none` does not cover autoclose — which
    removes worktrees and deletes branches through git, not the backend."""
    repo, real_home = fake_repo
    res = _run(repo, real_home, "--", "watch", "--help")
    resolved = [
        ln for ln in res.stdout.splitlines() if ln.startswith("dev.sh: cockpit ")
    ]

    assert resolved == ["dev.sh: cockpit watch --help --dry"]


def test_scrub_drops_the_keys_that_actually_start_agents(fake_repo):
    """`fast_skills` shells out to `claude -p` and `slow_skills` spawns a
    workspace running `claude`. The `skills` block is only slash-command names
    interpolated into seed prompts, so it is kept — dropping it instead was the
    bug: it left both agent-starting keys intact."""
    repo, real_home = fake_repo
    cfg = json.loads((real_home / "config.json").read_text())
    cfg["repos"][0]["fast_skills"] = ["triage"]
    cfg["repos"][0]["slow_skills"] = ["deepdive"]
    (real_home / "config.json").write_text(json.dumps(cfg))

    _run(repo, real_home, "--", "--version")
    entry = _sandbox_config(repo)["repos"][0]

    assert "fast_skills" not in entry
    assert "slow_skills" not in entry


def _worktree_python(repo: Path) -> None:
    """--claude runs the snippet through this worktree's .venv python, which
    imports cockpit.lib.config from the worktree. Stand in for the venv with a
    wrapper around the test interpreter and copy the package in."""
    shutil.copytree(
        SCRIPT.parent / "cockpit",
        repo / "cockpit",
        ignore=shutil.ignore_patterns("__pycache__", "node_modules"),
    )
    venv_bin = repo / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    py = venv_bin / "python"
    py.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
    py.chmod(0o755)


def _fake_claude(tmp_path: Path) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "claude"
    stub.write_text(
        '#!/bin/sh\nfor a; do echo "ARG:$a"; done\n'
        'echo "HOME_ENV:$COCKPIT_HOME"\n'
        'echo "TMPDIR_ENV:$TMPDIR"\n'
        'echo "RUNTIME_ENV:$COCKPIT_RUNTIME_DIR"\n'
    )
    stub.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}"}


@pytest.mark.covers("dev-script.claude-sandbox~1")
def test_claude_mode_refuses_without_a_seeded_sandbox(fake_repo, tmp_path, monkeypatch):
    """--claude reuses the sandbox a running dev daemon owns; with none, the
    mod would read state nothing writes."""
    repo, real_home = fake_repo
    monkeypatch.setenv("PATH", _fake_claude(tmp_path)["PATH"])
    res = _run(repo, real_home, "--claude")
    assert res.returncode == 2
    assert "ARG:" not in res.stdout


@pytest.mark.covers("dev-script.claude-sandbox~1")
def test_claude_mode_refuses_without_the_worktree_venv(
    fake_repo, tmp_path, monkeypatch
):
    """The mod-entry rules are read from this worktree's cockpit.lib.config
    through its .venv, so a missing venv must refuse, not fall back to python3."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    monkeypatch.setenv("PATH", _fake_claude(tmp_path)["PATH"])

    res = _run(repo, real_home, "--claude")

    assert res.returncode == 2
    assert ".venv/bin/python" in res.stderr
    assert "ARG:" not in res.stdout


@pytest.mark.covers("dev-script.claude-sandbox~1")
def test_claude_mode_loads_this_worktrees_mod_against_the_sandbox(
    fake_repo, tmp_path, monkeypatch
):
    """The session-only --settings must point the mod and COCKPIT_ARGV at this
    worktree, and the env at the sandbox, without re-seeding it."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    _worktree_python(repo)
    marker = repo / ".cockpit-dev" / "cache" / "keep.json"
    marker.write_text("{}")
    monkeypatch.setenv("PATH", _fake_claude(tmp_path)["PATH"])

    res = _run(repo, real_home, "--claude", "-c")

    args = [
        ln.removeprefix("ARG:")
        for ln in res.stdout.splitlines()
        if ln.startswith("ARG:")
    ]
    assert args[0] == "--settings" and args[2:] == ["-c"]
    env = json.loads(args[1])["env"]
    assert env["CLAUDE_CODE_PLUGIN_DIRS"] == f"{repo}/cockpit/mod"
    assert json.loads(env["COCKPIT_ARGV"])[0] == f"{repo}/.venv/bin/python"
    sandbox = f"{repo}/.cockpit-dev"
    assert f"HOME_ENV:{sandbox}" in res.stdout
    assert f"TMPDIR_ENV:{sandbox}/tmp" in res.stdout
    assert f"RUNTIME_ENV:{sandbox}/runtime" in res.stdout
    assert marker.exists()


@pytest.mark.covers("dev-script.claude-sandbox~1")
def test_claude_mode_keeps_other_mods_and_drops_stale_cockpit_mod(
    fake_repo, tmp_path, monkeypatch
):
    """The session-only plugin dirs keep the user's other mods from
    ~/.claude/settings.json and replace any stale cockpit/mod with this one."""
    repo, real_home = fake_repo
    _run(repo, real_home, "--", "--version")
    _worktree_python(repo)
    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / "settings.json").write_text(
        json.dumps(
            {"env": {"CLAUDE_CODE_PLUGIN_DIRS": "/x/other-mod:/old/cockpit/mod"}}
        )
    )
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("CLAUDE_CODE_PLUGIN_DIRS", raising=False)
    monkeypatch.setenv("PATH", _fake_claude(tmp_path)["PATH"])

    res = _run(repo, real_home, "--claude")

    args = [
        ln.removeprefix("ARG:")
        for ln in res.stdout.splitlines()
        if ln.startswith("ARG:")
    ]
    env = json.loads(args[1])["env"]
    assert env["CLAUDE_CODE_PLUGIN_DIRS"] == f"/x/other-mod:{repo}/cockpit/mod"
