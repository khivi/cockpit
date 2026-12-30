"""GitHub (gh CLI + GraphQL) helpers and the PR dataclass."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from . import run
from .constants import MAIN_BRANCHES
from .git import origin_host, slugify

# A synthesized trunk-headed-PR branch (`pr-<N>-<slug>`, see `pr_worktree_branch`).
# The `\d+` capture is the PR number the daemon rejoins to GitHub by (the head
# ref is `main`, so headRefName can't be the join key). A user's own branches
# carry the `branch_prefix` (e.g. `khivi/pr-…`) and so never match this.
_SYNTH_PR_BRANCH_RE = re.compile(r"^pr-(\d+)-")


def pr_worktree_branch(
    number: int | str, head_ref: str, base_ref: str, *, foreign_fork: bool = False
) -> str:
    """Local worktree/branch identity for a PR.

    Normally a PR's head is a dedicated feature branch, used verbatim as the
    worktree branch AND as GitHub's join key (`headRefName`). A PR whose head
    IS the trunk (`main`/`master` — a "merge main into <feature>" PR) can't:
    checking out `main` clobbers the local trunk and collapses onto the primary
    checkout, so the worktree gets no distinct branch, row, or label.

    For a trunk-headed PR, synthesize `pr-<N>-<base-slug>` — a distinct,
    trunk-safe branch that (a) carries the PR number so the daemon rejoins it to
    GitHub by number (`_relevant_pr_query`), and (b) whose `branch_label` strips
    the leading `pr-<N>-` token, so the workspace reads as the base feature it
    merges into (`feature/new_onboarding` → `new-onboarding`).

    A `foreign_fork` head (cross-repo, not the user's) is synthesized the same
    way from its own name: used verbatim it could match a local branch the user
    owns, and the PR fetch would then fast-forward that branch onto the fork.
    """
    if foreign_fork:
        slug = slugify(head_ref.rsplit("/", 1)[-1])
        return f"pr-{number}-{slug}" if slug else f"pr-{number}"
    if head_ref not in MAIN_BRANCHES:
        return head_ref
    slug = slugify(base_ref.rsplit("/", 1)[-1]) if base_ref else ""
    return f"pr-{number}-{slug}" if slug else f"pr-{number}"


def require_gh() -> None:
    """Exit cleanly with a one-liner if the gh CLI is not on PATH.

    Mirrors `lib.cmux.require_workspace_binary`: surfaces a structured
    install hint at startup instead of letting a cryptic FileNotFoundError
    surface deep inside a daemon cycle.
    """
    try:
        subprocess.run(["gh", "--version"], capture_output=True, check=False)
    except FileNotFoundError:
        print(
            "cockpit: `gh` CLI not found on PATH — install from https://cli.github.com",
            file=sys.stderr,
        )
        sys.exit(2)


def gh_env(host: str) -> dict[str, str] | None:
    """Child environment pinning `gh` to `host`, or None to leave it alone.

    `gh pr view` / `gh repo view` infer the host from the cwd's origin remote.
    `gh api` — graphql and REST paths alike — does NOT: it answers on the
    default host with HTTP 200 and an empty result set, indistinguishable from
    a repo with nothing to report. `--repo <owner>/<name>` has the same
    blindness, since it overrides cwd detection outright.

    `GH_HOST` in the child covers all three argv shapes where `--hostname`
    covers only `api`, and stays per-call — set on the daemon process it would
    redirect every github.com repo. An empty `host` returns None, so a
    github.com call path is byte-identical to one that never knew about hosts.
    """
    return {**os.environ, "GH_HOST": host} if host else None


def gh_json(args: list[str], *, host: str = "") -> dict | list:
    data: dict | list = json.loads(run(["gh", *args], env=gh_env(host)))
    return data


def default_branch(repo: Path) -> str:
    """GitHub default branch for `repo`, with git symbolic-ref fallback when offline."""
    res = subprocess.run(
        [
            "gh",
            "repo",
            "view",
            "--json",
            "defaultBranchRef",
            "--jq",
            ".defaultBranchRef.name",
        ],
        capture_output=True,
        text=True,
        cwd=repo,
    )
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    out = run(
        ["git", "-C", str(repo), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        check=False,
    ).strip()
    return out.removeprefix("origin/") if out else "main"


@cache
def gh_self_user(host: str = "") -> str:
    """Resolve the current authenticated GitHub user via `gh api user`.

    Cockpit does not hardcode usernames; cycle() needs it to distinguish
    self-authored PRs from coworker PRs.

    Per host, because the login is per host: one account on github.com and
    another on an enterprise tenant would otherwise make every PR on the second
    read as a coworker's, which silences its nudge and seeds a review prompt
    instead of an author one. Cached per host — one token, one login.
    """
    return run(["gh", "api", "user", "--jq", ".login"], env=gh_env(host)).strip()


def self_user_for_host(host: str) -> str:
    """`gh_self_user(host)`, or "" when that host cannot answer.

    A repo pass must not abort because one tenant's token expired, so callers
    fall back to the process-wide login. That direction is the conservative
    one: an unrecognised login reaps and nudges less, never more.
    """
    try:
        return gh_self_user(host)
    except RuntimeError:
        return ""


# GitHub's search API matches NOTHING for a `merged:>=<date>` older than the
# Unix epoch, and reports it as an ordinary zero-result page rather than an
# error — indistinguishable from "this repo has no merged PRs". Expressing "all
# time" as a large `cutoff_days` therefore silently disabled the whole
# branch-ref reaper; every caller's window is clamped to this floor instead.
_SEARCH_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

_MERGED_BRANCHES_QUERY = (
    "query ($search: String!, $cursor: String) {\n"
    "  search(query: $search, type: ISSUE, first: 100, after: $cursor) {\n"
    "    pageInfo { endCursor hasNextPage }\n"
    "    nodes { ... on PullRequest { number headRefName headRefOid } }\n"
    "  }\n"
    "}"
)


def fetch_merged_branches(
    owner: str,
    name: str,
    *,
    cutoff_days: int = 14,
    max_pages: int = 10,
    host: str = "",
) -> dict[str, str]:
    """Map branch → head SHA at merge for PRs merged in the last `cutoff_days`.

    Empty dict on gh failure. `headRefOid` is the commit the PR pointed at when
    it merged; callers use it to distinguish "branch unchanged since merge"
    from "branch advanced after merge", which `git cherry` cannot do for
    squash-merged PRs (the squash collapses N commits into 1 with a combined
    patch-id that matches none of the originals).

    Paginated server-side via the `merged:>=<date>` search qualifier so the
    window scales with merge cadence — a fixed limit dropped the user's own
    freshly-merged PRs out of the autoclose set on high-cadence repos. The
    `max_pages` cap (10 × 100 = 1 000 PRs) keeps a runaway repo from
    monopolizing the tick.

    A `cutoff_days` large enough to mean "all time" is clamped to the epoch, see
    `_SEARCH_EPOCH`.

    When a branch has been reused across multiple merged PRs (e.g. a branch was
    deleted post-merge then re-created for follow-up work), keep the highest PR
    number — that is the most recent merge, and its headRefOid is the only one
    that should gate autoclose.
    """
    window_start = datetime.now(UTC) - timedelta(days=cutoff_days)
    cutoff = max(window_start, _SEARCH_EPOCH).strftime("%Y-%m-%d")
    search = f"repo:{owner}/{name} is:pr is:merged merged:>={cutoff}"
    latest: dict[str, tuple[int, str]] = {}
    cursor: str | None = None
    for _ in range(max_pages):
        variables: dict[str, str] = {"search": search}
        if cursor:
            variables["cursor"] = cursor
        try:
            data = _graphql(_MERGED_BRANCHES_QUERY, variables, host)
        except RuntimeError:
            return {}
        try:
            page = data["data"]["search"]
            for node in page["nodes"]:
                if not node:
                    continue
                branch = node["headRefName"]
                num = node["number"]
                oid = node["headRefOid"]
                if branch not in latest or num > latest[branch][0]:
                    latest[branch] = (num, oid)
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                break
            cursor = info["endCursor"]
        except (KeyError, TypeError):
            return {}
    return {branch: oid for branch, (_, oid) in latest.items()}


_OPEN_PR_HEADS_QUERY = (
    "query ($search: String!, $cursor: String) {\n"
    "  search(query: $search, type: ISSUE, first: 100, after: $cursor) {\n"
    "    pageInfo { endCursor hasNextPage }\n"
    "    nodes { ... on PullRequest { number headRefName baseRefName "
    "isCrossRepository author { login } authorAssociation } }\n"
    "  }\n"
    "}"
)


# Dependabot's author login varies by API surface: GraphQL `author.login`
# (what `list_open_pr_heads` reads) returns bare `dependabot`; REST returns
# `app/dependabot`; older payloads use `dependabot[bot]`. Match all three.
_DEPENDABOT_LOGINS = {"dependabot", "dependabot[bot]", "app/dependabot"}


def _foreign_fork(node: dict, author: str, self_user: str) -> bool:
    """A cross-repo PR the user did not author. An unknown login counts as not
    the user's, which only costs a synthesized branch name."""
    if not node.get("isCrossRepository"):
        return False
    return not self_user or author.casefold() != self_user.casefold()


def is_dependabot(login: str) -> bool:
    """True if `login` is Dependabot under any of gh's login spellings."""
    return login in _DEPENDABOT_LOGINS


@dataclass(frozen=True)
class OpenPRHead:
    """Minimal identity for an open PR: enough to fetch its head and decide
    whether a review worktree already exists. Deliberately lighter than `PR` —
    the `review_prs` spawn decision only needs (number, branch, author,
    author_association).
    """

    number: int
    branch: str
    author: str
    # GitHub's relationship of `author` to this repo (e.g. "OWNER", "MEMBER",
    # "COLLABORATOR", "CONTRIBUTOR", "NONE"). Empty string when the API omits
    # it (mirrors the null-author "" contract). Used by the `review_prs` spawn
    # gate to skip external contributors by default — see cycle.py.
    author_association: str = ""


def list_open_pr_heads(
    owner: str, name: str, *, host: str = "", self_user: str = ""
) -> list[OpenPRHead]:
    """Every open PR in the repo as (number, head branch, author login,
    authorAssociation).

    Used only by the per-repo `review_prs` spawn decision in the daemon's slow
    tick — the daemon's normal PR query is `author:self` plus per-worktree
    aliases, so other-authored PRs without a local worktree are invisible to it
    without this. Truly uncapped by intent: the pagination loop runs until
    `hasNextPage` is false. GitHub's search API itself caps a single query at
    1 000 results, so the loop always terminates without a page ceiling.

    A null author (bot/Copilot) is reported as "" so the caller can skip or
    include it explicitly. Raises RuntimeError on a failed or malformed fetch;
    the caller warns and spawns nothing that cycle.
    """
    search = f"repo:{owner}/{name} is:pr is:open"
    out: list[OpenPRHead] = []
    cursor: str | None = None
    while True:
        variables: dict[str, str] = {"search": search}
        if cursor:
            variables["cursor"] = cursor
        data = _graphql(_OPEN_PR_HEADS_QUERY, variables, host)
        try:
            page = data["data"]["search"]
            for node in page["nodes"]:
                if not node:
                    continue
                author = (node.get("author") or {}).get("login") or ""
                association = node.get("authorAssociation") or ""
                branch = pr_worktree_branch(
                    node["number"],
                    node["headRefName"],
                    node.get("baseRefName") or "",
                    foreign_fork=_foreign_fork(node, author, self_user),
                )
                out.append(OpenPRHead(node["number"], branch, author, association))
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                break
            cursor = info["endCursor"]
        except (KeyError, TypeError) as e:
            raise RuntimeError(f"malformed open-PR response: {e!r}") from e
    return out


def pr_for_branch(branch: str, repo_dir: Path, self_user: str) -> dict | None:
    """Return {number,title,author,url} for an open PR on `branch`, else None.

    A head name alone also matches someone else's fork PR (a fork opened from
    its own `main`, say), whose title would then seed the user's session. Those
    rows are skipped, as `_pr_from_node` drops them."""
    res = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "open",
            "--limit",
            "20",
            "--json",
            "number,title,author,url,isCrossRepository",
        ],
        capture_output=True,
        text=True,
        cwd=str(repo_dir),
    )
    if res.returncode != 0:
        return None
    try:
        rows = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    return next(
        (
            row
            for row in rows
            if not _foreign_fork(
                row, ((row.get("author") or {}).get("login") or ""), self_user
            )
        ),
        None,
    )


def head_is_foreign(branch: str, repo_dir: Path, self_user: str) -> bool:
    """Whether any PR on head `branch`, in any state, is someone else's.

    Gates a session launched with no PR payload in hand (orphan respawn, the
    TUI `f` fallback): a foreign head must get review mode so its project
    `.claude/` hooks never load. Fails closed — an unknown login or a failed
    lookup counts as foreign, as `spawn._untrusted_head` does. So does a
    detached worktree: `--head ""` would match every PR. A trunk branch is
    never foreign: `pr_worktree_branch` renames a trunk-headed PR, so a local
    `main` is the user's even when a fork opened a PR from its own `main`.
    """
    if branch in MAIN_BRANCHES:
        return False
    if not self_user or not branch:
        return True
    res = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all",
            "--limit",
            "100",
            "--json",
            "author",
        ],
        capture_output=True,
        text=True,
        cwd=str(repo_dir),
    )
    if res.returncode != 0:
        return True
    try:
        rows = json.loads(res.stdout)
    except json.JSONDecodeError:
        return True
    me = self_user.casefold()
    return any(
        ((row.get("author") or {}).get("login") or "").casefold() != me for row in rows
    )


def fetch_pr_state_for_branch(branch: str, repo_dir: Path) -> dict | None:
    """Newest PR on `branch` as `{state, number}`, ANY state — or None.

    The any-state companion to `pr_for_branch` (open-only). The manual-close
    path (`teardown.probe_blockers`) uses it to recognize an out-of-band squash-
    or rebase-merge the slow tick never cached as MERGED: `gh pr list --state
    all` reports `state == "MERGED"` regardless of merge strategy, where
    `count_unlanded` cannot — a squash collapses N commits into
    originals, so the branch false-reads as unlanded and hard-blocks a close
    one upstream commit whose sha is new and whose patch-id matches none of the
    that `--force` can't override. One `gh` call, on a deliberate keypress only
    — never on a tick. None on gh failure / unparsable output / no PR, so the
    caller degrades to the git-based unlanded count.
    """
    res = subprocess.run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all",
            "--limit",
            "1",
            "--json",
            "state,number,headRefOid",
        ],
        capture_output=True,
        text=True,
        cwd=str(repo_dir),
    )
    if res.returncode != 0:
        return None
    try:
        rows = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    return rows[0] if rows else None


def fetch_pr_info(pr_num: str, repo_dir: Path | None = None) -> dict:
    """Fetch {number, title, author, url, headRefName} for a PR."""
    fields = "number,title,author,url,headRefName"
    if repo_dir:
        result = subprocess.run(
            ["gh", "pr", "view", pr_num, "--json", fields],
            capture_output=True,
            text=True,
            cwd=str(repo_dir),
        )
        if result.returncode != 0:
            raise RuntimeError(f"gh pr view failed: {result.stderr.strip()}")
        pr_data: dict = json.loads(result.stdout)
        return pr_data
    data = gh_json(["pr", "view", pr_num, "--json", fields])
    assert isinstance(data, dict)  # noqa: S101 - mypy narrow, not a runtime check
    return data


def fetch_run_info(
    run_id: str, repo_dir: Path | None = None, *, nwo: str | None = None, host: str = ""
) -> dict:
    """Fetch `{databaseId, headBranch, headSha, workflowName, displayTitle,
    conclusion, status, event, url, jobs[]}` for a GitHub Actions run.

    Pass `nwo` (`<owner>/<repo>`) when calling from outside the repo tree —
    the gh call is then routed with `-R <nwo>` so it works without a cwd, and
    `host` (`gh_env`) so `-R` resolves on that host rather than github.com.
    Each entry in `jobs[]` carries `{databaseId, name, conclusion, status, url}`.
    """
    fields = (
        "databaseId,headBranch,headSha,workflowName,displayTitle,"
        "conclusion,status,event,url,jobs"
    )
    args = ["run", "view", run_id, "--json", fields]
    if nwo:
        args = ["-R", nwo, *args]
    cwd = str(repo_dir) if repo_dir else None
    result = subprocess.run(
        ["gh", *args], capture_output=True, text=True, cwd=cwd, env=gh_env(host)
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh run view failed: {result.stderr.strip()}")
    run_data: dict = json.loads(result.stdout)
    return run_data


def resolve_pr_branch(pr_num: str, repo_dir: Path | None = None) -> str:
    """Resolve a PR number to its head branch name via gh CLI.

    When `repo_dir` is given, both gh calls run with that as cwd and with its
    origin's host stated (`gh_env`): `-R <owner>/<name>` ignores the cwd, so on
    a tenant repo it would otherwise read a same-named github.com PR.
    """
    cwd = str(repo_dir) if repo_dir else None
    host = origin_host(repo_dir) if repo_dir else ""
    env = gh_env(host)

    def _gh(args: list[str]) -> str:
        res = subprocess.run(
            ["gh", *args], capture_output=True, text=True, cwd=cwd, env=env
        )
        return res.stdout.strip()

    nwo = _gh(["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    if not nwo:
        raise RuntimeError(f"could not resolve repo for PR #{pr_num}")
    out = _gh(
        [
            "-R",
            nwo,
            "pr",
            "view",
            pr_num,
            "--json",
            "headRefName,baseRefName,number,isCrossRepository,author",
        ]
    )
    if not out:
        raise RuntimeError(f"could not resolve PR #{pr_num} to a branch via gh")
    data = json.loads(out)
    author = (data.get("author") or {}).get("login") or ""
    me = self_user_for_host(host) if repo_dir else ""
    # Trunk-headed and foreign fork PRs get a synthesized `pr-<N>-<slug>` branch
    # — see `pr_worktree_branch`. The head ref is used verbatim otherwise.
    return pr_worktree_branch(
        data["number"],
        data["headRefName"],
        data.get("baseRefName") or "",
        foreign_fork=_foreign_fork(data, author, me),
    )


def pr_body(repo_dir: Path, number: int) -> str:
    """A PR's body via `gh` (cwd = the worktree, so gh resolves the repo from its
    git remote). Empty on any failure — callers degrade gracefully. Used to open
    the exact Linear footer link (the `tickets: linear` provider's `ticket_url`),
    where the canonical URL can't be hand-constructed from the id alone."""
    res = subprocess.run(
        ["gh", "pr", "view", str(number), "--json", "body", "-q", ".body"],
        capture_output=True,
        text=True,
        cwd=str(repo_dir),
    )
    return res.stdout if res.returncode == 0 else ""


def branch_dismisses_stale_reviews(
    repo_nwo_str: str,
    branch: str,
    *,
    repo_dir: str | Path | None = None,
    host: str = "",
) -> bool | None:
    """Whether a **ruleset** on `branch` dismisses stale approvals on push.
    True/False, or None when it couldn't be determined.

    The GraphQL `branchProtectionRule.dismissesStaleReviews` that `PR` carries
    only covers **classic** branch protection. Rulesets are a separate, newer
    mechanism carrying the same setting as `dismiss_stale_reviews_on_push`, and a
    repo using only rulesets reports `branchProtectionRule: null` — so the
    classic field reads False and the approval-protecting gate silently opens.
    (khivi/cockpit is itself such a repo, which is how this was caught.)

    `rules/branches/{branch}` returns the *merged* effective rules from every
    ruleset that applies, so this is one call rather than a per-ruleset fan-out.
    """
    if not repo_nwo_str or not branch:
        return None
    try:
        res = subprocess.run(
            ["gh", "api", f"repos/{repo_nwo_str}/rules/branches/{branch}"],
            capture_output=True,
            text=True,
            cwd=str(repo_dir) if repo_dir else None,
            env=gh_env(host),
        )
    except (FileNotFoundError, OSError):
        return None
    if res.returncode != 0:
        return None
    try:
        rules = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return None
    if not isinstance(rules, list):
        return None
    return any(
        (r.get("parameters") or {}).get("dismiss_stale_reviews_on_push")
        for r in rules
        if isinstance(r, dict) and r.get("type") == "pull_request"
    )


_UPDATE_BRANCH_MUTATION = """
mutation($id: ID!, $oid: GitObjectID!, $method: PullRequestBranchUpdateMethod!) {
  updatePullRequestBranch(
    input: {pullRequestId: $id, expectedHeadOid: $oid, updateMethod: $method}
  ) { pullRequest { headRefOid } }
}
"""


def update_pull_request_branch(
    node_id: str,
    expected_head_oid: str,
    *,
    method: str = "REBASE",
    repo_dir: str | Path | None = None,
    host: str = "",
) -> tuple[bool, str]:
    """Bring a PR's head up to date with its base, server-side — GitHub's own
    "Update branch" button (`updatePullRequestBranch`). Returns (ok, detail).

    This is deliberately *not* a local `git rebase` + force-push. GitHub performs
    the update on its own refs, so the daemon never touches the worktree: there
    is no window where a conflicted rebase leaves a `rebase-merge` state behind
    (which would read as dirty to `worktree_state_blockers` and wedge teardown),
    and no force-push originating from an unattended process.

    `expected_head_oid` is a compare-and-swap — the `--force-with-lease`
    equivalent. A head that moved since the cycle's fetch fails the mutation
    rather than clobbering the push we didn't see, which is what makes this safe
    to run unattended.

    `method` is REBASE (rewrites the head onto base — linear history, and the
    local worktree diverges) or MERGE (adds a merge commit — the local worktree
    fast-forwards). The caller owns the policy; this just performs the call.
    Never raises.
    """
    if not node_id or not expected_head_oid:
        return False, "missing node id or head oid"
    try:
        res = subprocess.run(
            [
                "gh",
                "api",
                "graphql",
                "-f",
                f"query={_UPDATE_BRANCH_MUTATION}",
                "-f",
                f"id={node_id}",
                "-f",
                f"oid={expected_head_oid}",
                "-f",
                f"method={method}",
            ],
            capture_output=True,
            text=True,
            cwd=str(repo_dir) if repo_dir else None,
            env=gh_env(host),
        )
    except (FileNotFoundError, OSError) as exc:
        return False, str(exc)
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip()
        return False, err.splitlines()[-1] if err else "gh failed"
    # `gh api graphql` exits 0 on a GraphQL-level error payload, so the errors
    # array is the real verdict — a stale `expectedHeadOid` lands here, not above.
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return False, "unparsable response"
    if data.get("errors"):
        return False, str(data["errors"][0].get("message") or "graphql error")
    new_oid = (
        ((data.get("data") or {}).get("updatePullRequestBranch") or {}).get(
            "pullRequest"
        )
        or {}
    ).get("headRefOid") or ""
    return True, new_oid


def repo_identity(repo_dir: Path) -> tuple[str, str, str]:
    """(owner, name, host) from one `gh repo view` run inside repo_dir; host is
    "" for github.com.

    Owner, name and host must come from the same resolver. gh resolves an
    `~/.ssh/config` alias remote (`ghe:Eng/pkg.git`) to its tenant, which
    `origin_host`'s regexes cannot, and pairing the tenant's owner/name with
    github.com would query a same-named repo there. `origin_host` is the
    fallback only when gh reports no url."""
    out = subprocess.run(
        ["gh", "repo", "view", "--json", "owner,name,url"],
        capture_output=True,
        text=True,
        cwd=str(repo_dir),
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh repo view failed in {repo_dir}: {out.stderr.strip()}")
    data = json.loads(out.stdout)
    url_host = (urlsplit(data.get("url") or "").hostname or "").lower()
    if not url_host:
        host = origin_host(repo_dir)
    else:
        host = "" if url_host == "github.com" else url_host
    return data["owner"]["login"], data["name"], host


def repo_nwo(repo_dir: Path) -> tuple[str, str]:
    """(owner, name) from `gh repo view` run inside repo_dir."""
    owner, name, _host = repo_identity(repo_dir)
    return owner, name


# The `display_issue` categories that warrant a nudge (and the TUI 🔔). A PR
# whose issue is none of these — `approved`, `clean`, `changes-requested` — is
# never nudged. Lives here, next to `PR.nudge_issue`, so the model is the single
# authority; `cycle` imports it rather than declaring its own copy.
ACTIONABLE_ISSUES = frozenset({"ci", "comments", "conflicts"})
# Keys MUST cover `ACTIONABLE_ISSUES`, the values the `pr-nudge` cell can hold.
ACTION_TEXT = {
    "ci": "CI failing",
    "comments": "unresolved comments",
    "conflicts": "merge conflict",
}


@dataclass
class PR:
    number: int
    title: str
    branch: str
    url: str
    author: str
    is_draft: bool
    review_decision: str
    mergeable: str
    ci: str
    unaddressed: int
    total_from_others: int
    state: str = "OPEN"
    merged_at: str | None = None
    updated_at: str = ""
    # PR description. Carried for the `Linear:` footer that maps a PR to the
    # ticket(s) it delivers (see lib.linear.parse_linear_footers / the devdone
    # pill). Empty when unfetched — only the relevant-PR query selects it.
    body: str = ""
    head_oid: str | None = None
    # The branch this PR merges INTO (GraphQL `baseRefName`), e.g. main / stage /
    # prod. Drives the footer ahead/staleness count so a PR targeting a non-default
    # base is measured against its own base, not the repo's `origin/HEAD`. Empty
    # when unfetched (light query) — callers fall back to the repo default base.
    base: str = ""
    # True when `author` is the `gh` auth login. Set at construction (the query
    # layer knows `self_user`); defaults True so a hand-built PR keeps the
    # author-mode behaviour. Read by `nudge_issue` — a coworker's PR is never
    # nudged, because its CI, conflicts, and review threads are not mine to fix.
    mine: bool = True
    # GraphQL node id — the `pullRequestId` `update_pull_request_branch` mutates.
    # Empty when unfetched (light query), which reads as "can't update".
    node_id: str = ""
    # GraphQL `mergeStateStatus`. "BEHIND" means the base has moved AND the repo
    # requires branches to be up to date before merging — the two conditions
    # together, which is why this and not the local `behind_of_base` count drives
    # `stale_vs_base`: falling behind is harmless without the branch-protection
    # rule. GitHub returns "UNKNOWN" without push access, which reads as not stale.
    merge_state: str = ""
    # GraphQL `viewerCanUpdateBranch` — GitHub's own verdict on whether the auth
    # user may update this head. Defaults False so a hand-built PR is never
    # updated by a caller that didn't ask GitHub.
    can_update_branch: bool = False
    # The base's `dismissesStaleReviews` protection rule. Load-bearing for the
    # approved case: updating an approved PR's branch under this rule *discards*
    # the approval, turning a mergeable PR into one awaiting re-review. See
    # `update_branch_skip_reason`.
    dismisses_stale_reviews: bool = False

    @property
    def stale_vs_base(self) -> bool:
        """True when GitHub reports the head behind a base that requires
        up-to-date branches — i.e. this PR cannot merge until it is updated.
        """
        return self.merge_state == "BEHIND"

    def update_branch_skip_reason(self, *, dismisses: bool | None = None) -> str:
        """Why auto-updating this PR's branch would be wrong, or "" when it's
        safe. The single authority for the decision, so the daemon's log line
        and the gate can't disagree (the `_idle_skip_reason` pattern).

        The dismissal clause is the one that isn't obvious: an approved PR under
        that rule loses its approval the moment any commit lands on the head, so
        "update the approved PRs so they can merge" would make them
        *un*-mergeable. Leaving it stale for a human to update deliberately is
        strictly better.

        `dismisses` overrides `self.dismisses_stale_reviews`, which reads only
        **classic** branch protection. The caller resolves rulesets too (see
        `branch_dismisses_stale_reviews`) and passes the combined verdict; None
        falls back to the classic field alone, so a hand-built `PR` still gates
        on whatever it was given.
        """
        if self.state != "OPEN":
            return "not open"
        if not self.mine:
            return "not my PR"
        if not self.stale_vs_base:
            return "not behind base"
        if not self.can_update_branch:
            return "github says the branch can't be updated"
        if not self.node_id or not self.head_oid:
            return "no node id / head oid"
        stale_dismissal = (
            self.dismisses_stale_reviews if dismisses is None else dismisses
        )
        if self.review_decision == "APPROVED" and stale_dismissal:
            return "approved, and the base dismisses stale reviews"
        return ""

    @property
    def primary_issue(self) -> str:
        if self.unaddressed > 0 or self.review_decision == "CHANGES_REQUESTED":
            return "comments"
        if self.ci.startswith("failed"):
            return "ci"
        if self.mergeable == "CONFLICTING":
            return "conflicts"
        if self.review_decision == "APPROVED":
            return "approved"
        return "clean"

    @property
    def display_issue(self) -> str:
        if (
            self.primary_issue == "comments"
            and self.unaddressed == 0
            and self.review_decision == "CHANGES_REQUESTED"
        ):
            return "changes-requested"
        return self.primary_issue

    @property
    def nudge_issue(self) -> str:
        """The actionable issue category warranting a nudge, or "" when none.

        Single source for both the slow-tick nudge decision
        (`cycle._refresh_tracked_pills`) and the `pr-nudge` flat cell that drives
        the TUI's 🔔 — so the bell can never disagree with whether a nudge would
        actually fire. A nudge fires only for **my own** OPEN PR whose
        `display_issue` is in `ACTIONABLE_ISSUES`:

        - a merged/closed PR is never actionable (its CI, comments, and conflicts
          can no longer be resolved, so nudging loops forever — the same
          reasoning as the OPEN gate that consumes this);
        - a **coworker's** PR is never actionable *for me*. Its worktree exists
          to review, not to author (`review_prs` auto-spawn, or a manual
          checkout), so "fix the failing CI" / "rebase and force-push" would tell
          a review session to rewrite someone else's branch.
        """
        if (
            self.mine
            and self.state == "OPEN"
            and self.display_issue in ACTIONABLE_ISSUES
        ):
            return self.display_issue
        return ""


_PR_FIELDS = """
  id number title body url isDraft headRefName baseRefName headRefOid mergeable reviewDecision updatedAt state
  mergeStateStatus viewerCanUpdateBranch isCrossRepository
  author { login __typename }
  baseRef { branchProtectionRule { requiredStatusChecks { context } dismissesStaleReviews } }
  reviewThreads(first: 100) {
    nodes {
      isResolved
      comments(first: 100) { nodes { authorAssociation author { login __typename } } }
    }
  }
  reviews(first: 100) { nodes { authorAssociation author { login __typename } state body } }
  commits(last: 1) {
    nodes { commit {
      checkSuites(first: 20) { nodes {
        conclusion
        workflowRun { runNumber event workflow { databaseId } }
        checkRuns(first: 100) { nodes { name status conclusion } }
      } }
      status { contexts { context state } }
    } }
  }
"""

_PR_LIGHT_FIELDS = "number updatedAt"


# Associations that can push to the repo. A comment or review from anyone else
# on the user's own PR is not acted on: it would otherwise trigger a nudge and a
# commit/push-authorized seed (`pr_authority.txt`).
COLLABORATOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def _untrusted_other(node: dict, pr_author: str) -> bool:
    """A comment or review by a human outside COLLABORATOR_ASSOCIATIONS.

    Bots and null authors (Copilot inline comments) stay trusted: posting as a
    Bot needs a GitHub App the repo admin installed."""
    author = node.get("author")
    if not _is_other(author, pr_author) or author is None:
        return False
    if author.get("__typename") == "Bot":
        return False
    return node.get("authorAssociation") not in COLLABORATOR_ASSOCIATIONS


def _is_other(author: dict | None, pr_author: str) -> bool:
    """True when `author` is a reviewer other than the PR author.

    Null authors (e.g. Copilot inline review comments) and bot accounts count
    as "other" — their inline code-review threads are actionable. Bot summary
    reviews (the "I reviewed N files" noise) are filtered out separately in
    the reviews loop of _unaddressed, not here.
    """
    if author is None:
        return True
    login = author.get("login")
    return not login or login != pr_author


def _unaddressed(pr_node: dict, pr_author: str) -> tuple[int, int]:
    """Threads and summary reviews awaiting the PR author's response.

    Returns (unresolved, total).

    An inline review thread is unresolved when it isn't resolved and the last
    comment is from someone other than the author. A reviewer's *summary review*
    (feedback in the review body, no inline thread) is unresolved when their
    most recent review is COMMENTED or CHANGES_REQUESTED with a non-empty body —
    a substantive human review like that should light the comments pill even
    when GitHub's reviewDecision stays REVIEW_REQUIRED (COMMENT-type reviews
    don't flip it to CHANGES_REQUESTED).

    GitHub has no "resolve" button for summary reviews, and commit timestamps
    are unreliable as an addressed-signal (rebases rewrite committedDate;
    pushedDate is frequently null), so the only signal we trust is the
    reviewer's own later review: an APPROVED/DISMISSED most-recent review clears
    their earlier feedback. Bot summary reviews are always excluded — only their
    inline threads (counted above) are actionable.
    """
    total = unresolved = 0
    for t in pr_node["reviewThreads"]["nodes"]:
        # Drop untrusted comments first, so a stranger's reply neither raises a
        # thread nor reads as an answer to a collaborator's comment.
        authors = [
            c.get("author")
            for c in t["comments"]["nodes"]
            if not _untrusted_other(c, pr_author)
        ]
        non_self = [a for a in authors if _is_other(a, pr_author)]
        if not non_self:
            continue
        total += 1
        last = authors[-1] if authors else None
        if not t["isResolved"] and _is_other(last, pr_author):
            unresolved += 1
    latest_review: dict[str, dict] = {}
    for r in pr_node["reviews"]["nodes"]:
        a = r.get("author") or {}
        if a.get("__typename") == "Bot":
            continue
        login = a.get("login")
        if not login or login == pr_author or _untrusted_other(r, pr_author):
            continue
        latest_review[login] = r  # API order is chronological → last wins
    # Count each reviewer once, by their most-recent review only. A later
    # APPROVED/DISMISSED clears earlier feedback, so an earlier substantive
    # review must not inflate `total` — counting every bodied review would let
    # one reviewer's repeated reviews push the denominator past `unresolved`.
    for r in latest_review.values():
        if not (r.get("body") or "").strip():
            continue
        total += 1
        if r.get("state") in ("COMMENTED", "CHANGES_REQUESTED"):
            unresolved += 1
    return unresolved, total


# Review states that constitute a verdict. COMMENTED and PENDING leave the
# previous one standing, which is how GitHub's own reviewDecision reads them.
_DECISION_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})


def _review_decision(pr_node: dict, pr_author: str, only_reviewer: str = "") -> str:
    """GitHub's `reviewDecision`, derived from the reviews when it reports none.

    GitHub returns a **null** decision on PRs that carry a real approval —
    reproducibly where the review requirement comes from a ruleset declaring
    scoped required reviewers — the same rulesets-are-invisible-to-GraphQL trap
    `dismissesStaleReviews` hits. Mapping null straight to REVIEW_REQUIRED threw
    the approval away, so an approved PR never showed the `approved` pill.

    Falls back to each non-author reviewer's most recent *decision* review, with
    CHANGES_REQUESTED winning over APPROVED. A reported decision is trusted
    as-is: it accounts for required counts, code owners and dismissals, none of
    which the review list alone can express. Like GitHub's own decision, the
    fallback ignores reviewers who cannot push: on a public repo anyone can
    submit a review.

    `only_reviewer` (the `self_approval_only` config on a PR I review) replaces
    all of that with that login's own latest verdict, reported decision included.
    """
    if only_reviewer:
        mine = [
            r.get("state")
            for r in pr_node["reviews"]["nodes"]
            if ((r.get("author") or {}).get("login")) == only_reviewer
            and r.get("state") in _DECISION_STATES
        ]
        last = mine[-1] if mine else ""
        return last if last in ("APPROVED", "CHANGES_REQUESTED") else "REVIEW_REQUIRED"
    reported = pr_node.get("reviewDecision")
    if reported:
        return str(reported)
    latest: dict[str, str] = {}
    for r in pr_node["reviews"]["nodes"]:
        a = r.get("author") or {}
        if a.get("__typename") == "Bot":
            continue
        login = a.get("login")
        if not login or login == pr_author or _untrusted_other(r, pr_author):
            continue
        state = r.get("state")
        if state in _DECISION_STATES:
            latest[login] = state  # API order is chronological → last wins
    verdicts = set(latest.values())
    if "CHANGES_REQUESTED" in verdicts:
        return "CHANGES_REQUESTED"
    if "APPROVED" in verdicts:
        return "APPROVED"
    return "REVIEW_REQUIRED"


def _current_check_suites(suites: list[dict]) -> list[dict]:
    """The commit's check suites minus the workflow runs a later run replaced.

    The rules and their reasons live in AGENTS.md. "Re-run failed jobs" needs
    nothing here: it reuses the run's suite, and GitHub returns only the latest
    attempt.
    """
    keyed = [(suite, _workflow_run(suite)) for suite in suites]
    newest: dict[tuple, int] = {}
    for suite, wf in keyed:
        if wf is not None and suite.get("conclusion") != "CANCELLED":
            key, number = wf
            newest[key] = max(number, newest.get(key, 0))
    return [s for s, wf in keyed if wf is None or wf[1] >= newest.get(wf[0], 0)]


def _workflow_run(suite: dict) -> tuple[tuple, int] | None:
    """`((workflow id, event), runNumber)` for an Actions suite, else None."""
    wf_run = suite.get("workflowRun") or {}
    workflow = (wf_run.get("workflow") or {}).get("databaseId")
    number = wf_run.get("runNumber")
    if workflow is None or number is None:
        return None
    return (workflow, wf_run.get("event")), number


def _pr_from_node(
    n: dict, self_user: str = "", *, self_approval_only: bool = False
) -> PR | None:
    author = (n.get("author") or {}).get("login")
    if not author:
        return None
    # The per-branch alias matches on head ref *name* alone, so a fork PR whose
    # head ref equals a local branch would join that worktree and spawn a
    # review session past the `review_prs` / `review_external` gates. A
    # cross-repo PR is admitted only when it is mine (my own fork contribution);
    # a coworker's fork PR reaches cockpit through `list_open_pr_heads`, which
    # carries those gates.
    if n.get("isCrossRepository") and self_user and author != self_user:
        return None
    commit = (n["commits"]["nodes"] or [{}])[0].get("commit") or {}
    # `checkSuites` is a non-null connection type in GH's GraphQL schema, so an
    # explicit `null` means the resolver errored (e.g. GH Actions outage) — not
    # "no CI configured" (which returns `{"nodes": []}`). When BOTH check
    # sources come back null, surface ci="unknown" so the sidebar/footer show
    # an explicit error indicator instead of pretending no checks exist.
    suites_field = commit.get("checkSuites")
    status_field = commit.get("status")
    # Read outside the CI branch below: `dismisses_stale_reviews` needs it even
    # when the check-suite resolver errored and CI short-circuits to "unknown".
    bpr = (n.get("baseRef") or {}).get("branchProtectionRule") or {}
    if suites_field is None:
        ci = "unknown"
    else:
        # When branch protection declares required checks, that set is the
        # authoritative filter — anything else is noise (lint bots, optional
        # workflows, the copilot reviewer). Absent a rule (no branch protection,
        # or the current token can't see it — `branchProtectionRule` requires
        # admin/write and returns null otherwise) every check counts.
        required_names = {
            c["context"]
            for c in (bpr.get("requiredStatusChecks") or [])
            if c.get("context")
        }
        all_runs = [
            r
            for suite in _current_check_suites((suites_field or {}).get("nodes", []))
            for r in (suite.get("checkRuns") or {}).get("nodes", [])
        ]
        raw_contexts = (status_field or {}).get("contexts", []) or []
        if required_names:
            check_runs = [r for r in all_runs if r.get("name") in required_names]
            legacy_contexts = [
                c for c in raw_contexts if c.get("context") in required_names
            ]
        else:
            check_runs = all_runs
            legacy_contexts = raw_contexts
        pending = sum(
            1
            for r in check_runs
            if r.get("status") in ("IN_PROGRESS", "QUEUED", "PENDING")
        ) + sum(1 for c in legacy_contexts if c.get("state") == "PENDING")
        failed = sum(1 for r in check_runs if r.get("conclusion") == "FAILURE") + sum(
            1 for c in legacy_contexts if c.get("state") in ("FAILURE", "ERROR")
        )
        if not check_runs and not legacy_contexts:
            ci = "none"
        elif pending:
            ci = "pending"
        elif failed:
            ci = f"failed:{failed}"
        else:
            ci = "passed"
    unresolved, total = _unaddressed(n, author)
    # An unknown `self_user` (caller didn't pass one) means we can't prove the
    # PR is a coworker's, so it keeps the author-mode default.
    mine = not self_user or author == self_user
    return PR(
        number=n["number"],
        title=n["title"],
        branch=pr_worktree_branch(
            n["number"], n["headRefName"], n.get("baseRefName") or ""
        ),
        url=n["url"],
        author=author,
        is_draft=n["isDraft"],
        review_decision=_review_decision(
            n, author, self_user if self_approval_only and not mine else ""
        ),
        mergeable=n.get("mergeable") or "UNKNOWN",
        ci=ci,
        unaddressed=unresolved,
        total_from_others=total,
        state=n.get("state") or "OPEN",
        updated_at=n.get("updatedAt") or "",
        body=n.get("body") or "",
        head_oid=n.get("headRefOid"),
        base=n.get("baseRefName") or "",
        mine=mine,
        node_id=n.get("id") or "",
        merge_state=n.get("mergeStateStatus") or "",
        can_update_branch=bool(n.get("viewerCanUpdateBranch")),
        dismisses_stale_reviews=bool(bpr.get("dismissesStaleReviews")),
    )


def _relevant_pr_query(
    owner: str, name: str, self_user: str, branches: list[str], fields: str
) -> tuple[str, dict[str, str]]:
    """Build the GraphQL query and the variable map for `gh api graphql -f`.

    All string-typed user-influenced inputs (owner, name, self_user, every
    branch) flow through GraphQL variables so a crafted branch name can't
    escape its string context and inject fragments.

    Per-branch alias fetches the newest PR for that head (any state — OPEN,
    MERGED, CLOSED) so the daemon's tick can refresh the per-PR cache after
    OPEN→MERGED / OPEN→CLOSED transitions. Without this, a merged PR drops
    out of the `is:open` search and its cached snapshot (consumed by the
    statusline footer) freezes at the last pre-merge state.
    """
    var_decls = ["$search: String!"]
    variables: dict[str, str] = {
        "search": f"repo:{owner}/{name} is:pr is:open author:{self_user}",
    }
    aliases: list[str] = []
    for i, branch in enumerate(branches):
        key = f"b{i}"
        synth = _SYNTH_PR_BRANCH_RE.match(branch)
        if synth:
            # Synthesized trunk-headed PR branch (`pr-<N>-<slug>`): its head ref
            # is `main`/`master`, so a `headRefName:` alias would collide with
            # the trunk or with other main-headed PRs. Rejoin by the embedded
            # number instead — a single-node `pullRequest(number:)`, normalized
            # in `_collect_nodes`. The number is our own `\d+` capture (safe to
            # interpolate; no user string reaches the query text).
            aliases.append(
                f"{key}: pullRequest(number: {int(synth.group(1))}) {{ {fields} }}"
            )
            continue
        var_decls.append(f"${key}: String!")
        variables[key] = branch
        aliases.append(
            f"{key}: pullRequests(headRefName: ${key}, "
            f"orderBy: {{field: CREATED_AT, direction: DESC}}, first: 1) "
            f"{{ nodes {{ {fields} }} }}"
        )
    if aliases:
        var_decls = ["$owner: String!", "$name: String!", *var_decls]
        variables["owner"] = owner
        variables["name"] = name
        repo_block = (
            f"repo: repository(owner: $owner, name: $name) {{ {' '.join(aliases)} }}"
        )
    else:
        repo_block = ""
    query = (
        f"query ({', '.join(var_decls)}) {{\n"
        f"  mine: search(query: $search, first: 30, type: ISSUE) {{\n"
        f"    nodes {{ ... on PullRequest {{ {fields} }} }}\n"
        f"  }}\n"
        f"  {repo_block}\n"
        f"}}"
    )
    return query, variables


def _graphql(query: str, variables: dict[str, str], host: str) -> dict:
    """`gh api graphql`, with the host stated.

    `host` is required rather than defaulted for the same reason `_SEARCH_EPOCH`
    exists above: getting it wrong costs a 200 OK with an empty `nodes` list,
    which reads as "this repo has nothing" and cannot be told from success. A
    new call site has to state a host; "" is github.com, chosen explicitly.
    """
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args.extend(["-f", f"{k}={v}"])
    data = gh_json(args, host=host)
    assert isinstance(data, dict)  # noqa: S101 - mypy narrow, not a runtime check
    # Partial-success responses (200 OK with `data` + `errors`) are common
    # during GH Actions outages — checkSuites resolves to null while PR
    # identity (number, title, state) still comes through. Pass them through
    # so `_pr_from_node` can surface ci="unknown" on the affected PRs instead
    # of dropping the whole cycle. Errors-only responses (no data) still fail
    # via gh's non-zero exit handled by `gh_json` → `run(check=True)`.
    return data


def _collect_nodes(data: dict, n_branches: int) -> list[dict]:
    nodes: list[dict] = list(data["data"]["mine"]["nodes"])
    repo = data["data"].get("repo") or {}
    for i in range(n_branches):
        val = repo.get(f"b{i}")
        if not val:
            continue
        if "nodes" in val:  # `pullRequests(headRefName:)` connection
            nodes.extend(val["nodes"])
        elif val.get("number") is not None:  # single `pullRequest(number:)` node
            nodes.append(val)
    return nodes


def _fetch_light_phase(
    owner: str, name: str, self_user: str, branches: list[str], host: str = ""
) -> dict[int, str]:
    query, variables = _relevant_pr_query(
        owner, name, self_user, branches, _PR_LIGHT_FIELDS
    )
    light_data = _graphql(query, variables, host)
    light_nodes = _collect_nodes(light_data, len(branches))
    light_by_number: dict[int, str] = {}
    for ln in light_nodes:
        if ln.get("number") is not None:
            light_by_number.setdefault(ln["number"], ln.get("updatedAt") or "")
    return light_by_number


def _identify_stale(
    light_by_number: dict[int, str], cache: dict[int, tuple[PR, str]]
) -> list[int]:
    stale: list[int] = []
    for num, updated in light_by_number.items():
        prev = cache.get(num)
        if prev is None or prev[1] != updated or prev[0].ci in ("pending", "unknown"):
            stale.append(num)
    return stale


def _hydrate_stale(
    owner: str,
    name: str,
    self_user: str,
    stale: list[int],
    light_by_number: dict[int, str],
    cache: dict[int, tuple[PR, str]],
    host: str = "",
    self_approval_only: bool = False,
) -> None:
    # PR numbers are ints from prior GraphQL responses; safe to interpolate.
    alias_lines = [
        f"pr{i}: pullRequest(number: {n}) {{ {_PR_FIELDS} }}"
        for i, n in enumerate(stale)
    ]
    heavy_q = (
        "query ($owner: String!, $name: String!) "
        f"{{ repository(owner: $owner, name: $name) "
        f"{{ {' '.join(alias_lines)} }} }}"
    )
    heavy_data = _graphql(heavy_q, {"owner": owner, "name": name}, host)
    repo = heavy_data["data"]["repository"]
    for i, num in enumerate(stale):
        node = repo.get(f"pr{i}")
        pr = (
            _pr_from_node(node, self_user, self_approval_only=self_approval_only)
            if node
            else None
        )
        if pr:
            cache[num] = (pr, light_by_number.get(num, ""))


def _pr_rank(pr: PR) -> tuple[int, str, int]:
    """Sort key for choosing among PRs sharing a head branch; higher wins.

    The live-PR twin of `cache._pr_payload_rank`, and deliberately the same
    rule: OPEN (draft included — a draft is `state: OPEN`) beats MERGED/CLOSED,
    then newer `updated_at` (ISO-8601 sorts lexically), then higher number.
    Number alone is not enough and picking it is the bug this exists to stop —
    a duplicate PR opened seconds after the real one and then closed carries the
    *higher* number, so "newest wins" resolves the branch to the dead PR.
    """
    return (1 if pr.state.upper() == "OPEN" else 0, pr.updated_at, pr.number)


def _one_pr_per_branch(prs: list[PR]) -> list[PR]:
    """Collapse PRs sharing a head branch to the highest-ranked one.

    Everything downstream joins a PR to its worktree, workspace and cache *by
    head branch* (`match_worktrees`, `cmux.find_cockpit_workspaces`,
    `stacks.find_stacks`, the flat render cells), so two PRs on one branch
    make those readers disagree: a plain `{pr.branch: pr}` comprehension is
    last-wins, while `match_worktrees` emits a pair for *each*. That mismatch is
    a spawn/close loop — `_spawn_missing_workspaces` sees the PR the branch map
    resolved *away* from as having no workspace and spawns one, and
    `_dedupe_workspaces` closes it next cycle, forever (observed: a duplicate PR
    opened 11s after the real one and closed, churning a workspace every slow
    tick and leaving a fresh un-grouped row at the top of the cmux sidebar).

    Both legs of the fetch above can produce this: the `author:self` search
    returns the open PR while the per-branch alias returns the newest for that
    head, whatever its state. `cache.prune_superseded_pr_caches` is the on-disk
    half of the same rule.
    """
    winners: dict[str, PR] = {}
    for pr in prs:
        if not pr.branch:
            continue
        cur = winners.get(pr.branch)
        if cur is None or _pr_rank(pr) > _pr_rank(cur):
            winners[pr.branch] = pr
    keep = {pr.number for pr in winners.values()}
    return [pr for pr in prs if not pr.branch or pr.number in keep]


def list_relevant_prs(
    owner: str,
    name: str,
    self_user: str,
    branches: list[str],
    cache: dict[int, tuple[PR, str]] | None = None,
    host: str = "",
    self_approval_only: bool = False,
) -> list[PR]:
    """My open PRs (by author search) + newest PR for each local worktree
    branch (any state — OPEN, MERGED, or CLOSED), at most one per head branch.

    The per-branch leg includes non-OPEN states so the daemon's tick can keep
    the per-PR cache fresh after a PR transitions to MERGED or CLOSED. The
    statusline footer renders from that cache; without this it would freeze
    at the last pre-merge snapshot until the worktree is torn down. That is also
    what lets two PRs on one head reach the result, so the union is collapsed by
    `_one_pr_per_branch` before it is returned — see there for why every caller
    needs that guarantee rather than defending itself.

    Two-phase fetch when `cache` is given: a cheap (number, updatedAt) query
    first, then full detail only for PRs whose updatedAt changed (or whose
    cached CI was `pending` or `unknown` — CI updates don't bump updatedAt, and
    `unknown` can result from a transient checkSuites null that never gets a
    chance to refresh otherwise). Steady-state
    cycles where nothing moved cost one cheap GraphQL call instead of the
    heavy one.
    """
    light_by_number = _fetch_light_phase(owner, name, self_user, branches, host)
    if cache is None:
        cache = {}
    stale = _identify_stale(light_by_number, cache)
    if stale:
        _hydrate_stale(
            owner,
            name,
            self_user,
            stale,
            light_by_number,
            cache,
            host,
            self_approval_only=self_approval_only,
        )
    for num in list(cache):
        if num not in light_by_number:
            del cache[num]
    return _one_pr_per_branch(
        [cache[num][0] for num in light_by_number if num in cache]
    )


def fetch_wake_snapshot(
    repo_dir: Path, number: int, self_approval_only: bool = False
) -> dict | None:
    """One PR's live wake fields, payload-shaped (`total`, `review`, `nudge`,
    `headRefOid`), or None when gh cannot answer.

    A snooze must snapshot what GitHub says now: the cached payload can predate a
    review the user just posted, and the next tick would read that review as new
    activity and wake the snooze it just set."""
    try:
        owner, name, host = repo_identity(repo_dir)
        data = _graphql(
            "query ($owner: String!, $name: String!) { repository(owner: $owner, "
            f"name: $name) {{ pullRequest(number: {int(number)}) {{ {_PR_FIELDS} }} }} }}",
            {"owner": owner, "name": name},
            host,
        )
    except (RuntimeError, json.JSONDecodeError):
        return None
    node = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")
    pr = (
        _pr_from_node(
            node, self_user_for_host(host), self_approval_only=self_approval_only
        )
        if node
        else None
    )
    if pr is None:
        return None
    return {
        "total": pr.total_from_others,
        "review": pr.review_decision,
        "nudge": pr.nudge_issue,
        "headRefOid": pr.head_oid or "",
    }
