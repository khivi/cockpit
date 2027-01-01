import pytest

from cockpit.spawn import detect_source, main, parse_args


@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://github.com/o/r/pull/12", ("pr", "12", "o/r")),
        ("#5", ("pr", "5", None)),
        ("5", ("branch", "5", None)),
        ("feat/x", ("branch", "feat/x", None)),
        ("", ("branch", "", None)),
        ("https://github.com/o/r/issues/7", ("gh-issue", "7", "o/r")),
        ("i#3", ("gh-issue", "3", None)),
        ("gh#4", ("gh-issue", "4", None)),
        ("https://github.com/o/r/actions/runs/99", ("actions", "99", "o/r")),
        ("https://github.com/o/r/actions/runs/99/job/5", ("actions", "99:5", "o/r")),
        (
            "https://github.com/o/r/actions/runs/99/attempts/2/job/5",
            ("actions", "99:5", "o/r"),
        ),
        (
            "https://acme.slack.com/archives/C1/p123",
            ("slack", "https://acme.slack.com/archives/C1/p123", None),
        ),
        (
            "https://trello.com/c/abCd1234/x",
            ("trello", "https://trello.com/c/abCd1234/x", None),
        ),
        ("abc-12", ("linear", "ABC-12", None)),
        ("https://linear.app/t/issue/abc-5/foo", ("linear", "ABC-5", None)),
        ("A-1", ("branch", "A-1", None)),
    ],
)
def test_detect_source(value, expected):
    assert detect_source(value) == expected


def test_parse_args_defaults():
    a = parse_args(["x"])
    assert a.positional == "x"
    assert a.branch is None and a.pr is None and a.repo is None
    assert a.review is False
    assert a.review_command == ""
    assert a.context is None
    assert a.claude_addendum is None


def test_parse_args_options_and_addendum():
    a = parse_args(
        [
            "--pr",
            "3",
            "--repo",
            "r",
            "--review",
            "--review-command",
            "/pr",
            "--",
            "hello",
            " world",
        ]
    )
    assert a.pr == "3"
    assert a.repo == "r"
    assert a.review is True
    assert a.review_command == "/pr"
    assert a.claude_addendum == "hello  world"


def test_parse_args_empty_addendum_is_none():
    assert parse_args(["x", "--"]).claude_addendum is None


def test_parse_args_context_text_and_bare():
    assert parse_args(["x", "--context", "notes"]).context == "notes"
    with pytest.raises(SystemExit) as e:
        parse_args(["--context"])
    assert e.value.code == 2


def test_parse_args_unknown_option_exits():
    with pytest.raises(SystemExit) as e:
        parse_args(["--bogus"])
    assert e.value.code == 2


@pytest.mark.parametrize(
    "argv,msg",
    [
        (
            ["a", "--branch", "b"],
            "ERROR: at most one of positional, --branch, --pr, --name, --skill "
            "may be given (got: positional, --branch)\n",
        ),
        (
            ["--pr", "3", "--branch", "x"],
            "ERROR: at most one of positional, --branch, --pr, --name, --skill "
            "may be given (got: --branch, --pr)\n",
        ),
        (
            ["--name", "x"],
            "ERROR: --name and --skill require --repo <name> or --cwd <path>\n",
        ),
    ],
)
def test_main_rejects_bad_combinations(argv, msg, capsys):
    assert main(argv) == 1
    assert capsys.readouterr().err == msg


def test_main_cwd_rules(tmp_path, capsys):
    assert main(["--cwd", str(tmp_path), "a"]) == 1
    assert capsys.readouterr().err == (
        "ERROR: --cwd cannot combine with positional/--branch/--pr "
        "(those resolve a repo; use --repo to target one)\n"
    )
    missing = str(tmp_path / "nope")
    assert main(["--cwd", missing]) == 1
    assert capsys.readouterr().err == f"ERROR: --cwd {missing!r}: path does not exist\n"
    assert main(["--review", "--skill", "s", "--cwd", str(tmp_path)]) == 1
    assert capsys.readouterr().err == (
        "ERROR: --review needs a PR or branch source (positional/--branch/--pr); "
        "it cannot combine with --skill or a bare --cwd\n"
    )
