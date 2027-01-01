"""`cockpit status` lists remembered state, read-only."""

from __future__ import annotations

import json
import os
import time

from cockpit import cli, status
from cockpit.lib import daemon_signal, deliver, hidden
from cockpit.lib.teardown_types import TeardownRequest


def _point(monkeypatch, tmp_path):
    monkeypatch.setattr(hidden, "HIDDEN_PATH", tmp_path / "hidden.json")
    monkeypatch.setattr(deliver, "STATE_DIR", tmp_path / "deliver")
    monkeypatch.setattr(daemon_signal, "STATE_DIR", tmp_path / "close")


def test_empty_state(monkeypatch, tmp_path):
    _point(monkeypatch, tmp_path)
    out = "\n".join(status.render())
    assert "parked repos (0)" in out
    assert "queued deliveries (0)" in out


def test_lists_every_store_with_age_and_deletes_nothing(monkeypatch, tmp_path):
    _point(monkeypatch, tmp_path)
    (tmp_path / "hidden.json").write_text(json.dumps(["/r/parked"]))
    seed = deliver.enqueue("UUID-1", "x", tag="seed", ttl=600, now=time.time() - 3600)
    ask = deliver.enqueue("UUID-2", "hi", tag="ask-queued", ttl=4 * 86400)
    close = daemon_signal.enqueue(
        TeardownRequest(ref="workspace:3", name="feat", repo_name="svc")
    )
    assert seed is not None and ask is not None and close is not None
    old = time.time() - 2 * 86400
    for p in (seed, ask, close):
        os.utime(p, (old, old))

    out = "\n".join(status.render())

    assert "/r/parked" in out
    assert "UUID-1  seed  2d  (stale" in out
    assert "UUID-2  ask-queued  2d\n" in out + "\n"
    assert "svc/feat  close  2d  (stale" in out
    assert seed.exists() and ask.exists() and close.exists()


def test_cli_routes_status_and_rejects_args(monkeypatch, tmp_path, capsys):
    _point(monkeypatch, tmp_path)
    assert cli.main(["status"]) == 0
    assert "parked repos" in capsys.readouterr().out
    assert cli.main(["status", "--x"]) == 2


def test_help_prints_usage_and_exits_zero(capsys):
    assert status.main(["--help"]) == 0
    assert capsys.readouterr().out.startswith("usage: cockpit status")
