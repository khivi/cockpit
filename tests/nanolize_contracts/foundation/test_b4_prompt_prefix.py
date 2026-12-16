import json

from cockpit.lib import config
from cockpit.lib.prompts import split_prompt_prefix


def set_prefix(value):
    config.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.CONFIG_PATH.write_text(
        json.dumps({"skills": {"session": value}}), encoding="utf-8"
    )
    config.reset_config_cache()


def test_split_prefix_and_body_two_sends(cockpit_repo):
    set_prefix("/session-coordination")
    assert split_prompt_prefix("do the task") == ("/session-coordination", "do the task")


def test_split_prefix_only(cockpit_repo):
    set_prefix("/session-coordination")
    assert split_prompt_prefix(None) == ("/session-coordination", None)


def test_split_prefix_never_embeds_body(cockpit_repo):
    set_prefix("/session-coordination")
    initial, _ = split_prompt_prefix("the task body")
    assert "the task body" not in initial
    assert initial == "/session-coordination"
