import pytest

from cockpit.spawn import detect_source, parse_args


def test_detect_source_pr_url_and_hash():
    assert detect_source("https://github.com/o/r/pull/12") == ("pr", "12", "o/r")
    assert detect_source("#7") == ("pr", "7", None)
    assert detect_source("7") == ("branch", "7", None)


def test_detect_source_actions_and_linear_and_branch():
    assert detect_source("https://github.com/o/r/actions/runs/5") == ("actions", "5", "o/r")
    assert detect_source("https://github.com/o/r/actions/runs/5/job/9") == ("actions", "5:9", "o/r")
    assert detect_source("abc-12") == ("linear", "ABC-12", None)
    assert detect_source("feature/x") == ("branch", "feature/x", None)
    assert detect_source("") == ("branch", "", None)


def test_parse_args_options_and_addendum():
    a = parse_args(["--repo", "r", "--review", "--review-command", "/pr", "br", "--", "do", "this"])
    assert a.repo == "r"
    assert a.review is True
    assert a.review_command == "/pr"
    assert a.positional == "br"
    assert a.claude_addendum == "do this"
    b = parse_args([])
    assert b.positional is None and b.review is False and b.review_command == ""
    assert b.claude_addendum is None
    assert parse_args(["--", "  "]).claude_addendum is None


def test_parse_args_bare_context_rejected_and_text_accepted():
    with pytest.raises(SystemExit) as e:
        parse_args(["--context"])
    assert e.value.code == 2
    assert parse_args(["--context", "hi"]).context == "hi"
