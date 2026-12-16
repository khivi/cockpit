"""Migrated cache tests: PR flat cells, reused branches, snooze restamp, worktree cost."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

ROOT_TMP = tempfile.mkdtemp(prefix="b2cache-")
os.environ["COCKPIT_HOME"] = str(Path(ROOT_TMP) / "home")
os.environ["HOME"] = str(Path(ROOT_TMP) / "userhome")

import pytest  # noqa: E402

import cockpit.lib.cache as cache_mod  # noqa: E402
from cockpit.lib.gh import PR  # noqa: E402
from cockpit.lib.git import Worktree  # noqa: E402
from cockpit.lib.nudges import NudgePref  # noqa: E402


def mk_pr(**overrides) -> PR:
    base: dict = {
        "number": 1,
        "title": "t",
        "branch": "khivi/feature",
        "url": "https://example/pr/1",
        "author": "khivi",
        "is_draft": False,
        "review_decision": "REVIEW_REQUIRED",
        "mergeable": "MERGEABLE",
        "ci": "passed",
        "unaddressed": 0,
        "total_from_others": 0,
        "state": "OPEN",
        "updated_at": "",
    }
    base.update(overrides)
    return PR(**base)


@pytest.fixture
def env(tmp_path):
    tmp = tempfile.gettempdir()
    assert str(cache_mod.CACHE_DIR).startswith(tmp)
    assert str(cache_mod.CLAUDE_PROJECTS_DIR).startswith(tmp)
    cache_mod.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_mod.FLAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    wt = tmp_path / "wt"
    wt.mkdir()
    # unique repo/branch per test so shared dirs never collide
    tag = tmp_path.name.replace("_", "-")
    return wt, f"repo-{tag}", f"khivi/{tag}"


def cell(stem, wt):
    return cache_mod.cwd_cache(stem, wt).read_text()


def snap(repo, wt, branch, number, **kw):
    reused = kw.pop("reused_branch", False)
    pref = kw.pop("pref", None)
    cache_mod.write_pr_cache(
        repo,
        mk_pr(number=number, branch=branch, **kw),
        Worktree(path=wt, branch=branch),
        pref,
        reused_branch=reused,
    )


def test_refresh_pr_data_blanks_reused_branch(env):
    wt, repo, br = env
    snap(repo, wt, br, 86, state="MERGED", reused_branch=True)
    cache_mod.refresh_pr_data(wt, br)
    assert cell("pr-state", wt) == ""
    assert cell("pr-num", wt) == ""


def test_refresh_pr_data_publishes_live_snapshot(env):
    wt, repo, br = env
    snap(repo, wt, br, 12, title="Hello")
    cache_mod.refresh_pr_data(wt, br)
    assert cell("pr-num", wt) == "12"
    assert cell("pr-title", wt) == "Hello"


def test_refresh_pr_checks_blanks_reused_branch(env):
    wt, repo, br = env
    snap(repo, wt, br, 86, state="MERGED", ci="failed:1", reused_branch=True)
    cache_mod.refresh_pr_checks(wt, br)
    assert cell("pr-checks", wt) == ""


def test_refresh_pr_checks_publishes_glyph_when_not_reused(env):
    wt, repo, br = env
    snap(repo, wt, br, 86, ci="failed:1")
    cache_mod.refresh_pr_checks(wt, br)
    assert cell("pr-checks", wt) == "✗"


def test_republish_blanks_reused_branch(env):
    wt, repo, br = env
    snap(repo, wt, br, 86, state="MERGED", reused_branch=True)
    cache_mod.republish_pr_caches_from_disk({})
    assert cell("pr-num", wt) == ""
    assert cell("pr-state", wt) == ""


def test_republish_open_pr_wins_over_reused_merged_sibling(env):
    wt, repo, br = env
    snap(repo, wt, br, 86, state="MERGED", reused_branch=True)
    snap(repo, wt, br, 99, state="OPEN", review_decision="APPROVED")
    cache_mod.republish_pr_caches_from_disk({})
    assert cell("pr-num", wt) == "99"
    assert cell("pr-state", wt) == "APPROVED"


def test_write_worktree_pr_cache_writes_base_and_default_empty(env):
    wt, _, _ = env
    kw = dict(state="OPEN", is_draft=False, review_decision="", number=5, title="")
    cache_mod.write_worktree_pr_cache(wt, base="khivi/root", **kw)
    assert cell("pr-base", wt) == "khivi/root"
    cache_mod.write_worktree_pr_cache(wt, **kw)
    assert cell("pr-base", wt) == ""


def test_write_worktree_pr_cache_writes_and_clears_snoozed_cell(env):
    wt, _, _ = env
    kw = dict(state="OPEN", is_draft=False, review_decision="", number=1, title="t")
    cache_mod.write_worktree_pr_cache(wt, snoozed="snoozed", **kw)
    assert cell("pr-snoozed", wt) == "snoozed"
    cache_mod.write_worktree_pr_cache(wt, **kw)
    assert cell("pr-snoozed", wt) == ""


def test_refresh_pr_data_copies_snoozed_from_json(env):
    wt, repo, br = env
    snap(repo, wt, br, 7, pref=NudgePref(snoozed=True))
    cache_mod.refresh_pr_data(wt, br)
    assert cell("pr-snoozed", wt) == "snoozed"


def test_refresh_pr_data_clears_snoozed_on_no_pr(env):
    wt, _, br = env
    cache_mod.atomic_write(cache_mod.cwd_cache("pr-snoozed", wt), "snoozed")
    cache_mod.refresh_pr_data(wt, br + "-gone")
    assert cell("pr-snoozed", wt) == ""


def test_restamp_pref_writes_cells_and_survives_republish(env):
    wt, repo, br = env
    snap(repo, wt, br, 7)
    cache_mod.restamp_pref(repo, 7, wt, NudgePref(snoozed=True))
    assert cell("pr-snoozed", wt) == "snoozed"
    payload = cache_mod.find_pr_payload(br, repo_name=repo)
    assert payload["snoozed"] == "snoozed"
    cache_mod.republish_pr_caches_from_disk({})
    assert cell("pr-snoozed", wt) == "snoozed"


def test_restamp_pref_clears_both_fields_on_wake(env):
    wt, repo, br = env
    snap(repo, wt, br, 7, pref=NudgePref(muted=True, snoozed=True))
    cache_mod.restamp_pref(repo, 7, wt, NudgePref())
    assert cell("pr-snoozed", wt) == ""
    assert cell("pr-muted", wt) == ""


def test_restamp_pref_without_a_snapshot_is_a_noop(env):
    wt, repo, _ = env
    cache_mod.restamp_pref(repo, 7, wt, NudgePref(snoozed=True))
    assert not cache_mod.cwd_cache("pr-snoozed", wt).exists()


def read_tree():
    out = {}
    for label, d in (("cache", cache_mod.CACHE_DIR), ("flat", cache_mod.FLAT_CACHE_DIR)):
        for p in sorted(d.iterdir()):
            if p.is_file():
                out[f"{label}/{p.name}"] = p.read_bytes()
    return out


def test_restamp_pref_touches_only_its_own_cells(env, tmp_path):
    wt, repo, br = env
    other = tmp_path / "other"
    other.mkdir()
    snap(repo, wt, br, 7)
    snap(repo, other, br + "-o", 8)
    cache_mod.republish_pr_caches_from_disk({})
    cache_mod.write_diff_comments_cache(wt, 3)
    before = read_tree()
    assert before
    cache_mod.restamp_pref(repo, 7, wt, NudgePref(snoozed=True))
    after = read_tree()
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}
    owned = [
        "pr-state", "pr-num", "pr-title", "pr-muted", "pr-comments",
        "pr-comments-total", "pr-author", "pr-nudge", "pr-ticket", "pr-base",
        "pr-snoozed",
    ]
    allowed = {f"flat/{cache_mod.cwd_cache(s, wt).name}" for s in owned}
    json_changed = {k for k in changed if k.startswith("cache/")}
    assert len(json_changed) == 1
    assert next(iter(json_changed)).endswith("pr-7.json")
    assert repo in next(iter(json_changed))
    changed -= json_changed
    assert changed <= allowed, f"touched cells it doesn't own: {changed - allowed}"
    assert cell("pr-snoozed", wt) == "snoozed"
    assert cell("diff-comments", wt) == "3"


# ── per-worktree session cost ────────────────────────────────────────────────


def seed(wt, tag, costs):
    proj = cache_mod.CLAUDE_PROJECTS_DIR / re.sub(r"[^A-Za-z0-9]", "-", str(wt.resolve()))
    proj.mkdir(parents=True, exist_ok=True)
    for sid, usd in costs.items():
        (proj / f"{tag}{sid}.jsonl").write_text("")
        if usd is not None:
            (cache_mod.FLAT_CACHE_DIR / f"cost-{tag}{sid}").write_text(str(usd))


def test_worktree_cost_sums_every_session(env):
    wt, repo, _ = env
    seed(wt, repo, {"aaa": 1.5, "bbb": 2.25, "ccc": 0.25})
    assert cache_mod.worktree_cost(wt) == pytest.approx(4.0)


def test_worktree_cost_ignores_other_worktrees(env, tmp_path):
    wt, repo, _ = env
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    seed(wt, repo, {"aaa": 1.0})
    seed(theirs, repo + "t", {"bbb": 99.0})
    assert cache_mod.worktree_cost(wt) == pytest.approx(1.0)


def test_worktree_cost_zero_without_project_dir(env, tmp_path):
    assert cache_mod.worktree_cost(tmp_path / "never-used") == 0.0


def test_worktree_cost_skips_missing_or_bad_cells(env):
    wt, repo, _ = env
    seed(wt, repo, {"aaa": 2.0, "bbb": None, "ccc": "not-a-number"})
    assert cache_mod.worktree_cost(wt) == pytest.approx(2.0)


def test_write_worktree_cost_cache_round_trips(env):
    wt, repo, _ = env
    seed(wt, repo, {"aaa": 31.5146})
    cache_mod.write_worktree_cost_cache(wt)
    assert cache_mod.read_worktree_cost(wt) == pytest.approx(31.5146)


def test_write_worktree_cost_cache_blank_not_zero(env):
    wt, _, _ = env
    cache_mod.write_worktree_cost_cache(wt)
    assert cache_mod.cwd_cache("wt-cost", wt).read_text() == ""
    assert cache_mod.read_worktree_cost(wt) == 0.0


def test_worktree_cost_cell_does_not_collide_with_session_cells(env):
    wt, repo, _ = env
    seed(wt, repo, {"aaa": 5.0})
    pre = {p.name for p in cache_mod.FLAT_CACHE_DIR.glob("wt-cost-*")}
    cache_mod.write_worktree_cost_cache(wt)
    post = {p.name for p in cache_mod.FLAT_CACHE_DIR.glob("wt-cost-*")}
    assert len(post - pre) == 1
    mine = [p.name for p in cache_mod.FLAT_CACHE_DIR.glob(f"cost-{repo}*")]
    assert mine == [f"cost-{repo}aaa"]
    assert cache_mod.cwd_cache("wt-cost", wt).exists()
    assert not cache_mod.cwd_cache("wt-cost", wt).name.startswith("cost-")
