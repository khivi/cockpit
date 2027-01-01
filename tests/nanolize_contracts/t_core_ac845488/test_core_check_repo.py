import os
import stat
from typing import Any

from cockpit.lib.mcp import list_mcp_servers
from cockpit.lib.ticket_check import RepoCheck, check_bucket, check_repo, format_report


def fake_claude(tmp_path, monkeypatch, body, code=0):
    b = tmp_path / "bin"
    b.mkdir()
    s = b / "claude"
    log = tmp_path / "calls.log"
    s.write_text(
        f"#!/bin/sh\necho x >> {log}\ncat <<'EOF2'\n{body}\nEOF2\nexit {code}\n"
    )
    s.chmod(s.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(b) + os.pathsep + os.environ.get("PATH", ""))
    return log


def jira_cfg(tmp_path, names):
    repos = [
        {
            "name": n,
            "path": str(tmp_path),
            "tickets": {"provider": "jira", "mcp_server": "lin"},
        }
        for n in names
    ]
    return {"repos": repos}


def test_check_repo_unconfigured_jira_with_mcp_probe(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "lin: https://x (HTTP) - ✔ Connected")
    cfg = jira_cfg(tmp_path, ["a"])
    res = check_repo(cfg, cfg["repos"][0])
    assert res.repo == "a"
    assert res.provider == "jira"
    assert res.connected is False
    assert res.unknown_scopes is None
    assert res.mcp_server == "lin"
    assert res.mcp_health == "connected"
    assert all(isinstance(v, bool) for v in res.credentials.values())


def test_check_repo_mcp_not_listed_vs_unreadable(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "other: x - ✔ Connected")
    cfg = jira_cfg(tmp_path, ["a"])
    assert check_repo(cfg, cfg["repos"][0]).mcp_health == ""
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert check_repo(cfg, cfg["repos"][0]).mcp_health is None


def test_check_bucket_shares_one_probe_per_cwd(tmp_path, monkeypatch):
    log = fake_claude(tmp_path, monkeypatch, "lin: x - ✔ Connected")
    cfg = jira_cfg(tmp_path, ["a", "b"])
    seen: list[str] = []
    res = check_bucket(cfg, "a", on_repo=seen.append)
    assert [c.repo for c in res] == ["a"]
    both = {"repos": [dict(r, org="o") for r in cfg["repos"]]}
    log.unlink(missing_ok=True)
    seen.clear()
    res = check_bucket(both, "o", on_repo=seen.append)
    assert seen == ["a", "b"]
    assert [c.mcp_health for c in res] == ["connected", "connected"]
    assert len(log.read_text().splitlines()) == 1
    cache: dict[Any, Any] = {}
    log.unlink()
    check_repo(both, both["repos"][0], mcp_cache=cache)
    check_repo(both, both["repos"][1], mcp_cache=cache)
    assert len(log.read_text().splitlines()) == 1
    assert list(cache.values()) == [{"lin": "connected"}]


def test_report_for_unconnected_check(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "lin: x - ✔ Connected")
    cfg = jira_cfg(tmp_path, ["a"])
    out = format_report("a", check_bucket(cfg, "a"))
    assert "  provider: jira" in out
    assert "  connection: FAIL" in out
    assert "  mcp reachable: connected" in out


def test_mcp_empty_output_is_empty_dict(tmp_path, monkeypatch):
    fake_claude(tmp_path, monkeypatch, "")
    assert list_mcp_servers(repo_dir=str(tmp_path)) == {}
    assert RepoCheck(repo="x").connected is None
