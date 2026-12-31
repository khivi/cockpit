"""Tests for `cockpit config inspect` (cockpit/config_cmd.py).

CLI entry-point layer: writes a real (isolated) `config.json` and asserts on
`main()`'s stdout/stderr/exit code — the org merge and `{repo}` expansion
themselves are `lib.config`'s own tests (`tests/lib/test_config.py`), and the
`TicketProvider` strategy table is `lib.tickets`'s. This module only has to
prove it prints what `load_config()` resolved, scopes correctly, and never
lets a credential value reach output.
"""

from __future__ import annotations

import json

import pytest

import cockpit.config_cmd as config_cmd
import cockpit.lib.config as config_mod


def _write_cfg(cfg: dict) -> None:
    config_mod.CONFIG_PATH.write_text(json.dumps(cfg))
    config_mod.reset_config_cache()


def _acme_cfg() -> dict:
    return {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "org": "acme",
                "tickets": {"project": "Auth"},
            },
            {"name": "svc-web", "path": "/b", "org": "acme", "sidebar_color": "Cyan"},
            {"name": "solo", "path": "/c"},
        ],
        "orgs": {
            "acme": {
                "sidebar_color": "Magenta",
                "sidebar_tag": "{repo}",
                "tickets": {"provider": "linear", "keys": ["ACME"]},
            }
        },
    }


def test_default_output_is_the_effective_post_merge_config(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == config_mod.load_config()


def test_org_scalar_inherited_and_repo_still_wins(capsys):
    """`svc-auth` has no `sidebar_color` of its own, so it inherits the org's;
    `svc-web` set its own and keeps it (repo wins outright over an org scalar)."""
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect"]) == 0
    repos = {r["name"]: r for r in json.loads(capsys.readouterr().out)["repos"]}
    assert repos["svc-auth"]["sidebar_color"] == "Magenta"
    assert repos["svc-web"]["sidebar_color"] == "Cyan"
    assert "sidebar_color" not in repos["solo"]


def test_tickets_block_unions_per_field_with_repo_winning(capsys):
    """`svc-auth` sets only `tickets.project`; the org's `provider`/`keys` must
    still show through the merge (one level deep, per-field, repo wins) rather
    than the repo's partial block replacing the org's whole one."""
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect"]) == 0
    repos = {r["name"]: r for r in json.loads(capsys.readouterr().out)["repos"]}
    assert repos["svc-auth"]["tickets"] == {
        "provider": "linear",
        "keys": ["ACME"],
        "project": "Auth",
    }


def test_repo_token_expands_to_each_members_own_name(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect"]) == 0
    repos = {r["name"]: r for r in json.loads(capsys.readouterr().out)["repos"]}
    assert repos["svc-auth"]["sidebar_tag"] == "svc-auth"
    assert repos["svc-web"]["sidebar_tag"] == "svc-web"
    assert "sidebar_tag" not in repos["solo"]


def test_repo_scoping_matches_by_name_case_insensitively(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect", "--repo", "SVC-AUTH"]) == 0
    out = capsys.readouterr().out
    body, _, _tail = out.partition("\n\ntickets.provider:")
    assert json.loads(body)["name"] == "svc-auth"


def test_repo_scoping_falls_back_to_path_basename(capsys):
    """`repo_label`'s contract: no `name` → the path's basename, matching
    `broadcast`'s repo lookup exactly."""
    _write_cfg({"repos": [{"path": "/x/y/no-name-repo"}]})
    assert config_cmd.main(["inspect", "--repo", "no-name-repo"]) == 0
    out = capsys.readouterr().out
    body, _, _tail = out.partition("\n\ntickets.provider:")
    assert json.loads(body)["path"] == "/x/y/no-name-repo"


def test_unknown_repo_exits_2_and_lists_configured_repos(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect", "--repo", "bogus"]) == 2
    err = capsys.readouterr().err
    assert "unknown repo 'bogus'" in err
    assert "solo" in err
    assert "svc-auth" in err
    assert "svc-web" in err


def test_scoped_repo_surfaces_resolved_ticket_provider(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "tickets.provider: linear" in out


def test_scoped_repo_with_no_ticket_provider_reports_none(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["inspect", "--repo", "solo"]) == 0
    out = capsys.readouterr().out
    assert "tickets.provider: none" in out
    assert "credentials:" not in out


def test_credential_env_var_name_is_shown_but_never_its_value(monkeypatch, capsys):
    """The hard constraint: only the env var NAME and a set/unset flag may reach
    output — never `os.environ`'s value. Set a fake token to a sentinel and
    assert the sentinel is absent while the name is present."""
    sentinel = "sk-do-not-print-me-12345"
    monkeypatch.setenv("LINEAR_TEST_TOKEN", sentinel)
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {"provider": "linear", "token_env": "LINEAR_TEST_TOKEN"},
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["inspect", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "LINEAR_TEST_TOKEN: set" in out
    assert sentinel not in out


def test_unset_credential_env_var_is_flagged_unset(monkeypatch, capsys):
    monkeypatch.delenv("LINEAR_UNSET_TOKEN", raising=False)
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {"provider": "linear", "token_env": "LINEAR_UNSET_TOKEN"},
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["inspect", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "LINEAR_UNSET_TOKEN: unset" in out


def test_github_provider_has_no_credential_env_vars(capsys):
    """GitHub authenticates through `gh` — no `credentials:` section at all,
    same shape as `tickets: none`."""
    cfg = {
        "repos": [{"name": "svc-auth", "path": "/a", "tickets": {"provider": "github"}}]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["inspect", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "tickets.provider: github" in out
    assert "credentials:" not in out


def test_a_resolved_tag_prints_as_the_glyph_it_will_render_as(capsys):
    """The sibling of the expansion test above, which round-trips through
    `json.loads` and so would pass with either escaping. A resolved
    `sidebar_tag` is one of the two things this command exists to show, and
    `json.dumps` defaults to `ensure_ascii=True` — which prints the tag you'd
    see in the sidebar back as `\\ud83d\\udee1`, i.e. unreadable exactly where
    it has to be read."""
    cfg = _acme_cfg()
    cfg["orgs"]["acme"]["sidebar_tag"] = "🛡️ {repo}"
    _write_cfg(cfg)
    assert config_cmd.main(["inspect", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "🛡️ svc-auth" in out
    assert "\\ud83d" not in out


# --- `cockpit config tickets` ------------------------------------------------
# The session-facing sibling of `inspect --repo`: same resolution, but it
# defaults to the cwd's repo, because a session knows which worktree it is in
# and not what the config calls the repo.


def test_tickets_prints_provider_and_scope_off_the_provider(capsys):
    """`scope` is `TicketProvider.inbox_scopes`, so `keys` (Linear/Jira) and
    `board` (Trello) both surface without this command knowing which is which."""
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "repo: svc-auth" in out
    assert "provider: linear" in out
    assert "scope: ACME" in out


def test_tickets_reads_the_scope_from_a_trello_board_not_keys(capsys):
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {"provider": "trello", "board": "Platform"},
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "provider: trello" in out
    assert "scope: Platform" in out


def test_tickets_reports_none_and_prints_no_scope_line(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["tickets", "--repo", "solo"]) == 0
    out = capsys.readouterr().out
    assert "provider: none" in out
    assert "scope:" not in out


def test_tickets_prints_an_undeclared_scope_as_such(capsys):
    """GitHub declares no scope — an issue ref carries its own repo — and so
    does a provider whose `keys` the config never set. Both must read as
    'nothing to file into here', never as a blank value."""
    cfg = {
        "repos": [{"name": "svc-auth", "path": "/a", "tickets": {"provider": "github"}}]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    assert "scope: (none declared)" in capsys.readouterr().out


@pytest.mark.covers("tickets.config-verb~1")
def test_tickets_never_prints_a_credential_value(monkeypatch, capsys):
    """The same hard constraint `inspect` carries, re-asserted on the verb a
    session actually runs — both render through `_print_credentials`."""
    sentinel = "sk-do-not-print-me-98765"
    monkeypatch.setenv("LINEAR_TEST_TOKEN", sentinel)
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {
                    "provider": "linear",
                    "keys": ["ACME"],
                    "token_env": "LINEAR_TEST_TOKEN",
                },
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "LINEAR_TEST_TOKEN: set" in out
    assert sentinel not in out


@pytest.mark.covers("tickets.config-verb~1")
def test_tickets_flags_an_unset_credential_var_by_name(monkeypatch, capsys):
    monkeypatch.delenv("LINEAR_TEST_TOKEN", raising=False)
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {
                    "provider": "linear",
                    "keys": ["ACME"],
                    "token_env": "LINEAR_TEST_TOKEN",
                },
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    out = capsys.readouterr().out
    assert "LINEAR_TEST_TOKEN: unset" in out
    assert "LINEAR_TEST_TOKEN: set" not in out


@pytest.mark.covers("tickets.config-cwd~1")
def test_tickets_defaults_to_the_cwd_repo(monkeypatch, capsys):
    _write_cfg(_acme_cfg())
    # The second repo, so code that ignores discover_repo and takes repos[0] fails.
    monkeypatch.setattr(
        config_cmd, "discover_repo", lambda: config_mod.load_config()["repos"][1]
    )
    assert config_cmd.main(["tickets"]) == 0
    out = capsys.readouterr().out
    assert "repo: svc-web" in out
    assert "repo: svc-auth" not in out


@pytest.mark.covers("tickets.config-cwd~1")
def test_tickets_outside_a_configured_repo_exits_2_and_lists_repos(monkeypatch, capsys):
    """Exiting 2 rather than printing `provider: none` — the cwd not being a
    configured repo is a different fact from the repo having no tracker, and
    collapsing them tells a session its tracker is unconfigured when cockpit
    simply does not manage the directory it is standing in."""
    _write_cfg(_acme_cfg())
    monkeypatch.setattr(config_cmd, "discover_repo", lambda: None)
    assert config_cmd.main(["tickets"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "provider: none" not in captured.out
    assert "not inside a configured repo" in captured.err
    assert "svc-auth" in captured.err


def test_tickets_unknown_repo_exits_2_naming_the_verb(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["tickets", "--repo", "bogus"]) == 2
    err = capsys.readouterr().err
    assert "cockpit config tickets: unknown repo 'bogus'" in err
    assert "svc-web" in err


def test_tickets_prints_the_configured_mcp_server(capsys):
    cfg = {
        "repos": [
            {
                "name": "svc-auth",
                "path": "/a",
                "tickets": {
                    "provider": "linear",
                    "keys": ["ACME"],
                    "mcp_server": "linear-acme",
                },
            }
        ]
    }
    _write_cfg(cfg)
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    assert "mcp server: linear-acme" in capsys.readouterr().out


def test_tickets_prints_an_undeclared_mcp_server_as_such(capsys):
    _write_cfg(_acme_cfg())
    assert config_cmd.main(["tickets", "--repo", "svc-auth"]) == 0
    assert "mcp server: (none declared)" in capsys.readouterr().out
