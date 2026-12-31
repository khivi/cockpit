"""Behavior tests for the per-repo reconcile cycle, written from the spec bullets."""

import subprocess
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

import cockpit.orchestrators.cycle as cycle
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.teardown_types import TeardownRequest

HOST = "ghe.example.com"


def _pr(number=1, branch="feat", author="me", mine=True, head="h1", state="OPEN", **kw):
    return PR(
        number=number, title="t", branch=branch, url="u", author=author,
        is_draft=False, review_decision="", mergeable="MERGEABLE", ci="",
        unaddressed=0, total_from_others=0, state=state, head_oid=head, mine=mine, **kw,
    )  # fmt: skip


def _ctx(tmp_path, **kw):
    base = {
        "cfg": {}, "repo_path": tmp_path, "owner": "o", "name": "r", "self_user": "me", "wts": [],
        "prs": [], "tracked": {}, "names": {}, "cwds": {}, "merged_branches": {},
        "merged_branches_deep": {}, "pill_state": {}, "dry": False, "headless": False,
    }  # fmt: skip
    base.update(kw)
    return cycle.RepoCycle(**base)


def _prepare(tmp_path, *, wts=(), merged=None, prs=None, host=HOST, entry=None, **kw):
    """Run _prepare_cycle with every network/git collaborator stubbed."""
    repo = tmp_path / "r"
    repo.mkdir(exist_ok=True)
    mocks = {}
    with ExitStack() as st:

        def p(name, **k):
            mocks[name] = st.enter_context(patch.object(cycle, name, **k))

        p("worktrees", return_value=list(wts))
        if "list_relevant_prs" in kw:
            p("list_relevant_prs", **kw["list_relevant_prs"])
        else:
            p("list_relevant_prs", return_value=prs or [])
        p("fetch_merged_branches", return_value=merged or {})
        p("repo_identity", return_value=("o", "r", host))
        p("self_user_for_host", return_value="hostme")
        p("origin_head_branch", return_value="main")
        p("prune_worktrees")
        ctx = cycle._prepare_cycle(
            entry or {"path": str(repo), "name": "o/r"}, "me",
            cfg={}, pr_cache={}, pill_state={}, dry=False,
        )  # fmt: skip
    return ctx, mocks


# ---------------------------------------------------------------- prepare


@pytest.mark.covers("cycle.prepare.missing-path~1")
def test_missing_repo_path_is_skipped_and_marks_folds_partial(tmp_path):
    # Every downstream collaborator is stubbed, so only the path check decides.
    present, m_present = _prepare(tmp_path)
    assert (
        present is not None
    )  # control: the same stubs yield a ctx for an existing path
    gone = tmp_path / "gone"
    entry = {"path": str(gone), "name": "o/gone"}
    with ExitStack() as st:
        m = {
            n: st.enter_context(patch.object(cycle, n, **k))
            for n, k in cast(
                "dict[str, dict[str, Any]]",
                {
                    "worktrees": {"return_value": []},
                    "list_relevant_prs": {"return_value": []},
                    "fetch_merged_branches": {"return_value": {}},
                    "repo_identity": {"return_value": ("o", "gone", HOST)},
                    "self_user_for_host": {"return_value": "me"},
                    "origin_head_branch": {"return_value": "main"},
                    "prune_worktrees": {},
                },
            ).items()
        }
        ctx = cycle._prepare_cycle(
            entry, "me", cfg={}, pr_cache={}, pill_state={}, dry=False
        )
        folds = cycle.ReviewFolds()
        cycle.cycle_repo(
            entry, "me", dry=False, pr_cache={}, pill_state={}, cfg={}, folds=folds
        )
    assert ctx is None
    assert folds.partial is True
    m["worktrees"].assert_not_called()
    m["list_relevant_prs"].assert_not_called()


@pytest.mark.covers("cycle.prepare.host-login~1")
def test_enterprise_host_login_judges_authorship(tmp_path):
    ctx, m = _prepare(tmp_path)
    m["self_user_for_host"].assert_called_with(HOST)
    assert ctx.host == HOST
    assert ctx.self_user == "hostme"
    assert m["list_relevant_prs"].call_args.args[2] == "hostme"
    assert m["list_relevant_prs"].call_args.kwargs["host"] == HOST


@pytest.mark.covers("cycle.prepare.fetch-failure-skips~1")
@pytest.mark.parametrize("failure", [{"side_effect": RuntimeError("boom")}])
def test_failed_pr_fetch_skips_repo_and_marks_partial(tmp_path, failure):
    repo = tmp_path / "r"
    repo.mkdir()
    entry = {"path": str(repo), "name": "o/r"}
    ctx, _ = _prepare(tmp_path, list_relevant_prs=failure, entry=entry)
    assert ctx is None
    folds = cycle.ReviewFolds()
    with ExitStack() as st:
        st.enter_context(patch.object(cycle, "worktrees", return_value=[]))
        st.enter_context(patch.object(cycle, "list_relevant_prs", **failure))
        st.enter_context(patch.object(cycle, "fetch_merged_branches", return_value={}))
        st.enter_context(
            patch.object(cycle, "repo_identity", return_value=("o", "r", HOST))
        )
        st.enter_context(patch.object(cycle, "self_user_for_host", return_value="me"))
        st.enter_context(patch.object(cycle, "origin_head_branch", return_value="main"))
        st.enter_context(patch.object(cycle, "prune_worktrees"))
        cycle.cycle_repo(
            entry, "me", dry=False, pr_cache={}, pill_state={}, cfg={}, folds=folds
        )
    assert folds.partial is True


@pytest.mark.covers("cycle.prepare.merged-states-refresh~1")
def test_branch_with_merged_pr_is_fetched_in_new_state(tmp_path):
    wt = Worktree(path=tmp_path / "wt", branch="feat")
    merged = _pr(number=7, branch="feat", state="MERGED")
    _, m = _prepare(tmp_path, wts=[wt], merged={"feat": "abc"}, prs=[merged])
    args = m["list_relevant_prs"].call_args
    assert "feat" in args.args[3]


# ---------------------------------------------------------------- tiers / dry

STEPS = [
    "_write_pr_caches", "_dedupe_workspaces", "_refresh_tracked_pills", "_print_tracked_summary",
    "_handle_orphans_and_close_stale", "_spawn_missing_workspaces", "_run_repo_skills",
    "_apply_repo_colors", "_reconcile_sidebar_groups", "_maybe_autoclose", "_reap_branch_refs",
    "_transition_merged_tickets", "_update_stale_branches", "_collect_ticket_inbox",
    "ff_default_branch_worktrees", "log_ff_advances", "_refresh_base_distance",
]  # fmt: skip


def _run_repo(tmp_path, *, headless, workspaces, dry=False):
    ctx = _ctx(tmp_path, headless=headless, dry=dry)
    mocks = {}
    with ExitStack() as st:
        for n in STEPS:
            mocks[n] = st.enter_context(patch.object(cycle, n))
        mocks["_dedupe_workspaces"].return_value = set()
        mocks["_refresh_tracked_pills"].return_value = (True, [], [])
        mocks["ff_default_branch_worktrees"].return_value = []
        mocks["_refresh_base_distance"].return_value = {}
        st.enter_context(patch.object(cycle, "_prepare_cycle", return_value=ctx))
        st.enter_context(
            patch.object(cycle, "has_workspace_backend", return_value=workspaces)
        )
        cycle.cycle_repo(
            {"path": str(tmp_path), "name": "o/r"}, "me", dry=dry, pr_cache={}, pill_state={}, cfg={},
        )  # fmt: skip
    return mocks


CMUX_ONLY = [
    "_dedupe_workspaces",
    "_refresh_tracked_pills",
    "_apply_repo_colors",
    "_reconcile_sidebar_groups",
]
WORKSPACE_ONLY = ["_spawn_missing_workspaces", "_run_repo_skills"]


@pytest.mark.covers("cycle.tiers.headless-skips-cmux~1")
def test_headless_backend_writes_no_pills_colors_groups_or_dedupe(tmp_path):
    full = _run_repo(tmp_path, headless=False, workspaces=True)
    for n in CMUX_ONLY:
        assert full[n].called, n
    headless = _run_repo(tmp_path, headless=True, workspaces=True)
    for n in CMUX_ONLY:
        headless[n].assert_not_called()


@pytest.mark.covers("cycle.tiers.spawn-needs-workspaces~1")
def test_backend_none_spawns_nothing_and_runs_no_skills(tmp_path):
    with_ws = _run_repo(tmp_path, headless=True, workspaces=True)
    for n in WORKSPACE_ONLY:
        assert with_ws[n].called, n
    without = _run_repo(tmp_path, headless=True, workspaces=False)
    for n in WORKSPACE_ONLY:
        without[n].assert_not_called()


LIFECYCLE = [
    "_maybe_autoclose",
    "_reap_branch_refs",
    "ff_default_branch_worktrees",
    "_transition_merged_tickets",
]


@pytest.mark.covers("cycle.tiers.lifecycle-every-backend~1")
@pytest.mark.parametrize(
    "headless,workspaces", [(False, True), (True, True), (True, False)]
)
def test_lifecycle_runs_on_every_backend(tmp_path, headless, workspaces):
    mocks = _run_repo(tmp_path, headless=headless, workspaces=workspaces)
    for n in LIFECYCLE:
        assert mocks[n].called, n


# ---------------------------------------------------------------- cache


def _tracked_ctx(tmp_path, pr, dry=False):
    wt = Worktree(path=tmp_path / "wt", branch=pr.branch)
    wt.path.mkdir(exist_ok=True)
    return _ctx(
        tmp_path, prs=[pr], wts=[wt], dry=dry,
        tracked={"workspace:1": (pr, wt)}, names={"workspace:1": "wt"}, cwds={"workspace:1": wt.path},
    )  # fmt: skip


@pytest.mark.covers("cycle.cache.dry-writes-nothing~1")
def test_dry_cycle_writes_no_cache(tmp_path):
    for dry, expected in ((False, True), (True, False)):
        ctx = _tracked_ctx(tmp_path, _pr(), dry=dry)
        with patch.object(cycle, "write_pr_cache", return_value={}) as w:
            cycle._write_pr_caches(ctx)
        assert w.called is expected, dry


@pytest.mark.covers("cycle.cache.dry-writes-nothing~1")
def test_dry_cycle_closes_no_duplicate_workspace(tmp_path):
    results = {}
    for dry in (False, True):
        pr = _pr()
        wt = Worktree(path=tmp_path / "wt", branch="feat")
        wt.path.mkdir(exist_ok=True)
        ctx = _ctx(
            tmp_path, prs=[pr], wts=[wt], dry=dry,
            tracked={"workspace:1": (pr, wt), "workspace:2": (pr, wt)},
            names={"workspace:1": "wt", "workspace:2": "wt"},
            cwds={"workspace:1": wt.path, "workspace:2": wt.path},
        )  # fmt: skip
        with patch.object(cycle, "cmux_close_workspace_best_effort") as close:
            cycle._dedupe_workspaces(ctx)
        results[dry] = close.called
    assert results == {False: True, True: False}


@pytest.mark.covers("cycle.cache.dry-writes-nothing~1")
def test_dry_drain_keeps_every_queued_close(tmp_path):
    req = TeardownRequest(ref="workspace:9", name="wt")
    pending = [(tmp_path / "a.json", req), (tmp_path / "b.json", req)]
    with (
        patch.object(cycle.daemon_signal, "iter_pending", return_value=pending),
        patch.object(cycle.daemon_signal, "pop") as pop,
        patch.object(cycle.daemon_signal, "record_result"),
        patch.object(cycle, "teardown", return_value=(True, [])),
    ):
        cycle._drain_close_requests(False)
        assert pop.call_count == 2  # control: a live drain consumes the queue
        pop.reset_mock()
        cycle._drain_close_requests(True)
    pop.assert_not_called()


@pytest.mark.covers("cycle.cache.other-author~1")
def test_snapshot_names_coworker_author_but_not_mine(tmp_path):
    seen = {}
    for label, pr in (
        ("theirs", _pr(author="alice", mine=False)),
        ("mine", _pr(author="me", mine=True)),
    ):
        ctx = _tracked_ctx(tmp_path, pr)
        with patch.object(cycle, "write_pr_cache", return_value={}) as w:
            cycle._write_pr_caches(ctx)
        assert w.call_count == 1
        seen[label] = w.call_args.kwargs.get("other_author", "")
    assert seen == {"theirs": "alice", "mine": ""}


# ---------------------------------------------------------------- base distance


def _fetch_ok():
    return MagicMock(return_value=SimpleNamespace(returncode=0, stdout="", stderr=""))


def _distance(tmp_path, wts, default, pr_bases=None, fetch=None, behind=7):
    fetch = fetch or _fetch_ok()
    with (
        patch.object(cycle, "fetch", fetch),
        patch.object(cycle, "behind_of_base", return_value=behind) as b,
    ):
        out = cycle._refresh_base_distance(tmp_path, wts, default, pr_bases=pr_bases)
    return out, fetch, b


def _wts(tmp_path, n):
    return [Worktree(path=tmp_path / f"w{i}", branch=f"b{i}") for i in range(n)]


@pytest.mark.covers("cycle.base.fetch-once~1")
def test_base_fetched_once_for_many_worktrees(tmp_path):
    wts = _wts(tmp_path, 3)
    out, fetch, _ = _distance(tmp_path, wts, "main")
    assert fetch.call_count == 1
    assert all(_val(out, w) == 7 for w in wts)


@pytest.mark.covers("cycle.base.fetch-once~1")
def test_each_distinct_base_fetched_once(tmp_path):
    wts = _wts(tmp_path, 4)
    bases = {"b0": "main", "b1": "main", "b2": "dev", "b3": "dev"}
    _, fetch, _ = _distance(tmp_path, wts, "main", pr_bases=bases)
    assert fetch.call_count == 2


def _val(out, wt):
    return out.get(wt.branch)


def _written_distances(tmp_path, wts, prs, default, fetch):
    ctx = _ctx(tmp_path, wts=wts, prs=prs, default_branch=default)
    for w in wts:
        w.path.mkdir(exist_ok=True)
    with (
        patch.object(cycle, "fetch", fetch),
        patch.object(cycle, "behind_of_base", return_value=7),
        patch.object(cycle, "write_base_distance") as writer,
    ):
        cycle._write_pr_caches(ctx)
    return {Path(c.args[0]).name: c.args[1] for c in writer.call_args_list}


@pytest.mark.covers("cycle.base.failure-invalidates~1")
def test_failed_base_fetch_writes_unknown_and_other_bases_still_measure(tmp_path):
    wts = _wts(tmp_path, 2)
    prs = [
        _pr(number=1, branch="b0", base="main"),
        _pr(number=2, branch="b1", base="dev"),
    ]

    def fetch(repo, *args):
        return SimpleNamespace(
            returncode=1 if "dev" in args else 0, stdout="", stderr=""
        )

    written = _written_distances(
        tmp_path, wts, prs, "main", MagicMock(side_effect=fetch)
    )
    assert written == {"w0": 7, "w1": -1}


@pytest.mark.covers("cycle.base.failure-invalidates~1")
def test_no_base_at_all_writes_unknown(tmp_path):
    wts = _wts(tmp_path, 2)
    written = _written_distances(tmp_path, wts, [], None, _fetch_ok())
    assert written == {"w0": -1, "w1": -1}
    # control: with a default base the same worktrees measure
    assert _written_distances(tmp_path, wts, [], "main", _fetch_ok()) == {
        "w0": 7,
        "w1": 7,
    }


# ---------------------------------------------------------------- update / autoclose / close / orphan


def _update_once(ctx, pr, result=(True, ""), skip=""):
    with (
        patch.object(cycle, "_update_branch_candidates", return_value=[(pr, None)]),
        patch.object(cycle, "update_pull_request_branch", return_value=result) as upd,
        patch.object(cycle, "branch_dismisses_stale_reviews", return_value=False),
        patch.object(PR, "update_branch_skip_reason", return_value=skip),
        patch.object(cycle, "_sync_updated_worktree"),
    ):
        cycle._update_stale_branches(ctx)
    return upd.call_count


def _behind_pr(head):
    return _pr(head=head, node_id="N", can_update_branch=True, merge_state="BEHIND")


@pytest.mark.covers("cycle.update.once-per-head~1")
@pytest.mark.parametrize(
    "result,retried",
    [((True, ""), False), ((False, "x"), True)],
    ids=["success-not-retried", "failure-retried"],
)
def test_update_attempt_per_head(tmp_path, result, retried):
    ctx = _ctx(tmp_path, pill_state={}, cfg={"update_stale_branches": True})
    pr = _behind_pr(f"head-{retried}")
    first = _update_once(ctx, pr, result)
    second = _update_once(ctx, pr, result)
    third = _update_once(ctx, _behind_pr(f"new-head-{retried}"), result)
    assert first == 1
    assert second == (1 if retried else 0)
    assert third == 1


@pytest.mark.covers("cycle.update.once-per-head~1")
def test_skipped_head_is_reported_once_and_new_head_reported_again(tmp_path, capsys):
    ctx = _ctx(tmp_path, pill_state={}, cfg={"update_stale_branches": True})
    reason = "dismisses stale reviews"

    def cycle_out(pr):
        _update_once(ctx, pr, skip=reason)
        return capsys.readouterr().out.count(reason)

    pr = _behind_pr("skip-head")
    assert cycle_out(pr) == 1
    assert cycle_out(pr) == 0
    assert cycle_out(_behind_pr("skip-head-2")) == 1


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    ).stdout.strip()  # fmt: skip


def _real_worktree(tmp_path):
    """A real repo with a clean worktree on `feat`; returns (repo, wt, head_sha)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "f").write_text("a")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    wt_path = tmp_path / "wt"
    _git(repo, "worktree", "add", "-b", "feat", str(wt_path))
    (wt_path / "g").write_text("b")
    _git(wt_path, "add", "g")
    _git(wt_path, "commit", "-m", "work")
    wt = next(w for w in cycle_worktrees(repo) if w.branch == "feat")
    return repo, wt, _git(wt_path, "rev-parse", "HEAD")


def cycle_worktrees(repo):
    return cycle.worktrees(repo)


def _autoclose(tmp_path, merged_sha, prs):
    repo, wt, head = _real_worktree(tmp_path)
    merged = {"feat": head} if merged_sha else {}
    with patch.object(cycle, "_teardown_worktree") as td:
        cycle._maybe_autoclose(repo, "o/r", [wt], merged, {}, prs=prs(head), dry=False)
    return td.called


@pytest.mark.covers("cycle.autoclose.merged-only~1")
def test_autoclose_tears_down_merged_clean_worktree(tmp_path):
    assert (
        _autoclose(
            tmp_path,
            True,
            lambda h: [
                _pr(branch="feat", state="MERGED", merged_at="2026-01-01", head=h)
            ],
        )
        is True
    )


@pytest.mark.covers("cycle.autoclose.merged-only~1")
@pytest.mark.parametrize(
    "state", ["OPEN", "CLOSED", None], ids=["open-pr", "closed-pr", "no-pr"]
)
def test_autoclose_keeps_worktree_without_merged_pr(tmp_path, state):
    prs = (
        (lambda h: [_pr(branch="feat", state=state, head=h)])
        if state
        else (lambda h: [])
    )
    assert _autoclose(tmp_path, False, prs) is False


@pytest.mark.covers("cycle.close.refused-dropped~1")
def test_refused_close_logs_blockers_records_verdict_and_drops(
    tmp_path, capsys, caplog
):
    req = TeardownRequest(ref="workspace:9", name="wt")
    path = tmp_path / "a.json"
    with (
        patch.object(cycle.daemon_signal, "iter_pending", return_value=[(path, req)]),
        patch.object(cycle.daemon_signal, "pop") as pop,
        patch.object(cycle.daemon_signal, "record_result") as rec,
        patch.object(
            cycle, "teardown", return_value=(False, ["dirty-tree-blocker"])
        ) as td,
    ):
        cycle._drain_close_requests(False)
    td.assert_called_once()
    rec.assert_called_once()
    assert rec.call_args.args == (req,) or rec.call_args.args[0] == req
    assert rec.call_args.kwargs == {"ok": False, "blockers": ["dirty-tree-blocker"]}
    pop.assert_called_once_with(path)
    out = capsys.readouterr()
    assert "dirty-tree-blocker" in out.out + out.err + caplog.text


def _cycle_all(cfg, tmp_path, *, cmux_backend, **kw):
    with ExitStack() as st:
        repo = st.enter_context(patch.object(cycle, "cycle_repo"))
        orphans = st.enter_context(patch.object(cycle, "_reap_workspace_orphans"))
        folds = st.enter_context(patch.object(cycle, "_reconcile_review_groups"))
        st.enter_context(patch.object(cycle, "_drain_close_requests"))
        st.enter_context(
            patch.object(cycle, "close_gone_cwd_workspaces", return_value=[])
        )
        st.enter_context(patch.object(cycle, "is_cmux", return_value=cmux_backend))
        st.enter_context(
            patch.object(cycle, "has_workspace_backend", return_value=cmux_backend)
        )
        cycle.cycle_all(cfg, "me", dry=False, pr_cache={}, pill_state={}, **kw)
    return repo, orphans, folds


@pytest.mark.covers("cycle.orphan.full-cmux-only~1")
def test_orphan_reap_and_review_folds_run_only_on_full_cmux_cycle(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    cfg = {"repos": [{"path": str(repo), "name": "o/r"}]}
    _, orphans, folds = _cycle_all(cfg, tmp_path, cmux_backend=True)
    assert orphans.called and folds.called  # control: the full cmux cycle does both
    for kwargs, backend in (
        ({"only_repo": str(repo)}, True),
        ({}, False),
        ({"only_repo": str(repo)}, False),
    ):
        repo_mock, orphans, folds = _cycle_all(
            cfg, tmp_path, cmux_backend=backend, **kwargs
        )
        assert repo_mock.call_count == 1  # the repo still reconciles
        orphans.assert_not_called()
        folds.assert_not_called()


@pytest.mark.covers("cycle.prepare.merged-states-refresh~1")
def test_prepare_hands_pr_cache_through_and_carries_merged_state(tmp_path):
    # The cache refresh itself lives in list_relevant_prs; with it stubbed, the
    # cycle's own part is to pass the live cache object and keep the MERGED PR.
    wt = Worktree(path=tmp_path / "wt", branch="feat")
    cache = {5: (_pr(number=5, branch="feat"), "t0")}
    merged = _pr(number=5, branch="feat", state="MERGED", merged_at="2026-01-01")
    repo = tmp_path / "r"
    repo.mkdir()
    with ExitStack() as st:
        lrp = st.enter_context(
            patch.object(cycle, "list_relevant_prs", return_value=[merged])
        )
        st.enter_context(patch.object(cycle, "worktrees", return_value=[wt]))
        st.enter_context(
            patch.object(cycle, "fetch_merged_branches", return_value={"feat": "abc"})
        )
        st.enter_context(
            patch.object(cycle, "repo_identity", return_value=("o", "r", HOST))
        )
        st.enter_context(patch.object(cycle, "self_user_for_host", return_value="me"))
        st.enter_context(patch.object(cycle, "origin_head_branch", return_value="main"))
        st.enter_context(patch.object(cycle, "prune_worktrees"))
        ctx = cycle._prepare_cycle(
            {"path": str(repo), "name": "o/r"}, "me", cfg={}, pr_cache=cache, pill_state={}, dry=False,
        )  # fmt: skip
    assert ctx is not None
    assert lrp.call_args.kwargs["cache"] is cache
    assert [p.state for p in ctx.prs] == ["MERGED"]
    assert ctx.merged_branches == {"feat": "abc"}
