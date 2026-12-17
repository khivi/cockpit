"""split_prompt_prefix with a real config file under a temporary COCKPIT_HOME."""

from __future__ import annotations

import json
import os
import tempfile

TMP_HOME = tempfile.mkdtemp(prefix="b10_cockpit_")
os.environ["COCKPIT_HOME"] = TMP_HOME

import pytest  # noqa: E402

from cockpit.lib import config  # noqa: E402
from cockpit.lib.prompts import split_prompt_prefix  # noqa: E402


@pytest.fixture
def prefix():
    path = config.CONFIG_PATH
    before = path.read_text(encoding="utf-8") if path.exists() else None

    def set_prefix(value):
        config.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        config.CONFIG_PATH.write_text(
            json.dumps({"repos": [], "skills": {"session": value}}), encoding="utf-8"
        )
        config.reset_config_cache()

    set_prefix("")
    yield set_prefix
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_text(before, encoding="utf-8")
    config.reset_config_cache()


def test_split_no_prefix_body_only(prefix):
    assert split_prompt_prefix("do the task") == ("do the task", None)


def test_split_no_prefix_no_body(prefix):
    assert split_prompt_prefix(None) == (None, None)


def test_split_prefix_and_body_two_sends(prefix):
    prefix("/session-coordination")
    assert split_prompt_prefix("do the task") == (
        "/session-coordination",
        "do the task",
    )


def test_split_prefix_only(prefix):
    prefix("/session-coordination")
    assert split_prompt_prefix(None) == ("/session-coordination", None)


def test_split_prefix_never_embeds_body(prefix):
    prefix("/session-coordination")
    initial, _ = split_prompt_prefix("the task body")
    assert initial is not None
    assert "the task body" not in initial
