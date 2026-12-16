import stat

from cockpit.lib import tickets
from cockpit.lib.mcp import list_mcp_servers
from cockpit.lib.slack import is_slack_url, slack_seed
from cockpit.lib.ticket_check import (
    RepoCheck,
    all_buckets,
    bucket_repos,
    check_bucket,
    check_repo,
    format_report,
)


def fake_claude(base, monkeypatch, stdout, code=0):
    d = base / "bin"
    d.mkdir()
    exe = d / "claude"
    exe.write_text("#!/bin/sh\ncat <<'EOT'\n%s\nEOT\nexit %d\n" % (stdout, code))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(d) + ":/bin:/usr/bin")


def test_slack_urls():
    assert is_slack_url("https://acme.slack.com/archives/C123/p1700000000123456?thread_ts=1.2")
    assert is_slack_url("https://app.slack.com/client/T1/C2/thread/x")
    assert not is_slack_url("feature-branch")
    assert not is_slack_url("")
    assert not is_slack_url("see https://acme.slack.com/archives/C1/p1")


def test_slack_seed():
    assert slack_seed("https://acme.slack.com/archives/C123ABC/p1700000000123456?x=1") == "c123abc/1700000000123456"
    assert slack_seed("https://app.slack.com/client/T01/C02/thread/zz") == "t01/c02"
    assert slack_seed("https://example.com/a?b=1#c") == "https://example.com/a"
    assert slack_seed("https://example.com/a#c") == "https://example.com/a"


def test_provider_for():
    assert tickets.provider_for() is None
    assert tickets.provider_for({"tickets": {"provider": "linear"}}).name == tickets.LINEAR.name
    assert tickets.provider_for({"tickets": {"provider": "github"}}).name == "github"
    cfg = {"tickets": {"provider": "linear"}}
    assert tickets.provider_for(cfg, {"tickets": {"provider": "jira"}}).name == "jira"
    assert tickets.provider_for(cfg, {"tickets": {"provider": "trello"}}).name == "trello"
    assert tickets.provider_for({"tickets": {"provider": "bogus"}}) is None
    assert tickets.provider_for({"tickets": {"provider": "none"}}) is None


def test_field_errors():
    assert tickets.tickets_field_errors({"provider": "github", "close_on_merge": True}, "github") == []
    assert tickets.tickets_field_errors({"close_on_merge": "yes"}, "linear") == [
        "tickets.close_on_merge must be true or false, got 'yes'."
    ]
    assert tickets.tickets_field_errors({"mcp_server": None}, "none") == []
    errs = tickets.tickets_field_errors({"bogus": 1}, "none")
    assert len(errs) == 1
    assert errs[0].startswith("tickets has an unknown field 'bogus' for provider 'none' (allowed: ")
    assert tickets.tickets_field_errors({"inbox_states": ["a", 1]}, "github") == [
        "tickets.inbox_states must be a string or a list of strings, got ['a', 1]."
    ]


def test_mcp_listing(tmp_path, monkeypatch):
    fake_claude(
        tmp_path,
        monkeypatch,
        "Checking...\nlinear: https://x/mcp (HTTP) - ✔ Connected\nfoo: npx foo - ! Needs authentication",
    )
    assert list_mcp_servers(repo_dir=str(tmp_path)) == {
        "linear": "connected",
        "foo": "needs authentication",
    }


def test_mcp_failures(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "garbage output", code=0)
    assert list_mcp_servers() is None
    other = tmp_path / "o"
    other.mkdir()
    fake_claude(other, monkeypatch, "linear: x - ok", code=1)
    assert list_mcp_servers() is None
    third = tmp_path / "t"
    third.mkdir()
    monkeypatch.setenv("PATH", str(third))
    assert list_mcp_servers() is None


CFG = {
    "repos": [
        {"name": "a", "path": "/tmp/nonexistent/a", "org": "acme"},
        {"name": "b", "path": "/tmp/nonexistent/b", "org": "acme"},
        {"name": "solo", "path": "/tmp/nonexistent/solo"},
        {"path": "/tmp/nonexistent/x"},
    ]
}


def test_buckets():
    assert all_buckets(CFG) == ["acme", "solo"]
    assert all_buckets({}) == []
    assert [r["name"] for r in bucket_repos(CFG, "acme")] == ["a", "b"]
    assert bucket_repos(CFG, "solo") == [CFG["repos"][2]]
    assert bucket_repos(CFG, "nope") == []
    assert bucket_repos({"repos": None}, "acme") == []


def test_check_repo_no_provider_and_bucket_progress():
    rc = check_repo(CFG, CFG["repos"][0])
    assert rc == RepoCheck(repo="a")
    assert rc.connected is None and rc.credentials == {} and rc.mcp_health is None
    seen = []
    checks = check_bucket(CFG, "acme", on_repo=seen.append)
    assert seen == ["a", "b"]
    assert [c.repo for c in checks] == ["a", "b"]
    assert check_bucket(CFG, "none") == []
    assert check_repo(CFG, CFG["repos"][3]).repo == "x"


def test_format_report():
    assert format_report("acme", []) == (
        "No configured repo files its tickets under 'acme'.\n"
        "The bucket is an org name, or a repo name when the repo declares no org."
    )
    assert format_report("acme", [RepoCheck(repo="a")]) == (
        "a\n  provider: none\n  this repo tracks no tickets — it contributes none"
    )
    full = RepoCheck(
        repo="r",
        provider="linear",
        credentials={"B_KEY": False, "A_KEY": True},
        scopes=["ENG", "OPS"],
        mcp_server="lin",
        connected=True,
        unknown_scopes=["OPS"],
        mcp_health="connected",
    )
    assert format_report("o", [full, RepoCheck(repo="z")]) == "\n".join(
        [
            "r",
            "  provider: linear",
            "  credential A_KEY: set",
            "  credential B_KEY: UNSET",
            "  connection: ok",
            "  scope: ENG, OPS",
            "  scope names: FAIL — the tracker knows no OPS",
            "  mcp server: lin",
            "  mcp reachable: connected",
            "",
            "z",
            "  provider: none",
            "  this repo tracks no tickets — it contributes none",
        ]
    )


def test_format_report_variants():
    base = dict(repo="r", provider="jira", connected=False)
    out = format_report("o", [RepoCheck(**base)])
    assert out.splitlines()[2:] == [
        "  connection: FAIL",
        "  scope: (none declared)",
        "  mcp server: (none declared)",
    ]
    out = format_report(
        "o",
        [RepoCheck(**base, scopes=["P"], unknown_scopes=None, mcp_server="s", mcp_health=None)],
    ).splitlines()
    assert "  scope names: not checked (the tracker couldn't be asked)" in out
    assert "  mcp reachable: not checked (`claude mcp list` could not be read)" in out
    out = format_report("o", [RepoCheck(**base, scopes=["P"], unknown_scopes=[], mcp_server="s", mcp_health="failed")]).splitlines()
    assert "  scope names: ok" in out
    assert "  mcp reachable: failed — Claude Code lists it but cannot use it" in out
    out = format_report("o", [RepoCheck(**base, mcp_server="s", mcp_health="")])
    assert "  mcp reachable: `claude mcp list` does not name it" in out
