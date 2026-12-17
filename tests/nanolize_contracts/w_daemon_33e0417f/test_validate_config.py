import pytest

from cockpit.lib.preflight import validate_config


def test_empty_and_minimal_config_pass():
    assert validate_config({}) is None
    assert validate_config({"repos": [{"name": "a", "path": "/x"}]}) is None


def dies(cfg, capsys):
    with pytest.raises(SystemExit) as ei:
        validate_config(cfg)
    assert ei.value.code == 2
    return capsys.readouterr().err


def test_bad_sidebar_color(capsys):
    err = dies({"repos": [{"name": "a", "sidebar_color": "nope"}]}, capsys)
    assert err.startswith(
        "cockpit: repo 'a': sidebar_color 'nope' is not a cmux color."
    )


def test_non_bool_repo_flag(capsys):
    err = dies({"repos": [{"name": "a", "review_prs": "yes"}]}, capsys)
    assert err == "cockpit: repo 'a': review_prs must be true or false, got 'yes'.\n"
    validate_config({"repos": [{"name": "a", "review_prs": False}]})


def test_ports(capsys):
    validate_config({"repos": [{"name": "a", "ports": [1, 65535]}]})
    for bad in ([0], [65536], [True], "80"):
        err = dies({"repos": [{"name": "a", "ports": bad}]}, capsys)
        assert "ports must be a list of port numbers" in err


def test_update_branch_method(capsys):
    validate_config({"update_branch_method": " Merge "})
    err = dies({"update_branch_method": "squash"}, capsys)
    assert err == (
        "cockpit: update_branch_method must be one of rebase, merge, got 'squash'.\n"
    )


def test_unknown_org(capsys):
    err = dies({"repos": [{"name": "a", "org": "o"}]}, capsys)
    assert "org 'o' has no entry" in err and "none defined" in err


def test_use_slack_and_base_remote(capsys):
    assert (
        dies({"use_slack": 1}, capsys)
        == "cockpit: use_slack must be true or false, got 1.\n"
    )
    err = dies({"base_remote": " "}, capsys)
    assert "base_remote must be a non-empty string" in err


def test_skills(capsys):
    validate_config({"skills": {"review": "/review"}})
    assert "must be a slash command string" in dies(
        {"skills": {"review": "review"}}, capsys
    )
    assert "unknown skills field 'x'" in dies({"skills": {"x": "/a"}}, capsys)


def test_deny_tools(capsys):
    validate_config({"deny_tools": ["WebFetch"]})
    assert "deny_tools must be a list" in dies({"deny_tools": "WebFetch"}, capsys)
