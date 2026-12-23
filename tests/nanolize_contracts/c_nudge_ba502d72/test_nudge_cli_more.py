import os

import pytest

from cockpit.lib import nudges
from cockpit.lib.nudge_cli import main

GH = """#!/bin/sh
if [ "$1" = repo ]; then
  echo '{"owner":{"login":"acme"},"name":"widget","url":"https://github.com/acme/widget"}'
  exit 0
fi
if [ "$1" = pr ]; then
  echo "${FAKE_PR:-77}"
  exit 0
fi
exit 1
"""


def prepare(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    monkeypatch.setattr(nudges, "NUDGE_DIR", tmp_path / "nudges")
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.chdir(work)


def test_list_is_sorted_and_reason_optional(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_PR", "31")
    assert main(["mute"]) == 0
    monkeypatch.setenv("FAKE_PR", "30")
    assert main(["mute", "--reason", "noisy"]) == 0
    capsys.readouterr()
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "acme_widget#30  muted  until forever  — noisy",
        "acme_widget#31  muted  until forever",
    ]
    assert main(["forget"]) == 0
    monkeypatch.setenv("FAKE_PR", "31")
    assert main(["forget"]) == 0
    capsys.readouterr()


def test_remute_replaces_reason_and_unmute_clears_it(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "--reason", "first"]) == 0
    assert main(["mute"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "PR #77: muted until forever\n"
    assert main(["mute", "--reason", "again"]) == 0
    assert main(["unmute"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "PR #77: not muted\n"
    assert main(["mute"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert "reason" not in capsys.readouterr().out
    assert main(["forget"]) == 0
    capsys.readouterr()


def test_mute_after_snooze_shows_muted(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["snooze"]) == 0
    assert main(["mute", "--until", "1h", "--reason", "r"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PR #77: muted until 20")
    assert out.endswith("\n  reason: r\n")
    assert main(["forget"]) == 0
    capsys.readouterr()


@pytest.mark.parametrize("dur", ["xyz", "5q"])
def test_bad_until_leaves_no_mute(tmp_path, monkeypatch, capsys, dur):
    prepare(tmp_path, monkeypatch)
    rc = main(["mute", "--until", dur])
    capsys.readouterr()
    assert rc == 2
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "PR #77: not muted\n"


def test_forget_resets_snooze_state(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["snooze"]) == 0
    assert main(["forget"]) == 0
    capsys.readouterr()
    assert main(["status"]) == 0
    assert capsys.readouterr().out == "PR #77: not muted\n"
    assert main(["wake"]) == 0
    assert capsys.readouterr().out == "PR #77: already awake — re-stamped\n"
    assert main(["forget"]) == 0
    capsys.readouterr()
