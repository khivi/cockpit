import pytest

from cockpit.lib.preflight import validate_config


def test_empty_config_is_accepted():
    assert validate_config({}) is None
    assert validate_config({"repos": []}) is None


def test_bad_sidebar_color_exits_with_message(capsys):
    cfg = {"repos": [{"name": "r", "path": "/x", "sidebar_color": "nocolor"}]}
    with pytest.raises(SystemExit) as ei:
        validate_config(cfg)
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert "cockpit: repo 'r': sidebar_color 'nocolor' is not a cmux color." in err


def test_unknown_org_exits(capsys):
    cfg = {"repos": [{"name": "r", "path": "/x", "org": "acme"}], "orgs": {}}
    with pytest.raises(SystemExit) as ei:
        validate_config(cfg)
    assert ei.value.code == 2
    assert "has no entry in the top-level `orgs` object (defined: none defined)." in capsys.readouterr().err


def test_org_block_cannot_hold_repo_identity(capsys):
    cfg = {"orgs": {"acme": {"path": "/x"}}, "repos": []}
    with pytest.raises(SystemExit) as ei:
        validate_config(cfg)
    assert ei.value.code == 2
    assert "'path' identifies one repo" in capsys.readouterr().err
