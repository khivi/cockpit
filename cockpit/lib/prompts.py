from __future__ import annotations

import json
from collections.abc import Iterable
from typing import TYPE_CHECKING

from .config import prompt_prefix, review_command
from .templates import render

if TYPE_CHECKING:
    from .gh import PR
    from .git import Worktree


def shell_quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def split_prompt_prefix(prompt: str | None) -> tuple[str | None, str | None]:
    """Returns (initial, followup): a configured prefix is its own first turn, the body a second."""
    prefix = prompt_prefix()
    if prefix:
        return prefix, prompt or None
    return prompt, None


# Review sessions load only user settings so the PR tree's own hooks/permissions stay out.
REVIEW_CLAUDE_FLAGS = "--setting-sources user"
# Outranks user settings: keeps the PR's .mcp.json servers from auto-starting.
REVIEW_SETTINGS = {"enableAllProjectMcpServers": False}


def claude_command(
    prompt: str | None,
    *,
    print_mode: bool = False,
    strip_env: Iterable[str],
    deny: Iterable[str],
    review: bool = False,
    resume: bool = False,
) -> str:
    """The only place the agent binary is named; `resume` drops the prompt."""
    flag = " -p" if print_mode else ""
    if resume:
        flag += " --continue"
        prompt = None
    settings: dict = {}
    if review:
        flag += f" {REVIEW_CLAUDE_FLAGS}"
        settings.update(REVIEW_SETTINGS)
    rules = list(dict.fromkeys(deny))
    if rules:
        settings["permissions"] = {"deny": rules}
    if settings:
        flag += f" --settings {shell_quote(json.dumps(settings, separators=(',', ':')))}"
    names = sorted(set(strip_env))
    env = f"env {' '.join(f'-u {shell_quote(n)}' for n in names)} " if names else ""
    return f"{env}claude{flag}" + ("" if prompt is None else f" {shell_quote(prompt)}")


# display_issue -> (action template, whether the author-mode authority block follows)
_ISSUE_ACTIONS: dict[str | None, tuple[str, bool]] = {
    "comments": ("pr_action_comments", True),
    "changes-requested": ("pr_action_changes_requested", False),
    "ci": ("pr_action_ci", True),
    "conflicts": ("pr_action_conflicts", True),
    "approved": ("pr_action_approved", False),
    None: ("pr_action_clean", False),
}


def review_lead(command: str) -> str:
    return command or render("review_prose")


def build_pr_prompt(pr: PR) -> str:
    if not pr.mine:
        return render(
            "review",
            lead=review_lead(review_command()),
            context=(
                f"Reviewing PR #{pr.number} by @{pr.author} — {pr.title}"
                f"\nbranch: {pr.branch}"
                f"\n{pr.url}"
            ),
        )
    template, with_authority = _ISSUE_ACTIONS.get(pr.display_issue, _ISSUE_ACTIONS[None])
    return render(
        "pr",
        number=pr.number,
        title=pr.title,
        branch=pr.branch,
        author=pr.author,
        url=pr.url,
        action=render(template, number=pr.number, unaddressed=pr.unaddressed),
        authority=f"\n\n{render('pr_authority')}" if with_authority else "",
    )


def build_orphan_prompt(wt: Worktree) -> str:
    return render("orphan", short=wt.short, branch=wt.branch)
