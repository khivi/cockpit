"""Keep contract tests off the live per-user flat cell cache."""

from __future__ import annotations

import pytest

import cockpit.lib.cache as cache_mod


@pytest.fixture(autouse=True)
def _isolated_flat_cache(tmp_path, monkeypatch) -> None:
    cdir = tmp_path / "cockpit-cache"
    cdir.mkdir()
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", cdir)
