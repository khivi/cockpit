"""`cockpit --watch` poll-interval validation through `cockpit.cockpit.main`."""

import json
import os
import stat
import subprocess
import sys

import pytest


@pytest.fixture
def cockpit_main(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("gh", "git"):
        f = bin_dir / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "COCKPIT_HOME": str(home),
        "COCKPIT_RUNTIME_DIR": str(tmp_path / "run"),
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
    }

    def run(cfg, argv):
        (home / "config.json").write_text(json.dumps(cfg))
        script = (
            "import json, sys, cockpit.cockpit as c; "
            f"rc = c.main({argv!r}); "
            "print(json.dumps({'min_poll': c.MIN_POLL_SECS}), file=sys.__stdout__); "
            "raise SystemExit(rc)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        meta = json.loads(proc.stdout.strip().splitlines()[-1])
        return meta["min_poll"], proc.returncode, proc.stderr

    return run


def test_slow_poll_below_minimum_is_rejected(cockpit_main):
    min_poll, rc, err = cockpit_main(
        {"repos": [], "slow_poll_interval_seconds": 4}, ["--watch"]
    )
    assert rc == 2
    assert "slow_poll_interval_seconds must be >= 5" in err
    assert "requires a terminal" not in err
    assert min_poll == 5


@pytest.mark.parametrize("fast", [-1, 1, 4])
def test_bad_fast_poll_is_rejected(cockpit_main, fast):
    _, rc, err = cockpit_main(
        {"repos": [], "fast_poll_interval_seconds": fast}, ["--watch"]
    )
    assert rc == 2
    assert "fast_poll_interval_seconds must be 0 (disable) or >= 5" in err
    assert "requires a terminal" not in err


@pytest.mark.parametrize(
    "cfg",
    [
        {"repos": []},
        {"repos": [], "fast_poll_interval_seconds": 0},
        {"repos": [], "fast_poll_interval_seconds": 5},
        {"repos": [], "slow_poll_interval_seconds": 5},
        {
            "repos": [],
            "slow_poll_interval_seconds": 600,
            "fast_poll_interval_seconds": 45,
        },
    ],
)
def test_valid_intervals_reach_the_watch_loop(cockpit_main, cfg):
    # Under capture there is no TTY, so the watch loop refuses with 2
    # and its own message, which is how reaching it shows.
    _, rc, err = cockpit_main(cfg, ["--watch", "--dry"])
    assert rc == 2
    assert "requires a terminal" in err
    assert "poll_interval_seconds must be" not in err
