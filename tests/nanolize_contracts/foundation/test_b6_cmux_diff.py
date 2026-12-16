import json
import os
import stat

import pytest

from cockpit.lib import cmux as cmux_mod

SCRIPT = """#!/bin/sh
d="$FAKE_DIR"
echo "$*" >> "$d/calls.log"
case "$1" in
  diff)
    printf '%s\\n' "$@" > "$d/diff.argv"
    pwd > "$d/diff.cwd"
    echo "surf=$CMUX_SURFACE_ID ws=$CMUX_WORKSPACE_ID" > "$d/diff.env"
    case " $* " in *" - "*) cat > "$d/diff.stdin";; esac
    printf '%s' "$FAKE_DIFF_OUT"
    printf '%s' "$FAKE_DIFF_ERR" >&2
    exit "${FAKE_DIFF_RC:-0}"
    ;;
  tree) printf '%s' "$FAKE_TREE" ;;
esac
exit 0
"""


def tree_json(pane="pane-uuid", workspace="ws-uuid", surfaces=()):
    return json.dumps(
        {
            "caller": {"pane_id": pane, "workspace_id": workspace},
            "windows": [
                {"workspaces": [{"id": workspace, "panes": [{"surfaces": list(surfaces)}]}]}
            ],
        }
    )


@pytest.fixture
def fake(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "cmux"
    exe.write_text(SCRIPT)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_DIR", str(state))
    monkeypatch.setenv("FAKE_TREE", tree_json())
    monkeypatch.setenv("FAKE_DIFF_OUT", "OK surface=surface:9 pane=pane:9\n")
    monkeypatch.setenv("FAKE_DIFF_ERR", "")
    monkeypatch.setenv("FAKE_DIFF_RC", "0")

    class F:
        dir = state

        def calls(self):
            p = state / "calls.log"
            return p.read_text().splitlines() if p.exists() else []

        def verbs(self):
            return [c.split()[0] for c in self.calls()]

        def argv(self):
            return (state / "diff.argv").read_text().splitlines()

    return F()


def opt(argv, flag):
    return argv[argv.index(flag) + 1]


def test_pipes_patch_and_sets_both_cwd_inputs(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "surface:mine")
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "workspace:mine")
    wd = tmp_path / "wt"
    wd.mkdir()
    assert cmux_mod.render_diff("the patch", cwd=wd, title="t") == ""
    argv = fake.argv()
    assert opt(argv, "--cwd") == str(wd)
    assert (fake.dir / "diff.cwd").read_text().strip() == os.path.realpath(wd)
    assert (fake.dir / "diff.stdin").read_text() == "the patch"
    assert "-" in argv and "--source" not in argv
    assert opt(argv, "--layout") == "unified"
    assert opt(argv, "--focus") == "true"
    assert "--workspace" not in argv and "--surface" not in argv
    assert (fake.dir / "diff.env").read_text().strip() == "surf=surface:mine ws=workspace:mine"


def test_source_and_base_instead_of_stdin(fake, tmp_path):
    assert cmux_mod.render_diff(source="branch", base="origin/stage", cwd=tmp_path, title="t") == ""
    argv = fake.argv()
    assert opt(argv, "--source") == "branch"
    assert opt(argv, "--base") == "origin/stage"
    assert "-" not in argv
    assert not (fake.dir / "diff.stdin").exists()


def test_needs_exactly_one_of_patch_or_source(fake, tmp_path):
    with pytest.raises(ValueError):
        cmux_mod.render_diff(cwd=tmp_path, title="t")
    with pytest.raises(ValueError):
        cmux_mod.render_diff("d", source="branch", cwd=tmp_path, title="t")
    assert fake.calls() == []


def test_browser_disabled_names_the_fix(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DIFF_RC", "1")
    monkeypatch.setenv("FAKE_DIFF_ERR", "browser_disabled")
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "cmux enable-browser" in msg
    assert fake.verbs() == ["diff"]


def test_other_failures_reported_and_move_nothing(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DIFF_RC", "1")
    monkeypatch.setenv("FAKE_DIFF_ERR", "kaboom")
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "kaboom" in msg
    assert fake.verbs() == ["diff"]


def test_inert_without_cmux(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "requires cmux" in msg


def test_rehomes_viewer_into_callers_pane(fake, tmp_path):
    assert cmux_mod.render_diff("d", cwd=tmp_path, title="t") == ""
    assert fake.verbs() == ["diff", "tree", "move-surface"]
    tree = fake.calls()[1].split()
    assert "--workspace" not in tree and "--surface" not in tree
    move = fake.calls()[2].split()
    assert opt(move, "--surface") == "surface:9"
    assert opt(move, "--pane") == "pane-uuid"
    assert opt(move, "--focus") == "true"


@pytest.mark.parametrize(
    "out,tree",
    [
        ("OK\n", None),
        ("OK surface=surface:9\n", "not json"),
        ("OK surface=surface:9\n", json.dumps({"caller": {}})),
    ],
    ids=["no-surface", "unreadable-tree", "no-caller-pane"],
)
def test_split_stands_when_move_unresolvable(fake, tmp_path, monkeypatch, out, tree):
    monkeypatch.setenv("FAKE_DIFF_OUT", out)
    if tree is not None:
        monkeypatch.setenv("FAKE_TREE", tree)
    assert cmux_mod.render_diff("d", cwd=tmp_path, title="t") == ""
    assert "move-surface" not in fake.verbs()


URL = cmux_mod.DIFF_VIEWER_URL_PREFIX + "abc/diff-1.html"


def test_close_viewers_by_uuid(fake, monkeypatch):
    monkeypatch.setenv(
        "FAKE_TREE",
        tree_json(
            surfaces=[
                {"id": "term-uuid", "ref": "surface:1", "type": "terminal", "url": None},
                {"id": "diff-uuid", "ref": "surface:2", "type": "browser", "url": URL},
            ]
        ),
    )
    assert cmux_mod.close_diff_viewers() == 1
    closes = [c.split() for c in fake.calls() if c.startswith("close-surface")]
    assert len(closes) == 1 and opt(closes[0], "--surface") == "diff-uuid"


def test_close_viewers_leaves_other_tabs(fake, monkeypatch):
    monkeypatch.setenv(
        "FAKE_TREE",
        tree_json(
            surfaces=[
                {"id": "page", "type": "browser", "url": "https://example.com/pr/1"},
                {"id": "named", "type": "browser", "url": None, "title": "PR #4"},
            ]
        ),
    )
    assert cmux_mod.close_diff_viewers() == 0
    assert fake.verbs() == ["tree"]


def test_close_viewers_scoped_to_callers_workspace(fake, monkeypatch):
    tree = json.loads(tree_json(surfaces=[{"id": "mine", "url": URL}]))
    tree["windows"][0]["workspaces"].append(
        {"id": "other-ws", "panes": [{"surfaces": [{"id": "elsewhere", "url": URL}]}]}
    )
    monkeypatch.setenv("FAKE_TREE", json.dumps(tree))
    assert cmux_mod.close_diff_viewers() == 1
    closes = [c.split() for c in fake.calls() if c.startswith("close-surface")]
    assert [opt(c, "--surface") for c in closes] == ["mine"]


def test_close_viewers_without_caller(fake, monkeypatch):
    monkeypatch.setenv("FAKE_TREE", "not json")
    assert cmux_mod.close_diff_viewers() == 0
    assert fake.verbs() == ["tree"]
