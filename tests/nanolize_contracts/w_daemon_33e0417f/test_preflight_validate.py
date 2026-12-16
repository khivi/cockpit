import pytest

from cockpit.lib.preflight import preflight, validate_config


def expect_fail(cfg, capsys, fragment):
    with pytest.raises(SystemExit) as ei:
        validate_config(cfg)
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("cockpit: ")
    assert fragment in err


def test_valid_and_empty_configs_pass():
    assert validate_config({}) is None
    assert validate_config({"repos": [{"name": "a", "review_prs": True, "ports": [1, 65535]}]}) is None


def test_repo_bool_rejected(capsys):
    expect_fail({"repos": [{"name": "a", "review_prs": "yes"}]}, capsys,
           "repo 'a': review_prs must be true or false, got 'yes'.")


def test_repo_bool_uses_path_when_no_name(capsys):
    expect_fail({"repos": [{"path": "/x", "use_worktree": 1}]}, capsys,
           "repo '/x': use_worktree must be true or false, got 1.")


@pytest.mark.parametrize("ports", [[0], [65536], ["80"], [True], "80"])
def test_ports_rejected(ports, capsys):
    expect_fail({"repos": [{"name": "a", "ports": ports}]}, capsys,
           "repo 'a': ports must be a list of port numbers")


def test_ports_boundaries_accepted():
    assert validate_config({"repos": [{"name": "a", "ports": []}]}) is None
    assert validate_config({"repos": [{"name": "a", "ports": [1, 65535]}]}) is None


def test_global_bool_rejected(capsys):
    expect_fail({"use_slack": "no"}, capsys, "use_slack must be true or false, got 'no'.")


def test_orgs_wiring(capsys):
    expect_fail({"orgs": [1]}, capsys, "orgs must be an object of org-name")
    expect_fail({"orgs": {"o": {"name": "x"}}}, capsys,
           "orgs['o']: 'name' identifies one repo")
    expect_fail({"repos": [{"name": "a", "org": "zz"}], "orgs": {"o": {}}}, capsys,
           "(defined: o)")
    expect_fail({"repos": [{"name": "a", "org": "zz"}]}, capsys, "(defined: none defined)")
    expect_fail({"repos": [{"name": "a", "org": ""}]}, capsys,
           "org must be a non-empty string")


def test_org_inherited_bad_valueexpect_fail(capsys):
    expect_fail({"orgs": {"o": {"review_prs": "x"}}, "repos": [{"name": "a", "org": "o"}]},
           capsys, "review_prs must be true or false")


def test_bad_sidebar_color(capsys):
    expect_fail({"repos": [{"name": "a", "sidebar_color": "nope"}]}, capsys,
           "sidebar_color 'nope' is not a cmux color. Choose one of:")


def test_preflight_dies_without_required_binary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit) as ei:
        preflight({})
    assert ei.value.code == 2
    assert capsys.readouterr().err == "cockpit: `gh` not found on PATH (required)\n"
