import os
import re
import time
from pathlib import Path

from cockpit.lib import templates, transcript


def proj_slug(cwd):
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(cwd).resolve()))


def test_has_conversation_true_for_any_age_jsonl(tmp_path):
    cwd = tmp_path / "worktree"
    cwd.mkdir()
    projects = tmp_path / "projects"
    assert transcript.has_conversation(cwd, projects) is False
    proj = projects / proj_slug(cwd)
    proj.mkdir(parents=True)
    f = proj / "s1.jsonl"
    f.write_text('{"type": "assistant"}\n', encoding="utf-8")
    old = time.time() - 10 * transcript.LIVE_WINDOW_SECONDS
    os.utime(f, (old, old))
    (proj / "notes.txt").write_text("x", encoding="utf-8")
    assert transcript.has_conversation(cwd, projects) is True
    assert transcript.has_conversation(tmp_path / "other", projects) is False


def test_has_conversation_ignores_non_jsonl(tmp_path):
    cwd = tmp_path / "w"
    cwd.mkdir()
    projects = tmp_path / "projects"
    proj = projects / proj_slug(cwd)
    proj.mkdir(parents=True)
    (proj / "notes.txt").write_text("x", encoding="utf-8")
    assert transcript.has_conversation(cwd, projects) is False


def test_every_template_ships_and_renders():
    assert templates.render("review_prose")
    assert templates.render("plan_tail") is not None
    out = templates.render("orphan", short="SHORTX", branch="BRANCHY")
    assert "SHORTX" in out and "BRANCHY" in out
    assert "{short}" not in out and "{branch}" not in out
