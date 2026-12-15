import uuid

from cockpit.lib import cache
from cockpit.lib.cship import invoke_cship
from cockpit.lib.starship import print_cost, print_model, print_permission_mode
from cockpit.starship import main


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
        assert print_permission_mode(sid).endswith(" accept-edits")
        p.write_text("plan")
        assert print_permission_mode(sid).endswith(" plan")
        p.write_text("bypassPermissions")
        assert print_permission_mode(sid).endswith(" bypass")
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


def test_main_dispatch(capsys):
    assert main(["starship"]) == 0
    assert main(["starship", "bogus-field"]) == 0
    assert capsys.readouterr().out == ""


def test_invoke_cship_missing_binary(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert invoke_cship(b"{}", "s1") == 127
    err = capsys.readouterr().err
    assert "cship" in err and "not on PATH" in err
