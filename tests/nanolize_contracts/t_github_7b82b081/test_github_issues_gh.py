import json
import os
import stat

from cockpit.lib import github_issues as gi

SCRIPT = """#!/bin/sh
echo "$GH_HOST|$*" >> "$FAKE_LOG"
if [ -f "$FAKE_RC" ]; then exit $(cat "$FAKE_RC"); fi
cat "$FAKE_OUT"
"""


def setup(tmp_path, monkeypatch, out="{}", rc=0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(SCRIPT)
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "log"
    outf = tmp_path / "out"
    outf.write_text(out if isinstance(out, str) else json.dumps(out))
    rcf = tmp_path / "rc"
    if rc:
        rcf.write_text(str(rc))
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_OUT", str(outf))
    monkeypatch.setenv("FAKE_RC", str(rcf))
    monkeypatch.delenv("GH_HOST", raising=False)
    return log


def calls(log):
    return log.read_text().splitlines() if log.exists() else []


def test_fetch_issue_normalizes(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, {
        "state": "OPEN", "url": "u", "title": "T",
        "labels": [{"name": "Bug"}, {"name": ""}],
        "assignees": [{"login": "me"}, {"login": ""}]})
    r = gi.fetch_issue("#12", repo_nwo="o/r")
    assert r == {"ref": "#12", "nwo": "o/r", "number": 12, "state": "open",
                 "labels": ["bug"], "assignees": ["me"], "url": "u", "title": "T"}
    assert calls(log) == ["|issue view 12 --json number,state,labels,assignees,url,title --repo o/r"]


def test_fetch_issue_cross_repo_and_unparsable(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, {"state": "CLOSED"})
    r = gi.fetch_issue("x/y#3", repo_nwo="o/r")
    assert r["ref"] == "x/y#3" and r["state"] == "closed" and r["labels"] == []
    assert gi.fetch_issue("garbage") is None
    assert len(calls(log)) == 1


def test_fetch_issue_gh_failure_and_bad_output(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, {"state": "OPEN"}, rc=1)
    assert gi.fetch_issue("#1", repo_nwo="o/r") is None
    (tmp_path / "rc").unlink()
    (tmp_path / "out").write_text("not json")
    assert gi.fetch_issue("#1", repo_nwo="o/r") is None
    (tmp_path / "out").write_text("[]")
    assert gi.fetch_issue("#1", repo_nwo="o/r") is None


def test_fetch_issues_dedups_and_isolates(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, {"state": "OPEN"})
    r = gi.fetch_issues(["#1", "#1", "bad"], repo_nwo="o/r")
    assert list(r) == ["#1", "bad"]
    assert r["#1"]["number"] == 1 and r["bad"] is None
    assert len(calls(log)) == 1
    assert gi.fetch_issues([]) == {}


def test_missing_gh_degrades(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert gi.fetch_issue("#1", repo_nwo="o/r") is None
    assert gi.add_label("#1", "x", repo_nwo="o/r") is False
    assert gi.close_issue("#1", repo_nwo="o/r") is False
    assert gi.viewer_login() is None
    assert gi.fetch_my_open(["o/r"]) is None


def test_close_issue(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch)
    assert gi.close_issue("#4", repo_nwo="o/r") is True
    assert gi.close_issue("nope") is False
    assert calls(log) == ["|issue close 4 --repo o/r"]
    (tmp_path / "rc").write_text("1")
    assert gi.close_issue("#4", repo_nwo="o/r") is False


def test_add_label(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch)
    assert gi.add_label("a/b#7", "started") is True
    assert gi.add_label("#7", "  ") is False
    assert gi.add_label("junk", "x") is False
    assert calls(log) == ["|issue edit 7 --add-label started --repo a/b"]
    (tmp_path / "rc").write_text("2")
    assert gi.add_label("a/b#7", "started") is False


def test_viewer_login(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, {"login": "octo"})
    assert gi.viewer_login() == "octo"
    assert calls(log) == ["|api user --jq {login: .login}"]
    (tmp_path / "out").write_text('{"login": ""}')
    assert gi.viewer_login() is None
    (tmp_path / "out").write_text('[1]')
    assert gi.viewer_login() is None


def test_fetch_my_open(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, [
        {"number": 5, "title": "A", "repository": {"nameWithOwner": "o/r"},
         "url": "http://u", "updatedAt": "2024-01-01"},
        {"number": 6, "repository": {}},
        {"title": "no number", "repository": {"nameWithOwner": "o/r"}},
        {"number": 7, "repository": {"nameWithOwner": "p/q"}}])
    assert gi.fetch_my_open([]) == []
    assert gi.fetch_my_open(None) == []
    assert gi.fetch_my_open(["", ""]) == []
    assert calls(log) == []
    r = gi.fetch_my_open(["o/r", "p/q"])
    assert r == [
        {"id": "o/r#5", "team": "o/r", "title": "A", "state": "open",
         "url": "http://u", "updated_at": "2024-01-01"},
        {"id": "p/q#7", "team": "p/q", "title": "", "state": "open",
         "url": "", "updated_at": ""}]
    assert calls(log) == ["|search issues --assignee=@me --state=open --limit 100 --repo o/r --repo p/q --json number,title,repository,url,updatedAt"]
    (tmp_path / "out").write_text("{}")
    assert gi.fetch_my_open(["o/r"]) is None


def test_host_from_origin(tmp_path, monkeypatch):
    log = setup(tmp_path, monkeypatch, {"login": "u"})
    repo = tmp_path / "repo"
    (repo / ".git" / "objects").mkdir(parents=True)
    (repo / ".git" / "refs").mkdir()
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (repo / ".git" / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n'
        "\turl = git@ghe.example.org:o/r.git\n")
    assert gi.viewer_login(repo_dir=str(repo)) == "u"
    assert gi.viewer_login() == "u"
    got = calls(log)
    assert got[0].startswith("ghe.example.org|api user")
    assert got[1].startswith("|api user")


def test_pure_helpers():
    assert gi.issue_url("#3", "o/r") == "https://github.com/o/r/issues/3"
    assert gi.issue_url("x/y#3", None) == "https://github.com/x/y/issues/3"
    assert gi.issue_url("#3", None) is None
    assert gi.issue_url("zzz", "o/r") is None
    body = "Closes #1, fixes O/R#2 and resolves x/y#3. Fixed https://github.com/x/y/issues/4\nCloses #1\nsee #9"
    assert gi.parse_github_issue_refs(body, "o/r") == ["#1", "#2", "x/y#3", "x/y#4"]
    assert gi.parse_github_issue_refs("", "o/r") == []
    assert gi.parse_github_issue_refs("mentions #5", "o/r") == []
    assert gi.GITHUB_ISSUE_URL_RE.search("see https://github.com/a/b/issues/12").groups() == ("a/b", "12")
    assert gi.GITHUB_ISSUE_SHORTHAND_RE.fullmatch("GH#7").group(1) == "7"
    assert gi.GITHUB_ISSUE_SHORTHAND_RE.fullmatch("#7") is None
