import json
import os
import stat
import tempfile

import pytest

TMP_HOME = tempfile.mkdtemp(prefix="cockpit-b10-")
os.environ["HOME"] = TMP_HOME
os.environ["COCKPITTMP_HOME"] = os.path.join(TMP_HOME, "ch")


def run_main(tmp_path, monkeypatch, cfg, argv):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("gh", "git"):
        f = bin_dir / name
        f.write_text("#!/bin/sh\nexit 0\n")
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    from cockpit.lib import config
    import cockpit.cockpit as cockpit

    config.ensure_state_dirs()
    config.CONFIG_PATH.write_text(json.dumps(cfg), encoding="utf-8")
    config.reset_config_cache()
    try:
        return cockpit.main(argv)
    finally:
        config.reset_config_cache()


def test_watch_rejects_slow_poll_below_minimum(tmp_path, monkeypatch, capsys):
    rc = run_main(tmp_path, monkeypatch,
              {"repos": [], "slow_poll_interval_seconds": 4}, ["--watch"])
    assert rc == 2
    assert "config slow_poll_interval_seconds must be >= 5" in capsys.readouterr().err


@pytest.mark.parametrize("val", [-1, 1, 4])
def test_watch_rejects_bad_fast_poll(tmp_path, monkeypatch, capsys, val):
    rc = run_main(tmp_path, monkeypatch,
              {"repos": [], "fast_poll_interval_seconds": val}, ["--watch"])
    assert rc == 2
    assert ("config fast_poll_interval_seconds must be 0 (disable) or >= 5"
            in capsys.readouterr().err)
