"""The mod's JS-backed spec bullets, claimed through `claude plugin test`.

Each `cockpit/mod/hooks/*.test.ts` test is named `<bullet id>: ...`; the run
happens once and each pytest asserts its bullet's tests ran and passed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

MOD_DIR = Path(__file__).resolve().parent.parent / "cockpit" / "mod"
_RESULT_RE = re.compile(r"^\((pass|fail)\) (mod\.[a-z0-9-]+): ", re.MULTILINE)


@pytest.fixture(scope="module")
def results() -> dict[str, list[str]]:
    if shutil.which("claude") is None:
        if os.environ.get("CI"):
            pytest.fail(
                "claude is not on PATH; CI must install it to run the mod tests"
            )
        pytest.skip("claude is not on PATH")
    proc = subprocess.run(
        ["claude", "plugin", "test", str(MOD_DIR)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    out: dict[str, list[str]] = {}
    for verdict, bullet in _RESULT_RE.findall(proc.stdout + proc.stderr):
        out.setdefault(bullet, []).append(verdict)
    if not out:
        pytest.fail(
            f"claude plugin test reported no results:\n{proc.stdout}{proc.stderr}"
        )
    return out


def _assert_passed(results: dict[str, list[str]], bullet: str) -> None:
    verdicts = results.get(bullet)
    assert verdicts, f"no mod test is named {bullet}:"
    assert all(v == "pass" for v in verdicts), f"{bullet}: {verdicts}"


@pytest.mark.covers("mod.restamp~1")
def test_restamp(results):
    _assert_passed(results, "mod.restamp")


@pytest.mark.covers("mod.deliver-once~3")
def test_deliver_once(results):
    _assert_passed(results, "mod.deliver-once")


@pytest.mark.covers("mod.deliver-inflight~3")
def test_deliver_inflight(results):
    _assert_passed(results, "mod.deliver-inflight")


@pytest.mark.covers("mod.deliver-expiry~1")
def test_deliver_expiry(results):
    _assert_passed(results, "mod.deliver-expiry")


@pytest.mark.covers("mod.deliver-command~1")
def test_deliver_command(results):
    _assert_passed(results, "mod.deliver-command")


@pytest.mark.covers("mod.deliver-ask-expiry~1")
def test_deliver_ask_expiry(results):
    _assert_passed(results, "mod.deliver-ask-expiry")


@pytest.mark.covers("mod.deliver-submit~1")
def test_deliver_submit(results: dict[str, list[str]]) -> None:
    _assert_passed(results, "mod.deliver-submit")


@pytest.mark.covers("mod.commands~1")
def test_commands(results):
    _assert_passed(results, "mod.commands")


@pytest.mark.covers("mod.commands-broadcast~1")
def test_commands_broadcast(results):
    _assert_passed(results, "mod.commands-broadcast")


@pytest.mark.covers("mod.commands-turn~2")
def test_commands_turn(results):
    _assert_passed(results, "mod.commands-turn")


@pytest.mark.covers("mod.commands-clash~1")
def test_commands_clash(results):
    _assert_passed(results, "mod.commands-clash")


@pytest.mark.covers("mod.deliver-id~1")
def test_deliver_id(results):
    _assert_passed(results, "mod.deliver-id")


@pytest.mark.covers("mod.deliver-surface~1")
def test_deliver_surface(results):
    _assert_passed(results, "mod.deliver-surface")


@pytest.mark.covers("mod.deliver-seed~1")
def test_deliver_seed(results):
    _assert_passed(results, "mod.deliver-seed")


@pytest.mark.covers("mod.toast-transition~1")
def test_toast_transition(results):
    _assert_passed(results, "mod.toast-transition")


@pytest.mark.covers("mod.toast-first-poll~1")
def test_toast_first_poll(results):
    _assert_passed(results, "mod.toast-first-poll")


@pytest.mark.covers("mod.toast-off~1")
def test_toast_off(results):
    _assert_passed(results, "mod.toast-off")
