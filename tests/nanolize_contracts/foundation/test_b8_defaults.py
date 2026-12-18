import json
import re

import pytest

import cockpit.lib.config as config_mod


def strip_comments(toml_body: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in toml_body.splitlines())


@pytest.fixture
def installed(tmp_path, monkeypatch):
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("HOME", str(tmp_path))
    path = config_mod.CONFIG_PATH
    before = path.read_text(encoding="utf-8") if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"repos": [], "use_cship": True}), encoding="utf-8")
    config_mod.reset_config_cache()
    config_mod.install_cship_default_config()
    config_mod.install_starship_default_config()
    yield xdg
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(before, encoding="utf-8")
    config_mod.reset_config_cache()


def cship(installed):
    return (installed / "cship.toml").read_text(encoding="utf-8")


def starship(installed):
    return config_mod.starship_user_config_path().read_text(encoding="utf-8")


def test_cship_toml_does_not_duplicate_cwd(installed):
    assert "current_dir" not in strip_comments(cship(installed))


def test_cship_toml_uses_lines_wrapper_schema(installed):
    body = cship(installed)
    assert "[cship]" in body
    assert "lines = " in body
    assert "$starship_prompt" in body


def test_starship_toml_declares_expected_pills(installed):
    body = starship(installed)
    for name in (
        "[custom.context]",
        "[custom.session_time]",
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
        assert name in body
    assert "[custom.commit_age]" not in body
    assert body.index("[custom.model]") < body.index("[custom.context]")
    ms = body.index("[custom.model]")
    assert "🤖" in body[ms : body.index("\n[custom.", ms + 1)]
    ts = body.index("[custom.ticket]")
    assert "◫" in body[ts : body.index("\n[custom.", ts + 1)]


def test_starship_toml_drops_time_pill(installed):
    body = strip_comments(starship(installed))
    assert "${time}" not in body
    assert "[time]" not in body


def test_starship_toml_pr_identity_on_line_two(installed):
    body = strip_comments(starship(installed))
    fmt_start = body.index('format = """')
    fmt_end = body.index('"""', fmt_start + 12)
    fmt = body[fmt_start:fmt_end]
    lines = [ln for ln in fmt.replace("\\\n", "").split("\n") if "${custom" in ln]
    assert len(lines) >= 2
    for token in (
        "${custom.ticket}",
        "${custom.pr_state}",
        "${custom.pr_num}",
        "${custom.pr_comments}",
        "${custom.pr_checks}",
        "${custom.pr_title}",
    ):
        assert token in lines[1]


def test_starship_toml_raises_command_timeout_above_starship_default(installed):
    body = strip_comments(starship(installed))
    match = re.search(r"^command_timeout\s*=\s*(\d+)", body, re.MULTILINE)
    assert match
    assert int(match.group(1)) >= 1000


def test_starship_toml_substitutes_placeholders(installed):
    body = starship(installed)
    assert "__COCKPIT_STARSHIP__" not in body
    assert "__COCKPIT_THEME__" not in body
    assert config_mod.STARSHIP_CMD in body
    assert f'palette = "{config_mod.resolve_theme()}"' in body


def test_starship_toml_declares_theme_palettes(installed):
    body = starship(installed)
    for pal in ("[palettes.dark]", "[palettes.light]"):
        assert pal in body
        block = body[body.index(pal) :]
        block = block[: block.index("\n[", 1)]
        assert "text_primary" in block
        assert "text_muted" in block
    for role in ("fg:text_primary", "fg:text_muted"):
        assert role in body
    assert "bold fg:172" in body
    assert "bold fg:91" in body
