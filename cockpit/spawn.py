"""Create worktree (sibling of main repo) + spawn cmux workspace with claude pre-running.

Usage:
  spawn.py <branch|PR|github-url>                       # positional (auto-detected)
  spawn.py --branch <branch>                            # explicit branch
  spawn.py --pr <num>                                   # explicit PR (fetch pull/N/head)
  spawn.py --name <short>  (--repo <n> | --cwd <path>)  # new branch (--repo) or workspace at path (--cwd)
  spawn.py --skill <name>  (--repo <n> | --cwd <path>)  # spawn workspace running a skill
  spawn.py --cwd <path>                                 # arbitrary dir (no repo, no branch)
  spawn.py                                              # bare: register cwd's git repo (use_worktree:false) + in-place workspace

Sources are strictly mutex: pick exactly one of
  {positional, --branch, --pr, --name, --skill} — or --cwd alone, or nothing
  (bare: in-place workspace on the cwd repo, see below).

--name and --skill require an explicit location: --repo <n> or --cwd <path>.
  --name <s> --repo R  → new branch <prefix><s> in R, workspace short = s
  --name <s> --cwd P   → workspace at P (no branch), short = s
  --skill K  --repo R  → resolve skill (global first, repo fallback); cwd = R
  --skill K  --cwd P   → resolve skill (global only); cwd = P

--repo overrides cwd-based repo discovery for positional/--branch/--pr too.
--cwd may not combine with positional/--branch/--pr (those need a repo).

Optional:
  -- <text...>            Trailing text after `--` is appended to claude's
                          first-message prompt. Useful for adding extra
                          instructions to the auto-generated plan/skill/Linear
                          prompts (e.g. `spawn.py PE-1234 -- focus on the
                          retry loop in fetch_pr`).

Positional detection:
  1. GitHub PR URL (https://<host>/.../pull/N)      → PR mode (github.com or GHE)
  2. GitHub Actions run URL                          → actions mode
  3. Slack message/thread permalink                  → slack mode (codename branch)
  4. #-prefixed PR number (#N)                       → PR mode
                                                       (bare N is a branch — see below)
  5. Linear ID ([A-Z]{2,6}-\\d+, case-insensitive)   → linear mode
  6. Local branch (refs/heads/<branch> exists)           → checkout
  7. Remote branch (ls-remote origin <branch> matches)   → fetch + checkout
  8. New branch (neither local nor remote)               → create from default_base

  Slack mode synthesizes a deterministic codename branch `<branch_prefix><adj>-<noun>`
  (e.g. `khivi/cosmic-otter`) from the thread's stable identity, then — with
  `use_slack: true` and the Slack MCP detected — seeds a prompt instructing
  Claude to read the thread via the Slack MCP and rename the branch + workspace
  to append a topic slug. The thread URL is always seeded as context regardless
  of `use_slack`.

  After branch resolution (steps 4-6), gh is queried for an open PR on
  the head ref; if found, the PR info is printed and the plan-only prompt
  is auto-generated. Trailing `-- <text>` is appended to whatever prompt
  was selected.

  Plan-only is seeded only when there is something to study first: a PR, a
  Linear ticket, inherited `--context`, or an explicit `-- <text>` task. A
  blank worktree (`--name <name> --repo <repo>` / a bare new branch with no
  open PR and none of the above) is ready to work on and gets NO seeded
  prompt — any configured `prompt_prefix` still rides via `claude_command`,
  and the user states the task in the live session.

  Linear mode creates a fresh branch `<branch_prefix><id-lower>` (e.g.
  `khivi/pe-1234`). Under `tickets: linear` cockpit seeds a plan-only
  prompt that instructs Claude to fetch the ticket via the Linear MCP and
  rename the branch + workspace to include the ticket title slug — always,
  with no `claude mcp list` pre-flight (that probe reported a live
  claude.ai-managed connector absent; the prompt's own retry-then-STOP
  step handles one that is genuinely missing). Under any other provider
  the workspace starts with the generic plan prompt.

  Under a linear provider and no `--repo`, cockpit also routes the spawn
  to the repo whose `tickets.keys` list contains the Linear key prefix
  (e.g. `PE-1234` → the repo declaring `tickets: {keys: ["PE"]}`).
  A unique match wins; zero matches falls back to cwd discovery; multiple
  matches print a note and also fall back. `--repo <name>` always wins.

  GitHub-issue mode (`tickets: github`) creates a fresh branch `issue-<N>`
  from an issue URL or the `i#N` / `gh#N` shorthand, then seeds a plan-only
  prompt instructing Claude to read the issue via `gh issue view` and rename
  the branch + workspace to include the issue title slug. The issue URL's
  `owner/repo` routes to the matching configured repo.

Behaviour:
  - For positional/--branch/--pr without --repo: walk up from cwd to match a
    registered repo in ~/.config/cockpit/config.json; an unmatched repo errors
    (pass --repo, or run bare `cockpit new` to register it). --repo <n> bypasses
    discovery.
  - Bare (no source, no --cwd, no --repo): `register_cwd(use_worktree=False)`
    appends the cwd's git repo to config.json (marked `use_worktree: false`, so
    the daemon never auto-spawns worktrees for it) and opens an in-place workspace on the
    current branch — no worktree. Errors (exit 1) if cwd is not a git repo.
  - Worktree path: dirname(repo)/<name>, with -2/-3/... on collision.
  - --cwd <path> must exist (errors if not).
  - Idempotent: existing worktree+workspace for the branch -> attach, don't error.
    An already-registered repo is reused as-is by the bare path (not re-flagged).

Exit codes:
  0 = ok (created or attached)
  1 = usage / config error (incl. bare run outside a git repo)
  2 = worktree resolution failed (no managed repo for the source)
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shlex
import sys
from pathlib import Path
from typing import cast

from cockpit.lib import action_log, spawn_results
from cockpit.lib.cmux import (
    CmuxUnavailable,
    deliver_followup,
    require_workspace_binary,
    set_session_color,
    spawn_workspace,
    workspace_cwds,
    workspace_names,
)
from cockpit.lib.codename import codename
from cockpit.lib.config import (
    actions_command,
    auto_prompt,
    credential_env_names,
    deny_tools,
    discover_repo,
    find_repo_by_name,
    find_repo_by_nwo,
    github_start_label,
    load_config,
    plan_command,
    repo_tickets,
    ticket_mcp_server,
)
from cockpit.lib.config import use_slack as cfg_use_slack
from cockpit.lib.daemon_signal import kick_running
from cockpit.lib.gh import (
    fetch_pr_info,
    fetch_run_info,
    head_is_foreign,
    pr_for_branch,
    repo_nwo,
    resolve_pr_branch,
    self_user_for_host,
)
from cockpit.lib.git import (
    branch_exists,
    branch_label,
    collision_free,
    create_new_branch_worktree,
    create_worktree,
    current_branch,
    exclude_plan_file,
    main_worktree_path,
    origin_host,
    slugify,
    tag_workspace_name,
    url_host,
    worktree_for_branch,
)
from cockpit.lib.github_issues import (
    GITHUB_ISSUE_SHORTHAND_RE,
    add_label,
)
from cockpit.lib.hidden import is_hidden, load_hidden, toggle_hidden
from cockpit.lib.jira import JIRA_ISSUE_URL_RE
from cockpit.lib.linear import LINEAR_ISSUE_URL_RE, LINEAR_RE_CI
from cockpit.lib.prompts import claude_command, review_lead, split_prompt_prefix
from cockpit.lib.registry import register_cwd
from cockpit.lib.slack import slack_seed
from cockpit.lib.spawn_results import SPAWN_RESULT_ENV
from cockpit.lib.templates import render
from cockpit.lib.tickets import (
    _narrow_candidates,
    detect_source,
    provider_for,
    ticket_repo_candidates,
)
from cockpit.lib.trello import trello_seed


def _die(msg: str, code: int = 1) -> int:
    print(f"ERROR: {msg}", file=sys.stderr)
    return code


def _narrow_candidates(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Paid second stage, run only on an ambiguous set; the TUI picker shares the result."""
    if (
        len(candidates) > 1
        and (provider := provider_for(cfg, candidates[0])) is not None
    ):
        return provider.narrow_repos(ref, candidates, cfg)
    return candidates


def _route_by_ticket(ref: str, candidates: list[dict], cfg: dict) -> str | None:
    candidates = _narrow_candidates(ref, candidates, cfg)
    if len(candidates) == 1:
        return str(candidates[0]["name"])
    if len(candidates) > 1:
        names = ", ".join(c["name"] for c in candidates)
        print(
            f"note: ticket {ref!r} matches multiple repos ({names}); falling back "
            f"to cwd-based discovery. Set the per-repo routing discriminator "
            f"(Linear `tickets.project`, Trello `tickets.board` — or "
            f"`tickets.label` where repos share a board), or pass "
            f"--repo <name>, to disambiguate.",
            file=sys.stderr,
        )
    return None


def ticket_repo_candidates(mode: str, value: str, cfg: dict) -> list[dict]:
    """Free, offline first stage. Trello: opting in means declaring `tickets.board`.
    Linear/Jira: gated on a provider on the candidates (a global-only check misses org/repo blocks)."""
    if mode == "trello":
        return [r for r in cfg.get("repos", []) if trello_boards(cfg, r)]
    if mode == "linear":
        cands = find_repos_by_ticket_key(value)
        if any(provider_for(cfg, r) is not None for r in cands):
            return cands
    return []


def route_ticket_repos(source: str) -> list[str]:
    """Every repo name a ticket could route to, with no cwd fallback; may do a network round-trip."""
    cfg = load_config()
    mode, value, _ = detect_source(source)
    cands = _narrow_candidates(value, ticket_repo_candidates(mode, value, cfg), cfg)
    return [str(c["name"]) for c in cands if c.get("name")]


def _repo_names() -> list[str]:
    return [r.get("name", "") for r in load_config().get("repos", []) if r.get("name")]


def _format_configured_repos(names: list[str]) -> str:
    if not names:
        return ""
    more = f" (+{len(names) - 10} more)" if len(names) > 10 else ""
    return f"{', '.join(names[:10])}{more}"


def _unknown_repo_msg(name: str) -> str:
    listed = _format_configured_repos(_repo_names())
    if listed:
        return (
            f"--repo {name!r}: no configured repo with that name. Configured: {listed}."
        )
    return (
        f"--repo {name!r}: no configured repo with that name, and no repos "
        f"are configured. Run `cockpit new` from inside a "
        f"git repo to auto-register."
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit new",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("positional", nargs="?", metavar="branch|PR|url")
    for flag in ("--branch", "--cwd", "--name", "--pr"):
        p.add_argument(flag)
    p.add_argument(
        "--repo", help="target a configured repo by name (skips cwd-based discovery)"
    )
    p.add_argument(
        "--skill",
        help="spawn workspace running a global or repo skill (no worktree, no branch)",
    )
    p.add_argument(
        "--review",
        action="store_true",
        help="seed the worktree's first turn with a review slash command "
        "instead of the plan-only prompt (used by the daemon's per-repo "
        "`review_prs`)",
    )
    p.add_argument(
        "--review-command",
        default="",
        help="the review slash command seeded under --review (default unset — "
        "cockpit's own review prose); the daemon passes the per-repo "
        "`review_command`, e.g. `/pr-review`",
    )
    p.add_argument(
        "--no-prompt",
        action="store_true",
        help="start Claude at an empty prompt instead of the plan-only one "
        "(what `auto_prompt: false` does for every session)",
    )
    p.add_argument(
        "--context",
        nargs="?",
        const="",
        help="what the new workspace needs from the calling session, injected "
        "into the seeded first-turn prompt under a 'Caller session context' "
        "heading. Bare `--context` means 'select that yourself' — only the "
        "calling agent can, so `/cockpit-new` expands it to `--context <text>` "
        "before invoking the CLI; reaching the CLI bare is an error.",
    )
    p.add_argument(
        "--report-back",
        action="store_true",
        help="hand-off: tell the new session to send its result to the calling "
        "workspace with `cockpit broadcast --worktree`. Needs a task (--context "
        "or `-- <text>`) and must run inside a workspace.",
    )
    return p


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = build_parser()
    raw = sys.argv[1:] if argv is None else argv
    addendum = None
    if "--" in raw:
        idx = raw.index("--")
        raw, addendum = raw[:idx], " ".join(raw[idx + 1 :]).strip() or None
    args = p.parse_args(raw)
    if args.context == "":
        p.error(
            "--context with no text: run /cockpit-new (which writes the session "
            "summary for you), or pass the summary yourself: --context '<text>'"
        )
    args.claude_addendum = addendum
    if args.report_back and not (args.context or addendum):
        p.error("--report-back needs a task to report on: --context or -- <text>")
    return args


def _caller_workspace_cwd() -> Path | None:
    """The cwd cmux reports for the workspace this process runs in, or None
    outside one. Not `os.getcwd()`: the calling session may have `cd`'d away,
    and `broadcast --worktree` matches the workspace's own cwd exactly."""
    if not os.environ.get("CMUX_WORKSPACE_ID"):
        return None
    try:
        everyone = workspace_cwds(include_self=True)
        others = workspace_cwds()
    except CmuxUnavailable:
        return None
    mine = sorted(set(everyone) - set(others))
    return everyone[mine[0]] if mine else None


def _report_back_section(host: Path) -> str:
    quoted = shlex.quote(str(host))
    return (
        "## Reporting back\n\n"
        f"The session in `{host}` handed you this task. When it is done, or "
        "blocked on a decision only that session can make, send it one short "
        "summary:\n\n"
        f"`cockpit broadcast --worktree {quoted} '<summary>'`"
    )


# Any host: the `/pull/N`, `/issues/N` and `/actions/runs/N` path is the GitHub
# signature, so GHE URLs classify like github.com ones. Non-capturing.
_GITHUB_URL_PREFIX = r"https?://[^/\s]+"
# Spawn-only: `github_issues.GITHUB_ISSUE_URL_RE` stays github.com-only, since
# its `issue_url` builds github.com links.
_ISSUE_URL_RE = re.compile(
    rf"{_GITHUB_URL_PREFIX}/([\w.-]+/[\w.-]+)/issues/(\d+)", re.IGNORECASE
)


def detect_source(value: str) -> tuple[str, str, str | None]:
    """`(mode, resolved_value, nwo_hint)`. `#N` is a PR, bare N a branch, `i#N`/`gh#N` an issue;
    Linear and Jira keys share `linear` mode (the repo's provider picks the prompt)."""
    if m := re.match(rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/pull/(\d+)", value):
        return "pr", m.group(2), m.group(1)
    if m := _ISSUE_URL_RE.fullmatch(value):
        return "gh-issue", m.group(2), m.group(1)
    m = re.match(
        rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/actions/runs/(\d+)"
        r"(?:/attempts/\d+)?(?:/job/(\d+))?",
        value,
    )
    if m:
        run_id, job_id = m.group(2), m.group(3)
        return "actions", f"{run_id}:{job_id}" if job_id else run_id, m.group(1)
    if SLACK_URL_RE.match(value):
        return "slack", value, None
    if TRELLO_CARD_URL_RE.match(value):
        return "trello", value, None
    if m := LINEAR_ISSUE_URL_RE.match(value) or JIRA_ISSUE_URL_RE.match(value):
        return "linear", m.group(1).upper(), None
    if m := GITHUB_ISSUE_SHORTHAND_RE.fullmatch(value):
        return "gh-issue", m.group(1), None
    if re.fullmatch(r"#\d+", value):
        return "pr", value.lstrip("#"), None
    if LINEAR_RE_CI.fullmatch(value):
        return "linear", value.upper(), None
    return "branch", value, None


def _pr_author(pr_info: dict) -> str:
    # `gh` sends `author: null` for a deleted account.
    return str((pr_info.get("author") or {}).get("login", "unknown"))


def _foreign_tree(wt: Path) -> bool:
    """For `--cwd`/`--skill`: a non-git dir or detached head has no PR to be foreign."""
    branch = current_branch(wt)
    return bool(branch) and head_is_foreign(
        branch, wt, self_user_for_host(origin_host(wt))
    )


def _untrusted_head(pr_info: dict | None, me: str) -> bool:
    """Untrusted: the head's project `.claude/` settings and hooks must not load. Fails closed,
    since a wrong "mine" would run the head's hooks with the user's credentials."""
    return pr_info is not None and (
        not me or _pr_author(pr_info).casefold() != me.casefold()
    )


def _pr_fields(pr_info: dict) -> tuple[str, int, str]:
    number = pr_info["number"]
    return _pr_author(pr_info), number, pr_info.get("title") or f"PR #{number}"


def _scenario_prompt(name: str, **fields: object) -> str:
    return render(name, plan_tail=render("plan_tail"), **fields)


def _linear_prompt(branch: str, identifier: str) -> str:
    return _scenario_prompt("linear", branch=branch, identifier=identifier)


def _jira_prompt(branch: str, identifier: str) -> str:
    return _scenario_prompt("jira", branch=branch, identifier=identifier)


def _issue_ref(number: str, nwo: str | None) -> str:
    return f"{nwo}#{number}" if nwo else f"#{number}"


def _github_issue_prompt(branch: str, number: str, nwo: str | None) -> str:
    view_cmd = (
        f"gh issue view {number} --repo {nwo}" if nwo else f"gh issue view {number}"
    )
    return _scenario_prompt(
        "github_issue",
        branch=branch,
        issue_ref=_issue_ref(number, nwo),
        view_cmd=view_cmd,
    )


def _slack_prompt(branch: str, url: str, *, mcp_fetch: bool) -> str:
    return _scenario_prompt(
        "slack_fetch" if mcp_fetch else "slack_context", branch=branch, url=url
    )


def _trello_prompt(branch: str, url: str) -> str:
    return _scenario_prompt("trello", branch=branch, url=url)


# (detect_source mode, repo's ticket provider) -> prompt; a missing pair falls back to plan-only.
_TICKET_PROMPTS = {
    ("trello", "trello"): lambda branch, value, nwo: _trello_prompt(branch, value),
    ("gh-issue", "github"): _github_issue_prompt,
    ("linear", "linear"): lambda branch, value, nwo: _linear_prompt(branch, value),
    ("linear", "jira"): lambda branch, value, nwo: _jira_prompt(branch, value),
}


def _repo_entry_or_none(repo_name: str | None) -> dict | None:
    return find_repo_by_name(repo_name) if repo_name else discover_repo()


def _unhide_spawn_target(wt: Path | None) -> None:
    """A parked repo is skipped by the daemon, so spawning into one ends the park."""
    if wt is None or not load_hidden():
        return
    repo_root = main_worktree_path(wt)
    if repo_root is not None and is_hidden(repo_root):
        toggle_hidden(repo_root)
        print(f"note: un-hid parked repo {repo_root}")


def select_repo(repo_name: str | None) -> dict:
    if repo_name:
        if (repo_cfg := find_repo_by_name(repo_name)) is None:
            raise ValueError(_unknown_repo_msg(repo_name))
        return repo_cfg
    if (repo_cfg := discover_repo()) is None:
        listed = _format_configured_repos(_repo_names())
        hint = f" Configured repos: {listed}." if listed else ""
        raise ValueError(
            "cannot determine repo from cwd; pass --repo <name> or run from "
            "inside a managed repo (register first with `cockpit add`)." + hint
        )
    return repo_cfg


def _bump_until_free(repo: Path, branch: str) -> str:
    def taken(b: str) -> bool:
        return bool(branch_exists(repo, b) or worktree_for_branch(repo, b))

    cand, i = branch, 1
    while taken(cand):
        i += 1
        cand = f"{branch}-{i}"
    return cand


def resolve_worktree(
    branch: str | None,
    pr_num: str | None,
    repo_name: str | None,
    *,
    from_name: bool = False,
) -> tuple[Path, str, bool]:
    repo_cfg = select_repo(repo_name)
    repo = Path(repo_cfg["path"]).expanduser().resolve()
    branch_prefix = repo_cfg.get("branch_prefix", "")
    base = repo_cfg.get("default_base", "main")
    exclude_plan_file(repo)

    if pr_num and not branch:
        branch = resolve_pr_branch(pr_num, repo_dir=repo)
    if not branch:
        raise ValueError("need <branch> or --pr <num>")

    def fresh_path(b: str) -> Path:
        return collision_free(repo.parent / slugify(b.rsplit("/", 1)[-1]))

    if from_name:
        if branch_prefix and "/" not in branch:
            branch = f"{branch_prefix}{branch}"
        requested, branch = branch, _bump_until_free(repo, branch)
        if branch != requested:
            print(
                f"note: branch bumped to {branch} (requested name collided)",
                file=sys.stderr,
            )
        wt = fresh_path(branch)
        return wt, create_new_branch_worktree(repo, branch, wt, base=base), False

    existing = worktree_for_branch(repo, branch)
    if existing is None and branch_prefix and "/" not in branch:
        existing = worktree_for_branch(repo, f"{branch_prefix}{branch}")
        if existing is not None:
            branch = f"{branch_prefix}{branch}"
    if existing is not None:
        return existing, branch, True

    wt = fresh_path(branch)
    branch = create_worktree(
        repo, branch, wt, base=base, pr_num=pr_num, branch_prefix=branch_prefix
    )
    return wt, branch, False


def resolve_skill(name: str, repo_name: str | None) -> tuple[Path, str]:
    """Global skill wins over the repo's; an explicit --repo still sets the cwd."""
    rel = Path(".claude") / "skills" / name / "skill.md"
    repo_path: Path | None = None
    if repo_name:
        if (repo_cfg := find_repo_by_name(repo_name)) is None:
            raise ValueError(_unknown_repo_msg(repo_name))
        repo_path = Path(repo_cfg["path"]).expanduser().resolve()
    home = Path.home()
    if (home / rel).exists():
        return repo_path or home, f"/{name}"
    if repo_path and (repo_path / rel).exists():
        return repo_path, f"/{name}"
    raise ValueError(
        f"--skill {name!r}: not found in ~/.claude/skills/ or preferred repo"
    )


def _tickets_block(repo_entry: dict | None) -> str:
    """Frozen at spawn time; names no credential (auto-spawns strip them) and is empty
    for `tickets: none` or an undetermined repo."""
    if repo_entry is None:
        return ""
    cfg = load_config()
    provider = provider_for(cfg, repo_entry)
    if provider is None:
        return ""
    scopes = provider.inbox_scopes(cfg, repo_entry)
    scope = f" (scope: {', '.join(scopes)})" if scopes else ""
    server = ticket_mcp_server(cfg, repo_entry)
    via = (
        f"the `{server}` MCP server" if server else f"the {provider.name} MCP connector"
    )
    return (
        f"\n\n**Tickets**: this repo tracks work in {provider.name}{scope}. "
        f"Use {via} for any ticket you read or file, rather than guessing a "
        f"destination. `cockpit config tickets` re-reads this."
    )


def _plan_only_prompt(
    branch: str,
    pr_info: dict | None = None,
    command: str = "",
    source: str | None = None,
    repo_entry: dict | None = None,
) -> str:
    """With `command` set it leads the first turn, still followed by the shared plan_tail gate."""
    source_block = ""
    if pr_info:
        author, number, title = _pr_fields(pr_info)
        source_block = (
            f"\n\n**Source**: PR #{number} by @{author}"
            f"\n**Task**: {title}"
            f"\n\n**Context**: {pr_info.get('url', '')}"
        )
    if source:
        source_block += f"\n\n**Source**: {source}"
    tickets = _tickets_block(repo_entry)
    if command:
        return _scenario_prompt(
            "command_seed",
            command=command,
            context=f"branch: {branch}" + source_block + tickets,
        )
    return render(
        "plan_only", branch=branch, source_block=source_block, tickets_block=tickets
    )


def _review_prompt(branch: str, pr_info: dict | None = None, command: str = "") -> str:
    if pr_info:
        author, number, title = _pr_fields(pr_info)
        context = (
            f"Reviewing PR #{number} by @{author} — {title}"
            f"\nbranch: {branch}"
            f"\n{pr_info.get('url', '')}"
        )
    else:
        context = f"Reviewing the open PR on branch `{branch}`."
    return render("review", lead=review_lead(command), context=context)


def _job_name(run_info: dict, job_id: str | None) -> str | None:
    for j in run_info.get("jobs") or []:
        if job_id and str(j.get("databaseId")) == job_id:
            return cast("str | None", j.get("name"))
    return None


def _actions_short_name(run_info: dict, job_id: str | None) -> str:
    """Job name, else workflow+title, else workflow+sha, else workflow+run id."""
    workflow = run_info.get("workflowName") or "ci"
    if job_id and (jname := _job_name(run_info, job_id)):
        return slugify(f"ci-{jname}") or f"ci-job-{job_id}"
    title = (run_info.get("displayTitle") or "").strip()
    if title and (slug := slugify(f"ci-{workflow}-{title}")):
        return slug
    sha = (run_info.get("headSha") or "")[:7]
    if sha and (slug := slugify(f"ci-{workflow}-{sha}")):
        return slug
    run_id = run_info.get("databaseId") or "run"
    return slugify(f"ci-{workflow}-{run_id}") or f"ci-run-{run_id}"


def _actions_prompt(
    branch: str,
    run_info: dict,
    job_id: str | None,
    pr_info: dict | None = None,
    command: str = "",
) -> str:
    run_id = str(run_info.get("databaseId") or "")
    workflow = run_info.get("workflowName") or "workflow"
    run_url = run_info.get("url") or ""
    if job_id:
        source = f"Actions job `{_job_name(run_info, job_id) or job_id}` in run `{workflow}` #{run_id}"
        log_cmd = f"gh run view {run_id} --log-failed --job {job_id}"
    else:
        source = f"Actions run `{workflow}` #{run_id}"
        log_cmd = f"gh run view {run_id} --log-failed"
    pr_text = (
        f"#{pr_info['number']} by @{_pr_author(pr_info)} — "
        f"{pr_info.get('title', '')} ({pr_info.get('url', '')})"
        if pr_info
        else ""
    )
    if command:
        lines = [f"Run: {source}", f"Run URL: {run_url}"]
        if job_id:
            lines.append(f"Job ID: {job_id}")
        if pr_info:
            lines.append(f"Linked PR: {pr_text}")
        return _scenario_prompt(
            "command_seed", command=command, context="\n".join(lines)
        )
    return _scenario_prompt(
        "actions",
        branch=branch,
        source=source,
        conclusion=run_info.get("conclusion") or run_info.get("status") or "unknown",
        head_branch=run_info.get("headBranch") or "",
        run_url=run_url,
        related_pr_block=f"\n**Related PR**: {pr_text}" if pr_info else "",
        log_cmd=log_cmd,
    )


class _StderrTail:
    """Tees stderr and remembers the last meaningful line, for the result marker."""

    def __init__(self, real: object) -> None:
        self._real = real
        self.lines: list[str] = []

    def write(self, s: str) -> int:
        self.lines += [ln.strip() for ln in s.splitlines() if ln.strip()]
        return self._real.write(s)  # type: ignore[attr-defined, no-any-return]

    def __getattr__(self, name: str) -> object:
        return getattr(self._real, name)

    def error(self) -> str:
        for ln in reversed(self.lines):
            if ln.startswith("ERROR:"):
                return ln.removeprefix("ERROR:").strip()
        return self.lines[-1] if self.lines else ""


def _result_repo_key(repo_name: str | None) -> str | None:
    """The repo's nwo (key of NudgePref and the PR cache), else its config name."""
    entry = _repo_entry_or_none(repo_name)
    try:
        owner, name = repo_nwo(
            Path(entry["path"]).expanduser() if entry else Path.cwd()
        )
        return f"{owner}/{name}"
    except (RuntimeError, OSError, KeyError, ValueError):
        return repo_name


def main(argv: list[str] | None = None) -> int:
    """For `--pr` (the daemon's background spawn) a failure leaves a result marker, a success clears it.
    Under `SPAWN_RESULT_ENV` a failure also writes its error line to that file."""
    args = parse_args(argv)
    result_file = os.environ.get(SPAWN_RESULT_ENV)
    if not args.pr and not result_file:
        return _run(args)
    tail = _StderrTail(sys.stderr)
    real_stderr, sys.stderr = sys.stderr, tail
    rc, error = 1, ""
    try:
        rc = _run(args)
    except SystemExit as e:
        rc = 0 if e.code is None else e.code if isinstance(e.code, int) else 1
        raise
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
        raise
    finally:
        sys.stderr = real_stderr
        error = error or tail.error()
        if args.pr:
            _record_result(args, rc, error)
        if result_file and rc != 0:
            _write_result_file(result_file, error)
    return rc


def _write_result_file(path: str, error: str) -> None:
    """The failure line for the TUI that launched this spawn (`SPAWN_RESULT_ENV`).
    Fails open: the real exit code must survive an unwritable file."""
    with contextlib.suppress(OSError):
        Path(path).write_text(error)


def _record_result(args: argparse.Namespace, rc: int, error: str) -> None:
    try:
        repo = _result_repo_key(args.repo)
        pr = int(args.pr)
    except (TypeError, ValueError):
        return
    if not repo:
        return
    if rc == 0:
        spawn_results.clear(repo, pr)
        return
    spawn_results.record_failure(repo, pr, rc, error)
    action_log.record(
        "spawn-failed",
        actor="cli",
        detail={"pr": pr, "repo": repo, "rc": rc, "error": error},
    )


def _route_repo(args: argparse.Namespace, mode: str, value: str) -> None:
    if not args.repo:
        cfg = load_config()
        args.repo = (
            _route_by_ticket(value, ticket_repo_candidates(mode, value, cfg), cfg)
            or args.repo
        )


def _run(args: argparse.Namespace) -> int:
    if args.repo is not None and find_repo_by_name(args.repo) is None:
        return _die(_unknown_repo_msg(args.repo))
    report_to = _caller_workspace_cwd() if args.report_back else None
    if args.report_back and report_to is None:
        return _die("--report-back: not running inside a cmux workspace")

    cwd = args.cwd
    chosen = [
        n
        for n, v in [
            ("positional", args.positional),
            ("--branch", args.branch),
            ("--pr", args.pr),
            ("--name", args.name),
            ("--skill", args.skill),
        ]
        if v
    ]
    if len(chosen) > 1:
        return _die(
            "at most one of positional, --branch, --pr, --name, --skill "
            f"may be given (got: {', '.join(chosen)})"
        )
    # Bare: register the cwd repo (use_worktree: false) and flow through the --cwd path.
    if not chosen and not cwd and not args.repo:
        try:
            cwd = register_cwd(use_worktree=False)["path"]
        except RuntimeError as e:
            return _die(
                f"{e}. Bare `cockpit new` registers the current git repo for an "
                "in-place (no-worktree) workspace; for an arbitrary directory "
                "use `cockpit new --cwd <path>` instead."
            )
    if not chosen and not cwd:
        return _die(
            "one of positional, --branch, --pr, --name, --skill, or --cwd is required"
        )
    if cwd and (args.positional or args.branch or args.pr):
        return _die(
            "--cwd cannot combine with positional/--branch/--pr "
            "(those resolve a repo; use --repo to target one)"
        )
    if (args.name or args.skill) and not (args.repo or cwd):
        return _die("--name and --skill require --repo <name> or --cwd <path>")
    if args.review and (args.skill or (cwd and not chosen)):
        return _die(
            "--review needs a PR or branch source (positional/--branch/--pr); "
            "it cannot combine with --skill or a bare --cwd"
        )
    if args.no_prompt and (args.review or args.skill):
        return _die("--no-prompt cannot combine with --review or --skill")
    if cwd and not Path(cwd).expanduser().resolve().exists():
        return _die(f"--cwd {cwd!r}: path does not exist")

    branch, pr_num, short, skill = args.branch, args.pr, args.name, args.skill
    from_name = False
    is_ticket = False  # any ticket/thread source: always worth a plan-only prompt
    gh_issue_value: str | None = None
    prompt: str | None = None
    ticket_source: tuple[str, str, str | None] | None = None
    ticket_ref: str | None = None
    actions_run_info: dict | None = None
    actions_job_id: str | None = None
    actions_head_branch: str | None = None

    if args.positional:
        mode, value, nwo_hint = detect_source(args.positional)
        if mode == "pr":
            pr_num = value
        elif mode == "actions":
            run_id, _, job_id = value.partition(":")
            actions_job_id = job_id or None
            try:
                actions_run_info = fetch_run_info(
                    run_id, nwo=nwo_hint, host=url_host(args.positional)
                )
            except RuntimeError as e:
                return _die(str(e))
            actions_head_branch = actions_run_info.get("headBranch") or ""
            if not actions_head_branch:
                return _die(
                    f"Actions run {run_id} has no headBranch — cannot resolve a worktree"
                )
            # A fresh branch: reusing headBranch could attach to the main checkout.
            branch = _actions_short_name(actions_run_info, actions_job_id)
            from_name = True
        elif mode == "slack":
            branch = codename(slack_seed(value))
            from_name = is_ticket = True
            prompt = _slack_prompt(branch, value, mcp_fetch=cfg_use_slack())
        elif mode == "trello":
            branch = codename(trello_seed(value))
            from_name = is_ticket = True
            ticket_source = (mode, value, None)
            _route_repo(args, mode, value)
        elif mode == "gh-issue":
            branch = f"issue-{value}"
            from_name = is_ticket = True
            gh_issue_value = value
            ticket_source = (mode, value, nwo_hint)
        elif mode == "linear":
            branch = value.lower()
            from_name = is_ticket = True
            _route_repo(args, mode, value)
            ticket_source = (mode, value, None)
        else:
            branch = value
        if nwo_hint and not args.repo:
            match = find_repo_by_nwo(nwo_hint, url_host(args.positional))
            if match is not None:
                args.repo = match["name"]
            else:
                print(
                    f"note: URL points to {nwo_hint} but no configured repo matches; "
                    f"falling back to cwd-based discovery",
                    file=sys.stderr,
                )

    if ticket_source is not None:
        mode, value, nwo_hint = ticket_source
        # Resolved per repo and only after routing settled args.repo (org/repo blocks are invisible globally).
        provider = repo_tickets(load_config(), _repo_entry_or_none(args.repo))
        builder = _TICKET_PROMPTS.get((mode, provider))
        if builder is not None:
            prompt = builder(branch, value, nwo_hint)
        else:
            ticket_ref = _issue_ref(value, nwo_hint) if mode == "gh-issue" else value

    if args.name and args.repo and not cwd:
        branch = args.name
        from_name = True

    sidebar_tag = ""
    untrusted = False
    if skill:
        try:
            wt, skill_prompt = resolve_skill(skill, args.repo)
        except ValueError as e:
            return _die(str(e))
        if cwd:
            wt = Path(cwd).expanduser().resolve()
        short = short or slugify(skill)
        sidebar_tag = (_repo_entry_or_none(args.repo) or {}).get("sidebar_tag", "")
        if prompt is None:
            prompt = skill_prompt
        attached_wt, branch_display = True, None
        untrusted = _foreign_tree(wt)
    elif cwd and not branch and not pr_num:
        wt = Path(cwd).expanduser().resolve()
        short = short or slugify(wt.name)
        attached_wt, branch_display = True, None
        untrusted = _foreign_tree(wt)
    else:
        try:
            wt, branch, attached_wt = resolve_worktree(
                branch, pr_num, args.repo, from_name=from_name
            )
        except RuntimeError as e:
            return _die(str(e), code=2)
        except ValueError as e:
            return _die(str(e))

        repo_cfg = select_repo(args.repo)
        sidebar_tag = repo_cfg.get("sidebar_tag", "")
        if not short:
            # Same label the daemon re-asserts each tick, so there is no rename after creation.
            short = branch_label(branch, repo_cfg.get("branch_prefix", ""))
        branch_display = branch
        me = self_user_for_host(origin_host(wt))

        pr_info: dict | None = None
        if pr_num:
            try:
                pr_info = fetch_pr_info(pr_num, wt)
            except Exception:
                pr_info = None
        else:
            lookup = actions_head_branch or branch
            pr_info = pr_for_branch(lookup, wt, me)
            if pr_info is not None:
                pr_num = str(pr_info["number"])
                print(
                    f"note: open PR #{pr_num} exists for branch {lookup!r}: "
                    f"{pr_info.get('title', '')} by @{_pr_author(pr_info)} ({pr_info.get('url', '')})",
                    file=sys.stderr,
                )

        if pr_num and pr_info is None:
            untrusted = True  # unknown author: treat as foreign
        elif pr_info is not None:
            untrusted = _untrusted_head(pr_info, me)
        elif actions_run_info is None:
            # `pr_for_branch` answers None for no PR and for a gh failure, so ask about every PR.
            untrusted = head_is_foreign(branch, wt, me)

        if actions_run_info is not None:
            prompt = _actions_prompt(
                branch,
                actions_run_info,
                actions_job_id,
                pr_info,
                command=actions_command(repo_entry=repo_cfg),
            )
        elif args.review:
            prompt = _review_prompt(branch, pr_info, command=args.review_command)
        elif prompt is None and (
            pr_info or is_ticket or args.context or args.claude_addendum
        ):
            # A blank worktree gets no seeded prompt; the user states the task live.
            prompt = _plan_only_prompt(
                branch,
                pr_info,
                command=plan_command(repo_entry=repo_cfg),
                source=ticket_ref,
                repo_entry=repo_cfg,
            )

    # Drops only the prompt cockpit composed: the caller's own `--` text and
    # `--context`, appended below, still arrive. `--skill` names its own prompt.
    if args.no_prompt or (
        not skill and not auto_prompt(load_config(), _repo_entry_or_none(args.repo))
    ):
        prompt = None

    if args.claude_addendum:
        prompt = (
            f"{prompt}\n\n{args.claude_addendum}" if prompt else args.claude_addendum
        )
    if args.context:
        ctx = f"## Caller session context\n\n{args.context}"
        prompt = f"{prompt}\n\n{ctx}" if prompt else ctx

    if report_to is not None:
        prompt = f"{prompt}\n\n{_report_back_section(report_to)}"

    ws_name = tag_workspace_name(short, sidebar_tag)
    require_workspace_binary()
    ws_refs = workspace_names()
    existing_ref = next((ref for ref, n in ws_refs.items() if n == ws_name), None)
    if wt is not None:
        # A name match must also sit at this worktree (labels drop prefixes, so names collide).
        try:
            resolved_wt = wt.resolve()
            at_wt = {
                ref
                for ref, c in workspace_cwds(include_self=True).items()
                if c.resolve() == resolved_wt
            }
        except Exception:
            at_wt = set()
        if existing_ref not in at_wt:
            existing_ref = next(iter(sorted(at_wt)), None)
            if existing_ref is not None:
                ws_name = ws_refs.get(existing_ref, ws_name)
    attached_ws = existing_ref is not None
    if existing_ref is None:
        # A prompt_prefix slash command rides in as the initial turn; the body is a separate submission.
        initial, followup = split_prompt_prefix(prompt)
        new_ref = spawn_workspace(
            ws_name,
            wt,
            claude_command(
                initial,
                strip_env=credential_env_names(),
                deny=deny_tools(repo_entry=_repo_entry_or_none(args.repo)),
                review=bool(args.review) or untrusted,
            ),
        )
        if new_ref is not None:
            action_log.record(
                "spawn",
                actor="cli",
                ref=new_ref,
                cwd=str(wt),
                detail={"name": ws_name, "branch": branch_display},
            )
            repo_entry = _repo_entry_or_none(args.repo) or {}
            set_session_color(new_ref, repo_entry.get("sidebar_color"))
            if followup:
                deliver_followup(new_ref, followup, cwd=wt)
    elif prompt:
        # a failed delivery still exits 0: the attach succeeded and the daemon queues the body
        if deliver_followup(existing_ref, prompt, cwd=wt):
            print(
                f"note: delivered prompt to existing workspace {ws_name}",
                file=sys.stderr,
            )
        else:
            print(
                f"warn: prompt not delivered to existing workspace {ws_name}",
                file=sys.stderr,
            )

    lead = (
        f"attached existing workspace {ws_name} at {wt}"
        if attached_wt and attached_ws
        else f"workspace {ws_name} spawned at {wt}"
    )
    print(lead + (f" on {branch_display}" if branch_display else " (no worktree)"))

    if gh_issue_value and wt is not None:
        label = github_start_label(repo_entry=_repo_entry_or_none(args.repo))
        if label and add_label(f"#{gh_issue_value}", label, repo_dir=str(wt)):
            print(f"note: labeled issue #{gh_issue_value} '{label}'")

    _unhide_spawn_target(wt)
    kick_running(quiet=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
