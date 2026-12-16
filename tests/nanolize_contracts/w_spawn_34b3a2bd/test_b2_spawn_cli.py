import pytest

from cockpit import spawn


@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://github.com/o/r/pull/12", ("pr", "12", "o/r")),
        ("#7", ("pr", "7", None)),
        ("42", ("branch", "42", None)),
        ("feature/x", ("branch", "feature/x", None)),
        ("pe-123", ("linear", "PE-123", None)),
        ("PE-123", ("linear", "PE-123", None)),
        ("https://github.com/o/r/issues/5", ("gh-issue", "5", "o/r")),
        ("i#9", ("gh-issue", "9", None)),
        ("gh#9", ("gh-issue", "9", None)),
        ("https://github.com/o/r/actions/runs/100", ("actions", "100", "o/r")),
        (
            "https://github.com/o/r/actions/runs/100/job/200",
            ("actions", "100:200", "o/r"),
        ),
        ("https://linear.app/team/issue/ab-5/slug", ("linear", "AB-5", None)),
    ],
)
def test_detect_source(value, expected):
    assert spawn.detect_source(value) == expected


def test_detect_source_slack_verbatim():
    url = "https://acme.slack.com/archives/C123ABC/p1700000000"
    assert spawn.detect_source(url) == ("slack", url, None)


def test_parse_args_defaults():
    a = spawn.parse_args([])
    assert a.positional is None and a.branch is None and a.pr is None
    assert a.review is False and a.review_command == ""
    assert a.claude_addendum is None and a.context is None


def test_parse_args_options_and_addendum():
    a = spawn.parse_args(
        ["--name", "n", "--repo", "r", "--review", "--review-command", "/pr", "--",
         "focus", "on", "x"]
    )
    assert (a.name, a.repo, a.review, a.review_command) == ("n", "r", True, "/pr")
    assert a.claude_addendum == "focus on x"


def test_parse_args_empty_addendum_is_none():
    assert spawn.parse_args(["PE-1", "--"]).claude_addendum is None


def test_parse_args_bare_context_errors(capsys):
    with pytest.raises(SystemExit) as e:
        spawn.parse_args(["--context"])
    assert e.value.code == 2
    assert "--context" in capsys.readouterr().err


def test_parse_args_context_text():
    assert spawn.parse_args(["--context", "hi", "b"]).context == "hi"


def test_main_mutex_error(capsys):
    rc = spawn.main(["--branch", "a", "--name", "b"])
    assert rc == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: at most one of")
    assert "--branch, --name" in err


def test_main_cwd_with_positional(capsys, tmp_path):
    rc = spawn.main(["--cwd", str(tmp_path), "br"])
    assert rc == 1
    assert "--cwd cannot combine" in capsys.readouterr().err


def test_main_name_requires_location(capsys):
    assert spawn.main(["--name", "x"]) == 1
    assert "require --repo" in capsys.readouterr().err


def test_main_review_with_skill(capsys, tmp_path):
    rc = spawn.main(["--review", "--skill", "s", "--cwd", str(tmp_path)])
    assert rc == 1
    assert "--review needs" in capsys.readouterr().err


def test_main_cwd_missing(capsys, tmp_path):
    rc = spawn.main(["--cwd", str(tmp_path / "nope")])
    assert rc == 1
    assert "path does not exist" in capsys.readouterr().err


def test_route_ticket_repos_branch_source_is_empty():
    assert spawn.route_ticket_repos("some-branch") == []


def test_resolve_worktree_needs_branch_or_pr_errors():
    with pytest.raises(ValueError):
        spawn.resolve_worktree(None, None, "no-such-repo-xyz")
