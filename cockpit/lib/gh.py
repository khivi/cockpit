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
from typing import cast
from urllib.parse import urlsplit

from . import run
from .constants import MAIN_BRANCHES
from .git import origin_head_branch, origin_host, slugify

# Synthesized branch of a trunk-headed PR; the number is the join key back to GitHub.
_SYNTH_PR_BRANCH_RE = re.compile(r"^pr-(\d+)-")


def pr_worktree_branch(
    number: int | str, head_ref: str, base_ref: str, *, foreign_fork: bool = False
) -> str:
    """A trunk-headed or foreign-fork PR gets `pr-<N>-<slug>` so it cannot clobber a local branch."""
    if foreign_fork:
        slug = slugify(head_ref.rsplit("/", 1)[-1])
    elif head_ref not in MAIN_BRANCHES:
        return head_ref
    else:
        slug = slugify(base_ref.rsplit("/", 1)[-1]) if base_ref else ""
    return f"pr-{number}-{slug}" if slug else f"pr-{number}"


def require_gh() -> None:
    try:
        subprocess.run(["gh", "--version"], capture_output=True, check=False)
    except FileNotFoundError:
        print(
            "cockpit: `gh` CLI not found on PATH — install from https://cli.github.com",
            file=sys.stderr,
        )
        sys.exit(2)


def gh_env(host: str) -> dict[str, str] | None:
    """`gh api` ignores the cwd's host and answers 200 empty; GH_HOST in the child fixes that."""
    return {**os.environ, "GH_HOST": host} if host else None


def gh_json(args: list[str], *, host: str = "") -> dict | list:
    return cast("dict | list", json.loads(run(["gh", *args], env=gh_env(host))))


def gh_json_obj(args: list[str], *, host: str = "") -> dict:
    data = gh_json(args, host=host)
    if not isinstance(data, dict):
        raise RuntimeError(
            f"gh {args[0]} returned {type(data).__name__}, not an object"
        )
    return data


def gh_run(
    args: list[str],
    cwd: str | Path | None = None,
    env: dict | None = None,
    *,
    timeout: float | None = None,
    errors: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        cwd=str(cwd) if cwd else None,
        env=env,
        timeout=timeout,
        errors=errors,
    )


def _rows(args: list[str], repo_dir: Path) -> list | None:
    res = gh_run(args, repo_dir)
    if res.returncode != 0:
        return None
    try:
        return cast("list", json.loads(res.stdout))
    except json.JSONDecodeError:
        return None


def default_branch(repo: Path) -> str:
    res = gh_run(
        [
            "repo",
            "view",
            "--json",
            "defaultBranchRef",
            "--jq",
            ".defaultBranchRef.name",
        ],
        repo,
    )
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return origin_head_branch(repo) or "main"


@cache
def gh_self_user(host: str = "") -> str:
    """The login is per host, hence the per-host cache."""
    return run(["gh", "api", "user", "--jq", ".login"], env=gh_env(host)).strip()


def self_user_for_host(host: str) -> str:
    try:
        return gh_self_user(host)
    except RuntimeError:
        return ""


# Search matches nothing for `merged:>=` before the epoch (and reports zero results, not an error).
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
    owner: str, name: str, *, cutoff_days: int = 14, max_pages: int = 10, host: str = ""
) -> dict[str, str]:
    """branch -> head SHA at merge; the highest PR number wins for a reused branch. {} on failure."""
    cutoff = max(
        datetime.now(UTC) - timedelta(days=cutoff_days), _SEARCH_EPOCH
    ).strftime("%Y-%m-%d")
    search = f"repo:{owner}/{name} is:pr is:merged merged:>={cutoff}"
    latest: dict[str, tuple[int, str]] = {}
    cursor: str | None = None
    for _ in range(max_pages):
        variables = {"search": search, **({"cursor": cursor} if cursor else {})}
        try:
            data = _graphql(_MERGED_BRANCHES_QUERY, variables, host)
        except RuntimeError:
            return {}
        try:
            page = data["data"]["search"]
            for node in page["nodes"]:
                if not node:
                    continue
                branch, num = node["headRefName"], node["number"]
                if branch not in latest or num > latest[branch][0]:
                    latest[branch] = (num, node["headRefOid"])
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

# Login per API: GraphQL `dependabot`, REST `app/dependabot`, older payloads `dependabot[bot]`.
_DEPENDABOT_LOGINS = {"dependabot", "dependabot[bot]", "app/dependabot"}


def _foreign_fork(node: dict, author: str, self_user: str) -> bool:
    if not node.get("isCrossRepository"):
        return False
    return not self_user or author.casefold() != self_user.casefold()


def is_dependabot(login: str) -> bool:
    return login in _DEPENDABOT_LOGINS


@dataclass(frozen=True)
class OpenPRHead:
    number: int
    branch: str
    author: str
    # "" when GitHub omits it, which the `review_prs` gate treats as external.
    author_association: str = ""


def list_open_pr_heads(
    owner: str, name: str, *, host: str = "", self_user: str = ""
) -> list[OpenPRHead]:
    """Raises RuntimeError on a failed or malformed fetch; a null author is reported as ""."""
    search = f"repo:{owner}/{name} is:pr is:open"
    out: list[OpenPRHead] = []
    cursor: str | None = None
    # No page ceiling: GitHub search caps any query at 1000 results.
    while True:
        variables = {"search": search, **({"cursor": cursor} if cursor else {})}
        data = _graphql(_OPEN_PR_HEADS_QUERY, variables, host)
        try:
            page = data["data"]["search"]
            for node in page["nodes"]:
                if not node:
                    continue
                author = (node.get("author") or {}).get("login") or ""
                branch = pr_worktree_branch(
                    node["number"],
                    node["headRefName"],
                    node.get("baseRefName") or "",
                    foreign_fork=_foreign_fork(node, author, self_user),
                )
                out.append(
                    OpenPRHead(
                        node["number"],
                        branch,
                        author,
                        node.get("authorAssociation") or "",
                    )
                )
            info = page["pageInfo"]
            if not info["hasNextPage"]:
                break
            cursor = info["endCursor"]
        except (KeyError, TypeError) as e:
            raise RuntimeError(f"malformed open-PR response: {e!r}") from e
    return out


def pr_for_branch(branch: str, repo_dir: Path, self_user: str) -> dict | None:
    rows = _rows(
        [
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
        repo_dir,
    )
    if rows is None:
        return None
    return next(
        (
            r
            for r in rows
            if not _foreign_fork(
                r, (r.get("author") or {}).get("login") or "", self_user
            )
        ),
        None,
    )


def head_is_foreign(branch: str, repo_dir: Path, self_user: str) -> bool:
    """Fails closed: unknown login, failed lookup or detached head count as foreign."""
    # `pr_worktree_branch` renames trunk-headed PRs, so a local trunk is always the user's.
    if branch in MAIN_BRANCHES:
        return False
    # `--head ""` would match every PR.
    if not self_user or not branch:
        return True
    rows = _rows(
        [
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
        repo_dir,
    )
    if rows is None:
        return True
    me = self_user.casefold()
    return any(
        ((r.get("author") or {}).get("login") or "").casefold() != me for r in rows
    )


def fetch_pr_state_for_branch(branch: str, repo_dir: Path) -> dict | None:
    rows = _rows(
        [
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
        repo_dir,
    )
    return rows[0] if rows else None


def fetch_pr_info(pr_num: str, repo_dir: Path | None = None) -> dict:
    fields = "number,title,author,url,headRefName"
    if repo_dir:
        result = gh_run(["pr", "view", pr_num, "--json", fields], repo_dir)
        if result.returncode != 0:
            raise RuntimeError(f"gh pr view failed: {result.stderr.strip()}")
        return cast("dict", json.loads(result.stdout))
    return gh_json_obj(["pr", "view", pr_num, "--json", fields])


def fetch_run_info(
    run_id: str, repo_dir: Path | None = None, *, nwo: str | None = None, host: str = ""
) -> dict:
    fields = (
        "databaseId,headBranch,headSha,workflowName,displayTitle,"
        "conclusion,status,event,url,jobs"
    )
    args = ["run", "view", run_id, "--json", fields]
    if nwo:
        args = ["-R", nwo, *args]
    result = gh_run(args, repo_dir, gh_env(host))
    if result.returncode != 0:
        raise RuntimeError(f"gh run view failed: {result.stderr.strip()}")
    return cast("dict", json.loads(result.stdout))


def resolve_pr_branch(pr_num: str, repo_dir: Path | None = None) -> str:
    host = origin_host(repo_dir) if repo_dir else ""
    env = gh_env(host)

    def g(args: list[str]) -> str:
        return gh_run(args, repo_dir, env).stdout.strip()

    nwo = g(["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"])
    if not nwo:
        raise RuntimeError(f"could not resolve repo for PR #{pr_num}")
    out = g(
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
    return pr_worktree_branch(
        data["number"],
        data["headRefName"],
        data.get("baseRefName") or "",
        foreign_fork=_foreign_fork(data, author, me),
    )


def pr_body(repo_dir: Path, number: int) -> str:
    res = gh_run(["pr", "view", str(number), "--json", "body", "-q", ".body"], repo_dir)
    return res.stdout if res.returncode == 0 else ""


def branch_dismisses_stale_reviews(
    repo_nwo_str: str,
    branch: str,
    *,
    repo_dir: str | Path | None = None,
    host: str = "",
) -> bool | None:
    """Rulesets, which the classic GraphQL protection field cannot see. None when undeterminable."""
    if not repo_nwo_str or not branch:
        return None
    try:
        res = gh_run(
            ["api", f"repos/{repo_nwo_str}/rules/branches/{branch}"],
            repo_dir,
            gh_env(host),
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
    """Server-side "Update branch"; expected_head_oid is a compare-and-swap. Never raises."""
    if not node_id or not expected_head_oid:
        return False, "missing node id or head oid"
    try:
        res = gh_run(
            [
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
            repo_dir,
            gh_env(host),
        )
    except (FileNotFoundError, OSError) as exc:
        return False, str(exc)
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip()
        return False, err.splitlines()[-1] if err else "gh failed"
    # gh exits 0 on a GraphQL error payload (a stale expectedHeadOid lands here).
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return False, "unparsable response"
    if data.get("errors"):
        return False, str(data["errors"][0].get("message") or "graphql error")
    pull = ((data.get("data") or {}).get("updatePullRequestBranch") or {}).get(
        "pullRequest"
    ) or {}
    return True, pull.get("headRefOid") or ""


def repo_identity(repo_dir: Path) -> tuple[str, str, str]:
    """(owner, name, host) from one `gh repo view`; host "" for github.com.

    One resolver for all three: gh maps an ssh-config alias to its tenant; `origin_host` cannot.
    """
    out = gh_run(["repo", "view", "--json", "owner,name,url"], repo_dir)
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
    owner, name, _host = repo_identity(repo_dir)
    return owner, name


# `display_issue` categories that warrant a nudge; `cycle` must import, not copy, this set.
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
    body: str = ""
    head_oid: str | None = None
    base: str = ""  # PR's target branch; "" when unfetched
    mine: bool = (
        True  # author is the gh login; a hand-built PR keeps author-mode behaviour
    )
    node_id: str = ""
    merge_state: str = ""
    can_update_branch: bool = False  # a hand-built PR is never auto-updated
    dismisses_stale_reviews: bool = False

    @property
    def stale_vs_base(self) -> bool:
        return self.merge_state == "BEHIND"

    def update_branch_skip_reason(self, *, dismisses: bool | None = None) -> str:
        """ "" when safe. `dismisses` overrides the classic-protection field with a ruleset-aware verdict."""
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

# Only these can push; anyone else's comment or review on my PR is not acted on.
COLLABORATOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


def _is_other(author: dict | None, pr_author: str) -> bool:
    """Null authors (Copilot) and bots count as other: their inline threads are actionable."""
    if author is None:
        return True
    login = author.get("login")
    return not login or login != pr_author


def _untrusted_other(node: dict, pr_author: str) -> bool:
    """A human outside COLLABORATOR_ASSOCIATIONS; bots and null authors stay trusted."""
    author = node.get("author")
    if not _is_other(author, pr_author) or author is None:
        return False
    if author.get("__typename") == "Bot":
        return False
    return node.get("authorAssociation") not in COLLABORATOR_ASSOCIATIONS


_DECISION_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})


def _latest_by_reviewer(
    pr_node: dict, pr_author: str, states: frozenset[str] | None = None
) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for r in pr_node["reviews"]["nodes"]:
        a = r.get("author") or {}
        login = a.get("login")
        if a.get("__typename") == "Bot" or not login or login == pr_author:
            continue
        # Only verdict reviews count; COMMENTED/PENDING leave the previous verdict standing.
        if states is not None and r.get("state") not in states:
            continue
        if not _untrusted_other(r, pr_author):
            latest[login] = r  # API order is chronological
    return latest


def _unaddressed(pr_node: dict, pr_author: str) -> tuple[int, int]:
    """(unresolved, total) review threads plus each reviewer's latest bodied summary review."""
    total = unresolved = 0
    for t in pr_node["reviewThreads"]["nodes"]:
        # Drop untrusted comments first, so a stranger's reply cannot read as the answer.
        authors = [
            c.get("author")
            for c in t["comments"]["nodes"]
            if not _untrusted_other(c, pr_author)
        ]
        if not any(_is_other(a, pr_author) for a in authors):
            continue
        total += 1
        if not t["isResolved"] and _is_other(
            authors[-1] if authors else None, pr_author
        ):
            unresolved += 1
    for r in _latest_by_reviewer(pr_node, pr_author).values():
        if not (r.get("body") or "").strip():
            continue
        total += 1
        unresolved += r.get("state") in ("COMMENTED", "CHANGES_REQUESTED")
    return unresolved, total


def _review_decision(pr_node: dict, pr_author: str, only_reviewer: str = "") -> str:
    """GitHub's reviewDecision, derived from the reviews when it is null (ruleset-only repos).

    `only_reviewer` (`self_approval_only` on a PR I review) instead returns that login's own
    latest verdict, ignoring the reported decision."""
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
    verdicts = {
        r.get("state")
        for r in _latest_by_reviewer(
            pr_node, pr_author, states=_DECISION_STATES
        ).values()
    }
    if "CHANGES_REQUESTED" in verdicts:
        return "CHANGES_REQUESTED"
    return "APPROVED" if "APPROVED" in verdicts else "REVIEW_REQUIRED"


def _workflow_run(suite: dict) -> tuple[tuple, int] | None:
    wf_run = suite.get("workflowRun") or {}
    workflow = (wf_run.get("workflow") or {}).get("databaseId")
    number = wf_run.get("runNumber")
    if workflow is None or number is None:
        return None
    return (workflow, wf_run.get("event")), number


def _current_check_suites(suites: list[dict]) -> list[dict]:
    """Drop suites of workflow runs a later run (same workflow+event) replaced; cancelled runs don't replace."""
    keyed = [(suite, _workflow_run(suite)) for suite in suites]
    newest: dict[tuple, int] = {}
    for suite, wf in keyed:
        if wf is not None and suite.get("conclusion") != "CANCELLED":
            newest[wf[0]] = max(wf[1], newest.get(wf[0], 0))
    return [s for s, wf in keyed if wf is None or wf[1] >= newest.get(wf[0], 0)]


def _ci_state(commit: dict, required_names: set[str]) -> str:
    suites_field = commit.get("checkSuites")
    if suites_field is None:
        return "unknown"  # null means the resolver errored, unlike an empty node list
    all_runs = [
        r
        for suite in _current_check_suites((suites_field or {}).get("nodes", []))
        for r in (suite.get("checkRuns") or {}).get("nodes", [])
    ]
    contexts = (commit.get("status") or {}).get("contexts", []) or []
    if required_names:
        all_runs = [r for r in all_runs if r.get("name") in required_names]
        contexts = [c for c in contexts if c.get("context") in required_names]
    if not all_runs and not contexts:
        return "none"
    pending = sum(
        r.get("status") in ("IN_PROGRESS", "QUEUED", "PENDING") for r in all_runs
    )
    pending += sum(c.get("state") == "PENDING" for c in contexts)
    failed = sum(r.get("conclusion") == "FAILURE" for r in all_runs)
    failed += sum(c.get("state") in ("FAILURE", "ERROR") for c in contexts)
    if pending:
        return "pending"
    return f"failed:{failed}" if failed else "passed"


def _pr_from_node(
    n: dict, self_user: str = "", *, self_approval_only: bool = False
) -> PR | None:
    author = (n.get("author") or {}).get("login")
    if not author:
        return None
    # A branch alias matches head ref by name only; admit a cross-repo PR only when it is mine.
    if n.get("isCrossRepository") and self_user and author != self_user:
        return None
    commit = (n["commits"]["nodes"] or [{}])[0].get("commit") or {}
    # branchProtectionRule is null without admin/write; then every check counts.
    bpr = (n.get("baseRef") or {}).get("branchProtectionRule") or {}
    required = {
        c["context"]
        for c in (bpr.get("requiredStatusChecks") or [])
        if c.get("context")
    }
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
        ci=_ci_state(commit, required),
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
    """Every user-influenced string goes through GraphQL variables, never the query text."""
    var_decls = ["$search: String!"]
    variables: dict[str, str] = {
        "search": f"repo:{owner}/{name} is:pr is:open author:{self_user}"
    }
    aliases: list[str] = []
    for i, branch in enumerate(branches):
        key = f"b{i}"
        synth = _SYNTH_PR_BRANCH_RE.match(branch)
        if synth:
            # Trunk-headed PR: rejoin by number (our own \d+ capture) instead of head ref.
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
    repo_block = ""
    if aliases:
        var_decls = ["$owner: String!", "$name: String!", *var_decls]
        variables["owner"] = owner
        variables["name"] = name
        repo_block = (
            f"repo: repository(owner: $owner, name: $name) {{ {' '.join(aliases)} }}"
        )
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
    """host is required: a wrong one yields a 200 with empty nodes. Partial-success payloads pass through."""
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        args.extend(["-f", f"{k}={v}"])
    return gh_json_obj(args, host=host)


def _collect_nodes(data: dict, n_branches: int) -> list[dict]:
    nodes: list[dict] = list(data["data"]["mine"]["nodes"])
    repo = data["data"].get("repo") or {}
    for i in range(n_branches):
        val = repo.get(f"b{i}")
        if not val:
            continue
        if "nodes" in val:
            nodes.extend(val["nodes"])
        elif val.get("number") is not None:
            nodes.append(val)
    return nodes


def _fetch_light_phase(
    owner: str, name: str, self_user: str, branches: list[str], host: str = ""
) -> dict[int, str]:
    query, variables = _relevant_pr_query(
        owner, name, self_user, branches, _PR_LIGHT_FIELDS
    )
    out: dict[int, str] = {}
    for ln in _collect_nodes(_graphql(query, variables, host), len(branches)):
        if ln.get("number") is not None:
            out.setdefault(ln["number"], ln.get("updatedAt") or "")
    return out


def _identify_stale(
    light_by_number: dict[int, str], cache: dict[int, tuple[PR, str]]
) -> list[int]:
    # pending/unknown CI never bumps updatedAt, so those are always refetched.
    return [
        num
        for num, updated in light_by_number.items()
        if (prev := cache.get(num)) is None
        or prev[1] != updated
        or prev[0].ci in ("pending", "unknown")
    ]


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
    # Numbers are ints from a prior GraphQL response, safe to interpolate.
    aliases = " ".join(
        f"pr{i}: pullRequest(number: {n}) {{ {_PR_FIELDS} }}"
        for i, n in enumerate(stale)
    )
    heavy_q = (
        "query ($owner: String!, $name: String!) "
        f"{{ repository(owner: $owner, name: $name) {{ {aliases} }} }}"
    )
    repo = _graphql(heavy_q, {"owner": owner, "name": name}, host)["data"]["repository"]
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
    """Twin of cache._pr_payload_rank: OPEN beats closed, then newer updated_at, then higher number."""
    return (1 if pr.state.upper() == "OPEN" else 0, pr.updated_at, pr.number)


def _one_pr_per_branch(prs: list[PR]) -> list[PR]:
    """Downstream joins by head branch, so two PRs on one branch would spawn/close in a loop."""
    winners: dict[str, PR] = {}
    for pr in prs:
        if pr.branch and (
            pr.branch not in winners or _pr_rank(pr) > _pr_rank(winners[pr.branch])
        ):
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
    """My open PRs plus the newest PR (any state) per branch, at most one per head branch."""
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
