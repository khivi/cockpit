"""`lib/diff_comments.py` — reading cmux's diff-viewer comment store.

Leaf-module tests against a real store directory on `tmp_path`: the store is
plain JSON written by another process, so the thing worth testing is that we
survive whatever it contains.
"""

from __future__ import annotations

import json

import pytest

from cockpit.lib import diff_comments


@pytest.fixture(autouse=True)
def _store(tmp_path, monkeypatch):
    """Point the module at a throwaway store + ledger.

    Both are module-level constants derived at import, so patching the
    attributes is the only isolation that holds — `$COCKPIT_RUNTIME_DIR` is
    read once, before any test sets it.
    """
    store = tmp_path / "diff-comments"
    store.mkdir()
    monkeypatch.setattr(diff_comments, "STORE_DIR", store)
    monkeypatch.setattr(diff_comments, "DELIVERED", tmp_path / "delivered.json")
    return store


def _write(store, name, root, comments):
    (store / f"{name}.json").write_text(
        json.dumps({"repoRoot": str(root), "comments": comments})
    )


def _comment(cid="c1", path="app/main.py", line=10, message="reduce comments", **over):
    return {
        "id": cid,
        "filePath": path,
        "startLine": line,
        "endLine": line,
        "message": message,
        "side": "additions",
        "lineText": "    return None",
        "submissionText": "Review comment on ...\n\n```diff\n+x\n```\n",
        **over,
    }


def test_pending_finds_comments_filed_against_the_row(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(_store, "a", wt, [_comment()])

    got = diff_comments.pending([wt])

    assert [(c.file, c.line, c.message) for c in got] == [
        ("app/main.py", 10, "reduce comments")
    ]


def test_the_anchor_fields_are_carried_off_the_store(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(_store, "a", wt, [_comment(line=140, endLine=148, side="deletions")])

    (c,) = diff_comments.pending([wt])

    assert (c.line, c.end_line, c.side, c.line_text) == (
        140,
        148,
        "deletions",
        "return None",
    )


def test_a_record_with_no_anchor_keys_reads_as_it_did_before_them(_store, tmp_path):
    """A store written by a cmux predating the fields, which must not become an
    error or a `None` leaking into the print site."""
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(
        _store,
        "a",
        wt,
        [{"id": "c1", "filePath": "a.py", "startLine": 7, "message": "rename"}],
    )

    (c,) = diff_comments.pending([wt])

    assert (c.end_line, c.side, c.line_text) == (0, "", "")


@pytest.mark.covers("diff.comments-neutralized~1")
def test_the_anchored_text_is_neutralized(_store, tmp_path):
    """It is repo content, and on a `review_prs` worktree that is a fork
    contributor's — printed to a terminal cockpit taught to honour OSC 8. A
    hunk carrying its own escape sequence must not reach it intact."""
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(
        _store, "a", wt, [_comment(lineText="x = 1\x1b]8;;http://evil\x07click\x07")]
    )

    (c,) = diff_comments.pending([wt])

    assert "\x1b" not in c.line_text and "\x07" not in c.line_text
    assert c.line_text.startswith("x = 1")
    assert "evil" in c.line_text, "tampering stays visible rather than vanishing"


def test_a_comment_filed_against_another_repo_is_not_delivered(_store, tmp_path):
    """The whole bug this feature exists for: comments pile up under whatever
    repo the daemon was launched in. Those must not leak onto an unrelated row."""
    wt, other = tmp_path / "wt", tmp_path / "dotfiles"
    wt.mkdir()
    other.mkdir()
    _write(_store, "a", other, [_comment()])

    assert diff_comments.pending([wt]) == []


def test_any_candidate_root_matches(_store, tmp_path):
    """Which root cmux records for a worktree is undocumented, so the caller
    offers both its worktree and its main checkout."""
    wt, repo = tmp_path / "wt", tmp_path / "repo"
    wt.mkdir()
    repo.mkdir()
    _write(_store, "a", repo, [_comment()])

    assert len(diff_comments.pending([wt, repo])) == 1


def test_delivered_comments_are_not_sent_twice(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(_store, "a", wt, [_comment(cid="c1"), _comment(cid="c2", line=20)])

    diff_comments.mark_delivered(["c1"])

    assert [c.id for c in diff_comments.pending([wt])] == ["c2"]


def test_mark_delivered_accumulates_across_calls(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(_store, "a", wt, [_comment(cid="c1"), _comment(cid="c2", line=20)])

    diff_comments.mark_delivered(["c1"])
    diff_comments.mark_delivered(["c2"])

    assert diff_comments.pending([wt]) == []


def test_an_empty_comment_is_nothing_to_deliver(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _write(_store, "a", wt, [_comment(message="   "), _comment(cid="", message="x")])

    assert diff_comments.pending([wt]) == []


def test_a_corrupt_store_file_fails_open(_store, tmp_path):
    """Another process owns these files; a half-written one must cost us the
    comments in it, never the send."""
    wt = tmp_path / "wt"
    wt.mkdir()
    (_store / "bad.json").write_text("{not json")
    _write(_store, "good", wt, [_comment()])

    assert len(diff_comments.pending([wt])) == 1


def test_a_missing_store_is_silent(_store, tmp_path, monkeypatch):
    monkeypatch.setattr(diff_comments, "STORE_DIR", tmp_path / "nope")

    assert diff_comments.pending([tmp_path]) == []


def test_an_unwritable_ledger_costs_a_repeat_not_a_crash(_store, tmp_path, monkeypatch):
    monkeypatch.setattr(
        diff_comments, "DELIVERED", tmp_path / "no-such-dir" / "x" / "d.json"
    )

    def _boom(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(diff_comments.Path, "mkdir", _boom)
    diff_comments.mark_delivered(["c1"])  # must not raise


def test_pending_by_root_buckets_by_each_files_own_root(_store, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _write(_store, "a", a, [_comment(cid="c1")])
    _write(_store, "b", b, [_comment(cid="c2", line=20)])

    got = diff_comments.pending_by_root({str(a.resolve()), str(b.resolve())})

    assert [c.id for c in got[str(a.resolve())]] == ["c1"]
    assert [c.id for c in got[str(b.resolve())]] == ["c2"]


def test_pending_by_root_omits_roots_asked_for_but_absent(_store, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()

    assert diff_comments.pending_by_root({str(wt.resolve())}) == {}


def test_pending_by_root_skips_a_file_whose_root_was_not_asked_for(_store, tmp_path):
    wt, other = tmp_path / "wt", tmp_path / "other"
    wt.mkdir()
    other.mkdir()
    _write(_store, "a", other, [_comment()])

    assert diff_comments.pending_by_root({str(wt.resolve())}) == {}


def test_pending_delegates_to_pending_by_root_with_the_same_semantics(_store, tmp_path):
    """`pending` is now a thin wrapper — pin that the merge across candidate
    roots and the delivered-ledger filtering both still apply through it."""
    wt, repo = tmp_path / "wt", tmp_path / "repo"
    wt.mkdir()
    repo.mkdir()
    _write(_store, "a", wt, [_comment(cid="c1")])
    _write(_store, "b", repo, [_comment(cid="c2", line=20)])
    diff_comments.mark_delivered(["c1"])

    assert [c.id for c in diff_comments.pending([wt, repo])] == ["c2"]


def test_a_failed_ledger_write_keeps_earlier_ids(monkeypatch):
    # A torn ledger reads as "nothing delivered", so `a` would re-send old notes.
    diff_comments.DELIVERED.write_text(json.dumps(["old"]))

    def boom(*_a):
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", boom)
    diff_comments.mark_delivered(["new"])  # never raises
    assert json.loads(diff_comments.DELIVERED.read_text()) == ["old"]
    assert list(diff_comments.DELIVERED.parent.glob("*.tmp.*")) == []
