import re
import uuid

from cockpit.lib import cache
from cockpit.lib.footer import print_context, print_cost, print_rate_limit

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def plain(s):
    return ANSI.sub("", s)


def cell(stem, sid, text):
    cache.FLAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = cache.FLAT_CACHE_DIR / f"{stem}-{sid}"
    p.write_text(text)
    return p


def test_context_formats():
    sid = "t" + uuid.uuid4().hex
    p = cell("context", sid, "82 200000")
    try:
        assert plain(print_context(sid)) == "🧠 82%/200k"
        p.write_text("75 1000000")
        assert plain(print_context(sid)) == "🧠 75%/1M"
        p.write_text("75 500")
        assert plain(print_context(sid)) == "🧠 75%/500"
        for bad in ("5", "a b", "5 0", "1 2 3", ""):
            p.write_text(bad)
            assert print_context(sid) == ""
    finally:
        p.unlink()
    assert print_context(sid) == ""


def test_rate_limit_windows():
    sid = "t" + uuid.uuid4().hex
    p = cell("rate-limit-5h", sid, "80 x 90")
    try:
        assert plain(print_rate_limit(sid)) == "⌛ 80%/5h 90%/7d"
        p.write_text("72")
        assert plain(print_rate_limit(sid)) == "⌛ 72%/5h"
        p.write_text("zz")
        assert print_rate_limit(sid) == ""
    finally:
        p.unlink()


def test_cost_rounding():
    sid = "t" + uuid.uuid4().hex
    p = cell("cost", sid, "12.345")
    try:
        assert plain(print_cost(sid)) == "💰 $12.35"
        p.write_text("0.5")
        assert plain(print_cost(sid)) == "💰 $0.50"
    finally:
        p.unlink()
