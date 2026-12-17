"""`cockpit --watch` poll-interval validation through `cockpit.cockpit.main`."""

import json
import os
import stat
import sys

import pytest


@pytest.fixture
def cockpit_main(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("gh", "git"):
        f = bin_dir / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COCKPIT_HOME", str(home))
    monkeypatch.setenv("COCKPIT_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    saved = {
        k: v
        for k, v in sys.modules.items()
        if k == "cockpit" or k.startswith("cockpit.")
    }
    for k in saved:
        sys.modules.pop(k)

    def run(cfg, argv):
        (home / "config.json").write_text(json.dumps(cfg))
        import cockpit.cockpit as cockpit

        return cockpit, cockpit.main(argv)

    yield run
    for k in [k for k in sys.modules if k == "cockpit" or k.startswith("cockpit.")]:
        sys.modules.pop(k)
    sys.modules.update(saved)


def test_slow_poll_below_minimum_is_rejected(cockpit_main, capsys):
    cockpit, rc = cockpit_main(
        {"repos": [], "slow_poll_interval_seconds": 4}, ["--watch"]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "slow_poll_interval_seconds must be >= 5" in err
    assert "requires a terminal" not in err
    assert cockpit.MIN_POLL_SECS == 5


@pytest.mark.parametrize("fast", [-1, 1, 4])
def test_bad_fast_poll_is_rejected(cockpit_main, capsys, fast):
    cockpit, rc = cockpit_main(
        {"repos": [], "fast_poll_interval_seconds": fast}, ["--watch"]
    )
    assert rc == 2
    err = capsys.readouterr().err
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
def test_valid_intervals_reach_the_watch_loop(cockpit_main, capsys, cfg):
    # Under pytest capture there is no TTY, so the watch loop refuses with 2
    # and its own message, which is how reaching it shows.
    _, rc = cockpit_main(cfg, ["--watch", "--dry"])
    err = capsys.readouterr().err
    assert rc == 2
    assert "requires a terminal" in err
    assert "poll_interval_seconds must be" not in err
