"""Tests written from the behaviour spec alone."""

import json

import pytest

import cockpit.lib.cache as cache_mod


@pytest.mark.covers("cache.atomic-write~1")
def test_atomic_write_failure_keeps_old_cell_and_leaves_no_tmp(tmp_path):
    cell = tmp_path / "cell"
    cell.write_text("old")

    class Boom:
        def __str__(self):
            raise RuntimeError("boom")

    # a non-str payload makes the write fail before the rename
    with pytest.raises(TypeError):
        cache_mod.atomic_write(cell, Boom())  # type: ignore[arg-type]
    assert cell.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["cell"]


def _snap(d, name, **kw):
    base = {
        "number": 1,
        "branch": "b",
        "state": "OPEN",
        "updatedAt": "2024-01-01T00:00:00Z",
        "cwd": "",
        "title": "t",
        "review": "",
        "ci": "",
        "isDraft": False,
        "muted": False,
        "snoozed": False,
        "reusedBranch": False,
    }
    base.update(kw)
    (d / name).write_text(json.dumps(base))


def _lookups(json_cache, wt):
    return [
        cache_mod.find_pr_payload("b", "cockpit"),
        cache_mod.find_pr_payload_for_cwd(wt, "b"),
        cache_mod.load_pr_payloads_by_branch("cockpit").get("b"),
    ]


@pytest.mark.covers("cache.snapshot-rank~1")
@pytest.mark.parametrize("other", ["MERGED", "CLOSED"])
def test_open_beats_closed_even_when_older_and_lower_number(
    json_cache, tmp_path, other
):
    wt = str(tmp_path / "wt")
    # OPEN loses on updatedAt and number
    _snap(
        json_cache,
        "cockpit__pr-3.json",
        number=3,
        state="OPEN",
        updatedAt="2023-01-01T00:00:00Z",
        cwd=wt,
    )
    _snap(
        json_cache,
        "cockpit__pr-9.json",
        number=9,
        state=other,
        updatedAt="2025-01-01T00:00:00Z",
        cwd=wt,
    )
    for got in _lookups(json_cache, wt):
        assert got["number"] == 3


@pytest.mark.covers("cache.snapshot-rank~1")
def test_tie_goes_to_newer_updated_at(json_cache, tmp_path):
    wt = str(tmp_path / "wt")
    _snap(
        json_cache,
        "cockpit__pr-9.json",
        number=9,
        state="MERGED",
        updatedAt="2023-01-01T00:00:00Z",
        cwd=wt,
    )
    _snap(
        json_cache,
        "cockpit__pr-2.json",
        number=2,
        state="MERGED",
        updatedAt="2025-01-01T00:00:00Z",
        cwd=wt,
    )
    for got in _lookups(json_cache, wt):
        assert got["number"] == 2


@pytest.mark.covers("cache.snapshot-rank~1")
def test_equal_state_and_time_higher_number_wins(json_cache, tmp_path):
    wt = str(tmp_path / "wt")
    for n in (4, 11, 7):
        _snap(json_cache, f"cockpit__pr-{n}.json", number=n, state="OPEN", cwd=wt)
    for got in _lookups(json_cache, wt):
        assert got["number"] == 11


@pytest.mark.covers("cache.snapshot-rank~1")
def test_junk_number_ranks_as_zero(json_cache, tmp_path):
    wt = str(tmp_path / "wt")
    _snap(json_cache, "cockpit__pr-1.json", number=1, cwd=wt)
    _snap(json_cache, "cockpit__pr-2.json", number="junk", cwd=wt)
    for got in _lookups(json_cache, wt):
        assert got["number"] == 1


@pytest.mark.covers("cache.snapshot-rank~1")
def test_republish_serves_open_over_merged(json_cache, cache_dir, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _snap(
        json_cache,
        "cockpit__pr-3.json",
        number=3,
        state="OPEN",
        updatedAt="2023-01-01T00:00:00Z",
        cwd=str(wt),
    )
    _snap(
        json_cache,
        "cockpit__pr-9.json",
        number=9,
        state="MERGED",
        updatedAt="2025-01-01T00:00:00Z",
        cwd=str(wt),
    )
    cache_mod.republish_pr_caches_from_disk({str(wt): "b"})
    assert cache_mod.read_text(cache_mod.cwd_cache("pr-num", wt)) == "3"


@pytest.mark.covers("cache.strip-control~2")
def test_read_text_strips_whitespace_before_control_replacement(cache_dir):
    p = cache_dir / "c"
    p.write_bytes(b"\t\n hello \x07 world \n\t")
    out = cache_mod.read_text(p)
    assert out.startswith("hello")
    assert out.endswith("world")
    assert "\ufffd" in out  # the interior BEL is replaced
    assert out.count("\ufffd") == 1


@pytest.mark.covers("cache.strip-control~2")
def test_trailing_newline_never_becomes_replacement_char(cache_dir):
    p = cache_dir / "c"
    p.write_text("abc\n")
    assert cache_mod.read_text(p) == "abc"


@pytest.mark.covers("cache.strip-control~2")
def test_invalid_utf8_yields_replacement_per_bad_byte_and_never_raises(cache_dir):
    p = cache_dir / "c"
    p.write_bytes(b"a\xff\xfeb\n")
    out = cache_mod.read_text(p)
    assert out == "a\ufffd\ufffdb"


@pytest.mark.covers("cache.flat-dir-private~2")
def test_flat_dir_owned_by_another_user_is_refused(tmp_path, monkeypatch):
    d = tmp_path / "flat"
    d.mkdir()
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", d)
    monkeypatch.setattr(cache_mod.os, "getuid", lambda: d.stat().st_uid + 1)
    with pytest.raises(PermissionError):
        cache_mod._ensure_flat_cache_dir()
