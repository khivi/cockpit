import pytest

from cockpit.spawn import detect_source, main, parse_args


@pytest.mark.parametrize(
    "value,expected",
    [
        ("http://github.com/o/r/pull/3", ("pr", "3", "o/r")),
        ("https://github.com/o/r/actions/runs/5/attempts/2", ("actions", "5", "o/r")),
        ("https://github.com/o/r/actions/runs/5/attempts/2/job/8", ("actions", "5:8", "o/r")),
        ("#", ("branch", "#", None)),
        ("#12", ("pr", "12", None)),
        ("a-1", ("branch", "a-1", None)),
        ("ABCDEF-1", ("linear", "ABCDEF-1", None)),
        ("ABCDEFG-1", ("branch", "ABCDEFG-1", None)),
        ("R2D2-7", ("branch", "R2D2-7", None)),
    ],
)
def test_detect_source_edges(value, expected):
    assert detect_source(value) == expected


def test_parse_args_all_options_and_defaults():
    a = parse_args(["--branch", "b", "--cwd", "/x", "--name", "n", "--pr", "4", "--skill", "s"])
    assert (a.branch, a.cwd, a.name, a.pr, a.skill) == ("b", "/x", "n", "4", "s")
    assert a.repo is None and a.context is None and a.positional is None


def test_parse_args_addendum_only_after_first_separator_and_joined():
    a = parse_args(["x", "--", "a", "--", "b"])
    assert a.claude_addendum == "a -- b"


def test_main_error_sequence_repeats(capsys, tmp_path):
    for _ in range(2):
        assert main(["--review", "--cwd", str(tmp_path)]) == 1
        err = capsys.readouterr().err
        assert err == (
            "ERROR: --review needs a PR or branch source (positional/--branch/--pr); "
            "it cannot combine with --skill or a bare --cwd\n"
        )


def test_main_mutex_lists_all_given(capsys):
    assert main(["--pr", "1", "--name", "n", "--skill", "s"]) == 1
    assert capsys.readouterr().err == (
        "ERROR: at most one of positional, --branch, --pr, --name, --skill "
        "may be given (got: --pr, --name, --skill)\n"
    )


def test_main_cwd_missing_message(capsys, tmp_path):
    p = str(tmp_path / "gone")
    assert main(["--cwd", p]) == 1
    assert capsys.readouterr().err == f"ERROR: --cwd {p!r}: path does not exist\n"
