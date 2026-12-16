import json
import os
import tempfile

ROOT = tempfile.mkdtemp(prefix="cockpit-cli-extra-")
os.environ["COCKPIT_HOME"] = os.path.join(ROOT, "home")
os.environ["COCKPIT_RUNTIME_DIR"] = os.path.join(ROOT, "run")
os.environ["XDG_STATE_HOME"] = os.path.join(ROOT, "state")

import cockpit.cli as cli  # noqa: E402
import cockpit.config_cmd as config_cmd  # noqa: E402
import cockpit.status as status  # noqa: E402
from cockpit.lib import config as cfgmod  # noqa: E402
from cockpit.lib import hidden  # noqa: E402


def write_cfg(data):
    os.makedirs(os.environ["COCKPIT_HOME"], exist_ok=True)
    with open(os.path.join(os.environ["COCKPIT_HOME"], "config.json"), "w") as f:
        json.dump(data, f)
    cfgmod.reset_config_cache()


def test_usage_exact_shape():
    u = cli._usage()
    lines = u.split("\n")
    assert len(lines) == 2
    assert lines[0].endswith("[args]  (no subcommand defaults to watch)")
    assert lines[1] == "config-invoked shims: statusline | starship | idle-pill | seed"
    assert "ports | broadcast | config>" in lines[0]


def test_status_help_and_args(capsys):
    assert cli.main(["status", "--help"]) == 0
    assert capsys.readouterr().out == (
        "usage: cockpit status  (read-only: parked repos and queued retries)\n"
    )
    assert cli.main(["status", "a", "b"]) == 2
    assert capsys.readouterr().err == "cockpit status takes no arguments: ['a', 'b']\n"


def test_status_lists_parked_repos_sorted_and_repeats():
    hidden.toggle_hidden("/r/zeta")
    hidden.toggle_hidden("/r/alpha")
    first = status.render(now=5.0)
    assert first[0] == "parked repos (2): `h` on the row un-parks"
    assert first[1:3] == ["  /r/alpha", "  /r/zeta"]
    assert status.render(now=99.0) == first
    hidden.toggle_hidden("/r/zeta")
    hidden.toggle_hidden("/r/alpha")
    assert status.render(now=5.0)[0] == "parked repos (0): `h` on the row un-parks"


def test_config_inspect_non_ascii_and_empty(capsys, tmp_path):
    write_cfg({"repos": [{"name": "Café", "path": str(tmp_path / "c")}]})
    assert config_cmd.main(["inspect"]) == 0
    out = capsys.readouterr().out
    assert "Café" in out
    assert json.loads(out)["repos"][0]["name"] == "Café"


def test_config_tickets_output_lines(capsys, tmp_path):
    write_cfg({"repos": [{"name": "Delta", "path": str(tmp_path / "d")}]})
    assert config_cmd.main(["tickets", "--repo", "delta"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("repo: Delta\nprovider: ")
    assert out == "repo: Delta\nprovider: none\n"
