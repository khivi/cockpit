"""Tests for cockpit/lib/footer.py — field printers behind the mod band."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import cockpit.lib.footer as footer
from cockpit.lib.cache import cwd_cache
from cockpit.lib.colors import (
    Colorizer,
    amber,
    azure,
    bold_azure,
    bold_crimson,
    bold_leaf,
    bold_orange,
    bold_ruby,
    bold_shadow,
    bold_violet,
    crimson,
    green,
    italic_shadow,
    leaf,
    orange,
    red,
    shadow,
    slate,
    yellow,
)

# ── field printer: context (lib.footer) ──────────────────────────────────


def test_print_context_formats_ceiling_M(cache_dir):
    (cache_dir / "context").write_text("72 1000000")
    out = footer.print_context("")
    assert orange("🧠 72%/1M") == out


def test_print_context_formats_ceiling_k(cache_dir):
    (cache_dir / "context").write_text("83 200000")
    out = footer.print_context("")
    assert orange("🧠 83%/200k") == out


def test_print_context_session_scoped(cache_dir, monkeypatch):
    (cache_dir / "context-S1").write_text("77 1000000")
    out = footer.print_context("S1")
    assert "🧠 77%/1M" in out


def test_print_context_no_cross_session_fallback(cache_dir, monkeypatch):
    """Unlike rate-limit/model, context does NOT fall back to another
    session's cache. Context is strictly per-session: a fresh session is
    ~0%, so borrowing the most recent `context-*` would misreport this
    session (the cross-session-bleed bug). Claude Code's first usage
    event carries no context, so `context-<sid>`
    is empty — and the pill stays hidden until this session reports its
    own context rather than showing a neighbour's number."""
    (cache_dir / "context-OLD").write_text("33 200000")
    time.sleep(0.01)
    (cache_dir / "context-NEWER").write_text("55 1000000")
    assert footer.print_context("FRESH-SID-NO-CACHE-YET") == ""


@pytest.mark.parametrize(
    "pct,color",
    [
        (75, orange),
        (95, crimson),
        (100, bold_crimson),
    ],
    ids=[
        "tier_amber_70_to_89",
        "tier_red_90_to_99",
        "tier_red_bold_at_100",
    ],
)
def test_print_context_tier(cache_dir, pct, color: Colorizer):
    (cache_dir / "context").write_text(f"{pct} 1000000")
    out = footer.print_context("")
    assert out == color(f"🧠 {pct}%/1M")


@pytest.mark.covers("footer.attention~1")
def test_print_context_hidden_below_attention_threshold(cache_dir):
    (cache_dir / "context").write_text("69 1000000")
    assert footer.print_context("") == ""
    (cache_dir / "context").write_text("70 1000000")
    assert footer.print_context("") == orange("🧠 70%/1M")


def test_print_context_fresh_session_no_cache_empty(cache_dir, monkeypatch):
    """This session's `context-<sid>` cache is missing → render empty."""
    assert footer.print_context("FRESH-SID") == ""


def test_print_context_malformed_cache_empty(cache_dir):
    (cache_dir / "context").write_text("garbage")
    assert footer.print_context("") == ""


def test_print_context_zero_limit_empty(cache_dir):
    (cache_dir / "context").write_text("50 0")
    assert footer.print_context("") == ""


# ── field printer: rate-limit ──────────────────────────────────────────────


def test_print_rate_limit(cache_dir):
    (cache_dir / "rate-limit-5h").write_text("78 2026-05-21T15:00:00Z")
    out = footer.print_rate_limit("")
    assert out == orange("⌛ 78%/5h")


def test_print_rate_limit_both_windows(cache_dir):
    (cache_dir / "rate-limit-5h").write_text(
        "4 2026-05-21T15:00:00Z 71 2026-05-25T00:00:00Z"
    )
    assert footer.print_rate_limit("") == orange("⌛ 4%/5h 71%/7d")


def test_print_rate_limit_five_hour_with_placeholders(cache_dir):
    (cache_dir / "rate-limit-5h").write_text("78 2026-05-21T15:00:00Z - -")
    assert footer.print_rate_limit("") == orange("⌛ 78%/5h")


def test_print_rate_limit_seven_day_only(cache_dir):
    (cache_dir / "rate-limit-5h").write_text("- - 81 2026-05-25T00:00:00Z")
    assert footer.print_rate_limit("") == orange("⌛ 81%/7d")


@pytest.mark.covers("footer.attention~1")
def test_print_rate_limit_hidden_below_attention_threshold(cache_dir):
    (cache_dir / "rate-limit-5h").write_text(
        "69 2026-05-21T15:00:00Z 4 2026-05-25T00:00:00Z"
    )
    assert footer.print_rate_limit("") == ""
    (cache_dir / "rate-limit-5h").write_text(
        "4 2026-05-21T15:00:00Z 70 2026-05-25T00:00:00Z"
    )
    assert footer.print_rate_limit("") == orange("⌛ 4%/5h 70%/7d")


def test_print_rate_limit_tier_follows_highest_window(cache_dir):
    (cache_dir / "rate-limit-5h").write_text(
        "4 2026-05-21T15:00:00Z 95 2026-05-25T00:00:00Z"
    )
    assert footer.print_rate_limit("") == crimson("⌛ 4%/5h 95%/7d")


def test_print_rate_limit_missing_cache_empty(cache_dir):
    assert footer.print_rate_limit("") == ""


def test_print_rate_limit_fresh_session_falls_back_to_latest(cache_dir, monkeypatch):
    """Fresh-session regression: same as context — rate_limits absent in
    Claude Code's first ping, fall back to most recent cache."""
    (cache_dir / "rate-limit-5h-OLD").write_text("3 2026-01-01T00:00:00Z")
    time.sleep(0.01)
    (cache_dir / "rate-limit-5h-NEWER").write_text("77 2026-05-21T15:00:00Z")
    out = footer.print_rate_limit("FRESH-SID-NO-CACHE-YET")
    assert "⌛ 77%/5h" in out


@pytest.mark.parametrize(
    "pct,color",
    [
        (72, orange),
        (95, crimson),
        (100, bold_crimson),
    ],
    ids=[
        "tier_amber_70_to_89",
        "tier_red_90_to_99",
        "tier_red_bold_at_100",
    ],
)
def test_print_rate_limit_tier(cache_dir, pct, color: Colorizer):
    (cache_dir / "rate-limit-5h").write_text(f"{pct} 2026-05-21T15:00:00Z")
    out = footer.print_rate_limit("")
    assert out == color(f"⌛ {pct}%/5h")


# ── field printer: linear ──────────────────────────────────────────────────


def test_print_ticket_extracts_ticket(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, branch="khivi/PRO-123-fix")
    _seed_git_state(repo)
    assert footer.print_ticket(repo) == bold_violet("◫ PRO-123")


def test_print_ticket_no_ticket(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, branch="khivi/cleanup")
    _seed_git_state(repo)
    assert footer.print_ticket(repo) == ""


def test_print_ticket_reads_pr_ticket_cell(
    _clean_git_env, cache_dir, tmp_path, monkeypatch
):
    """A codename branch (no Linear id) resolves the ticket from the
    daemon-written `pr-ticket` cell — the Trello short link the PR footer
    delivers."""
    import cockpit.lib.cache as cache_mod

    repo = _make_repo(tmp_path, branch="khivi/fnox")
    _seed_git_state(repo)
    cache_mod.cwd_cache("pr-ticket", repo).write_text("VfqsfqUd")
    assert footer.print_ticket(repo) == bold_violet("◫ VfqsfqUd")


def test_print_ticket_cell_wins_over_branch_regex(
    _clean_git_env, cache_dir, tmp_path, monkeypatch
):
    """When both are present the footer-derived cell wins over the branch slug —
    the footer is the delivery signal, the branch is only a fallback."""
    import cockpit.lib.cache as cache_mod

    repo = _make_repo(tmp_path, branch="khivi/PRO-123-fix")
    _seed_git_state(repo)
    cache_mod.cwd_cache("pr-ticket", repo).write_text("PRO-999")
    assert footer.print_ticket(repo) == bold_violet("◫ PRO-999")


# ── PR cache reads ─────────────────────────────────────────────────────────


_WT = Path("/wt")


def _cell(stem: str):
    """The flat cell the printers read: keyed by cwd, since a branch name is
    only unique inside one repo."""
    import cockpit.lib.cache as cache_mod

    return cache_mod.cwd_cache(stem, _WT)


@pytest.mark.parametrize(
    "value,expected",
    [
        ("APPROVED", bold_leaf("✅ APPROVED")),
        ("DRAFT", bold_shadow("📝 DRAFT")),
        ("OPEN", bold_azure("🔵 OPEN")),
        ("REVIEW_REQUIRED", bold_orange("👀 REVIEW_REQUIRED")),
        ("CHANGES_REQUESTED", bold_crimson("🔴 CHANGES_REQUESTED")),
        ("MERGED", bold_violet("🟣 MERGED")),
        ("CLOSED", bold_ruby("⛔ CLOSED")),
        ("WHATEVER", "WHATEVER"),
    ],
    ids=[
        "fresh_cache",
        "draft",
        "open",
        "review_required",
        "changes_requested",
        "merged",
        "closed",
        "unknown_passes_through",
    ],
)
def test_print_pr_state(cache_dir, value, expected):
    _cell("pr-state").write_text(value)
    assert footer.print_pr_state(_WT, "khivi/foo") == expected


def test_print_pr_num_formats_hash(cache_dir):
    _cell("pr-num").write_text("42")
    assert footer.print_pr_num(_WT, "khivi/foo") == slate("🔗 #42")


def test_print_pr_num_zero_sentinel_empty(cache_dir):
    _cell("pr-num").write_text("0")
    assert footer.print_pr_num(_WT, "khivi/foo") == ""


def test_print_pr_title(cache_dir):
    _cell("pr-title").write_text("My PR")
    assert footer.print_pr_title(_WT, "khivi/foo") == italic_shadow("📄 My PR")


def test_print_pr_title_empty_returns_empty(cache_dir):
    _cell("pr-title").write_text("")
    assert footer.print_pr_title(_WT, "khivi/foo") == ""


def test_print_pr_muted_empty_when_not_muted(cache_dir):
    assert footer.print_pr_muted(_WT, "khivi/foo") == ""


def test_print_pr_muted(cache_dir):
    _cell("pr-muted").write_text("muted")
    assert footer.print_pr_muted(_WT, "khivi/foo") == yellow("🔇 muted")


@pytest.mark.parametrize(
    "glyph,expected",
    [
        ("✓", green("✓")),
        ("✗", red("✗")),
        ("•", orange("•")),
        ("?", red("?")),
    ],
    ids=["fresh_pass", "fresh_fail", "fresh_pending", "fresh_unknown"],
)
def test_print_pr_checks(cache_dir, glyph, expected):
    _cell("pr-checks").write_text(glyph)
    assert footer.print_pr_checks(_WT, "khivi/foo") == expected


def test_print_pr_comments_with_count(cache_dir):
    from cockpit.lib.colors import red

    _cell("pr-comments").write_text("3")
    assert footer.print_pr_comments(_WT, "khivi/foo") == red("💬 3")


def test_print_pr_comments_ratio(cache_dir):
    _cell("pr-comments").write_text("2")
    _cell("pr-comments-total").write_text("5")
    assert footer.print_pr_comments(_WT, "khivi/foo") == red("💬 2/5")


def test_print_pr_comments_zero_is_empty(cache_dir):
    _cell("pr-comments").write_text("0")
    assert footer.print_pr_comments(_WT, "khivi/foo") == ""


def test_print_pr_comments_all_addressed_is_green_ratio(cache_dir):
    _cell("pr-comments").write_text("0")
    _cell("pr-comments-total").write_text("7")
    assert footer.print_pr_comments(_WT, "khivi/foo") == green("💬 0/7")


def test_print_pr_comments_empty_cache_is_empty(cache_dir):
    assert footer.print_pr_comments(_WT, "khivi/foo") == ""


def test_print_pr_state_stale_cell_still_read_no_refresh_spawn(cache_dir):
    """Daemon is the sole writer — stale PR flat cells are still read
    (daemon's fast tick republishes from the persistent JSON), and the
    renderer must NOT spawn a refresh. Guards against accidentally
    re-introducing a renderer-side writer."""
    import os

    cache = _cell("pr-state")
    cache.write_text("OPEN")
    old = time.time() - 3600
    os.utime(cache, (old, old))
    assert not hasattr(footer, "_spawn_background_refresh")
    out = footer.print_pr_state(_WT, "khivi/foo")
    assert "OPEN" in out


# ── session-time (lib.footer) ────────────────────────────────────────────


def test_print_session_time_no_transcript_cache(cache_dir):
    assert footer.print_session_time("") == ""


def test_print_session_time_missing_transcript_file(cache_dir):
    (cache_dir / "transcript-path").write_text("/nope/missing.jsonl")
    assert footer.print_session_time("") == ""


def test_print_session_time_formats_minutes(cache_dir, tmp_path):
    transcript = tmp_path / "t.jsonl"
    # Use a timestamp two hours ago in UTC; the parser strips Z + treats as UTC.
    past = time.gmtime(time.time() - 2 * 3600 - 5 * 60)
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", past) + "Z"
    transcript.write_text(json.dumps({"timestamp": iso}) + "\n")
    (cache_dir / "transcript-path").write_text(str(transcript))
    out = footer.print_session_time("")
    # Allow small drift in case the test runner is slow; just check shape.
    assert "⏱ 2h " in out and out.endswith(shadow("")[-4:])


def test_print_session_time_skips_under_10s(cache_dir, tmp_path):
    transcript = tmp_path / "t.jsonl"
    past = time.gmtime(time.time() - 2)
    iso = time.strftime("%Y-%m-%dT%H:%M:%S", past) + "Z"
    transcript.write_text(json.dumps({"timestamp": iso}) + "\n")
    (cache_dir / "transcript-path").write_text(str(transcript))
    assert footer.print_session_time("") == ""


# ── field printer: model ───────────────────────────────────────────────────


def test_print_model_reads_session_cache(cache_dir, monkeypatch):
    (cache_dir / "model-S").write_text("Opus 4.7")
    assert footer.print_model("S") == slate("🤖 Opus 4.7")


def test_print_model_fresh_session_falls_back(cache_dir, monkeypatch):
    (cache_dir / "model-OLD").write_text("Sonnet 4.6")
    time.sleep(0.01)
    (cache_dir / "model-NEWER").write_text("Opus 4.7")
    assert footer.print_model("FRESH") == slate("🤖 Opus 4.7")


def test_print_model_missing_empty(cache_dir):
    assert footer.print_model("") == ""


# ── field printer: cost ────────────────────────────────────────────────────


def test_print_cost_formats_dollars(cache_dir):
    (cache_dir / "cost").write_text("0.4237")
    assert footer.print_cost("") == slate("💰 $0.42")


def test_print_cost_missing_cache_empty(cache_dir):
    assert footer.print_cost("") == ""


def test_print_cost_zero_empty(cache_dir):
    """Zero spend → no pill. Sessions start at $0.00 from Claude Code and we
    don't want a $0.00 pill flashing at session start."""
    (cache_dir / "cost").write_text("0.0000")
    assert footer.print_cost("") == ""


def test_print_cost_malformed_cache_empty(cache_dir):
    (cache_dir / "cost").write_text("not-a-number")
    assert footer.print_cost("") == ""


def test_print_cost_no_cross_session_fallback(cache_dir, monkeypatch):
    """Unlike context/rate-limit, cost does NOT fall back to another
    session's cache — a borrowed dollar amount would misreport this
    session's spend. The pill stays hidden until this session reports."""
    (cache_dir / "cost-OTHER").write_text("3.2100")
    assert footer.print_cost("FRESH-SID-NO-CACHE-YET") == ""


@pytest.mark.parametrize(
    "usd,color",
    [
        (0.50, slate),
        (3.21, orange),
        (7.10, crimson),
        (15.00, bold_crimson),
    ],
    ids=[
        "tier_slate_under_2",
        "tier_orange_2_to_4_99",
        "tier_crimson_5_to_9_99",
        "tier_bold_crimson_10_plus",
    ],
)
def test_print_cost_tier(cache_dir, usd: float, color: Colorizer):
    (cache_dir / "cost").write_text(f"{usd:.4f}")
    assert footer.print_cost("") == color(f"💰 ${usd:.2f}")


# ── field printer: permission_mode ─────────────────────────────────────────


@pytest.mark.parametrize(
    "value,expected",
    [
        ("default", ""),
        ("plan", bold_orange("✎ plan")),
        ("acceptEdits", bold_orange("✎ accept-edits")),
        ("bypassPermissions", bold_orange("✎ bypass")),
        ("zaphod", ""),
    ],
    ids=["default_hidden", "plan", "accept_edits", "bypass", "unknown_value_hidden"],
)
def test_print_permission_mode(cache_dir, value, expected):
    (cache_dir / "permission-mode").write_text(value)
    assert footer.print_permission_mode("") == expected


# ── field printers: branch_identity + worktree_status ──────────────────────
# Imported here rather than at the top - scoped to this section only.

from tests.fixtures import make_git_repo as _make_repo  # noqa: E402


def _seed_git_state(repo) -> None:
    """Populate the git-state cache cells for `repo` so the cached read path
    in `_git_state` returns the repo's actual state. Mirrors what the
    daemon's slow/fast tick would do — required because the renderer no
    longer falls back to live git when cells are missing."""
    from cockpit.lib.cache import write_git_state_cache

    write_git_state_cache(repo)


# ── git-state cache: cached read path bypasses live git ────────────────────


def test_git_state_cache_read_skips_live_git(cache_dir, tmp_path, monkeypatch):
    """When the git-state cells are populated and fresh, the printers read
    them without shelling out — critical: the cached branch name wins even
    when the cwd is NOT a git repo, proving no live `git rev-parse` happens.
    """
    import cockpit.lib.cache as cache_mod

    slug = cache_mod._cwd_key(tmp_path)
    (cache_dir / f"git-branch-{slug}").write_text("cached-branch")
    (cache_dir / f"git-status-{slug}").write_text("1 2 3")
    (cache_dir / f"git-sync-{slug}").write_text("4 5")
    out = footer.print_branch_identity(tmp_path)
    assert slate("⎇ cached-branch") in out
    assert azure("↑4") in out
    status = footer.print_worktree_status(tmp_path)
    assert leaf("●1") in status
    assert amber("✎2") in status
    assert shadow("✚3") in status
    assert orange("↓5") in status


def test_print_repo_reads_git_repo_cell(cache_dir, tmp_path, monkeypatch):
    """`print_repo` renders the daemon-written git-repo cell as `📁 <repo>`."""
    import cockpit.lib.cache as cache_mod

    slug = cache_mod._cwd_key(tmp_path)
    (cache_dir / f"git-repo-{slug}").write_text("cockpit")
    assert footer.print_repo(tmp_path) == f"{slate('📁')} {slate('cockpit')}"


def test_print_repo_uses_sidebar_tag_as_icon(cache_dir, tmp_path, monkeypatch):
    """A `git-repo-tag` cell replaces 📁 with the repo's sidebar glyph."""
    import cockpit.lib.cache as cache_mod

    slug = cache_mod._cwd_key(tmp_path)
    (cache_dir / f"git-repo-{slug}").write_text("Envesya Infra")
    (cache_dir / f"git-repo-tag-{slug}").write_text("♻️")
    assert footer.print_repo(tmp_path) == f"{slate('♻️')} {slate('Envesya Infra')}"


@pytest.mark.covers("footer.repo-tint~1")
def test_print_repo_tints_name_with_sidebar_color(cache_dir, tmp_path, monkeypatch):
    """A `git-repo-color` sidebar colour tints the repo name (not the icon) as
    the TUI does; an unknown name falls back to slate."""
    import cockpit.lib.cache as cache_mod
    from cockpit.lib.colors import CMUX_COLOR_ANSI

    slug = cache_mod._cwd_key(tmp_path)
    (cache_dir / f"git-repo-{slug}").write_text("Cockpit")
    (cache_dir / f"git-repo-color-{slug}").write_text("Magenta")
    out = footer.print_repo(tmp_path)
    assert out == f"{slate('📁')} {CMUX_COLOR_ANSI['Magenta']('Cockpit')}"
    assert "38;5;165m" in out
    (cache_dir / f"git-repo-color-{slug}").write_text("Charcoalish")
    assert footer.print_repo(tmp_path) == f"{slate('📁')} {slate('Cockpit')}"


def test_print_repo_blank_when_unset(cache_dir, tmp_path, monkeypatch):
    """No git-repo cell (cold start / repo with no name) → empty string."""
    assert footer.print_repo(tmp_path) == ""


def test_git_state_cold_start_renders_blank(
    _clean_git_env, cache_dir, tmp_path, monkeypatch
):
    """Daemon is the sole writer — when the cell is absent (brand-new
    worktree before the daemon's first tick), the renderer must render
    blank rather than shelling out. Daemon's fast loop catches up shortly."""
    repo = _make_repo(tmp_path, branch="main")
    assert not any(cache_dir.iterdir())
    assert footer.print_branch_identity(repo) == ""
    assert footer.print_worktree_status(repo) == ""


def test_git_state_stale_cell_still_read_no_refresh_spawn(
    cache_dir, tmp_path, monkeypatch
):
    """Daemon is the sole writer — stale cells are still read (daemon will
    overwrite on next tick), and the renderer must NOT have a refresh
    spawner at all. Guards against accidentally re-introducing one."""
    import os as _os

    import cockpit.lib.cache as cache_mod

    slug = cache_mod._cwd_key(tmp_path)
    branch_path = cache_dir / f"git-branch-{slug}"
    branch_path.write_text("cached")
    (cache_dir / f"git-status-{slug}").write_text("0 0 0")
    (cache_dir / f"git-sync-{slug}").write_text("0 0")
    old = time.time() - 600
    _os.utime(branch_path, (old, old))
    assert not hasattr(footer, "_spawn_background_refresh")
    out = footer.print_branch_identity(tmp_path)
    assert slate("⎇ cached") in out


def test_git_state_empty_branch_cell_treated_as_no_repo(
    cache_dir, tmp_path, monkeypatch
):
    """Empty `git-branch` cell (daemon wrote it after cwd left a repo) means
    'no branch' — printers must return empty, not fall through to live git."""
    import cockpit.lib.cache as cache_mod

    slug = cache_mod._cwd_key(tmp_path)
    (cache_dir / f"git-branch-{slug}").write_text("")
    (cache_dir / f"git-status-{slug}").write_text("")
    (cache_dir / f"git-sync-{slug}").write_text("")
    assert footer.print_branch_identity(tmp_path) == ""
    assert footer.print_worktree_status(tmp_path) == ""


def test_branch_identity_clean(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, branch="main")
    _seed_git_state(repo)
    assert footer.print_branch_identity(repo) == slate("⎇ main")


def test_branch_identity_not_in_repo(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    assert footer.print_branch_identity(tmp_path) == ""


def test_branch_identity_ahead_origin(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, ahead=3)
    _seed_git_state(repo)
    out = footer.print_branch_identity(repo)
    assert slate("⎇ feature") in out
    assert azure("↑3") in out


def test_worktree_status_clean(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, branch="main")
    _seed_git_state(repo)
    assert footer.print_worktree_status(repo) == ""


def test_worktree_status_not_in_repo(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    assert footer.print_worktree_status(tmp_path) == ""


def test_worktree_status_leads_with_separator_when_non_empty(
    _clean_git_env, cache_dir, tmp_path, monkeypatch
):
    repo = _make_repo(tmp_path, status=(1, 0, 0))
    _seed_git_state(repo)
    out = footer.print_worktree_status(repo)
    assert out.startswith(slate(footer.POWERLINE_BRANCH))
    assert leaf("●1") in out


@pytest.mark.parametrize(
    "behind,status,expected_fragment",
    [
        (2, (0, 0, 0), orange("↓2")),
        (0, (1, 0, 0), leaf("●1")),
        (0, (0, 2, 0), amber("✎2")),
        (0, (0, 0, 4), shadow("✚4")),
    ],
    ids=["behind_only", "staged_only", "unstaged_only", "untracked_only"],
)
def test_worktree_status_segments(
    _clean_git_env, cache_dir, tmp_path, monkeypatch, behind, status, expected_fragment
):
    repo = _make_repo(tmp_path, behind=behind, status=status)
    _seed_git_state(repo)
    assert expected_fragment in footer.print_worktree_status(repo)


def test_worktree_status_all_segments(_clean_git_env, cache_dir, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path, behind=1, status=(1, 1, 1))
    _seed_git_state(repo)
    out = footer.print_worktree_status(repo)
    for frag in (orange("↓1"), leaf("●1"), amber("✎1"), shadow("✚1")):
        assert frag in out


def test_worktree_status_real_repo_dirty_and_untracked(
    _clean_git_env, cache_dir, tmp_path, monkeypatch
):
    repo = _make_repo(tmp_path, branch="main")
    (repo / "f").write_text("y")
    (repo / "new").write_text("z")
    _seed_git_state(repo)
    out = footer.print_worktree_status(repo)
    assert "✎1" in out
    assert "✚1" in out


# ── base-distance (↻N) on worktree_status ──────────────────────────────────


@pytest.mark.parametrize(
    "setup,check",
    [
        (
            lambda p, now: p.write_text("7"),
            lambda out: orange("↻7") in out,
        ),
        (lambda p, now: p.write_text("0"), lambda out: "↻" not in out),
        (lambda p, now: p.write_text(""), lambda out: "↻" not in out),
        (lambda p, now: None, lambda out: "↻" not in out),
    ],
    ids=["fresh", "zero", "empty_payload", "no_cache"],
)
def test_worktree_status_base_distance(
    cache_dir, _clean_git_env, tmp_path, monkeypatch, setup, check
):
    repo = _make_repo(tmp_path)
    _seed_git_state(repo)
    setup(cwd_cache("base-distance", repo), int(time.time()))
    assert check(footer.print_worktree_status(repo))


def test_worktree_status_base_distance_garbage_hidden(
    cache_dir, _clean_git_env, tmp_path, monkeypatch
):
    repo = _make_repo(tmp_path)
    _seed_git_state(repo)
    cwd_cache("base-distance", repo).write_text("not numbers")
    assert "↻" not in footer.print_worktree_status(repo)


def test_two_repos_on_one_branch_keep_their_own_base_distance(
    cache_dir, _clean_git_env, tmp_path, monkeypatch
):
    """The cell is keyed by worktree, not branch. A branch name is unique inside
    a repo and nowhere else — sharing a key made every worktree named
    `khivi/ci-gatekeeper` render whichever repo's daemon wrote last."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a = _make_repo(tmp_path / "a", branch="khivi/shared")
    b = _make_repo(tmp_path / "b", branch="khivi/shared")
    _seed_git_state(a)
    _seed_git_state(b)
    cwd_cache("base-distance", a).write_text("3")
    cwd_cache("base-distance", b).write_text("11")

    assert orange("↻3") in footer.print_worktree_status(a)
    assert orange("↻11") in footer.print_worktree_status(b)


# ── base-ahead (↗N) on branch_identity ─────────────────────────────────────


@pytest.mark.parametrize(
    "setup,check",
    [
        (
            lambda p, now: p.write_text("7"),
            lambda out: azure("↗7") in out,
        ),
        (lambda p, now: p.write_text("0"), lambda out: "↗" not in out),
        (lambda p, now: p.write_text(""), lambda out: "↗" not in out),
        (lambda p, now: None, lambda out: "↗" not in out),
    ],
    ids=["fresh", "zero", "empty_payload", "no_cache"],
)
def test_branch_identity_base_ahead(
    cache_dir, _clean_git_env, tmp_path, monkeypatch, setup, check
):
    repo = _make_repo(tmp_path)
    _seed_git_state(repo)
    setup(cwd_cache("base-ahead", repo), int(time.time()))
    assert check(footer.print_branch_identity(repo))


# ── integration: stash feeds field printers ────────────────────────────────


def test_stash_to_context_roundtrip(cache_dir, monkeypatch):
    from cockpit import mod_cmd

    mod_cmd.stash(
        "sess99",
        {
            "usage": {
                "context": {"percent": 74, "window": 1000000},
                "rateLimits": [
                    {"kind": "five_hour", "percentUsed": 82, "resetsAt": 1779393600}
                ],
            }
        },
    )
    assert "🧠 74%/1M" in footer.print_context("sess99")
    assert "⌛ 82%/5h" in footer.print_rate_limit("sess99")


# ── print_bg_tasks ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("2 1 1", shadow("⧗ 2 agents · 1 shell · 1 monitor")),
        ("1 0 0", shadow("⧗ 1 agent")),
        ("0 3 0", shadow("⧗ 3 shells")),
        ("0 0 2", shadow("⧗ 2 monitors")),
        ("0 0 0", ""),
        ("garbage", ""),
        ("1 2", ""),
    ],
)
def test_print_bg_tasks_formats_cell(cache_dir, cell, expected):
    from cockpit.lib.cache import atomic_write, session_cache

    atomic_write(session_cache("bg-tasks", "s1"), cell)
    assert footer.print_bg_tasks("s1") == expected


def test_print_bg_tasks_reads_sid_from_env(cache_dir, monkeypatch):
    from cockpit.lib.cache import atomic_write, session_cache

    atomic_write(session_cache("bg-tasks", "s1"), "1 0 0")
    assert footer.print_bg_tasks("s1") == shadow("⧗ 1 agent")


@pytest.mark.covers("cache.bg-tasks-no-sid~2")
def test_print_bg_tasks_without_sid_ignores_unkeyed_cell(cache_dir, monkeypatch):
    from cockpit.lib.cache import atomic_write, session_cache

    atomic_write(session_cache("bg-tasks", None), "1 0 0")
    assert footer.print_bg_tasks("") == ""


@pytest.mark.parametrize("raw", ["1 x 3", "1 2", ""])
def test_ints_falls_back_to_zeros_on_malformed_cell_text(raw):
    assert footer._ints(raw, 3) == (0, 0, 0)


def test_ints_parses_well_formed_cell_text():
    assert footer._ints("4 5 6", 3) == (4, 5, 6)
