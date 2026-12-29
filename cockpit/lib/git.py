"""Git/worktree helpers."""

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
    """Exit cleanly with a one-liner if `git` is not on PATH.

    Mirrors `lib.cmux.require_workspace_binary`: surfaces a structured
    install hint at startup instead of letting a cryptic FileNotFoundError
    surface deep inside a daemon cycle.
    """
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


def _git(repo: str | os.PathLike, *args: str) -> subprocess.CompletedProcess:
    """`git -C <repo> <args>` capturing stdout/stderr as text; never raises.

    A network verb that outlives `_NETWORK_TIMEOUT_SECONDS` returns rc 124: an
    unanswered ssh otherwise holds the slow tick, and every queued close behind
    it, forever. The whole process group is killed because the ssh grandchild
    keeps the stdout pipe open past git's own death.
    """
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
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.communicate()
        return subprocess.CompletedProcess(
            cmd, 124, "", f"git {args[0]} timed out after {_NETWORK_TIMEOUT_SECONDS:g}s"
        )
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def fetch(repo: str | os.PathLike, *args: str) -> subprocess.CompletedProcess:
    """`git fetch <args>` under `_git`'s network timeout; never raises."""
    return _git(repo, "fetch", *args)


SIDEBAR_TAG_SEP = "·"


def tag_workspace_name(name: str, sidebar_tag: str = "") -> str:
    """Prefix a cmux workspace name with its repo's configured `sidebar_tag`.

    The sidebar otherwise conveys the repo by tint alone, which stops working
    somewhere under twenty repos: `colors.CMUX_COLOR_ANSI` holds sixteen names,
    several of which (Teal/Aqua, Red/Orange) don't read apart at a glance, and a
    repo with no `sidebar_color` at all carries no repo signal whatsoever. An
    explicit short tag is the part that scales; the tint stays as the fast
    pre-attentive channel.

    Opt-in per repo, so an unset tag returns `name` byte-identical and every
    existing sidebar is unchanged. Both halves of the naming path apply this
    (`Worktree.workspace_name` and `cockpit new`'s own `ws_name`) so a spawn and
    the daemon's next `reconcile_workspace_names` agree — disagreeing would
    rename every fresh workspace one tick after creation.

    A tag ending in a non-alphanumeric — in practice an emoji, the shortest tag
    there is — takes a space instead of `SIDEBAR_TAG_SEP`. The separator exists
    to part two runs of text (`mlops-os·stale`), and after a glyph the sidebar
    already reads as an icon it degenerates into a bare leading dot (`🎛️·dot`).
    Keyed on the tag's last character, not on an emoji test: a tag is short by
    construction, so any non-word ending is a mark the eye already reads as a
    boundary.
    """
    if not sidebar_tag or not name:
        return name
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

    @property
    def short(self) -> str:
        """Worktree dir basename — the path handle used for cwd→worktree
        matching and the `git worktree remove` target. NOT the sidebar label;
        see `label`."""
        return self.path.name

    @property
    def label(self) -> str:
        """Branch-derived sidebar/workspace label (see `branch_label`).

        Distinct from `short`: the label tracks the *branch* so a worktree dir
        renamed out from under its branch still gets a branch-true name. Empty
        for a detached worktree (no branch). `branch_prefix` is threaded in at
        construction (`worktrees`/`worktrees_basic`) from the repo config.
        """
        return branch_label(self.branch, self.branch_prefix)

    @property
    def workspace_name(self) -> str:
        """cmux workspace name — the branch `label`, under an optional repo tag.

        Kept as its own property (rather than folding call sites onto `label`)
        so the workspace-naming paths (spawn + `reconcile_workspace_names`) have
        one seam to change: the repo is conveyed by `sidebar_color`, and by a
        `<tag>·` prefix only where the repo opts into one (`tag_workspace_name`),
        so the two never double up by accident. The old *unconditional*
        `[<repo>]` prefix disambiguated same-label branches across repos; cockpit
        resolves workspaces by cwd→path (never by name), so that collision is
        cosmetic — the one exception being orphan-auto-spawn's name-clash skip,
        which a tag makes rarer rather than worse (two repos' `main` stop
        colliding once each carries its own tag).

        The **primary checkout** (a repo's main worktree — notably a
        `use_worktree: false` repo's single in-place session) is named after the
        **repo**, not its branch label: the label would be `master`, but the `f`
        focus path looks the session up by repo name (`_workspace_ref_by_name`),
        so spawning under `master` and searching under the repo name would never
        match — a double-spawn. Falls back to `label` when `repo_name` is unset.
        `reconcile_workspace_names` exempts primary/main worktrees, so this never
        gets force-renamed back to `master`. It takes **no** tag: the repo name
        already IS the repo, so tagging it would print the repo twice.
        """
        if self.is_primary and self.repo_name:
            return self.repo_name
        return tag_workspace_name(self.label, self.sidebar_tag)

    @property
    def dirty(self) -> bool:
        return self.dirty_count > 0


def worktree_age_seconds(path: Path, *, now: float | None = None) -> float:
    """Seconds since the worktree directory was created.

    Reads the directory's birth time (`st_birthtime`, stamped by `git worktree
    add`) where the platform exposes it (macOS/BSD); falls back to the inode
    change time (`st_ctime`) on Linux, where `os.stat` surfaces no creation time.
    Derived from the filesystem on every call — never stored, honouring the
    inventory-is-derived rule.

    Returns `inf` when the path can't be stat'd, so a transient filesystem error
    fails open to the original always-nudge behaviour rather than silently
    muting the orphan nudge forever.
    """
    try:
        st = path.stat()
    except OSError:
        return float("inf")
    created = getattr(st, "st_birthtime", None)
    if created is None:
        created = st.st_ctime
    ref = time.time() if now is None else now
    return max(0.0, ref - created)


@overload
def count_dirty(wt_path: Path, *, strict: Literal[False] = False) -> int: ...
@overload
def count_dirty(wt_path: Path, *, strict: Literal[True]) -> int | None: ...
def count_dirty(wt_path: Path, *, strict: bool = False) -> int | None:
    """Count uncommitted entries (modified/added/deleted/untracked).

    On git failure returns 0 so a transient error doesn't promote clean → WIP
    (display callers). Destructive guards pass `strict=True`, which returns
    None ("couldn't ask") instead, so an unknown state refuses.
    """
    res = _git(wt_path, "status", "--porcelain")
    if res.returncode != 0:
        return None if strict else 0
    return sum(1 for line in res.stdout.splitlines() if line.strip())


def commits_only_local(wt_path: Path, branch: str) -> int:
    """Commits on HEAD whose patch is not present on the branch's own remote.

    The guard for a branch that is not ours — a coworker's PR checked out for
    review. Their commits live on `origin/<branch>`, so nothing is lost by
    removing the worktree once the review is done; only work *we* committed on
    top of it (a review fixup never pushed) exists solely here, and that is
    exactly what this counts. Contrast `count_unlanded`, which deliberately
    spares `origin/<branch>` because our own pushed-but-unmerged work should
    still hold its worktree.

    Falls back to `count_unlanded` when `origin/<branch>` cannot be resolved,
    so a never-pushed branch still counts as having local work. Returns -1
    if git fails outright.
    """
    ref = f"origin/{branch}"
    if _git(wt_path, "rev-parse", "--verify", "--quiet", ref).returncode != 0:
        return count_unlanded(wt_path, branch)
    res = _git(wt_path, "cherry", ref, "HEAD")
    if res.returncode != 0:
        return -1
    return sum(1 for line in res.stdout.splitlines() if line.startswith("+ "))


def count_unlanded(wt_path: Path, branch: str | None) -> int:
    """Commits that are this branch's own work and have landed nowhere.

    Two independent halves, intersected — neither alone is correct:

      * **patch-id** (`git cherry origin/<default> HEAD`, whose output marks
        `+ <sha>` for an unmerged commit and `- <sha>` for one already
        upstream): every commit ahead of the default branch, minus those whose *patch* is
        already upstream under a different sha (a cherry-pick). Alone it counts
        the commits of whatever branch this one is stacked on, since those are
        equally "not in main" — which made any branch based on something other
        than the default branch permanently unclosable.
      * **reachability** (`git rev-list HEAD --not <every remote ref except
        this branch's own>`): commits that exist on no other remote branch.
        Alone it misses cherry-picks entirely (sha-based), so work someone
        landed on the default branch by cherry-pick would read as unlanded.

    A commit counts only if BOTH halves flag it. `origin/<branch>` is the one
    ref left out of the reachability negatives, so pushing this branch does NOT
    clear the count: the guard is "has this work landed", not "has it been
    pushed", and a pushed-but-unmerged branch still holds its worktree. Commits
    on the branch it is stacked on are reachable from *their* remote ref and
    drop out; so do commits already merged into the default branch.

    `origin/HEAD` is excluded alongside `origin/<branch>` because it is a
    symref: on a default-branch worktree it would otherwise re-add the very ref
    that was deliberately spared.

    GitHub squash-merges are recognized by neither half (N commits collapse to
    one upstream commit with a new sha and a combined patch-id). Callers
    establish that case separately — `teardown` via the MERGED PR state,
    autoclose via `is_ancestor(wt, headRefOid)`.

    Returns 0 if origin's default branch cannot be resolved, or if nothing is
    ahead of it. Returns -1 if git fails outright, so callers can tell
    "verified clean" from "could not check".
    """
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
        # Nothing ahead of the default branch, or a detached HEAD with no ref of
        # its own to spare — the patch-id half already answers it.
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
    raw = res.stdout.strip()
    return Path(raw) if Path(raw).is_absolute() else wt_path / raw


def is_locked(wt_path: Path) -> bool:
    """True if `git worktree lock` holds `wt_path` (git keeps the lock as `<gitdir>/locked`)."""
    gitdir = _gitdir(wt_path)
    return gitdir is not None and (gitdir / "locked").exists()


def _rebase_head_name(gitdir: Path) -> str | None:
    """If the worktree is mid-rebase, return the branch being rebased.

    During rebase, `git worktree list --porcelain` reports the worktree as
    `detached`; the original branch name lives in
    <gitdir>/rebase-{merge,apply}/head-name.
    """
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
) -> list[Worktree]:
    """List worktrees by structure only — path/branch/rebasing/merging/is_primary.

    `dirty_count` and `unlanded` are left at 0; this skips the per-worktree
    `git status` + `git cherry` forks that `worktrees()` runs. Use it when the
    caller only needs identity (path/branch), e.g. the orphan-workspace reap.

    `branch_prefix` (the repo's configured prefix) is stored on each Worktree so
    its `label` strips the prefix cleanly; callers that don't render a label can
    leave it "". `repo_name` is stored likewise for the `git-repo` cell
    (`write_git_state_cache`) and can be left "" by callers that don't cache it.
    `sidebar_tag` likewise feeds `workspace_name`, so only the callers on a
    naming path (the fast tick's rename pass, the TUI's name-keyed lookups,
    the cycle) need to pass it.
    """
    out = run(["git", "-C", str(repo_dir), "worktree", "list", "--porcelain"])
    blocks = [b for b in out.split("\n\n") if b.strip()]
    try:
        repo_resolved = repo_dir.resolve()
    except OSError:
        repo_resolved = repo_dir
    wts: list[Worktree] = []
    for block in blocks:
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
            is_primary = path_resolved == repo_resolved
            wts.append(
                Worktree(
                    path=path,
                    branch=branch,
                    rebasing=rebasing,
                    merging=merging,
                    locked=locked,
                    is_primary=is_primary,
                    branch_prefix=branch_prefix,
                    repo_name=repo_name,
                    sidebar_tag=sidebar_tag,
                )
            )
    return wts


def worktrees(
    repo_dir: Path,
    branch_prefix: str = "",
    repo_name: str = "",
    sidebar_tag: str = "",
) -> list[Worktree]:
    """Full worktree listing with dirty/unlanded counts filled in.

    Layers the per-worktree `count_dirty` + `count_unlanded` stats (run in
    parallel) onto `worktrees_basic`. Callers that don't need the counts
    should use `worktrees_basic` to skip those forks. `branch_prefix`,
    `repo_name` and `sidebar_tag` are passed through to `worktrees_basic`
    (label strip + `workspace_name`).
    """
    wts = worktrees_basic(repo_dir, branch_prefix, repo_name, sidebar_tag)

    def _stats(w: Worktree) -> tuple[int, int]:
        return count_dirty(w.path), count_unlanded(w.path, w.branch)

    with ThreadPoolExecutor(max_workers=max(1, len(wts))) as ex:
        for wt, (d, u) in zip(wts, ex.map(_stats, wts), strict=False):
            wt.dirty_count, wt.unlanded = d, u
    return wts


def repo_worktree_paths(repo_dir: Path, wts: Iterable[Worktree]) -> set[Path]:
    """Every resolved directory a session in this repo can be rooted at — the
    main checkout plus each of `wts`.

    The one home for cockpit's "match a workspace to a repo by **cwd**, never by
    path prefix" rule. A worktree usually lives in a *sibling* directory of the
    checkout, so a prefix test both misses those and claims an unrelated repo
    nested underneath; three call sites (park, the repo-header `a`, `cockpit
    broadcast --repo`) have to agree or a repo-scoped gesture reaches a
    different set of sessions depending on which one sent it.

    Takes the listing rather than calling `worktrees()`: the caller already owns
    that read, both its error handling and — load-bearing — the seam its tests
    stub. A helper that reaches for its own input silently un-mocks every caller
    that was mocking the old one, which is how a test run spawned live
    workspaces on the author's machine.
    """
    return {repo_dir.resolve(), *(wt.path.resolve() for wt in wts)}


def _rev_list_count(cwd: str | os.PathLike, rev_range: str, *, fail: int = 0) -> int:
    """`git rev-list --count <range>` → int, with `fail` returned on any error."""
    res = _git(cwd, "rev-list", "--count", rev_range)
    if res.returncode != 0:
        return fail
    out = res.stdout.strip()
    return int(out) if out.isdigit() else fail


def fetch_missing_commit(repo: Path, sha: str) -> None:
    """Fetch `sha` from origin unless it is already local.

    A merged PR's head is often missing locally: a push from elsewhere or a
    server-side branch update, then GitHub deletes the branch on merge, so a
    plain fetch never brings it. GitHub still serves it by SHA (`refs/pull/N/head`).
    """
    if _git(repo, "cat-file", "-e", f"{sha}^{{commit}}").returncode != 0:
        fetch(repo, "--quiet", "origin", sha)


def is_ancestor(wt_path: Path, sha: str) -> bool:
    """True if `sha` is reachable from the worktree's current HEAD.

    Used by autoclose to decide whether a merged PR's head (the `headRefOid`
    recorded by `fetch_merged_branches`) is still contained in the worktree.
    This is the right signal for "is the merged work done here", and it
    distinguishes the three lifecycle states a `rev-list`-count gate cannot:

    - HEAD == merge head (merged, untouched) → ancestor (reflexive) → reap.
    - merge head is a parent of HEAD (squash-merge then `git pull` main on top)
      → ancestor → reap. This is the case `count_commits_since(..) == 0` got
      wrong: pulling main advances HEAD, so the count is > 0 and the worktree
      would never autoclose.
    - merge head NOT reachable from HEAD (the branch name was reused — reset or
      re-created on a different lineage for new work after the old PR merged)
      → not an ancestor → keep. This is the case the presence-only check got
      wrong: it nuked a freshly re-created worktree minutes after creation.

    `git merge-base --is-ancestor A B` exits 0 when A is an ancestor of (or
    equal to) B, 1 when it is not, and >1 on error (e.g. `sha` unknown locally).
    Returns False on anything but a clean exit-0 so an unresolvable SHA never
    triggers a teardown.
    """
    return _git(wt_path, "merge-base", "--is-ancestor", sha, "HEAD").returncode == 0


def head_contained_in(wt_path: Path, sha: str) -> bool:
    """True if HEAD is reachable from `sha`: the worktree is at or behind it.

    The inverse of `is_ancestor`. A review worktree that never pulled the
    author's later pushes sits behind the PR's merge head, so every commit it
    holds is part of the merge. False on an unknown `sha`, like `is_ancestor`.
    """
    return _git(wt_path, "merge-base", "--is-ancestor", "HEAD", sha).returncode == 0


def local_commits_past(wt_path: Path, sha: str) -> int | None:
    """Non-merge commits on HEAD past `sha` that no remote ref holds. None on a
    git error.

    Zero means nothing beyond `sha` exists only here: main pulled in on top is
    on a remote, unpushed new work is not. The local merge commit that pulling
    main creates carries no work of its own, so it does not count."""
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
    """True if the worktree has committed work not in `base`.

    Used to filter empty scaffolds (fresh worktrees at base HEAD) when computing
    drift. Uncommitted dirt does not count as work for this check.
    """
    return _rev_list_count(wt_path, f"{base}..HEAD") > 0


def branch_commits_ahead(repo: Path, base: str, branch: str) -> int:
    """Commits on `branch` not contained in `base`, via
    `git rev-list --count {base}..{branch}`.

    Operates on a branch ref directly (not the worktree's HEAD, unlike
    `has_unique_commits`) so it works for branches that have no checked-out
    worktree — the case the daemon's branch-ref reaper handles. Returns -1 on
    git failure (unknown `base` SHA, bad ref) so a caller can refuse to delete
    on an unverifiable result rather than treating it as "0 commits, safe".
    """
    return _rev_list_count(repo, f"{base}..{branch}", fail=-1)


def current_branch(cwd: str | os.PathLike) -> str:
    """Branch name, or "" if not in a git repo or fully detached.

    Recovers the original branch when detached mid-rebase by reading
    rebase-{merge,apply}/head-name from the worktree's gitdir.
    """
    res = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    if res.returncode != 0:
        return ""
    branch = res.stdout.strip()
    if branch and branch != "HEAD":
        return str(branch)
    gitdir = _gitdir(Path(cwd))
    return _rebase_head_name(gitdir) or "" if gitdir else ""


def slugify(s: str, max_len: int = 30) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    # rstrip again after truncation: the cap can land mid-separator and leave a
    # trailing "-" that the pre-truncation strip("-") above didn't catch.
    return s[:max_len].rstrip("-")


# A leading base-branch segment (`master/`, `main/`) — it denotes the branch's
# base, not anything identifying, so it is dropped from the label. The trailing
# `/` is required so `mainframe-thing` / a branch literally named `master` are
# never touched. Same trunk set as `constants.MAIN_BRANCHES`, here as a
# prefix-stripping regex rather than a membership set.
_BASE_BRANCH_SEG_RE = re.compile(r"^(?:master|main)/")

# A leading Linear-ticket (`pe-4608-`) or bare PR/issue number (`123-`) token
# at the head of a slugified branch. The `(?=.)` lookahead refuses to strip when
# nothing descriptive follows, so a bare-ticket branch (`pe-4516`) keeps its id
# rather than collapsing to "".
_LEADING_TICKET_RE = re.compile(r"^(?:[a-z]+-\d+|\d+)-(?=.)")


def branch_label(branch: str, branch_prefix: str = "") -> str:
    """Sidebar/workspace label derived from a branch name.

    Four steps:
      1. Strip the repo's configured `branch_prefix` (e.g. `khivi/`) when the
         branch carries it.
      2. Drop a leading base-branch segment (`master/`, `main/`) — it marks the
         branch's base, not anything identifying.
      3. Slugify the remainder — collapsing any surviving `/` to `-` so a
         multi-segment branch keeps its remaining identity.
      4. Drop a leading ticket/PR token (`pe-4608-`, `123-`) so the label reads
         as the human description, NOT the tracker id — but only when something
         descriptive follows (a bare-ticket branch keeps its id).

        khivi/pe-4608-understand-dag-builder  →  understand-dag-builder
        khivi/123-fix-login-bug               →  fix-login-bug
        khivi/pe-4516            (no desc)     →  pe-4516
        khivi/master/fnox-age                 →  fnox-age
        feature/thing            (no prefix)  →  feature-thing
        ""                       (detached)   →  ""

    `branch_prefix` defaults to "" so a caller without repo config still gets a
    slugified, ticket-stripped branch, just with the user prefix left on.
    """
    if branch_prefix and branch.startswith(branch_prefix):
        branch = branch[len(branch_prefix) :]
    branch = _BASE_BRANCH_SEG_RE.sub("", branch)
    # Normalize without meaningful truncation, strip the leading ticket, then
    # apply the real 30-char cap so truncation never eats the description tail.
    slug = slugify(branch, max_len=200)
    slug = _LEADING_TICKET_RE.sub("", slug)
    return slug[:30]


def collision_free(path: Path) -> Path:
    """Return `path` if free; otherwise append -2/-3/... until unused."""
    if not path.exists():
        return path
    i = 2
    while True:
        cand = path.with_name(f"{path.name}-{i}")
        if not cand.exists():
            return cand
        i += 1


def main_worktree_path(cwd: str | os.PathLike | None = None) -> Path | None:
    """Return the main (first) worktree path, or None if not in a git repo."""
    res = _git(cwd if cwd is not None else ".", "worktree", "list", "--porcelain")
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        if line.startswith("worktree "):
            return Path(line.split(" ", 1)[1]).resolve()
    return None


def worktree_root(cwd: str | os.PathLike | None = None) -> Path | None:
    """Return the enclosing worktree's own root, or None if not in a git repo.

    The sibling of `main_worktree_path`: that one answers "which checkout was
    this cut from", this one "which worktree am I standing in". A CLI run from a
    subdirectory needs the latter, since cmux keys the diff-comment store by
    repo root and a subdirectory is not one.
    """
    res = _git(cwd if cwd is not None else ".", "rev-parse", "--show-toplevel")
    if res.returncode != 0:
        return None
    top = res.stdout.strip()
    return Path(top).resolve() if top else None


def find_worktree_root(path: str | os.PathLike) -> Path | None:
    """`worktree_root` without a subprocess: the nearest ancestor holding a `.git`
    entry (a dir, or the file a linked worktree has). Resolved, like `worktree_root`."""
    start = Path(path).resolve()
    for d in (start, *start.parents):
        if d.is_dir() and (d / ".git").exists():
            return d
    return None


def worktree_for_branch(repo_dir: Path, branch: str) -> Path | None:
    for wt in worktrees(repo_dir):
        if wt.branch == branch and wt.path.exists():
            return wt.path
    return None


def _has_local_branch(repo: Path, branch: str) -> bool:
    return (
        _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode
        == 0
    )


def _fetch_remote_branch(repo: Path, branch: str) -> bool:
    """Return True and fetch branch locally if it exists on origin.

    Uses the full `refs/heads/{branch}` ref so ls-remote's suffix matching
    cannot falsely claim a remote exists (e.g. `cship` would otherwise match
    `refs/heads/*/cship` and trip a follow-up `fetch origin cship:cship`).
    """
    exists = (
        _git(
            repo,
            "ls-remote",
            "--exit-code",
            "--heads",
            "origin",
            f"refs/heads/{branch}",
        ).returncode
        == 0
    )
    if exists:
        res = fetch(repo, "origin", f"{branch}:{branch}")
        if res.returncode != 0:
            raise RuntimeError(
                f"git fetch origin {branch} failed: {res.stderr.strip()}"
            )
    return exists


def has_remote_branch(repo: Path, branch: str) -> bool:
    """True if `refs/heads/{branch}` exists on origin (exact match).

    Public surface for the daemon's branch-ref reaper; also shared by
    `branch_exists`.
    """
    return (
        _git(
            repo,
            "ls-remote",
            "--exit-code",
            "--heads",
            "origin",
            f"refs/heads/{branch}",
        ).returncode
        == 0
    )


def list_local_branches(repo: Path) -> list[str]:
    """All local branch short names (`refs/heads/*`). Empty list on git failure.

    `for-each-ref` rather than `git branch` so the output is plain ref names with
    no current-branch `*` marker or column padding to strip.
    """
    res = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/")
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def origin_base_resolves(repo: Path, base: str) -> bool:
    """True if the tracking ref `origin/{base}` resolves locally.

    This is the start-point cockpit cuts new worktrees from — both
    `create_worktree` and `create_new_branch_worktree` pass `origin/{base}` to
    `git worktree add`. A `git clone --bare` writes an empty fetch refspec, so it
    has no `refs/remotes/origin/*` and this returns False even though
    `refs/heads/{base}` exists — the "worktree silently not created" setup that
    `preflight._warn_unresolvable_base` surfaces. Purely local: no network.
    """
    return (
        _git(
            repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{base}"
        ).returncode
        == 0
    )


def _fetch_pr_head(repo: Path, pr_num: str, branch: str) -> None:
    """Fetch `refs/pull/{pr_num}/head` into local `branch` without losing work.

    A forced fetch into an existing local branch would repoint it and drop any
    unpushed commits (or hijack an unrelated branch that shares a fork PR's head
    name). With a local branch present, fetch to FETCH_HEAD and only fast-forward
    it; keep it if it already contains the PR head; refuse if the two diverge.
    """
    src = f"refs/pull/{pr_num}/head"
    if not _has_local_branch(repo, branch):
        run(["git", "-C", str(repo), "fetch", "origin", f"+{src}:refs/heads/{branch}"])
        return
    run(["git", "-C", str(repo), "fetch", "origin", src])
    head = _git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()

    def anc(a: str, b: str) -> bool:
        return _git(repo, "merge-base", "--is-ancestor", a, b).returncode == 0

    if anc(head, branch):
        return
    if anc(branch, head):
        run(["git", "-C", str(repo), "update-ref", f"refs/heads/{branch}", head])
        return
    raise RuntimeError(
        f"local branch {branch!r} has diverged from PR #{pr_num}; "
        "refusing to overwrite it"
    )


PLAN_FILE = "plan.md"


def exclude_plan_file(repo: Path) -> None:
    """Add a root-anchored `plan.md` rule to the repo's local `info/exclude`, once.

    The plan prompts tell every seeded session to leave an untracked `plan.md`
    in the worktree root. Unignored, it counts as uncommitted and blocks every
    close. `info/exclude` is never committed and is shared by every worktree,
    and `git worktree remove` deletes ignored files without `--force`. Never
    raises: a failure only means the file blocks a close as before.
    """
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


def create_worktree(
    repo: Path,
    branch: str,
    wt_path: Path,
    *,
    base: str,
    pr_num: str | None = None,
    branch_prefix: str = "",
) -> str:
    """Create a worktree at `wt_path` for `branch`. Returns the final branch name.

    Resolution order:
      1. PR num         → fetch pull/{N}/head into local ref
      2. local          → branch already exists locally
      3. remote         → fetch from origin into local ref
      4. local-prefixed → `{branch_prefix}{branch}` already exists locally,
                          left behind by a forced teardown — attach to it
                          rather than crashing on `-b`
      5. new            → create from origin/{base} (prefix applied to short names)
    """
    if pr_num:
        _fetch_pr_head(repo, pr_num, branch)
        run(["git", "-C", str(repo), "worktree", "add", str(wt_path), branch])
        return branch

    _git(repo, "fetch", "origin", base)

    if _has_local_branch(repo, branch) or _fetch_remote_branch(repo, branch):
        run(["git", "-C", str(repo), "worktree", "add", str(wt_path), branch])
        return branch

    full_branch = (
        f"{branch_prefix}{branch}" if branch_prefix and "/" not in branch else branch
    )
    if full_branch != branch and _has_local_branch(repo, full_branch):
        run(["git", "-C", str(repo), "worktree", "add", str(wt_path), full_branch])
        return full_branch
    run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-b",
            full_branch,
            str(wt_path),
            f"origin/{base}",
        ]
    )
    return full_branch


def branch_exists(repo: Path, branch: str) -> bool:
    """True if `branch` exists locally or on origin (exact ref match)."""
    return _has_local_branch(repo, branch) or has_remote_branch(repo, branch)


def create_new_branch_worktree(
    repo: Path, branch: str, wt_path: Path, *, base: str
) -> str:
    """Create a worktree at `wt_path` on a *new* branch `branch` cut from `origin/{base}`.

    Caller has already ensured `branch` does not exist locally, remotely, or
    as a worktree. Skips the local/remote-attach resolution that
    `create_worktree` performs. Returns the branch name (unchanged).
    """
    _git(repo, "fetch", "origin", base)
    run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-b",
            branch,
            str(wt_path),
            f"origin/{base}",
        ]
    )
    return branch


def _log_lock_reason(repo: Path, wt_path: Path) -> None:
    """Best-effort: print `preempting <lock-reason>` to stderr for a locked worktree.

    Resolves the admin dir via the worktree's own `.git` file
    (`gitdir: <repo>/.git/worktrees/<wt-name>`), falling back to `wt_path.name`.
    Swallows FS read errors so a lock log never blocks remove_worktree.
    """
    try:
        wt_name = wt_path.name
        dotgit = wt_path / ".git"
        if dotgit.is_file():
            content = dotgit.read_text().strip()
            for line in content.splitlines():
                if line.startswith("gitdir:"):
                    gitdir = line.split(":", 1)[1].strip()
                    wt_name = Path(gitdir).name
                    break
        lock_file = Path(repo) / ".git" / "worktrees" / wt_name / "locked"
        if lock_file.exists():
            reason = lock_file.read_text().strip()
            print(f"preempting {reason}", file=sys.stderr)
    except (OSError, UnicodeDecodeError):
        return


def remove_worktree(
    repo: Path, wt_path: Path, *, force: bool = False
) -> tuple[bool, str]:
    """Run `git worktree remove`. Returns (ok, stderr) — non-raising.

    With `force=True`, passes `--force --force` so git overrides its refusal
    to remove a locked worktree, and logs the lock reason (if any) to stderr
    first so the operator sees what was preempted.
    """
    args = ["worktree", "remove"]
    if force:
        _log_lock_reason(repo, wt_path)
        args.extend(["--force", "--force"])
    args.append(str(wt_path))
    res = _git(repo, *args)
    return res.returncode == 0, res.stderr.strip()


def delete_local_branch(repo: Path, branch: str) -> tuple[bool, str]:
    """Delete `branch` from the local repo with `git branch -D`. Returns
    (ok, stderr) — non-raising, mirroring `remove_worktree`'s contract.

    Uses `-D` (force) rather than `-d` deliberately. `-d` only deletes a branch
    git considers merged into the *current* HEAD or its upstream; teardown runs
    from the main checkout (HEAD = the default branch), and a squash- or rebase-
    merged feature branch has different SHAs than the default branch, so `-d`
    would refuse for the common merge case (this is the same patch-id blind spot
    `count_unlanded` documents). Callers establish the merge via the
    authoritative `gh pr list --state merged` signal and gate on there being no
    post-merge local commits before reaching here, so `-D` is the right tool.
    """
    res = _git(repo, "branch", "-D", branch)
    return res.returncode == 0, res.stderr.strip()


def checkout_branch(repo: Path, branch: str) -> tuple[bool, str]:
    """`git checkout <branch>` in `repo`. Returns (ok, stderr) — non-raising,
    mirroring `delete_local_branch`/`remove_worktree`'s contract.

    Teardown of a primary checkout parked on a feature branch uses this to move
    HEAD back onto the default branch before deleting the feature ref: git
    refuses `branch -D` of the currently checked-out branch, so the checkout must
    happen first.
    """
    res = _git(repo, "checkout", branch)
    return res.returncode == 0, res.stderr.strip()


def prune_worktrees(repo: Path) -> None:
    """Run `git worktree prune` — drop admin entries for deleted directories.

    A worktree directory removed on disk out-of-band (manual `rm`, an OS
    tmpdir wipe) leaves a stale entry in `.git/worktrees/` that `worktrees()`
    still reports. Pruning before each cycle reads the list keeps downstream
    teardown/autoclose from acting on a path that no longer exists.

    Non-raising: a failed prune leaves the stale entry in place (the pre-fix
    behaviour) and logs a warning rather than aborting the cycle. Prune only
    removes entries whose directory is gone, so it can never drop a live
    worktree.
    """
    res = _git(repo, "worktree", "prune")
    if res.returncode != 0:
        print(
            f"  warn: git worktree prune failed for {repo.name}: {res.stderr.strip()}",
            file=sys.stderr,
            flush=True,
        )


def ahead_of_origin(cwd: str | os.PathLike, branch: str) -> int:
    """Commits HEAD is ahead of `origin/{branch}`. Returns 0 on any failure
    (no remote ref, branch never pushed, git error). The footer pill
    treats 0 as "nothing to show", which is the right behavior in all
    failure modes.
    """
    if not branch:
        return 0
    return _rev_list_count(cwd, f"origin/{branch}..HEAD")


def behind_of_origin(cwd: str | os.PathLike, branch: str) -> int:
    """Commits HEAD is behind `origin/{branch}`. Returns 0 on any failure."""
    if not branch:
        return 0
    return _rev_list_count(cwd, f"HEAD..origin/{branch}")


def behind_of_base(cwd: str | os.PathLike, base: str, remote: str = "origin") -> int:
    """Commits HEAD is behind `{remote}/{base}` — rebase-staleness vs the
    base branch. Returns 0 on any failure (no remote ref, base unknown,
    git error). Caller is responsible for fetching `{remote}/{base}` first;
    this function does not hit the network. `remote` defaults to `origin`;
    a fork can point it at `upstream` (see `config.base_remote`).
    """
    if not base:
        return 0
    return _rev_list_count(cwd, f"HEAD..{remote}/{base}")


def ahead_of_base(cwd: str | os.PathLike, base: str, remote: str = "origin") -> int:
    """Commits HEAD is ahead of `{remote}/{base}` — branch divergence from
    the base branch. Returns 0 on any failure. Like `behind_of_base`,
    this is a local rev-list; caller is responsible for any prior fetch.
    """
    if not base:
        return 0
    return _rev_list_count(cwd, f"{remote}/{base}..HEAD")


def head_oid(cwd: str | os.PathLike) -> str:
    """The worktree's current HEAD sha, or "" on any failure."""
    res = _git(cwd, "rev-parse", "HEAD")
    return res.stdout.strip() if res.returncode == 0 else ""


def resync_to_origin(wt_path: Path, branch: str, *, expected_head: str) -> bool:
    """Hard-reset a worktree onto a rewritten `origin/{branch}`. Returns True
    when it moved.

    The counterpart to a REBASE-method `update_pull_request_branch`: GitHub
    rewrote the head, so the local checkout is now diverged and (under
    `pull.ff = only`) cannot pull. Nothing else reconciles that, and a fleet of
    diverged worktrees is worse than the staleness the update fixed.

    `expected_head` is what makes a hard reset safe: the caller passes the sha
    the branch had *before* the update, and this refuses unless HEAD still
    matches it. That proves the worktree holds nothing origin didn't already
    have, so there is no local work to discard — a weaker "is it clean" test
    would happily reset away committed-but-unpushed commits. A dirty tree is
    refused for the same reason. Both failure modes leave the worktree exactly
    as it was, for a human to resolve.
    """
    if not branch or not expected_head:
        return False
    dirty = count_dirty(wt_path, strict=True)
    if dirty is None or dirty > 0:
        return False
    if head_oid(wt_path) != expected_head:
        return False
    if _git(wt_path, "fetch", "origin", branch).returncode != 0:
        return False
    return _git(wt_path, "reset", "--hard", f"origin/{branch}").returncode == 0


class GitStatusCounts(NamedTuple):
    staged: int
    unstaged: int
    untracked: int


def count_status(wt_path: Path) -> GitStatusCounts:
    """Parse `git status --porcelain` once and return staged/unstaged/untracked counts.

    Porcelain v1 format: two status chars `XY` followed by space and path.
    X = index status, Y = worktree status. `??` marks untracked.
    """
    res = _git(wt_path, "status", "--porcelain")
    if res.returncode != 0:
        return GitStatusCounts(0, 0, 0)
    staged = unstaged = untracked = 0
    for line in res.stdout.splitlines():
        if len(line) < 2:
            continue
        xy = line[:2]
        if xy == "??":
            untracked += 1
            continue
        if line[0] in "MADRC":
            staged += 1
        if line[1] in "MD":
            unstaged += 1
    return GitStatusCounts(staged, unstaged, untracked)


_SCP_REMOTE_RE = re.compile(r"^[^/@]+@(?P<host>[^:/]+):")
_URL_REMOTE_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^/@]*@)?(?P<host>[^/:]+)")

GITHUB_HOST = "github.com"


@cache
def origin_host(repo: str | os.PathLike) -> str:
    """Hostname of `origin`, or "" for github.com and anything unparsable.

    "" is the sentinel for "state no host" — see `gh.gh_env`. Reading the
    remote rather than asking `gh` keeps this offline and callable before any
    `gh` invocation. Cached: the daemon re-derives inventory every cycle while a
    repo's origin does not move under it.
    """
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
    """Return the branch `origin/HEAD` points at (e.g. 'main'), or None."""
    r = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if r.returncode != 0:
        return None
    return r.stdout.strip().removeprefix("origin/") or None


def log_since(repo: Path, since: str, limit: int = 20) -> str | None:
    """`origin/HEAD`'s commits after `since` as `%h<TAB>%an<TAB>%s` lines, or
    None when the repo has no `origin/HEAD` or git fails. Reads the ref the
    last fetch left; never fetches."""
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
    """`git config user.name` for `repo`, or `""` when unset."""
    r = _git(repo, "config", "user.name")
    return r.stdout.strip() if r.returncode == 0 else ""


def ff_default_branch_worktrees(
    repo: Path, wts: list[Worktree], *, default: str | None = None, dry: bool = False
) -> list[tuple[Worktree, int]]:
    """Fast-forward each clean worktree on the repo's `origin/HEAD` branch.

    Returns the (worktree, behind_count) entries that were fast-forwarded — or
    would be, when `dry=True`. Skips dirty worktrees and non-default branches.
    Uses `--ff-only`, so a diverged history is refused rather than merged; a
    refused worktree never moved and is left out of the returned entries.

    `default` lets a caller that already resolved `origin/HEAD` (the slow cycle)
    pass it in to avoid a redundant `symbolic-ref`; left None it resolves here.
    """
    if default is None:
        default = origin_head_branch(repo)
    if default is None:
        return []
    advanced: list[tuple[Worktree, int]] = []
    for wt in wts:
        if wt.branch != default or wt.dirty_count > 0:
            continue
        if _git(wt.path, "fetch", "origin", wt.branch).returncode != 0:
            continue
        behind = _rev_list_count(wt.path, f"HEAD..origin/{wt.branch}", fail=-1)
        if behind <= 0:
            continue
        if not dry:
            r = _git(wt.path, "merge", "--ff-only", f"origin/{wt.branch}")
            if r.returncode != 0:
                continue
        advanced.append((wt, behind))
    return advanced


def log_ff_advances(advances: list[tuple[Worktree, int]], *, dry: bool = False) -> None:
    """Print one `ff-main` line per (worktree, behind) from
    `ff_default_branch_worktrees`. Shared by cockpit's per-cycle log and
    teardown's post-close chore so the rendering stays in sync.
    """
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
