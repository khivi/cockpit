import re
import uuid

from cockpit.lib import cache
from cockpit.lib.footer import print_cost, print_model, print_permission_mode


def plain(s):
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


def write_cell(stem, sid, text):
    cache.FLAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = cache.FLAT_CACHE_DIR / f"{stem}-{sid}"
    p.write_text(text)
    return p


def test_cost_formats_and_hides():
    sid = "t" + uuid.uuid4().hex
    p = write_cell("cost", sid, "1.5\n")
    try:
        assert "$1.50" in print_cost(sid)
        p.write_text("0")
        assert print_cost(sid) == ""
        p.write_text("abc")
        assert print_cost(sid) == ""
        p.write_text("-2")
        assert print_cost(sid) == ""
    finally:
        p.unlink()
    assert print_cost(sid) == ""


def test_permission_mode_labels():
    sid = "t" + uuid.uuid4().hex
    p = write_cell("permission-mode", sid, "acceptEdits")
    try:
        assert plain(print_permission_mode(sid)).endswith(" accept-edits")
        p.write_text("plan")
        assert plain(print_permission_mode(sid)).endswith(" plan")
        p.write_text("bypassPermissions")
        assert plain(print_permission_mode(sid)).endswith(" bypass")
        p.write_text("default")
        assert print_permission_mode(sid) == ""
    finally:
        p.unlink()


def test_model_reads_sessionwrite_cell():
    sid = "t" + uuid.uuid4().hex
    p = write_cell("model", sid, "Opus 9\n")
    try:
        assert "Opus 9" in print_model(sid)
    finally:
        p.unlink()
