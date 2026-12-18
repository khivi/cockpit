import pytest

from cockpit.lib import tickets

CARD_URL = "https://trello.com/c/aB3dZ9/7-fix-oauth"


@pytest.mark.parametrize(
    "cfg",
    [
        {"tickets": {"provider": "jira", "email": "me@x.com"}},
        {"tickets": {"provider": "jira", "site_url": "https://x.atlassian.net"}},
        {"tickets": {"provider": "jira"}},
    ],
)
def test_jira_adapters_are_off_without_site_or_email(cfg):
    assert tickets.JIRA.whoami(cfg, None, "/r") is None
    assert tickets.JIRA.verify_scopes(["PROJ"], cfg=cfg, repo_entry=None) is None
    assert tickets.JIRA.fetch_titles(
        ["A-1", "A-2"], repo_nwo="o/r", repo_dir="/", cfg=cfg, repo_entry=None
    ) == {"A-1": None, "A-2": None}


def test_trello_inbox_asks_for_nothing_when_no_board_is_declared(monkeypatch):
    monkeypatch.setenv("TRELLO_API_KEY", "k")
    monkeypatch.setenv("TRELLO_API_TOKEN", "t")
    assert tickets.TRELLO.fetch_my_open([], nwos=[], cfg={}, repo_entry={}) == []
    assert (
        tickets.TRELLO.fetch_my_open(
            [], nwos=[], cfg={}, repo_entry={}, states=["Doing"]
        )
        == []
    )


def test_github_inbox_accepts_states_and_empty_scope_is_empty():
    assert (
        tickets.GITHUB.fetch_my_open(
            [], nwos=[], cfg={}, repo_entry={}, states=["Backlog"]
        )
        == []
    )


def test_trello_adapters_pass_empty_when_credentials_unset(monkeypatch):
    for name in (
        "TRELLO_API_KEY",
        "TRELLO_API_TOKEN",
        "TRELLO_KEY",
        "TRELLO_TOKEN",
        "NOPE_K",
        "NOPE_T",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = {
        "tickets": {"provider": "trello", "key_env": "NOPE_K", "token_env": "NOPE_T"}
    }
    assert tickets.TRELLO.whoami(cfg, None, None) is None


def test_linear_whoami_is_none_when_the_named_var_is_unset(monkeypatch):
    monkeypatch.delenv("LIN_MISSING", raising=False)
    repo = {"tickets": {"provider": "linear", "token_env": "LIN_MISSING"}}
    assert tickets.LINEAR.whoami({}, repo, None) is None
    assert tickets.LINEAR.verify_scopes(["PE"], cfg={}, repo_entry=repo) is None


def test_trello_narrow_with_no_resolvable_credential_leaves_candidates(monkeypatch):
    monkeypatch.setenv("TK_ACME", "acme-k")
    monkeypatch.delenv("TT_ACME", raising=False)
    cands = [
        {
            "name": "acme-svc",
            "tickets": {
                "board": "Acme Eng",
                "key_env": "TK_ACME",
                "token_env": "TT_ACME",
            },
        },
        {
            "name": "other",
            "tickets": {"board": "Other", "key_env": "TK_ACME", "token_env": "TT_ACME"},
        },
    ]
    got = tickets.TRELLO.narrow_repos(
        CARD_URL, cands, {"tickets": {"provider": "trello"}}
    )
    assert got == cands
