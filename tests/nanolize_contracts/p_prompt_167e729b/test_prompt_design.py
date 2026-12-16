from __future__ import annotations

import os
import uuid

import pytest

import cockpit.lib.cache as cache
from cockpit.lib import starship as st
from cockpit.lib.cship import invoke_cship
from cockpit.starship import main


@pytest.fixture
def sid():
    s = "d" + uuid.uuid4().hex[:12]
    cache.FLAT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    made = []

    def put(stem, text):
        p = cache.FLAT_CACHE_DIR / f"{stem}-{s}"
        p.write_text(text)
        made.append(p)

    yield s, put
    for p in made:
        p.unlink(missing_ok=True)


def test_main_without_command_prints_nothing(capsys):
    assert main(["starship"]) == 0
    assert capsys.readouterr().out == ""


def test_main_unknown_command_prints_nothing(capsys):
    assert main(["starship", "bogus-field"]) == 0
    assert capsys.readouterr().out == ""


def test_print_cost_edges(sid):
    s, put = sid
    assert st.print_cost(s) == ""
    put("cost", "0")
    assert st.print_cost(s) == ""
    put("cost", "abc")
    assert st.print_cost(s) == ""
    put("cost", "-1.5")
    assert st.print_cost(s) == ""
    put("cost", "1.234")
    out = st.print_cost(s)
    assert "$1.23" in out
    put("cost", "12")
    assert "$12.00" in st.print_cost(s)


def test_main_cost_uses_env_session(sid, capsys, monkeypatch):
    s, put = sid
    put("cost", "2.5")
    monkeypatch.setenv("CSHIP_SESSION_ID", s)
    expected = st.print_cost(s)
    assert "$2.50" in expected
    assert main(["starship", "cost"]) == 0
    assert capsys.readouterr().out == expected


def test_print_model_reads_session_cache(sid):
    s, put = sid
    put("model", "Opus-Test-Model")
    assert "Opus-Test-Model" in st.print_model(s)


def test_invoke_cship_missing_binary(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert invoke_cship(b"{}", None) == 127
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "cship" in cap.err
    # repeated call gives same result
    assert invoke_cship(b"{}", "x") == 127
