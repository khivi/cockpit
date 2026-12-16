import json
import os
import tempfile

ROOT = tempfile.mkdtemp(prefix="cockpit-cli-test-")
os.environ["COCKPIT_HOME"] = os.path.join(ROOT, "home")
os.environ["COCKPIT_RUNTIME_DIR"] = os.path.join(ROOT, "run")
os.environ["XDG_STATE_HOME"] = os.path.join(ROOT, "state")

import cockpit.cli as cli  # noqa: E402
import cockpit.config_cmd as config_cmd  # noqa: E402
import cockpit.status as status  # noqa: E402
from cockpit.lib import config as cfgmod  # noqa: E402


def write_cfg(data):
    os.makedirs(os.environ["COCKPIT_HOME"], exist_ok=True)
    with open(os.path.join(os.environ["COCKPIT_HOME"], "config.json"), "w") as f:
        json.dump(data, f)
    cfgmod.reset_config_cache()


def test_usage_text_and_help(capsys):
    u = cli._usage()
    assert u.startswith("usage: cockpit <watch | setup | teardown | new")
    assert "config> [args]" in u
    assert "\nconfig-invoked shims: statusline | starship | idle-pill | seed" in u
    assert cli.main(["--help"]) == 0
    assert capsys.readouterr().out == u + "\n"
    assert cli.main(["-h"]) == 0
    assert capsys.readouterr().out == u + "\n"


def test_unknown_subcommand(capsys):
    assert cli.main(["bogus"]) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err == f"cockpit: unknown subcommand 'bogus'\n{cli._usage()}\n"


def test_version(capsys):
    assert cli.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("cockpit ") and out.endswith("\n")
    assert cli.main(["-V"]) == 0
    assert capsys.readouterr().out == out


def test_teardown_args(capsys):
    assert cli.main(["teardown", "--help"]) == 0
    assert capsys.readouterr().out == "usage: cockpit teardown  (reverse setup's ~/.claude writes)\n"
    assert cli.main(["teardown", "-h"]) == 0
    capsys.readouterr()
    assert cli.main(["teardown", "--hepl"]) == 2
    assert capsys.readouterr().err == "cockpit teardown takes no arguments: ['--hepl']\n"


def test_parsers_table():
    table = cli.parsers()
    for sub in ("watch", "setup", "new", "close", "diff", "nudge", "broadcast", "ports", "config"):
        assert table[sub] is not None
    for sub in ("teardown", "status", "statusline", "starship", "idle-pill", "seed"):
        assert table[sub] is None


def test_status_empty_and_cli_dispatch(capsys):
    lines = status.render(now=1000.0)
    assert lines == [
        "parked repos (0): `h` on the row un-parks",
        "pending seed retries (0)",
        "queued asks (0)",
        "queued close requests (0)",
    ]
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out == "\n".join(lines) + "\n"
    assert cli.main(["status", "x"]) == 2
    assert "takes no arguments" in capsys.readouterr().err


def test_config_inspect_whole_and_repo(capsys, tmp_path):
    write_cfg({"repos": [{"name": "Alpha", "path": str(tmp_path / "a")}]})
    assert config_cmd.main(["inspect"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["repos"][0]["name"] == "Alpha"
    assert cli.main(["config", "inspect", "--repo", "alpha"]) == 0
    out = capsys.readouterr().out
    assert '"name": "Alpha"' in out
    assert "tickets.provider: " in out


def test_config_unknown_repo(capsys, tmp_path):
    write_cfg({"repos": [{"name": "Beta", "path": str(tmp_path / "b")},
                          {"path": str(tmp_path / "Zed")}]})
    assert config_cmd.main(["inspect", "--repo", "nope"]) == 2
    assert capsys.readouterr().err == (
        "cockpit config inspect: unknown repo 'nope'; configured: Beta, Zed\n"
    )
    assert config_cmd.main(["tickets", "--repo", "nope"]) == 2
    assert "cockpit config tickets: unknown repo 'nope'" in capsys.readouterr().err
    write_cfg({"repos": []})
    assert config_cmd.main(["tickets", "--repo", "x"]) == 2
    assert "configured: (none)" in capsys.readouterr().err


def test_config_tickets_repo(capsys, tmp_path):
    write_cfg({"repos": [{"name": "Gamma", "path": str(tmp_path / "g")}]})
    assert config_cmd.main(["tickets", "--repo", "GAMMA"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("repo: Gamma\nprovider: ")
