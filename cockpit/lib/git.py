from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal, NamedTuple, overload

from . import run


def require_git() -> None:
    try:
        subprocess.run(["git", "--version"], capture_output=True, check=False)
    except FileNotFoundError:
        print(
            "cockpit: `git` not found on PATH — install from https://git-scm.com",
            file=sys.stderr,
        )
        sys.exit(2)


_NETWORK_VERBS = frozenset({"fetch", "ls-remote", "pull", "push"})
_NETWORK_TIMEOUT_SECONDS = 120.0


def _git(repo: str | os.PathLike, *args: str) -> subprocess.CompletedProcess[str]:
    """`git -C repo args`, never raising. A network verb past the timeout yields rc 124."""
    cmd = ["git", "-C", str(repo), *args]
    if not args or args[0] not in _NETWORK_VERBS:
        return subprocess.run(cmd, capture_output=True, text=True)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    try:
        out, err = proc.communicate(timeout=_NETWORK_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # Kill the whole group: an ssh grandchild would keep the pipe open.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.communicate()
        return subprocess.CompletedProcess(
            cmd, 124, "", f"git {args[0]} timed out after {_NETWORK_TIMEOUT_SECONDS:g}s"
        )
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def fetch(repo: str | os.PathLike, *args: str) -> subprocess.CompletedProcess[str]:
    return _git(repo, "fetch", *args)


def _ok(repo: str | os.PathLike, *args: str) -> bool:
    return _git(repo, *args).returncode == 0


def _result(repo: Path, *args: str) -> tuple[bool, str]:
    res = _git(repo, *args)
    return res.returncode == 0, res.stderr.strip()


SIDEBAR_TAG_SEP = "·"


def tag_workspace_name(name: str, sidebar_tag: str = "") -> str:
    if not sidebar_tag or not name:
        return name
    # A tag ending in a non-alphanumeric (an emoji) takes a space, not the separator.
    sep = SIDEBAR_TAG_SEP if sidebar_tag[-1].isalnum() else " "
    return f"{sidebar_tag}{sep}{name}"


@dataclass
class Worktree:
    path: Path
    branch: str
    rebasing: bool = False
    merging: bool = False
    locked: bool = False
    dirty_count: int = 0
    unlanded: int = 0
    is_primary: bool = False
    branch_prefix: str = ""
    repo_name: str = ""
    sidebar_tag: str = ""
    sidebar_color: str = ""

    @property
    def short(self) -> str:
        return self.path.name

    @property
    def label(self) -> str:
        return branch_label(self.branch, self.branch_prefix)

    @property
    def workspace_name(self) -> str:
        # The primary checkout is named after the repo (focus looks it up by repo name), untagged.
        if self.is_primary and self.repo_name:
            return self.repo_name
        return tag_workspace_name(self.label, self.sidebar_tag)

    @property
    def dirty(self) -> bool:
        return self.dirty_count > 0


def worktree_age_seconds(path: Path, *, now: float | None = None) -> float:
    """inf when unstattable, so an error fails open to always-nudge."""
    try:
        st = path.stat()
    except OSError:
        return float("inf")
    created = getattr(st, "st_birthtime", None)
    if created is None:
        created = st.st_ctime
    return max(0.0, (time.time() if now is None else now) - created)


@overload
def count_dirty(wt_path: Path, *, strict: Literal[False] = False) -> int: ...
@overload
def count_dirty(wt_path: Path, *, strict: Literal[True]) -> int | None: ...
def count_dirty(wt_path: Path, *, strict: bool = False) -> int | None:
    """On git failure: 0, or None when strict (destructive guards must refuse)."""
    res = _git(wt_path, "status", "--porcelain")
    if res.returncode != 0:
        return None if strict else 0
    return sum(1 for line in res.stdout.splitlines() if line.strip())


def commits_only_local(wt_path: Path, branch: str) -> int:
    """Commits on HEAD whose patch is not on origin/<branch>; -1 on git failure."""
    ref = f"origin/{branch}"
    if not _ok(wt_path, "rev-parse", "--verify", "--quiet", ref):
        return count_unlanded(wt_path, branch)
    res = _git(wt_path, "cherry", ref, "HEAD")
    if res.returncode != 0:
        return -1
    return sum(1 for line in res.stdout.splitlines() if line.startswith("+ "))


def count_unlanded(wt_path: Path, branch: str | None) -> int:
    """Commits that are both patch-unmerged into origin's default branch and on no other remote
    ref (origin/<branch> itself is spared, so pushing does not clear it). 0 when the default
    branch is unresolvable; -1 when git fails. Blind to squash-merges: teardown checks the MERGED
    state and autoclose `is_ancestor` instead."""
    default = origin_head_branch(wt_path)
    if default is None:
        return 0
    res = _git(wt_path, "cherry", f"origin/{default}", "HEAD")
    if res.returncode != 0:
        return -1
    unmerged = {
        line[2:].strip() for line in res.stdout.splitlines() if line.startswith("+ ")
    }
    if not unmerged or not branch:
        return len(unmerged)
    res = _git(
        wt_path,
        "rev-list",
        "HEAD",
        "--not",
        f"--exclude=origin/{branch}",
        "--exclude=origin/HEAD",
        "--remotes",
    )
    if res.returncode != 0:
        return -1
    return len(unmerged & set(res.stdout.split()))


def _gitdir(wt_path: Path) -> Path | None:
    res = _git(wt_path, "rev-parse", "--git-dir")
    if res.returncode != 0:
        return None
    raw = Path(res.stdout.strip())
    return raw if raw.is_absolute() else wt_path / raw


def is_locked(wt_path: Path) -> bool:
    """True if `git worktree lock` holds `wt_path` (git keeps the lock as `<gitdir>/locked`)."""
    gitdir = _gitdir(wt_path)
    return gitdir is not None and (gitdir / "locked").exists()


def _rebase_head_name(gitdir: Path) -> str | None:
    # Mid-rebase the worktree lists as detached; the branch is in rebase-*/head-name.
    for sub in ("rebase-merge", "rebase-apply"):
        head_name = gitdir / sub / "head-name"
        if head_name.exists():
            content = head_name.read_text().strip()
            if content.startswith("refs/heads/"):
                return content.removeprefix("refs/heads/")
    return None


def worktrees_basic(
    repo_dir: Path,
    branch_prefix: str = "",
    repo_name: str = "",
    sidebar_tag: str = "",
    sidebar_color: str = "",
) -> list[Worktree]:
    """Structure only; dirty_count/unlanded stay 0."""
    out = run(["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"])
    try:
        repo_resolved = repo_dir.resolve()
    except OSError:
        repo_resolved = repo_dir
    wts: list[Worktree] = []
    for block in (b for b in out.split("\n\n") if b.strip()):
        path = branch = None
        detached = locked = False
        for line in block.splitlines():
            if line.startswith("worktree "):
                path = Path(line.removeprefix("worktree "))
            elif line.startswith("branch "):
                branch = line.removeprefix("branch refs/heads/")
            elif line.strip() == "detached":
                detached = True
            elif line == "locked" or line.startswith("locked "):
                locked = True
        if path is None:
            continue
        rebasing = merging = False
        gitdir = _gitdir(path)
        if branch is None and detached and gitdir is not None:
            branch = _rebase_head_name(gitdir)
            rebasing = branch is not None
        if gitdir is not None and (gitdir / "MERGE_HEAD").exists():
            merging = True
        if branch is not None:
            try:
                path_resolved = path.resolve()
            except OSError:
                path_resolved = path
            wts.append(
                Worktree(
                    path=path,
                    branch=branch,
                    rebasing=rebasing,
                    merging=merging,
                    locked=locked,
                    is_primary=path_resolved == repo_resolved,
                    branch_prefix=branch_prefix,
                    repo_name=repo_name,
                    sidebar_tag=sidebar_tag,
                    sidebar_color=sidebar_color,
                )
            )
    return wts


def worktrees(
    repo_dir: Path,
    branch_prefix: str = "",
    repo_name: str = "",
    sidebar_tag: str = "",
    sidebar_color: str = "",
) -> list[Worktree]:
    wts = worktrees_basic(
        repo_dir, branch_prefix, repo_name, sidebar_tag, sidebar_color
    )

    def _stats(w: Worktree) -> tuple[int, int]:
        return count_dirty(w.path), count_unlanded(w.path, w.branch)

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(wts)))) as ex:
        for wt, (d, u) in zip(wts, ex.map(_stats, wts), strict=False):
            wt.dirty_count, wt.unlanded = d, u
    return wts


def repo_worktree_paths(repo_dir: Path, wts: Iterable[Worktree]) -> set[Path]:
    """Takes the listing instead of reading it, so callers' test seams stay stubbed."""
    return {repo_dir.resolve(), *(wt.path.resolve() for wt in wts)}


def _rev_list_count(cwd: str | os.PathLike, rev_range: str, *, fail: int = 0) -> int:
    res = _git(cwd, "rev-list", "--count", rev_range)
    out = res.stdout.strip()
    return int(out) if res.returncode == 0 and out.isdigit() else fail


def fetch_missing_commit(repo: Path, sha: str) -> None:
    """Fetch `sha` from origin unless it is already local.

    A merged PR's head is often missing locally: a push from elsewhere or a
    server-side branch update, then GitHub deletes the branch on merge, so a
    plain fetch never brings it. GitHub still serves it by SHA (`refs/pull/N/head`).
    """
    if _git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        fetch(repo, "--quiet", "origin", sha)


def is_ancestor(wt_path: Path, sha: str) -> bool:
    """Anything but a clean exit 0 is False, so an unknown sha never triggers a teardown.
    Autoclose's signal, not a commit count: reaps a merged head with main pulled on top, keeps a
    reused branch name on new lineage."""
    return _ok(wt_path, "merge-base", "--is-ancestor", sha, "HEAD")


def head_contained_in(wt_path: Path, sha: str) -> bool:
    """True if HEAD is reachable from `sha`: the worktree is at or behind it.

    The inverse of `is_ancestor`. A review worktree that never pulled the
    author's later pushes sits behind the PR's merge head, so every commit it
    holds is part of the merge. False on an unknown `sha`, like `is_ancestor`.
    """
    return _git(wt_path, "merge-base", "--is-ancestor", "HEAD", sha).returncode == 0


def local_commits_past(wt_path: Path, sha: str) -> int | None:
    res = _git(
        wt_path,
        "rev-list",
        "--count",
        "--no-merges",
        "HEAD",
        f"^{sha}",
        "--not",
        "--remotes",
    )
    out = res.stdout.strip()
    return int(out) if res.returncode == 0 and out.isdigit() else None


def has_unique_commits(wt_path: Path, base: str) -> bool:
    return _rev_list_count(wt_path, f"{base}..HEAD") > 0


def branch_commits_ahead(repo: Path, base: str, branch: str) -> int:
    """-1 on git failure, so callers refuse to delete on an unverifiable result."""
    return _rev_list_count(repo, f"{base}..{branch}", fail=-1)


def current_branch(cwd: str | os.PathLike) -> str:
    res = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if res.returncode != 0:
        return ""
    branch = res.stdout.strip()
    if branch and branch != "HEAD":
        return branch
    gitdir = _gitdir(Path(cwd))
    return _rebase_head_name(gitdir) or "" if gitdir else ""


def slugify(s: str, max_len: int = 30) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:max_len].rstrip("-")


_BASE_BRANCH_SEG_RE = re.compile(r"^(?:master|main)/")
# `(?=.)` keeps a bare-ticket branch (`pe-4516`) from collapsing to "".
_LEADING_TICKET_RE = re.compile(r"^(?:[a-z]+-\d+|\d+)-(?=.)")


def branch_label(branch: str, branch_prefix: str = "") -> str:
    if branch_prefix and branch.startswith(branch_prefix):
        branch = branch[len(branch_prefix) :]
    branch = _BASE_BRANCH_SEG_RE.sub("", branch)
    # Cap only after stripping the ticket so truncation never eats the description.
    return _LEADING_TICKET_RE.sub("", slugify(branch, max_len=200))[:30].rstrip("-")


def collision_free(path: Path) -> Path:
    cand, i = path, 2
    while cand.exists():
        cand = path.with_name(f"{path.name}-{i}")
        i += 1
    return cand


def main_worktree_path(cwd: str | os.PathLike | None = None) -> Path | None:
    res = _git(cwd if cwd is not None else ".", "worktree", "list", "--porcelain")
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            return Path(line.split(" ", 1)[1]).resolve()
    return None


def worktree_root(cwd: str | os.PathLike | None = None) -> Path | None:
    res = _git(cwd if cwd is not None else ".", "rev-parse", "--show-toplevel")
    if res.returncode != 0:
        return None
    top = res.stdout.strip()
    return Path(top).resolve() if top else None


def worktree_for_branch(repo_dir: Path, branch: str) -> Path | None:
    for wt in worktrees(repo_dir):
        if wt.branch == branch and wt.path.exists():
            return wt.path
    return None


def _has_local_branch(repo: Path, branch: str) -> bool:
    return _ok(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")


def has_remote_branch(repo: Path, branch: str) -> bool:
    # Full ref: ls-remote's suffix matching would let `cship` match `refs/heads/*/cship`.
    return _ok(
        repo, "ls-remote", "--exit-code", "--heads", "origin", f"refs/heads/{branch}"
    )


def _fetch_remote_branch(repo: Path, branch: str) -> bool:
    exists = has_remote_branch(repo, branch)
    if exists:
        res = fetch(repo, "origin", f"{branch}:{branch}")
        if res.returncode != 0:
            raise RuntimeError(
                f"git fetch origin {branch} failed: {res.stderr.strip()}"
            )
    return exists


def list_local_branches(repo: Path) -> list[str]:
    res = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def origin_base_resolves(repo: Path, base: str) -> bool:
    return _ok(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{base}")


def _fetch_pr_head(repo: Path, pr_num: str, branch: str) -> None:
    # Never force into an existing local branch: only fast-forward it, keep it, or refuse.
    src = f"refs/pull/{pr_num}/head"
    git = ["git", "-C", str(repo)]
    if not _has_local_branch(repo, branch):
        run([*git, "fetch", "origin", f"+{src}:refs/heads/{branch}"])
        return
    run([*git, "fetch", "origin", src])
    head = _git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()

    def anc(a: str, b: str) -> bool:
        return _ok(repo, "merge-base", "--is-ancestor", a, b)

    if anc(head, branch):
        return
    if anc(branch, head):
        run([*git, "update-ref", f"refs/heads/{branch}", head])
        return
    raise RuntimeError(
        f"local branch {branch!r} has diverged from PR #{pr_num}; refusing to overwrite it"
    )


PLAN_FILE = "plan.md"


def exclude_plan_file(repo: Path) -> None:
    """Never raises: failing only means plan.md blocks a close as before."""
    res = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if res.returncode != 0:
        return
    exclude = Path(res.stdout.strip()) / "info" / "exclude"
    line = f"/{PLAN_FILE}"
    try:
        text = exclude.read_text() if exclude.exists() else ""
        if line in text.splitlines():
            return
        exclude.parent.mkdir(parents=True, exist_ok=True)
        sep = "" if not text or text.endswith("\n") else "\n"
        with exclude.open("a") as f:
            f.write(f"{sep}{line}\n")
    except OSError:
        return


def _worktree_add(repo: Path, *args: str) -> None:
    run(["git", "-C", str(repo), "worktree", "add", *args])


def create_worktree(
    repo: Path,
    branch: str,
    wt_path: Path,
    *,
    base: str,
    pr_num: str | None = None,
    branch_prefix: str = "",
) -> str:
    if pr_num:
        _fetch_pr_head(repo, pr_num, branch)
        _worktree_add(repo, str(wt_path), branch)
        return branch
    _git(repo, "fetch", "origin", base)
    if _has_local_branch(repo, branch) or _fetch_remote_branch(repo, branch):
        _worktree_add(repo, str(wt_path), branch)
        return branch
    full_branch = (
        f"{branch_prefix}{branch}" if branch_prefix and "/" not in branch else branch
    )
    if full_branch != branch and _has_local_branch(repo, full_branch):
        _worktree_add(repo, str(wt_path), full_branch)
        return full_branch
    _worktree_add(repo, "-b", full_branch, str(wt_path), f"origin/{base}")
    return full_branch


def branch_exists(repo: Path, branch: str) -> bool:
    return _has_local_branch(repo, branch) or has_remote_branch(repo, branch)


def create_new_branch_worktree(
    repo: Path, branch: str, wt_path: Path, *, base: str
) -> str:
    _git(repo, "fetch", "origin", base)
    _worktree_add(repo, "-b", branch, str(wt_path), f"origin/{base}")
    return branch


def _log_lock_reason(repo: Path, wt_path: Path) -> None:
    try:
        wt_name = wt_path.name
        dotgit = wt_path / ".git"
        if dotgit.is_file():
            for line in dotgit.read_text().strip().splitlines():
                if line.startswith("gitdir:"):
                    wt_name = Path(line.split(":", 1)[1].strip()).name
                    break
        lock_file = Path(repo) / ".git" / "worktrees" / wt_name / "locked"
        if lock_file.exists():
            print(f"preempting {lock_file.read_text().strip()}", file=sys.stderr)
    except (OSError, UnicodeDecodeError):
        return


def remove_worktree(
    repo: Path, wt_path: Path, *, force: bool = False
) -> tuple[bool, str]:
    args = ["worktree", "remove"]
    if force:
        _log_lock_reason(repo, wt_path)
        args.extend(["--force", "--force"])
    return _result(repo, *args, str(wt_path))


def delete_local_branch(repo: Path, branch: str) -> tuple[bool, str]:
    # -D, not -d: a squash/rebase-merged branch has other SHAs; callers verify the merge first.
    return _result(repo, "branch", "-D", branch)


def checkout_branch(repo: Path, branch: str) -> tuple[bool, str]:
    return _result(repo, "checkout", branch)


def prune_worktrees(repo: Path) -> None:
    res = _git(repo, "worktree", "prune")
    if res.returncode != 0:
        print(
            f"  warn: git worktree prune failed for {repo.name}: {res.stderr.strip()}",
            file=sys.stderr,
            flush=True,
        )


def ahead_of_origin(cwd: str | os.PathLike, branch: str) -> int:
    return _rev_list_count(cwd, f"origin/{branch}..HEAD") if branch else 0


def behind_of_origin(cwd: str | os.PathLike, branch: str) -> int:
    return _rev_list_count(cwd, f"HEAD..origin/{branch}") if branch else 0


def behind_of_base(cwd: str | os.PathLike, base: str, remote: str = "origin") -> int:
    return _rev_list_count(cwd, f"HEAD..{remote}/{base}") if base else 0


def ahead_of_base(cwd: str | os.PathLike, base: str, remote: str = "origin") -> int:
    return _rev_list_count(cwd, f"{remote}/{base}..HEAD") if base else 0


def head_oid(cwd: str | os.PathLike) -> str:
    res = _git(cwd, "rev-parse", "HEAD")
    return res.stdout.strip() if res.returncode == 0 else ""


def resync_to_origin(wt_path: Path, branch: str, *, expected_head: str) -> bool:
    """Hard-reset onto a rewritten origin/<branch>, only when HEAD still equals `expected_head`
    and the tree is clean, i.e. there is provably no local work to lose."""
    if not branch or not expected_head:
        return False
    dirty = count_dirty(wt_path, strict=True)
    if dirty is None or dirty > 0 or head_oid(wt_path) != expected_head:
        return False
    return _ok(wt_path, "fetch", "origin", branch) and _ok(
        wt_path, "reset", "--hard", f"origin/{branch}"
    )


class GitStatusCounts(NamedTuple):
    staged: int
    unstaged: int
    untracked: int


def count_status(wt_path: Path) -> GitStatusCounts:
    res = _git(wt_path, "status", "--porcelain")
    if res.returncode != 0:
        return GitStatusCounts(0, 0, 0)
    staged = unstaged = untracked = 0
    for line in res.stdout.splitlines():
        if len(line) < 2:
            continue
        if line[:2] == "??":
            untracked += 1
            continue
        staged += line[0] in "MADRC"
        unstaged += line[1] in "MD"
    return GitStatusCounts(staged, unstaged, untracked)


_SCP_REMOTE_RE = re.compile(r"^[^/@]+@(?P<host>[^:/]+):")
_URL_REMOTE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^/@]*@)?(?P<host>[^/:]+)")

GITHUB_HOST = "github.com"


@cache
def origin_host(repo: str | os.PathLike) -> str:
    """ "" means github.com or unparsable (see gh.gh_env)."""
    r = _git(repo, "remote", "get-url", "origin")
    if r.returncode != 0:
        return ""
    return url_host(r.stdout.strip())


def url_host(url: str) -> str:
    """Hostname of a remote or web URL, with `origin_host`'s "" sentinel for
    github.com and anything unparsable."""
    m = _SCP_REMOTE_RE.match(url) or _URL_REMOTE_RE.match(url)
    if not m:
        return ""
    host = m.group("host").casefold()
    return "" if host in (GITHUB_HOST, f"www.{GITHUB_HOST}") else host


def origin_head_branch(repo: Path) -> str | None:
    r = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if r.returncode != 0:
        return None
    return r.stdout.strip().removeprefix("origin/") or None


def log_since(repo: Path, since: str, limit: int = 20) -> str | None:
    r = _git(
        repo,
        "log",
        "refs/remotes/origin/HEAD",
        f"--since={since}",
        f"--max-count={limit}",
        "--format=%h%x09%an%x09%s",
    )
    return r.stdout if r.returncode == 0 else None


def user_name(repo: Path) -> str:
    r = _git(repo, "config", "user.name")
    return r.stdout.strip() if r.returncode == 0 else ""


def ff_default_branch_worktrees(
    repo: Path, wts: list[Worktree], *, default: str | None = None, dry: bool = False
) -> list[tuple[Worktree, int]]:
    if default is None:
        default = origin_head_branch(repo)
    if default is None:
        return []
    advanced: list[tuple[Worktree, int]] = []
    for wt in wts:
        if wt.branch != default or wt.dirty_count > 0:
            continue
        if not _ok(wt.path, "fetch", "origin", wt.branch):
            continue
        behind = _rev_list_count(wt.path, f"HEAD..origin/{wt.branch}", fail=-1)
        if behind <= 0:
            continue
        if not dry and not _ok(wt.path, "merge", "--ff-only", f"origin/{wt.branch}"):
            continue
        advanced.append((wt, behind))
    return advanced


def log_ff_advances(advances: list[tuple[Worktree, int]], *, dry: bool = False) -> None:
    from .colors import dim
    from .log_format import verb

    action = "[dry] ff-main" if dry else "ff-main"
    for wt, behind in advances:
        plural = "s" if behind != 1 else ""
        print(
            f"  {verb(action)} {wt.short} → origin/{wt.branch}"
            f"  {dim(f'{behind} commit{plural}')}",
            flush=True,
        )
