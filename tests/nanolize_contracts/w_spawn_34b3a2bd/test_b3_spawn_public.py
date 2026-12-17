import json
import os
import tempfile
from pathlib import Path

COCKHOME = Path(tempfile.mkdtemp(prefix="cockpit-home-"))
os.environ["COCKPITCOCKHOME"] = str(COCKHOME)

import pytest  # noqa: E402

from cockpit.lib import config as cfgmod  # noqa: E402
from cockpit.lib.config import reset_config_cache  # noqa: E402
from cockpit.spawn import (  # noqa: E402
    detect_source,
    main,
    parse_args,
    route_ticket_repos,
)

TRELLO = "https://trello.com/c/aB3dZ9"


def write_cfg(data):
    cfgmod.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    cfgmod.CONFIG_PATH.write_text(json.dumps(data))
    reset_config_cache()


def test_route_ticket_repos_lone_board_declarer_and_none(tmp_path):
    repo = {"name": "testrepo", "path": str(tmp_path), "default_base": "main"}
    write_cfg({"repos": [dict(repo)], "tickets": "trello"})
    assert detect_source(TRELLO) == ("trello", TRELLO, None)
    assert route_ticket_repos(TRELLO) == []
    write_cfg(
        {"repos": [dict(repo, tickets={"board": "Engineering"})], "tickets": "trello"}
    )
    assert route_ticket_repos(TRELLO) == ["testrepo"]
    write_cfg({"repos": [], "tickets": "trello"})
    assert route_ticket_repos(TRELLO) == []


def test_skill_requires_repo_or_cwd(capsys):
    assert main(["--skill", "anything"]) == 1
    err = capsys.readouterr().err
    assert "--repo" in err and "--cwd" in err


def test_unknown_repo_exits_one(capsys):
    write_cfg({"repos": []})
    assert main(["--name", "foo", "--repo", "nonexistent"]) == 1
    err = capsys.readouterr().err
    assert "nonexistent" in err and "no configured repo" in err


def test_unknown_repo_lists_configured(tmp_path, capsys):
    write_cfg({"repos": [{"name": "alpha", "path": str(tmp_path)}]})
    assert main(["--name", "foo", "--repo", "nope"]) == 1
    assert "Configured: alpha." in capsys.readouterr().err


def test_source_mutex_and_missing_source(capsys):
    write_cfg({"repos": []})
    assert main(["x", "--branch", "y"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: at most one of")
    assert "positional, --branch" in err


@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://github.com/o/r/pull/12", ("pr", "12", "o/r")),
        ("#7", ("pr", "7", None)),
        ("7", ("branch", "7", None)),
        ("my-branch", ("branch", "my-branch", None)),
        ("", ("branch", "", None)),
        ("abc-12", ("linear", "ABC-12", None)),
        ("A-1", ("branch", "A-1", None)),
        ("https://github.com/o/r/actions/runs/55", ("actions", "55", "o/r")),
        ("https://github.com/o/r/actions/runs/55/job/9", ("actions", "55:9", "o/r")),
        (
            "https://github.com/o/r/actions/runs/55/attempts/2/job/9",
            ("actions", "55:9", "o/r"),
        ),
    ],
)
def test_detect_source(value, expected):
    assert detect_source(value) == expected


def test_detect_source_gh_issue_forms():
    assert detect_source("https://github.com/o/r/issues/5") == ("gh-issue", "5", "o/r")
    assert detect_source("i#5") == ("gh-issue", "5", None)
    assert detect_source("gh#5") == ("gh-issue", "5", None)


def test_parse_args_addendum_and_options():
    a = parse_args(["feat", "--repo", "r", "--review", "--", "do", "it"])
    assert a.positional == "feat" and a.repo == "r" and a.review is True
    assert a.claude_addendum == "do it"
    assert a.review_command == "" and a.pr is None
    b = parse_args(["--pr", "3", "--context", "ctx", "--review-command", "/pr-review"])
    assert (b.pr, b.context, b.review_command) == ("3", "ctx", "/pr-review")
    assert b.claude_addendum is None
    assert parse_args(["x", "--"]).claude_addendum is None


def test_parse_args_bare_context_is_an_error(capsys):
    with pytest.raises(SystemExit) as e:
        parse_args(["--context"])
    assert e.value.code == 2
    assert "--context with no text" in capsys.readouterr().err
