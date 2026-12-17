import pytest

from cockpit.spawn import detect_source, main, parse_args


def test_bare_context_errors_through_main(capsys):
    with pytest.raises(SystemExit) as e:
        main(["ctx-feat", "--repo", "testrepo", "--context"])
    assert e.value.code == 2
    assert "--context with no text" in capsys.readouterr().err


def test_parse_args_context_text_and_addendum():
    a = parse_args(["feat", "--context", "summary", "--", "do", "the", "thing"])
    assert a.positional == "feat"
    assert a.context == "summary"
    assert a.claude_addendum == "do the thing"
    b = parse_args(["feat", "--"])
    assert b.claude_addendum is None
    c = parse_args(["--review", "--review-command", "/pr-review", "--pr", "7"])
    assert c.review is True and c.review_command == "/pr-review" and c.pr == "7"
    d = parse_args([])
    assert d.positional is None and d.review is False and d.context is None


def test_parse_args_bare_context_before_separator_rejected(capsys):
    with pytest.raises(SystemExit) as e:
        parse_args(["--context", "--", "x"])
    assert e.value.code == 2
    assert "--context with no text" in capsys.readouterr().err


@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://github.com/o/r/pull/12", ("pr", "12", "o/r")),
        ("#5", ("pr", "5", None)),
        ("5", ("branch", "5", None)),
        ("feature/x", ("branch", "feature/x", None)),
        ("abc-12", ("linear", "ABC-12", None)),
        ("ABC-12", ("linear", "ABC-12", None)),
        ("https://github.com/o/r/actions/runs/99", ("actions", "99", "o/r")),
        ("https://github.com/o/r/actions/runs/99/job/5", ("actions", "99:5", "o/r")),
        (
            "https://github.com/o/r/actions/runs/99/attempts/2/job/5",
            ("actions", "99:5", "o/r"),
        ),
        ("", ("branch", "", None)),
    ],
)
def test_detect_source(value, expected):
    assert detect_source(value) == expected


def test_detect_source_issue_forms():
    assert detect_source("i#4") == ("gh-issue", "4", None)
    assert detect_source("gh#4") == ("gh-issue", "4", None)
    assert detect_source("https://github.com/o/r/issues/8") == ("gh-issue", "8", "o/r")
