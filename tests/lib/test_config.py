"""Static guards on the bundled defaults under cockpit/defaults/ + a
plug-and-play roundtrip that drives the real `cockpit setup` install
helpers against a tmp $XDG_CONFIG_HOME.

These configs ship with the plugin and only get copied to
`~/.config/{cship,starship}.toml` when the user runs `cockpit setup`.
A regression here silently breaks every install on the next plugin
update — long after the test would have flagged it if we had one.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

import cockpit.lib.config as config_mod

DEFAULTS = Path(__file__).resolve().parent.parent.parent / "cockpit" / "defaults"


def _strip_comments(toml_body: str) -> str:
    """Strip `#`-comments so static asserts only see real TOML directives."""
    return "\n".join(line.split("#", 1)[0] for line in toml_body.splitlines())


def test_cship_toml_does_not_duplicate_cwd():
    """`$cship.workspace.current_dir` prints the absolute cwd, duplicating
    Claude Code's own header. Keep it out of the bundled config."""
    body = _strip_comments((DEFAULTS / "cship.toml").read_text())
    assert "current_dir" not in body, (
        "cship.toml reintroduced `$cship.workspace.current_dir` — "
        "Claude Code's header already shows the cwd and cship "
        "renders the unabbreviated absolute path on top of it."
    )


def test_cship_toml_uses_lines_wrapper_schema():
    """cship 1.7.x silently falls back to a no-op renderer if the config
    uses the legacy `format = "..."` top-level layout. The `[cship]/lines`
    wrapper is mandatory for `$starship_prompt` to expand."""
    body = (DEFAULTS / "cship.toml").read_text()
    assert "[cship]" in body
    assert "lines = " in body
    assert "$starship_prompt" in body


def test_statusline_fields_match_toml_modules():
    """Every `STATUSLINE_FIELDS` entry (the hide/validate whitelist) maps to a
    shipped `[custom.*]` module and vice-versa. A new pill added to starship.toml
    without a matching field can't be hidden or validated — this catches the drift.
    """
    import re

    body = (DEFAULTS / "starship.toml").read_text()
    # toml module names use `_`; field names use `-`, and `ratelimit` → `rate-limit`.
    modules = {
        m.replace("_", "-").replace("ratelimit", "rate-limit")
        for m in re.findall(r"\[custom\.([a-z_]+)\]", body)
    }
    assert modules == set(config_mod.STATUSLINE_FIELDS)


def test_starship_toml_declares_expected_pills():
    """All bundled pill modules must stay declared — silent drops of a
    `[custom.*]` section is how Bug B-class regressions sneak in."""
    body = (DEFAULTS / "starship.toml").read_text()
    for name in (
        "[custom.context]",
        "[custom.session_time]",
        "[custom.bg_tasks]",
        "[custom.ratelimit]",
        "[custom.model]",
        "[custom.permission_mode]",
        "[custom.branch_identity]",
        "[custom.worktree_status]",
        "[custom.ticket]",
        "[custom.pr_state]",
        "[custom.pr_num]",
        "[custom.pr_comments]",
        "[custom.pr_checks]",
        "[custom.pr_title]",
    ):
        assert name in body, f"starship.toml missing {name}"
    assert "[custom.commit_age]" not in body, "commit_age block must be removed"
    assert body.index("[custom.model]") < body.index(
        "[custom.context]"
    ), "[custom.model] must come before [custom.context] in starship.toml"
    model_block_start = body.index("[custom.model]")
    next_block = body.index("\n[custom.", model_block_start + 1)
    assert (
        "🤖" in body[model_block_start:next_block]
    ), "[custom.model].format must include the 🤖 icon"
    ticket_block_start = body.index("[custom.ticket]")
    ticket_next = body.index("\n[custom.", ticket_block_start + 1)
    assert (
        "◫" in body[ticket_block_start:ticket_next]
    ), "[custom.ticket].format must include the ◫ icon"


def test_starship_toml_drops_time_pill():
    """The wall-clock pill was removed in favor of more useful session
    state. Guard against accidental reintroduction."""
    body = _strip_comments((DEFAULTS / "starship.toml").read_text())
    assert "${time}" not in body, "${time} pill reintroduced"
    assert "[time]" not in body, "[time] section reintroduced"


def test_starship_toml_pr_identity_on_line_two():
    """PR/ticket identity (ticket + pr_state + pr_num + pr_checks +
    pr_title) lives on line two of the format string so the metric
    strip stays uniform across sessions."""
    body = _strip_comments((DEFAULTS / "starship.toml").read_text())
    fmt_start = body.index('format = """')
    fmt_end = body.index('"""', fmt_start + 12)
    fmt = body[fmt_start:fmt_end]
    lines = [ln for ln in fmt.replace("\\\n", "").split("\n") if "${custom" in ln]
    assert len(lines) >= 2, f"format should have at least 2 lines, got {lines!r}"
    line_two = lines[1]
    for token in (
        "${custom.ticket}",
        "${custom.pr_state}",
        "${custom.pr_num}",
        "${custom.pr_comments}",
        "${custom.pr_checks}",
        "${custom.pr_title}",
    ):
        assert token in line_two, f"line 2 missing {token}: {line_two!r}"


def test_starship_toml_raises_command_timeout_above_starship_default():
    """Every `[custom.*]` module spawns a fresh Python interpreter, and the
    format lists seventeen of them. starship's own 500ms default is not enough
    headroom under concurrency: a module that overruns is dropped SILENTLY
    (starship exits 0 and renders that pill empty), so the footer degrades to
    missing pills with no error. Measured: 1-7 of every 12 concurrent renders
    lost a pill at 500ms, 0 of 36 at 1000ms+. Dropping this line back to the
    default re-introduces that, and re-flakes tests/e2e/test_cship_starship.py,
    which copies this file verbatim."""
    body = _strip_comments((DEFAULTS / "starship.toml").read_text())
    match = re.search(r"^command_timeout\s*=\s*(\d+)", body, re.MULTILINE)
    assert match, "starship.toml must set command_timeout (starship defaults to 500ms)"
    assert (
        int(match.group(1)) >= 1000
    ), f"command_timeout={match.group(1)}ms is too tight; 500ms silently drops pills"


def test_starship_toml_uses_placeholder_for_dispatcher_path():
    """`__COCKPIT_STARSHIP__` gets substituted at install time by
    `install_starship_default_config()`. If a hardcoded absolute path
    creeps in, the install on someone else's machine breaks silently."""
    body = (DEFAULTS / "starship.toml").read_text()
    assert "__COCKPIT_STARSHIP__" in body
    assert "/Users/" not in body, "starship.toml has a hardcoded macOS home path"
    assert "/home/" not in body, "starship.toml has a hardcoded linux home path"


def test_starship_toml_declares_theme_palettes():
    """The themed neutral-grey styles must reference the `palette` roles, and
    both palettes must define every role used. A bare `fg:243` creeping back in
    silently un-themes that pill; a missing palette entry makes starship drop
    the style entirely."""
    body = (DEFAULTS / "starship.toml").read_text()
    assert 'palette = "__COCKPIT_THEME__"' in body
    for pal in ("[palettes.dark]", "[palettes.light]"):
        assert pal in body, f"starship.toml missing {pal}"
        block = body[body.index(pal) :]
        block = block[: block.index("\n[", 1)]
        assert "text_primary" in block, f"{pal} missing text_primary"
        assert "text_muted" in block, f"{pal} missing text_muted"
    # The four themed pills point at palette roles, not hardcoded indices.
    for role in ("fg:text_primary", "fg:text_muted"):
        assert role in body, f"no style references {role}"
    # Saturated styles stay literal — they are legible on both backgrounds.
    assert "bold fg:172" in body, "permission_mode style must stay literal fg:172"
    assert "bold fg:91" in body, "linear style must stay literal fg:91"


def test_footer_install_roundtrip_overwrites_stale_user_config(tmp_path, monkeypatch):
    """Plug-and-play: when the user reinstalls the plugin and runs
    `cockpit setup`, the bundled defaults MUST clobber whatever's
    already at `~/.config/{cship,starship}.toml` — otherwise the user
    is stuck on stale config (e.g. the pre-fix `current_dir` line) and
    the fix doesn't take effect until they hand-edit. This test drives
    the real install helpers against a tmp $XDG_CONFIG_HOME with stale
    files in place and asserts they're overwritten with the new
    bundled content."""
    xdg = tmp_path / "config"
    xdg.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    cockpit_home = tmp_path / "cockpit"
    cockpit_home.mkdir()
    (cockpit_home / "config.json").write_text(json.dumps({"use_cship": True}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("COCKPIT_HOME", str(cockpit_home))

    # Plant a stale cship.toml containing the pre-fix `current_dir` line —
    # this is the exact regression we want to be sure the install flow
    # blows away.
    stale_cship = xdg / "cship.toml"
    stale_cship.write_text(
        '[cship]\nlines = ["$cship.workspace.current_dir$starship_prompt"]\n'
    )
    stale_starship = xdg / "starship.toml"
    stale_starship.write_text("format = 'STALE'\n")

    # Reload the config module so XDG_CONFIG_HOME / COCKPIT_HOME are picked
    # up by module-level path constants captured at import time.
    import importlib

    importlib.reload(config_mod)

    config_mod.install_cship_default_config()
    config_mod.install_starship_default_config()

    new_cship = (xdg / "cship.toml").read_text()
    new_starship = (xdg / "starship.toml").read_text()

    # Stale `current_dir` is gone; new wrapper schema is in place.
    assert "current_dir" not in _strip_comments(new_cship)
    assert 'lines = ["$starship_prompt"]' in new_cship

    # Stale starship.toml is replaced with the bundled defaults, with the
    # `__COCKPIT_STARSHIP__` placeholder substituted to an absolute path.
    assert "STALE" not in new_starship
    assert (
        "__COCKPIT_STARSHIP__" not in new_starship
    ), "placeholder must be substituted at install time"
    assert "[custom.context]" in new_starship


def test_footer_install_is_idempotent_and_announces_state(
    tmp_path, monkeypatch, capsys
):
    """`cockpit setup` must be verbose AND idempotent: a re-run on
    already-installed defaults rewrites nothing but explicitly reports
    each target as `unchanged, default kept at <path>`. Silent no-ops
    are not acceptable — the user needs confirmation the command ran."""
    xdg = tmp_path / "config"
    xdg.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    cockpit_home = tmp_path / "cockpit"
    cockpit_home.mkdir()
    (cockpit_home / "config.json").write_text(json.dumps({"use_cship": True}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("COCKPIT_HOME", str(cockpit_home))

    import importlib

    importlib.reload(config_mod)

    config_mod.install_cship_default_config()
    config_mod.install_starship_default_config()

    cship_path = xdg / "cship.toml"
    starship_path = xdg / "starship.toml"
    cship_mtime = cship_path.stat().st_mtime_ns
    starship_mtime = starship_path.stat().st_mtime_ns
    cship_bytes = cship_path.read_bytes()
    starship_bytes = starship_path.read_bytes()

    capsys.readouterr()  # drain first-install output

    config_mod.install_cship_default_config()
    config_mod.install_starship_default_config()

    out = capsys.readouterr().out
    assert f"cship config unchanged, default kept at {cship_path}" in out
    assert f"starship config unchanged, default kept at {starship_path}" in out
    assert (
        "installed default" not in out
    ), "no-op re-run must not claim it installed anything"

    assert cship_path.stat().st_mtime_ns == cship_mtime
    assert starship_path.stat().st_mtime_ns == starship_mtime
    assert cship_path.read_bytes() == cship_bytes
    assert starship_path.read_bytes() == starship_bytes


def test_theme_substituted_at_install(tmp_path, monkeypatch):
    """`theme: light` in config seeds `palette = "light"` into the installed
    starship.toml; the default config seeds `palette = "dark"`. The placeholder
    must never survive into the installed file."""
    for theme, expected in (("light", "light"), (None, "dark"), ("bogus", "dark")):
        cfg = {"repos": [], "use_cship": True}
        if theme is not None:
            cfg["theme"] = theme
        cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, cfg)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        cockpit_config.install_starship_default_config()
        installed = (tmp_path / "xdg" / "starship.toml").read_text()
        assert f'palette = "{expected}"' in installed, f"theme={theme!r}"
        assert "__COCKPIT_THEME__" not in installed


def test_installed_format_is_exactly_two_lines(tmp_path, monkeypatch):
    """Claude Code renders at most two statusLine lines; a third collapses the
    footer to one (claude-code#35176), taking the PR pills with it. The installed
    format must therefore carry exactly one break, on every platform."""
    import tomllib

    for platform in ("darwin", "linux"):
        cfg = {"repos": [], "use_cship": True}
        (tmp_path / platform).mkdir()
        cockpit_config = _setup_cockpit_config(tmp_path / platform, monkeypatch, cfg)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / platform / "xdg"))
        monkeypatch.setattr(config_mod.sys, "platform", platform)
        cockpit_config.install_starship_default_config()
        installed = (tmp_path / platform / "xdg" / "starship.toml").read_text()
        fmt = tomllib.loads(installed)["format"]
        assert fmt.count("\n") == 1, f"{platform}: fmt={fmt!r}"
        assert "${custom.pr_num}" in fmt.split("\n")[1], platform


def test_resolve_theme_validates():
    """resolve_theme accepts only dark|light, defaulting everything else to
    dark so a typo can never blank out the palette."""
    assert config_mod.resolve_theme({"theme": "dark"}) == "dark"
    assert config_mod.resolve_theme({"theme": "light"}) == "light"
    assert config_mod.resolve_theme({"theme": "neon"}) == "dark"
    assert config_mod.resolve_theme({}) == "dark"


def test_resolve_tui_theme_defaults_and_passthrough():
    """tui_theme passes any non-empty string through (validation against the
    registered Textual themes is the App's job); missing/blank → the default."""
    assert config_mod.resolve_tui_theme({"tui_theme": "nord"}) == "nord"
    assert config_mod.resolve_tui_theme({}) == config_mod.TUI_THEME_DEFAULT
    assert (
        config_mod.resolve_tui_theme({"tui_theme": ""}) == config_mod.TUI_THEME_DEFAULT
    )
    assert (
        config_mod.resolve_tui_theme({"tui_theme": 5}) == config_mod.TUI_THEME_DEFAULT
    )


def test_save_tui_theme_roundtrips_and_preserves_keys(tmp_path, monkeypatch):
    """save_tui_theme writes `tui_theme` atomically, keeps every other key, and
    drops the per-process cache so the next load_config() sees it."""
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "a"}], "theme": "light"}
    )
    cockpit_config.save_tui_theme("gruvbox")
    on_disk = json.loads((tmp_path / "config.json").read_text())
    assert on_disk["tui_theme"] == "gruvbox"
    assert on_disk["theme"] == "light"  # untouched
    assert on_disk["repos"] == [{"name": "a"}]
    # Cache was reset → fresh read reflects the write.
    assert cockpit_config.resolve_tui_theme(cockpit_config.load_config()) == "gruvbox"


def test_save_tui_theme_noop_when_unchanged(tmp_path, monkeypatch):
    """An unchanged value doesn't rewrite the file (no churn on the startup
    apply, which sets the theme to whatever is already saved)."""
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tui_theme": "nord"}
    )
    before = (tmp_path / "config.json").stat().st_mtime_ns
    cockpit_config.save_tui_theme("nord")
    after = (tmp_path / "config.json").stat().st_mtime_ns
    assert before == after


# Imported here rather than at the top - scoped to the statusline-install
# section below, not the rest of the file.
from tests.asserts import expected_starship as _expected_starship  # noqa: E402
from tests.fixtures import (  # noqa: E402
    make_bin_on_path as _make_bin_on_path,
)
from tests.fixtures import (  # noqa: E402
    setup_cockpit_config as _setup_cockpit_config,
)

_STATUSLINE_CMD = "/path/to/footer.py"


# ── ensure_state_dirs first-run seeding ─────────────────────────────────────


def test_ensure_state_dirs_seeds_empty_repos_on_first_run(tmp_path, monkeypatch):
    # First run must NOT copy config.example.json — its placeholder repos
    # (fake /absolute/path/to/... paths) would error on every daemon tick
    # forever, since registry.register_cwd only appends.
    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "cockpit"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    import importlib

    importlib.reload(config_mod)

    config_mod.ensure_state_dirs()

    on_disk = json.loads((tmp_path / "cockpit" / "config.json").read_text())
    assert on_disk == {"repos": []}


def test_ensure_state_dirs_never_overwrites_existing_config(tmp_path, monkeypatch):
    cockpit_home = tmp_path / "cockpit"
    cockpit_home.mkdir()
    (cockpit_home / "config.json").write_text(json.dumps({"repos": [{"name": "a"}]}))
    monkeypatch.setenv("COCKPIT_HOME", str(cockpit_home))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    import importlib

    importlib.reload(config_mod)

    config_mod.ensure_state_dirs()

    on_disk = json.loads((cockpit_home / "config.json").read_text())
    assert on_disk == {"repos": [{"name": "a"}]}


# ── use_cship gating ────────────────────────────────────────────────────────


def test_use_cship_noop_when_flag_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": False}
    )
    _make_bin_on_path(tmp_path, monkeypatch, "cship")
    cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)
    assert not (tmp_path / ".claude" / "settings.json").exists()


def test_use_cship_raises_when_cship_missing(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    import pytest

    with pytest.raises(cockpit_config.CshipNotInstalledError):
        cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)
    assert not (tmp_path / ".claude" / "settings.json").exists()


def test_use_cship_writes_footer_command(tmp_path, monkeypatch):
    import json as _json

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    _make_bin_on_path(tmp_path, monkeypatch, "cship")
    cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)

    settings = _json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert settings["statusLine"] == {"type": "command", "command": _STATUSLINE_CMD}


def test_use_cship_skips_if_already_set(tmp_path, monkeypatch):
    import json as _json

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    _make_bin_on_path(tmp_path, monkeypatch, "cship")

    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(
        _json.dumps({"statusLine": {"type": "command", "command": _STATUSLINE_CMD}})
    )

    cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)

    backups = list(claude_dir.glob("settings.json.bak.*"))
    assert backups == []


def test_use_cship_backs_up_existing_statusline(tmp_path, monkeypatch):
    import json as _json

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    _make_bin_on_path(tmp_path, monkeypatch, "cship")

    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(
        _json.dumps({"statusLine": {"type": "command", "command": "/old/statusline"}})
    )

    cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)

    backups = list(claude_dir.glob("settings.json.bak.*"))
    assert len(backups) == 1
    assert "/old/statusline" in backups[0].read_text()
    new = _json.loads((claude_dir / "settings.json").read_text())
    assert new["statusLine"]["command"] == _STATUSLINE_CMD


# ── default cship.toml seeding ──────────────────────────────────────────────


def test_cship_default_noop_when_flag_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": False}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cockpit_config.install_cship_default_config()
    assert not (tmp_path / "xdg" / "cship.toml").exists()


def test_cship_default_installed_when_missing(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cockpit_config.install_cship_default_config()
    dest = tmp_path / "xdg" / "cship.toml"
    assert dest.exists()
    assert dest.read_text() == cockpit_config.CSHIP_DEFAULT_TOML.read_text()


def test_cship_default_overwrites_existing(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    dest = tmp_path / "xdg" / "cship.toml"
    dest.parent.mkdir(parents=True)
    dest.write_text("# my custom cship config\n[time]\ndisabled = true\n")
    cockpit_config.install_cship_default_config()
    assert dest.read_text() == cockpit_config.CSHIP_DEFAULT_TOML.read_text()


def test_cship_default_missing_package_file_is_soft_fail(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(
        cockpit_config, "CSHIP_DEFAULT_TOML", tmp_path / "does-not-exist.toml"
    )
    cockpit_config.install_cship_default_config()
    assert not (tmp_path / "xdg" / "cship.toml").exists()


def test_cship_default_honors_xdg_config_home(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "elsewhere"))
    cockpit_config.install_cship_default_config()
    assert (tmp_path / "elsewhere" / "cship.toml").exists()
    assert not (tmp_path / ".config" / "cship.toml").exists()


# ── default starship.toml seeding ───────────────────────────────────────────


def test_starship_default_noop_when_flag_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": False}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cockpit_config.install_starship_default_config()
    assert not (tmp_path / "xdg" / "starship.toml").exists()


def test_starship_default_installed_when_missing(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    cockpit_config.install_starship_default_config()
    dest = tmp_path / "xdg" / "starship.toml"
    assert dest.exists()
    assert dest.read_text() == _expected_starship(cockpit_config)


def test_starship_default_overwrites_existing(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    dest = tmp_path / "xdg" / "starship.toml"
    dest.parent.mkdir(parents=True)
    dest.write_text("# my custom starship config\nformat = ''\n")
    cockpit_config.install_starship_default_config()
    assert dest.read_text() == _expected_starship(cockpit_config)


def test_starship_default_missing_package_file_is_soft_fail(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(
        cockpit_config, "STARSHIP_DEFAULT_TOML", tmp_path / "does-not-exist.toml"
    )
    cockpit_config.install_starship_default_config()
    assert not (tmp_path / "xdg" / "starship.toml").exists()


def test_starship_default_renders_custom_modules_via_starship_prompt(
    tmp_path, monkeypatch
):
    """The bundled cship.toml must reference $starship_prompt; otherwise cship's
    line renderer ignores [custom.*] and the chain is dead even with both files
    installed. Pin this so the two configs can't silently drift apart again.
    """
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    cship_default = cockpit_config.CSHIP_DEFAULT_TOML.read_text()
    starship_default = cockpit_config.STARSHIP_DEFAULT_TOML.read_text()
    assert "$starship_prompt" in cship_default
    assert "[custom.ticket]" in starship_default
    assert "[custom.pr_state]" in starship_default
    # The eight custom modules whose chain commit 8ab5889 broke.
    for mod in (
        "custom.context",
        "custom.session_time",
        "custom.ratelimit",
        "custom.ticket",
        "custom.pr_state",
        "custom.pr_num",
        "custom.pr_checks",
        "custom.pr_title",
    ):
        assert f"[{mod}]" in starship_default, f"{mod} missing from starship.toml"
        assert (
            mod not in cship_default
        ), f"{mod} still defined in cship.toml — cship cannot render [custom.*]"


# ── symlink-aware seeding ───────────────────────────────────────────────────


def test_seed_replaces_dangling_symlink_with_real_file(tmp_path, monkeypatch):
    """If ~/.config/starship.toml is a dangling symlink (the exact state the
    deleted dotfiles file left behind), --setup must replace it with a real
    file rather than write through to the missing target.
    """
    import os

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    missing_target = tmp_path / "dotfiles" / "starship.toml"  # never created
    dest = xdg / "starship.toml"
    os.symlink(missing_target, dest)
    assert dest.is_symlink()
    assert not dest.exists()  # dangling

    cockpit_config.install_starship_default_config()

    assert dest.exists()
    assert not dest.is_symlink()
    assert dest.read_text() == _expected_starship(cockpit_config)
    # Target never existed, so nothing to back up.
    assert not missing_target.exists()
    assert not (tmp_path / "dotfiles").exists()


def test_seed_backs_up_live_symlink_target(tmp_path, monkeypatch):
    """If the symlink resolves to a real file, --setup backs that file up
    before unlinking the symlink and writing the bundled default."""
    import os

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    target_dir = tmp_path / "dotfiles"
    target_dir.mkdir()
    target = target_dir / "starship.toml"
    target.write_text("# user's existing dotfiles content\n")
    dest = xdg / "starship.toml"
    os.symlink(target, dest)

    cockpit_config.install_starship_default_config()

    assert dest.exists()
    assert not dest.is_symlink()
    assert dest.read_text() == _expected_starship(cockpit_config)
    # Original target moved aside, not deleted.
    assert not target.exists()
    backups = list(target_dir.glob("starship.toml.bak.*"))
    assert len(backups) == 1
    assert backups[0].read_text() == "# user's existing dotfiles content\n"


def test_seed_replaces_dangling_cship_symlink(tmp_path, monkeypatch):
    """Same symlink-aware behavior for cship.toml — both installers share the
    same _seed_default_toml helper, but pin cship.toml independently."""
    import os

    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    dest = xdg / "cship.toml"
    os.symlink(tmp_path / "nowhere" / "cship.toml", dest)

    cockpit_config.install_cship_default_config()

    assert dest.exists()
    assert not dest.is_symlink()
    assert dest.read_text() == cockpit_config.CSHIP_DEFAULT_TOML.read_text()


# ── tickets reader (replaced the old use_linear bool) ───────────────────────


def test_tickets_defaults_none_when_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.tickets() == "none"


def test_tickets_string_shorthand(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "github"}
    )
    assert cockpit_config.tickets() == "github"


def test_tickets_object_provider(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"provider": "github"}}
    )
    assert cockpit_config.tickets() == "github"


def test_tickets_unrecognized_falls_back_to_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "gitlab"}
    )
    assert cockpit_config.tickets() == "none"


def test_repo_tickets_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": "linear"}
    )
    assert (
        cockpit_config.repo_tickets(repo_entry={"tickets": {"provider": "github"}})
        == "github"
    )


def test_repo_tickets_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"provider": "github"}}
    )
    assert cockpit_config.repo_tickets(repo_entry={}) == "github"


def test_repo_tickets_defaults_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.repo_tickets(repo_entry={}) == "none"


def test_tickets_field_skips_load_config_when_repo_entry_sets_field(
    tmp_path, monkeypatch
):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})

    def boom():
        raise AssertionError(
            "load_config must not run when the repo block sets the field"
        )

    monkeypatch.setattr(cockpit_config, "load_config", boom)
    assert (
        cockpit_config.repo_tickets(repo_entry={"tickets": {"provider": "github"}})
        == "github"
    )


# ── find_repo_by_nwo (owner/name → registered repo, via origin remote) ──────


def _git_repo_with_remote(tmp_path: Path, monkeypatch, url: str) -> Path:
    import subprocess

    from tests.conftest import _GIT_ENV_LEAKS

    # Strip GIT_DIR etc. from the whole test process — under a pre-push hook
    # they point every git call (ours AND find_repo_by_nwo's) at the OUTER
    # cockpit repo, not the tmp_path repo.
    for var in _GIT_ENV_LEAKS:
        monkeypatch.delenv(var, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
    return repo


def test_find_repo_by_nwo_matches_ssh_remote(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "git@github.com:Owner/Repo.git")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("Owner/Repo")
    assert found is not None
    assert found["name"] == "r"


def test_find_repo_by_nwo_matches_https_remote_no_git_suffix(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "https://github.com/owner/repo")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("owner/repo")
    assert found is not None
    assert found["name"] == "r"


def test_find_repo_by_nwo_case_insensitive(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(
        tmp_path, monkeypatch, "https://github.com/Owner/Repo.git"
    )
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("owner/REPO") is not None


def test_find_repo_by_nwo_no_match_returns_none(tmp_path, monkeypatch):
    repo = _git_repo_with_remote(
        tmp_path, monkeypatch, "https://github.com/owner/repo.git"
    )
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("someone/else") is None


def test_find_repo_by_nwo_skips_missing_path(tmp_path, monkeypatch):
    """A configured repo whose path no longer exists on disk is skipped rather
    than raising from the `git config` subprocess call."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [{"name": "r", "path": str(tmp_path / "gone")}]},
    )
    assert cockpit_config.find_repo_by_nwo("owner/repo") is None


@pytest.mark.covers("spawn.ghe-url~1")
@pytest.mark.parametrize(
    "url",
    [
        "git@x.ghe.com:Owner/Repo.git",
        "https://x.ghe.com/Owner/Repo.git",
        "https://x.ghe.com/Owner/Repo/",
    ],
)
def test_find_repo_by_nwo_matches_on_the_stated_host(tmp_path, monkeypatch, url):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, url)
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    found = cockpit_config.find_repo_by_nwo("owner/repo", "x.ghe.com")
    assert found is not None
    assert found["name"] == "r"
    assert cockpit_config.find_repo_by_nwo("owner/repo") is None


def test_find_repo_by_nwo_github_com_repo_does_not_match_another_host(
    tmp_path, monkeypatch
):
    repo = _git_repo_with_remote(tmp_path, monkeypatch, "git@github.com:o/r.git")
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [{"name": "r", "path": str(repo)}]}
    )
    assert cockpit_config.find_repo_by_nwo("o/r", "x.ghe.com") is None
    assert cockpit_config.find_repo_by_nwo("o/rx") is None
    assert cockpit_config.find_repo_by_nwo("o/r") is not None


# ── review_command (review_prs first-turn slash command, via skills.review) ─


def test_review_command_defaults_to_unset(tmp_path, monkeypatch):
    """Unset means cockpit's own `review_prose.txt`, never a command it doesn't
    ship — not even Claude Code's built-in `/review`."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.review_command() == ""


def test_review_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"review": "/global-review"}}
    )
    assert (
        cockpit_config.review_command(repo_entry={"skills": {"review": "/pr-review"}})
        == "/pr-review"
    )


def test_review_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"review": "/pr-review"}}
    )
    assert cockpit_config.review_command(repo_entry={}) == "/pr-review"


def test_review_command_blank_falls_through_to_default(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.review_command(repo_entry={"skills": {"review": "  "}}) == ""


# ── plan_command (plan-only first-turn slash command, via skills.plan) ──────


def test_plan_command_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.plan_command() == ""


def test_plan_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"plan": "/plan-global"}}
    )
    assert (
        cockpit_config.plan_command(repo_entry={"skills": {"plan": "/plan-pr"}})
        == "/plan-pr"
    )


def test_plan_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"plan": "/plan-pr"}}
    )
    assert cockpit_config.plan_command(repo_entry={}) == "/plan-pr"


def test_plan_command_blank_falls_through_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.plan_command(repo_entry={"skills": {"plan": "  "}}) == ""


# ── actions_command (Actions-run-URL first-turn slash command, via skills.actions) ─


def test_actions_command_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.actions_command() == ""


def test_actions_command_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"actions": "/actions-global"}}
    )
    assert (
        cockpit_config.actions_command(
            repo_entry={"skills": {"actions": "/actions-pr"}}
        )
        == "/actions-pr"
    )


def test_actions_command_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "skills": {"actions": "/actions-pr"}}
    )
    assert cockpit_config.actions_command(repo_entry={}) == "/actions-pr"


def test_actions_command_blank_falls_through_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert (
        cockpit_config.actions_command(repo_entry={"skills": {"actions": "  "}}) == ""
    )


# ── prompt_prefix (skills.session — first turn of every spawn) ──────────────


def test_prompt_prefix_reads_skills_session(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "skills": {"session": "/session-coordination"}},
    )
    assert cockpit_config.prompt_prefix() == "/session-coordination"


def test_prompt_prefix_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.prompt_prefix() == ""


def test_base_remote_defaults_to_origin(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.base_remote() == "origin"


def test_base_remote_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "base_remote": "up-global"}
    )
    assert (
        cockpit_config.base_remote(repo_entry={"base_remote": "upstream"}) == "upstream"
    )


def test_base_remote_falls_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "base_remote": "upstream"}
    )
    assert cockpit_config.base_remote(repo_entry={}) == "upstream"


def test_base_remote_blank_falls_through_to_default(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.base_remote(repo_entry={"base_remote": "  "}) == "origin"


# ── statusline_hide ─────────────────────────────────────────────────────────


def test_statusline_hidden_defaults_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.statusline_hidden() == set()


def test_statusline_hidden_reads_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "statusline_hide": ["cost", "session-time"]},
    )
    assert cockpit_config.statusline_hidden() == {"cost", "session-time"}


def test_statusline_hidden_ignores_blanks_and_non_strings(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "statusline_hide": ["cost", "  ", 7]}
    )
    assert cockpit_config.statusline_hidden() == {"cost"}


def test_statusline_hidden_non_list_is_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "statusline_hide": "cost"}
    )
    assert cockpit_config.statusline_hidden() == set()


# ── tickets object: dev_done labels + close_on_merge ────────────────────────


def test_github_dev_done_label_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.github_dev_done() == "ready for review"


def test_github_dev_done_label_object_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"provider": "github", "dev_done": "qa ok"}},
    )
    assert cockpit_config.github_dev_done() == "qa ok"


def test_ticket_close_on_merge_global_default_applies(tmp_path, monkeypatch):
    # A global tickets.close_on_merge applies to a repo whose own block omits it.
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"close_on_merge": True}},
    )
    assert (
        cockpit_config.ticket_close_on_merge(
            repo_entry={"tickets": {"provider": "github"}}
        )
        is True
    )


def test_github_start_label_defaults_none(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.github_start_label() is None


def test_github_start_label_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "github", "start_label": "accepted"}}
    assert cockpit_config.github_start_label(repo_entry=re) == "accepted"


def test_jira_readers_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.jira_site_url() == ""
    assert cockpit_config.jira_email() == ""
    assert cockpit_config.jira_dev_done() == "Dev Done"
    assert cockpit_config.jira_merge_done() == "Done"


def test_jira_site_url_strips_trailing_slash(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "jira",
                "site_url": "https://acme.atlassian.net/",
            },
        },
    )
    assert cockpit_config.jira_site_url() == "https://acme.atlassian.net"


def test_jira_status_overrides_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {
        "tickets": {
            "provider": "jira",
            "email": "me@acme.com",
            "dev_done": "In Review",
            "merge_done": "Closed",
        }
    }
    assert cockpit_config.jira_email(repo_entry=re) == "me@acme.com"
    assert cockpit_config.jira_dev_done(repo_entry=re) == "In Review"
    assert cockpit_config.jira_merge_done(repo_entry=re) == "Closed"


def test_trello_readers_default_to_empty_string(tmp_path, monkeypatch):
    # No default list name to guess — an unset value means the feature is off.
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_dev_done() == ""
    assert cockpit_config.trello_merge_done() == ""


def test_trello_readers_repo_override_wins(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "trello",
                "dev_done": "Global Ready",
                "merge_done": "Global Done",
            },
        },
    )
    re = {
        "tickets": {
            "provider": "trello",
            "dev_done": "Ready for Review",
            "merge_done": "Shipped",
        }
    }
    assert cockpit_config.trello_dev_done(repo_entry=re) == "Ready for Review"
    assert cockpit_config.trello_merge_done(repo_entry=re) == "Shipped"


def test_trello_readers_fall_back_to_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [],
            "tickets": {
                "provider": "trello",
                "dev_done": "Global Ready",
                "merge_done": "Global Done",
            },
        },
    )
    assert cockpit_config.trello_dev_done(repo_entry={}) == "Global Ready"
    assert cockpit_config.trello_merge_done(repo_entry={}) == "Global Done"


def test_trello_boards_defaults_to_empty(tmp_path, monkeypatch):
    # Unset (or blank) means "no repo opted in" — which is what keeps Trello
    # routing at zero network calls for a config that never declares a board,
    # and what keeps an unscoped account out of the ticket inbox.
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_boards() == []
    assert cockpit_config.trello_boards(repo_entry={"tickets": {"board": "  "}}) == []


def test_trello_labels_default_to_empty_which_is_the_boards_default_repo(
    tmp_path, monkeypatch
):
    """Declaring none is meaningful, not merely absent: that repo takes every card
    no sibling's label claims."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_labels() == []
    assert cockpit_config.trello_labels(repo_entry={"tickets": {"label": " "}}) == []


def test_trello_labels_take_a_string_or_a_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.trello_labels(repo_entry={"tickets": {"label": "infra"}}) == [
        "infra"
    ]
    assert cockpit_config.trello_labels(
        repo_entry={"tickets": {"label": [" ops ", "infra", 7, ""]}}
    ) == ["ops", "infra"]


def test_trello_label_resolves_per_field_through_the_org(tmp_path, monkeypatch):
    """The point of the field: the org declares the shared board, one member
    declares the label that separates it from its sibling."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "orgs": {"acme": {"tickets": {"provider": "trello", "board": "Acme"}}},
            "repos": [
                {"name": "app", "path": str(tmp_path / "app"), "org": "acme"},
                {
                    "name": "infra",
                    "path": str(tmp_path / "infra"),
                    "org": "acme",
                    "tickets": {"label": "infra"},
                },
            ],
        },
    )
    cfg = cockpit_config.load_config()
    app, infra = cfg["repos"]
    # The org's board reaches both; only the sibling that asked for it gets a label.
    assert cockpit_config.trello_boards(cfg, app) == ["Acme"]
    assert cockpit_config.trello_boards(cfg, infra) == ["Acme"]
    assert cockpit_config.trello_labels(cfg, app) == []
    assert cockpit_config.trello_labels(cfg, infra) == ["infra"]


def test_trello_boards_repo_over_global(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {"repos": [], "tickets": {"provider": "trello", "board": "Global Board"}},
    )
    assert cockpit_config.trello_boards(repo_entry={}) == ["Global Board"]
    assert cockpit_config.trello_boards(
        repo_entry={"tickets": {"board": "Engineering"}}
    ) == ["Engineering"]


def test_trello_board_takes_a_list_for_a_repo_spanning_several(tmp_path, monkeypatch):
    """A team splits planning, engineering and ops across boards while every card
    on them is the same repo's work."""
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    entry = {"tickets": {"board": ["Acme", " Acme: Eng ", "", 7]}}
    assert cockpit_config.trello_boards(repo_entry=entry) == ["Acme", "Acme: Eng"]


def test_ticket_inbox_states_defaults_to_empty(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_inbox_states() == []
    assert (
        cockpit_config.ticket_inbox_states(
            repo_entry={"tickets": {"inbox_states": "  "}}
        )
        == []
    )


def test_ticket_inbox_states_string_or_list(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_inbox_states(
        repo_entry={"tickets": {"inbox_states": "Backlog"}}
    ) == ["Backlog"]
    entry = {"tickets": {"inbox_states": ["Backlog", " Todo ", "", 7]}}
    assert cockpit_config.ticket_inbox_states(repo_entry=entry) == ["Backlog", "Todo"]


def test_ticket_inbox_states_org_declares_repo_overrides(tmp_path, monkeypatch):
    """The user-facing contract: declared once on the org, overridable per repo —
    through the ordinary `apply_org_defaults` per-field merge, no org-aware
    reader."""
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        {
            "repos": [
                {"name": "a", "path": "/a", "org": "acme"},
                {
                    "name": "b",
                    "path": "/b",
                    "org": "acme",
                    "tickets": {"inbox_states": ["Todo"]},
                },
            ],
            "orgs": {
                "acme": {"tickets": {"provider": "linear", "inbox_states": ["Backlog"]}}
            },
        },
    )
    cfg = cockpit_config.load_config()
    by_name = {r["name"]: r for r in cfg["repos"]}
    assert cockpit_config.ticket_inbox_states(cfg, by_name["a"]) == ["Backlog"]
    assert cockpit_config.ticket_inbox_states(cfg, by_name["b"]) == ["Todo"]


def test_ticket_close_on_merge_defaults_false(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.ticket_close_on_merge() is False


def test_ticket_close_on_merge_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert (
        cockpit_config.ticket_close_on_merge(
            repo_entry={"tickets": {"provider": "github", "close_on_merge": True}}
        )
        is True
    )


def test_linear_dev_done_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "dev_done": "In Review"}}
    assert cockpit_config.linear_dev_done(repo_entry=re) == "In Review"


def test_linear_merge_done_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "merge_done": "Shipped"}}
    assert cockpit_config.linear_merge_done(repo_entry=re) == "Shipped"


def test_linear_team_keys_from_object(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    re = {"tickets": {"provider": "linear", "keys": ["PE", "ENG"]}}
    assert cockpit_config.linear_team_keys(repo_entry=re) == ["PE", "ENG"]


# ── use_slack reader ─────────────────────────────────────────────────────────


def test_use_slack_defaults_false_when_unset(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.use_slack() is False


def test_use_slack_returns_true_when_set(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_slack": True}
    )
    assert cockpit_config.use_slack() is True


def test_use_slack_returns_false_when_explicitly_false(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_slack": False}
    )
    assert cockpit_config.use_slack() is False


# ── linear_dev_done reader ─────────────────────────────────────────────


def test_linear_dev_done_state_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.linear_dev_done() == "Dev Done"


def test_linear_dev_done_state_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"dev_done": "In Review"}}
    )
    assert cockpit_config.linear_dev_done() == "In Review"


def test_linear_dev_done_state_uses_passed_cfg_without_disk_read():
    # Passing cfg avoids load_config(); blank/whitespace falls back to default.
    from cockpit.lib import config as cockpit_config

    assert cockpit_config.linear_dev_done({"tickets": {"dev_done": "QA"}}) == "QA"
    assert cockpit_config.linear_dev_done({"tickets": {"dev_done": "  "}}) == "Dev Done"


# ── linear_merge_done reader ───────────────────────────────────────────


def test_linear_merge_done_state_defaults(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(tmp_path, monkeypatch, {"repos": []})
    assert cockpit_config.linear_merge_done() == "Done"


def test_linear_merge_done_state_override(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "tickets": {"merge_done": "Shipped"}}
    )
    assert cockpit_config.linear_merge_done() == "Shipped"


def test_linear_merge_done_state_uses_passed_cfg_and_blank_falls_back():
    from cockpit.lib import config as cockpit_config

    assert (
        cockpit_config.linear_merge_done({"tickets": {"merge_done": "Closed"}})
        == "Closed"
    )
    assert cockpit_config.linear_merge_done({"tickets": {"merge_done": "  "}}) == "Done"


# ── ticket_close_on_merge resolution order (per-repo over global) ───────────
#
# The default and the object form are covered above; these pin the per-field
# repo → global walk, which is what `close_on_merge` being a *shared* opt-in
# across all four providers depends on.


def test_ticket_close_on_merge_global_true():
    from cockpit.lib import config as cockpit_config

    assert (
        cockpit_config.ticket_close_on_merge({"tickets": {"close_on_merge": True}})
        is True
    )


def test_ticket_close_on_merge_repo_overrides_global():
    from cockpit.lib import config as cockpit_config

    cfg = {"tickets": {"close_on_merge": True}}
    # Per-repo False wins over a True global.
    assert (
        cockpit_config.ticket_close_on_merge(
            cfg, {"tickets": {"close_on_merge": False}}
        )
        is False
    )
    # And per-repo True wins over a False/absent global.
    assert (
        cockpit_config.ticket_close_on_merge({}, {"tickets": {"close_on_merge": True}})
        is True
    )


def test_ticket_close_on_merge_repo_without_key_falls_back_to_global():
    from cockpit.lib import config as cockpit_config

    cfg = {"tickets": {"close_on_merge": True}}
    assert cockpit_config.ticket_close_on_merge(cfg, {"name": "r"}) is True


# ── find_repos_by_ticket_key ────────────────────────────────────────────────


def _repos_cfg(*repos):
    return {"repos": list(repos)}


def test_find_repos_by_ticket_key_single_match(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["ENG"]},
            },
        ),
    )
    matches = cockpit_config.find_repos_by_ticket_key("PE-1234")
    assert [r["name"] for r in matches] == ["alpha"]


def test_find_repos_by_ticket_key_case_insensitive(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["pe"]},
            }
        ),
    )
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1")] == [
        "alpha"
    ]
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("pe-1")] == [
        "alpha"
    ]


def test_find_repos_by_ticket_key_multiple_matches(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["PE", "ENG"]},
            },
        ),
    )
    names = [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1234")]
    assert names == ["alpha", "beta"]


def test_find_repos_by_ticket_key_no_match(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["ENG"]},
            }
        ),
    )
    assert cockpit_config.find_repos_by_ticket_key("PE-1234") == []


def test_find_repos_by_ticket_key_missing_field(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg({"name": "alpha", "path": "/a"}),
    )
    assert cockpit_config.find_repos_by_ticket_key("PE-1234") == []


def test_find_repos_by_ticket_key_matches_a_jira_project_key(tmp_path, monkeypatch):
    # A Jira project key is the same prefix-in-the-identifier shape as a Linear
    # team key, so it routes through the same `tickets.keys` lookup.
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "jira", "keys": ["PROJ"]},
            },
            {
                "name": "beta",
                "path": "/b",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            },
        ),
    )
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PROJ-123")] == [
        "alpha"
    ]
    assert [r["name"] for r in cockpit_config.find_repos_by_ticket_key("PE-1")] == [
        "beta"
    ]


def test_find_repos_by_ticket_key_rejects_non_ticket_identifier(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path,
        monkeypatch,
        _repos_cfg(
            {
                "name": "alpha",
                "path": "/a",
                "tickets": {"provider": "linear", "keys": ["PE"]},
            }
        ),
    )
    assert cockpit_config.find_repos_by_ticket_key("not-a-key") == []
    assert cockpit_config.find_repos_by_ticket_key("PE-") == []
    assert cockpit_config.find_repos_by_ticket_key("HTTP-200") == []


# ---- install_claude_hooks (cockpit setup → ~/.claude/settings.json) ---------


def _events(data: dict) -> dict:
    hooks: dict = data["hooks"]
    return hooks


def _cmds(data: dict, event: str) -> list[str]:
    out = []
    for group in data["hooks"].get(event, []):
        for h in group.get("hooks", []):
            out.append(h["command"])
    return out


def test_install_claude_hooks_writes_expected_events(tmp_path):
    settings = tmp_path / "settings.json"
    config_mod.install_claude_hooks(settings)
    data = json.loads(settings.read_text())
    # Exactly the six hooks that drive the `idle=` and `blocked=` pills. The retired ones — the
    # Stop-time `cockpit statusline` duplicate write and the three `loop=` hooks
    # nothing read — must not come back without a reader to justify them.
    assert set(_events(data)) == {
        "Stop",
        "StopFailure",
        "UserPromptSubmit",
        "PermissionRequest",
        "PostToolUse",
        "PostToolUseFailure",
    }
    # No self-update SessionStart hook — it was retired with the update subsystem.
    assert "SessionStart" not in _events(data)
    assert _cmds(data, "Stop") == ["cockpit idle-pill stop || true"]
    assert _cmds(data, "StopFailure") == ["cockpit idle-pill stop || true"]
    assert _cmds(data, "PostToolUse") == ["cockpit idle-pill resume || true"]
    assert _cmds(data, "PostToolUseFailure") == ["cockpit idle-pill resume || true"]
    assert _cmds(data, "UserPromptSubmit") == ["cockpit idle-pill prompt || true"]
    assert _cmds(data, "PermissionRequest") == ["cockpit idle-pill blocked || true"]


def test_install_claude_hooks_sweeps_retired_cockpit_hooks(tmp_path):
    # An older install's hooks live under events cockpit no longer owns. The
    # sweep runs over every event in the file, not just the template's, or they
    # strand there forever pointing at behaviour that no longer exists.
    settings = tmp_path / "settings.json"
    user_group = {"matcher": "", "hooks": [{"type": "command", "command": "mine.sh"}]}
    settings.write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {
                            "matcher": "",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "cockpit statusline || true",
                                },
                                {
                                    "type": "command",
                                    "command": "cockpit idle-pill stop || true",
                                },
                            ],
                        }
                    ],
                    "PreToolUse": [
                        {
                            "matcher": "CronDelete",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "cockpit idle-pill loop-clear || true",
                                }
                            ],
                        },
                        user_group,
                    ],
                    "SessionEnd": [
                        {
                            "matcher": "",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "cockpit idle-pill loop-clear || true",
                                }
                            ],
                        }
                    ],
                }
            }
        )
    )
    config_mod.install_claude_hooks(settings)
    data = json.loads(settings.read_text())
    # Cockpit-only event goes away entirely rather than leaving an empty list.
    assert "SessionEnd" not in data["hooks"]
    # An event cockpit shared with the user keeps the user's group, alone.
    assert data["hooks"]["PreToolUse"] == [user_group]
    # And the Stop group is rewritten without the statusline duplicate.
    assert _cmds(data, "Stop") == ["cockpit idle-pill stop || true"]


def test_install_claude_hooks_is_idempotent(tmp_path):
    settings = tmp_path / "settings.json"
    config_mod.install_claude_hooks(settings)
    first = settings.read_text()
    config_mod.install_claude_hooks(settings)
    second = settings.read_text()
    assert first == second
    data = json.loads(second)
    # Re-run must not duplicate cockpit's Stop group.
    assert (
        len([g for g in data["hooks"]["Stop"] if config_mod._is_cockpit_hook_group(g)])
        == 1
    )
    # A second run makes no change → no new backup file.
    assert not list(tmp_path.glob("settings.json.bak.*"))


def test_install_claude_hooks_preserves_user_hooks(tmp_path):
    settings = tmp_path / "settings.json"
    user_group = {
        "matcher": "",
        "hooks": [{"type": "command", "command": "my-own-linter"}],
    }
    settings.write_text(
        json.dumps(
            {"hooks": {"Stop": [user_group]}, "statusLine": {"command": "keep-me"}}
        )
    )
    config_mod.install_claude_hooks(settings)
    data = json.loads(settings.read_text())
    # User's Stop hook survives alongside cockpit's.
    assert "my-own-linter" in _cmds(data, "Stop")
    assert "cockpit idle-pill stop || true" in _cmds(data, "Stop")
    # Unrelated top-level keys untouched, and the prior file was backed up.
    assert data["statusLine"] == {"command": "keep-me"}
    assert list(tmp_path.glob("settings.json.bak.*"))


def test_is_cockpit_hook_group_requires_command_boundary():
    # A real cockpit hook matches; an unrelated command that merely mentions
    # the phrase as a substring (e.g. an echo) must NOT be swept up as ours.
    assert config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "cockpit idle-pill stop || true"}]}
    )
    assert config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "  cockpit statusline || true"}]}
    )
    assert not config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "echo cockpit statusline is neat"}]}
    )
    assert not config_mod._is_cockpit_hook_group(
        {"hooks": [{"command": "cockpit-statusline-wrapper"}]}
    )


def test_save_config_value_backs_up_corrupt_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{ this is not json")
    monkeypatch.setattr(config_mod, "CONFIG_PATH", cfg)
    monkeypatch.setattr(config_mod, "COCKPIT_HOME", tmp_path)
    monkeypatch.setattr(config_mod, "CACHE_DIR", tmp_path / "cache")
    config_mod.reset_config_cache()
    config_mod.save_config_value("use_cship", True)
    # Corrupt original preserved under .corrupt; fresh config has the new key.
    assert (tmp_path / "config.json.corrupt").read_text() == "{ this is not json"
    assert json.loads(cfg.read_text()) == {"use_cship": True}


def test_install_claude_commands_writes_expected_files(tmp_path):
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    names = {p.name for p in commands_dir.iterdir()}
    assert names == {
        "cockpit-new.md",
        "cockpit-close.md",
        "cockpit-broadcast.md",
        "cockpit-nudge.md",
        "cockpit-diff.md",
        "cockpit-seed.md",
    }
    assert "cockpit new $ARGUMENTS" in (commands_dir / "cockpit-new.md").read_text()
    assert "cockpit close $ARGUMENTS" in (commands_dir / "cockpit-close.md").read_text()
    assert (
        "cockpit broadcast '<message>'"
        in (commands_dir / "cockpit-broadcast.md").read_text()
    )
    assert "cockpit nudge $ARGUMENTS" in (commands_dir / "cockpit-nudge.md").read_text()
    assert "cockpit diff $ARGUMENTS" in (commands_dir / "cockpit-diff.md").read_text()
    assert "cockpit seed $ARGUMENTS" in (commands_dir / "cockpit-seed.md").read_text()


@pytest.mark.parametrize(
    "name", ["cockpit-new.md", "cockpit-broadcast.md", "cockpit-nudge.md"]
)
def test_free_text_commands_tell_the_agent_to_single_quote_it(tmp_path, name):
    """`$ARGUMENTS` is substituted raw, so a template taking free text must
    say how to quote it, or backticks and `$(...)` in it run in the shell."""
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    assert "'\\''" in (commands_dir / name).read_text()


def test_the_diff_command_carries_the_string_the_daemon_sends(tmp_path):
    """`_nudge_diff_comments` sends the literal `/cockpit-diff apply`, so the
    template must define that argument — nothing else surfaces review notes."""
    from cockpit.cockpit import DIFF_COMMENTS_NUDGE

    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    body = (commands_dir / "cockpit-diff.md").read_text()
    assert DIFF_COMMENTS_NUDGE == "/cockpit-diff apply"
    assert "cockpit diff --comments" in body
    assert "cockpit diff --ack" in body


def test_install_claude_commands_is_idempotent(tmp_path):
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    first = (commands_dir / "cockpit-new.md").read_text()
    config_mod.install_claude_commands(commands_dir)
    second = (commands_dir / "cockpit-new.md").read_text()
    assert first == second
    # A second run makes no change → no backup files.
    assert not list(commands_dir.glob("*.bak.*"))


def test_install_claude_commands_preserves_unrelated_user_command(tmp_path):
    commands_dir = tmp_path / "commands"
    commands_dir.mkdir()
    user_cmd = commands_dir / "my-own-command.md"
    user_cmd.write_text("do the thing")
    config_mod.install_claude_commands(commands_dir)
    assert user_cmd.read_text() == "do the thing"
    assert (commands_dir / "cockpit-new.md").exists()
    assert (commands_dir / "cockpit-close.md").exists()
    assert (commands_dir / "cockpit-broadcast.md").exists()
    assert (commands_dir / "cockpit-nudge.md").exists()


# ---- teardown (cockpit teardown → reverse the setup writes) ------------------


def test_uninstall_claude_commands_removes_cockpit_keeps_user(tmp_path):
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    user_cmd = commands_dir / "my-own-command.md"
    user_cmd.write_text("do the thing")

    assert config_mod.uninstall_claude_commands(commands_dir) is True
    remaining = {p.name for p in commands_dir.iterdir()}
    assert remaining == {"my-own-command.md"}


def test_uninstall_claude_commands_noop_when_absent(tmp_path):
    commands_dir = tmp_path / "commands"
    assert config_mod.uninstall_claude_commands(commands_dir) is False


def test_uninstall_claude_hooks_removes_cockpit_keeps_user(tmp_path):
    settings = tmp_path / "settings.json"
    config_mod.install_claude_hooks(settings)
    # Add a user-owned Stop hook alongside cockpit's, plus a user-only event.
    data = json.loads(settings.read_text())
    data["hooks"]["Stop"].append(
        {"matcher": "", "hooks": [{"type": "command", "command": "my-own-linter"}]}
    )
    data["hooks"]["Notification"] = [
        {"matcher": "", "hooks": [{"type": "command", "command": "user-notify"}]}
    ]
    settings.write_text(json.dumps(data))

    assert config_mod.uninstall_claude_hooks(settings) is True
    data = json.loads(settings.read_text())
    # cockpit's commands gone, user's kept; a cockpit-only event is pruned entirely.
    assert _cmds(data, "Stop") == ["my-own-linter"]
    assert "UserPromptSubmit" not in data["hooks"]
    assert _cmds(data, "Notification") == ["user-notify"]


def test_uninstall_claude_hooks_drops_empty_hooks_block(tmp_path):
    settings = tmp_path / "settings.json"
    config_mod.install_claude_hooks(settings)
    assert config_mod.uninstall_claude_hooks(settings) is True
    data = json.loads(settings.read_text())
    # Nothing but cockpit hooks existed → the whole block is gone, not left empty.
    assert "hooks" not in data


def test_uninstall_claude_hooks_noop_when_absent(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"command": "keep-me"}}))
    assert config_mod.uninstall_claude_hooks(settings) is False
    assert not list(tmp_path.glob("settings.json.bak.*"))


def test_clear_cockpit_statusline_removes_only_cockpit(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "statusLine": {
                    "type": "command",
                    "command": "/x/py -m cockpit.cli statusline",
                }
            }
        )
    )
    assert config_mod.clear_cockpit_statusline(settings) is True
    assert "statusLine" not in json.loads(settings.read_text())
    assert list(tmp_path.glob("settings.json.bak.*"))


def test_clear_cockpit_statusline_keeps_user_statusline(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"statusLine": {"command": "my-own-status"}}))
    assert config_mod.clear_cockpit_statusline(settings) is False
    assert json.loads(settings.read_text())["statusLine"] == {
        "command": "my-own-status"
    }


_CMUX_ROW_ON = '{\n  "sidebar": {\n    "showPullRequests": true\n  }\n}\n'


@pytest.fixture
def tmp_home(tmp_path, monkeypatch):
    """Point `Path.home()` at a tmp dir so teardown's default paths land in it."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # cmux's `reload-config` shells out; keep it from reaching a live backend.
    monkeypatch.setattr("cockpit.lib.cmux_config._reload", lambda: None)
    return home


@pytest.mark.covers("pills.native-row-off~1")
def test_teardown_claude_integration_inverts_every_setup_write(tmp_home, capsys):
    from cockpit.lib.cmux_config import cmux_config_path, disable_native_pr_row

    claude = tmp_home / ".claude"
    settings = claude / "settings.json"
    cmux_json = cmux_config_path()
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(_CMUX_ROW_ON)

    config_mod._write_statusline(settings, "/x/py -m cockpit.cli statusline")
    config_mod.install_claude_hooks()
    config_mod.install_claude_commands()
    assert disable_native_pr_row() is True
    assert (claude / "commands" / "cockpit-new.md").exists()
    capsys.readouterr()

    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    data = json.loads(settings.read_text())
    assert "statusLine" not in data
    assert "hooks" not in data
    assert not list((claude / "commands").glob("cockpit-*.md"))
    assert cmux_json.read_text() == _CMUX_ROW_ON
    assert "nothing to remove" not in out
    assert "removed cockpit slash commands" in out
    assert (
        "left in place (remove by hand if wanted): "
        "~/.config/cship.toml, ~/.config/starship.toml, ~/.config/cockpit"
    ) in out


def test_teardown_claude_integration_with_nothing_installed(tmp_home, capsys):
    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    assert "no cockpit claude integration found — nothing to remove" in out
    assert "left in place (remove by hand if wanted)" in out
    assert not (tmp_home / ".claude" / "settings.json").exists()


def test_teardown_claude_integration_restores_native_pr_row(tmp_home, capsys):
    from cockpit.lib.cmux_config import MARKER, cmux_config_path, disable_native_pr_row

    cmux_json = cmux_config_path()
    cmux_json.parent.mkdir(parents=True)
    cmux_json.write_text(_CMUX_ROW_ON)
    disable_native_pr_row()
    assert MARKER in cmux_json.read_text()
    capsys.readouterr()

    config_mod.teardown_claude_integration()

    out = capsys.readouterr().out
    assert MARKER not in cmux_json.read_text()
    assert '"showPullRequests": true' in cmux_json.read_text()
    assert "restored cmux's native sidebar PR row" in out
    assert "nothing to remove" not in out


# ---- repin_interpreter_if_stale (brew-upgrade self-heal on watch startup) ----


def test_stable_python_maps_brew_cellar_to_opt(tmp_path):
    opt_py = tmp_path / "opt" / "cockpit" / "libexec" / "bin" / "python"
    opt_py.parent.mkdir(parents=True)
    opt_py.touch()
    cellar_py = f"{tmp_path}/Cellar/cockpit/4.2.1/libexec/bin/python"
    assert config_mod.stable_python(cellar_py) == str(opt_py)


def test_stable_python_keeps_cellar_path_when_opt_link_is_missing(tmp_path):
    cellar_py = f"{tmp_path}/Cellar/cockpit/4.2.1/libexec/bin/python"
    assert config_mod.stable_python(cellar_py) == cellar_py


def test_stable_python_leaves_non_brew_interpreter_alone():
    assert (
        config_mod.stable_python("/repo/.venv/bin/python") == "/repo/.venv/bin/python"
    )


def test_repin_starship_swaps_only_the_interpreter(tmp_path):
    toml = tmp_path / "starship.toml"
    # Stale interpreter path + a user colour edit that must survive.
    toml.write_text(
        "[custom.model]\n"
        'command = "/old/Cellar/cockpit/1.0/libexec/bin/python -m cockpit.cli starship model"\n'
        'style = "fg:99"  # my edit\n'
    )
    assert config_mod._repin_starship_config(toml) is True
    body = toml.read_text()
    assert f"{sys.executable} -P -m cockpit.cli starship model" in body
    assert "/old/Cellar/cockpit/1.0" not in body
    # The quote and the user's unrelated edit are untouched.
    assert 'command = "' in body
    assert 'style = "fg:99"  # my edit' in body


def test_repin_text_handles_quoted_interpreter_with_spaces():
    # An interpreter path containing spaces must be wrapped in its own quotes
    # to survive shell-style parsing; the pin regex has to swallow the whole
    # quoted token, not just up to the first space.
    stale = "'/Users/my user/old py' -m cockpit.cli starship model"
    assert (
        config_mod._repin_text(stale)
        == f"{sys.executable} -P -m cockpit.cli starship model"
    )


def test_repin_starship_noop_when_current(tmp_path):
    toml = tmp_path / "starship.toml"
    toml.write_text(f'command = "{sys.executable} -P -m cockpit.cli starship model"\n')
    assert config_mod._repin_starship_config(toml) is False


@pytest.mark.covers("cache.cwd-safe-python~1")
def test_repin_adds_safe_path_flag_to_a_current_pin_without_it(tmp_path):
    toml = tmp_path / "starship.toml"
    toml.write_text(f'command = "{sys.executable} -m cockpit.cli starship model"\n')
    assert config_mod._repin_starship_config(toml) is True
    assert f"{sys.executable} -P -m cockpit.cli starship model" in toml.read_text()


@pytest.mark.covers("cache.cwd-safe-python~1")
def test_starship_command_runs_with_safe_path_flag():
    assert (
        f"{config_mod.stable_python()} -P -m cockpit.cli starship"
        == config_mod.STARSHIP_CMD
    )


def test_repin_starship_skips_symlink(tmp_path):
    real = tmp_path / "real.toml"
    real.write_text('command = "/old/py -m cockpit.cli starship model"\n')
    link = tmp_path / "starship.toml"
    link.symlink_to(real)
    assert config_mod._repin_starship_config(link) is False
    assert "/old/py" in real.read_text()  # symlink target left alone


def test_repin_statusline_swaps_cockpit_shim(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps(
            {
                "statusLine": {
                    "type": "command",
                    "command": "/old/py -m cockpit.cli statusline",
                }
            }
        )
    )
    assert config_mod._repin_statusline(settings) is True
    cmd = json.loads(settings.read_text())["statusLine"]["command"]
    assert cmd == f"{sys.executable} -P -m cockpit.cli statusline"


def test_repin_statusline_ignores_user_statusline(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({"statusLine": {"command": "/old/py my-own-status"}})
    )
    assert config_mod._repin_statusline(settings) is False
    assert "/old/py my-own-status" in settings.read_text()


# ---- orgs: per-repo defaults merged at load ---------------------------------


def _acme_cfg() -> dict:
    return {
        "repos": [
            {"name": "svc-auth", "path": "/a", "org": "acme"},
            {"name": "svc-web", "path": "/b", "org": "acme", "sidebar_color": "Cyan"},
            {"name": "solo", "path": "/c"},
        ],
        "orgs": {
            "acme": {
                "sidebar_color": "Magenta",
                "use_worktree": False,
                "tickets": {"provider": "github"},
            }
        },
    }


def test_apply_org_defaults_fills_unset_keys_and_the_repo_always_wins():
    cfg = config_mod.apply_org_defaults(_acme_cfg())
    auth, web, solo = cfg["repos"]
    # Unset on the repo → inherited, which is the whole point: one colour and one
    # use_worktree per org instead of per small repo.
    assert auth["sidebar_color"] == "Magenta"
    assert auth["use_worktree"] is False
    assert auth["tickets"] == {"provider": "github"}
    # Set on the repo → untouched (repo → org → global → default).
    assert web["sidebar_color"] == "Cyan"
    assert web["use_worktree"] is False
    # No org → nothing inherited.
    assert "sidebar_color" not in solo and "use_worktree" not in solo


def test_org_repo_token_tag_expands_to_each_member_s_own_name():
    """The whole point of the token: a *literal* org tag labels the org, so every
    member still reads alike — which is the ambiguity tagging exists to remove.
    A repo's own tag still wins, so `{repo}` is the fallback and a short literal
    is the override."""
    cfg: dict = {
        "repos": [
            {"name": "svc-core", "path": "/a", "org": "acme"},
            {"name": "svc-core-infra", "path": "/b", "org": "acme"},
            {
                "name": "svc-lab-cluster",
                "path": "/c",
                "org": "acme",
                "sidebar_tag": "lab",
            },
            {"path": "/d/unnamed", "org": "acme"},
            {"name": "solo", "path": "/e"},
        ],
        "orgs": {"acme": {"sidebar_tag": "{repo}"}},
    }
    config_mod.expand_sidebar_tags(config_mod.apply_org_defaults(cfg))
    tags = [r.get("sidebar_tag") for r in cfg["repos"]]
    # Inherited-and-expanded, inherited-and-expanded, repo override, path
    # basename when the repo has no name, untouched (no org).
    assert tags == ["svc-core", "svc-core-infra", "lab", "unnamed", None]


def test_expand_sidebar_tags_leaves_a_literal_tag_alone():
    cfg: dict = {"repos": [{"name": "a", "path": "/a", "sidebar_tag": "os"}]}
    config_mod.expand_sidebar_tags(cfg)
    assert cfg["repos"][0]["sidebar_tag"] == "os"


def test_load_config_expands_the_repo_token(tmp_path, monkeypatch):
    """It has to run inside `load_config`, or the five `repo_entry.get(
    "sidebar_tag")` readers each see the raw token and every workspace is
    named `{repo}·<branch>`."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    importlib.reload(config_mod)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "repos": [{"name": "svc-auth", "path": "/a", "org": "acme"}],
                "orgs": {"acme": {"sidebar_tag": "{repo}"}},
            }
        )
    )
    cfg = config_mod.load_config()
    assert cfg["repos"][0]["sidebar_tag"] == "svc-auth"


def test_apply_org_defaults_is_idempotent():
    # validate_config re-applies it on a config load_config already merged, so a
    # second pass must be a no-op rather than re-deriving anything.
    once = config_mod.apply_org_defaults(_acme_cfg())
    twice = config_mod.apply_org_defaults(json.loads(json.dumps(once)))
    assert twice == once


def test_apply_org_defaults_merges_blocks_per_field_with_the_repo_winning():
    # A block-valued key unions one level deep — the same per-field granularity
    # `_tickets_field` already gives repo-over-global.
    cfg: dict = {
        "repos": [
            {
                "name": "r",
                "path": "/r",
                "org": "acme",
                "tickets": {"keys": ["OWN"], "close_on_merge": False},
            }
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "keys": ["ORG"],
                    "close_on_merge": True,
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    assert cfg["repos"][0]["tickets"] == {
        "provider": "linear",  # only the org sets it → inherited
        "keys": ["OWN"],  # both set it → repo wins
        "close_on_merge": False,  # repo's False is a value, not "unset"
    }


def test_apply_org_defaults_keeps_org_routing_fields_when_a_repo_adds_project():
    # The regression this merge depth exists for: `tickets.project` is the one
    # field meant to be per-repo *inside* an org. Under a whole-block override the
    # repo would silently lose the org's `keys` (stops matching its own team) and
    # `api_key_env` (reads the wrong credential).
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {
                "name": "b",
                "path": "/b",
                "org": "acme",
                "tickets": {"project": "Payments API"},
            },
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "keys": ["ENG"],
                    "token_env": "LINEAR_API_KEY_ACME",
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    a, b = cfg["repos"]
    assert config_mod.linear_team_keys(cfg, b) == ["ENG"]
    assert config_mod.linear_token_env(cfg, b) == "LINEAR_API_KEY_ACME"
    assert config_mod.linear_project(cfg, b) == "Payments API"
    # ...and the sibling that set nothing is unaffected in either direction.
    assert config_mod.linear_team_keys(cfg, a) == ["ENG"]
    assert config_mod.linear_project(cfg, a) is None


def test_apply_org_defaults_never_aliases_the_orgs_block_across_siblings():
    # One org block is shared by every member; handing out the same object would
    # make a later mutation of one repo's block hit all its siblings'.
    org_block = {"provider": "linear", "keys": ["ENG"]}
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {"name": "b", "path": "/b", "org": "acme"},
        ],
        "orgs": {"acme": {"tickets": org_block}},
    }
    config_mod.apply_org_defaults(cfg)
    a, b = cfg["repos"]
    assert a["tickets"] is not b["tickets"]
    assert a["tickets"] is not org_block
    a["tickets"]["keys"] = ["MUTATED"]
    assert b["tickets"]["keys"] == ["ENG"]
    assert org_block["keys"] == ["ENG"]


def test_apply_org_defaults_block_merge_is_idempotent():
    # validate_config re-applies the merge on an already-merged config; a second
    # union of a block with itself must not drift.
    cfg: dict = {
        "repos": [
            {"name": "r", "path": "/r", "org": "acme", "tickets": {"keys": ["OWN"]}}
        ],
        "orgs": {"acme": {"tickets": {"provider": "linear", "keys": ["ORG"]}}},
    }
    once = config_mod.apply_org_defaults(cfg)
    twice = config_mod.apply_org_defaults(json.loads(json.dumps(once)))
    assert twice == once
    assert twice["repos"][0]["tickets"]["keys"] == ["OWN"]


def test_apply_org_defaults_scalar_still_wins_whole():
    # Only *block* values union; a scalar the repo sets is untouched.
    cfg: dict = {
        "repos": [{"name": "r", "path": "/r", "org": "acme", "sidebar_color": "Cyan"}],
        "orgs": {"acme": {"sidebar_color": "Magenta", "use_worktree": False}},
    }
    config_mod.apply_org_defaults(cfg)
    assert cfg["repos"][0]["sidebar_color"] == "Cyan"
    assert cfg["repos"][0]["use_worktree"] is False


@pytest.mark.covers("orgs.merge~1")
def test_apply_org_defaults_does_not_descend_into_a_nested_dict():
    cfg: dict = {
        "repos": [
            {
                "name": "r",
                "path": "/r",
                "org": "acme",
                "tickets": {"extra": {"repo_inner": "own"}},
            }
        ],
        "orgs": {
            "acme": {
                "tickets": {
                    "provider": "linear",
                    "extra": {"org_inner": "shared", "repo_inner": "org"},
                }
            }
        },
    }
    config_mod.apply_org_defaults(cfg)
    tickets = cfg["repos"][0]["tickets"]
    assert tickets["provider"] == "linear"  # unset on the repo → inherited
    # A recursive merge would yield {"org_inner": "shared", "repo_inner": "own"}.
    # One level deep, the repo's nested dict is one opaque value and wins whole.
    assert tickets["extra"] == {"repo_inner": "own"}

    # The fresh-dict rule applies at the same depth: mutating the repo's merged
    # nested dict must not reach the org block (or a sibling repo's copy of it).
    tickets["extra"]["repo_inner"] = "mutated"
    assert cfg["orgs"]["acme"]["tickets"]["extra"] == {
        "org_inner": "shared",
        "repo_inner": "org",
    }


def test_apply_org_defaults_tolerates_missing_and_malformed_orgs():
    # Runs before preflight validates, so a dangling reference or a non-string
    # org must be skipped, never raise (an unhashable org key would TypeError).
    cfg = {
        "repos": [
            {"name": "a", "path": "/a", "org": "nope"},
            {"name": "b", "path": "/b", "org": {"not": "a name"}},
            {"name": "c", "path": "/c"},
        ],
        "orgs": {"acme": {"sidebar_color": "Blue"}},
    }
    assert config_mod.apply_org_defaults(cfg)["repos"] == cfg["repos"]
    assert config_mod.apply_org_defaults({"repos": [{"name": "a", "org": "x"}]})


@pytest.mark.covers("orgs.not-persisted~1")
def test_load_config_merges_org_defaults(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(_acme_cfg()))
    monkeypatch.setattr(config_mod, "CONFIG_PATH", path)
    config_mod.reset_config_cache()
    repos = config_mod.load_config()["repos"]
    assert repos[0]["sidebar_color"] == "Magenta"
    # The merge is in-memory only: the writers re-read config.json from disk, so
    # an inherited value must never be persisted back onto the repo entry.
    assert "sidebar_color" not in json.loads(path.read_text())["repos"][0]
    config_mod.reset_config_cache()


def test_repos_grouped_by_org_clumps_members_at_the_first_members_position():
    cfg = {
        "repos": [
            {"name": "acme-1", "org": "acme"},
            {"name": "solo"},
            {"name": "env-1", "org": "envesya"},
            {"name": "acme-2", "org": "acme"},
            {"name": "env-2", "org": "envesya"},
        ]
    }
    assert [r["name"] for r in config_mod.repos_grouped_by_org(cfg)] == [
        "acme-1",
        "acme-2",
        "solo",
        "env-1",
        "env-2",
    ]


def test_repos_grouped_by_org_leaves_an_org_less_config_untouched():
    cfg = {"repos": [{"name": "c"}, {"name": "a"}, {"name": "b"}]}
    assert config_mod.repos_grouped_by_org(cfg) == cfg["repos"]
    assert config_mod.repos_grouped_by_org({}) == []


# ── ticket-credential env-*name* indirection (per-org credentials) ───────────


def test_credential_env_name_readers_default_to_todays_env_vars():
    # Absent config must be byte-identical to the pre-indirection behaviour.
    assert config_mod.linear_token_env({}, None) == "LINEAR_API_KEY"
    assert config_mod.jira_token_env({}, None) == "JIRA_API_TOKEN"
    assert config_mod.trello_key_env({}, None) == "TRELLO_API_KEY"
    assert config_mod.trello_token_env({}, None) == "TRELLO_API_TOKEN"


def test_credential_env_names_resolve_per_field_repo_over_global():
    cfg = {"tickets": {"provider": "linear", "token_env": "LINEAR_GLOBAL"}}
    repo = {"tickets": {"token_env": "LINEAR_REPO"}}
    assert config_mod.linear_token_env(cfg, repo) == "LINEAR_REPO"
    # A repo block that omits the field still inherits the global one — the
    # per-field chain, not whole-block replacement.
    assert config_mod.linear_token_env(cfg, {"tickets": {"keys": ["PE"]}}) == (
        "LINEAR_GLOBAL"
    )


def test_credential_env_name_inherited_from_the_org_block():
    # The headline case: two orgs, two Linear workspaces, two credentials — and
    # no org-aware machinery, just `_tickets_field` over the merged repo entry.
    cfg: dict = {
        "repos": [
            {"name": "a", "path": "/a", "org": "acme"},
            {"name": "b", "path": "/b", "org": "globex"},
            {"name": "c", "path": "/c"},
        ],
        "orgs": {
            "acme": {"tickets": {"provider": "linear", "token_env": "LIN_ACME"}},
            "globex": {"tickets": {"provider": "linear", "token_env": "LIN_GLOBEX"}},
        },
    }
    config_mod.apply_org_defaults(cfg)
    a, b, c = cfg["repos"]
    assert config_mod.linear_token_env(cfg, a) == "LIN_ACME"
    assert config_mod.linear_token_env(cfg, b) == "LIN_GLOBEX"
    assert config_mod.linear_token_env(cfg, c) == "LINEAR_API_KEY"


def test_org_credential_names_cover_jira_and_trello_too():
    cfg: dict = {
        "repos": [
            {"name": "j", "path": "/j", "org": "jira-org"},
            {"name": "t", "path": "/t", "org": "trello-org"},
        ],
        "orgs": {
            "jira-org": {"tickets": {"provider": "jira", "token_env": "JIRA_ACME"}},
            "trello-org": {
                "tickets": {
                    "provider": "trello",
                    "key_env": "TRELLO_K_ACME",
                    "token_env": "TRELLO_T_ACME",
                }
            },
        },
    }
    config_mod.apply_org_defaults(cfg)
    j, t = cfg["repos"]
    assert config_mod.jira_token_env(cfg, j) == "JIRA_ACME"
    assert config_mod.trello_key_env(cfg, t) == "TRELLO_K_ACME"
    assert config_mod.trello_token_env(cfg, t) == "TRELLO_T_ACME"


def test_credential_value_resolvers_read_the_named_env_var(monkeypatch):
    monkeypatch.setenv("LIN_ACME", "lin_secret")
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    repo = {"tickets": {"provider": "linear", "token_env": "LIN_ACME"}}
    assert config_mod.linear_api_key({}, repo) == "lin_secret"
    # Unset named var → empty (feature off), never a fall-through to the default.
    other = {"tickets": {"provider": "linear", "token_env": "LIN_MISSING"}}
    monkeypatch.setenv("LINEAR_API_KEY", "default_secret")
    assert config_mod.linear_api_key({}, other) == ""


def test_credential_value_resolvers_cover_jira_and_trello(monkeypatch):
    monkeypatch.setenv("JIRA_T", "jira_secret")
    monkeypatch.setenv("TRELLO_K", "trello_key")
    monkeypatch.setenv("TRELLO_T", "trello_token")
    repo = {
        "tickets": {
            "provider": "trello",
            "key_env": "TRELLO_K",
            "token_env": "TRELLO_T",
        }
    }
    assert config_mod.trello_api_key({}, repo) == "trello_key"
    assert config_mod.trello_api_token({}, repo) == "trello_token"
    assert config_mod.jira_api_token({}, {"tickets": {"token_env": "JIRA_T"}}) == (
        "jira_secret"
    )


def test_credential_env_names_unions_repos_orgs_globals_and_defaults():
    cfg = {
        "tickets": {"provider": "linear", "token_env": "LIN_GLOBAL"},
        "repos": [{"name": "r", "path": "/r", "tickets": {"token_env": "JIRA_REPO"}}],
        "orgs": {"acme": {"tickets": {"key_env": "TRELLO_ORG"}}},
    }
    names = config_mod.credential_env_names(cfg)
    assert {"LIN_GLOBAL", "JIRA_REPO", "TRELLO_ORG"} <= names
    # The four defaults are always credential-bearing, whatever a repo overrides.
    assert {
        "LINEAR_API_KEY",
        "JIRA_API_TOKEN",
        "TRELLO_API_KEY",
        "TRELLO_API_TOKEN",
    } <= names
    # Names only — no values anywhere near this.
    assert all(isinstance(n, str) and n for n in names)


def test_credential_env_names_tolerates_a_malformed_config():
    # Runs on whatever load_config returned; a junk repos/orgs entry must not
    # raise (preflight is what rejects it).
    names = config_mod.credential_env_names({"repos": ["junk"], "orgs": "junk"})
    assert "LINEAR_API_KEY" in names


@pytest.mark.covers("config.tmp-suffix~1")
def test_atomic_write_uses_a_pid_scoped_temp(tmp_path, monkeypatch):
    """A fixed `<name>.tmp` is shared scratch. Several cockpit processes write
    these files concurrently (daemon, `cockpit close`, a detached `cockpit
    new`), so two of them would write one path and `os.replace` it in turn —
    the loser's whole content landing under the winner's name. `os.replace`
    prevents a *torn* file, not a wrong one."""
    dest = tmp_path / "config.json"
    seen: list[str] = []
    real_replace = config_mod.os.replace

    def _spy(src, dst):
        seen.append(Path(src).name)
        real_replace(src, dst)

    monkeypatch.setattr(config_mod.os, "replace", _spy)
    config_mod._atomic_write_text(dest, "one\n")

    assert dest.read_text() == "one\n"
    assert seen == [f"config.json.tmp.{os.getpid()}"]


def test_atomic_write_temps_do_not_collide_across_processes(tmp_path, monkeypatch):
    """The property that matters: two writers never share a scratch path."""
    dest = tmp_path / "config.json"
    temps: set[str] = set()

    for pid in (111, 222):
        monkeypatch.setattr(config_mod.os, "getpid", lambda pid=pid: pid)
        real_replace = config_mod.os.replace

        def _spy(src, dst, _r=real_replace):
            temps.add(Path(src).name)
            _r(src, dst)

        monkeypatch.setattr(config_mod.os, "replace", _spy)
        config_mod._atomic_write_text(dest, f"{pid}\n")

    assert len(temps) == 2


def test_atomic_write_leaves_no_temp_behind_when_the_write_fails(tmp_path, monkeypatch):
    """On a synced directory litter is uploaded and propagated to every other
    machine, so a failed write must not strand its scratch file."""
    dest = tmp_path / "config.json"

    def _boom(src, dst):
        raise OSError("sync client says no")

    monkeypatch.setattr(config_mod.os, "replace", _boom)
    with pytest.raises(OSError):
        config_mod._atomic_write_text(dest, "x\n")

    assert list(tmp_path.iterdir()) == []


def test_runtime_dir_does_not_follow_cockpit_home(tmp_path, monkeypatch):
    """The invariant of the split. COCKPIT_HOME is host-neutral and commonly
    synced (Dropbox/iCloud/Drive); the pidfile is a bare integer and a
    close-request's `ref` is a cmux workspace id, so both mean a different
    thing on a different machine. If the runtime dir tracked COCKPIT_HOME,
    syncing one would sync the other and two machines could drain each other's
    teardown queue."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "synced-home"))
    monkeypatch.delenv("COCKPIT_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg-state"))
    reloaded = importlib.reload(config_mod)
    try:
        assert tmp_path / "xdg-state" / "cockpit" == reloaded.COCKPIT_RUNTIME_DIR
        assert reloaded.PID_FILE.parent == reloaded.COCKPIT_RUNTIME_DIR
        assert tmp_path / "synced-home" not in reloaded.PID_FILE.parents
    finally:
        # undo() first: reloading while the test's env is still set would
        # re-derive COCKPIT_HOME/CONFIG_PATH/CACHE_DIR onto a tmp_path that is
        # deleted after this test, leaking them into every later test here.
        monkeypatch.undo()
        importlib.reload(config_mod)


def test_runtime_dir_defaults_under_local_state(tmp_path, monkeypatch):
    """Not $TMPDIR, where FLAT_CACHE_DIR lives: the pidfile is an IPC
    rendezvous between the daemon and the `cockpit close`/`cockpit new` CLIs,
    and TMPDIR resolves differently per launch context (/var/folders/... from a
    login shell, /tmp under launchd), so the two would look in different
    places."""
    import importlib

    monkeypatch.delenv("COCKPIT_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "tmp"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    reloaded = importlib.reload(config_mod)
    try:
        assert (
            tmp_path / "home" / ".local" / "state" / "cockpit"
        ) == reloaded.COCKPIT_RUNTIME_DIR
    finally:
        monkeypatch.undo()
        importlib.reload(config_mod)


def test_ensure_state_dirs_creates_the_runtime_dir(tmp_path, monkeypatch):
    """`claim_pidfile` calls this before writing; without the mkdir a fresh
    install fails on a missing directory instead of starting."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COCKPIT_RUNTIME_DIR", str(tmp_path / "runtime"))
    reloaded = importlib.reload(config_mod)
    try:
        reloaded.ensure_state_dirs()
        assert (tmp_path / "runtime").is_dir()
    finally:
        monkeypatch.undo()
        importlib.reload(config_mod)


@pytest.mark.parametrize("sub", ["new", "close", "broadcast", "nudge", "diff", "seed"])
def test_commands_grant_only_their_own_subcommand_and_are_user_invoked(tmp_path, sub):
    """A bare `Bash` grant would let a model-invoked command run any shell;
    every template narrows to its subcommand and is typed by the user (or the
    daemon), never invoked by the model."""
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    head = (commands_dir / f"cockpit-{sub}.md").read_text().split("---")[1]
    assert f"allowed-tools: Bash(cockpit {sub}:*)\n" in head
    assert "disable-model-invocation: true" in head


@pytest.mark.covers("spawn.deny-tools~1")
def test_deny_tools_unions_global_and_repo_so_a_repo_cannot_reenable():
    cfg = {"deny_tools": ["mcp__slack", " "], "repos": []}
    repo = {"deny_tools": ["WebFetch", "mcp__slack"]}
    assert config_mod.deny_tools(cfg, repo) == ["mcp__slack", "WebFetch"]
    assert config_mod.deny_tools(cfg, None) == ["mcp__slack"]
    assert config_mod.deny_tools({}, {}) == []


@pytest.mark.covers("setup.cship-malformed~1")
def test_cship_statusline_left_alone_when_settings_is_malformed(tmp_path, monkeypatch):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    _make_bin_on_path(tmp_path, monkeypatch, "cship")
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text("{not json")
    cockpit_config.install_cship_statusline_if_configured(_STATUSLINE_CMD)
    assert (claude_dir / "settings.json").read_text() == "{not json"
    assert not list(claude_dir.glob("settings.json.bak.*"))


@pytest.mark.covers("setup.hooks-malformed~1")
def test_install_claude_hooks_backs_up_malformed_settings_before_rewriting(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text("{not json")
    config_mod.install_claude_hooks(settings)
    [backup] = tmp_path.glob("settings.json.bak.*")
    assert backup.read_text() == "{not json"
    assert set(json.loads(settings.read_text())["hooks"]) == set(
        config_mod._COCKPIT_HOOKS
    )


@pytest.mark.covers("setup.command-edited~1")
def test_install_claude_commands_backs_up_an_edited_command(tmp_path):
    commands_dir = tmp_path / "commands"
    config_mod.install_claude_commands(commands_dir)
    target = commands_dir / "cockpit-new.md"
    shipped = target.read_text()
    target.write_text("my local edit")
    config_mod.install_claude_commands(commands_dir)
    [backup] = commands_dir.glob("cockpit-new.md.bak.*")
    assert backup.read_text() == "my local edit"
    assert target.read_text() == shipped


@pytest.mark.covers("setup.repin-isolated~1")
def test_repin_failure_in_one_file_still_repins_the_other(
    tmp_path, monkeypatch, capsys
):
    cockpit_config = _setup_cockpit_config(
        tmp_path, monkeypatch, {"repos": [], "use_cship": True}
    )
    seen: list[str] = []

    def boom(_path):
        raise ValueError("bad toml")

    monkeypatch.setattr(cockpit_config, "_repin_starship_config", boom)
    monkeypatch.setattr(
        cockpit_config, "_repin_statusline", lambda p: seen.append(p.name)
    )
    cockpit_config.repin_interpreter_if_stale()
    assert "starship repin failed: bad toml" in capsys.readouterr().err
    assert seen == ["settings.json"]

    def boom2(_path):
        raise ValueError("bad json")

    monkeypatch.setattr(cockpit_config, "_repin_starship_config", lambda p: None)
    monkeypatch.setattr(cockpit_config, "_repin_statusline", boom2)
    cockpit_config.repin_interpreter_if_stale()
    assert "statusline repin failed: bad json" in capsys.readouterr().err
