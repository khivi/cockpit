import pytest

from cockpit.spawn import detect_source, main, parse_args


def test_detect_pr_url():
    assert detect_source("https://github.com/acme/widgets/pull/42") == (
        "pr", "42", "acme/widgets")


def test_detect_hash_pr_and_bare_int_branch():
    assert detect_source("#7") == ("pr", "7", None)
    assert detect_source("123") == ("branch", "123", None)


def test_detect_issue_url_and_shorthand():
    assert detect_source("https://github.com/acme/widgets/issues/5") == (
        "gh-issue", "5", "acme/widgets")
    assert detect_source("i#9") == ("gh-issue", "9", None)
    assert detect_source("gh#9") == ("gh-issue", "9", None)


def test_detect_actions_run_and_job():
    base = "https://github.com/acme/widgets/actions/runs/111"
    assert detect_source(base) == ("actions", "111", "acme/widgets")
    assert detect_source(base + "/job/222") == ("actions", "111:222", "acme/widgets")
    assert detect_source(base + "/attempts/2/job/222") == (
        "actions", "111:222", "acme/widgets")


def test_detect_linear_key_normalised():
    assert detect_source("abc-12") == ("linear", "ABC-12", None)
    assert detect_source("ABC-12") == ("linear", "ABC-12", None)
    assert detect_source("R2D2-7") == ("branch", "R2D2-7", None)


def test_detect_branch_fallbacks():
    assert detect_source("feature/foo") == ("branch", "feature/foo", None)
    assert detect_source("") == ("branch", "", None)
    assert detect_source("A-1")[0] == "branch"


def test_parse_args_defaults():
    a = parse_args([])
    assert a.positional is None
    assert a.branch is None and a.pr is None and a.name is None
    assert a.cwd is None and a.repo is None and a.skill is None
    assert a.review is False
    assert a.review_command == ""
    assert a.context is None
    assert a.claude_addendum is None


def test_parse_args_options():
    a = parse_args(["--repo", "r", "--name", "n", "--review",
                    "--review-command", "/pr-review", "--context", "ctx", "feat"])
    assert a.repo == "r" and a.name == "n" and a.review is True
    assert a.review_command == "/pr-review"
    assert a.context == "ctx"
    assert a.positional == "feat"


def test_parse_args_addendum_after_double_dash():
    a = parse_args(["feat", "--", "do", "the  thing", ""])
    assert a.positional == "feat"
    assert a.claude_addendum == "do the  thing"
    assert parse_args(["feat", "--"]).claude_addendum is None


def test_parse_args_bare_context_is_error(capsys):
    with pytest.raises(SystemExit) as e:
        parse_args(["--context"])
    assert e.value.code == 2
    assert "--context with no text" in capsys.readouterr().err


def test_parse_args_unknown_option_exits():
    with pytest.raises(SystemExit) as e:
        parse_args(["--bogus"])
    assert e.value.code == 2


def test_main_source_mutex(capsys):
    assert main(["feat", "--branch", "x"]) == 1
    err = capsys.readouterr().err
    assert err == (
        "ERROR: at most one of positional, --branch, --pr, --name, --skill "
        "may be given (got: positional, --branch)\n")


def test_main_cwd_combined_with_positional(capsys):
    assert main(["feat", "--cwd", "."]) == 1
    assert "--cwd cannot combine with positional/--branch/--pr" in capsys.readouterr().err


def test_main_cwd_missing_path(tmp_path, capsys):
    p = tmp_path / "nope"
    assert main(["--cwd", str(p)]) == 1
    assert "path does not exist" in capsys.readouterr().err


def test_main_name_requires_repo_or_cwd(capsys):
    assert main(["--name", "x"]) == 1
    assert capsys.readouterr().err == (
        "ERROR: --name and --skill require --repo <name> or --cwd <path>\n")


def test_main_review_with_skill(tmp_path, capsys):
    assert main(["--review", "--skill", "s", "--cwd", str(tmp_path)]) == 1
    assert "--review needs a PR or branch source" in capsys.readouterr().err
