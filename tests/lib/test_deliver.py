"""Tests for cockpit/lib/deliver.py and the cmux send path that queues into it."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from cockpit.lib import deliver
from cockpit.lib.cmux import nudge_if_idle, queue_delivery

UUID = "6F1C-UUID"
REF = "workspace:7"


def _cmux(calls: list[tuple] | None = None, *, status: str = "idle=idle\n"):
    def fake(*args, **_kwargs):
        if calls is not None:
            calls.append(args)
        if args[:2] == ("rpc", "workspace.list"):
            return json.dumps({"workspaces": [{"ref": REF, "id": UUID}]})
        if args[0] == "list-status":
            return status
        return ""

    return fake


def _on_cmux(stub):
    return (
        patch("cockpit.lib.cmux.cmux", side_effect=stub),
        patch("cockpit.lib.tool.resolve_tool", return_value="cmux"),
        patch("cockpit.lib.tool.is_cmux", return_value=True),
    )


def _entries() -> list[dict]:
    return [json.loads(p.read_text()) for p in deliver.entries(UUID)]


@pytest.mark.covers("deliver.enqueue~2")
def test_enqueue_writes_one_entry_under_the_uuid_with_wait_idle():
    a = deliver.enqueue(UUID, "fix CI\nplease", tag="t", ttl=60, now=1000.0)
    b = deliver.enqueue(UUID, "review", tag="t", ttl=60, now=1000.0, wait_idle=True)
    assert a is not None and b is not None
    assert a.parent == deliver.STATE_DIR / UUID
    assert a.name.endswith(f"-{os.getpid()}.json")
    assert [e["wait_idle"] for e in _entries()] == [False, True]
    assert _entries()[0] == {
        "v": 1,
        "wait_idle": False,
        "text": "fix CI\nplease",
        "tag": "t",
        "expires_at": 1060.0,
    }
    assert not list((deliver.STATE_DIR / UUID).glob("*.tmp.*"))


@pytest.mark.covers("deliver.enqueue~2")
@pytest.mark.parametrize(
    "bad", ["", "../escape", ".hidden", "a/../b", "a/b/c", "a//b", "a/", "/a", "a/.b"]
)
def test_enqueue_refuses_a_uuid_that_could_name_another_dir(bad):
    assert deliver.enqueue(bad, "x", tag="t", ttl=60) is None
    assert not deliver.STATE_DIR.exists() or len(deliver.all_entries()) == 0


@pytest.mark.covers("deliver.enqueue~2")
def test_an_unknown_ref_queues_nothing():
    stub = _cmux()
    a, b, c = _on_cmux(stub)
    with a, b, c:
        assert queue_delivery("workspace:99", "hi", tag="t", ttl=60) is False
    assert len(deliver.all_entries()) == 0


@pytest.mark.covers("deliver.enqueue~2")
def test_a_dry_nudge_writes_nothing():
    a, b, c = _on_cmux(_cmux())
    with a, b, c:
        assert nudge_if_idle(REF, "hi", tag="t", dry=True) is False
    assert _entries() == []


@pytest.mark.covers("send.one-line~2")
def test_a_nudge_on_cmux_queues_the_text_whole_and_types_nothing():
    calls: list[tuple] = []
    a, b, c = _on_cmux(_cmux(calls))
    with a, b, c:
        assert nudge_if_idle(REF, "line one\nline two", tag="t") is True
    assert [e["text"] for e in _entries()] == ["line one\nline two"]
    assert not [x for x in calls if x[0] in ("send", "send-key")]


@pytest.mark.covers("deliver.pending-gate~2")
def test_nudge_refuses_while_the_ref_holds_an_entry():
    skips: dict[str, str] = {}
    a, b, c = _on_cmux(_cmux())
    with a, b, c:
        assert nudge_if_idle(REF, "first", tag="t") is True
        assert nudge_if_idle(REF, "second", tag="t", skips=skips) is False
    assert skips == {REF: "delivery pending"}
    assert [e["text"] for e in _entries()] == ["first"]


def _state(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


@pytest.mark.covers("deliver.confirm~2")
def test_on_delivered_runs_once_the_mod_settles_the_entry_done():
    ran: list[str] = []
    a, b, c = _on_cmux(_cmux())
    with (
        a,
        b,
        c,
        patch("cockpit.lib.nudges.should_nudge", return_value=True),
        patch("cockpit.lib.nudges.record_nudge", side_effect=ran.append),
    ):
        assert nudge_if_idle(
            REF, "hi", tag="t", pref_key="o_r__1", on_delivered=lambda: ran.append("cb")
        )
        assert deliver.confirm() == 0
        assert ran == []
        for path in deliver.entries(UUID):
            path.rename(_state(path, ".done"))
        assert deliver.confirm() == 1
        assert deliver.confirm() == 0
        assert not list((deliver.STATE_DIR / UUID).iterdir())
    assert ran == ["o_r__1", "cb"]


@pytest.mark.covers("deliver.confirm~2")
def test_an_expired_entry_the_daemon_prunes_runs_nothing():
    ran: list[str] = []
    path = deliver.enqueue(
        UUID, "hi", tag="t", ttl=10, now=1000.0, on_delivered=lambda: ran.append("x")
    )
    assert path is not None
    assert deliver.prune_expired(now=1005.0) == []
    assert deliver.prune_expired(now=1011.0) == [path]
    assert not path.exists()
    assert deliver.confirm() == 0
    assert ran == []


@pytest.mark.covers("deliver.ttl~1")
def test_nudges_get_the_short_ttl_and_seeds_the_long_one():
    assert (deliver.NUDGE_TTL, deliver.ASK_TTL) == (120, 600)
    a, b, c = _on_cmux(_cmux())
    with a, b, c, patch("cockpit.lib.deliver.time.time", return_value=5000.0):
        nudge_if_idle(REF, "pr nudge", tag="t")
        assert _entries()[0]["expires_at"] == 5120.0
        for path in deliver.entries(UUID):
            path.unlink()
        from cockpit.lib.cmux import deliver_followup

        deliver_followup(REF, "seed body")
    assert _entries()[0]["expires_at"] == 5600.0


def test_count_and_list_read_every_workspace(tmp_path: Path):
    deliver.enqueue("A", "x", tag="t", ttl=60)
    deliver.enqueue("B", "y", tag="u", ttl=60)
    assert len(deliver.all_entries()) == 2
    assert sorted(e["tag"] for _, e in deliver.all_entries()) == ["t", "u"]


def test_prune_deletes_unreadable_entries_and_listing_skips_them(tmp_path: Path):
    good = deliver.enqueue(UUID, "ok", tag="t", ttl=60, now=1000.0)
    assert good is not None
    root = deliver.STATE_DIR / UUID
    bad_json = root / "1-1.json"
    bad_json.write_text("{not json")
    not_dict = root / "2-2.json"
    not_dict.write_text("[1, 2]")
    assert deliver.all_entries() == [(good, json.loads(good.read_text()))]
    assert deliver.prune_expired(now=1005.0) == [bad_json, not_dict]
    assert good.exists()


def test_a_non_utf8_entry_is_pruned_not_raised_on_the_fast_tick():
    good = deliver.enqueue(UUID, "ok", tag="t", ttl=60, now=1000.0)
    assert good is not None
    bad = deliver.STATE_DIR / UUID / "1-1.json"
    bad.write_bytes(b"\xff\xfe{")
    assert deliver.all_entries() == [(good, json.loads(good.read_text()))]
    assert deliver.prune_expired(now=1005.0) == [bad]
    assert good.exists()


@pytest.mark.covers("deliver.confirm~2")
def test_confirm_survives_an_enqueue_landing_mid_scan():
    ran: list[str] = []
    first = deliver.enqueue(
        UUID, "a", tag="t", ttl=10, on_delivered=lambda: ran.append("a")
    )
    assert first is not None
    real_exists = Path.exists
    inserted: list[Path | None] = []

    def exists_then_enqueue(self: Path) -> bool:
        if not inserted:
            inserted.append(
                deliver.enqueue(
                    UUID, "b", tag="t", ttl=10, on_delivered=lambda: ran.append("b")
                )
            )
        return real_exists(self)

    with patch.object(Path, "exists", exists_then_enqueue):
        assert deliver.confirm() == 0
    first.rename(_state(first, ".done"))
    assert deliver.confirm() == 1
    assert ran == ["a"]


@pytest.mark.covers("deliver.confirm-failed~1")
def test_confirm_skips_on_delivered_when_the_send_failed():
    ran: list[str] = []
    path = deliver.enqueue(
        UUID, "a", tag="t", ttl=10, on_delivered=lambda: ran.append("a")
    )
    assert path is not None
    failed = _state(path, ".failed")
    path.rename(failed)
    assert deliver.confirm() == 0
    assert ran == []
    assert not failed.exists()
    assert deliver.confirm() == 0


@pytest.mark.parametrize("suffix", [".done", ".failed", ".sending"])
@pytest.mark.covers("deliver.confirm-stale-sending~2")
def test_prune_expired_drops_a_stale_state_file(suffix):
    root = deliver.STATE_DIR / UUID
    root.mkdir(parents=True)
    marker = root / f"1-1.json{suffix}"
    marker.write_text("")
    fresh = root / f"2-2.json{suffix}"
    fresh.write_text("")
    old = time.time() - deliver.FAILED_MARKER_TTL - 5
    os.utime(marker, (old, old))
    deliver.prune_expired()
    assert not marker.exists()
    assert fresh.exists()


@pytest.mark.covers("deliver.confirm-inflight~2")
def test_confirm_waits_while_the_mod_is_still_sending():
    ran: list[str] = []
    path = deliver.enqueue(
        UUID, "a", tag="t", ttl=10, on_delivered=lambda: ran.append("a")
    )
    assert path is not None
    sending = _state(path, ".sending")
    path.rename(sending)
    assert deliver.confirm() == 0
    assert ran == []
    sending.rename(_state(path, ".done"))
    assert deliver.confirm() == 1
    assert ran == ["a"]


@pytest.mark.covers("deliver.confirm-inflight~2")
def test_nudge_refuses_while_an_entry_is_still_sending():
    skips: dict[str, str] = {}
    a, b, c = _on_cmux(_cmux())
    with a, b, c:
        assert nudge_if_idle(REF, "first", tag="t") is True
        (path,) = deliver.entries(UUID)
        path.rename(_state(path, ".sending"))
        assert nudge_if_idle(REF, "second", tag="t", skips=skips) is False
    assert skips == {REF: "delivery pending"}
    assert _entries() == []


@pytest.mark.covers("deliver.confirm-inflight~2")
def test_prune_expired_leaves_a_fresh_claim_that_holds_an_expired_entry():
    path = deliver.enqueue(UUID, "a", tag="t", ttl=10)
    assert path is not None
    claim = _state(path, ".sending")
    path.rename(claim)
    assert deliver.prune_expired(now=time.time() + 60) == []
    assert claim.exists()
    assert deliver.pending(UUID)


@pytest.mark.covers("deliver.confirm-stale-sending~2")
def test_confirm_skips_the_callback_of_a_send_whose_stale_marker_was_pruned():
    ran: list[str] = []
    path = deliver.enqueue(
        UUID, "a", tag="t", ttl=10, on_delivered=lambda: ran.append("a")
    )
    assert path is not None
    marker = _state(path, ".sending")
    path.rename(marker)
    old = time.time() - deliver.FAILED_MARKER_TTL - 5
    os.utime(marker, (old, old))
    deliver.prune_expired()
    assert not marker.exists()
    assert deliver.confirm() == 0
    assert ran == []


@pytest.mark.covers("deliver.no-mod~2")
def test_a_nudge_without_the_mod_is_typed_and_queues_nothing(monkeypatch):
    import cockpit.lib.cmux as cmux_mod

    monkeypatch.setattr(cmux_mod, "_mod_queue", lambda: False)
    calls: list[tuple] = []
    a, b, c = _on_cmux(_cmux(calls))
    with a, b, c:
        assert nudge_if_idle(REF, "hi\nthere", tag="t") is True
    assert ("send", "--workspace", REF, "hi there") in calls
    assert _entries() == []


@pytest.mark.covers("deliver.surface-queue~1")
def test_a_surface_queue_is_isolated_but_seen_by_pending_confirm_and_prune():
    mine = f"{UUID}/SURF-A"
    other = f"{UUID}/SURF-B"
    fired: list[str] = []
    path = deliver.enqueue(
        mine,
        "seed",
        tag="seed",
        ttl=60,
        now=1000.0,
        on_delivered=lambda: fired.append("x"),
    )
    assert path is not None
    assert path == deliver.STATE_DIR / UUID / "SURF-A" / path.name
    assert deliver.entries(mine) == [path]
    assert deliver.entries(other) == []
    assert deliver.entries(UUID) == []  # the bare workspace queue does not see it
    assert deliver.pending(mine) and not deliver.pending(other)
    assert [p for p, _ in deliver.all_entries()] == [path]

    path.rename(path.with_name(path.name + ".sending"))
    assert deliver.pending(mine)
    path.with_name(path.name + ".sending").rename(path.with_name(path.name + ".done"))
    assert deliver.confirm() == 1 and fired == ["x"]

    stale = deliver.enqueue(mine, "late", tag="t", ttl=1, now=1000.0)
    assert deliver.prune_expired(now=2000.0) == [stale]


@pytest.mark.covers("deliver.pending-gate~2")
def test_workspace_pending_sees_an_unsent_surface_seed():
    # nudge_if_idle gates on the workspace key; a spawn seed queues one level down.
    seed = deliver.enqueue(f"{UUID}/SURF-A", "seed", tag="seed", ttl=60)
    assert seed is not None
    assert deliver.pending(UUID)
    seed.rename(seed.with_name(seed.name + ".sending"))
    assert deliver.pending(UUID)
    seed.with_name(seed.name + ".sending").unlink()
    assert not deliver.pending(UUID)
