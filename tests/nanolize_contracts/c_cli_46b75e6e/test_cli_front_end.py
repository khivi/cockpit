import argparse

import cockpit.cli as cli
from cockpit.cli import main, parsers
from cockpit.config_cmd import main as config_main
from cockpit.status import render


def test_usage_text():
    u = cli._usage()
    head, _, shims = u.partition("\nconfig-invoked shims: ")
    assert head.startswith("usage: cockpit <watch | setup | teardown | new | close")
    assert head.endswith("config> [args]  (no subcommand defaults to watch)")
    assert shims == "statusline | starship | idle-pill | seed"


def test_help_flags_print_usage(capsys):
    for flag in ("--help", "-h"):
        assert main([flag]) == 0
        assert capsys.readouterr().out == cli._usage() + "\n"


def test_version_flags(capsys):
    for flag in ("-V", "--version"):
        assert main([flag]) == 0
        out = capsys.readouterr().out
        assert out.startswith("cockpit ") and out.endswith("\n")
        assert len(out.strip()) > len("cockpit ")


def test_unknown_subcommand(capsys):
    assert main(["bogus"]) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err == f"cockpit: unknown subcommand 'bogus'\n{cli._usage()}\n"


def test_teardown_help_and_bad_args_do_not_uninstall(capsys):
    for flag in (["-h"], ["--help"]):
        assert main(["teardown", *flag]) == 0
        assert capsys.readouterr().out == (
            "usage: cockpit teardown  (reverse setup's ~/.claude writes)\n"
        )
    assert main(["teardown", "--hepl"]) == 2
    cap = capsys.readouterr()
    assert cap.err == "cockpit teardown takes no arguments: ['--hepl']\n"
    assert cap.out == ""


def test_status_rejects_arguments(capsys):
    assert main(["status", "x"]) == 2
    assert capsys.readouterr().err == "cockpit status takes no arguments: ['x']\n"
    assert main(["status", "--help"]) == 0
    assert capsys.readouterr().out == (
        "usage: cockpit status  (read-only: parked repos and queued retries)\n"
    )


def test_parsers_table():
    table = parsers()
    for sub in (
        "watch",
        "setup",
        "new",
        "close",
        "diff",
        "nudge",
        "broadcast",
        "ports",
        "config",
    ):
        assert isinstance(table[sub], argparse.ArgumentParser)
    for sub in ("teardown", "status", "statusline", "starship", "idle-pill", "seed"):
        assert table[sub] is None
    watch, setup = table["watch"], table["setup"]
    assert watch is not None and setup is not None
    assert watch.format_usage() == setup.format_usage()


def test_status_render_shape():
    lines = render(now=1.0e9)
    assert lines[0].startswith("parked repos (")
    assert lines[0].split("):")[0].split("(")[1].isdigit()
    heads = [ln for ln in lines if not ln.startswith("  ")]
    assert heads[1].startswith("pending seed retries (")
    assert heads[2].startswith("queued asks (")
    assert heads[3].startswith("queued close requests (")
    assert len(heads) == 4
    assert render(now=1.0e9) == lines


def test_status_main_prints_render(capsys):
    assert main(["status"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("parked repos (")


def test_config_unknown_repo(capsys):
    for verb in ("inspect", "tickets"):
        assert config_main([verb, "--repo", "no-such-repo-xyz"]) == 2
        cap = capsys.readouterr()
        assert cap.out == ""
        assert cap.err.startswith(
            f"cockpit config {verb}: unknown repo 'no-such-repo-xyz'; configured: "
        )
    assert main(["config", "inspect", "--repo", "no-such-repo-xyz"]) == 2
