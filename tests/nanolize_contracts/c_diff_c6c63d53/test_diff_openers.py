import hashlib
import os
import stat
import zlib

import pytest

from cockpit.diff import main

KIDS = ["c-7e9dfc5d6d6c1e6fb64b0403", "i-1f1522e1937f2d066de1661b", "i-f66623730e9685c1c6af1707"]


def write_obj(git, kind, body):
    data = kind.encode() + b" " + str(len(body)).encode() + b"\0" + body
    sha = hashlib.sha1(data).hexdigest()
    p = git / "objects" / sha[:2] / sha[2:]
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(zlib.compress(data))
    return sha


def make_repo(path, branch):
    git = path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    tree = write_obj(git, "tree", b"")
    commit = write_obj(
        git,
        "commit",
        f"tree {tree}\nauthor a <a@b> 1 +0000\ncommitter a <a@b> 1 +0000\n\nm\n".encode(),
    )
    (git / "refs" / "heads" / branch).write_text(commit + "\n")
    (git / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
    return path


def make_bins(tmp_path, gh_ok=True, cmux_rc=0, cmux_err=""):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cmux.log"
    gh = bin_dir / "gh"
    if gh_ok:
        gh.write_text("#!/bin/sh\nprintf 'PATCHTEXT\\n'\n")
    else:
        gh.write_text("#!/bin/sh\necho 'no pull requests found' >&2\nexit 1\n")
    cm = bin_dir / "cmux"
    cm.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = diff ]; then\n'
        f'  echo "ARGS: $*" >> "{log}"\n'
        f'  cat >> "{log}"\n'
        f'  echo "{cmux_err}" >&2\n'
        f"  exit {cmux_rc}\n"
        "fi\n"
        "exit 0\n"
    )
    for f in (gh, cm):
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return bin_dir, log


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("COCKPIT_HOME", str(home))
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "")
    return tmp_path


def setup(env, monkeypatch, branch="feat-x", **kw):
    repo = make_repo(env / "myrepo", branch)
    bin_dir, log = make_bins(env, **kw)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(repo)
    return repo, log


def test_default_opens_pr_patch(env, monkeypatch, capsys):
    repo, log = setup(env, monkeypatch)
    assert main([]) == 0
    out = capsys.readouterr().out
    assert out == "cockpit diff: opened PR — feat-x\n"
    text = log.read_text()
    assert "ARGS: diff - --title PR — feat-x --layout unified" in text
    assert "--focus true" in text
    assert "PATCHTEXT" in text


def test_no_pr_falls_back_to_branch(env, monkeypatch, capsys):
    repo, log = setup(env, monkeypatch, gh_ok=False)
    assert main([]) == 0
    out = capsys.readouterr().out
    assert out == (
        "cockpit diff: no PR diff (no pull requests found) — showing --branch instead\n"
        "cockpit diff: opened branch — feat-x\n"
    )
    assert "ARGS: diff --source branch --title branch — feat-x" in log.read_text()


def test_no_pr_on_trunk_falls_back_to_unstaged(env, monkeypatch, capsys):
    repo, log = setup(env, monkeypatch, branch="main", gh_ok=False)
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "showing --unstaged instead" in out
    assert out.endswith("cockpit diff: opened unstaged — main\n")
    assert "--source unstaged" in log.read_text()


def test_source_flag_skips_gh_and_base_rides_along(env, monkeypatch, capsys):
    repo, log = setup(env, monkeypatch, gh_ok=False)
    assert main(["--branch", "--base", "origin/dev"]) == 0
    assert capsys.readouterr().out == "cockpit diff: opened branch — feat-x\n"
    text = log.read_text()
    assert "--source branch" in text
    assert text.rstrip().endswith("--base origin/dev")


def test_viewer_failure_exits_1(env, monkeypatch, capsys):
    setup(env, monkeypatch, cmux_rc=1, cmux_err="boom")
    assert main(["--staged"]) == 1
    cap = capsys.readouterr()
    assert cap.err == "cockpit diff: diff failed: boom\n"
    assert cap.out == ""


def test_browser_disabled_hint(env, monkeypatch, capsys):
    setup(env, monkeypatch, cmux_rc=1, cmux_err="browser_disabled")
    assert main(["--unstaged"]) == 1
    assert "cmux enable-browser" in capsys.readouterr().err


def test_repeat_run_is_identical(env, monkeypatch, capsys):
    setup(env, monkeypatch)
    outs = []
    for _ in range(2):
        assert main(["--last-turn"]) == 0
        outs.append(capsys.readouterr().out)
    assert outs == ["cockpit diff: opened last-turn — feat-x\n"] * 2
