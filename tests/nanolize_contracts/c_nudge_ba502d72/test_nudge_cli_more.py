import os
import tempfile

HOME_DIR = tempfile.mkdtemp(prefix="nudge-more-home-")
os.environ["COCKPIT_HOME"] = HOME_DIR

import pytest  # noqa: E402

from cockpit.lib.nudge_cli import main  # noqa: E402

GH = """#!/bin/sh
if [ "$1" = repo ]; then
  echo '{"owner":{"login":"acme"},"name":"widget","url":"https://github.com/acme/widget"}'
  exit 0
fi
echo 'no pull requests found for branch "x"' >&2
exit 1
"""


def prepare(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.chdir(work)


def test_list_is_sorted_and_reason_optional(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "31"]) == 0
    assert main(["mute", "30", "--reason", "noisy"]) == 0
    capsys.readouterr()
    assert main(["list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "acme_widget#30  muted  until forever  — noisy",
        "acme_widget#31  muted  until forever",
    ]
    assert main(["forget", "30"]) == 0
    assert main(["forget", "31"]) == 0
    capsys.readouterr()


def test_remute_replaces_reason_and_unmute_clears_it(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "40", "--reason", "first"]) == 0
    assert main(["mute", "40"]) == 0
    capsys.readouterr()
    assert main(["status", "40"]) == 0
    assert capsys.readouterr().out == "PR #40: muted until forever\n"
    assert main(["mute", "40", "--reason", "again"]) == 0
    assert main(["unmute", "40"]) == 0
    capsys.readouterr()
    assert main(["status", "40"]) == 0
    assert capsys.readouterr().out == "PR #40: not muted\n"
    assert main(["mute", "40"]) == 0
    capsys.readouterr()
    assert main(["status", "40"]) == 0
    assert "reason" not in capsys.readouterr().out
    assert main(["forget", "40"]) == 0
    capsys.readouterr()


def test_mute_after_snooze_shows_muted(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["snooze", "50"]) == 0
    assert main(["mute", "50", "--until", "1h", "--reason", "r"]) == 0
    capsys.readouterr()
    assert main(["status", "50"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("PR #50: muted until 20")
    assert out.endswith("\n  reason: r\n")
    assert main(["forget", "50"]) == 0
    capsys.readouterr()


@pytest.mark.parametrize("dur", ["xyz", "5q"])
def test_bad_until_leaves_no_mute(tmp_path, monkeypatch, capsys, dur):
    prepare(tmp_path, monkeypatch)
    rc = main(["mute", "60", "--until", dur])
    capsys.readouterr()
    assert rc == 2
    assert main(["status", "60"]) == 0
    assert capsys.readouterr().out == "PR #60: not muted\n"


def test_forget_resets_snooze_state(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["snooze", "70"]) == 0
    assert main(["forget", "70"]) == 0
    capsys.readouterr()
    assert main(["status", "70"]) == 0
    assert capsys.readouterr().out == "PR #70: not muted\n"
    assert main(["wake", "70"]) == 0
    assert capsys.readouterr().out == "PR #70: already awake — re-stamped\n"
    assert main(["forget", "70"]) == 0
    capsys.readouterr()
