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
import re
import shlex
import sys
from collections.abc import Callable
from pathlib import Path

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
    find_repos_by_ticket_key,
    github_start_label,
    load_config,
    plan_command,
    repo_tickets,
    ticket_mcp_server,
    trello_boards,
)
from cockpit.lib.config import (
    use_slack as cfg_use_slack,
)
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
from cockpit.lib.linear import (
    LINEAR_ISSUE_URL_RE,
    LINEAR_RE_CI,
)
from cockpit.lib.prompts import claude_command, review_lead, split_prompt_prefix
from cockpit.lib.registry import register_cwd
from cockpit.lib.slack import SLACK_URL_RE, slack_seed
from cockpit.lib.templates import render
from cockpit.lib.tickets import provider_for
from cockpit.lib.trello import TRELLO_CARD_URL_RE, trello_seed


def _die(msg: str, code: int = 1) -> int:
    print(f"ERROR: {msg}", file=sys.stderr)
    return code


def _narrow_candidates(ref: str, candidates: list[dict], cfg: dict) -> list[dict]:
    """Stage two of the two-stage route: the paid tiebreak, applied only to a
    still-ambiguous set.

    Split out from `_route_by_ticket` so a caller can have the surviving *set*
    rather than only the verdict — the ticket inbox offers those survivors as a
    picker, and re-deriving them would let the offer disagree with the route.
    A single match still never pays a fetch, and `narrow_repos` never narrows to
    zero.
    """
    if len(candidates) > 1:
        provider = provider_for(cfg, candidates[0])
        if provider is not None:
            return provider.narrow_repos(ref, candidates, cfg)
    return candidates


def _route_by_ticket(ref: str, candidates: list[dict], cfg: dict) -> str | None:
    """The name of the repo ticket `ref` routes to, or None when the candidate set
    can't be reduced to exactly one (caller falls back to cwd discovery).

    The caller supplies whatever its free, offline first stage matched —
    `find_repos_by_ticket_key` for a Linear team / Jira project key, the repos
    declaring a `tickets.board` for a Trello card (whose short link carries
    nothing to match on). >1 survivors print the ambiguity note exactly as an
    un-narrowed set would.
    """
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
    """The repos a ticket in `mode` could route to — stage one of the two-stage
    route, free and offline, per provider.

    One function because three callers must ask the identical question: `cockpit
    new`, which may fall back to cwd discovery when the set can't be reduced;
    the TUI's ticket inbox, which may not — it names no repo, so its cwd is the
    *daemon's* and a fallback lands the worktree in whatever repo the daemon
    happens to be standing in; and that inbox's routing markers, which paint the
    same verdict a row ahead of the keypress. `route_ticket_repos` is the
    inbox's entry point, `app._ticket_routes` the markers'.
    """
    if mode == "trello":
        # A card short link carries no board, project or key prefix, so there is
        # no free match to gate the fetch on — declaring `tickets.board` IS the
        # opt-in, and with none declared the set is empty and no network is used.
        return [r for r in cfg.get("repos", []) if trello_boards(cfg, r)]
    if mode == "linear":
        # `tickets.keys` serves Linear *and* Jira. Gated on a provider being
        # configured on the **candidates**, not globally: a provider declared per
        # repo or on a shared `orgs` block is invisible to a bare
        # `provider_for(cfg)`, which switched routing off for exactly the configs
        # that most need it.
        cands = find_repos_by_ticket_key(value)
        if any(provider_for(cfg, r) is not None for r in cands):
            return cands
    return []


def route_ticket_repos(source: str) -> list[str]:
    """Every repo name ticket `source` could route to, after both stages.

    The whole of `cockpit new`'s ticket routing, minus the cwd fallback, exposed
    for the one caller that has no meaningful cwd to fall back to. May pay one
    provider `narrow_repos` round-trip, so call it off the UI thread.

    The *set*, not the verdict, because the two ends of an ambiguity read
    differently: one name routes, none means nothing claims the ticket and the
    caller must refuse, and several is the case the ticket inbox answers with a
    picker. Collapsing those last two to None (as this returned before) left the
    picker re-deriving candidates the route had already narrowed, which is how
    an offer and a route come to disagree.
    """
    cfg = load_config()
    mode, value, _nwo_hint = detect_source(source)
    cands = _narrow_candidates(value, ticket_repo_candidates(mode, value, cfg), cfg)
    return [str(c["name"]) for c in cands if c.get("name")]


def _repo_names() -> list[str]:
    """Names of all configured repos, in config order."""
    return [r.get("name", "") for r in load_config().get("repos", []) if r.get("name")]


def _format_configured_repos(names: list[str]) -> str:
    """`"<n1>, <n2> (+K more)"` from a list of repo names, capped at 10. Empty if no names."""
    if not names:
        return ""
    listed = ", ".join(names[:10])
    more = f" (+{len(names) - 10} more)" if len(names) > 10 else ""
    return f"{listed}{more}"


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
    p.add_argument("--branch")
    p.add_argument("--cwd")
    p.add_argument("--name")
    p.add_argument("--pr")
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
    if "--" in raw:
        idx = raw.index("--")
        pre, post = raw[:idx], raw[idx + 1 :]
        addendum = " ".join(post).strip() or None
    else:
        pre, addendum = raw, None
    args = p.parse_args(pre)
    if args.context == "":
        # Bare `--context`: the summary was never written. Fail loudly rather
        # than spawning a workspace that silently inherits nothing.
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
    """Classify positional into (mode, resolved_value, nwo_hint).

    `nwo_hint` is `<owner>/<repo>` when a full GitHub URL was parsed, on
    github.com or a GHE host (`git.url_host` gives the host), else None. The
    caller uses it to route the spawn to the right configured repo when invoked
    from outside its tree.

    Modes:
      - `pr`      : GitHub PR URL or `#N`. Bare integers stay `branch`.
      - `gh-issue`: GitHub issue URL, or the `i#N` / `gh#N` shorthand. `value`
                    is the issue number; `nwo_hint` is `<owner>/<repo>` for the
                    URL form (the shorthand carries no repo, routed via --repo/cwd).
                    A bare `#N` stays `pr` (PRs and issues share a number space).
      - `actions` : GitHub Actions run URL (optionally job-scoped).
                    `value` is `<run_id>` or `<run_id>:<job_id>`.
      - `slack`   : Slack message/thread permalink. `value` is the URL verbatim
                    (the spawned Claude reads the thread via the Slack MCP).
      - `trello`  : Trello card URL (`trello.com/c/<shortLink>`). `value` is the
                    URL verbatim (the spawned Claude reads the card via the
                    Trello MCP; the branch is a codename, like `slack`).
      - `linear`  : whole positional matches `[A-Z]{2,6}-\\d+` (case-insensitive),
                    or a Linear / Jira issue URL — the key is pulled out of the
                    path, so a URL needs no shape guard and covers keys the bare
                    form can't (`R2D2-7`). Normalised to uppercase in `value`.
                    Jira shares this mode: the keys have the same shape and the
                    active provider picks the prompt (see the `mode == "linear"`
                    branch in `main`).
      - `branch`  : anything else; local/remote/new resolved by create_worktree.
    """
    m = re.match(rf"{_GITHUB_URL_PREFIX}/([^/]+/[^/]+)/pull/(\d+)", value)
    if m:
        return "pr", m.group(2), m.group(1)
    m = _ISSUE_URL_RE.fullmatch(value)
    if m:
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
    m = LINEAR_ISSUE_URL_RE.match(value) or JIRA_ISSUE_URL_RE.match(value)
    if m:
        return "linear", m.group(1).upper(), None
    m = GITHUB_ISSUE_SHORTHAND_RE.fullmatch(value)
    if m:
        return "gh-issue", m.group(1), None
    if re.fullmatch(r"#\d+", value):
        return "pr", value.lstrip("#"), None
    if LINEAR_RE_CI.fullmatch(value):
        return "linear", value.upper(), None
    return "branch", value, None


def _pr_author(pr_info: dict) -> str:
    """Login of a PR's author, or "unknown" when the author object is null/absent.

    `gh`'s PR JSON can carry `author: null` (deleted account), so guard the
    nested lookup rather than assuming a dict.
    """
    return str((pr_info.get("author") or {}).get("login", "unknown"))


def _foreign_tree(wt: Path) -> bool:
    """Trust for `--cwd` / `--skill`, which name a directory, not a branch. A
    git checkout on a branch is asked about like any head. A non-git dir or a
    detached head has no PR to be someone else's."""
    branch = current_branch(wt)
    if not branch:
        return False
    return head_is_foreign(branch, wt, self_user_for_host(origin_host(wt)))


def _untrusted_head(pr_info: dict | None, me: str) -> bool:
    """Whether the checked-out PR head is someone else's, so its project
    `.claude/` settings and hooks must not load.

    Fails closed: an empty `me` (login unresolvable) counts as untrusted,
    because a wrong "mine" runs the head's hooks with the user's credentials.
    """
    if pr_info is None:
        return False
    return not me or _pr_author(pr_info).casefold() != me.casefold()


def _pr_fields(pr_info: dict) -> tuple[str, int, str]:
    """`(author, number, title)` from a PR payload, with `title` falling back to
    `PR #<n>`. The shared unpack for the plan-only + review context blocks.

    (`_actions_prompt` keeps its own title handling — it wants an empty default,
    not the `PR #<n>` one — so it reads `author`/`number` directly.)
    """
    number = pr_info["number"]
    title = pr_info.get("title") or f"PR #{number}"
    return _pr_author(pr_info), number, title


def _scenario_prompt(name: str, **fields: object) -> str:
    """Render a source-fetch first-turn template, auto-filling the shared
    plan tail every such template ends with. Centralizes the one constant slot
    so the Linear / GitHub-issue / Slack / Actions builders don't each repeat it.
    """
    return render(name, plan_tail=render("plan_tail"), **fields)


def _linear_prompt(branch: str, identifier: str) -> str:
    """First-turn prompt that delegates Linear ticket fetch to the Linear MCP
    and then renames the branch to include the ticket title slug.

    Cockpit does not call the Linear API itself: spawn creates the worktree
    on `<prefix><id-lower>` (e.g. `khivi/pe-1234`) and Claude does both the
    ticket fetch and the post-fetch `git branch -m` to `<prefix><id-lower>-<title-slug>`.
    Workspace name + worktree directory stay on the original short slug;
    cockpit's reconciliation re-reads `git worktree list` each cycle, so the
    rename surfaces in the `cockpit watch` table without further action.

    Prose lives in ``cockpit/prompts/linear.txt`` (see `cockpit.lib.templates`).
    """
    return _scenario_prompt("linear", branch=branch, identifier=identifier)


def _jira_prompt(branch: str, identifier: str) -> str:
    """First-turn prompt that delegates Jira issue fetch to the Atlassian/Jira
    MCP and then renames the branch to include the issue summary slug.

    The Jira analog of `_linear_prompt`: cockpit doesn't call the Jira API at
    spawn time — spawn creates the worktree on `<key-lower>` (e.g. `proj-123`) and
    the spawned Claude does the MCP fetch and the post-fetch `git branch -m` to
    `<key-lower>-<summary-slug>`. The daemon's direct REST calls (the `devdone=`
    pill, the merge transition) are a separate, headless path. Prose lives in
    ``cockpit/prompts/jira.txt`` (see `cockpit.lib.templates`).
    """
    return _scenario_prompt("jira", branch=branch, identifier=identifier)


def _issue_ref(number: str, nwo: str | None) -> str:
    """`owner/repo#N` when the source carried a repo, else the bare `#N`."""
    return f"{nwo}#{number}" if nwo else f"#{number}"


def _github_issue_prompt(branch: str, number: str, nwo: str | None) -> str:
    """First-turn prompt for a GitHub-issue source (`tickets: github`).

    The GitHub analog of `_linear_prompt`, but the transport is the `gh` CLI
    (already authenticated) rather than an MCP — so there's no retry-on-handshake
    dance, just `gh issue view`. spawn creates the worktree on `issue-<N>` and the
    spawned Claude reads the issue, then renames the branch to
    `issue-<N>-<title-slug>` and the workspace to the same slug. cockpit re-reads
    `git worktree list` each cycle, so the rename surfaces in `cockpit watch`.
    """
    issue_ref = _issue_ref(number, nwo)
    view_cmd = (
        f"gh issue view {number} --repo {nwo}" if nwo else f"gh issue view {number}"
    )
    return _scenario_prompt(
        "github_issue", branch=branch, issue_ref=issue_ref, view_cmd=view_cmd
    )


def _slack_prompt(branch: str, url: str, *, mcp_fetch: bool) -> str:
    """First-turn prompt for a Slack-thread source.

    Cockpit never calls the Slack API itself: spawn creates the worktree on a
    deterministic codename branch (e.g. `khivi/cosmic-otter`) and the spawned
    Claude reads the thread via the Slack MCP, derives the task, and — when
    `mcp_fetch` — renames the branch + workspace to append a topic slug:
    `cosmic-otter` → `cosmic-otter-fix-oauth-retry`. The codename survives as the
    prefix (the "something cool" part) and the slug makes the worktree
    discoverable. Mirrors `_linear_prompt`'s fetch-then-rename shape.

    `mcp_fetch` is just `use_slack` (no `claude mcp list` pre-flight — that probe
    is unreliable for managed connectors; see `cockpit.lib.slack`). It gates the
    explicit fetch + rename steps, whose own retry-then-STOP logic handles a
    genuinely absent connector in-session. When False the prompt still carries
    the URL so the thread is available as context (read it best-effort, no
    rename) — the URL is the whole point of a Slack source, so it is always
    seeded regardless of the flag.

    The two modes are two templates — ``cockpit/prompts/slack_fetch.txt`` (the
    fetch + rename steps) and ``slack_context.txt`` (read-for-context only).
    """
    name = "slack_fetch" if mcp_fetch else "slack_context"
    return _scenario_prompt(name, branch=branch, url=url)


def _trello_prompt(branch: str, url: str) -> str:
    """First-turn prompt for a Trello-card source (`tickets: trello`).

    Cockpit never calls the Trello API at spawn time: a card URL carries no
    human-readable name, so spawn creates the worktree on a deterministic
    codename branch (e.g. `khivi/cosmic-otter`, seeded from the card's short
    link so re-spawning the same URL is idempotent) and the spawned Claude reads
    the card via the official Trello MCP, then renames the branch + workspace to
    append a topic slug (`cosmic-otter` → `cosmic-otter-fix-oauth`). The daemon's
    direct REST calls (the `devdone=` pill, the merge move) are a separate,
    headless path. Mirrors `_slack_prompt`'s codename-then-rename shape and
    `_jira_prompt`'s MCP retry-then-STOP handling — no `claude mcp list`
    pre-flight (that probe is unreliable for managed connectors). Prose lives in
    ``cockpit/prompts/trello.txt``.
    """
    return _scenario_prompt("trello", branch=branch, url=url)


# (detect_source mode, resolved `repo_tickets` provider) → first-turn prompt.
# Two dimensions, not one, because neither alone decides: `linear` mode covers
# both Linear and Jira (their identifiers share the `[A-Z]{2,6}-N` shape, so
# `detect_source` can't tell them apart and the provider must), while a Trello
# card URL is unambiguous as a *source* yet still only gets its MCP fetch prompt
# when the target repo actually tracks work in Trello. A missing pair is not an
# error — it's the plan-only fallback, which seeds the bare ticket ref instead.
# Add a provider by adding its pair here, never by branching on a provider name
# at the call site.
_TICKET_PROMPTS: dict[tuple[str, str], Callable[[str, str, str | None], str]] = {
    ("trello", "trello"): lambda branch, value, nwo: _trello_prompt(branch, value),
    ("gh-issue", "github"): lambda branch, value, nwo: _github_issue_prompt(
        branch, value, nwo
    ),
    ("linear", "linear"): lambda branch, value, nwo: _linear_prompt(branch, value),
    ("linear", "jira"): lambda branch, value, nwo: _jira_prompt(branch, value),
}


def _repo_entry_or_none(repo_name: str | None) -> dict | None:
    """The resolved repo config entry, or None — the non-raising form of
    `select_repo` (used for best-effort reads like the start-label lookup, where
    an unknown repo should just skip, not abort the spawn)."""
    if repo_name:
        return find_repo_by_name(repo_name)
    return discover_repo()


def _unhide_spawn_target(wt: Path | None) -> None:
    """Spawning into a parked repo un-parks it.

    Parking is dormancy, not just invisibility: `cycle_all` skips a parked repo
    entirely, so the worktree this run just created would get no workspace
    reconcile, no pills and no nudge — the `kick_running` below would reconcile
    nothing. Asking for a workspace there is the plainest possible statement
    that the repo isn't dormant any more, so the park ends here.

    Keyed off the spawn target's own **main worktree**, which is the same
    resolved path `hidden.py` stores, so one call covers every mode (branch, PR,
    `--cwd`, `--skill`) without re-deriving which config entry was routed to. The
    `load_hidden()` test comes first so the ordinary nothing-parked run pays a
    JSON read rather than a `git worktree list`. A `--cwd` outside any git repo
    resolves to None and is skipped, as is one in an unregistered repo (it can't
    be in the parked set).
    """
    if wt is None or not load_hidden():
        return
    repo_root = main_worktree_path(wt)
    if repo_root is not None and is_hidden(repo_root):
        toggle_hidden(repo_root)
        print(f"note: un-hid parked repo {repo_root}")


def select_repo(repo_name: str | None) -> dict:
    if repo_name:
        repo_cfg = find_repo_by_name(repo_name)
        if repo_cfg is None:
            raise ValueError(_unknown_repo_msg(repo_name))
        return repo_cfg
    repo_cfg = discover_repo()
    if repo_cfg is None:
        listed = _format_configured_repos(_repo_names())
        hint = f" Configured repos: {listed}." if listed else ""
        raise ValueError(
            "cannot determine repo from cwd; pass --repo <name> or run from "
            "inside a managed repo (register first with `cockpit add`)." + hint
        )
    return repo_cfg


def _bump_until_free(repo: Path, branch: str) -> str:
    """Append -2/-3/... to `branch` until it does not exist locally, remotely,
    or as a worktree. Used by `--name` to guarantee a fresh branch."""
    if not (branch_exists(repo, branch) or worktree_for_branch(repo, branch)):
        return branch
    i = 2
    while True:
        cand = f"{branch}-{i}"
        if not (branch_exists(repo, cand) or worktree_for_branch(repo, cand)):
            return cand
        i += 1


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

    if from_name:
        if branch_prefix and "/" not in branch:
            branch = f"{branch_prefix}{branch}"
        prefixed = branch
        branch = _bump_until_free(repo, branch)
        if branch != prefixed:
            print(
                f"note: branch bumped to {branch} (requested name collided)",
                file=sys.stderr,
            )
        wt = collision_free(repo.parent / slugify(branch.rsplit("/", 1)[-1]))
        branch = create_new_branch_worktree(repo, branch, wt, base=base)
        return wt, branch, False

    existing = worktree_for_branch(repo, branch)
    if existing is None and branch_prefix and "/" not in branch:
        prefixed = f"{branch_prefix}{branch}"
        existing = worktree_for_branch(repo, prefixed)
        if existing is not None:
            branch = prefixed
    if existing is not None:
        return existing, branch, True

    wt = collision_free(repo.parent / slugify(branch.rsplit("/", 1)[-1]))
    branch = create_worktree(
        repo, branch, wt, base=base, pr_num=pr_num, branch_prefix=branch_prefix
    )
    return wt, branch, False


def resolve_skill(name: str, repo_name: str | None) -> tuple[Path, str]:
    """Locate a skill and return (workspace_cwd, claude_prompt).

    Skill-file lookup order (global always wins):
      1. ~/.claude/skills/<name>/skill.md
      2. <repo>/.claude/skills/<name>/skill.md (only when --repo was given)

    Workspace cwd precedence (caller may still override with --cwd):
      - Explicit --repo  → configured repo's path (even when the global skill wins)
      - Global skill, no --repo  → $HOME
    """
    rel = Path(".claude") / "skills" / name / "skill.md"

    repo_path: Path | None = None
    if repo_name:
        repo_cfg = find_repo_by_name(repo_name)
        if repo_cfg is None:
            raise ValueError(_unknown_repo_msg(repo_name))
        repo_path = Path(repo_cfg["path"]).expanduser().resolve()

    home = Path.home()
    if (home / rel).exists():
        cwd = repo_path or home
        return cwd, f"/{name}"

    if repo_path and (repo_path / rel).exists():
        return repo_path, f"/{name}"

    raise ValueError(
        f"--skill {name!r}: not found in ~/.claude/skills/ or preferred repo"
    )


def _tickets_block(repo_entry: dict | None) -> str:
    """The repo's resolved tracker identity, stated on the first turn.

    A session that needs to file a ticket has no way to derive which tracker,
    team or board its repo belongs to — that mapping lives in cockpit's config,
    which is the one thing here the session cannot see. Stating it up front costs
    nothing and means the common case needs no tool call; `cockpit config
    tickets` is the live re-read for a session past a compact or a config edit,
    since this block is frozen at spawn time.

    Provider and scope both come off the `TicketProvider`, never a provider-name
    branch — the scoping field is `keys` for two providers, `board` for a third
    and absent for the fourth. Empty for `tickets: none` and for an
    undetermined repo (a `--cwd` spawn with no `--repo`), where guessing from the
    spawn process's cwd would name whichever repo the user was standing in.

    Names no credential: the MCP connector carries its own auth, and
    `_bg_spawn_pr` strips every ticket credential from an auto-spawned session's
    env, so naming an env var here would be untrue exactly where it was read.

    Names the `tickets.mcp_server` where one is configured: one Linear key opens
    one workspace, so an account spanning two orgs has a server per org and the
    wrong one answers about a different issue sharing an identifier. Unset points
    at the provider's connector generically, right for a single workspace and for
    a claude.ai-managed connector, which has no name to state.
    """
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
    """Plan-only first-turn prompt. PR context block is included when `pr_info` is set.

    `source` is the ticket/thread handle the spawn was started from (a Trello or
    Slack URL, a `PE-1234` identifier, an `owner/repo#5` issue ref). It is set on
    exactly the spawns that reach the fallback — i.e. a ticket source whose
    provider is *not* the one configured for the target repo, so no fetch+rename
    prompt was seeded. Without it the session is told only its branch name, and
    a codename branch (`solar-viper`) says nothing at all about the card it came
    from. **Do not** drop it: the whole reason the fallback fires is that cockpit
    can't fetch the ticket for you, which makes handing over the link the only
    thing it still can do.

    When `command` (`skills.plan`) is set, it leads as the first turn, followed
    by the same PR/source context and the shared `plan_tail` no-code/wait-for-
    approval gate — mirrors `_review_prompt`'s command-vs-context shape. That
    gate is cockpit's safety contract and is never externalized, even when the
    verb is. When unset, falls back to the built-in ``plan_only.txt`` prose.
    """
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
        context = f"branch: {branch}" + source_block + tickets
        return _scenario_prompt("command_seed", command=command, context=context)
    return render(
        "plan_only", branch=branch, source_block=source_block, tickets_block=tickets
    )


def _review_prompt(branch: str, pr_info: dict | None = None, command: str = "") -> str:
    """First-turn prompt for an auto-spawned review worktree (per-repo
    `review_prs`).

    Leads with ``command`` — a review slash command — so Claude Code runs that
    review against the PR checked out on this branch; the PR context block
    follows for the human reading the transcript. Mirrors the `--skill` path,
    which also delivers a bare slash command as the first turn. ``command``
    defaults to ``""``, which `review_lead` turns into cockpit's bundled review
    prose; the daemon passes the per-repo `review_command` (e.g. `/pr-review`)
    via `--review-command`.

    The closing line keeps the worktree dry-run: report findings, then stop
    before posting comments or submitting an approve / request-changes verdict —
    a human authorizes those, never the auto-spawn.

    Prose lives in ``cockpit/prompts/review.txt``; the resolved lead (command or
    ``review_prose.txt``) fills ``{lead}`` and the PR (or bare-branch) line fills
    ``{context}``.
    """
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


def _actions_short_name(run_info: dict, job_id: str | None) -> str:
    """Synthesize a workspace short name for an Actions investigation worktree.

    Priority:
      1. Job-scoped → `ci-<job-name>`
      2. Run-scoped with displayTitle → `ci-<workflow>-<title>`
      3. Fallback → `ci-<workflow>-<short-sha>` or `ci-<workflow>-<run-id>`

    Always returns a non-empty slug (`slugify` caps at 30 chars).
    """
    workflow = run_info.get("workflowName") or "ci"
    if job_id:
        for j in run_info.get("jobs") or []:
            if str(j.get("databaseId")) == job_id:
                jname = j.get("name") or ""
                if jname:
                    return slugify(f"ci-{jname}") or f"ci-job-{job_id}"
                break
    title = (run_info.get("displayTitle") or "").strip()
    if title:
        slug = slugify(f"ci-{workflow}-{title}")
        if slug:
            return slug
    sha = (run_info.get("headSha") or "")[:7]
    if sha:
        slug = slugify(f"ci-{workflow}-{sha}")
        if slug:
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
    """First-turn prompt for a GitHub Actions run URL.

    When `command` (`skills.actions`) is set, it leads as the first turn,
    followed by the run/PR context (run URL, job id, linked PR) and the shared
    `plan_tail` gate — the command owns the investigation steps itself. When
    unset, falls back to the built-in prompt directing Claude to fetch only the
    failed-step logs via `gh run view --log-failed` (`--job <id>` when a
    specific job was linked), identify the root cause, and propose a plan.
    Logs are not embedded in the prompt — they can be huge.
    """
    run_id = str(run_info.get("databaseId") or "")
    workflow = run_info.get("workflowName") or "workflow"
    conclusion = run_info.get("conclusion") or run_info.get("status") or "unknown"
    run_url = run_info.get("url") or ""
    job_name: str | None = None
    if job_id:
        for j in run_info.get("jobs") or []:
            if str(j.get("databaseId")) == job_id:
                job_name = j.get("name")
                break

    if job_id:
        source = f"Actions job `{job_name or job_id}` in run `{workflow}` #{run_id}"
        log_cmd = f"gh run view {run_id} --log-failed --job {job_id}"
    else:
        source = f"Actions run `{workflow}` #{run_id}"
        log_cmd = f"gh run view {run_id} --log-failed"

    head_branch = run_info.get("headBranch") or ""
    related_pr_block = ""
    if pr_info:
        author = _pr_author(pr_info)
        related_pr_block = (
            f"\n**Related PR**: #{pr_info['number']} by @{author} — "
            f"{pr_info.get('title', '')} ({pr_info.get('url', '')})"
        )

    if command:
        context_lines = [f"Run: {source}", f"Run URL: {run_url}"]
        if job_id:
            context_lines.append(f"Job ID: {job_id}")
        if pr_info:
            author = _pr_author(pr_info)
            context_lines.append(
                f"Linked PR: #{pr_info['number']} by @{author} — "
                f"{pr_info.get('title', '')} ({pr_info.get('url', '')})"
            )
        context = "\n".join(context_lines)
        return _scenario_prompt("command_seed", command=command, context=context)

    return _scenario_prompt(
        "actions",
        branch=branch,
        source=source,
        conclusion=conclusion,
        head_branch=head_branch,
        run_url=run_url,
        related_pr_block=related_pr_block,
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
    """The repo's nwo (the key `NudgePref` and the PR cache use), else its config
    name; None when neither resolves."""
    entry = _repo_entry_or_none(repo_name)
    try:
        owner, name = repo_nwo(
            Path(entry["path"]).expanduser() if entry else Path.cwd()
        )
        return f"{owner}/{name}"
    except (RuntimeError, OSError, KeyError, ValueError):
        return repo_name


# Set by the TUI on a spawn it launches: a path the child writes its error line
# to on failure, since its stderr goes to `spawn.log`.
SPAWN_RESULT_ENV = "COCKPIT_SPAWN_RESULT"


def main(argv: list[str] | None = None) -> int:
    """Run `cockpit new`. For `--pr` (the daemon's background spawn) also leave a
    result marker: a failure writes one (`lib/spawn_results.py`), a success
    clears it, so a PR that never got a worktree can say why. Under
    `SPAWN_RESULT_ENV` a failure also writes its error line to that file."""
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
        # `sys.exit()` carries None, which is success.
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


def _run(args: argparse.Namespace) -> int:
    if args.repo is not None and find_repo_by_name(args.repo) is None:
        return _die(_unknown_repo_msg(args.repo))
    report_to = _caller_workspace_cwd() if args.report_back else None
    if args.report_back and report_to is None:
        return _die("--report-back: not running inside a cmux workspace")

    cwd = args.cwd

    # Strict source mutex: at most one of {positional, --branch, --pr, --name, --skill}.
    # --cwd alone (no source) is a valid 6th mode.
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
    # Bare `cockpit new` (no source, no --cwd, no --repo): register the cwd's
    # git repo for an in-place, no-worktree workspace on the current branch, then
    # flow through the --cwd path below. The daemon shows the repo's row but
    # never auto-spawns worktrees for it (`use_worktree: false`). Off-GitHub and
    # master-only repos register fine — `register_cwd` defaults the prefix empty
    # and `default_branch` falls back to git symbolic-ref / "main".
    if not chosen and not cwd and not args.repo:
        try:
            entry = register_cwd(use_worktree=False)
        except RuntimeError as e:
            return _die(
                f"{e}. Bare `cockpit new` registers the current git repo for an "
                "in-place (no-worktree) workspace; for an arbitrary directory "
                "use `cockpit new --cwd <path>` instead."
            )
        cwd = entry["path"]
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
    if cwd:
        cwd_path = Path(cwd).expanduser().resolve()
        if not cwd_path.exists():
            return _die(f"--cwd {cwd!r}: path does not exist")

    branch = args.branch
    pr_num = args.pr
    short = args.name
    skill = args.skill
    from_name = False
    is_linear = False  # positional classified as a Linear key (any context → plan)
    is_slack = False  # positional classified as a Slack URL (any context → plan)
    is_trello = False  # positional classified as a Trello card URL (any context → plan)
    is_gh_issue = False  # positional classified as a GitHub issue (any context → plan)
    gh_issue_value: str | None = None  # the issue number, for the start_label write

    prompt: str | None = None
    seeded_prompt: str | None = None  # holds the linear MCP-instructing prompt
    # (detect_source mode, its value, nwo hint) for a ticket source, resolved into
    # a provider-specific prompt only after every repo-routing hop below.
    ticket_source: tuple[str, str, str | None] | None = None
    ticket_ref: str | None = None  # human handle, for the plan-only fallback
    actions_run_info: dict | None = None
    actions_job_id: str | None = None
    actions_head_branch: str | None = None  # original headBranch from Actions run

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
            head_branch = actions_run_info.get("headBranch") or ""
            if not head_branch:
                return _die(
                    f"Actions run {run_id} has no headBranch — cannot resolve a worktree"
                )
            actions_head_branch = head_branch
            # Always synthesize a fresh investigation branch. Reusing the
            # run's headBranch attaches to the existing worktree — often the
            # main repo checkout, when CI failed on master after a merge — so
            # the investigation lands in a checkout it must not disturb.
            branch = _actions_short_name(actions_run_info, actions_job_id)
            from_name = True
        elif mode == "slack":
            # No human-readable name in a Slack URL, so synthesize a cool
            # codename branch (deterministic from the thread's stable identity,
            # so re-spawning the same URL is idempotent). The spawned Claude
            # reads the thread via the Slack MCP and renames the branch to
            # append a topic slug (see _slack_prompt).
            branch = codename(slack_seed(value))
            from_name = True
            is_slack = True
            # `use_slack` alone gates the fetch + rename steps — no
            # `claude mcp list` pre-flight. That probe is unreliable for
            # claude.ai-managed connectors (false-negatives even when live), so
            # the fetch prompt's own retry-then-STOP logic handles a genuinely
            # absent connector in-session instead. The thread URL is always
            # seeded as context regardless, since it's the entire source.
            seeded_prompt = _slack_prompt(branch, value, mcp_fetch=cfg_use_slack())
        elif mode == "trello":
            # A Trello card URL carries no human name, so synthesize a codename
            # branch (deterministic from the card's short link, so re-spawning
            # the same URL is idempotent) — same shape as Slack. The spawned
            # Claude reads the card via the Trello MCP and renames the branch to
            # append a topic slug (see `_trello_prompt`). No `claude mcp list`
            # pre-flight (unreliable for managed connectors); the prompt's own
            # retry-then-STOP logic handles a genuinely absent connector. The
            # fetch+rename prompt is seeded below, once routing has settled which
            # repo (and therefore which provider) this lands in.
            branch = codename(trello_seed(value))
            from_name = True
            is_trello = True
            ticket_source = (mode, value, None)
            if not args.repo:
                spawn_cfg = load_config()
                cands = ticket_repo_candidates(mode, value, spawn_cfg)
                args.repo = _route_by_ticket(value, cands, spawn_cfg) or args.repo
        elif mode == "gh-issue":
            # `value` is the issue number; the worktree lands on `issue-<N>` and
            # the spawned Claude reads the issue via `gh issue view`, then renames
            # the branch + workspace to append a title slug (see
            # `_github_issue_prompt`). `nwo_hint` (URL form) routes to the right
            # repo below; the `i#N`/`gh#N` shorthand relies on --repo/cwd.
            branch = f"issue-{value}"
            from_name = True
            is_gh_issue = True
            gh_issue_value = value
            # No `claude mcp list` pre-flight — the transport is the `gh` CLI, not
            # an MCP. Seeded below: the URL form's `nwo_hint` routes to a repo a
            # few lines down, and that repo is what decides the provider.
            ticket_source = (mode, value, nwo_hint)
        elif mode == "linear":
            branch = value.lower()
            from_name = True
            is_linear = True
            if not args.repo:
                spawn_cfg = load_config()
                cands = ticket_repo_candidates(mode, value, spawn_cfg)
                args.repo = _route_by_ticket(value, cands, spawn_cfg) or args.repo
            # Seeded below — the resolved provider picks Linear's prompt or
            # Jira's, since both share the `[A-Z]{2,6}-N` identifier shape and so
            # land in this one mode. No `claude mcp list` pre-flight for either:
            # the probe connects to each server to health-check it, and a
            # claude.ai-managed connector handshakes asynchronously, so it
            # reported Linear absent while it was live and the spawn silently
            # downgraded to a plain branch. `linear.txt` and `jira.txt`
            # both carry the retry-then-STOP step that handles a truly-absent MCP.
            #
            # ponytail: a Jira project key with digits or >6 letters won't match
            # LINEAR_RE_CI, so a *bare* one neither seeds a prompt nor routes to a
            # repo — it falls to plain branch mode (worktree still created, just
            # unseeded and cwd-routed). Widening the bare-form regex reclassifies
            # plain branches like `feature2-1` as tickets, so it stays as-is; the
            # issue-URL route sidesteps it entirely (positional key, no shape
            # guard) and seeds the prompt, though `find_repos_by_ticket_key` still
            # gates routing on the same regex.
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
        # The provider is resolved **per repo** (`repo_tickets`, which walks repo
        # → org → global), never from the global `tickets` block alone, and only
        # here — after every routing hop above has settled `args.repo`. Both
        # halves are load-bearing and each one alone was a bug:
        #   * A global-only read (`tickets()`) sees "none" for the common shape
        #     where the provider is declared on an `org` block, or on the repo
        #     itself. Every ticket spawn into such a repo silently lost its
        #     fetch+rename prompt and came up on a bare codename branch knowing
        #     nothing about the card.
        #   * Reading it any earlier resolves the *cwd's* repo, not the target:
        #     a `gh-issue` URL routes via `nwo_hint` a few lines above this, and
        #     Trello/Linear route via `_route_by_ticket` inside their branches.
        # `_repo_entry_or_none` is the non-raising resolver — an unroutable repo
        # just falls through to the plan-only fallback below rather than aborting
        # a spawn that is otherwise fine.
        provider = repo_tickets(load_config(), _repo_entry_or_none(args.repo))
        builder = _TICKET_PROMPTS.get((mode, provider))
        if builder is not None:
            seeded_prompt = builder(branch, value, nwo_hint)
        else:
            # No fetch prompt (provider mismatch, or `tickets: none`) — hand the
            # session the link instead of nothing. See `_plan_only_prompt`.
            ticket_ref = _issue_ref(value, nwo_hint) if mode == "gh-issue" else value

    # --name with --repo (no --cwd) → new prefixed branch (from_name path).
    # --name with --cwd → workspace-at-path, no branch (handled in cwd dispatch).
    if args.name and args.repo and not cwd:
        branch = args.name
        from_name = True

    if prompt is None:
        prompt = seeded_prompt

    # The repo's sidebar tag, applied to `ws_name` once below. Resolved per
    # branch rather than at the single naming seam because only these branches
    # know a repo was actually determined — a `--cwd` with no `--repo` has none,
    # and guessing one from the spawn process's cwd would tag the workspace with
    # whichever repo the user happened to be standing in.
    sidebar_tag = ""
    untrusted = False
    if skill:
        try:
            wt, skill_prompt = resolve_skill(skill, args.repo)
        except ValueError as e:
            return _die(str(e))
        if cwd:
            wt = Path(cwd).expanduser().resolve()
        if not short:
            short = slugify(skill)
        sidebar_tag = (_repo_entry_or_none(args.repo) or {}).get("sidebar_tag", "")
        if prompt is None:
            prompt = skill_prompt
        attached_wt = True
        branch_display = None
        untrusted = _foreign_tree(wt)
    elif cwd and not branch and not pr_num:
        wt = Path(cwd).expanduser().resolve()
        if not short:
            short = slugify(wt.name)
        attached_wt = True
        branch_display = None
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

        # Re-resolved (already succeeded once inside resolve_worktree above) —
        # cheap, and gives the plan/actions prompt builders below the repo
        # entry needed to resolve `skills.plan` / `skills.actions`.
        repo_cfg = select_repo(args.repo)
        sidebar_tag = repo_cfg.get("sidebar_tag", "")
        if not short:
            # Name the workspace by the same branch-derived label the daemon
            # re-asserts each tick, so the spawn name agrees with reconcile and
            # the path/name dedup below (no one-tick flip after creation).
            prefix = repo_cfg.get("branch_prefix", "")
            short = branch_label(branch, prefix)
        branch_display = branch

        pr_info: dict | None = None
        if pr_num:
            try:
                pr_info = fetch_pr_info(pr_num, wt)
            except Exception:
                pr_info = None
        else:
            # Actions mode synthesizes a fresh `ci-...` branch, so query the
            # PR against the run's original headBranch instead.
            pr_lookup_branch = actions_head_branch or branch
            pr_info = pr_for_branch(
                pr_lookup_branch, wt, self_user_for_host(origin_host(wt))
            )
            if pr_info is not None:
                pr_num = str(pr_info["number"])
                author = _pr_author(pr_info)
                print(
                    f"note: open PR #{pr_num} exists for branch "
                    f"{pr_lookup_branch!r}: {pr_info.get('title', '')} by "
                    f"@{author} ({pr_info.get('url', '')})",
                    file=sys.stderr,
                )

        # A `--pr` whose fetch failed has an unknown author: treat it as foreign.
        if pr_num and pr_info is None:
            untrusted = True
        elif pr_info is not None:
            untrusted = _untrusted_head(pr_info, self_user_for_host(origin_host(wt)))
        elif actions_run_info is None:
            # No open PR, or gh could not say: `pr_for_branch` answers None for
            # both, so ask about every PR on the head instead.
            untrusted = head_is_foreign(branch, wt, self_user_for_host(origin_host(wt)))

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
            pr_info
            or is_linear
            or is_slack
            or is_trello
            or is_gh_issue
            or args.context
            or args.claude_addendum
        ):
            # Plan-only fires only when there's something to study first: a PR,
            # a Linear ticket, inherited `--context`, or an explicit `-- <text>`
            # task. A blank worktree (`cockpit new <name> --repo <repo>` with
            # none of those) is ready to work on, so it gets no seeded guidance —
            # any configured `prompt_prefix` (e.g. a session-setup skill) still
            # rides via `claude_command()`, and the user states the task live.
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

    # Same tag the daemon's `Worktree.workspace_name` applies, for the same
    # reason the label above is branch-derived: reconcile must agree with the
    # spawn or it renames the workspace one tick after creation.
    ws_name = tag_workspace_name(short, sidebar_tag)
    require_workspace_binary()
    ws_refs = workspace_names()  # {ref: name}
    # Match by name, then by worktree path. The path match catches a workspace
    # the daemon spawned for this worktree under a different slug. A name match
    # must also sit at this worktree: the label drops the branch prefix and a
    # ticket token, so a coworker's `fix-login` names the user's own
    # `khivi/fix-login` session, and the prompt would be typed into it.
    existing_ref = next((ref for ref, n in ws_refs.items() if n == ws_name), None)
    if wt is not None:
        try:
            resolved_wt = wt.resolve()
            at_wt = {
                ref
                for ref, cwd in workspace_cwds(include_self=True).items()
                if cwd.resolve() == resolved_wt
            }
        except Exception:
            at_wt = set()  # cannot verify: never attach by name alone
        if existing_ref not in at_wt:
            existing_ref = next(iter(sorted(at_wt)), None)
            if existing_ref is not None:
                ws_name = ws_refs.get(existing_ref, ws_name)
    attached_ws = existing_ref is not None
    if existing_ref is None:
        # A configured `prompt_prefix` (e.g. a session-setup slash command)
        # rides in as the initial turn; the task body, if any, is delivered as
        # a SEPARATE second submission so the two don't collapse onto one
        # slash-command line.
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
        if new_ref is not None:
            repo_entry = _repo_entry_or_none(args.repo) or {}
            set_session_color(new_ref, repo_entry.get("sidebar_color"))
        if new_ref is not None and followup:
            deliver_followup(new_ref, followup, cwd=wt)
    elif prompt:
        # The worktree's Claude is already running, so the prompt can't ride in
        # on `--command`. Deliver it into the live session: type the text into
        # the workspace's terminal surface, then submit with Enter. Without
        # this, re-spawning onto an existing workspace silently drops the
        # PR-action / plan / `-- <text>` / context prompt.
        # Through `deliver_followup`, not a raw send pair: it is the one place
        # a non-gated delivery collapses the text to a single line, and without
        # that a multi-line prompt submits its first fragment as a truncated
        # instruction of its own. It also brings the readiness wait and the
        # logged-not-raised send failure this call site had neither of.
        # A failed delivery still exits 0: the attach succeeded, and two of
        # `deliver_followup`'s three failures queue the body for the daemon.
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

    if attached_wt and attached_ws:
        prefix = f"attached existing workspace {ws_name} at {wt}"
    else:
        prefix = f"workspace {ws_name} spawned at {wt}"
    suffix = f" on {branch_display}" if branch_display else " (no worktree)"
    print(f"{prefix}{suffix}")

    # Mark the issue "work started" with the configured `tickets.start_label`
    # (opt-in; the one spawn-time GitHub write). Best-effort: a failed label
    # never blocks the spawn. Run inside the worktree so `gh` infers the repo.
    if is_gh_issue and gh_issue_value and wt is not None:
        start_label = github_start_label(repo_entry=_repo_entry_or_none(args.repo))
        if start_label and add_label(
            f"#{gh_issue_value}", start_label, repo_dir=str(wt)
        ):
            print(f"note: labeled issue #{gh_issue_value} '{start_label}'")

    _unhide_spawn_target(wt)
    kick_running(quiet=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
