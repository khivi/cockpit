"""gh wrappers driven through a fake `gh` executable placed first on PATH."""

from __future__ import annotations

import json
import stat
import sys

import pytest

from cockpit.lib.gh import (
    fetch_pr_state_for_branch,
    gh_self_user,
    head_is_foreign,
    repo_nwo,
    require_gh,
    self_user_for_host,
    update_pull_request_branch,
)

SCRIPT = """#!{py}
import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "host": os.environ.get("GH_HOST", "")}}) + "\\n")
by_host = os.environ.get("FAKE_GH_BY_HOST")
if by_host is not None:
    m = json.loads(by_host)
    h = os.environ.get("GH_HOST", "")
    if h not in m:
        sys.stderr.write("bad creds\\n")
        sys.exit(1)
    sys.stdout.write(m[h])
    sys.exit(0)
sys.stdout.write(os.environ.get("FAKE_GH_STDOUT", ""))
sys.stderr.write(os.environ.get("FAKE_GH_STDERR", ""))
sys.exit(int(os.environ.get("FAKE_GH_RC", "0")))
"""


@pytest.fixture
def fake_gh(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "gh"
    exe.write_text(SCRIPT.format(py=sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "gh.log"
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("FAKE_GH_LOG", str(log))
    for k in (
        "FAKE_GH_STDOUT",
        "FAKE_GH_STDERR",
        "FAKE_GH_RC",
        "FAKE_GH_BY_HOST",
        "GH_HOST",
    ):
        monkeypatch.delenv(k, raising=False)

    class Fake:
        def respond(self, stdout="", rc=0, stderr=""):
            monkeypatch.setenv("FAKE_GH_STDOUT", stdout)
            monkeypatch.setenv("FAKE_GH_RC", str(rc))
            monkeypatch.setenv("FAKE_GH_STDERR", stderr)

        def by_host(self, mapping):
            monkeypatch.setenv("FAKE_GH_BY_HOST", json.dumps(mapping))

        def calls(self):
            if not log.exists():
                return []
            return [json.loads(x) for x in log.read_text().splitlines()]

    return Fake()


def test_require_gh_exits_when_missing(tmp_path, monkeypatch, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(SystemExit) as ei:
        require_gh()
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert "`gh` CLI not found on PATH" in err
    assert "https://cli.github.com" in err


def test_require_gh_returns_when_present(fake_gh):
    assert require_gh() is None
    assert fake_gh.calls()[0]["argv"] == ["--version"]


def test_fetch_pr_state_for_branch_merged(fake_gh, tmp_path):
    fake_gh.respond('[{"state": "MERGED", "number": 7}]')
    out = fetch_pr_state_for_branch("khivi/x", tmp_path)
    assert out == {"state": "MERGED", "number": 7}
    args = fake_gh.calls()[0]["argv"]
    assert args[:3] == ["pr", "list", "--head"] or args[:2] == ["pr", "list"]
    assert args[args.index("--state") + 1] == "all"
    assert args[args.index("--head") + 1] == "khivi/x"


def test_fetch_pr_state_for_branch_degrades_to_none(fake_gh, tmp_path):
    fake_gh.respond("[]")
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None
    fake_gh.respond("", rc=1)
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None
    fake_gh.respond("not json")
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None


def test_update_branch_short_circuits_without_calling_gh(fake_gh):
    assert update_pull_request_branch("", "abc") == (
        False,
        "missing node id or head oid",
    )
    assert update_pull_request_branch("PR_1", "") == (
        False,
        "missing node id or head oid",
    )
    assert fake_gh.calls() == []


def test_update_branch_graphql_errors(fake_gh):
    fake_gh.respond(json.dumps({"errors": [{"message": "Head ref moved"}]}))
    assert update_pull_request_branch("PR_1", "abc") == (False, "Head ref moved")
    fake_gh.respond(json.dumps({"errors": [{}]}))
    assert update_pull_request_branch("PR_1", "abc") == (False, "graphql error")


def test_update_branch_nonzero_returncode(fake_gh):
    fake_gh.respond("", rc=1, stderr="first\nlast line\n")
    assert update_pull_request_branch("PR_1", "abc") == (False, "last line")
    fake_gh.respond("stdout only", rc=1)
    assert update_pull_request_branch("PR_1", "abc") == (False, "stdout only")
    fake_gh.respond("", rc=1)
    assert update_pull_request_branch("PR_1", "abc") == (False, "gh failed")


def test_update_branch_unparsable_json(fake_gh):
    fake_gh.respond("<html>")
    assert update_pull_request_branch("PR_1", "abc") == (False, "unparsable response")


def test_update_branch_success_and_argv(fake_gh, tmp_path):
    body = {
        "data": {"updatePullRequestBranch": {"pullRequest": {"headRefOid": "new123"}}}
    }
    fake_gh.respond(json.dumps(body))
    assert update_pull_request_branch(
        "PR_1", "old", method="MERGE", repo_dir=tmp_path
    ) == (
        True,
        "new123",
    )
    argv = fake_gh.calls()[0]["argv"]
    assert argv[:3] == ["api", "graphql", "-f"]
    assert "id=PR_1" in argv
    assert "oid=old" in argv
    assert "method=MERGE" in argv
    fake_gh.respond(json.dumps({"data": {}}))
    assert update_pull_request_branch("PR_1", "old") == (True, "")
    fake_gh.respond(json.dumps(body))
    update_pull_request_branch("PR_1", "old")
    assert "method=REBASE" in fake_gh.calls()[-1]["argv"]


def test_update_branch_missing_binary_never_raises(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    ok, detail = update_pull_request_branch("PR_1", "abc")
    assert ok is False
    assert isinstance(detail, str) and detail


def test_update_branch_states_host(fake_gh):
    fake_gh.respond("{}")
    update_pull_request_branch("PR_1", "abc", host="ghe.example.org")
    update_pull_request_branch("PR_1", "abc")
    calls = fake_gh.calls()
    assert calls[0]["host"] == "ghe.example.org"
    assert calls[1]["host"] == ""


def test_repo_nwo_success(fake_gh, tmp_path):
    fake_gh.respond(
        json.dumps(
            {
                "owner": {"login": "khivi"},
                "name": "cockpit",
                "url": "https://github.com/khivi/cockpit",
            }
        )
    )
    assert repo_nwo(tmp_path) == ("khivi", "cockpit")
    assert fake_gh.calls()[0]["argv"][:2] == ["repo", "view"]


def test_repo_nwo_failure_names_repo_dir(fake_gh, tmp_path):
    fake_gh.respond("", rc=1, stderr="not a repo")
    with pytest.raises(RuntimeError, match="not a repo") as ei:
        repo_nwo(tmp_path)
    assert str(tmp_path) in str(ei.value)


def test_self_user_is_resolved_per_host(fake_gh):
    gh_self_user.cache_clear()
    try:
        fake_gh.by_host({"": "khivi\n", "ghe.example.org": "k.helweg\n"})
        assert gh_self_user() == "khivi"
        assert gh_self_user("ghe.example.org") == "k.helweg"
        hosts = [c["host"] for c in fake_gh.calls()]
        assert hosts == ["", "ghe.example.org"]
    finally:
        gh_self_user.cache_clear()


def test_self_user_for_host_degrades_to_empty(fake_gh):
    gh_self_user.cache_clear()
    try:
        fake_gh.by_host({"": "khivi"})
        assert self_user_for_host("ghe.example.org") == ""
        assert self_user_for_host("") == "khivi"
    finally:
        gh_self_user.cache_clear()


@pytest.mark.parametrize(
    "stdout,rc,me,branch,foreign",
    [
        ('[{"author": {"login": "khivi"}}]', 0, "khivi", "khivi/x", False),
        ('[{"author": {"login": "KHIVI"}}]', 0, "khivi", "khivi/x", False),
        (
            '[{"author": {"login": "khivi"}}, {"author": {"login": "other"}}]',
            0,
            "khivi",
            "khivi/x",
            True,
        ),
        ("[]", 0, "khivi", "khivi/x", False),
        ('[{"author": null}]', 0, "khivi", "khivi/x", True),
        ("", 1, "khivi", "khivi/x", True),
        ("not json", 0, "khivi", "khivi/x", True),
        ("[]", 0, "", "khivi/x", True),
        ("[]", 0, "khivi", "", True),
    ],
)
def test_head_is_foreign_fails_closed(
    fake_gh, tmp_path, stdout, rc, me, branch, foreign
):
    fake_gh.respond(stdout, rc=rc)
    assert head_is_foreign(branch, tmp_path, me) is foreign
    calls = fake_gh.calls()
    if calls:
        args = calls[0]["argv"]
        assert args[args.index("--head") + 1] == branch
        assert args[args.index("--state") + 1] == "all"
        assert "-R" not in args


@pytest.mark.parametrize("trunk", ["main", "master"])
def test_head_is_foreign_never_flags_a_trunk_branch(fake_gh, tmp_path, trunk):
    assert head_is_foreign(trunk, tmp_path, "") is False
    assert head_is_foreign(trunk, tmp_path, "khivi") is False
    assert fake_gh.calls() == []
