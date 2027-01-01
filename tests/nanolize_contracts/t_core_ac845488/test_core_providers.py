import os
import stat

from cockpit.lib import tickets
from cockpit.lib.mcp import list_mcp_servers
from cockpit.lib.slack import SLACK_URL_RE, slack_seed
from cockpit.lib.ticket_check import (
    RepoCheck,
    all_buckets,
    bucket_repos,
    check_bucket,
    check_repo,
    format_report,
)


def fake_claude(tmp_path, monkeypatch, body, code=0):
    b = tmp_path / "bin"
    b.mkdir()
    s = b / "claude"
    s.write_text(f"#!/bin/sh\ncat <<'EOF2'\n{body}\nEOF2\nexit {code}\n")
    s.chmod(s.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ.get("PATH", ""))


def test_slack_urls():
    assert SLACK_URL_RE.match("https://acme.slack.com/archives/C123/p1700000000123456")
    assert SLACK_URL_RE.match("https://app.slack.com/client/T1/C2/thread/x")
    assert not SLACK_URL_RE.match("some-branch")
    assert not SLACK_URL_RE.match("")
    assert not SLACK_URL_RE.match("see https://acme.slack.com/archives/C1/p1")


def test_slack_seed():
    a = slack_seed(
        "https://acme.slack.com/archives/C123ABC/p1700000000?thread_ts=1&cid=C1"
    )
    assert a == "c123abc/1700000000"
    assert slack_seed("https://acme.slack.com/archives/C123ABC/p1700000000") == a
    assert slack_seed("https://app.slack.com/client/T01/C02/thread/x") == "t01/c02"
    assert slack_seed("https://example.com/x?a=1#f") == "https://example.com/x"


def test_provider_for_selection():
    assert tickets.provider_for({}) is None
    assert tickets.provider_for() is None
    for name, prov in [
        ("linear", tickets.LINEAR),
        ("github", tickets.GITHUB),
        ("jira", tickets.JIRA),
        ("trello", tickets.TRELLO),
    ]:
        got = tickets.provider_for({"tickets": {"provider": name}})
        assert got is not None
        assert got.name == name == prov.name
    assert tickets.provider_for({"tickets": {"provider": "bogus"}}) is None
    repo = {"name": "r", "path": "/x", "tickets": {"provider": "jira"}}
    resolved = tickets.provider_for({"tickets": {"provider": "linear"}}, repo)
    assert resolved is not None and resolved.name == "jira"


def test_field_errors():
    assert (
        tickets.tickets_field_errors(
            {"provider": "linear", "close_on_merge": True}, "linear"
        )
        == []
    )
    assert tickets.tickets_field_errors({"close_on_merge": "yes"}, "linear") == [
        "tickets.close_on_merge must be true or false, got 'yes'."
    ]
    errs = tickets.tickets_field_errors({"bogus": 1}, "none")
    assert errs == [
        "tickets has an unknown field 'bogus' for provider 'none' "
        "(allowed: close_on_merge, inbox_states, mcp_server)."
    ]
    assert tickets.tickets_field_errors({"mcp_server": ["a"]}, "github") == [
        "tickets.mcp_server must be a string, got ['a']."
    ]
    assert (
        tickets.tickets_field_errors(
            {"inbox_states": ["a", "b"], "mcp_server": None}, "github"
        )
        == []
    )


def test_buckets():
    cfg = {
        "repos": [
            {"name": "a", "path": "/p/a", "org": "o"},
            {"name": "b", "path": "/p/b"},
            {"name": "c", "path": "/p/c", "org": "o"},
        ]
    }
    assert all_buckets(cfg) == ["b", "o"]
    assert [r["name"] for r in bucket_repos(cfg, "o")] == ["a", "c"]
    assert bucket_repos(cfg, "zzz") == []
    assert all_buckets({}) == []
    assert bucket_repos({"repos": None}, "o") == []


def test_check_repo_none_and_bucket_progress():
    cfg = {"repos": [{"name": "a", "path": "/p/a"}, {"path": "/q/base"}]}
    assert check_repo(cfg, cfg["repos"][0]) == RepoCheck(repo="a")
    seen: list[str] = []
    res = check_bucket(cfg, "a", on_repo=seen.append)
    assert seen == ["a"] and [c.repo for c in res] == ["a"]
    assert check_bucket(cfg, "nope") == []
    assert check_repo(cfg, cfg["repos"][1]).repo == "base"


def test_format_report():
    assert format_report("x", []) == (
        "No configured repo files its tickets under 'x'.\n"
        "The bucket is an org name, or a repo name when the repo declares no org."
    )
    assert format_report("a", [RepoCheck(repo="a")]) == (
        "a\n  provider: none\n  this repo tracks no tickets — it contributes none"
    )
    full = RepoCheck(
        repo="r",
        provider="linear",
        credentials={"B": False, "A": True},
        scopes=["ENG"],
        mcp_server="lin",
        connected=True,
        unknown_scopes=["ENG"],
        mcp_health="connected",
    )
    assert format_report("o", [full, RepoCheck(repo="z")]) == "\n".join(
        [
            "r",
            "  provider: linear",
            "  credential A: set",
            "  credential B: UNSET",
            "  connection: ok",
            "  scope: ENG",
            "  scope names: FAIL — the tracker knows no ENG",
            "  mcp server: lin",
            "  mcp reachable: connected",
            "",
            "z",
            "  provider: none",
            "  this repo tracks no tickets — it contributes none",
        ]
    )
    r = RepoCheck(
        repo="r",
        provider="jira",
        connected=False,
        scopes=[],
        mcp_server="s",
        unknown_scopes=None,
        mcp_health="failed",
    )
    out = format_report("o", [r])
    assert "  connection: FAIL" in out
    assert "  scope: (none declared)" in out
    assert "  mcp reachable: failed — Claude Code lists it but cannot use it" in out
    r2 = RepoCheck(
        repo="r",
        provider="jira",
        connected=True,
        scopes=["K"],
        mcp_server="s",
        unknown_scopes=None,
        mcp_health=None,
    )
    out = format_report("o", [r2])
    assert "  scope names: not checked (the tracker couldn't be asked)" in out
    assert "  mcp reachable: not checked (`claude mcp list` could not be read)" in out
    r3 = RepoCheck(
        repo="r",
        provider="jira",
        connected=True,
        scopes=["K"],
        unknown_scopes=[],
        mcp_health="",
    )
    out = format_report("o", [r3])
    assert "  scope names: ok" in out
    assert "  mcp server: (none declared)" in out
    r4 = RepoCheck(repo="r", provider="jira", mcp_server="s", mcp_health="")
    assert "`claude mcp list` does not name it" in format_report("o", [r4])


def test_list_mcp_servers_parses(tmp_path, monkeypatch):
    fake_claude(
        tmp_path,
        monkeypatch,
        "Checking MCP server health...\n\n"
        "lin: https://x/mcp (HTTP) - ✔ Connected\n"
        "gh: npx foo - ✗ Failed to connect",
    )
    assert list_mcp_servers() == {"lin": "connected", "gh": "failed to connect"}
    assert list_mcp_servers(repo_dir=str(tmp_path)) == {
        "lin": "connected",
        "gh": "failed to connect",
    }


def test_list_mcp_servers_none_cases(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "garbage output", code=1)
    assert list_mcp_servers() is None


def test_list_mcp_servers_unrecognised_and_empty(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "garbage output")
    assert list_mcp_servers() is None


def test_list_mcp_servers_missing_binary(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert list_mcp_servers() is None
