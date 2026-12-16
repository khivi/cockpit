from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest

import cockpit.lib.cache as cache
from cockpit.lib import starship as st
from cockpit.lib.cache import cwd_cache
from cockpit.lib.colors import (
    bold_azure,
    bold_crimson,
    crimson,
    green,
    orange,
    red,
    slate,
    yellow,
)
from cockpit.lib.cship import invoke_cship
from cockpit.starship import main


@pytest.fixture
def env(tmp_path):
    old = os.getcwd()
    old_sid = os.environ.pop("CSHIP_SESSION_ID", None)
    os.chdir(tmp_path)
    sid = "t" + uuid.uuid4().hex[:12]
    written: list[Path] = []

    class E:
        pass

    e = E()
    e.sid = sid

    def put_s(stem, text):
        cache.FLAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        p = cache.FLAT_CACHE_DIR / f"{stem}-{sid}"
        p.write_text(text)
        written.append(p)

    def put_c(stem, text):
        p = cwd_cache(stem, Path.cwd())
        p.write_text(text)
        written.append(p)

    e.put_s = put_s
    e.put_c = put_c
    try:
        yield e
    finally:
        os.chdir(old)
        for p in written:
            p.unlink(missing_ok=True)
        if old_sid is not None:
            os.environ["CSHIP_SESSION_ID"] = old_sid


def test_context_formats(env):
    assert st.print_context(env.sid) == ""
    env.put_s("context", "12 1000000")
    assert st.print_context(env.sid) == slate("🧠 12%/1M")
    env.put_s("context", "33 200000")
    assert st.print_context(env.sid) == slate("🧠 33%/200k")
    env.put_s("context", "95 500")
    assert st.print_context(env.sid) == crimson("🧠 95%/500")
    env.put_s("context", "100 1000000")
    assert st.print_context(env.sid) == bold_crimson("🧠 100%/1M")
    env.put_s("context", "75 1000000")
    assert st.print_context(env.sid) == orange("🧠 75%/1M")


@pytest.mark.parametrize("raw", ["garbage", "50 0", "1 2 3", "x 100"])
def test_context_rejects(env, raw):
    env.put_s("context", raw)
    assert st.print_context(env.sid) == ""


def test_rate_limit(env):
    env.put_s("rate-limit-5h", "8 2026-05-21T15:00:00Z")
    assert st.print_rate_limit(env.sid) == slate("⌛ 8%/5h")
    env.put_s("rate-limit-5h", "4 x 31 y")
    assert st.print_rate_limit(env.sid) == slate("⌛ 4%/5h 31%/7d")
    env.put_s("rate-limit-5h", "- - 31 y")
    assert st.print_rate_limit(env.sid) == slate("⌛ 31%/7d")
    env.put_s("rate-limit-5h", "- -")
    assert st.print_rate_limit(env.sid) == ""
    env.put_s("rate-limit-5h", "95 x")
    assert st.print_rate_limit(env.sid) == crimson("⌛ 95%/5h")


def test_cost(env):
    assert st.print_cost(env.sid) == ""
    env.put_s("cost", "0")
    assert st.print_cost(env.sid) == ""
    env.put_s("cost", "1.234")
    assert st.print_cost(env.sid) == slate("💰 $1.23")
    env.put_s("cost", "2")
    assert st.print_cost(env.sid) == orange("💰 $2.00")
    env.put_s("cost", "5")
    assert st.print_cost(env.sid) == crimson("💰 $5.00")
    env.put_s("cost", "10")
    assert st.print_cost(env.sid) == bold_crimson("💰 $10.00")
    env.put_s("cost", "abc")
    assert st.print_cost(env.sid) == ""


def test_model_and_permission_mode(env):
    env.put_s("model", "Opus")
    assert st.print_model(env.sid) == "Opus"
    for raw, label in [
        ("plan", "plan"),
        ("acceptEdits", "accept-edits"),
        ("bypassPermissions", "bypass"),
    ]:
        env.put_s("permission-mode", raw)
        assert st.print_permission_mode(env.sid) == f"✎ {label}"
    env.put_s("permission-mode", "default")
    assert st.print_permission_mode(env.sid) == ""


def test_session_time(env, tmp_path):
    assert st.print_session_time(env.sid) == ""
    env.put_s("transcript-path", str(tmp_path / "missing.jsonl"))
    assert st.print_session_time(env.sid) == ""
    t = tmp_path / "t.jsonl"
    t.write_text('{"timestamp": "2020-01-01T00:00:00Z"}\n')
    env.put_s("transcript-path", str(t))
    out = st.print_session_time(env.sid)
    assert out.endswith("m") and "h " in out


def test_git_segments(env):
    assert st.print_repo() == ""
    assert st.print_branch_identity() == ""
    assert st.print_worktree_status() == ""
    env.put_c("git-repo", "myrepo")
    assert st.print_repo() == slate("📁 myrepo")
    env.put_c("git-repo-tag", "X")
    assert st.print_repo() == slate("X myrepo")
    env.put_c("git-branch", "feat")
    assert st.print_branch_identity() == slate("⎇ feat")
    env.put_c("git-sync", "2 3")
    env.put_c("base-ahead", "4")
    ident = st.print_branch_identity()
    assert "↑2" in ident and "↗4" in ident
    env.put_c("git-status", "1 2 3")
    env.put_c("base-distance", "5")
    ws = st.print_worktree_status()
    assert ws.startswith(slate(st.POWERLINE_BRANCH) + " ")
    for frag in ("●1", "✎2", "✚3", "↓3", "↻5"):
        assert frag in ws
    env.put_c("git-branch", "")
    assert st.print_branch_identity() == ""
    assert st.print_worktree_status() == ""


def test_pr_printers(env):
    for f in (
        st.print_pr_state,
        st.print_pr_num,
        st.print_pr_comments,
        st.print_pr_checks,
        st.print_pr_title,
        st.print_pr_muted,
    ):
        assert f("feat") == ""
    env.put_c("pr-state", "OPEN")
    assert st.print_pr_state("feat") == bold_azure("🔵 OPEN")
    env.put_c("pr-state", "WEIRD")
    assert st.print_pr_state("feat") == "WEIRD"
    env.put_c("pr-num", "12")
    assert st.print_pr_num("feat") == "🔗 #12"
    env.put_c("pr-num", "0")
    assert st.print_pr_num("feat") == ""
    env.put_c("pr-num", "null")
    assert st.print_pr_num("feat") == ""
    env.put_c("pr-comments", "0")
    env.put_c("pr-comments-total", "4")
    assert st.print_pr_comments("feat") == green("💬 0/4")
    env.put_c("pr-comments", "2")
    assert st.print_pr_comments("feat") == red("💬 2/4")
    env.put_c("pr-comments-total", "2")
    assert st.print_pr_comments("feat") == red("💬 2")
    env.put_c("pr-comments", "zz")
    assert st.print_pr_comments("feat") == ""
    env.put_c("pr-checks", "✓")
    assert st.print_pr_checks("feat") == green("✓")
    env.put_c("pr-checks", "✗")
    assert st.print_pr_checks("feat") == red("✗")
    env.put_c("pr-checks", "•")
    assert st.print_pr_checks("feat") == orange("•")
    env.put_c("pr-title", "Fix it")
    assert st.print_pr_title("feat") == "📄 Fix it"
    env.put_c("pr-muted", "x")
    assert st.print_pr_muted("feat") == yellow("🔇 muted")


def test_ticket(env):
    assert st.print_ticket() == ""
    env.put_c("git-branch", "pe-4608-thing")
    assert st.print_ticket() == "PE-4608"
    env.put_c("pr-ticket", "ABC-1")
    assert st.print_ticket() == "ABC-1"


def test_main_no_args_and_unknown(env, capsys):
    assert main(["starship"]) == 0
    assert main(["starship", "bogus"]) == 0
    assert capsys.readouterr().out == ""


def test_invoke_cship_missing_binary(tmp_path, capsys):
    old = os.environ.get("PATH")
    os.environ["PATH"] = str(tmp_path)
    try:
        assert invoke_cship(b"{}", "sid") == 127
    finally:
        if old is None:
            os.environ.pop("PATH", None)
        else:
            os.environ["PATH"] = old
    assert "cship" in capsys.readouterr().err
