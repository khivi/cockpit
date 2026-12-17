import os
import re
import stat
import uuid

from cockpit.lib import cache
from cockpit.lib.cship import invoke_cship
from cockpit.lib.starship import print_context, print_cost, print_rate_limit
from cockpit.starship import main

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
    p = cell("context", sid, "42 200000")
    try:
        assert plain(print_context(sid)) == "🧠 42%/200k"
        p.write_text("5 1000000")
        assert plain(print_context(sid)) == "🧠 5%/1M"
        p.write_text("5 500")
        assert plain(print_context(sid)) == "🧠 5%/500"
        for bad in ("5", "a b", "5 0", "1 2 3", ""):
            p.write_text(bad)
            assert print_context(sid) == ""
    finally:
        p.unlink()
    assert print_context(sid) == ""


def test_rate_limit_windows():
    sid = "t" + uuid.uuid4().hex
    p = cell("rate-limit-5h", sid, "30 x 60")
    try:
        assert plain(print_rate_limit(sid)) == "⌛ 30%/5h 60%/7d"
        p.write_text("12")
        assert plain(print_rate_limit(sid)) == "⌛ 12%/5h"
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


def test_main_emits_field_and_swallows(capsys):
    sid = "t" + uuid.uuid4().hex
    p = cell("cost", sid, "3")
    os.environ["CSHIP_SESSION_ID"] = sid
    try:
        rc = main(["starship", "cost"])
        out = capsys.readouterr().out
        assert rc == 0
        assert plain(out) in ("💰 $3.00", "")  # empty if user hid the field
        assert main(["starship"]) == 0
    finally:
        del os.environ["CSHIP_SESSION_ID"]
        p.unlink()
    assert main(["starship", "cost"]) == 0
    assert capsys.readouterr().out == ""


def test_invoke_cship_missing_binary(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert invoke_cship(b"{}", "s1") == 127
    err = capsys.readouterr().err
    assert "cship" in err


def test_invoke_cship_forwards(tmp_path, monkeypatch, capfd):
    for name, body in (
        (
            "cship",
            '#!/bin/sh\ncat\necho "sid=$CSHIP_SESSION_ID"\necho oops >&2\nexit 3\n',
        ),
        ("starship", "#!/bin/sh\nexit 0\n"),
    ):
        f = tmp_path / name
        f.write_text(body)
        f.chmod(f.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin")
    rc = invoke_cship(b"hello\n", "abc")
    cap = capfd.readouterr()
    assert rc == 3
    assert cap.out == "hello\nsid=abc\n"
    assert "oops" in cap.err
