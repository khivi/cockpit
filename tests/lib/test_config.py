"""Tests for `cockpit/lib/config.py`: config IO, the mod install/migrate/teardown
footprint in ~/.claude/settings.json, and interpreter pinning."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

import cockpit.lib.config as config_mod

DEFAULTS = Path(__file__).resolve().parent.parent.parent / "cockpit" / "defaults"


def _strip_comments(toml_body: str) -> str:
    """Strip `#`-comments so static asserts only see real TOML directives."""
    return "\n".join(line.split("#", 1)[0] for line in toml_body.splitlines())


def test_resolve_theme_validates():
    """resolve_theme accepts only dark|light, defaulting everything else to
    dark so a typo can never blank out the palette."""
    assert config_mod.resolve_theme({"theme": "dark"}) == "dark"
    assert config_mod.resolve_theme({"theme": "light"}) == "light"
    assert config_mod.resolve_theme({"theme": "neon"}) == "dark"
    assert config_mod.resolve_theme({}) == "dark"


def test_resolve_tui_theme_defaults_and_passthrough():
    """tui_theme passes any non-empty string through (validation against the
    registered Textual themes is the App's job); missing/blank → the default."""
    assert config_mod.resolve_tui_theme({"tui_theme": "nord"}) == "nord"
    assert config_mod.resolve_tui_theme({}) == config_mod.TUI_THEME_DEFAULT
    assert (
        config_mod.resolve_tui_theme({"tui_theme": ""}) == config_mod.TUI_THEME_DEFAULT
    )
    assert (
        config_mod.resolve_tui_theme({"tui_theme": 5}) == config_mod.TUI_THEME_DEFAULT
    )


def test_save_tui_theme_roundtrips_and_preserves_keys(tmp_path, monkeypatch):
    """save_tui_theme writes `tui_theme` atomically, keeps every other key, and
    drops the per-process cache so the next load_config() sees it."""
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "a"}], "theme": "light"}
    )
    cockpit_config.save_tui_theme("gruvbox")
    on_disk = json.loads((tmp_path / "config.json").read_text())
    assert on_disk["tui_theme"] == "gruvbox"
    assert on_disk["theme"] == "light"  # untouched
    assert on_disk["repos"] == [{"name": "a"}]
    # Cache was reset → fresh read reflects the write.
    assert cockpit_config.resolve_tui_theme(cockpit_config.load_config()) == "gruvbox"


def test_save_tui_theme_noop_when_unchanged(tmp_path, monkeypatch):
    """An unchanged value doesn't rewrite the file (no churn on the startup
    apply, which sets the theme to whatever is already saved)."""
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tui_theme": "nord"}
    )
    before = (tmp_path / "config.json").stat().st_mtime_ns
    cockpit_config.save_tui_theme("nord")
    after = (tmp_path / "config.json").stat().st_mtime_ns
    assert before == after


from tests.fixtures import (  # noqa: E402
    setup_cockpit_config as _setup_cockpit_config,
)

# ── ensure_state_dirs first-run seeding ─────────────────────────────────────


def test_ensure_state_dirs_seeds_empty_repos_on_first_run(tmp_path, monkeypatch):
    # First run must NOT copy config.example.json — its placeholder repos
    # (fake /absolute/path/to/... paths) would error on every daemon tick
    # forever, since registry.register_cwd only appends.
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "cockpit"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    import importlib

    importlib.reload(config_mod)

    config_mod.ensure_state_dirs()

    on_disk = json.loads((tmp_path / "cockpit" / "config.json").read_text())
    assert on_disk == {"repos": []}


def test_ensure_state_dirs_never_overwrites_existing_config(tmp_path, monkeypatch):
    cockpit_home = tmp_path / "cockpit"
    cockpit_home.mkdir()
    (cockpit_home / "config.json").write_text(json.dumps({"repos": [{"name": "a"}]}))
    monkeypatch.setenv("COCKPIT_HOME", str(cockpit_home))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    import importlib

    importlib.reload(config_mod)

    config_mod.ensure_state_dirs()

    on_disk = json.loads((cockpit_home / "config.json").read_text())
    assert on_disk == {"repos": [{"name": "a"}]}


# ── symlink-aware seeding ───────────────────────────────────────────────────


# ── tickets reader (replaced the old use_linear bool) ───────────────────────


def test_tickets_defaults_none_when_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.tickets() == "none"


def test_tickets_string_shorthand(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "github"}
    )
    assert cockpit_config.tickets() == "github"


def test_tickets_object_provider(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"provider": "github"}}
    )
    assert cockpit_config.tickets() == "github"


def test_tickets_unrecognized_falls_back_to_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "gitlab"}
    )
    assert cockpit_config.tickets() == "none"


def test_repo_tickets_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "linear"}
    )
    assert (
        cockpit_config.repo_tickets(repo_entry={"tickets": {"provider": "github"}})
        == "github"
    )


def test_repo_tickets_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"provider": "github"}}
    )
    assert cockpit_config.repo_tickets(repo_entry={}) == "github"


def test_repo_tickets_defaults_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.repo_tickets(repo_entry={}) == "none"


def test_tickets_field_skips_load_config_when_repo_entry_sets_field(
    tmp_path, monkeypatch
):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})

    def boom():
        raise AssertionError(
            "load_config must not run when the repo block sets the field"
        )

    monkeypatch.setattr(cockpit_config, "load_config", boom)
    assert (
        cockpit_config.repo_tickets(repo_entry={"tickets": {"provider": "github"}})
        == "github"
    )


# ── find_repo_by_nwo (owner/name → registered repo, via origin remote) ──────


def _git_repo_with_remote(tmp_path: Path, monkeypatch, url: str) -> Path:
    import subprocess

    from tests.conftest import _GIT_ENV_LEAKS

    # Strip GIT_DIR etc. from the whole test process — under a pre-push hook
    # they point every git call (ours AND find_repo_by_nwo's) at the OUTER
    # cockpit repo, not the tmp_path repo.
    for var in _GIT_ENV_LEAKS:
        monkeypatch.delenv(var, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
    return repo


def test_find_repo_by_nwo_matches_ssh_remote(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "git@github.com:Owner/Repo.git")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("Owner/Repo")
    assert found is not None
    assert found["name"] == "r"


def test_find_repo_by_nwo_matches_https_remote_no_git_suffix(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "https://github.com/owner/repo")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("owner/repo")
    assert found is not None
    assert found["name"] == "r"


def test_find_repo_by_nwo_case_insensitive(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(
        tmp_path, monkeypatch, "https://github.com/Owner/Repo.git"
    )
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("owner/REPO") is not None


def test_find_repo_by_nwo_no_match_returns_none(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(
        tmp_path, monkeypatch, "https://github.com/owner/repo.git"
    )
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("someone/else") is None


def test_find_repo_by_nwo_skips_missing_path(tmp_path, monkeypatch):
    """A configured repo whose path no longer exists on disk is skipped rather
    than raising from the `git config` subprocess call."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [{"name": "r", "path": str(tmp_path / "gone")}]},
    )
    assert cockpit_config.find_repo_by_nwo("owner/repo") is None


@pytest.mark.covers("spawn.ghe-url~1")
@pytest.mark.parametrize(
    "url",
    [
        "git@x.ghe.com:Owner/Repo.git",
        "https://x.ghe.com/Owner/Repo.git",
        "https://x.ghe.com/Owner/Repo/",
    ],
)
def test_find_repo_by_nwo_matches_on_the_stated_host(tmp_path, monkeypatch, url):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, url)
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("owner/repo", "x.ghe.com")
    assert found is not None
    assert found["name"] == "r"
    assert cockpit_config.find_repo_by_nwo("owner/repo") is None


def test_find_repo_by_nwo_github_com_repo_does_not_match_another_host(
    tmp_path, monkeypatch
):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "git@github.com:o/r.git")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("o/r", "x.ghe.com") is None
    assert cockpit_config.find_repo_by_nwo("o/rx") is None
    assert cockpit_config.find_repo_by_nwo("o/r") is not None


# ── review_command (review_prs first-turn slash command, via skills.review) ─


def test_review_command_defaults_to_unset(tmp_path, monkeypatch):
    """Unset means cockpit's own `review_prose.txt`, never a command it doesn't
    ship — not even Claude Code's built-in `/review`."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.review_command() == ""


def test_review_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"review": "/global-review"}}
    )
    assert (
        cockpit_config.review_command(repo_entry={"skills": {"review": "/pr-review"}})
        == "/pr-review"
    )


def test_review_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"review": "/pr-review"}}
    )
    assert cockpit_config.review_command(repo_entry={}) == "/pr-review"


def test_review_command_blank_falls_through_to_default(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.review_command(repo_entry={"skills": {"review": "  "}}) == ""


# ── plan_command (plan-only first-turn slash command, via skills.plan) ──────


def test_plan_command_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.plan_command() == ""


def test_plan_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"plan": "/plan-global"}}
    )
    assert (
        cockpit_config.plan_command(repo_entry={"skills": {"plan": "/plan-pr"}})
        == "/plan-pr"
    )


def test_plan_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"plan": "/plan-pr"}}
    )
    assert cockpit_config.plan_command(repo_entry={}) == "/plan-pr"


def test_plan_command_blank_falls_through_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.plan_command(repo_entry={"skills": {"plan": "  "}}) == ""


# ── actions_command (Actions-run-URL first-turn slash command, via skills.actions) ─


def test_actions_command_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.actions_command() == ""


def test_actions_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"actions": "/actions-global"}}
    )
    assert (
        cockpit_config.actions_command(
            repo_entry={"skills": {"actions": "/actions-pr"}}
        )
        == "/actions-pr"
    )


def test_actions_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"actions": "/actions-pr"}}
    )
    assert cockpit_config.actions_command(repo_entry={}) == "/actions-pr"


def test_actions_command_blank_falls_through_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert (
        cockpit_config.actions_command(repo_entry={"skills": {"actions": "  "}}) == ""
    )


# ── prompt_prefix (skills.session — first turn of every spawn) ──────────────


def test_prompt_prefix_reads_skills_session(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "skills": {"session": "/session-coordination"}},
    )
    assert cockpit_config.prompt_prefix() == "/session-coordination"


def test_prompt_prefix_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.prompt_prefix() == ""


def test_base_remote_defaults_to_origin(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.base_remote() == "origin"


def test_base_remote_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "base_remote": "up-global"}
    )
    assert (
        cockpit_config.base_remote(repo_entry={"base_remote": "upstream"}) == "upstream"
    )


def test_base_remote_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "base_remote": "upstream"}
    )
    assert cockpit_config.base_remote(repo_entry={}) == "upstream"


def test_base_remote_blank_falls_through_to_default(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.base_remote(repo_entry={"base_remote": "  "}) == "origin"


def test_base_remote_skips_load_config_when_repo_entry_sets_it(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})

    def _no_load():
        raise AssertionError(
            "load_config must not run when repo_entry sets base_remote"
        )

    monkeypatch.setattr(cockpit_config, "load_config", _no_load)
    assert (
        cockpit_config.base_remote(repo_entry={"base_remote": "upstream"}) == "upstream"
    )


# ── statusline_hide ─────────────────────────────────────────────────────────


def test_statusline_hidden_defaults_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.statusline_hidden() == set()


def test_statusline_hidden_reads_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "statusline_hide": ["cost", "session-time"]},
    )
    assert cockpit_config.statusline_hidden() == {"cost", "session-time"}


def test_statusline_hidden_ignores_blanks_and_non_strings(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "statusline_hide": ["cost", "  ", 7]}
    )
    assert cockpit_config.statusline_hidden() == {"cost"}


def test_statusline_hidden_non_list_is_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "statusline_hide": "cost"}
    )
    assert cockpit_config.statusline_hidden() == set()


# ── tickets object: dev_done labels + close_on_merge ────────────────────────


def test_github_dev_done_label_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.github_dev_done() == "ready for review"


def test_github_dev_done_label_object_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"provider": "github", "dev_done": "qa ok"}},
    )
    assert cockpit_config.github_dev_done() == "qa ok"


def test_ticket_close_on_merge_global_default_applies(tmp_path, monkeypatch):
    # A global tickets.close_on_merge applies to a repo whose own block omits it.
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"close_on_merge": True}},
    )
    assert (
        cockpit_config.ticket_close_on_merge(
            repo_entry={"tickets": {"provider": "github"}}
        )
        is True
    )


def test_github_start_label_defaults_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.github_start_label() is None


def test_github_start_label_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "github", "start_label": "accepted"}}
    assert cockpit_config.github_start_label(repo_entry=re) == "accepted"


def test_jira_readers_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.jira_site_url() == ""
    assert cockpit_config.jira_email() == ""
    assert cockpit_config.jira_dev_done() == "Dev Done"
    assert cockpit_config.jira_merge_done() == "Done"


def test_jira_site_url_strips_trailing_slash(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "jira",
                "site_url": "https://acme.atlassian.net/",
            },
        },
    )
    assert cockpit_config.jira_site_url() == "https://acme.atlassian.net"


def test_jira_status_overrides_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {
        "tickets": {
            "provider": "jira",
            "email": "me@acme.com",
            "dev_done": "In Review",
            "merge_done": "Closed",
        }
    }
    assert cockpit_config.jira_email(repo_entry=re) == "me@acme.com"
    assert cockpit_config.jira_dev_done(repo_entry=re) == "In Review"
    assert cockpit_config.jira_merge_done(repo_entry=re) == "Closed"


def test_trello_readers_default_to_empty_string(tmp_path, monkeypatch):
    # No default list name to guess — an unset value means the feature is off.
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_dev_done() == ""
    assert cockpit_config.trello_merge_done() == ""


def test_trello_readers_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "trello",
                "dev_done": "Global Ready",
                "merge_done": "Global Done",
            },
        },
    )
    re = {
        "tickets": {
            "provider": "trello",
            "dev_done": "Ready for Review",
            "merge_done": "Shipped",
        }
    }
    assert cockpit_config.trello_dev_done(repo_entry=re) == "Ready for Review"
    assert cockpit_config.trello_merge_done(repo_entry=re) == "Shipped"


def test_trello_readers_fall_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "trello",
                "dev_done": "Global Ready",
                "merge_done": "Global Done",
            },
        },
    )
    assert cockpit_config.trello_dev_done(repo_entry={}) == "Global Ready"
    assert cockpit_config.trello_merge_done(repo_entry={}) == "Global Done"


def test_trello_boards_defaults_to_empty(tmp_path, monkeypatch):
    # Unset (or blank) means "no repo opted in" — which is what keeps Trello
    # routing at zero network calls for a config that never declares a board,
    # and what keeps an unscoped account out of the ticket inbox.
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_boards() == []
    assert cockpit_config.trello_boards(repo_entry={"tickets": {"board": "  "}}) == []


def test_trello_labels_default_to_empty_which_is_the_boards_default_repo(
    tmp_path, monkeypatch
):
    """Declaring none is meaningful, not merely absent: that repo takes every card
    no sibling's label claims."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_labels() == []
    assert cockpit_config.trello_labels(repo_entry={"tickets": {"label": " "}}) == []


def test_trello_labels_take_a_string_or_a_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_labels(repo_entry={"tickets": {"label": "infra"}}) == [
        "infra"
    ]
    assert cockpit_config.trello_labels(
        repo_entry={"tickets": {"label": [" ops ", "infra", 7, ""]}}
    ) == ["ops", "infra"]


def test_trello_label_resolves_per_field_through_the_org(tmp_path, monkeypatch):
    """The point of the field: the org declares the shared board, one member
    declares the label that separates it from its sibling."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "orgs": {"acme": {"tickets": {"provider": "trello", "board": "Acme"}}},
            "repos": [
                {"name": "app", "path": str(tmp_path / "app"), "org": "acme"},
                {
                    "name": "infra",
                    "path": str(tmp_path / "infra"),
                    "org": "acme",
                    "tickets": {"label": "infra"},
                },
            ],
        },
    )
    cfg = cockpit_config.load_config()
    app, infra = cfg["repos"]
    # The org's board reaches both; only the sibling that asked for it gets a label.
    assert cockpit_config.trello_boards(cfg, app) == ["Acme"]
    assert cockpit_config.trello_boards(cfg, infra) == ["Acme"]
    assert cockpit_config.trello_labels(cfg, app) == []
    assert cockpit_config.trello_labels(cfg, infra) == ["infra"]


def test_trello_boards_repo_over_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"provider": "trello", "board": "Global Board"}},
    )
    assert cockpit_config.trello_boards(repo_entry={}) == ["Global Board"]
    assert cockpit_config.trello_boards(
        repo_entry={"tickets": {"board": "Engineering"}}
    ) == ["Engineering"]


def test_trello_board_takes_a_list_for_a_repo_spanning_several(tmp_path, monkeypatch):
    """A team splits planning, engineering and ops across boards while every card
    on them is the same repo's work."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    entry = {"tickets": {"board": ["Acme", " Acme: Eng ", "", 7]}}
    assert cockpit_config.trello_boards(repo_entry=entry) == ["Acme", "Acme: Eng"]


def test_ticket_inbox_states_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_inbox_states() == []
    assert (
        cockpit_config.ticket_inbox_states(
            repo_entry={"tickets": {"inbox_states": "  "}}
        )
        == []
    )


def test_ticket_inbox_states_string_or_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_inbox_states(
        repo_entry={"tickets": {"inbox_states": "Backlog"}}
    ) == ["Backlog"]
    entry = {"tickets": {"inbox_states": ["Backlog", " Todo ", "", 7]}}
    assert cockpit_config.ticket_inbox_states(repo_entry=entry) == ["Backlog", "Todo"]


def test_ticket_inbox_states_org_declares_repo_overrides(tmp_path, monkeypatch):
    """The user-facing contract: declared once on the org, overridable per repo —
    through the ordinary `apply_org_defaults` per-field merge, no org-aware
    reader."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [
                {"name": "a", "path": "/a", "org": "acme"},
                {
                    "name": "b",
                    "path": "/b",
                    "org": "acme",
                    "tickets": {"inbox_states": ["Todo"]},
                },
            ],
            "orgs": {
                "acme": {"tickets": {"provider": "linear", "inbox_states": ["Backlog"]}}
            },
        },
    )
    cfg = cockpit_config.load_config()
    by_name = {r["name"]: r for r in cfg["repos"]}
    assert cockpit_config.ticket_inbox_states(cfg, by_name["a"]) == ["Backlog"]
    assert cockpit_config.ticket_inbox_states(cfg, by_name["b"]) == ["Todo"]


def test_ticket_close_on_merge_defaults_false(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_close_on_merge() is False


def test_ticket_close_on_merge_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert (
        cockpit_config.ticket_close_on_merge(
            repo_entry={"tickets": {"provider": "github", "close_on_merge": True}}
        )
        is True
    )


def test_linear_dev_done_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "dev_done": "In Review"}}
    assert cockpit_config.linear_dev_done(repo_entry=re) == "In Review"


def test_linear_merge_done_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "merge_done": "Shipped"}}
    assert cockpit_config.linear_merge_done(repo_entry=re) == "Shipped"


def test_linear_team_keys_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "keys": ["PE", "ENG"]}}
    assert cockpit_config.linear_team_keys(repo_entry=re) == ["PE", "ENG"]


# ── use_slack reader ─────────────────────────────────────────────────────────


def test_use_slack_defaults_false_when_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.use_slack() is False


def test_use_slack_returns_true_when_set(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_slack": True}
    )
    assert cockpit_config.use_slack() is True


def test_use_slack_returns_false_when_explicitly_false(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_slack": False}
    )
    assert cockpit_config.use_slack() is False


# ── linear_dev_done reader ─────────────────────────────────────────────


def test_linear_dev_done_state_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.linear_dev_done() == "Dev Done"


def test_linear_dev_done_state_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"dev_done": "In Review"}}
    )
    assert cockpit_config.linear_dev_done() == "In Review"


def test_linear_dev_done_state_uses_passed_cfg_without_disk_read():
    # Passing cfg avoids load_config(); blank/whitespace falls back to default.
    from cockpit.lib import config as cockpit_config

    assert cockpit_config.linear_dev_done({"tickets": {"dev_done": "QA"}}) == "QA"
    assert cockpit_config.linear_dev_done({"tickets": {"dev_done": "  "}}) == "Dev Done"


# ── linear_merge_done reader ───────────────────────────────────────────


def test_linear_merge_done_state_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.linear_merge_done() == "Done"


def test_linear_merge_done_state_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"merge_done": "Shipped"}}
    )
    assert cockpit_config.linear_merge_done() == "Shipped"


def test_linear_merge_done_state_uses_passed_cfg_and_blank_falls_back():
    from cockpit.lib import config as cockpit_config

    assert (
        cockpit_config.linear_merge_done({"tickets": {"merge_done": "Closed"}})
        == "Closed"
    )
    assert cockpit_config.linear_merge_done({"tickets": {"merge_done": "  "}}) == "Done"


# ── ticket_close_on_merge resolution order (per-repo over global) ───────────
#
# The default and the object form are covered above; these pin the per-field
# repo → global walk, which is what `close_on_merge` being a *shared* opt-in
# across all four providers depends on.


def test_ticket_close_on_merge_global_true():
    from cockpit.lib import config as cockpit_config

    assert (
        cockpit_config.ticket_close_on_merge({"tickets": {"close_on_merge": True}})
        is True
    )


def test_ticket_close_on_merge_repo_overrides_global():
    from cockpit.lib import config as cockpit_config

    cfg = {"tickets": {"close_on_merge": True}}
    # Per-repo False wins over a True global.
    assert (
        cockpit_config.ticket_close_on_merge(
            cfg, {"tickets": {"close_on_merge": False}}
        )
        is False
    )
    # And per-repo True wins over a False/absent global.
    assert (
        cockpit_config.ticket_close_on_merge({}, {"tickets": {"close_on_merge": True}})
        is True
    )


def test_ticket_close_on_merge_repo_without_key_falls_back_to_global():
    from cockpit.lib import config as cockpit_config

    cfg = {"tickets": {"close_on_merge": True}}
    assert cockpit_config.ticket_close_on_merge(cfg, {"name": "r"}) is True


# ── find_repos_by_ticket_key ────────────────────────────────────────────────


def _repos_cfg(*repos):
    return {"repos": list(repos)}


def test_find_repos_by_ticket_key_single_match(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["ENG"]},
            },
        ),
    )
    matches = cockpit_config.find_repos_by_ticket_key("PE-1234")
    assert [r["name"] for r in matches] == ["alpha"]


def test_find_repos_by_ticket_key_case_insensitive(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["pe"]},
            }
        ),
    )
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1")] == [
        "alpha"
    ]
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("pe-1")] == [
        "alpha"
    ]


def test_find_repos_by_ticket_key_multiple_matches(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["PE", "ENG"]},
            },
        ),
    )
    names = [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1234")]
    assert names == ["alpha", "beta"]


def test_find_repos_by_ticket_key_no_match(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["ENG"]},
            }
        ),
    )
    assert cockpit_config.find_repos_by_ticket_key("PE-1234") == []


def test_find_repos_by_ticket_key_missing_field(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg({"name": "alpha", "path": "/a"}),
    )
    assert cockpit_config.find_repos_by_ticket_key("PE-1234") == []


def test_find_repos_by_ticket_key_matches_a_jira_project_key(tmp_path, monkeypatch):
    # A Jira project key is the same prefix-in-the-identifier shape as a Linear
    # team key, so it routes through the same `tickets.keys` lookup.
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "jira", "keys": ["PROJ"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
        ),
    )
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PROJ-123")] == [
        "alpha"
    ]
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1")] == [
        "beta"
    ]


def test_find_repos_by_ticket_key_rejects_non_ticket_identifier(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            }
        ),
    )
    assert cockpit_config.find_repos_by_ticket_key("not-a-key") == []
    assert cockpit_config.find_repos_by_ticket_key("PE-") == []
    assert cockpit_config.find_repos_by_ticket_key("HTTP-200") == []


# ---- legacy hook removal helpers ----------------------------------------------


def _cmds(data: dict, event: str) -> list[str]:
    out = []
    for group in data["hooks"].get(event, []):
        for h in group.get("hooks", []):
            out.append(h["command"])
    return out


def test_is_cockpit_hook_group_requires_command_boundary():
    # A real cockpit hook matches; an unrelated command that merely mentions
    # the phrase as a substring (e.g. an echo) must NOT be swept up as ours.
    assert config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "cockpit idle-pill stop || true"}]}
    )
    assert config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "  cockpit statusline || true"}]}
    )
    assert not config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "echo cockpit statusline is neat"}]}
    )
    assert not config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "cockpit-statusline-wrapper"}]}
    )


def test_save_config_value_backs_up_corrupt_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{ this is not json")
    monkeypatch.setattr(config_mod, "CONFIG_PATH", cfg)
    monkeypatch.setattr(config_mod, "COCKPIT_HOME", tmp_path)
    monkeypatch.setattr(config_mod, "CACHE_DIR", tmp_path / "cache")
    config_mod.reset_config_cache()
    config_mod.save_config_value("tool", "cmux")
    # Corrupt original preserved under .corrupt; fresh config has the new key.
    assert (tmp_path / "config.json.corrupt").read_text() == "{ this is not json"
    assert json.loads(cfg.read_text()) == {"tool": "cmux"}


# ---- teardown (cockpit teardown → reverse the setup writes) ------------------


def test_uninstall_claude_commands_noop_when_absent(tmp_path):
    commands_dir = tmp_path / "commands"
    assert config_mod.uninstall_claude_commands(commands_dir) is False


def test_uninstall_claude_hooks_noop_when_absent(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"command": "keep-me"}}))
    assert config_mod.uninstall_claude_hooks(settings) is False
    assert not list(tmp_path.glob("settings.json.bak.*"))


def test_clear_cockpit_statusline_removes_only_cockpit(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "statusLine": {
                    "type": "command",
                    "command": "/x/py -m cockpit.cli statusline",
                }
            }
        )
    )
    assert config_mod.clear_cockpit_statusline(settings) is True
    assert "statusLine" not in json.loads(settings.read_text())
    assert list(tmp_path.glob("settings.json.bak.*"))


def test_clear_cockpit_statusline_keeps_user_statusline(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"command": "my-own-status"}}))
    assert config_mod.clear_cockpit_statusline(settings) is False
    assert json.loads(settings.read_text())["statusLine"] == {
        "command": "my-own-status"
    }


_CMUX_ROW_ON = '{\n  "sidebar": {\n    "showPullRequests": true\n  }\n}\n'


@pytest.fixture
def tmp_home(tmp_path, monkeypatch):
    """Point `Path.home()` at a tmp dir so teardown's default paths land in it."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # cmux's `reload-config` shells out; keep it from reaching a live backend.
    monkeypatch.setattr("cockpit.lib.cmux_config._reload", lambda: None)
    return home


def test_teardown_claude_integration_with_nothing_installed(tmp_home, capsys):
    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    assert "no cockpit claude integration found — nothing to remove" in out
    assert "left in place (remove by hand if wanted)" in out
    assert not (tmp_home / ".claude" / "settings.json").exists()


def test_teardown_claude_integration_restores_native_pr_row(tmp_home, capsys):
    from cockpit.lib.cmux_config import MARKER, cmux_config_path, disable_native_pr_row

    cmux_json = cmux_config_path()
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(_CMUX_ROW_ON)
    disable_native_pr_row()
    assert MARKER in cmux_json.read_text()
    capsys.readouterr()

    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    assert MARKER not in cmux_json.read_text()
    assert '"showPullRequests": true' in cmux_json.read_text()
    assert "restored cmux's native sidebar PR row" in out
    assert "nothing to remove" not in out


# ---- stable_python (brew-upgrade-proof interpreter pin) ----


def test_stable_python_maps_brew_cellar_to_opt(tmp_path):
    opt_py = tmp_path / "opt" / "cockpit" / "libexec" / "bin" / "python"
    opt_py.parent.mkdir(parents=True)
    opt_py.touch()
    cellar_py = f"{tmp_path}/Cellar/cockpit/4.2.1/libexec/bin/python"
    assert config_mod.stable_python(cellar_py) == str(opt_py)


def test_stable_python_keeps_cellar_path_when_opt_link_is_missing(tmp_path):
    cellar_py = f"{tmp_path}/Cellar/cockpit/4.2.1/libexec/bin/python"
    assert config_mod.stable_python(cellar_py) == cellar_py


def test_stable_python_leaves_non_brew_interpreter_alone():
    assert (
        config_mod.stable_python("/repo/.venv/bin/python") == "/repo/.venv/bin/python"
    )


# ---- orgs: per-repo defaults merged at load ---------------------------------


def _acme_cfg() -> dict:
    return {
        "repos": [
            {"name": "svc-auth", "path": "/a", "org": "acme"},
            {"name": "svc-web", "path": "/b", "org": "acme", "sidebar_color": "Cyan"},
            {"name": "solo", "path": "/c"},
        ],
        "orgs": {
            "acme": {
                "sidebar_color": "Magenta",
                "use_worktree": False,
                "tickets": {"provider": "github"},
            }
        },
    }


def test_apply_org_defaults_fills_unset_keys_and_the_repo_always_wins():
    cfg = config_mod.apply_org_defaults(_acme_cfg())
    auth, web, solo = cfg["repos"]
    # Unset on the repo → inherited, which is the whole point: one colour and one
    # use_worktree per org instead of per small repo.
    assert auth["sidebar_color"] == "Magenta"
    assert auth["use_worktree"] is False
    assert auth["tickets"] == {"provider": "github"}
    # Set on the repo → untouched (repo → org → global → default).
    assert web["sidebar_color"] == "Cyan"
    assert web["use_worktree"] is False
    # No org → nothing inherited.
    assert "sidebar_color" not in solo and "use_worktree" not in solo


def test_org_repo_token_tag_expands_to_each_member_s_own_name():
    """The whole point of the token: a *literal* org tag labels the org, so every
    member still reads alike — which is the ambiguity tagging exists to remove.
    A repo's own tag still wins, so `{repo}` is the fallback and a short literal
    is the override."""
    cfg: dict = {
        "repos": [
            {"name": "svc-core", "path": "/a", "org": "acme"},
            {"name": "svc-core-infra", "path": "/b", "org": "acme"},
            {
                "name": "svc-lab-cluster",
                "path": "/c",
                "org": "acme",
                "sidebar_tag": "lab",
            },
            {"path": "/d/unnamed", "org": "acme"},
            {"name": "solo", "path": "/e"},
        ],
        "orgs": {"acme": {"sidebar_tag": "{repo}"}},
    }
    config_mod.expand_sidebar_tags(config_mod.apply_org_defaults(cfg))
    tags = [r.get("sidebar_tag") for r in cfg["repos"]]
    # Inherited-and-expanded, inherited-and-expanded, repo override, path
    # basename when the repo has no name, untouched (no org).
    assert tags == ["svc-core", "svc-core-infra", "lab", "unnamed", None]


def test_expand_sidebar_tags_leaves_a_literal_tag_alone():
    cfg: dict = {"repos": [{"name": "a", "path": "/a", "sidebar_tag": "os"}]}
    config_mod.expand_sidebar_tags(cfg)
    assert cfg["repos"][0]["sidebar_tag"] == "os"


def test_load_config_expands_the_repo_token(tmp_path, monkeypatch):
    """It has to run inside `load_config`, or the five `repo_entry.get(
    "sidebar_tag")` readers each see the raw token and every workspace is
    named `{repo}·<branch>`."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    importlib.reload(config_mod)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "repos": [{"name": "svc-auth", "path": "/a", "org": "acme"}],
                "orgs": {"acme": {"sidebar_tag": "{repo}"}},
            }
        )
    )
    cfg = config_mod.load_config()
    assert cfg["repos"][0]["sidebar_tag"] == "svc-auth"


def test_apply_org_defaults_is_idempotent():
    # validate_config re-applies it on a config load_config already merged, so a
    # second pass must be a no-op rather than re-deriving anything.
    once = config_mod.apply_org_defaults(_acme_cfg())
    twice = config_mod.apply_org_defaults(json.loads(json.dumps(once)))
    assert twice == once


def test_apply_org_defaults_merges_blocks_per_field_with_the_repo_winning():
    # A block-valued key unions one level deep — the same per-field granularity
    # `_tickets_field` already gives repo-over-global.
    cfg: dict = {
        "repos": [
            {
                "name": "r",
                "path": "/r",
                "org": "acme",
                "tickets": {"keys": ["OWN"], "close_on_merge": False},
            }
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "keys": ["ORG"],
                    "close_on_merge": True,
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    assert cfg["repos"][0]["tickets"] == {
        "provider": "linear",  # only the org sets it → inherited
        "keys": ["OWN"],  # both set it → repo wins
        "close_on_merge": False,  # repo's False is a value, not "unset"
    }


def test_apply_org_defaults_keeps_org_routing_fields_when_a_repo_adds_project():
    # The regression this merge depth exists for: `tickets.project` is the one
    # field meant to be per-repo *inside* an org. Under a whole-block override the
    # repo would silently lose the org's `keys` (stops matching its own team) and
    # `api_key_env` (reads the wrong credential).
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {
                "name": "b",
                "path": "/b",
                "org": "acme",
                "tickets": {"project": "Payments API"},
            },
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "keys": ["ENG"],
                    "token_env": "LINEAR_API_KEY_ACME",
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    a, b = cfg["repos"]
    assert config_mod.linear_team_keys(cfg, b) == ["ENG"]
    assert config_mod.linear_token_env(cfg, b) == "LINEAR_API_KEY_ACME"
    assert config_mod.linear_project(cfg, b) == "Payments API"
    # ...and the sibling that set nothing is unaffected in either direction.
    assert config_mod.linear_team_keys(cfg, a) == ["ENG"]
    assert config_mod.linear_project(cfg, a) is None


def test_apply_org_defaults_never_aliases_the_orgs_block_across_siblings():
    # One org block is shared by every member; handing out the same object would
    # make a later mutation of one repo's block hit all its siblings'.
    org_block = {"provider": "linear", "keys": ["ENG"]}
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {"name": "b", "path": "/b", "org": "acme"},
        ],
        "orgs": {"acme": {"tickets": org_block}},
    }
    config_mod.apply_org_defaults(cfg)
    a, b = cfg["repos"]
    assert a["tickets"] is not b["tickets"]
    assert a["tickets"] is not org_block
    a["tickets"]["keys"] = ["MUTATED"]
    assert b["tickets"]["keys"] == ["ENG"]
    assert org_block["keys"] == ["ENG"]


def test_apply_org_defaults_block_merge_is_idempotent():
    # validate_config re-applies the merge on an already-merged config; a second
    # union of a block with itself must not drift.
    cfg: dict = {
        "repos": [
            {"name": "r", "path": "/r", "org": "acme", "tickets": {"keys": ["OWN"]}}
        ],
        "orgs": {"acme": {"tickets": {"provider": "linear", "keys": ["ORG"]}}},
    }
    once = config_mod.apply_org_defaults(cfg)
    twice = config_mod.apply_org_defaults(json.loads(json.dumps(once)))
    assert twice == once
    assert twice["repos"][0]["tickets"]["keys"] == ["OWN"]


def test_apply_org_defaults_scalar_still_wins_whole():
    # Only *block* values union; a scalar the repo sets is untouched.
    cfg: dict = {
        "repos": [{"name": "r", "path": "/r", "org": "acme", "sidebar_color": "Cyan"}],
        "orgs": {"acme": {"sidebar_color": "Magenta", "use_worktree": False}},
    }
    config_mod.apply_org_defaults(cfg)
    assert cfg["repos"][0]["sidebar_color"] == "Cyan"
    assert cfg["repos"][0]["use_worktree"] is False


@pytest.mark.covers("orgs.merge~1")
def test_apply_org_defaults_does_not_descend_into_a_nested_dict():
    cfg: dict = {
        "repos": [
            {
                "name": "r",
                "path": "/r",
                "org": "acme",
                "tickets": {"extra": {"repo_inner": "own"}},
            }
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "extra": {"org_inner": "shared", "repo_inner": "org"},
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    tickets = cfg["repos"][0]["tickets"]
    assert tickets["provider"] == "linear"  # unset on the repo → inherited
    # A recursive merge would yield {"org_inner": "shared", "repo_inner": "own"}.
    # One level deep, the repo's nested dict is one opaque value and wins whole.
    assert tickets["extra"] == {"repo_inner": "own"}

    # The fresh-dict rule applies at the same depth: mutating the repo's merged
    # nested dict must not reach the org block (or a sibling repo's copy of it).
    tickets["extra"]["repo_inner"] = "mutated"
    assert cfg["orgs"]["acme"]["tickets"]["extra"] == {
        "org_inner": "shared",
        "repo_inner": "org",
    }


def test_apply_org_defaults_tolerates_missing_and_malformed_orgs():
    # Runs before preflight validates, so a dangling reference or a non-string
    # org must be skipped, never raise (an unhashable org key would TypeError).
    cfg = {
        "repos": [
            {"name": "a", "path": "/a", "org": "nope"},
            {"name": "b", "path": "/b", "org": {"not": "a name"}},
            {"name": "c", "path": "/c"},
        ],
        "orgs": {"acme": {"sidebar_color": "Blue"}},
    }
    assert config_mod.apply_org_defaults(cfg)["repos"] == cfg["repos"]
    assert config_mod.apply_org_defaults({"repos": [{"name": "a", "org": "x"}]})


@pytest.mark.covers("orgs.not-persisted~1")
def test_load_config_merges_org_defaults(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(_acme_cfg()))
    monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
    config_mod.reset_config_cache()
    repos = config_mod.load_config()["repos"]
    assert repos[0]["sidebar_color"] == "Magenta"
    # The merge is in-memory only: the writers re-read config.json from disk, so
    # an inherited value must never be persisted back onto the repo entry.
    assert "sidebar_color" not in json.loads(path.read_text())["repos"][0]
    config_mod.reset_config_cache()


@pytest.mark.covers("orgs.not-persisted~1")
@pytest.mark.parametrize(
    "write",
    [
        lambda: config_mod.save_config_value("autoclose_age_days", 7),
        lambda: config_mod.save_tui_theme("nord"),
    ],
    ids=["save_config_value", "save_tui_theme"],
)
def test_config_writers_never_persist_org_inherited_values(
    tmp_path, monkeypatch, write
):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(_acme_cfg()))
    monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
    monkeypatch.setattr(config_mod, "ensure_state_dirs", lambda: None)
    config_mod.reset_config_cache()
    # The merged view shows the inherited values...
    assert config_mod.load_config()["repos"][0]["sidebar_color"] == "Magenta"
    write()  # ...then a real writer persists config.json.
    disk = json.loads(path.read_text())
    assert disk["repos"][0] == {"name": "svc-auth", "path": "/a", "org": "acme"}
    assert disk["repos"][2] == {"name": "solo", "path": "/c"}
    assert disk["orgs"] == _acme_cfg()["orgs"]
    config_mod.reset_config_cache()


def test_repos_grouped_by_org_clumps_members_at_the_first_members_position():
    cfg = {
        "repos": [
            {"name": "acme-1", "org": "acme"},
            {"name": "solo"},
            {"name": "env-1", "org": "envesya"},
            {"name": "acme-2", "org": "acme"},
            {"name": "env-2", "org": "envesya"},
        ]
    }
    assert [r["name"] for r in config_mod.repos_grouped_by_org(cfg)] == [
        "acme-1",
        "acme-2",
        "solo",
        "env-1",
        "env-2",
    ]


def test_repos_grouped_by_org_leaves_an_org_less_config_untouched():
    cfg = {"repos": [{"name": "c"}, {"name": "a"}, {"name": "b"}]}
    assert config_mod.repos_grouped_by_org(cfg) == cfg["repos"]
    assert config_mod.repos_grouped_by_org({}) == []


# ── ticket-credential env-*name* indirection (per-org credentials) ───────────


def test_credential_env_name_readers_default_to_todays_env_vars():
    # Absent config must be byte-identical to the pre-indirection behaviour.
    assert config_mod.linear_token_env({}, None) == "LINEAR_API_KEY"
    assert config_mod.jira_token_env({}, None) == "JIRA_API_TOKEN"
    assert config_mod.trello_key_env({}, None) == "TRELLO_API_KEY"
    assert config_mod.trello_token_env({}, None) == "TRELLO_API_TOKEN"


def test_credential_env_names_resolve_per_field_repo_over_global():
    cfg = {"tickets": {"provider": "linear", "token_env": "LINEAR_GLOBAL"}}
    repo = {"tickets": {"token_env": "LINEAR_REPO"}}
    assert config_mod.linear_token_env(cfg, repo) == "LINEAR_REPO"
    # A repo block that omits the field still inherits the global one — the
    # per-field chain, not whole-block replacement.
    assert config_mod.linear_token_env(cfg, {"tickets": {"keys": ["PE"]}}) == (
        "LINEAR_GLOBAL"
    )


def test_credential_env_name_inherited_from_the_org_block():
    # The headline case: two orgs, two Linear workspaces, two credentials — and
    # no org-aware machinery, just `_tickets_field` over the merged repo entry.
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {"name": "b", "path": "/b", "org": "globex"},
            {"name": "c", "path": "/c"},
        ],
        "orgs": {
            "acme": {"tickets": {"provider": "linear", "token_env": "LIN_ACME"}},
            "globex": {"tickets": {"provider": "linear", "token_env": "LIN_GLOBEX"}},
        },
    }
    config_mod.apply_org_defaults(cfg)
    a, b, c = cfg["repos"]
    assert config_mod.linear_token_env(cfg, a) == "LIN_ACME"
    assert config_mod.linear_token_env(cfg, b) == "LIN_GLOBEX"
    assert config_mod.linear_token_env(cfg, c) == "LINEAR_API_KEY"


def test_org_credential_names_cover_jira_and_trello_too():
    cfg: dict = {
        "repos": [
            {"name": "j", "path": "/j", "org": "jira-org"},
            {"name": "t", "path": "/t", "org": "trello-org"},
        ],
        "orgs": {
            "jira-org": {"tickets": {"provider": "jira", "token_env": "JIRA_ACME"}},
            "trello-org": {
                "tickets": {
                    "provider": "trello",
                    "key_env": "TRELLO_K_ACME",
                    "token_env": "TRELLO_T_ACME",
                }
            },
        },
    }
    config_mod.apply_org_defaults(cfg)
    j, t = cfg["repos"]
    assert config_mod.jira_token_env(cfg, j) == "JIRA_ACME"
    assert config_mod.trello_key_env(cfg, t) == "TRELLO_K_ACME"
    assert config_mod.trello_token_env(cfg, t) == "TRELLO_T_ACME"


def test_credential_value_resolvers_read_the_named_env_var(monkeypatch):
    monkeypatch.setenv("LIN_ACME", "lin_secret")
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    repo = {"tickets": {"provider": "linear", "token_env": "LIN_ACME"}}
    assert config_mod.linear_api_key({}, repo) == "lin_secret"
    # Unset named var → empty (feature off), never a fall-through to the default.
    other = {"tickets": {"provider": "linear", "token_env": "LIN_MISSING"}}
    monkeypatch.setenv("LINEAR_API_KEY", "default_secret")
    assert config_mod.linear_api_key({}, other) == ""


def test_credential_value_resolvers_cover_jira_and_trello(monkeypatch):
    monkeypatch.setenv("JIRA_T", "jira_secret")
    monkeypatch.setenv("TRELLO_K", "trello_key")
    monkeypatch.setenv("TRELLO_T", "trello_token")
    repo = {
        "tickets": {
            "provider": "trello",
            "key_env": "TRELLO_K",
            "token_env": "TRELLO_T",
        }
    }
    assert config_mod.trello_api_key({}, repo) == "trello_key"
    assert config_mod.trello_api_token({}, repo) == "trello_token"
    assert config_mod.jira_api_token({}, {"tickets": {"token_env": "JIRA_T"}}) == (
        "jira_secret"
    )


def test_credential_env_names_unions_repos_orgs_globals_and_defaults():
    cfg = {
        "tickets": {"provider": "linear", "token_env": "LIN_GLOBAL"},
        "repos": [{"name": "r", "path": "/r", "tickets": {"token_env": "JIRA_REPO"}}],
        "orgs": {"acme": {"tickets": {"key_env": "TRELLO_ORG"}}},
    }
    names = config_mod.credential_env_names(cfg)
    assert {"LIN_GLOBAL", "JIRA_REPO", "TRELLO_ORG"} <= names
    # The four defaults are always credential-bearing, whatever a repo overrides.
    assert {
        "LINEAR_API_KEY",
        "JIRA_API_TOKEN",
        "TRELLO_API_KEY",
        "TRELLO_API_TOKEN",
    } <= names
    # Names only — no values anywhere near this.
    assert all(isinstance(n, str) and n for n in names)


def test_credential_env_names_tolerates_a_malformed_config():
    # Runs on whatever load_config returned; a junk repos/orgs entry must not
    # raise (preflight is what rejects it).
    names = config_mod.credential_env_names({"repos": ["junk"], "orgs": "junk"})
    assert "LINEAR_API_KEY" in names


@pytest.mark.covers("config.tmp-suffix~2")
def test_atomic_write_uses_a_pid_scoped_temp(tmp_path, monkeypatch):
    """A fixed `<name>.tmp` is shared scratch. Several cockpit processes write
    these files concurrently (daemon, `cockpit close`, a detached `cockpit
    new`), so two of them would write one path and `os.replace` it in turn —
    the loser's whole content landing under the winner's name. `os.replace`
    prevents a *torn* file, not a wrong one."""
    dest = tmp_path / "config.json"
    seen: list[str] = []
    real_replace = config_mod.os.replace

    def _spy(src, dst):
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", _spy)
    config_mod._atomic_write_text(dest, "one\n")

    assert dest.read_text() == "one\n"
    assert seen == [f"config.json.tmp.{os.getpid()}.{threading.get_ident()}"]


def test_atomic_write_temps_do_not_collide_across_processes(tmp_path, monkeypatch):
    """The property that matters: two writers never share a scratch path."""
    dest = tmp_path / "config.json"
    temps: set[str] = set()

    for pid in (111, 222):
        monkeypatch.setattr(config_mod.os, "getpid", lambda pid=pid: pid)
        real_replace = config_mod.os.replace

        def _spy(src, dst, _r=real_replace):
            temps.add(Path(src).name)
            _r(src, dst)

        monkeypatch.setattr(config_mod.os, "replace", _spy)
        config_mod._atomic_write_text(dest, f"{pid}\n")

    assert len(temps) == 2


def test_atomic_write_leaves_no_temp_behind_when_the_write_fails(tmp_path, monkeypatch):
    """On a synced directory litter is uploaded and propagated to every other
    machine, so a failed write must not strand its scratch file."""
    dest = tmp_path / "config.json"

    def _boom(src, dst):
        raise OSError("sync client says no")

    monkeypatch.setattr(config_mod.os, "replace", _boom)
    with pytest.raises(OSError):
        config_mod._atomic_write_text(dest, "x\n")

    assert list(tmp_path.iterdir()) == []


def test_runtime_dir_does_not_follow_cockpit_home(tmp_path, monkeypatch):
    """The invariant of the split. COCKPIT_HOME is host-neutral and commonly
    synced (Dropbox/iCloud/Drive); the pidfile is a bare integer and a
    close-request's `ref` is a cmux workspace id, so both mean a different
    thing on a different machine. If the runtime dir tracked COCKPIT_HOME,
    syncing one would sync the other and two machines could drain each other's
    teardown queue."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "synced-home"))
    monkeypatch.delenv("COCKPIT_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    reloaded = importlib.reload(config_mod)
    try:
        assert tmp_path / "xdg-state" / "cockpit" == reloaded.COCKPIT_RUNTIME_DIR
        assert reloaded.PID_FILE.parent == reloaded.COCKPIT_RUNTIME_DIR
        assert tmp_path / "synced-home" not in reloaded.PID_FILE.parents
    finally:
        # undo() first: reloading while the test's env is still set would
        # re-derive COCKPIT_HOME/CONFIG_PATH/CACHE_DIR onto a tmp_path that is
        # deleted after this test, leaking them into every later test here.
        monkeypatch.undo()
        importlib.reload(config_mod)


def test_runtime_dir_defaults_under_local_state(tmp_path, monkeypatch):
    """Not $TMPDIR, where FLAT_CACHE_DIR lives: the pidfile is an IPC
    rendezvous between the daemon and the `cockpit close`/`cockpit new` CLIs,
    and TMPDIR resolves differently per launch context (/var/folders/... from a
    login shell, /tmp under launchd), so the two would look in different
    places."""
    import importlib

    monkeypatch.delenv("COCKPIT_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    reloaded = importlib.reload(config_mod)
    try:
        assert (
            tmp_path / "home" / ".local" / "state" / "cockpit"
        ) == reloaded.COCKPIT_RUNTIME_DIR
    finally:
        monkeypatch.undo()
        importlib.reload(config_mod)


def test_ensure_state_dirs_creates_the_runtime_dir(tmp_path, monkeypatch):
    """`claim_pidfile` calls this before writing; without the mkdir a fresh
    install fails on a missing directory instead of starting."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COCKPIT_RUNTIME_DIR", str(tmp_path / "runtime"))
    reloaded = importlib.reload(config_mod)
    try:
        reloaded.ensure_state_dirs()
        assert (tmp_path / "runtime").is_dir()
    finally:
        monkeypatch.undo()
        importlib.reload(config_mod)


@pytest.mark.covers("spawn.deny-tools~1")
def test_deny_tools_unions_global_and_repo_so_a_repo_cannot_reenable():
    cfg = {"deny_tools": ["mcp__slack", " "], "repos": []}
    repo = {"deny_tools": ["WebFetch", "mcp__slack"]}
    assert config_mod.deny_tools(cfg, repo) == ["mcp__slack", "WebFetch"]
    assert config_mod.deny_tools(cfg, None) == ["mcp__slack"]
    assert config_mod.deny_tools({}, {}) == []


# ── the cockpit mod's settings entry ─────────────────────────────────────────

_LEGACY_HOOKS = {
    "Stop": [
        {
            "matcher": "",
            "hooks": [{"type": "command", "command": "cockpit idle-pill stop || true"}],
        },
        {"matcher": "", "hooks": [{"type": "command", "command": "my-own-linter"}]},
    ],
    "UserPromptSubmit": [
        {
            "matcher": "",
            "hooks": [
                {"type": "command", "command": "cockpit idle-pill prompt || true"}
            ],
        }
    ],
    "Notification": [
        {"matcher": "", "hooks": [{"type": "command", "command": "user-notify"}]}
    ],
}


def _env(settings: Path) -> dict:
    env: dict = json.loads(settings.read_text()).get("env", {})
    return env


@pytest.mark.covers("mod.install~1")
@pytest.mark.covers("cache.cwd-safe-python~3")
def test_install_mod_appends_once_replaces_stale_and_keeps_others(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        config_mod, "mod_dir", lambda: Path("/opt/homebrew/opt/cockpit/x/cockpit/mod")
    )
    monkeypatch.setattr(config_mod, "stable_python", lambda *a: "/opt/py")
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "theme": "dark",
                "env": {
                    "CLAUDE_CODE_PLUGIN_DIRS": "/mine/a::/old/Cellar/cockpit/6.0.0/cockpit/mod/:/mine/b",
                    "OTHER": "1",
                },
            }
        )
    )
    assert config_mod.install_mod(settings) is True
    env = _env(settings)
    assert env["CLAUDE_CODE_PLUGIN_DIRS"] == (
        "/mine/a:/mine/b:/opt/homebrew/opt/cockpit/x/cockpit/mod"
    )
    assert json.loads(env["COCKPIT_ARGV"]) == ["/opt/py", "-P", "-m", "cockpit.cli"]
    assert env["OTHER"] == "1"
    assert json.loads(settings.read_text())["theme"] == "dark"
    before = settings.read_text()
    assert config_mod.install_mod(settings) is False
    assert settings.read_text() == before


@pytest.mark.covers("mod.install~1")
def test_install_mod_creates_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "mod_dir", lambda: Path("/p/cockpit/mod"))
    settings = tmp_path / ".claude" / "settings.json"
    assert config_mod.install_mod(settings) is True
    assert _env(settings)["CLAUDE_CODE_PLUGIN_DIRS"] == "/p/cockpit/mod"


def test_mod_dir_maps_a_cellar_path_to_opt(tmp_path, monkeypatch):
    opt = tmp_path / "opt" / "cockpit" / "libexec" / "cockpit" / "mod"
    opt.mkdir(parents=True)
    cellar_file = (
        tmp_path
        / "Cellar"
        / "cockpit"
        / "6.1.0"
        / "libexec"
        / "cockpit"
        / "lib"
        / "config.py"
    )
    monkeypatch.setattr(config_mod, "__file__", str(cellar_file))
    monkeypatch.setattr(Path, "resolve", lambda self, strict=False: self)
    assert config_mod.mod_dir() == opt


@pytest.mark.covers("mod.install-guard~1")
@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        json.dumps({"env": {"CLAUDE_CODE_PLUGIN_DIRS": ["/a"]}}),
        json.dumps({"env": "nope"}),
        json.dumps([1, 2]),
    ],
)
def test_install_mod_leaves_an_unusable_file_untouched(tmp_path, text, capsys):
    settings = tmp_path / "settings.json"
    settings.write_text(text)
    assert config_mod.install_mod(settings) is False
    assert settings.read_text() == text
    assert not list(tmp_path.glob("settings.json.bak.*"))
    assert "left untouched" in capsys.readouterr().err


@pytest.mark.covers("mod.teardown~1")
def test_uninstall_mod_removes_only_cockpits_parts(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "env": {
                    "CLAUDE_CODE_PLUGIN_DIRS": "/mine:/x/cockpit/mod",
                    "COCKPIT_ARGV": "[]",
                    "OTHER": "1",
                }
            }
        )
    )
    assert config_mod.uninstall_mod(settings) is True
    assert _env(settings) == {"CLAUDE_CODE_PLUGIN_DIRS": "/mine", "OTHER": "1"}


@pytest.mark.covers("mod.teardown~1")
def test_uninstall_mod_drops_empty_keys_and_env(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "theme": "dark",
                "env": {
                    "CLAUDE_CODE_PLUGIN_DIRS": "/x/cockpit/mod",
                    "COCKPIT_ARGV": "[]",
                },
            }
        )
    )
    assert config_mod.uninstall_mod(settings) is True
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert config_mod.uninstall_mod(settings) is False


@pytest.mark.covers("mod.migrate~2")
def test_migrate_removes_the_old_install_before_writing_the_mod_entry(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(config_mod, "mod_dir", lambda: Path("/p/cockpit/mod"))
    settings = tmp_path / "settings.json"
    commands = tmp_path / "commands"
    commands.mkdir()
    for name in ("cockpit-new.md", "cockpit-seed.md"):
        (commands / name).write_bytes(_shipped_command(name))
    (commands / "mine.md").write_text("x")
    settings.write_text(
        json.dumps(
            {
                "statusLine": {
                    "type": "command",
                    "command": "/opt/py -P -m cockpit.cli statusline",
                },
                "hooks": _LEGACY_HOOKS,
            }
        )
    )
    writes: list[str] = []
    real_write = config_mod._atomic_write_text

    def recording_write(p, t):
        writes.append(t)
        return real_write(p, t)

    monkeypatch.setattr(config_mod, "_atomic_write_text", recording_write)
    config_mod.migrate_claude_integration(settings, commands)
    assert len(writes) == 1
    assert len(list(tmp_path.glob("settings.json.bak.*"))) == 1
    data = json.loads(settings.read_text())
    assert "statusLine" not in data
    assert _cmds(data, "Stop") == ["my-own-linter"]
    assert _cmds(data, "Notification") == ["user-notify"]
    assert "UserPromptSubmit" not in data["hooks"]
    assert data["env"]["CLAUDE_CODE_PLUGIN_DIRS"] == "/p/cockpit/mod"
    assert sorted(p.name for p in commands.iterdir()) == ["mine.md"]


@pytest.mark.covers("mod.migrate~2")
def test_migrate_keeps_a_users_own_statusline(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "mod_dir", lambda: Path("/p/cockpit/mod"))
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"statusLine": {"type": "command", "command": "my-line"}})
    )
    config_mod.migrate_claude_integration(settings, tmp_path / "commands")
    assert json.loads(settings.read_text())["statusLine"]["command"] == "my-line"


def test_claude_integration_present_sees_the_mod_or_an_old_install(tmp_path):
    settings = tmp_path / "settings.json"
    assert config_mod.claude_integration_present(settings) is False
    settings.write_text(json.dumps({"env": {"CLAUDE_CODE_PLUGIN_DIRS": "/mine"}}))
    assert config_mod.claude_integration_present(settings) is False
    settings.write_text(
        json.dumps({"env": {"CLAUDE_CODE_PLUGIN_DIRS": "/mine:/x/cockpit/mod"}})
    )
    assert config_mod.claude_integration_present(settings) is True
    settings.write_text(json.dumps({"hooks": _LEGACY_HOOKS}))
    assert config_mod.claude_integration_present(settings) is True
    settings.write_text("{oops")
    assert config_mod.claude_integration_present(settings) is False


@pytest.mark.covers("pills.native-row-off~1")
def test_teardown_claude_integration_inverts_every_setup_write(
    tmp_home, capsys, monkeypatch
):
    from cockpit.lib.cmux_config import cmux_config_path, disable_native_pr_row

    monkeypatch.setattr(config_mod, "mod_dir", lambda: Path("/p/cockpit/mod"))
    claude = tmp_home / ".claude"
    settings = claude / "settings.json"
    cmux_json = cmux_config_path()
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(_CMUX_ROW_ON)
    (claude / "commands").mkdir(parents=True)
    (claude / "commands" / "cockpit-new.md").write_bytes(_SHIPPED)
    settings.write_text(json.dumps({"hooks": _LEGACY_HOOKS}))

    config_mod.migrate_claude_integration()
    assert disable_native_pr_row() is True
    capsys.readouterr()

    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    data = json.loads(settings.read_text())
    assert "env" not in data
    assert _cmds(data, "Stop") == ["my-own-linter"]
    assert not list((claude / "commands").glob("cockpit-*.md"))
    assert cmux_json.read_text() == _CMUX_ROW_ON
    assert "removed cockpit mod entry" in out
    assert "nothing to remove" not in out


_SHIPPED = b"# shipped body\n"


@pytest.fixture(autouse=True)
def _shipped_hashes(monkeypatch):
    """Stand in for the real template hashes: every legacy name ships _SHIPPED."""
    import hashlib

    digest = hashlib.sha256(_SHIPPED).hexdigest()
    monkeypatch.setattr(
        config_mod,
        "_LEGACY_COMMAND_SHA256",
        {n: frozenset({digest}) for n in config_mod._LEGACY_COMMAND_SHA256},
    )


def _shipped_command(name: str) -> bytes:
    return _SHIPPED


@pytest.mark.covers("mod.migrate~2")
def test_uninstall_claude_commands_removes_shipped_and_keeps_edited_or_foreign(
    tmp_path, capsys
):
    commands = tmp_path / "commands"
    commands.mkdir()
    (commands / "cockpit-close.md").write_bytes(_shipped_command("cockpit-close.md"))
    (commands / "cockpit-diff.md").write_bytes(
        _shipped_command("cockpit-diff.md") + b"\nmy edit\n"
    )
    (commands / "cockpit-new.md").write_text("my own command")
    (commands / "mine.md").write_text("x")
    assert config_mod.uninstall_claude_commands(commands) is True
    assert sorted(p.name for p in commands.iterdir()) == [
        "cockpit-diff.md",
        "cockpit-new.md",
        "mine.md",
    ]
    assert (commands / "cockpit-new.md").read_text() == "my own command"
    err = capsys.readouterr().err
    assert "cockpit-diff.md" in err and "cockpit-new.md" in err
    assert "cockpit-close.md" not in err
    assert config_mod.uninstall_claude_commands(commands) is False


def test_uninstall_claude_hooks_drops_an_event_left_empty(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"hooks": {"UserPromptSubmit": _LEGACY_HOOKS["UserPromptSubmit"]}})
    )
    assert config_mod.uninstall_claude_hooks(settings) is True
    assert "hooks" not in json.loads(settings.read_text())


def test_mod_toasts_defaults_on_and_reads_false(tmp_path, monkeypatch):
    cfg = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cfg.mod_toasts() is True
    cfg = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "mod_toasts": False}
    )
    assert cfg.mod_toasts() is False


def test_mod_installed_sees_only_the_mod_entry(tmp_path):
    settings = tmp_path / "settings.json"
    assert config_mod.mod_installed(settings) is False
    settings.write_text(json.dumps({"hooks": _LEGACY_HOOKS}))
    assert config_mod.mod_installed(settings) is False
    settings.write_text(
        json.dumps({"env": {"CLAUDE_CODE_PLUGIN_DIRS": "/mine:/x/cockpit/mod"}})
    )
    assert config_mod.mod_installed(settings) is True
    settings.write_text("{oops")
    assert config_mod.mod_installed(settings) is False


def test_atomic_write_temps_do_not_collide_across_threads(tmp_path, monkeypatch):
    dest = tmp_path / "config.json"
    seen: list[str] = []
    real_replace = config_mod.os.replace

    def _spy(src, dst):
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", _spy)
    t = threading.Thread(target=config_mod._atomic_write_text, args=(dest, "t\n"))
    t.start()
    t.join()
    config_mod._atomic_write_text(dest, "main\n")
    assert len(seen) == 2 and seen[0] != seen[1]


@pytest.mark.covers("config.write-through-link~1")
def test_atomic_write_keeps_a_symlink_a_symlink(tmp_path):
    real = tmp_path / "synced" / "config.json"
    real.parent.mkdir()
    real.write_text("old\n")
    link = tmp_path / "config.json"
    link.symlink_to(real)
    config_mod._atomic_write_text(link, "new\n")
    assert link.is_symlink()
    assert real.read_text() == "new\n"
