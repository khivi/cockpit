import json
import os
import stat

import pytest

from cockpit.lib import github_issues as gi


@pytest.fixture
def fakegh(tmp_path):
    """Put a fake `gh` first on PATH; it logs argv+GH_HOST and prints canned output."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    out = tmp_path / "out.txt"
    rc = tmp_path / "rc.txt"
    log = tmp_path / "log.txt"
    out.write_text("{}")
    rc.write_text("0")
    script = bindir / "gh"
    script.write_text(
        "#!/bin/sh\n"
        f'printf "%s|" "$@" >> "{log}"\n'
        f'printf "HOST=%s\\n" "$GH_HOST" >> "{log}"\n'
        f'cat "{out}"\n'
        f'exit $(cat "{rc}")\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    old = os.environ["PATH"]
    os.environ["PATH"] = str(bindir) + os.pathsep + old
    try:

        class F:
            def set(self, data, code=0):
                out.write_text(data if isinstance(data, str) else json.dumps(data))
                rc.write_text(str(code))

            def calls(self):
                return log.read_text().splitlines() if log.exists() else []

        yield F()
    finally:
        os.environ["PATH"] = old


def test_parse_refs_dedup_and_forms():
    body = (
        "Closes #1, fixes o/r#1, Resolves https://github.com/x/y/issues/7\n"
        "closed: #2 and see #99. Fixes other/repo#3"
    )
    assert gi.parse_github_issue_refs(body, "o/r") == [
        "#1",
        "x/y#7",
        "#2",
        "other/repo#3",
    ]
    assert gi.parse_github_issue_refs("", "o/r") == []
    assert gi.parse_github_issue_refs("mentions #5 only", "o/r") == []


def test_parse_refs_oversized_number_dropped():
    body = "Closes https://github.com/o/r/issues/" + "1" * 4301 + "\nCloses #5"
    assert gi.parse_github_issue_refs(body, "o/r") == ["#5"]


def test_issue_url():
    assert gi.issue_url("#5", "o/r") == "https://github.com/o/r/issues/5"
    assert gi.issue_url("a/b#6", None) == "https://github.com/a/b/issues/6"
    assert gi.issue_url("#5", None) is None
    assert gi.issue_url("junk", "o/r") is None


def test_regexes():
    m = gi.GITHUB_ISSUE_URL_RE.search("see https://github.com/o/r.x/issues/12")
    assert m is not None
    assert m.group(1) == "o/r.x" and m.group(2) == "12"
    assert gi.GITHUB_ISSUE_URL_RE.search("https://github.com/o/r/pull/12") is None
    gh42 = gi.GITHUB_ISSUE_SHORTHAND_RE.fullmatch("GH#42")
    assert gh42 is not None and gh42.group(1) == "42"
    i7 = gi.GITHUB_ISSUE_SHORTHAND_RE.fullmatch("i#7")
    assert i7 is not None and i7.group(1) == "7"
    assert gi.GITHUB_ISSUE_SHORTHAND_RE.fullmatch("#7") is None


def test_fetch_issue_normalizes(fakegh):
    fakegh.set(
        {
            "state": "OPEN",
            "labels": [{"name": "Bug"}, {"name": ""}],
            "assignees": [{"login": "al"}, {}],
            "url": "u",
            "title": "T",
        }
    )
    got = gi.fetch_issue("#5", repo_nwo="o/r")
    assert got == {
        "ref": "#5",
        "nwo": "o/r",
        "number": 5,
        "state": "open",
        "labels": ["bug"],
        "assignees": ["al"],
        "url": "u",
        "title": "T",
    }
    assert fakegh.calls() == [
        "issue|view|5|--json|number,state,labels,assignees,url,title|--repo|o/r|HOST="
    ]
    got = gi.fetch_issue("x/y#9", repo_nwo="o/r")
    assert got is not None
    assert got["ref"] == "x/y#9" and got["nwo"] == "x/y"


def test_fetch_issue_failures(fakegh):
    assert gi.fetch_issue("junk") is None
    assert fakegh.calls() == []
    fakegh.set("{}", 1)
    assert gi.fetch_issue("#5", repo_nwo="o/r") is None
    fakegh.set("not json")
    assert gi.fetch_issue("#5", repo_nwo="o/r") is None
    fakegh.set("[]")
    assert gi.fetch_issue("#5", repo_nwo="o/r") is None
    fakegh.set("   ")
    assert gi.fetch_issue("#5", repo_nwo="o/r") is None


def test_fetch_issues_batch_and_failure_then_recovery(fakegh):
    fakegh.set({"state": "CLOSED"})
    res = gi.fetch_issues(["#1", "#1", "bad"], repo_nwo="o/r")
    assert list(res) == ["#1", "bad"]
    assert res["#1"] is not None
    assert res["#1"]["state"] == "closed"
    assert res["bad"] is None
    assert len(fakegh.calls()) == 1
    assert gi.fetch_issues([]) == {}
    fakegh.set("{}", 2)
    assert gi.fetch_issues(["#1"], repo_nwo="o/r") == {"#1": None}


def test_fetch_my_open(fakegh):
    assert gi.fetch_my_open(None) == []
    assert gi.fetch_my_open([""]) == []
    assert fakegh.calls() == []
    fakegh.set(
        [
            {
                "number": 3,
                "title": "A",
                "repository": {"nameWithOwner": "o/r"},
                "url": "u3",
                "updatedAt": "t",
            },
            {"number": 4, "repository": {}},
            {"title": "no number", "repository": {"nameWithOwner": "o/r"}},
        ]
    )
    assert gi.fetch_my_open(["o/r", "p/q"]) == [
        {
            "id": "o/r#3",
            "team": "o/r",
            "title": "A",
            "state": "open",
            "url": "u3",
            "updated_at": "t",
        }
    ]
    assert fakegh.calls()[0].startswith(
        "search|issues|--assignee=@me|--state=open|--limit|100|--repo|o/r|--repo|p/q|"
        "--json|number,title,repository,url,updatedAt|"
    )
    fakegh.set({"not": "list"})
    assert gi.fetch_my_open(["o/r"]) is None
    fakegh.set("[]", 1)
    assert gi.fetch_my_open(["o/r"]) is None


def test_viewer_login(fakegh):
    fakegh.set({"login": "me"})
    assert gi.viewer_login() == "me"
    assert fakegh.calls() == ["api|user|--jq|{login: .login}|HOST="]
    fakegh.set({"login": ""})
    assert gi.viewer_login() is None
    fakegh.set({"login": "me"}, 1)
    assert gi.viewer_login() is None


def test_add_label(fakegh):
    assert gi.add_label("#5", "wip", repo_nwo="o/r") is True
    assert fakegh.calls() == ["issue|edit|5|--add-label|wip|--repo|o/r|HOST="]
    assert gi.add_label("#5", "  ", repo_nwo="o/r") is False
    assert gi.add_label("junk", "wip") is False
    assert len(fakegh.calls()) == 1
    fakegh.set("", 1)
    assert gi.add_label("#5", "wip", repo_nwo="o/r") is False


def test_close_issue_sequence(fakegh):
    assert gi.close_issue("x/y#8", repo_nwo="o/r") is True
    assert fakegh.calls() == ["issue|close|8|--repo|x/y|HOST="]
    assert gi.close_issue("nope") is False
    fakegh.set("", 1)
    assert gi.close_issue("#8", repo_nwo="o/r") is False


def test_missing_gh_degrades(tmp_path):
    old = os.environ["PATH"]
    os.environ["PATH"] = str(tmp_path)
    try:
        assert gi.fetch_issue("#1", repo_nwo="o/r") is None
        assert gi.close_issue("#1", repo_nwo="o/r") is False
        assert gi.add_label("#1", "x", repo_nwo="o/r") is False
        assert gi.viewer_login() is None
        assert gi.fetch_my_open(["o/r"]) is None
    finally:
        os.environ["PATH"] = old


def make_repo(tmp_path, name, url):
    d = tmp_path / name
    (d / ".git" / "objects").mkdir(parents=True)
    (d / ".git" / "refs").mkdir()
    (d / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (d / ".git" / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n' f"\turl = {url}\n"
    )
    return str(d)


def test_host_derived_from_repo_dir(tmp_path, fakegh):
    ghe = make_repo(tmp_path, "ghe", "git@ghe.example.org:o/r.git")
    com = make_repo(tmp_path, "com", "https://github.com/o/r.git")
    fakegh.set({"state": "OPEN"})
    got = gi.fetch_issue("#1", repo_nwo="o/r", repo_dir=ghe)
    assert got is not None and got["state"] == "open"
    assert fakegh.calls()[-1].endswith("|HOST=ghe.example.org")
    gi.fetch_issue("#1", repo_nwo="o/r", repo_dir=com)
    assert fakegh.calls()[-1].endswith("|HOST=")
    gi.fetch_issue("#1", repo_nwo="o/r")
    assert fakegh.calls()[-1].endswith("|HOST=")
