"""Tests for cockpit/spawn.py.

Three layers:
  - detect_source: pure-function classification of positional input.
  - resolve_worktree: branch/worktree resolution against a real tmp repo.
  - main: argument-validation + dispatch end-to-end (cmux stubbed).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from cockpit.lib.tickets import detect_source
from tests.asserts import read_actions


def _set_config_key(cockpit_repo, key: str, value) -> None:
    """Mutate the on-disk config.json the `cockpit_repo` fixture wrote.

    `load_config()` re-reads the file on every call, so an in-place edit is
    enough — no module reload required. Used by ticket-flow tests that need
    `tickets: linear` / `tickets: github` (the fixture defaults `tickets` to
    absent → "none").
    """
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data[key] = value
    cfg_path.write_text(json.dumps(data))


# ────────────────────────────────────────────────────────────────────────────
# detect_source (pure)
# ────────────────────────────────────────────────────────────────────────────


def test_pr_url_returns_pr_mode_and_nwo():
    mode, value, nwo = detect_source("https://github.com/owner/repo/pull/42")
    assert mode == "pr"
    assert value == "42"
    assert nwo == "owner/repo"


def test_pr_url_http_also_matches():
    mode, value, nwo = detect_source("http://github.com/owner/repo/pull/7")
    assert mode == "pr"
    assert value == "7"
    assert nwo == "owner/repo"


def test_hash_prefix_returns_pr_mode_no_nwo():
    mode, value, nwo = detect_source("#123")
    assert mode == "pr"
    assert value == "123"
    assert nwo is None


def test_bare_integer_is_branch_not_pr():
    mode, value, nwo = detect_source("123")
    assert mode == "branch"
    assert value == "123"
    assert nwo is None


def test_branch_name_returns_branch_mode():
    mode, value, nwo = detect_source("khivi/my-feature")
    assert mode == "branch"
    assert value == "khivi/my-feature"
    assert nwo is None


def test_linear_id_uppercase_returns_linear_mode():
    mode, value, nwo = detect_source("PE-1234")
    assert mode == "linear"
    assert value == "PE-1234"
    assert nwo is None


def test_linear_id_lowercase_normalised_to_upper():
    mode, value, nwo = detect_source("pe-1234")
    assert mode == "linear"
    assert value == "PE-1234"


@pytest.mark.covers("tickets.url~1")
def test_linear_issue_url_returns_linear_mode_with_bare_id():
    """The clipboard shape. Without this it fell through to `branch` and git
    rejected the whole URL as a branch name.
    """
    mode, value, nwo = detect_source(
        "https://linear.app/acme/issue/TOOLS-1300/add-widget-support"
    )
    assert mode == "linear"
    assert value == "TOOLS-1300"  # the id, not the URL — the branch derives from it
    assert nwo is None


def test_linear_issue_url_without_slug_or_with_query_still_linear():
    for url in (
        "https://linear.app/acme/issue/PE-1234",
        "https://linear.app/acme/issue/pe-1234/foo?tab=activity",
    ):
        mode, value, _nwo = detect_source(url)
        assert mode == "linear"
        assert value == "PE-1234"


def test_linear_non_issue_url_is_branch():
    # A team/project URL carries no issue id — must not classify as linear.
    mode, _value, _nwo = detect_source("https://linear.app/acme/team/PE/all")
    assert mode == "branch"


@pytest.mark.covers("tickets.url~1")
def test_jira_browse_url_returns_linear_mode_with_key():
    """Jira shares `linear` mode — same key shape, provider picks the prompt."""
    mode, value, nwo = detect_source("https://acme.atlassian.net/browse/PROJ-123")
    assert mode == "linear"
    assert value == "PROJ-123"
    assert nwo is None


def test_jira_board_deep_link_returns_linear_mode():
    mode, value, _nwo = detect_source(
        "https://acme.atlassian.net/jira/software/c/projects/PROJ/issues/PROJ-123"
    )
    assert mode == "linear"
    assert value == "PROJ-123"


@pytest.mark.covers("tickets.shape-gate~1")
def test_jira_url_key_beyond_bare_id_shape_still_classifies():
    """A key the bare-id guard rejects (digits in the prefix) is unambiguous in a
    URL, so the URL route classifies it where a bare `R2D2-7` would not.
    """
    assert detect_source("R2D2-7")[0] == "branch"
    mode, value, _nwo = detect_source("https://acme.atlassian.net/browse/R2D2-7")
    assert mode == "linear"
    assert value == "R2D2-7"


def test_linear_id_inside_path_stays_branch():
    """`khivi/PE-1234-foo` is a branch name, not a Linear id (no fullmatch)."""
    mode, value, _ = detect_source("khivi/PE-1234-foo")
    assert mode == "branch"
    assert value == "khivi/PE-1234-foo"


# ── gh-issue detection ──────────────────────────────────────────────────────


def test_issue_url_returns_gh_issue_mode_with_nwo():
    mode, value, nwo = detect_source("https://github.com/o/r/issues/42")
    assert mode == "gh-issue"
    assert value == "42"
    assert nwo == "o/r"


def test_pr_url_still_pr_not_gh_issue():
    mode, value, nwo = detect_source("https://github.com/o/r/pull/42")
    assert mode == "pr"
    assert value == "42" and nwo == "o/r"


@pytest.mark.parametrize("token", ["i#42", "gh#42", "I#42"])
def test_issue_shorthand_returns_gh_issue_mode(token):
    mode, value, nwo = detect_source(token)
    assert mode == "gh-issue"
    assert value == "42"
    assert nwo is None


def test_bare_hash_number_stays_pr_not_issue():
    """`#42` is ambiguous (PR/issue share a number space) → stays PR mode."""
    mode, value, _ = detect_source("#42")
    assert mode == "pr"
    assert value == "42"


def test_actions_run_url_returns_actions_mode_and_nwo():
    mode, value, nwo = detect_source("https://github.com/owner/repo/actions/runs/12345")
    assert mode == "actions"
    assert value == "12345"
    assert nwo == "owner/repo"


def test_actions_job_url_packs_run_and_job():
    mode, value, nwo = detect_source(
        "https://github.com/owner/repo/actions/runs/12345/job/67890"
    )
    assert mode == "actions"
    assert value == "12345:67890"
    assert nwo == "owner/repo"


def test_actions_attempts_url_still_parses():
    mode, value, nwo = detect_source(
        "https://github.com/owner/repo/actions/runs/12345/attempts/2"
    )
    assert mode == "actions"
    assert value == "12345"
    assert nwo == "owner/repo"


def test_actions_attempts_with_job_url_parses():
    mode, value, nwo = detect_source(
        "https://github.com/owner/repo/actions/runs/12345/attempts/2/job/67890"
    )
    assert mode == "actions"
    assert value == "12345:67890"
    assert nwo == "owner/repo"


def test_slack_archives_url_returns_slack_mode_verbatim():
    url = "https://acme.slack.com/archives/C0123ABC/p1700000000123456"
    mode, value, nwo = detect_source(url)
    assert mode == "slack"
    assert value == url  # passed through untouched — Claude reads it via the MCP
    assert nwo is None  # no GitHub owner/repo to route to


def test_slack_archives_url_with_query_still_slack():
    url = (
        "https://acme.slack.com/archives/C0123ABC/p1700000000123456"
        "?thread_ts=1700000000.123456&cid=C0123ABC"
    )
    mode, value, _nwo = detect_source(url)
    assert mode == "slack"
    assert value == url


def test_slack_client_deep_link_returns_slack_mode():
    url = "https://app.slack.com/client/T01234567/C0123ABC"
    mode, value, _nwo = detect_source(url)
    assert mode == "slack"
    assert value == url


def test_non_slack_url_is_branch():
    # A bare branch name that merely contains the word slack is NOT a URL.
    mode, _value, _nwo = detect_source("khivi/slack-feature")
    assert mode == "branch"


def test_trello_card_url_returns_trello_mode_verbatim():
    url = "https://trello.com/c/aB3dZ9"
    mode, value, nwo = detect_source(url)
    assert mode == "trello"
    assert value == url  # passed through untouched — Claude reads it via the MCP
    assert nwo is None  # no GitHub owner/repo to route to


def test_trello_card_url_with_tail_and_query_still_trello():
    url = "https://trello.com/c/aB3dZ9/42-fix-oauth?filter=x"
    mode, value, _nwo = detect_source(url)
    assert mode == "trello"
    assert value == url


def test_trello_board_url_is_branch_not_trello():
    # A board URL (`/b/`) is not a card (`/c/`) — must not classify as trello.
    mode, _value, _nwo = detect_source("https://trello.com/b/aB3dZ9/my-board")
    assert mode == "branch"


# ────────────────────────────────────────────────────────────────────────────
# resolve_worktree (real tmp repo via cockpit_repo)
# ────────────────────────────────────────────────────────────────────────────


def test_from_name_creates_prefixed_branch_when_free(cockpit_repo):
    from cockpit.spawn import resolve_worktree

    wt, branch, attached = resolve_worktree("cship", None, "testrepo", from_name=True)
    assert branch == "khivi/cship"
    assert attached is False
    assert wt.exists()
    assert wt == cockpit_repo.repo.parent / "cship"


def test_from_name_bumps_branch_when_remote_collides(cockpit_repo, push_branch):
    from cockpit.spawn import resolve_worktree

    push_branch("khivi/cship")

    wt, branch, attached = resolve_worktree("cship", None, "testrepo", from_name=True)
    assert branch == "khivi/cship-2"
    assert attached is False
    assert wt.exists()


def test_from_name_bumps_branch_when_local_collides(cockpit_repo):
    from cockpit.spawn import resolve_worktree

    subprocess.run(
        ["git", "-C", str(cockpit_repo.repo), "branch", "khivi/cship", "main"],
        check=True,
    )

    wt, branch, attached = resolve_worktree("cship", None, "testrepo", from_name=True)
    assert branch == "khivi/cship-2"


def test_from_name_does_not_match_suffix_ref(cockpit_repo, push_branch):
    """Regression: with OLD code, ls-remote --heads origin cship would
    suffix-match a remote like `khivi/foo/cship` and trigger a failing
    `fetch origin cship:cship`. The from_name path must skip the fetch
    dance entirely and create khivi/cship fresh."""
    from cockpit.spawn import resolve_worktree

    push_branch("khivi/foo/cship")

    wt, branch, attached = resolve_worktree("cship", None, "testrepo", from_name=True)
    assert branch == "khivi/cship"
    assert attached is False


def test_from_name_creates_branch_from_origin_main(cockpit_repo):
    """New branch's tip must be origin/main, not some stale local ref."""
    from cockpit.spawn import resolve_worktree

    wt, _branch, _ = resolve_worktree("cship", None, "testrepo", from_name=True)

    head = subprocess.run(
        ["git", "-C", str(wt), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    main_tip = subprocess.run(
        ["git", "-C", str(cockpit_repo.repo), "rev-parse", "origin/main"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert head == main_tip


def test_unknown_repo_name_raises(cockpit_repo):
    from cockpit.spawn import resolve_worktree

    with pytest.raises(ValueError, match="no configured repo"):
        resolve_worktree("cship", None, "nonexistent", from_name=True)


def test_non_from_name_attaches_to_existing_remote_branch(cockpit_repo, push_branch):
    """Regression on the original code path: passing an existing branch
    explicitly (no from_name) should still attach to it, not bump."""
    from cockpit.spawn import resolve_worktree

    push_branch("khivi/existing")

    wt, branch, attached = resolve_worktree(
        "khivi/existing", None, "testrepo", from_name=False
    )
    assert branch == "khivi/existing"
    assert wt.exists()


# ────────────────────────────────────────────────────────────────────────────
# main() argument validation + dispatch
# ────────────────────────────────────────────────────────────────────────────
#
# Contract enforced:
#   - Exactly one of {positional, --branch, --pr, --name, --skill} may be
#     given (strict mutex). --cwd alone is a valid 6th mode.
#   - --name and --skill require --repo <n> or --cwd <path>.
#   - --cwd cannot combine with positional/--branch/--pr.
#   - --cwd path must exist.
#   - --repo <name> must reference a configured repo.
#
# Cmux + daemon hooks are stubbed so main() runs end-to-end against the
# tmp git repo from cockpit_repo without spawning anything.


@pytest.fixture
def spawn_main(cockpit_repo, monkeypatch, capsys):
    """Returns `run(argv) -> (exit_code, stdout, stderr)`.

    Captures call args on `spawn_main.cmux_calls`: `spawn_workspace(...)` and
    `deliver_followup(...)`, both synthesized into cmux-style tuples so
    `_cmux_kwarg` works unchanged. `spawn` itself no longer calls `cmux`
    directly — the attach path goes through `deliver_followup`, which is the
    one funnel for a send that skips the idle gate.
    """
    import cockpit.lib.registry as registry
    import cockpit.spawn as spawn

    cmux_calls: list[tuple] = []
    followup_calls: list[tuple[str, str]] = []

    def fake_spawn_workspace(name, cwd, command):
        cmux_calls.append(
            ("new-workspace", "--name", name, "--cwd", str(cwd), "--command", command)
        )
        return "ws:test"

    def fake_deliver_followup(ref, text, *, tag="", deliver_id=None):
        followup_calls.append((ref, text))
        # Also synthesized into cmux-style tuples, like `spawn_workspace` above:
        # `deliver_followup` IS the send pair (plus a readiness wait and the
        # one-line collapse), so an assertion about "the prompt was delivered
        # and submitted" must not care which primitive carried it.
        cmux_calls.append(("send", "--workspace", ref, text))
        cmux_calls.append(("send-key", "--workspace", ref, "enter"))
        return True

    monkeypatch.setattr(spawn, "spawn_workspace", fake_spawn_workspace)
    monkeypatch.setattr(spawn, "deliver_followup", fake_deliver_followup)
    color_calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        spawn,
        "set_session_color",
        lambda ref, c, *, deliver_id=None: color_calls.append((ref, c)),
    )
    monkeypatch.setattr(spawn, "workspace_names", lambda: {})
    monkeypatch.setattr(spawn, "workspace_cwds", lambda *, include_self=False: {})
    monkeypatch.setattr(spawn, "kick_running", lambda *a, **kw: None)
    monkeypatch.setattr(spawn, "require_workspace_binary", lambda: None)
    # Each of these runs a real `gh` against the developer's own GitHub login.
    # The suite guard lets `gh` through, so stub them here: the fixture repo's
    # origin is a local path, and these answers match what CI's tokenless `gh`
    # returns for it.
    monkeypatch.setattr(spawn, "pr_for_branch", lambda *_a, **_kw: None)
    monkeypatch.setattr(spawn, "head_is_foreign", lambda *_a: False)
    monkeypatch.setattr(registry, "gh_self_user", lambda: "")
    monkeypatch.setattr(registry, "default_branch", lambda _r: "main")
    monkeypatch.setattr(spawn, "self_user_for_host", lambda _h: "me")

    def _run(argv: list[str]) -> tuple[int, str, str]:
        monkeypatch.setattr(sys, "argv", ["spawn", *argv])
        try:
            code = spawn.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    _run.cmux_calls = cmux_calls  # type: ignore[attr-defined]
    _run.followup_calls = followup_calls  # type: ignore[attr-defined]
    _run.color_calls = color_calls  # type: ignore[attr-defined]
    return _run


def _cmux_kwarg(call_args: tuple, key: str) -> str:
    flag = f"--{key}"
    for i, a in enumerate(call_args):
        if a == flag and i + 1 < len(call_args):
            return str(call_args[i + 1])
    raise AssertionError(f"flag {flag} not in {call_args}")


# ── source mutex (strict: pick at most one) ────────────────────────────────

_SOURCE_PAIRS = [
    (["pos-branch", "--branch", "khivi/b"], "positional"),
    (["pos-branch", "--pr", "1"], "positional"),
    (["pos-branch", "--name", "x"], "positional"),
    (["pos-branch", "--skill", "x"], "positional"),
    (["--branch", "khivi/b", "--pr", "1"], "--branch"),
    (["--branch", "khivi/b", "--name", "x"], "--branch"),
    (["--branch", "khivi/b", "--skill", "x"], "--branch"),
    (["--pr", "1", "--name", "x"], "--pr"),
    (["--pr", "1", "--skill", "x"], "--pr"),
    (["--name", "x", "--skill", "y"], "--name"),
]


@pytest.mark.parametrize("argv,present", _SOURCE_PAIRS)
def test_source_flags_are_strictly_mutex(spawn_main, argv, present):
    code, _out, err = spawn_main(argv)
    assert code == 1
    assert "at most one" in err
    assert present in err


@pytest.mark.covers("spawn.requires-mod~2")
def test_new_without_the_mod_exits_2_and_creates_nothing(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "mod_missing_for_spawn", lambda: True)
    code, _out, err = spawn_main(["--branch", "khivi/b", "--repo", "testrepo"])
    assert code == 2
    assert "cockpit setup" in err
    assert spawn_main.cmux_calls == []


def test_no_source_and_no_cwd_is_error(spawn_main):
    code, _out, err = spawn_main(["--repo", "testrepo"])
    assert code == 1
    assert "required" in err


# ── --cwd combinations ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "argv",
    [
        ["pos", "--cwd", "/tmp"],
        ["--branch", "khivi/x", "--cwd", "/tmp"],
        ["--pr", "1", "--cwd", "/tmp"],
    ],
)
def test_cwd_cannot_combine_with_positional_branch_or_pr(spawn_main, argv, tmp_path):
    # Use a real existing dir so it's the mutex (not the existence check) that fires.
    argv = [str(tmp_path) if a == "/tmp" else a for a in argv]
    code, _out, err = spawn_main(argv)
    assert code == 1
    assert "--cwd" in err


def test_cwd_path_must_exist(spawn_main, tmp_path):
    missing = tmp_path / "does-not-exist"
    code, _out, err = spawn_main(["--cwd", str(missing)])
    assert code == 1
    assert "does not exist" in err


def test_cwd_alone_with_existing_dir(spawn_main, tmp_path):
    target = tmp_path / "freestanding"
    target.mkdir()
    code, out, _err = spawn_main(["--cwd", str(target)])
    assert code == 0
    assert "(no worktree)" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "cwd") == str(target)
    assert _cmux_kwarg(call, "name") == "freestanding"
    [row] = read_actions()
    assert (row["action"], row["actor"], row["ref"]) == ("spawn", "cli", "ws:test")


# ── bare `cockpit new` (no args): register cwd repo + in-place workspace ─────


def _init_git_repo(path) -> None:
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True)
    (path / "README.md").write_text("seed\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.email=t@t",
            "-c",
            "user.name=t",
            "commit",
            "-m",
            "seed",
        ],
        check=True,
    )


def test_bare_registers_no_worktree_repo_and_spawns_no_worktree(
    spawn_main, cockpit_repo, tmp_path, monkeypatch
):
    import cockpit.lib.registry as registry

    monkeypatch.setattr(registry, "gh_self_user", lambda: "khivi")
    monkeypatch.setattr(registry, "default_branch", lambda _r: "main")
    proj = tmp_path / "proj"
    _init_git_repo(proj)
    monkeypatch.chdir(proj)

    code, out, _err = spawn_main([])
    assert code == 0
    assert "(no worktree)" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "cwd") == str(proj.resolve())
    assert _cmux_kwarg(call, "name") == "proj"

    cfg = json.loads((cockpit_repo.cockpit_home / "config.json").read_text())
    entry = next(r for r in cfg["repos"] if r["path"] == str(proj.resolve()))
    assert entry["use_worktree"] is False


# ── spawning into a parked repo un-parks it ─────────────────────────────────


def test_spawn_into_parked_repo_unhides_it(spawn_main, tmp_path):
    # `cycle_all` skips a parked repo, so a worktree spawned into one would never
    # be reconciled. Asking for a workspace there ends the park.
    from cockpit.lib.hidden import is_hidden, toggle_hidden

    proj = tmp_path / "proj"
    _init_git_repo(proj)
    toggle_hidden(proj)
    assert is_hidden(proj)

    code, out, _err = spawn_main(["--cwd", str(proj)])
    assert code == 0
    assert not is_hidden(proj)
    assert "un-hid parked repo" in out


def test_spawn_leaves_other_repos_parked(spawn_main, tmp_path):
    # Only the spawn target is un-parked — an unrelated parked repo stays dormant,
    # and a target that was never parked writes nothing at all.
    from cockpit.lib.hidden import load_hidden, toggle_hidden

    parked, other = tmp_path / "parked", tmp_path / "other"
    _init_git_repo(parked)
    _init_git_repo(other)
    toggle_hidden(parked)

    code, out, _err = spawn_main(["--cwd", str(other)])
    assert code == 0
    assert load_hidden() == {str(parked.resolve())}
    assert "un-hid" not in out


# The bare `--cwd` test above is the one mode where the spawned target IS the
# main worktree itself. Every mode below lands in a SIBLING directory of
# `cockpit_repo.repo` (a fresh branch's own worktree), so together they pin
# the other half of the rule: `_unhide_spawn_target` keys off
# `main_worktree_path(wt)` — the repo's resolved root, the same path
# `hidden.py` stores — never the freshly created worktree's own path.


def _spawn_named_branch(spawn_main, cockpit_repo, monkeypatch, push_branch):
    return spawn_main(["--name", "foo", "--repo", "testrepo"])


def _spawn_existing_branch(spawn_main, cockpit_repo, monkeypatch, push_branch):
    push_branch("khivi/parked-target")
    return spawn_main(["--branch", "khivi/parked-target", "--repo", "testrepo"])


def _spawn_pr(spawn_main, cockpit_repo, monkeypatch, push_branch):
    import cockpit.spawn as spawn
    from cockpit.lib.git import create_new_branch_worktree

    # `resolve_pr_branch` and the PR-fetch half of `create_worktree` both talk
    # to a real GitHub remote, which the tmp `origin.git` bare repo isn't —
    # stub both so `--pr` reaches the worktree-creation + unhide tail without
    # a live `gh`/`git fetch refs/pull/...` round-trip.
    monkeypatch.setattr(spawn, "resolve_pr_branch", lambda *_a, **_kw: "pr-99-branch")
    monkeypatch.setattr(
        spawn,
        "create_worktree",
        lambda repo, branch, wt_path, *, base, pr_num=None, branch_prefix="": (
            create_new_branch_worktree(repo, branch, wt_path, base=base)
        ),
    )
    monkeypatch.setattr(
        spawn,
        "fetch_pr_info",
        lambda *_a, **_kw: {
            "number": 99,
            "title": "t",
            "author": {"login": "x"},
            "url": "https://example.invalid/pull/99",
        },
    )
    return spawn_main(["--pr", "99", "--repo", "testrepo"])


def _spawn_ticket_ref(spawn_main, cockpit_repo, monkeypatch, push_branch):
    return spawn_main(["PE-1234", "--repo", "testrepo"])


_PARKED_SPAWN_MODES = [
    pytest.param(_spawn_named_branch, id="name"),
    pytest.param(_spawn_existing_branch, id="branch"),
    pytest.param(_spawn_pr, id="pr"),
    pytest.param(_spawn_ticket_ref, id="ticket"),
]


@pytest.mark.covers("spawn.unhide~1")
@pytest.mark.parametrize("spawn_fn", _PARKED_SPAWN_MODES)
def test_spawn_modes_into_parked_repo_all_unhide(
    spawn_fn, spawn_main, cockpit_repo, monkeypatch, push_branch
):
    """`--pr`, an existing `--branch`, a `--name`d branch, and a ticket ref
    (`PE-1234`, Linear/Jira-shaped) all reach the SAME `_unhide_spawn_target`
    gate rather than a per-mode branch. A per-mode regression (the gate
    wired into only one dispatch arm) fails exactly the parametrizations it
    doesn't cover; a keying regression (matching on the spawned worktree's
    own path instead of the resolved repo root) fails every one of them,
    since each mode here creates its worktree in a sibling directory of
    `cockpit_repo.repo`.
    """
    from cockpit.lib.hidden import is_hidden, toggle_hidden

    toggle_hidden(cockpit_repo.repo)
    assert is_hidden(cockpit_repo.repo)

    code, out, _err = spawn_fn(spawn_main, cockpit_repo, monkeypatch, push_branch)
    assert code == 0
    assert not is_hidden(cockpit_repo.repo)
    assert "un-hid parked repo" in out


def test_bare_outside_git_repo_errors(spawn_main, tmp_path, monkeypatch):
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    monkeypatch.chdir(plain)
    code, _out, err = spawn_main([])
    assert code == 1
    assert "not in a git repo" in err
    assert "--cwd" in err  # points at the arbitrary-dir escape hatch


def test_bare_in_managed_repo_does_not_reflag_use_worktree(
    spawn_main, cockpit_repo, monkeypatch
):
    # cwd is the already-configured `testrepo` (worktree-managed). Bare spawn
    # opens an in-place workspace but must NOT mutate the existing entry.
    monkeypatch.chdir(cockpit_repo.repo)
    code, out, _err = spawn_main([])
    assert code == 0
    assert "(no worktree)" in out
    cfg = json.loads((cockpit_repo.cockpit_home / "config.json").read_text())
    entry = next(r for r in cfg["repos"] if r["name"] == "testrepo")
    assert "use_worktree" not in entry


# ── --name semantics ───────────────────────────────────────────────────────


def test_name_requires_repo_or_cwd(spawn_main):
    code, _out, err = spawn_main(["--name", "foo"])
    assert code == 1
    assert "--repo" in err and "--cwd" in err


def test_name_with_repo_creates_new_prefixed_branch(spawn_main):
    code, out, _err = spawn_main(["--name", "foo", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/foo" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == "foo"


def _set_repo_key(cockpit_repo, key: str, value) -> None:
    """Mutate the FIRST repo entry of the on-disk config.json.

    `_set_config_key`'s per-repo sibling — `sidebar_tag` is a repo field, and
    setting it at the top level would silently be read as unset."""
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"][0][key] = value
    cfg_path.write_text(json.dumps(data))


def test_sidebar_tag_prefixes_the_spawned_workspace_name(spawn_main, cockpit_repo):
    """`cockpit new` must apply the same tag `Worktree.workspace_name` does, or
    the daemon's next reconcile renames the workspace one tick after creation."""
    from cockpit.lib.git import SIDEBAR_TAG_SEP

    _set_repo_key(cockpit_repo, "sidebar_tag", "trp")
    code, _out, _err = spawn_main(["--name", "foo", "--repo", "testrepo"])
    assert code == 0
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == f"trp{SIDEBAR_TAG_SEP}foo"


def test_no_sidebar_tag_leaves_the_spawned_name_alone(spawn_main):
    """The unset default must be byte-identical to the pre-tag behaviour."""
    code, _out, _err = spawn_main(["--name", "foo", "--repo", "testrepo"])
    assert code == 0
    assert _cmux_kwarg(spawn_main.cmux_calls[0], "name") == "foo"


@pytest.mark.covers("sidebar-tag.cwd~1")
def test_cwd_alone_takes_no_sidebar_tag(spawn_main, cockpit_repo, tmp_path):
    """A `--cwd` with no `--repo` has no repo determined, so it gets no tag —
    guessing one from the spawn process's cwd would stamp the workspace with
    whichever repo the user happened to be standing in."""
    _set_repo_key(cockpit_repo, "sidebar_tag", "trp")
    target = tmp_path / "freestanding"
    target.mkdir()
    code, _out, _err = spawn_main(["--cwd", str(target)])
    assert code == 0
    assert _cmux_kwarg(spawn_main.cmux_calls[0], "name") == "freestanding"


def test_name_with_cwd_spawns_at_path_without_branch(spawn_main, tmp_path):
    target = tmp_path
    code, out, _err = spawn_main(["--name", "myshort", "--cwd", str(target)])
    assert code == 0
    assert "(no worktree)" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "cwd") == str(target)
    assert _cmux_kwarg(call, "name") == "myshort"


def test_name_with_repo_ignores_unrelated_suffix_remote(spawn_main, push_branch):
    """Regression: --name cship with khivi/foo/cship on remote still creates
    khivi/cship cleanly (no suffix-match fetch)."""
    push_branch("khivi/foo/cship")
    code, out, _err = spawn_main(["--name", "cship", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/cship" in out


# ── --branch / positional ──────────────────────────────────────────────────


def test_branch_alone_uses_branch_short_as_workspace_name(spawn_main, push_branch):
    push_branch("khivi/feature")
    code, out, _err = spawn_main(["--branch", "khivi/feature", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/feature" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == "feature"


def test_branch_with_no_slug_chars_names_the_workspace_by_its_dir(
    spawn_main, push_branch
):
    from cockpit.lib.git import slugify

    push_branch("khivi/日本")
    code, _out, _err = spawn_main(["--branch", "khivi/日本", "--repo", "testrepo"])
    assert code == 0
    call = spawn_main.cmux_calls[0]
    wt_dir = Path(_cmux_kwarg(call, "cwd")).name
    assert _cmux_kwarg(call, "name") == slugify(wt_dir) != ""


def test_positional_branch_dispatches_to_branch_mode(spawn_main, push_branch):
    push_branch("khivi/positional-branch")
    code, out, _err = spawn_main(["khivi/positional-branch", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/positional-branch" in out


# ── _pr_author ─────────────────────────────────────────────────────────────


def test_pr_author_extracts_login():
    import cockpit.spawn as spawn

    assert spawn._pr_author({"author": {"login": "coworker"}}) == "coworker"


def test_pr_author_falls_back_when_author_null_or_absent():
    """`gh` can emit `author: null` (deleted account) or omit it entirely."""
    import cockpit.spawn as spawn

    assert spawn._pr_author({"author": None}) == "unknown"
    assert spawn._pr_author({}) == "unknown"


# ── --review (per-repo review_prs) ─────────────────────────────────────────


@pytest.mark.covers("spawn.review-default~1")
def test_review_prompt_leads_with_bundled_prose_by_default():
    """No `--review-command`: the lead is cockpit's own `review_prose.txt`, never
    a command it doesn't ship."""
    import cockpit.spawn as spawn

    p = spawn._review_prompt(
        "coworker/x",
        {
            "number": 7,
            "title": "fix the thing",
            "author": {"login": "coworker"},
            "url": "https://github.com/o/n/pull/7",
        },
    )
    assert p.startswith("Review the pull request checked out in this worktree.")
    assert not p.startswith("/")
    assert "#7" in p and "coworker" in p and "fix the thing" in p
    assert "Ask before posting" in p


def test_review_prompt_leads_with_configured_command():
    import cockpit.spawn as spawn

    p = spawn._review_prompt("coworker/x", None, command="/pr-review")
    assert p.startswith("/pr-review")
    assert "Review the pull request checked out in this worktree." not in p
    assert "Ask before posting" in p


def test_review_prompt_without_pr_info_mentions_branch():
    import cockpit.spawn as spawn

    p = spawn._review_prompt("coworker/x", None)
    assert p.startswith("Review the pull request checked out in this worktree.")
    assert "coworker/x" in p


def test_review_prompt_uses_custom_command():
    import cockpit.spawn as spawn

    p = spawn._review_prompt("coworker/x", None, command="/pr-review")
    assert p.startswith("/pr-review")
    assert "/review\n" not in p  # the built-in default isn't seeded


# ── skills.plan (plan-only first-turn slash command) ────────────────────────


def test_plan_only_prompt_uses_builtin_prose_by_default():
    import cockpit.spawn as spawn

    p = spawn._plan_only_prompt("khivi/feature", None)
    assert p.startswith("You are starting a fresh task")
    assert "PLAN ONLY" in p


def test_plan_only_prompt_uses_custom_command():
    import cockpit.spawn as spawn

    p = spawn._plan_only_prompt(
        "khivi/feature",
        {
            "number": 7,
            "title": "fix the thing",
            "author": {"login": "coworker"},
            "url": "https://github.com/o/n/pull/7",
        },
        command="/plan-pr",
    )
    assert p.startswith("/plan-pr")
    assert "#7" in p and "fix the thing" in p
    assert "PLAN ONLY" in p  # the shared no-code gate always rides along


@pytest.mark.covers("spawn.plan-fallback~1")
def test_plan_only_prompt_forwards_source_into_source_block():
    """Every OTHER `_plan_only_prompt(...)` call in this file omits `source=`,
    so this is the one direct exercise of the slot: when no `(mode,
    provider)` pair matches, `main()` hands the fallback the ticket/thread
    ref via this argument rather than seeding a bare branch name — see
    `test_gh_issue_without_provider_seeds_ref_in_plan_only` below for the
    end-to-end version of the same rule."""
    import cockpit.spawn as spawn

    p = spawn._plan_only_prompt(
        "khivi/feature", None, source="https://trello.com/c/aB3dZ9"
    )
    assert "**Source**: https://trello.com/c/aB3dZ9" in p


@pytest.mark.covers("prompts.plan-untracked~1")
def test_both_plan_gates_persist_the_plan_and_forbid_committing_it():
    """The gate names its artifact and refuses to stage it.

    Both spellings must carry it — `plan_only.txt` is the fallback when no
    `(mode, provider)` pair matches, while `plan_tail.txt` rides every
    source-mode template — and cockpit's own `.gitignore` does not travel to the
    repos it spawns into, so the never-stage line is the only thing holding a
    tracked plan out of a squash merge there.
    """
    import cockpit.spawn as spawn

    for prompt in (
        spawn._plan_only_prompt("khivi/feature", None),
        spawn._linear_prompt("khivi/pe-1", "PE-1"),
    ):
        assert "plan.md" in prompt
        assert "never `git add` or commit it" in prompt


def test_plan_prompts_offer_a_split_without_creating_tickets():
    """Both plan gates ask for a per-PR split of oversized work and forbid the
    session from filing the pieces itself."""
    import cockpit.spawn as spawn

    for prompt in (
        spawn._plan_only_prompt("khivi/feature", None),
        spawn._linear_prompt("khivi/pe-1", "PE-1"),
    ):
        assert "too large for one reviewable PR, propose a split" in prompt
        assert "Do not\n  create tickets or branches for the pieces" in prompt


def test_plan_only_branch_mode_seeds_configured_skills_plan_command(
    spawn_main, cockpit_repo
):
    """`skills.plan` set (global or per-repo) → the plan-only spawn leads with
    the configured slash command; the safety gate is never externalized."""
    _set_config_key(cockpit_repo, "skills", {"plan": "/plan-pr"})
    code, _out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "/plan-pr" in cmd
    assert "PLAN ONLY" in cmd


def test_plan_only_branch_mode_falls_back_to_builtin_when_skills_plan_unset(
    spawn_main,
):
    code, _out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "You are starting a fresh task" in cmd
    assert "PLAN ONLY" in cmd


def test_review_branch_mode_seeds_custom_review_command(
    spawn_main, push_branch, monkeypatch
):
    push_branch("khivi/reviewme")
    code, _out, _err = spawn_main(
        [
            "--branch",
            "khivi/reviewme",
            "--repo",
            "testrepo",
            "--review",
            "--review-command",
            "/pr-review",
        ]
    )
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "/pr-review" in cmd


def test_review_branch_mode_seeds_bundled_prose_by_default(
    spawn_main, push_branch, monkeypatch
):
    push_branch("khivi/reviewme")
    code, _out, _err = spawn_main(
        ["--branch", "khivi/reviewme", "--repo", "testrepo", "--review"]
    )
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    # --review-command omitted → cockpit's own prose, no slash command seeded.
    assert "Review the pull request checked out in this worktree." in cmd
    assert "PLAN ONLY" not in cmd


@pytest.mark.covers("spawn.no-prompt-flag~1")
@pytest.mark.parametrize("addendum", [None, "check the logs"])
def test_no_prompt_drops_the_plan_prompt_but_keeps_caller_text(
    spawn_main, push_branch, monkeypatch, addendum
):
    push_branch("khivi/blank")
    _stub_pr(monkeypatch, "me")
    argv = ["--branch", "khivi/blank", "--repo", "testrepo", "--no-prompt"]
    code, _out, _err = spawn_main([*argv, *(["--", addendum] if addendum else [])])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PLAN ONLY" not in cmd
    assert ("check the logs" in cmd) is bool(addendum)


@pytest.mark.covers("spawn.no-prompt-flag~1")
@pytest.mark.parametrize(
    "argv", [["--pr", "7", "--review"], ["--skill", "x"]], ids=["review", "skill"]
)
def test_no_prompt_refuses_a_mode_that_is_its_prompt(spawn_main, argv):
    code, _out, err = spawn_main([*argv, "--repo", "testrepo", "--no-prompt"])
    assert code == 1
    assert "--no-prompt" in err
    assert spawn_main.cmux_calls == []


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--branch", "khivi/feat"], id="pr"),
        pytest.param(["--branch", "khivi/feat", "--review"], id="review"),
        pytest.param(["PE-1234"], id="ticket"),
        pytest.param(["https://github.com/o/r/actions/runs/12345"], id="actions"),
    ],
)
@pytest.mark.parametrize("on", [True, False])
def test_auto_prompt_off_blanks_every_source(
    spawn_main, cockpit_repo, push_branch, monkeypatch, argv, on
):
    import cockpit.spawn as spawn

    push_branch("khivi/feat")
    _stub_pr(monkeypatch, "coworker" if "--review" in argv else "me")
    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())
    _set_config_key(cockpit_repo, "tickets", "linear")
    _set_config_key(cockpit_repo, "auto_prompt", on)
    code, _out, _err = spawn_main([*argv, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    prompted = any(t in cmd for t in ("PLAN ONLY", "Review the pull request"))
    assert prompted is on
    if not on:
        assert "khivi/feat" not in cmd and "PE-1234" not in cmd
    # Blank or not, someone else's tree loads only the user's settings.
    assert ("--setting-sources user" in cmd) is ("--review" in argv)
    assert spawn_main.followup_calls == []


@pytest.mark.covers("spawn.auto-prompt-off~3")
@pytest.mark.parametrize(
    "extra", [["--context", "from the caller"], ["--", "from the caller"]]
)
def test_auto_prompt_off_keeps_text_the_caller_wrote(spawn_main, cockpit_repo, extra):
    _set_config_key(cockpit_repo, "auto_prompt", False)
    code, _out, _err = spawn_main(["PE-1234", "--repo", "testrepo", *extra])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "from the caller" in cmd
    assert "PLAN ONLY" not in cmd


@pytest.mark.covers("spawn.auto-prompt-off~3")
def test_auto_prompt_off_still_runs_a_named_skill(
    spawn_main, cockpit_repo, tmp_path, monkeypatch
):
    skill_dir = tmp_path / "home" / ".claude" / "skills" / "myskill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# myskill\n")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    _set_config_key(cockpit_repo, "auto_prompt", False)
    code, _out, _err = spawn_main(["--skill", "myskill", "--repo", "testrepo"])
    assert code == 0
    assert "/myskill" in _cmux_kwarg(spawn_main.cmux_calls[0], "command")


def _stub_pr(monkeypatch, author: str | None) -> None:
    import cockpit.spawn as spawn

    info = None
    if author is not None:
        info = {
            "number": 7,
            "title": "t",
            "author": {"login": author},
            "url": "https://github.com/o/r/pull/7",
        }
    monkeypatch.setattr(spawn, "pr_for_branch", lambda *_a, **_kw: info)


@pytest.mark.covers("spawn.foreign-head~2")
@pytest.mark.parametrize(
    ("author", "me", "hardened"),
    [
        pytest.param("coworker", "me", True, id="coworker"),
        pytest.param("ME", "me", False, id="mine-any-case"),
        pytest.param("me", "", True, id="login-unresolved"),
        pytest.param(None, "", False, id="no-pr"),
    ],
)
def test_someone_elses_pr_head_loads_only_user_settings(
    spawn_main, push_branch, monkeypatch, author, me, hardened
):
    """`cockpit new` on another author's PR head must not load that head's
    project `.claude/` settings, whose hooks would run with the user's
    credentials. It applies without `--review`."""
    import cockpit.spawn as spawn

    _stub_pr(monkeypatch, author)
    monkeypatch.setattr(spawn, "self_user_for_host", lambda _h: me)
    push_branch("khivi/theirs")
    code, _out, _err = spawn_main(["--branch", "khivi/theirs", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert ("--setting-sources user" in cmd) is hardened


@pytest.mark.covers("spawn.foreign-head~2")
def test_branch_with_no_open_pr_answer_asks_who_owns_the_head(
    spawn_main, push_branch, monkeypatch
):
    """`pr_for_branch` answers None for "gh failed" and "no open PR" alike, so
    branch mode must ask about every PR on the head, not read None as mine."""
    import cockpit.spawn as spawn

    asked: list[str] = []

    def _ask(branch, *_a):
        asked.append(branch)
        return True

    monkeypatch.setattr(spawn, "head_is_foreign", _ask)
    push_branch("khivi/theirs")
    code, _out, _err = spawn_main(["--branch", "khivi/theirs", "--repo", "testrepo"])
    assert code == 0
    assert asked == ["khivi/theirs"]
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "--setting-sources user" in cmd


@pytest.mark.covers("spawn.foreign-head~2")
@pytest.mark.parametrize("foreign", [True, False])
def test_cwd_on_a_checked_out_branch_asks_who_owns_it(
    spawn_main, cockpit_repo, monkeypatch, foreign
):
    import cockpit.spawn as spawn

    asked: list[str] = []

    def _ask(branch, *_a):
        asked.append(branch)
        return foreign

    monkeypatch.setattr(spawn, "head_is_foreign", _ask)
    import subprocess

    tree = cockpit_repo.repo
    subprocess.run(["git", "-C", str(tree), "checkout", "-qb", "khivi/x"], check=True)
    code, _out, err = spawn_main(["--cwd", str(tree), "--name", "x"])
    assert code == 0, err
    assert asked == ["khivi/x"]
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert ("--setting-sources user" in cmd) is foreign


@pytest.mark.covers("spawn.foreign-head~2")
def test_cwd_on_a_non_git_dir_is_not_confined(spawn_main, tmp_path, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn, "head_is_foreign", lambda *_a: pytest.fail("no branch to ask about")
    )
    plain = tmp_path / "notes"
    plain.mkdir()
    code, _out, _err = spawn_main(["--cwd", str(plain), "--name", "x"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "--setting-sources user" not in cmd


@pytest.mark.covers("spawn.foreign-head~2")
def test_pr_spawn_whose_fetch_failed_loads_only_user_settings(
    spawn_main, cockpit_repo, monkeypatch, push_branch
):
    import cockpit.spawn as spawn

    def boom(*_a, **_kw):
        raise RuntimeError("gh down")

    _spawn_pr(spawn_main, cockpit_repo, monkeypatch, push_branch)
    spawn_main.cmux_calls.clear()
    monkeypatch.setattr(spawn, "resolve_pr_branch", lambda *_a, **_kw: "pr-98-branch")
    monkeypatch.setattr(spawn, "fetch_pr_info", boom)
    code, _out, _err = spawn_main(["--pr", "98", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "--setting-sources user" in cmd


def test_review_with_skill_is_error(spawn_main):
    code, _out, err = spawn_main(
        ["--skill", "review", "--review", "--repo", "testrepo"]
    )
    assert code == 1
    assert "--review" in err


def test_review_with_bare_cwd_is_error(spawn_main, tmp_path):
    target = tmp_path / "d"
    target.mkdir()
    code, _out, err = spawn_main(["--cwd", str(target), "--review"])
    assert code == 1
    assert "--review" in err


# ── actions URL dispatch ───────────────────────────────────────────────────
#
# A GitHub Actions run/job URL spawns a worktree on the run's headBranch
# (looked up via gh) and seeds a plan-only prompt directing Claude to
# fetch `--log-failed` first. fetch_run_info is mocked because we don't
# want test runs to hit the real gh CLI.


def _actions_run_info(
    branch: str = "khivi/positional-branch",
    *,
    workflow: str = "CI",
    display_title: str = "fix login retry loop",
) -> dict:
    return {
        "databaseId": 12345,
        "headBranch": branch,
        "headSha": "deadbeef",
        "workflowName": workflow,
        "displayTitle": display_title,
        "conclusion": "failure",
        "status": "completed",
        "event": "pull_request",
        "url": "https://github.com/owner/repo/actions/runs/12345",
        "jobs": [
            {
                "databaseId": 67890,
                "name": "unit-tests",
                "conclusion": "failure",
                "status": "completed",
                "url": "https://github.com/owner/repo/actions/runs/12345/job/67890",
            }
        ],
    }


def test_actions_url_creates_fresh_investigation_branch(spawn_main, monkeypatch):
    """An Actions URL must spawn a fresh `khivi/ci-...` worktree, never attach
    to the run's headBranch — even when the head was a feature branch."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    code, out, _err = spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    assert code == 0
    assert "on khivi/ci-" in out
    assert "khivi/positional-branch" not in out


def test_actions_url_on_master_does_not_attach_to_main_worktree(
    spawn_main, monkeypatch
):
    """The bug this branch fixes: a CI failure on `main`/`master` (after merge)
    must NOT attach to the main repo checkout. Spawn a fresh ci-... worktree."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info(branch="main")
    )

    code, out, _err = spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    assert code == 0
    assert "spawned" in out  # not "attached"
    assert "on main" not in out
    assert "on khivi/ci-" in out


def test_actions_url_seeds_log_failed_prompt(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh run view 12345 --log-failed" in cmd
    assert "--job" not in cmd  # run-scoped, not job-scoped
    assert "PLAN ONLY" in cmd
    assert "CI" in cmd  # workflowName
    assert "Conclusion" in cmd
    assert "khivi/positional-branch" in cmd  # head branch surfaced in prompt


def test_actions_run_short_name_uses_workflow_and_title(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    call = spawn_main.cmux_calls[0]
    name = _cmux_kwarg(call, "name")
    # `slugify("ci-CI-fix login retry loop")` → "ci-ci-fix-login-retry-loop" (capped at 30)
    assert name.startswith("ci-")
    assert "fix-login" in name


def test_actions_job_url_short_name_uses_job_name(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345/job/67890",
            "--repo",
            "testrepo",
        ]
    )
    call = spawn_main.cmux_calls[0]
    name = _cmux_kwarg(call, "name")
    assert name == "ci-unit-tests"
    cmd = _cmux_kwarg(call, "command")
    assert "gh run view 12345 --log-failed --job 67890" in cmd
    assert "unit-tests" in cmd


def test_actions_url_with_pr_includes_related_pr_in_prompt(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())
    monkeypatch.setattr(
        spawn,
        "pr_for_branch",
        lambda *_a, **_kw: {
            "number": 42,
            "title": "fix the bug",
            "author": {"login": "khivi"},
            "url": "https://github.com/owner/repo/pull/42",
        },
    )

    spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Related PR" in cmd
    assert "#42" in cmd
    assert "fix the bug" in cmd


def test_actions_prompt_uses_custom_command():
    import cockpit.spawn as spawn

    p = spawn._actions_prompt(
        "khivi/ci-fix",
        _actions_run_info(),
        None,
        {
            "number": 42,
            "title": "fix the bug",
            "author": {"login": "khivi"},
            "url": "https://github.com/owner/repo/pull/42",
        },
        command="/actions-pr",
    )
    assert p.startswith("/actions-pr")
    assert "runs/12345" in p  # run URL
    assert "Linked PR" in p and "#42" in p
    assert "PLAN ONLY" in p  # the shared no-code gate always rides along


def test_actions_branch_mode_seeds_configured_skills_actions_command(
    spawn_main, cockpit_repo, monkeypatch
):
    """`skills.actions` set → the Actions-run spawn leads with the configured
    slash command instead of the built-in `--log-failed` investigation prose."""
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "skills", {"actions": "/actions-pr"})
    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    code, _out, _err = spawn_main(
        ["https://github.com/owner/repo/actions/runs/12345", "--repo", "testrepo"]
    )
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "/actions-pr" in cmd
    assert "gh run view" not in cmd  # built-in log-fetch step is not seeded
    assert "PLAN ONLY" in cmd


def test_actions_branch_mode_falls_back_to_builtin_when_skills_actions_unset(
    spawn_main, monkeypatch
):
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "fetch_run_info", lambda *a, **kw: _actions_run_info())

    code, _out, _err = spawn_main(
        ["https://github.com/owner/repo/actions/runs/12345", "--repo", "testrepo"]
    )
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh run view 12345 --log-failed" in cmd
    assert "PLAN ONLY" in cmd


def test_actions_url_missing_head_branch_errors(spawn_main, monkeypatch):
    """gh returns the run JSON but headBranch is empty (detached/tag run) →
    we can't resolve a worktree, surface a clean error."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn,
        "fetch_run_info",
        lambda *a, **kw: {"databaseId": 12345, "headBranch": ""},
    )

    code, _out, err = spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    assert code == 1
    assert "headBranch" in err


def test_actions_url_gh_failure_propagates(spawn_main, monkeypatch):
    import cockpit.spawn as spawn

    def boom(*a, **kw):
        raise RuntimeError("gh run view failed: not found")

    monkeypatch.setattr(spawn, "fetch_run_info", boom)

    code, _out, err = spawn_main(
        [
            "https://github.com/owner/repo/actions/runs/12345",
            "--repo",
            "testrepo",
        ]
    )
    assert code == 1
    assert "gh run view failed" in err


# ── linear dispatch ────────────────────────────────────────────────────────
#
# `/cockpit:new PE-1234` creates a worktree on `khivi/<id-lower>` and, when
# `use_linear: true` AND the Linear MCP is detected, seeds a first-turn
# prompt instructing Claude to fetch the ticket via the Linear MCP and
# rename the branch + workspace. Cockpit does NOT call the Linear API
# itself — no network surface to mock, only prompt + branch shape + gating.


def test_positional_linear_creates_lowercased_branch(spawn_main):
    code, out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/pe-1234" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == "pe-1234"


def test_positional_linear_lowercase_input_normalised(spawn_main):
    """`pe-1234` and `PE-1234` produce the same branch."""
    code, out, _err = spawn_main(["pe-1234", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/pe-1234" in out


def test_positional_linear_prompt_instructs_mcp_fetch(
    spawn_main, cockpit_repo, monkeypatch
):
    _set_config_key(cockpit_repo, "tickets", "linear")

    spawn_main(["PE-1234", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PE-1234" in cmd
    assert "Linear MCP" in cmd
    assert "STOP" in cmd  # error path when MCP not connected
    assert "PLAN ONLY" in cmd
    # Connection-lag retry is an immediate re-attempt loop, not a shell `sleep`
    # backoff — `sleep` is blocked in some debug harnesses (exit 144) and never
    # helped, so the prompt must not instruct any shell wait.
    assert "retry the SAME MCP tool call up to three times" in cmd
    assert "sleep" not in cmd or "do not insert shell `sleep`" in cmd
    assert "/mcp" in cmd  # STOP message points the user at the reconnect fix


def test_positional_jira_prompt_instructs_mcp_fetch(
    spawn_main, cockpit_repo, monkeypatch
):
    """Under `tickets: jira`, a ticket-shaped positional seeds the Jira fetch
    prompt (delegated to the Atlassian/Jira MCP) — no `claude mcp list`
    pre-flight, mirroring Slack. Branch is the lowercased key."""
    _set_config_key(cockpit_repo, "tickets", "jira")
    code, out, _err = spawn_main(["PROJ-1234", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/proj-1234" in out
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PROJ-1234" in cmd
    assert "Atlassian/Jira MCP" in cmd
    assert "STOP" in cmd
    assert "PLAN ONLY" in cmd
    assert "retry the SAME MCP tool call up to three times" in cmd
    assert "/mcp" in cmd


def test_positional_linear_prompt_instructs_branch_rename(
    spawn_main, cockpit_repo, monkeypatch
):
    """Step 2 of the Linear prompt asks Claude to rename the branch to include
    the ticket title slug — that's how the title gets into the branch name
    without cockpit ever calling the Linear API. The prompt reads the current
    branch via git so it's robust against `-2`/`-3` collision bumping."""
    _set_config_key(cockpit_repo, "tickets", "linear")

    spawn_main(["PE-1234", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "git branch --show-current" in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' in cmd


def test_positional_linear_prompt_instructs_workspace_rename(
    spawn_main, cockpit_repo, monkeypatch
):
    """Step 3: drop the `pe-1234`-style placeholder from the cmux workspace name
    by renaming it to the same `<slug>` derived from the Linear title.
    `CMUX_WORKSPACE_ID` is the default target; `cmux identify` is the fallback."""
    _set_config_key(cockpit_repo, "tickets", "linear")

    spawn_main(["PE-1234", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert 'cmux workspace-action --action rename --title "<slug>"' in cmd
    assert "CMUX_WORKSPACE_ID" in cmd
    assert "cmux identify" in cmd


# ── use_linear gating ─────────────────────────────────────────────────────
#
# With `use_linear: false` (the default), Linear-id input still classifies
# as linear-mode (branch lower-cased, statusline pill keeps working) but
# the MCP-instructing prompt is suppressed: the workspace starts with the
# generic plan-only prompt. The Linear key still counts as context, so
# plan-only IS seeded (unlike a bare `--branch pe-1234`, which seeds none);
# only the MCP fetch + branch/workspace rename are skipped.


def test_linear_default_off_skips_mcp_instructing_prompt(spawn_main):
    """Default (use_linear absent) → no 'Linear MCP', no 'STOP', no rename
    instructions — only the generic plan-only prompt."""
    code, out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/pe-1234" in out
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Linear MCP" not in cmd
    assert "STOP" not in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' not in cmd
    assert "cmux workspace-action" not in cmd
    assert "PLAN ONLY" in cmd  # generic plan prompt still present


def test_linear_seeds_smart_prompt_with_no_mcp_pre_flight(spawn_main, cockpit_repo):
    """`tickets: linear` always seeds the MCP fetch prompt — there is no
    `claude mcp list` pre-flight, so nothing can downgrade it to plain branch
    mode.

    Regression: the probe health-checks each server by *connecting* to it, and a
    claude.ai-managed connector handshakes asynchronously, so it reported the
    Linear entry missing while the connector was live. The spawn then printed
    "Linear MCP not detected" and seeded the generic plan prompt — silently
    dropping the ticket fetch on exactly the setup the feature targets. Jira,
    Trello, Slack and GitHub never had the probe; Linear was the last holdout.
    `prompts/linear.txt`'s retry-then-STOP step is what handles a genuinely
    absent connector, in-session.
    """
    _set_config_key(cockpit_repo, "tickets", "linear")
    code, _out, err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    assert "not detected" not in err  # the removed fallback warning
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Linear MCP" in cmd
    assert "STOP" in cmd


@pytest.mark.covers("tickets.no-preflight~1")
@pytest.mark.covers("slack.no-preflight~2")
def test_spawn_never_shells_out_to_claude_mcp_list(spawn_main, cockpit_repo):
    """The probe is gone at the source, not just unused: a Linear spawn must
    make no `claude mcp list` subprocess call at all. Guards against it being
    reintroduced as a "cheap" pre-flight — it costs up to 15s per spawn and
    answers wrongly."""
    _set_config_key(cockpit_repo, "tickets", "linear")
    import cockpit.lib.linear as linear_mod

    assert not hasattr(linear_mod, "linear_mcp_available")

    calls: list[list[str]] = []

    def _recording(real):
        # Records argv from every entry point, then delegates to whatever was
        # installed before (conftest's Popen guard, or the real function).
        def _spy(cmd, *a, **kw):
            if isinstance(cmd, list | tuple):
                calls.append(list(cmd))
            return real(cmd, *a, **kw)

        return _spy

    with (
        patch("subprocess.run", _recording(subprocess.run)),
        patch("subprocess.Popen", _recording(subprocess.Popen)),
        patch("subprocess.check_output", _recording(subprocess.check_output)),
        patch("subprocess.check_call", _recording(subprocess.check_call)),
    ):
        assert spawn_main(["PE-1234", "--repo", "testrepo"])[0] == 0
    assert not [c for c in calls if c[:1] == ["claude"]], calls
    assert not [c for c in calls if "mcp" in c], calls
    # A no-`claude` assertion passes trivially if the spy sees nothing at all,
    # so pin that it observed the spawn's real `git` calls. Without this the
    # test rots silently the day the fixture stubs `subprocess.run` out.
    assert calls, "spy observed no subprocess calls — the assertion above is vacuous"


# ── slack dispatch ─────────────────────────────────────────────────────────
#
# A Slack permalink has no human name, so spawn synthesizes a deterministic
# codename branch from the thread's stable identity and seeds a prompt that
# delegates the thread read to the in-session Slack MCP. Cockpit never calls
# the Slack API — no network surface to mock, only branch shape + prompt +
# gating. There is deliberately no `claude mcp list` probe (unreliable for
# managed connectors), so unlike Linear these tests monkeypatch nothing.

_SLACK_URL = "https://acme.slack.com/archives/C0123ABC/p1700000000123456"


def test_positional_slack_creates_codename_branch(spawn_main):
    from cockpit.lib.codename import codename
    from cockpit.lib.slack import slack_seed

    expected = codename(slack_seed(_SLACK_URL))
    code, out, _err = spawn_main([_SLACK_URL, "--repo", "testrepo"])
    assert code == 0
    assert f"on khivi/{expected}" in out
    assert _cmux_kwarg(spawn_main.cmux_calls[0], "name") == expected


def test_slack_branch_is_deterministic_across_query_params(spawn_main):
    """The same thread linked with and without `?thread_ts=…&cid=…` resolves
    to the same codename branch — the seed is the thread identity, not the URL."""
    from cockpit.lib.codename import codename
    from cockpit.lib.slack import slack_seed

    plain = codename(slack_seed(_SLACK_URL))
    with_query = codename(slack_seed(_SLACK_URL + "?thread_ts=1700000000.123456"))
    assert plain == with_query


def test_slack_default_off_seeds_url_context_no_rename(spawn_main):
    """Default (use_slack absent) → the thread URL is seeded as context, but no
    MCP-fetch or branch/workspace rename instructions."""
    code, _out, _err = spawn_main([_SLACK_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert _SLACK_URL in cmd  # URL always reaches the first turn
    assert "Slack thread" in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' not in cmd
    assert "cmux workspace-action" not in cmd
    assert "PLAN ONLY" in cmd


def test_slack_on_seeds_fetch_and_rename(spawn_main, cockpit_repo):
    """use_slack: true → full prompt: read via the Slack MCP, append a topic
    slug to the codename branch, rename the workspace. Mirrors the Linear flow,
    including the immediate-retry (no shell `sleep`) and /mcp STOP guidance."""
    _set_config_key(cockpit_repo, "use_slack", True)
    code, _out, _err = spawn_main([_SLACK_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert _SLACK_URL in cmd
    assert "slack_read_thread" in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' in cmd
    assert "cmux workspace-action --action rename" in cmd
    assert "STOP" in cmd
    assert "retry the SAME MCP tool call up to three times" in cmd
    assert "sleep" not in cmd or "do not insert shell `sleep`" in cmd
    assert "/mcp" in cmd
    assert "PLAN ONLY" in cmd


# ── trello dispatch ────────────────────────────────────────────────────────
#
# A Trello card URL has no human name, so spawn synthesizes a deterministic
# codename branch from the card's short link (same shape as Slack) and — when
# `tickets: trello` — seeds a prompt delegating the card read to the Trello MCP.
# Cockpit never calls the Trello API at spawn time; no `claude mcp list` probe.

_TRELLO_URL = "https://trello.com/c/aB3dZ9"


def test_positional_trello_creates_codename_branch(spawn_main):
    from cockpit.lib.codename import codename
    from cockpit.lib.trello import trello_seed

    expected = codename(trello_seed(_TRELLO_URL))
    code, out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    assert f"on khivi/{expected}" in out
    assert _cmux_kwarg(spawn_main.cmux_calls[0], "name") == expected


def test_trello_branch_is_deterministic_across_tail_and_query(spawn_main):
    """The same card linked with a slug tail / query resolves to the same
    codename branch — the seed is the card short link, not the full URL."""
    from cockpit.lib.codename import codename
    from cockpit.lib.trello import trello_seed

    plain = codename(trello_seed(_TRELLO_URL))
    with_tail = codename(trello_seed(_TRELLO_URL + "/7-slug?filter=x"))
    assert plain == with_tail


def test_trello_non_provider_seeds_plan_only_no_rename(spawn_main):
    """Default (tickets != trello) → codename branch + plan-only, no MCP-fetch
    or rename instructions (mirrors the gh-issue non-provider path)."""
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Trello card" not in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' not in cmd
    assert "cmux workspace-action" not in cmd
    assert "PLAN ONLY" in cmd


def test_trello_provider_seeds_fetch_and_rename(spawn_main, cockpit_repo):
    """tickets: trello → full prompt: read via the Trello MCP, append a topic
    slug to the codename branch, rename the workspace. Mirrors the Slack/Jira
    flow, including the immediate-retry (no shell `sleep`) and /mcp STOP guard."""
    _set_config_key(cockpit_repo, "tickets", "trello")
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert _TRELLO_URL in cmd
    assert "Trello card" in cmd
    assert "Trello MCP" in cmd
    assert 'git branch -m "$CUR" "$CUR-<slug>"' in cmd
    assert "cmux workspace-action --action rename" in cmd
    assert "STOP" in cmd
    assert "retry the SAME MCP tool call up to three times" in cmd
    assert "sleep" not in cmd or "do not insert shell `sleep`" in cmd
    assert "/mcp" in cmd
    assert "PLAN ONLY" in cmd


def test_trailing_addendum_is_appended_to_seeded_prompt(
    spawn_main, cockpit_repo, monkeypatch
):
    """Trailing `-- <text>` is appended to the auto-seeded Linear/skill/plan
    prompt rather than replacing it — preserves the plan-only safety guard."""
    _set_config_key(cockpit_repo, "tickets", "linear")

    spawn_main(["PE-1", "--repo", "testrepo", "--", "EXTRA", "INSTRUCTIONS"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "EXTRA INSTRUCTIONS" in cmd
    assert "Linear MCP" in cmd, "seeded MCP prompt must survive when -- is used"


def test_trailing_addendum_alone_becomes_prompt(spawn_main, cockpit_repo, monkeypatch):
    """`-- <text>` on an otherwise-blank spawn is context, so it flips the
    spawn into plan-only and the text appends to the plan prompt."""

    spawn_main(["fresh-feat", "--repo", "testrepo", "--", "do thing X"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "do thing X" in cmd
    assert "PLAN ONLY" in cmd  # addendum is context → plan prompt fires


def test_blank_spawn_seeds_no_plan_prompt(spawn_main, monkeypatch):
    """A blank `<name> --repo <repo>` spawn (no PR / Linear / Actions, no
    --context, no `-- text`) is ready to work on — no plan-only guidance is
    seeded; the workspace just starts `claude`."""

    code, out, _err = spawn_main(["fresh-feat", "--repo", "testrepo"])
    assert code == 0
    assert "spawned" in out
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PLAN ONLY" not in cmd
    assert "fresh task" not in cmd
    assert (
        cmd
        == "env -u 'JIRA_API_TOKEN' -u 'LINEAR_API_KEY' -u 'TRELLO_API_KEY' -u 'TRELLO_API_TOKEN' claude"
    )  # no prompt_prefix configured → bare claude


def test_blank_spawn_still_applies_prompt_prefix(spawn_main, cockpit_repo, monkeypatch):
    """Dropping the plan prompt for a blank spawn must NOT drop a configured
    `prompt_prefix` (e.g. a session-setup slash command) — it rides via
    claude_command()."""

    _set_config_key(cockpit_repo, "skills", {"session": "/session-coordination"})
    spawn_main(["fresh-feat", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "/session-coordination" in cmd
    assert "PLAN ONLY" not in cmd  # prefix only, no plan guidance


def test_new_workspace_gets_the_repo_sidebar_color(spawn_main, cockpit_repo):
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"][0]["sidebar_color"] = "Green"
    cfg_path.write_text(json.dumps(data))

    code, _out, _err = spawn_main(["fresh-feat", "--repo", "testrepo"])

    assert code == 0
    assert spawn_main.color_calls == [("ws:test", "Green")]


def test_prefix_and_body_split_into_two_sends(spawn_main, cockpit_repo, monkeypatch):
    """With a `prompt_prefix` configured AND a seeded body (here a PR plan
    prompt), the prefix slash command rides in as the initial `claude` command
    on its own, and the body is delivered as a SEPARATE follow-up submission —
    so the skill and the task don't collapse onto one slash-command line."""
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "skills", {"session": "/session-coordination"})
    monkeypatch.setattr(
        spawn,
        "pr_for_branch",
        lambda *_a, **_kw: {
            "number": 99,
            "title": "fix the thing",
            "author": {"login": "me"},
            "url": "https://github.com/owner/repo/pull/99",
        },
    )
    spawn_main(["has-a-pr", "--repo", "testrepo"])

    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    # Initial command is the prefix alone — body text is NOT collapsed onto it.
    assert (
        cmd
        == "env -u 'JIRA_API_TOKEN' -u 'LINEAR_API_KEY' -u 'TRELLO_API_KEY' -u 'TRELLO_API_TOKEN' claude '/session-coordination'"
    )
    assert "PLAN ONLY" not in cmd
    assert "#99" not in cmd
    # The body arrives as a single separate follow-up send.
    assert len(spawn_main.followup_calls) == 1
    _ref, body = spawn_main.followup_calls[0]
    assert "PLAN ONLY" in body
    assert "#99" in body


@pytest.mark.parametrize("backend", ["cmux", "limux"])
@pytest.mark.covers("spawn.cmux-seed-order~2")
def test_new_spawn_queues_color_prefix_then_body(
    spawn_main, cockpit_repo, monkeypatch, backend
):
    import cockpit.lib.cmux as cmux_mod
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "skills", {"session": "/session-coordination"})
    monkeypatch.setattr(cmux_mod.tool, "resolve_tool", lambda: backend)
    monkeypatch.setattr(
        spawn,
        "pr_for_branch",
        lambda *_a, **_kw: {
            "number": 99,
            "title": "fix the thing",
            "author": {"login": "me"},
            "url": "https://github.com/owner/repo/pull/99",
        },
    )
    order: list[str] = []
    ids: set[str | None] = set()

    def color(_r, _c, *, deliver_id=None):
        ids.add(deliver_id)
        order.append("color")

    def follow(_r, t, *, tag="", deliver_id=None):
        ids.add(deliver_id)
        order.append(t)
        return True

    monkeypatch.setattr(spawn, "set_session_color", color)
    monkeypatch.setattr(spawn, "deliver_followup", follow)
    spawn_main(["has-a-pr", "--repo", "testrepo"])

    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert cmd.endswith(" claude")
    assert order[:2] == ["color", "/session-coordination"]
    assert len(order) == 3 and "#99" in order[2]
    [deliver_id] = ids
    if backend == "cmux":
        assert deliver_id is None and "COCKPIT_DELIVER_ID" not in cmd
    else:
        assert deliver_id and f"COCKPIT_DELIVER_ID='{deliver_id}' claude" in cmd


def test_body_only_no_prefix_stays_single_send(spawn_main, monkeypatch):
    """No `prompt_prefix` configured → the body rides in as the initial command
    and there is NO follow-up send (unchanged single-send behavior)."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn,
        "pr_for_branch",
        lambda *_a, **_kw: {
            "number": 99,
            "title": "fix the thing",
            "author": {"login": "someone"},
            "url": "https://github.com/owner/repo/pull/99",
        },
    )
    spawn_main(["has-a-pr", "--repo", "testrepo"])

    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PLAN ONLY" in cmd  # body in the initial command, as before
    assert spawn_main.followup_calls == []


def test_pr_spawn_still_seeds_plan_prompt(spawn_main, monkeypatch):
    """A spawn that auto-detects an open PR is a sourced spawn → plan-only
    still fires (regression guard for the blank-spawn carve-out)."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn,
        "pr_for_branch",
        lambda *_a, **_kw: {
            "number": 99,
            "title": "fix the thing",
            "author": {"login": "someone"},
            "url": "https://github.com/owner/repo/pull/99",
        },
    )
    spawn_main(["has-a-pr", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "PLAN ONLY" in cmd
    assert "#99" in cmd


# ── --context injection ───────────────────────────────────────────────────


def test_context_injected_into_seeded_prompt(spawn_main, monkeypatch):
    """`--context <text>` is folded into the seeded prompt under a labeled
    heading, without clobbering the plan-only guard."""

    spawn_main(["ctx-feat", "--repo", "testrepo", "--context", "goal: fix X"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Caller session context" in cmd
    assert "goal: fix X" in cmd
    assert "PLAN ONLY" in cmd  # seeded prompt preserved


@pytest.mark.covers("spawn.context-flag~1")
def test_bare_context_errors(spawn_main):
    """Bare `--context` means 'select what the new workspace needs' — a job only
    the calling agent can do. Reaching the CLI unexpanded must fail loudly, not
    spawn a workspace that silently inherits nothing."""
    code, _out, err = spawn_main(["ctx-feat", "--repo", "testrepo", "--context"])
    assert code == 2
    assert "--context with no text" in err
    assert not spawn_main.cmux_calls


@pytest.mark.covers("spawn.report-back~1")
def test_report_back_seeds_the_callers_workspace_as_the_reply_address(
    spawn_main, monkeypatch, tmp_path
):
    """The address is the caller's *workspace* cwd from cmux, the exact match
    `broadcast --worktree` needs, not wherever the calling session `cd`'d."""
    import cockpit.spawn as spawn

    host = tmp_path / "host dir"
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "uuid-self")
    monkeypatch.setattr(
        spawn,
        "workspace_cwds",
        lambda *, include_self=False: (
            {"workspace:9": host, "workspace:2": tmp_path / "other"}
            if include_self
            else {"workspace:2": tmp_path / "other"}
        ),
    )
    spawn_main(
        ["rb-feat", "--repo", "testrepo", "--context", "goal: X", "--report-back"]
    )
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Reporting back" in cmd
    assert "cockpit broadcast --worktree" in cmd
    assert "host dir" in cmd
    assert "goal: X" in cmd


@pytest.mark.covers("spawn.report-back~1")
def test_no_report_back_section_without_the_flag(spawn_main, monkeypatch):
    """A `cockpit new` from inside a Claude session for unrelated work must not
    tell the new session to report anywhere."""
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "uuid-self")
    spawn_main(["plain-feat", "--repo", "testrepo", "--context", "goal: X"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Reporting back" not in cmd
    assert "broadcast" not in cmd


@pytest.mark.covers("spawn.report-back-refused~1")
def test_report_back_outside_a_workspace_creates_nothing(spawn_main, monkeypatch):
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    code, _out, err = spawn_main(
        ["rb-feat", "--repo", "testrepo", "--context", "goal: X", "--report-back"]
    )
    assert code == 1
    assert "not running inside a cmux workspace" in err
    assert not spawn_main.cmux_calls


@pytest.mark.covers("spawn.report-back-refused~1")
def test_report_back_without_a_task_errors(spawn_main):
    code, _out, err = spawn_main(["rb-feat", "--repo", "testrepo", "--report-back"])
    assert code == 2
    assert "--report-back needs a task" in err
    assert not spawn_main.cmux_calls


# ── attach-path prompt delivery (cmux send) ───────────────────────────────


def _send_calls(calls):
    return [c for c in calls if c and c[0] == "send"]


def _workspace_at_worktree(monkeypatch, ref):
    """Make `ref` an existing workspace rooted at whatever worktree the spawn
    resolves, so a name match passes the same-worktree check."""
    import cockpit.spawn as spawn

    real = spawn.resolve_worktree
    seen: dict = {}

    def capture(*a, **kw):
        out = real(*a, **kw)
        seen["wt"] = out[0]
        return out

    monkeypatch.setattr(spawn, "resolve_worktree", capture)
    monkeypatch.setattr(
        spawn,
        "workspace_cwds",
        lambda *, include_self=False: {ref: seen["wt"]} if "wt" in seen else {},
    )


def test_attach_delivers_prompt_via_cmux_send(spawn_main, monkeypatch):
    """Re-spawning onto an EXISTING workspace must deliver the seeded prompt
    into the running Claude via `cmux send` + Enter — not silently drop it,
    and not create a second workspace."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn, "workspace_names", lambda: {"workspace:7": "attach-only"}
    )
    _workspace_at_worktree(monkeypatch, "workspace:7")
    # `-- text` makes this a sourced spawn → a plan prompt exists to deliver.
    code, _out, err = spawn_main(["attach-only", "--repo", "testrepo", "--", "do X"])
    assert code == 0
    sends = _send_calls(spawn_main.cmux_calls)
    assert sends, "expected a cmux send on attach"
    assert sends[0][1] == "--workspace" and sends[0][2] == "workspace:7"
    assert "PLAN ONLY" in sends[0][3]
    assert "do X" in sends[0][3]
    assert any(
        c[0] == "send-key" and c[1] == "--workspace" and c[-1] == "enter"
        for c in spawn_main.cmux_calls
    ), "prompt must be submitted with Enter"
    assert not any("new-workspace" in c for c in spawn_main.cmux_calls)
    assert "queued prompt to existing workspace attach-only" in err


@pytest.mark.covers("spawn.attach-delivery-reported~1")
def test_attach_reports_a_failed_delivery(spawn_main, monkeypatch):
    """A refused or unconfirmed send must not be reported as delivered."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn, "workspace_names", lambda: {"workspace:7": "attach-only"}
    )
    _workspace_at_worktree(monkeypatch, "workspace:7")
    attempts = []

    def refused(ref, text, *, tag=""):
        attempts.append(ref)
        return False

    monkeypatch.setattr(spawn, "deliver_followup", refused)
    code, out, err = spawn_main(["attach-only", "--repo", "testrepo", "--", "do X"])
    assert attempts == ["workspace:7"]
    assert code == 0
    assert "delivered prompt" not in err
    assert "warn: prompt not delivered to existing workspace attach-only" in err
    assert "workspace attach-only" in out


def test_blank_attach_delivers_nothing(spawn_main, monkeypatch):
    """Re-spawning a blank `<name> --repo` onto an existing workspace has no
    seeded prompt to deliver — the running session is left untouched (no
    cmux send), and spawn just reports the attach."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(
        spawn, "workspace_names", lambda: {"workspace:7": "attach-only"}
    )
    _workspace_at_worktree(monkeypatch, "workspace:7")
    code, _out, err = spawn_main(["attach-only", "--repo", "testrepo"])
    assert code == 0
    assert not _send_calls(spawn_main.cmux_calls), "blank attach must not send"
    # existing workspace → no new workspace created, and nothing delivered.
    assert not any("new-workspace" in c for c in spawn_main.cmux_calls)
    assert "delivered prompt" not in err


def test_attach_delivers_addendum_and_context(spawn_main, monkeypatch):
    """On attach, the `-- <text>` addendum and `--context` both ride into
    the running session via cmux send, same as a fresh spawn's --command."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "workspace_names", lambda: {"workspace:9": "ctx-attach"})
    _workspace_at_worktree(monkeypatch, "workspace:9")
    spawn_main(
        [
            "ctx-attach",
            "--repo",
            "testrepo",
            "--context",
            "prior: Y",
            "--",
            "next Z",
        ]
    )
    sends = _send_calls(spawn_main.cmux_calls)
    assert sends
    sent = sends[0][3]
    assert "next Z" in sent
    assert "Caller session context" in sent and "prior: Y" in sent


# ── linear team-key routing ───────────────────────────────────────────────
#
# Under a linear provider and no `--repo`, a positional Linear key is routed to
# the repo whose `tickets.keys` list contains the prefix. Single match wins;
# multi-match warns + falls back; no match falls back; the explicit `--repo`
# flag always wins.


def _add_linear_keys(cockpit_repo, keys: list[str], repo_name: str = "testrepo"):
    _set_repo_tickets(cockpit_repo, {"provider": "linear", "keys": keys}, repo_name)


def test_linear_key_routes_to_matching_repo_without_repo_flag(
    spawn_main, cockpit_repo, monkeypatch
):
    _set_config_key(cockpit_repo, "tickets", "linear")
    _add_linear_keys(cockpit_repo, ["PE"])

    code, out, _err = spawn_main(["PE-1234"])
    assert code == 0
    assert "on khivi/pe-1234" in out


def test_linear_key_routing_case_insensitive(spawn_main, cockpit_repo, monkeypatch):
    _set_config_key(cockpit_repo, "tickets", "linear")
    _add_linear_keys(cockpit_repo, ["pe"])

    code, out, _err = spawn_main(["PE-1234"])
    assert code == 0
    assert "on khivi/pe-1234" in out


def test_linear_key_routing_explicit_repo_wins(spawn_main, cockpit_repo, monkeypatch):
    """With `--repo testrepo` set, the team-key lookup is skipped — even
    if the lookup would otherwise route elsewhere or find nothing."""
    _set_config_key(cockpit_repo, "tickets", "linear")
    # No linear_keys configured anywhere; --repo still drives the spawn.

    code, out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/pe-1234" in out


def test_linear_key_routing_disabled_without_a_provider(
    spawn_main, cockpit_repo, monkeypatch
):
    """`tickets.keys` alone names no provider (Jira declares the same field), so
    routing stays off and the spawn falls back to cwd discovery — which fails
    under tests (no managed repo at the test process cwd)."""
    _set_repo_tickets(cockpit_repo, {"keys": ["PE"]})  # would match if routing ran
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, _out, err = spawn_main(["PE-1234"])
    assert code != 0
    assert "cannot determine repo" in err


@pytest.mark.covers("spawn.ticket-prompt~1")
@pytest.mark.covers("ticket-routing.provider-on-candidates~1")
def test_linear_key_routing_reads_the_candidates_not_the_global_block(
    spawn_main, cockpit_repo, monkeypatch
):
    """The routing gate asks the matched *candidates* about their provider. With
    the provider declared per repo and nothing global, a global-only read saw
    "none" and switched routing off for the very repo declaring the key."""
    _add_linear_keys(cockpit_repo, ["PE"])  # per-repo provider, no global block
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, out, _err = spawn_main(["PE-1234"])
    assert code == 0
    assert "on khivi/pe-1234" in out


def test_linear_key_routing_multi_match_warns_and_falls_back(
    spawn_main, cockpit_repo, monkeypatch, tmp_path
):
    """Two repos declaring `PE` → stderr note, fall back to cwd discovery
    (which fails under tests)."""
    _set_config_key(cockpit_repo, "tickets", "linear")
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"][0]["tickets"] = {"provider": "linear", "keys": ["PE"]}
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"provider": "linear", "keys": ["PE"]},
        }
    )
    cfg_path.write_text(json.dumps(data))

    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, _out, err = spawn_main(["PE-1234"])
    assert code != 0
    assert "matches multiple repos" in err
    assert "testrepo" in err
    assert "second" in err


def test_linear_key_routing_no_match_falls_back_to_cwd(
    spawn_main, cockpit_repo, monkeypatch
):
    """No repo declares the key → no auto-routing, fall back to cwd
    discovery (which fails under tests)."""
    _set_config_key(cockpit_repo, "tickets", "linear")
    _add_linear_keys(cockpit_repo, ["ENG"])  # different prefix
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, _out, err = spawn_main(["PE-1234"])
    assert code != 0
    assert "cannot determine repo" in err
    assert "matches multiple repos" not in err  # silent on no-match


# ── jira project-key routing ──────────────────────────────────────────────
#
# A Jira project key IS the identifier prefix — the analogue of a Linear team —
# so it routes through the very same `tickets.keys` lookup, with no `project`
# tiebreaker below it (JIRA is a `_no_narrow` passthrough).


def _set_repo_tickets(cockpit_repo, block: dict, repo_name: str = "testrepo") -> None:
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    for r in data["repos"]:
        if r["name"] == repo_name:
            r["tickets"] = block
    cfg_path.write_text(json.dumps(data))


def test_jira_key_routes_to_matching_repo_without_repo_flag(spawn_main, cockpit_repo):
    _set_config_key(cockpit_repo, "tickets", "jira")
    _set_repo_tickets(cockpit_repo, {"keys": ["PROJ"]})
    code, out, _err = spawn_main(["PROJ-123"])
    assert code == 0
    assert "on khivi/proj-123" in out


def test_jira_key_routing_no_match_falls_back_to_cwd(
    spawn_main, cockpit_repo, monkeypatch
):
    _set_config_key(cockpit_repo, "tickets", "jira")
    _set_repo_tickets(cockpit_repo, {"keys": ["OTHER"]})
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, _out, err = spawn_main(["PROJ-123"])
    assert code != 0
    assert "cannot determine repo" in err
    assert "matches multiple repos" not in err


def test_jira_key_routing_multi_match_warns_and_falls_back(
    spawn_main, cockpit_repo, monkeypatch, tmp_path
):
    """Two repos declaring `PROJ` → the shared ambiguity note, then cwd fallback
    (which fails under tests). Jira has no tiebreaker, so nothing is fetched."""
    _set_config_key(cockpit_repo, "tickets", "jira")
    _set_repo_tickets(cockpit_repo, {"keys": ["PROJ"]})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"keys": ["PROJ"]},
        }
    )
    cfg_path.write_text(json.dumps(data))

    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    code, _out, err = spawn_main(["PROJ-123"])
    assert code != 0
    assert "matches multiple repos" in err
    assert "testrepo" in err and "second" in err


# ── trello board routing ───────────────────────────────────────────────────
#
# A card short link carries no board, so there is no free first-stage match:
# declaring `tickets.board` is the opt-in, and only ≥2 declarers pay a fetch.


def test_trello_card_routes_to_the_lone_repo_declaring_a_board(
    spawn_main, cockpit_repo
):
    _set_config_key(cockpit_repo, "tickets", "trello")
    _set_repo_tickets(cockpit_repo, {"board": "Engineering"})
    with patch("cockpit.lib.trello.fetch_card_board") as fetch:
        code, out, _err = spawn_main([_TRELLO_URL])
    assert code == 0
    assert "on khivi/" in out
    # One candidate is already an answer — the free match, no round-trip.
    fetch.assert_not_called()


@pytest.mark.covers("ticket-routing.trello-opt-in~1")
def test_trello_card_routing_makes_no_network_call_without_a_board(
    spawn_main, cockpit_repo, monkeypatch
):
    """No repo opts in → empty candidate set → zero fetches and the pre-existing
    cwd-discovery route (which fails under tests)."""
    _set_config_key(cockpit_repo, "tickets", "trello")
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    with patch("cockpit.lib.trello.fetch_card_board") as fetch:
        code, _out, err = spawn_main([_TRELLO_URL])
    assert code != 0
    assert "cannot determine repo" in err
    fetch.assert_not_called()


def test_trello_card_routing_narrows_by_board_when_several_declare_one(
    spawn_main, cockpit_repo, monkeypatch, tmp_path
):
    _set_config_key(cockpit_repo, "tickets", "trello")
    _set_repo_tickets(cockpit_repo, {"board": "Engineering"})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"board": "Marketing"},
        }
    )
    cfg_path.write_text(json.dumps(data))
    monkeypatch.setenv("TRELLO_API_KEY", "k")
    monkeypatch.setenv("TRELLO_API_TOKEN", "t")

    with patch(
        "cockpit.lib.trello.fetch_card_board", return_value="Engineering"
    ) as fetch:
        code, out, _err = spawn_main([_TRELLO_URL])
    assert code == 0
    assert "on khivi/" in out
    fetch.assert_called_once_with("aB3dZ9", key="k", token="t")


@pytest.mark.covers("ticket-routing.no-waiver~1")
def test_trello_card_routing_inconclusive_fetch_warns_and_falls_back(
    spawn_main, cockpit_repo, monkeypatch, tmp_path
):
    """`narrow_repos` never narrows to zero, so a failed fetch leaves both
    candidates and prints the shared ambiguity note."""
    _set_config_key(cockpit_repo, "tickets", "trello")
    _set_repo_tickets(cockpit_repo, {"board": "Engineering"})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"board": "Marketing"},
        }
    )
    cfg_path.write_text(json.dumps(data))
    monkeypatch.setenv("TRELLO_API_KEY", "k")
    monkeypatch.setenv("TRELLO_API_TOKEN", "t")

    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "discover_repo", lambda: None)
    with patch("cockpit.lib.trello.fetch_card_board", return_value=None):
        code, _out, err = spawn_main([_TRELLO_URL])
    assert code != 0
    assert "matches multiple repos" in err
    assert "testrepo" in err and "second" in err


# ── route_ticket_repos: the cwd-less half of the route ─────────────────────
#
# The TUI's ticket inbox names no repo and its cwd is the *daemon's*, so where
# `cockpit new` may fall back to cwd discovery, the inbox must refuse or ask.
# Both ask through this one function so they cannot disagree about what
# "routable" means — and it returns the surviving *set*, since "nobody claims
# this" and "several do" are different answers with different handling.


@pytest.mark.covers("ticket-routing.trello-opt-in~1")
def test_route_ticket_repos_names_the_lone_board_declarer(cockpit_repo):
    from cockpit.lib.tickets import route_ticket_repos

    _set_config_key(cockpit_repo, "tickets", "trello")
    _set_repo_tickets(cockpit_repo, {"board": "Engineering"})
    with patch("cockpit.lib.trello.fetch_card_board") as fetch:
        assert route_ticket_repos(_TRELLO_URL) == ["testrepo"]
    fetch.assert_not_called()


@pytest.mark.covers("ticket-routing.trello-opt-in~1")
@pytest.mark.covers("ticket-routing.explicit-repo~1")
def test_route_ticket_repos_is_empty_when_no_repo_declares_a_board(cockpit_repo):
    """The shape that cut two worktrees off `dotfiles`: with nothing to route on,
    spawn silently used the daemon's cwd. Empty is what lets the caller refuse."""
    from cockpit.lib.tickets import route_ticket_repos

    _set_config_key(cockpit_repo, "tickets", "trello")
    assert route_ticket_repos(_TRELLO_URL) == []


@pytest.mark.covers("ticket-routing.explicit-repo~1")
def test_route_ticket_repos_is_empty_for_a_key_no_repo_declares(cockpit_repo):
    """A Linear key whose prefix no repo lists is claimed by nobody. The real
    route (candidates, narrowing, survivors) yields [] rather than the repo the
    daemon happens to sit in, which is what lets the TUI refuse."""
    from cockpit.lib.tickets import route_ticket_repos

    _set_config_key(cockpit_repo, "tickets", "linear")
    _set_repo_tickets(cockpit_repo, {"keys": ["PLAT"]})
    assert route_ticket_repos("ZZ-1") == []
    assert route_ticket_repos("PLAT-1") == ["testrepo"]


@pytest.mark.covers("ticket-routing.no-waiver~1")
def test_route_ticket_repos_keeps_both_board_declarers(cockpit_repo, tmp_path):
    """No provider is waived from routing, Trello included. Its short link
    carries no key, so `tickets.board` is the only discriminator — and with two
    repos declaring one, the ambiguity has to survive the route rather than
    collapse onto a single name the caller would spawn against.

    Trello briefly had a waiver here, on the reasoning that its board route
    needs a fetch spawn makes itself; that route returning nothing is exactly
    the case that cut two worktrees off `dotfiles`."""
    from cockpit.lib.tickets import route_ticket_repos

    _set_config_key(cockpit_repo, "tickets", "trello")
    _set_repo_tickets(cockpit_repo, {"board": "Engineering"})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"board": "Platform"},
        }
    )
    cfg_path.write_text(json.dumps(data))

    with patch("cockpit.lib.trello.fetch_card_board", return_value=None):
        survivors = route_ticket_repos(_TRELLO_URL)

    # Both, not one: `_trello_narrow_repos` never narrows to zero, so an
    # inconclusive fetch leaves the caller's ambiguity path to run. One name
    # here would be a repo the spawn silently picked.
    assert sorted(survivors) == ["second", "testrepo"]
    assert len(survivors) != 1


@pytest.mark.covers("tickets.routing-survivors~1")
def test_route_ticket_repos_reports_every_survivor_of_an_ambiguity(
    cockpit_repo, tmp_path
):
    """The many-repos-one-team shape: both declare the same `tickets.keys` and
    neither declares a `tickets.project`, so the tiebreak returns them untouched.
    The caller offers these as a picker, so the names must survive the route
    rather than collapse into a bare "unroutable"."""
    from cockpit.lib.tickets import route_ticket_repos

    _set_config_key(cockpit_repo, "tickets", "linear")
    _set_repo_tickets(cockpit_repo, {"keys": ["PLAT"]})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(tmp_path / "second"),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"keys": ["PLAT"]},
        }
    )
    cfg_path.write_text(json.dumps(data))
    assert sorted(route_ticket_repos("PLAT-77")) == ["second", "testrepo"]


# ── per-repo / per-org provider gate ───────────────────────────────────────
#
# The fetch+rename prompt is gated on the provider resolved for the repo the
# spawn lands in (`repo_tickets`: repo → org → global), not on the global
# `tickets` block alone. Reading it globally made every ticket spawn into a repo
# whose provider lives on its own entry — or on a shared `orgs` block, the
# many-repos-one-team shape — come up on a bare branch with no ticket context.
# Every provider is gated through the same table, so each gets a case here.


def _set_org_tickets(
    cockpit_repo, block: dict, org: str = "acme", repo_name: str = "testrepo"
) -> None:
    """Declare `tickets` on an `orgs` block and point a repo at it — the
    provider is then reachable only through the org rung `load_config` merges in.
    """
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data.setdefault("orgs", {})[org] = {"tickets": block}
    for r in data["repos"]:
        if r["name"] == repo_name:
            r["org"] = org
    cfg_path.write_text(json.dumps(data))


def test_trello_prompt_seeded_when_provider_is_org_level(spawn_main, cockpit_repo):
    """The reported bug, end to end: Trello on an `orgs` block, nothing global."""
    _set_org_tickets(cockpit_repo, {"provider": "trello"})
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Trello MCP" in cmd
    assert _TRELLO_URL in cmd


def test_trello_prompt_seeded_when_provider_is_repo_level(spawn_main, cockpit_repo):
    _set_repo_tickets(cockpit_repo, {"provider": "trello"})
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Trello MCP" in cmd


def test_linear_prompt_seeded_when_provider_is_org_level(spawn_main, cockpit_repo):
    _set_org_tickets(cockpit_repo, {"provider": "linear"})
    code, _out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Linear MCP" in cmd
    assert "PE-1234" in cmd


def test_jira_prompt_seeded_when_provider_is_org_level(spawn_main, cockpit_repo):
    """Same mode as Linear (shared identifier shape) — the resolved provider is
    the only thing that picks Jira's prompt over Linear's."""
    _set_org_tickets(cockpit_repo, {"provider": "jira"})
    code, _out, _err = spawn_main(["PROJ-1234", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Jira" in cmd
    assert "Linear MCP" not in cmd


def test_gh_issue_prompt_seeded_when_provider_is_org_level(spawn_main, cockpit_repo):
    _set_org_tickets(cockpit_repo, {"provider": "github"})
    code, _out, _err = spawn_main(["i#42", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh issue view 42" in cmd


def test_repo_provider_overrides_a_conflicting_global_one(spawn_main, cockpit_repo):
    """A global `tickets: linear` must not seed Linear's prompt for a repo that
    tracks work in Trello — the repo rung wins, as it does everywhere else."""
    _set_config_key(cockpit_repo, "tickets", "linear")
    _set_repo_tickets(cockpit_repo, {"provider": "trello"})
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Trello MCP" in cmd


def test_provider_resolves_after_ticket_key_routing_not_from_cwd(
    spawn_main, cockpit_repo
):
    """The gate runs *after* routing. `PROJ-1` routes to `second` on its
    `tickets.keys`, so `second`'s provider (jira) picks the prompt — even though
    `testrepo`, the repo named first, is on linear. Resolving the provider before
    routing settles reads whichever repo the caller happened to be standing in.

    Both entries point at the fixture repo so the worktree really gets created;
    only the config entry the spawn selects is under test.
    """
    _set_repo_tickets(cockpit_repo, {"provider": "linear", "keys": ["PE"]})
    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"].append(
        {
            "name": "second",
            "path": str(cockpit_repo.repo),
            "branch_prefix": "khivi/",
            "default_base": "main",
            "tickets": {"provider": "jira", "keys": ["PROJ"]},
        }
    )
    cfg_path.write_text(json.dumps(data))

    code, _out, _err = spawn_main(["PROJ-1"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Jira" in cmd
    assert "Linear MCP" not in cmd


# ── plan-only fallback carries the source ──────────────────────────────────
#
# When no provider matches, the fetch prompt is skipped — but the ticket ref is
# the one thing cockpit can still hand over, and dropping it left a codename
# branch (`solar-viper`) with nothing to say where it came from.


def test_trello_card_without_provider_seeds_url_in_plan_only(spawn_main, cockpit_repo):
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Trello MCP" not in cmd
    assert "PLAN ONLY" in cmd
    assert _TRELLO_URL in cmd


def test_linear_key_without_provider_seeds_ref_in_plan_only(spawn_main, cockpit_repo):
    code, _out, _err = spawn_main(["PE-1234", "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "Linear MCP" not in cmd
    assert "PE-1234" in cmd


@pytest.mark.covers("spawn.plan-fallback~1")
def test_gh_issue_without_provider_seeds_ref_in_plan_only(spawn_main, cockpit_repo):
    """The URL form's ref keeps its repo (`o/r#42`), so the session can look the
    issue up without guessing which repo it belongs to. End-to-end version of
    `test_plan_only_prompt_forwards_source_into_source_block`: `main()`'s
    fallback dispatch (no `(mode, provider)` pair matches `gh-issue` with no
    ticket provider configured) reaches `_plan_only_prompt`'s `source=` slot."""
    code, _out, _err = spawn_main(
        ["https://github.com/o/r/issues/42", "--repo", "testrepo"]
    )
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh issue view" not in cmd
    assert "o/r#42" in cmd


def test_plan_only_source_rides_a_custom_plan_command(spawn_main, cockpit_repo):
    """`skills.plan` replaces the built-in prose, so the ticket ref has to ride
    the command seed's context block too — not just `plan_only.txt`."""
    _set_config_key(cockpit_repo, "skills", {"plan": "/my-plan"})
    code, _out, _err = spawn_main([_TRELLO_URL, "--repo", "testrepo"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "/my-plan" in cmd
    assert _TRELLO_URL in cmd


def test_plain_branch_spawn_has_no_source_block(spawn_main, cockpit_repo):
    """A non-ticket source seeds nothing new — the fallback only speaks up when
    there is a ticket it could not fetch."""
    code, _out, _err = spawn_main(["my-feature", "--repo", "testrepo", "--", "do it"])
    assert code == 0
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "**Source**" not in cmd


# ── --skill semantics ──────────────────────────────────────────────────────


def test_skill_requires_repo_or_cwd(spawn_main):
    code, _out, err = spawn_main(["--skill", "anything"])
    assert code == 1
    assert "--repo" in err and "--cwd" in err


def test_skill_with_repo_resolves_global_skill(spawn_main, tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    skill_dir = fake_home / ".claude" / "skills" / "myskill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# myskill\n")
    monkeypatch.setenv("HOME", str(fake_home))

    code, out, _err = spawn_main(["--skill", "myskill", "--repo", "testrepo"])
    assert code == 0
    assert "(no worktree)" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == "myskill"


def test_skill_with_cwd_uses_path_as_workspace_cwd(spawn_main, tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    skill_dir = fake_home / ".claude" / "skills" / "myskill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "skill.md").write_text("# myskill\n")
    monkeypatch.setenv("HOME", str(fake_home))
    target = tmp_path / "ws-dir"
    target.mkdir()

    code, out, _err = spawn_main(["--skill", "myskill", "--cwd", str(target)])
    assert code == 0
    assert "(no worktree)" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "cwd") == str(target)
    assert _cmux_kwarg(call, "name") == "myskill"


def test_skill_missing_errors(spawn_main, tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    code, _out, err = spawn_main(["--skill", "nope", "--repo", "testrepo"])
    assert code == 1
    assert "not found" in err


# ── --repo validation ──────────────────────────────────────────────────────


def test_unknown_repo_exits_one(spawn_main):
    code, _out, err = spawn_main(["--name", "foo", "--repo", "nonexistent"])
    assert code == 1
    assert "nonexistent" in err
    assert "no configured repo" in err


# ── --auto flag (keep-marker) ──────────────────────────────────────────────

_FAKE_PR = {
    "number": 9,
    "title": "fix the thing",
    "author": {"login": "khivi"},
    "url": "https://github.com/owner/repo/pull/9",
}


def test_context_separator_parses_into_addendum(monkeypatch):
    """A `-- <text>` separator (the shape `/cockpit:new <branch> -- text`
    produces) is joined into `claude_addendum`, not parsed as flags."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(sys, "argv", ["spawn.py", "feat", "--", "do", "thing", "X"])
    args = spawn.parse_args()
    assert args.claude_addendum == "do thing X"


# ── workspace path-fallback deduplication ────────────────────────────────────
#
# When the daemon auto-spawned a workspace for a worktree under a different
# slug, a name-only lookup misses it. The path-fallback in main() consults
# workspace_cwds() to catch the match and prevent a duplicate workspace.


def test_path_fallback_attaches_when_name_mismatches(
    spawn_main, monkeypatch, cockpit_repo, tmp_path
):
    """workspace_cwds() matches the worktree path even when workspace name differs.

    Simulates: daemon spawned `wt:1` pointing at the worktree directory before
    the user ran /cockpit:new with slug `my-slug`. Name lookup misses; path
    lookup catches it; spawn attaches (no new-workspace) and delivers prompt.
    """
    import cockpit.spawn as spawn

    wt_path = cockpit_repo.repo.parent / "path-fallback"
    wt_path.mkdir(exist_ok=True)

    monkeypatch.setattr(
        spawn,
        "resolve_worktree",
        lambda *a, **kw: (wt_path, "khivi/path-fallback", False),
    )
    # Name "my-slug" is not in ws_refs — name match misses.
    monkeypatch.setattr(spawn, "workspace_names", lambda: {"wt:1": "daemon-slug"})
    # Path match hits.
    monkeypatch.setattr(
        spawn, "workspace_cwds", lambda *, include_self=False: {"wt:1": wt_path}
    )

    code, _out, err = spawn_main(
        ["khivi/path-fallback", "--repo", "testrepo", "--", "do Y"]
    )
    assert code == 0
    # Must not create a second workspace.
    assert not any("new-workspace" in str(c) for c in spawn_main.cmux_calls)
    # Must deliver prompt into the existing workspace via send.
    sends = _send_calls(spawn_main.cmux_calls)
    assert sends, "expected cmux send on path-matched attach"
    assert sends[0][2] == "wt:1"
    assert "do Y" in sends[0][3]
    assert "queued prompt to existing workspace daemon-slug" in err


@pytest.mark.covers("spawn.name-match-at-worktree~1")
@pytest.mark.parametrize("same_worktree", [True, False])
def test_name_match_attaches_only_at_the_same_worktree(
    spawn_main, monkeypatch, cockpit_repo, same_worktree
):
    """A coworker's `fix-login` labels like the user's `khivi/fix-login`. A
    name hit whose workspace sits elsewhere must not receive this prompt."""
    import cockpit.spawn as spawn

    wt_path = cockpit_repo.repo.parent / "fix-login-2"
    wt_path.mkdir(exist_ok=True)
    mine = cockpit_repo.repo.parent / "fix-login"
    mine.mkdir(exist_ok=True)
    monkeypatch.setattr(
        spawn, "resolve_worktree", lambda *a, **kw: (wt_path, "fix-login", False)
    )
    monkeypatch.setattr(spawn, "workspace_names", lambda: {"ws:5": "fix-login"})
    at = wt_path if same_worktree else mine
    monkeypatch.setattr(
        spawn, "workspace_cwds", lambda *, include_self=False: {"ws:5": at}
    )
    code, _out, err = spawn_main(["fix-login", "--repo", "testrepo", "--", "do Y"])
    assert code == 0, err
    spawned = any("new-workspace" in str(c) for c in spawn_main.cmux_calls)
    sent_to_ws5 = any(c[2] == "ws:5" for c in _send_calls(spawn_main.cmux_calls))
    assert spawned is not same_worktree
    assert sent_to_ws5 is same_worktree


def test_path_fallback_deduplicates_cwd_spawn(spawn_main, monkeypatch, tmp_path):
    """--cwd pointing at an existing workspace's directory must attach, not spawn."""
    import cockpit.spawn as spawn

    target = tmp_path / "cwd-dedup"
    target.mkdir()

    monkeypatch.setattr(spawn, "workspace_names", lambda: {"ws:cwd": "cwd-dedup"})
    monkeypatch.setattr(
        spawn, "workspace_cwds", lambda *, include_self=False: {"ws:cwd": target}
    )

    code, _out, _err = spawn_main(["--cwd", str(target)])
    assert code == 0
    # Must not create a second workspace — path matched.
    assert not any("new-workspace" in str(c) for c in spawn_main.cmux_calls)


def test_path_fallback_exception_is_swallowed(spawn_main, monkeypatch, cockpit_repo):
    """If workspace_cwds() raises, the exception is silently caught and spawn
    falls through to creating a new workspace — no crash."""
    import cockpit.spawn as spawn

    wt_path = cockpit_repo.repo.parent / "cwds-error"
    wt_path.mkdir(exist_ok=True)

    monkeypatch.setattr(
        spawn,
        "resolve_worktree",
        lambda *a, **kw: (wt_path, "khivi/cwds-error", False),
    )
    monkeypatch.setattr(spawn, "workspace_names", lambda: {})
    monkeypatch.setattr(
        spawn,
        "workspace_cwds",
        lambda *, include_self=False: (_ for _ in ()).throw(RuntimeError("cmux down")),
    )

    code, _out, _err = spawn_main(["khivi/cwds-error", "--repo", "testrepo"])
    assert code == 0
    # Falls through to creating a new workspace.
    assert any("new-workspace" in str(c) for c in spawn_main.cmux_calls)


# ── gh-issue dispatch ───────────────────────────────────────────────────────
#
# A GitHub issue URL / `i#N` shorthand creates a worktree on `issue-<N>` and,
# under `tickets: github`, seeds a first-turn prompt instructing Claude to read
# the issue via `gh issue view` and rename the branch + workspace. Cockpit does
# NOT call the GitHub API for the prompt — only prompt + branch shape + gating.


def test_positional_gh_issue_creates_issue_branch(spawn_main):
    code, out, _err = spawn_main(["i#42", "--repo", "testrepo"])
    assert code == 0
    assert "on khivi/issue-42" in out
    call = spawn_main.cmux_calls[0]
    assert _cmux_kwarg(call, "name") == "issue-42"


def test_gh_issue_prompt_seeded_under_tickets_github(spawn_main, cockpit_repo):
    _set_config_key(cockpit_repo, "tickets", "github")
    spawn_main(["i#42", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh issue view 42" in cmd
    assert "GitHub issue #42" in cmd
    assert "PLAN ONLY" in cmd
    assert "Closes #42" in cmd  # instructs adding the closing-keyword footer


def test_gh_issue_url_prompt_includes_repo(spawn_main, cockpit_repo):
    _set_config_key(cockpit_repo, "tickets", "github")
    spawn_main(["https://github.com/o/r/issues/42", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh issue view 42 --repo o/r" in cmd
    assert "o/r#42" in cmd


def test_gh_issue_without_provider_seeds_plan_only(spawn_main, cockpit_repo):
    """tickets unset (default none) → branch still created, generic plan prompt,
    no `gh issue view` fetch instructions."""
    spawn_main(["i#42", "--repo", "testrepo"])
    cmd = _cmux_kwarg(spawn_main.cmux_calls[0], "command")
    assert "gh issue view" not in cmd
    assert "PLAN ONLY" in cmd  # is_gh_issue still seeds plan-only


def test_gh_issue_spawn_applies_start_label(spawn_main, cockpit_repo, monkeypatch):
    """With `tickets.start_label` set, spawning a worktree on an issue marks it
    'work started' via `gh issue edit --add-label` (best-effort)."""
    _set_config_key(
        cockpit_repo, "tickets", {"provider": "github", "start_label": "accepted"}
    )
    import cockpit.spawn as spawn

    calls: list[tuple[str, str]] = []

    def _record(ref, label, **kw):
        calls.append((ref, label))
        return True

    monkeypatch.setattr(spawn, "add_label", _record)
    spawn_main(["i#42", "--repo", "testrepo"])
    assert calls == [("#42", "accepted")]


def test_gh_issue_spawn_no_label_when_unset(spawn_main, cockpit_repo, monkeypatch):
    """No `start_label` → no GitHub write on spawn."""
    _set_config_key(cockpit_repo, "tickets", {"provider": "github"})
    import cockpit.spawn as spawn

    calls: list[tuple[str, str]] = []

    def _record(ref, label, **kw):
        calls.append((ref, label))
        return True

    monkeypatch.setattr(spawn, "add_label", _record)
    spawn_main(["i#42", "--repo", "testrepo"])
    assert calls == []


# ────────────────────────────────────────────────────────────────────────────
# _tickets_block — the repo's tracker identity, stated on the first turn
#
# The mapping from repo to tracker/team/board lives in cockpit's config, which
# is the one thing a session in a worktree cannot see. These pin that it is
# stated, that it comes off the `TicketProvider` rather than a provider-name
# branch, and that it stays absent where cockpit has no answer.
# ────────────────────────────────────────────────────────────────────────────


def _repo_entry(cockpit_repo) -> dict:
    import cockpit.lib.config as cockpit_config

    entry: dict = cockpit_config.load_config()["repos"][0]
    return entry


@pytest.mark.covers("prompts.ticket-identity~1")
def test_tickets_block_states_the_provider_and_its_scope(cockpit_repo):
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "tickets", {"provider": "linear", "keys": ["ACME"]})
    block = spawn._tickets_block(_repo_entry(cockpit_repo))
    assert "linear" in block
    assert "ACME" in block


@pytest.mark.covers("prompts.ticket-scope-derived~1")
def test_tickets_block_reads_the_scope_off_the_provider_not_a_keys_field(cockpit_repo):
    """Trello scopes by `board` where Linear scopes by `keys`, and this builder
    knows neither — `TicketProvider.inbox_scopes` does. A hardcoded `keys` read
    would silently state a scopeless Trello repo."""
    import cockpit.spawn as spawn

    _set_config_key(
        cockpit_repo, "tickets", {"provider": "trello", "board": "Platform"}
    )
    block = spawn._tickets_block(_repo_entry(cockpit_repo))
    assert "trello" in block
    assert "Platform" in block


@pytest.mark.covers("prompts.ticket-scope-derived~1")
def test_tickets_block_is_empty_without_a_provider(cockpit_repo):
    import cockpit.spawn as spawn

    assert spawn._tickets_block(_repo_entry(cockpit_repo)) == ""


@pytest.mark.covers("prompts.ticket-scope-derived~1")
def test_tickets_block_is_empty_for_an_undetermined_repo():
    """A `--cwd` spawn with no `--repo` determines no repo, and guessing one from
    the spawn process's cwd would state whichever repo the user was standing in
    — the same reason `sidebar_tag` is resolved per routed branch."""
    import cockpit.spawn as spawn

    assert spawn._tickets_block(None) == ""


@pytest.mark.covers("prompts.ticket-identity~1")
def test_tickets_block_names_no_credential_env_var(cockpit_repo):
    """`_bg_spawn_pr` strips every ticket credential from an auto-spawned
    session's env, so naming one here would be untrue exactly where it is read.
    The MCP connector carries its own auth."""
    import cockpit.spawn as spawn

    _set_config_key(
        cockpit_repo,
        "tickets",
        {"provider": "linear", "keys": ["ACME"], "token_env": "LINEAR_TEST_TOKEN"},
    )
    assert "LINEAR_TEST_TOKEN" not in spawn._tickets_block(_repo_entry(cockpit_repo))


def test_plan_only_prompt_carries_the_tickets_block(cockpit_repo):
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "tickets", {"provider": "linear", "keys": ["ACME"]})
    p = spawn._plan_only_prompt(
        "khivi/feature", None, repo_entry=_repo_entry(cockpit_repo)
    )
    assert "**Tickets**" in p
    assert "linear" in p
    assert "PLAN ONLY" in p  # the no-code gate still rides along


def test_plan_only_prompt_carries_the_tickets_block_under_a_plan_command(cockpit_repo):
    """A repo configuring `skills.plan` takes the command-seed shape instead of
    `plan_only.txt`, and must not lose the block with it."""
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "tickets", {"provider": "linear", "keys": ["ACME"]})
    p = spawn._plan_only_prompt(
        "khivi/feature",
        None,
        command="/plan-pr",
        repo_entry=_repo_entry(cockpit_repo),
    )
    assert p.startswith("/plan-pr")
    assert "**Tickets**" in p


def test_plan_only_prompt_omits_the_block_when_repo_entry_is_not_passed():
    """Every pre-existing caller omitted it; the prompt must stay byte-identical
    for them rather than growing an empty section."""
    import cockpit.spawn as spawn

    assert "**Tickets**" not in spawn._plan_only_prompt("khivi/feature", None)


@pytest.mark.covers("prompts.ticket-mcp-server~1")
def test_tickets_block_names_the_configured_mcp_server(cockpit_repo):
    """One Linear key opens one workspace, so an account spanning two orgs has a
    server per org — and which one this repo belongs to is a fact only cockpit's
    config holds."""
    import cockpit.spawn as spawn

    _set_config_key(
        cockpit_repo,
        "tickets",
        {"provider": "linear", "keys": ["ACME"], "mcp_server": "linear-acme"},
    )
    assert "`linear-acme` MCP server" in spawn._tickets_block(_repo_entry(cockpit_repo))


@pytest.mark.covers("prompts.ticket-mcp-server~1")
def test_tickets_block_falls_back_to_the_generic_connector(cockpit_repo):
    """Unset is the ordinary case — one workspace, or a claude.ai-managed
    connector, neither of which has a name to state."""
    import cockpit.spawn as spawn

    _set_config_key(cockpit_repo, "tickets", {"provider": "linear", "keys": ["ACME"]})
    block = spawn._tickets_block(_repo_entry(cockpit_repo))
    assert "MCP connector" in block
    assert "MCP server" not in block


@pytest.mark.covers("tickets.mcp-server-org~1")
def test_tickets_block_inherits_the_mcp_server_from_an_org_block(cockpit_repo):
    """The point of the field being a name: declared once on the org, every
    member repo resolves it through the ordinary per-field merge, the same rung
    `token_env` rides."""
    import json

    import cockpit.spawn as spawn

    cfg_path = cockpit_repo.cockpit_home / "config.json"
    data = json.loads(cfg_path.read_text())
    data["repos"][0]["org"] = "acme"
    data["orgs"] = {
        "acme": {
            "tickets": {
                "provider": "linear",
                "keys": ["ACME"],
                "mcp_server": "linear-acme",
            }
        }
    }
    cfg_path.write_text(json.dumps(data))
    assert "`linear-acme` MCP server" in spawn._tickets_block(_repo_entry(cockpit_repo))


# ── URL nwo hint routes to the configured repo ─────────────────────────────


def test_issue_url_nwo_routes_to_matching_repo(
    spawn_main, cockpit_repo, monkeypatch, tmp_path
):
    """A GitHub issue URL with no --repo spawns into the configured repo whose
    origin matches the URL's owner/name."""
    import cockpit.spawn as spawn

    asked: list[str] = []

    def fake_find(nwo, host=""):
        asked.append(nwo)
        return {"name": "testrepo", "path": str(cockpit_repo.repo)}

    monkeypatch.setattr(spawn, "find_repo_by_nwo", fake_find)
    monkeypatch.chdir(tmp_path)  # cwd discovery must not be what resolved it
    code, _out, err = spawn_main(["https://github.com/o/r/issues/42"])
    assert code == 0, err
    assert asked == ["o/r"]
    assert "no configured repo matches" not in err
    cwd = _cmux_kwarg(spawn_main.cmux_calls[0], "cwd")
    assert "issue-42" in cwd
    common = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    repo_common = subprocess.run(
        ["git", "-C", str(cockpit_repo.repo), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert (Path(cwd) / common).resolve() == (
        Path(cockpit_repo.repo) / repo_common
    ).resolve()


def test_issue_url_without_matching_repo_notes_and_falls_back_to_cwd(
    spawn_main, cockpit_repo, monkeypatch
):
    """No configured repo owns the URL's nwo: say so on stderr, then resolve the
    repo from the cwd as if no URL hint existed."""
    import cockpit.spawn as spawn

    monkeypatch.setattr(spawn, "find_repo_by_nwo", lambda nwo, host="": None)
    monkeypatch.chdir(cockpit_repo.repo)
    code, _out, err = spawn_main(["https://github.com/o/r/issues/42"])
    assert (
        "note: URL points to o/r but no configured repo matches; "
        "falling back to cwd-based discovery" in err
    )
    assert code == 0, err
    cwd = _cmux_kwarg(spawn_main.cmux_calls[0], "cwd")
    assert "issue-42" in cwd


def test_explicit_repo_wins_over_url_nwo_hint(spawn_main, cockpit_repo, monkeypatch):
    """--repo is authoritative: the nwo hint is not even looked up."""
    import cockpit.spawn as spawn

    def boom(nwo, host=""):
        raise AssertionError("find_repo_by_nwo must not be consulted")

    monkeypatch.setattr(spawn, "find_repo_by_nwo", boom)
    code, _out, err = spawn_main(
        ["https://github.com/o/r/issues/42", "--repo", "testrepo"]
    )
    assert code == 0, err
    assert "no configured repo matches" not in err
    assert spawn_main.cmux_calls


# ── background-spawn result marker ──────────────────────────────────────────


@pytest.fixture
def _no_gh_nwo(monkeypatch):
    import cockpit.spawn as spawn

    def boom(_dir):
        raise RuntimeError("no gh")

    monkeypatch.setattr(spawn, "repo_nwo", boom)


@pytest.mark.covers("spawn.failure-marker~1")
def test_failed_pr_spawn_writes_a_marker_and_a_later_success_clears_it(
    spawn_main, monkeypatch, cockpit_repo, tmp_path, _no_gh_nwo
):
    import cockpit.spawn as spawn
    from cockpit.lib import spawn_results

    def fail(*_a, **_kw):
        raise RuntimeError("could not fetch refs/pull/9/head")

    monkeypatch.setattr(spawn, "resolve_worktree", fail)
    code, _out, _err = spawn_main(["--pr", "9", "--repo", "testrepo"])
    assert code == 2
    [res] = spawn_results.iter_pending() or []
    assert (res.repo, res.pr, res.rc) == ("testrepo", 9, 2)
    assert "could not fetch" in res.error
    spawn_main(["--pr", "9", "--repo", "testrepo"])
    assert (spawn_results.iter_pending() or [])[0].failures == 2

    wt = tmp_path / "wt9"
    wt.mkdir()
    monkeypatch.setattr(
        spawn, "resolve_worktree", lambda *a, **kw: (wt, "khivi/pr-9", False)
    )
    code, _out, _err = spawn_main(["--pr", "9", "--repo", "testrepo"])
    assert code == 0
    assert spawn_results.iter_pending() == []


@pytest.mark.covers("spawn.failure-marker~1")
def test_unexpected_exception_is_recorded_and_reraised(
    monkeypatch, cockpit_repo, _no_gh_nwo
):
    import cockpit.spawn as spawn
    from cockpit.lib import spawn_results

    def boom(*_a, **_kw):
        raise KeyError("surprise")

    monkeypatch.setattr(spawn, "resolve_worktree", boom)
    with pytest.raises(KeyError):
        spawn.main(["--pr", "9", "--repo", "testrepo"])
    [res] = spawn_results.iter_pending() or []
    assert "KeyError" in res.error


@pytest.mark.covers("spawn.failure-marker~1")
def test_a_bare_sys_exit_counts_as_success(monkeypatch, cockpit_repo, _no_gh_nwo):
    import cockpit.spawn as spawn
    from cockpit.lib import spawn_results

    spawn_results.record_failure("testrepo", 9, 2, "earlier")

    def done(_args):
        sys.exit()

    monkeypatch.setattr(spawn, "_run", done)
    with pytest.raises(SystemExit):
        spawn.main(["--pr", "9", "--repo", "testrepo"])
    assert spawn_results.iter_pending() == []


@pytest.mark.covers("spawn.failure-marker~1")
def test_non_pr_spawn_writes_no_marker(spawn_main, _no_gh_nwo):
    from cockpit.lib import spawn_results

    code, _o, _e = spawn_main(["--name", "foo", "--repo", "nonexistent"])
    assert code == 1
    assert spawn_results.iter_pending() == []


# ── GitHub Enterprise URLs ─────────────────────────────────────────────────

_GHE_PR = "https://acme.ghe.com/Engineering/widgets/pull/121"


@pytest.mark.covers("spawn.ghe-url~1")
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (_GHE_PR, ("pr", "121", "Engineering/widgets")),
        ("https://x.ghe.com/O/r/issues/5", ("gh-issue", "5", "O/r")),
        ("https://x.ghe.com/O/r/actions/runs/12/job/34", ("actions", "12:34", "O/r")),
        ("https://git.corp.example/O/r/pull/3", ("pr", "3", "O/r")),
    ],
)
def test_ghe_urls_classify_like_github_com(url, expected):
    assert detect_source(url) == expected


@pytest.mark.parametrize(
    ("url", "mode"),
    [
        ("https://gitlab.com/g/p/-/merge_requests/4", "branch"),
        ("https://acme.atlassian.net/browse/PE-1", "linear"),
    ],
)
def test_non_github_shapes_are_not_github_sources(url, mode):
    assert detect_source(url)[0] == mode


@pytest.mark.covers("spawn.ghe-url~1")
def test_ghe_pr_url_routes_on_its_host(spawn_main, cockpit_repo, monkeypatch, tmp_path):
    import cockpit.spawn as spawn

    asked: list = []

    def fake_find(nwo, host=""):
        asked.append((nwo, host))
        return {"name": "testrepo", "path": str(cockpit_repo.repo)}

    monkeypatch.setattr(spawn, "find_repo_by_nwo", fake_find)
    monkeypatch.chdir(tmp_path)
    spawn_main([_GHE_PR])
    assert asked == [("Engineering/widgets", "acme.ghe.com")]


@pytest.mark.covers("spawn.ghe-url~1")
@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://x.ghe.com/owner/repo/actions/runs/12345", "x.ghe.com"),
        ("https://github.com/owner/repo/actions/runs/12345", ""),
        ("https://www.github.com/owner/repo/actions/runs/12345", ""),
    ],
)
def test_actions_run_fetch_states_the_url_host(spawn_main, monkeypatch, url, host):
    import cockpit.spawn as spawn

    seen: dict = {}

    def fake_fetch(run_id, *a, **kw):
        seen.update(kw)
        return _actions_run_info()

    monkeypatch.setattr(spawn, "fetch_run_info", fake_fetch)
    code, _out, err = spawn_main([url, "--repo", "testrepo"])
    assert code == 0, err
    assert seen == {"nwo": "owner/repo", "host": host}


# ── result file for a TUI-launched spawn ───────────────────────────────────


@pytest.mark.covers("spawn.tui-failure~1")
def test_failed_spawn_writes_its_error_to_the_result_file(
    monkeypatch, cockpit_repo, tmp_path
):
    import cockpit.spawn as spawn
    from cockpit.lib import spawn_results

    result = tmp_path / "result.txt"
    monkeypatch.setenv(spawn_results.SPAWN_RESULT_ENV, str(result))
    assert spawn.main(["some-branch", "--repo", "no-such-repo"]) == 1
    assert "no-such-repo" in result.read_text()
    assert spawn_results.iter_pending() == []  # no --pr, no marker


def test_succeeded_spawn_leaves_the_result_file_empty(
    spawn_main, monkeypatch, tmp_path
):
    from cockpit.lib import spawn_results

    result = tmp_path / "result.txt"
    result.write_text("")
    monkeypatch.setenv(spawn_results.SPAWN_RESULT_ENV, str(result))
    code, _out, err = spawn_main(["fresh-branch", "--repo", "testrepo"])
    assert code == 0, err
    assert result.read_text() == ""


@pytest.mark.covers("spawn.seed-undelivered~1")
def test_undelivered_task_body_exits_nonzero(spawn_main, monkeypatch, cockpit_repo):
    import cockpit.spawn as spawn
    from cockpit.lib.cmux import Launch

    monkeypatch.setattr(
        spawn, "split_for_launch", lambda *_a, **_k: Launch(None, ["body"])
    )
    monkeypatch.setattr(spawn, "launch_deliver_id", lambda *_a: None)
    monkeypatch.setattr(spawn, "deliver_followup", lambda *_a, **_k: False)
    code, _out, err = spawn_main(
        ["--repo", "testrepo", "--branch", "khivi/undelivered"]
    )
    assert code == 1
    assert "task not delivered" in err


def test_unknown_repo_msg_with_no_repos_configured_points_at_auto_register(
    monkeypatch,
):
    import cockpit.spawn as spawn_mod

    monkeypatch.setattr(spawn_mod, "load_config", lambda: {"repos": []})
    msg = spawn_mod._unknown_repo_msg("x")
    assert "no repos are configured" in msg
    assert "Configured:" not in msg


def test_unknown_repo_msg_caps_the_listed_repos_at_ten(monkeypatch):
    import cockpit.spawn as spawn_mod

    repos = [{"name": f"r{i}"} for i in range(12)]
    monkeypatch.setattr(spawn_mod, "load_config", lambda: {"repos": repos})
    msg = spawn_mod._unknown_repo_msg("x")
    assert "Configured: r0, r1" in msg
    assert "r9 (+2 more)." in msg
    assert "r10" not in msg
