"""render_diff / close_diff_viewers driven against a fake `cmux` executable."""

from __future__ import annotations

import json
import os
import stat

import pytest

import cockpit.lib.cmux as cmux_mod

# Logs every invocation (verb, then args, unit-separator joined) to $FAKE_LOG.
# `diff` records stdin/cwd/env and answers per FAKE_* variables; `tree` prints
# the contents of $FAKE_TREE.
SCRIPT = """#!/bin/sh
verb="$1"
{
  printf '%s' "$verb"
  shift
  for a in "$@"; do printf '\\037%s' "$a"; done
  printf '\\n'
} >> "$FAKE_LOG"
case "$verb" in
  diff)
    has_dash=0
    for a in "$@"; do [ "$a" = "-" ] && has_dash=1; done
    if [ "$has_dash" = 1 ]; then cat > "$FAKE_STDIN"; else : > "$FAKE_STDIN"; fi
    pwd -P > "$FAKE_PWD"
    printf '%s' "$CMUX_SURFACE_ID" > "$FAKE_SURF"
    printf '%s' "$FAKE_ERR" >&2
    printf '%s' "$FAKE_OUT"
    exit "${FAKE_RC:-0}"
    ;;
  tree)
    cat "$FAKE_TREE"
    ;;
esac
exit 0
"""

DIFF_URL = cmux_mod.DIFF_VIEWER_URL_PREFIX + "abc/diff-1.html"


def tree_json(pane="pane-uuid", workspace="ws-uuid", surfaces=()):
    return json.dumps(
        {
            "caller": {"pane_id": pane, "workspace_id": workspace},
            "windows": [
                {
                    "workspaces": [
                        {"id": workspace, "panes": [{"surfaces": list(surfaces)}]}
                    ]
                }
            ],
        }
    )


class Fake:
    def __init__(self, root, monkeypatch):
        self.root = root
        self.bin = root / "bin"
        self.bin.mkdir()
        exe = self.bin / "cmux"
        exe.write_text(SCRIPT)
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
        self.log = root / "log"
        self.log.write_text("")
        self.stdin = root / "stdin"
        self.pwd = root / "pwd"
        self.surf = root / "surf"
        self.treefile = root / "tree"
        self.treefile.write_text(tree_json())
        monkeypatch.setenv("PATH", str(self.bin) + os.pathsep + os.environ["PATH"])
        monkeypatch.setenv("FAKE_LOG", str(self.log))
        monkeypatch.setenv("FAKE_STDIN", str(self.stdin))
        monkeypatch.setenv("FAKE_PWD", str(self.pwd))
        monkeypatch.setenv("FAKE_SURF", str(self.surf))
        monkeypatch.setenv("FAKE_TREE", str(self.treefile))
        monkeypatch.setenv("FAKE_OUT", "OK surface=surface:9 pane=pane:9\n")
        monkeypatch.setenv("FAKE_ERR", "")
        monkeypatch.setenv("FAKE_RC", "0")
        monkeypatch.setenv("COCKPIT_TEST_MARK", "1")
        self.mp = monkeypatch

    def calls(self):
        out = []
        for line in self.log.read_text().splitlines():
            parts = line.split("\x1f")
            out.append(parts)
        return out

    def verbs(self):
        return [c[0] for c in self.calls()]

    def of(self, verb):
        return [c for c in self.calls() if c[0] == verb]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    return Fake(tmp_path, monkeypatch)


def arg(argv, flag):
    return argv[argv.index(flag) + 1]


def test_render_diff_pipes_a_patch_and_sets_both_cwd_inputs(fake, tmp_path):
    work = tmp_path / "wt"
    work.mkdir()
    msg = cmux_mod.render_diff("the patch", cwd=work, title="t")
    assert msg == ""
    (diff,) = fake.of("diff")
    assert fake.stdin.read_text() == "the patch"
    assert fake.pwd.read_text().strip() == str(work.resolve())
    assert arg(diff, "--cwd") == str(work)
    assert "-" in diff and "--source" not in diff
    assert arg(diff, "--title") == "t"


def test_render_diff_never_touches_the_environment(fake, tmp_path):
    fake.mp.setenv("CMUX_SURFACE_ID", "surface:mine")
    msg = cmux_mod.render_diff("diff", cwd=tmp_path, title="t")
    assert msg == ""
    (diff,) = fake.of("diff")
    assert fake.surf.read_text() == "surface:mine"
    assert "--workspace" not in diff and "--surface" not in diff


def test_render_diff_uses_a_source_instead_of_stdin(fake, tmp_path):
    msg = cmux_mod.render_diff(
        source="branch", base="origin/stage", cwd=tmp_path, title="t"
    )
    assert msg == ""
    (diff,) = fake.of("diff")
    assert arg(diff, "--source") == "branch"
    assert arg(diff, "--base") == "origin/stage"
    assert "-" not in diff
    assert fake.stdin.read_text() == ""


def test_render_diff_is_always_unified_and_takes_focus(fake, tmp_path):
    cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    (diff,) = fake.of("diff")
    assert arg(diff, "--layout") == "unified"
    assert arg(diff, "--focus") == "true"


def test_render_diff_needs_exactly_one_of_patch_or_source(fake, tmp_path):
    with pytest.raises(ValueError):
        cmux_mod.render_diff(cwd=tmp_path, title="t")
    with pytest.raises(ValueError):
        cmux_mod.render_diff("d", source="branch", cwd=tmp_path, title="t")
    assert fake.calls() == []


def test_render_diff_names_the_browser_fix(fake, tmp_path):
    fake.mp.setenv("FAKE_RC", "1")
    fake.mp.setenv("FAKE_ERR", "browser_disabled")
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "cmux enable-browser" in msg


def test_render_diff_reports_other_failures_verbatim_and_moves_nothing(fake, tmp_path):
    fake.mp.setenv("FAKE_RC", "1")
    fake.mp.setenv("FAKE_ERR", "kaboom")
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "kaboom" in msg
    assert fake.verbs() == ["diff"]


def test_render_diff_is_inert_without_cmux(fake, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    fake.mp.setenv("PATH", str(empty))
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert "requires cmux" in msg
    assert fake.calls() == []


def test_render_diff_rehomes_the_viewer_into_the_callers_pane(fake, tmp_path):
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert msg == ""
    assert fake.verbs() == ["diff", "tree", "move-surface"]
    (move,) = fake.of("move-surface")
    assert arg(move, "--surface") == "surface:9"
    assert arg(move, "--pane") == "pane-uuid"
    assert arg(move, "--focus") == "true"
    (tree,) = fake.of("tree")
    assert "--workspace" not in tree and "--surface" not in tree


@pytest.mark.parametrize(
    "out,tree",
    [
        ("OK\n", None),
        (None, "not json"),
        (None, json.dumps({"caller": {}})),
    ],
    ids=["diff-named-no-surface", "unreadable-tree", "no-caller-pane"],
)
def test_the_split_stands_when_the_move_cannot_be_resolved(fake, tmp_path, out, tree):
    if out is not None:
        fake.mp.setenv("FAKE_OUT", out)
    if tree is not None:
        fake.treefile.write_text(tree)
    msg = cmux_mod.render_diff("d", cwd=tmp_path, title="t")
    assert msg == ""
    assert "move-surface" not in fake.verbs()


def test_close_diff_viewers_closes_by_uuid_not_ref(fake):
    fake.treefile.write_text(
        tree_json(
            surfaces=[
                {
                    "id": "term-uuid",
                    "ref": "surface:1",
                    "type": "terminal",
                    "url": None,
                },
                {
                    "id": "diff-uuid",
                    "ref": "surface:2",
                    "type": "browser",
                    "url": DIFF_URL,
                },
            ]
        )
    )
    assert cmux_mod.close_diff_viewers() == 1
    (close,) = fake.of("close-surface")
    assert arg(close, "--surface") == "diff-uuid"


def test_close_diff_viewers_leaves_other_browser_tabs_alone(fake):
    fake.treefile.write_text(
        tree_json(
            surfaces=[
                {"id": "page", "type": "browser", "url": "https://example.com/pr/1"},
                {"id": "named", "type": "browser", "url": None, "title": "PR #4"},
            ]
        )
    )
    assert cmux_mod.close_diff_viewers() == 0
    assert "close-surface" not in fake.verbs()


def test_close_diff_viewers_is_scoped_to_the_callers_workspace(fake):
    tree = json.loads(tree_json(surfaces=[{"id": "mine", "url": DIFF_URL}]))
    tree["windows"][0]["workspaces"].append(
        {
            "id": "other-ws",
            "panes": [{"surfaces": [{"id": "elsewhere", "url": DIFF_URL}]}],
        }
    )
    fake.treefile.write_text(json.dumps(tree))
    assert cmux_mod.close_diff_viewers() == 1
    (close,) = fake.of("close-surface")
    assert arg(close, "--surface") == "mine"


def test_close_diff_viewers_does_nothing_without_a_caller(fake):
    fake.treefile.write_text("not json")
    assert cmux_mod.close_diff_viewers() == 0
    assert fake.verbs() == ["tree"]
