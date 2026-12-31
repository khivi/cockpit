"""Tests for lib.git.

Covers branch-existence helpers (pinning down the suffix-match bug in
_fetch_remote_branch where a bare branch name like `cship` used to match
`refs/heads/*/cship` on `ls-remote --heads`), ahead/behind helpers, and
remove_worktree double-force + lock-reason logging.
"""

from __future__ import annotations

import subprocess

import pytest

import cockpit.lib.git as gitlib
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.git import (
    SIDEBAR_TAG_SEP,
    Worktree,
    _fetch_remote_branch,
    _has_local_branch,
    ahead_of_base,
    ahead_of_origin,
    behind_of_base,
    behind_of_origin,
    branch_commits_ahead,
    branch_exists,
    branch_label,
    checkout_branch,
    collision_free,
    count_dirty,
    create_worktree,
    current_branch,
    delete_local_branch,
    exclude_plan_file,
    fetch_missing_commit,
    has_remote_branch,
    head_contained_in,
    is_ancestor,
    list_local_branches,
    main_worktree_path,
    origin_base_resolves,
    prune_worktrees,
    remove_worktree,
    require_git,
    slugify,
    tag_workspace_name,
    worktree_age_seconds,
    worktree_root,
    worktrees,
    worktrees_basic,
)


def _committer_env():
    import os

    return {
        **os.environ,
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
    }


# ── branch_label / Worktree.label ────────────────────────────────────────────


@pytest.mark.parametrize(
    "branch, prefix, expected",
    [
        # Prefix stripped, then leading ticket dropped → human description.
        ("khivi/pe-4608-understand-dag-builder", "khivi/", "understand-dag-builder"),
        # Bare PR/issue number prefix is stripped too.
        ("khivi/123-fix-login-bug", "khivi/", "fix-login-bug"),
        # Bare ticket with no description keeps its id (never collapses to "").
        ("khivi/pe-4516", "khivi/", "pe-4516"),
        # A leading base-branch segment (`master/`) is dropped — it marks the
        # base, not identity.
        ("khivi/master/fnox-age", "khivi/", "fnox-age"),
        ("khivi/main/some-thing", "khivi/", "some-thing"),
        # A branch literally named after a main branch is NOT blanked (no
        # trailing `/` → not a base segment).
        ("khivi/master", "khivi/", "master"),
        # `main` must not false-match a longer word.
        ("khivi/mainframe-port", "khivi/", "mainframe-port"),
        # No configured prefix → slugified branch, user prefix left on.
        ("feature/thing", "", "feature-thing"),
        # Detached worktree (no branch) → empty label.
        ("", "khivi/", ""),
        # Prefix absent from the branch → not stripped; the surviving leading
        # `other` token isn't a `letters-digits` ticket, so it stays too.
        ("other/pe-9-do-x", "khivi/", "other-pe-9-do-x"),
        # A leading word that merely contains a digit (no `letters-digits`
        # boundary) is not a ticket and is preserved.
        ("khivi/v2-refactor", "khivi/", "v2-refactor"),
    ],
)
def test_branch_label_transforms(branch, prefix, expected):
    assert branch_label(branch, prefix) == expected


def test_branch_label_truncates_after_ticket_strip(tmp_path):
    """The 30-char cap is applied AFTER stripping the ticket, so a long
    description is not pre-truncated by the ticket token's width."""
    branch = "khivi/pe-4608-" + "a" * 40
    assert branch_label(branch, "khivi/") == "a" * 30


def test_slugify_no_trailing_dash_after_truncation():
    """The 30-char cap can land mid-separator; the result must not end in '-'
    (the pre-truncation strip can't see the cut introduced by the cap)."""
    # 29 chars then a separator-producing space at index 30 → cap would leave "-".
    s = slugify("a" * 29 + " tail")
    assert len(s) <= 30
    assert not s.endswith("-")


def test_worktree_label_uses_stored_prefix(tmp_path):
    """`Worktree.label` strips the prefix threaded in at construction; `short`
    stays the dir basename."""
    wt = Worktree(
        path=tmp_path / "pe-4516",
        branch="khivi/pe-4608-understand-dag-builder",
        branch_prefix="khivi/",
    )
    assert wt.short == "pe-4516"
    assert wt.label == "understand-dag-builder"


def test_worktree_label_primary_main_branch(tmp_path):
    """A primary checkout on `master` (no prefix match) labels as the branch
    slug; callers exempt it from renaming, but the property itself is pure."""
    wt = Worktree(
        path=tmp_path / "needl-ai",
        branch="master",
        is_primary=True,
        branch_prefix="khivi/",
    )
    assert wt.label == "master"


def test_worktrees_basic_threads_branch_prefix(cockpit_repo):
    """`worktrees_basic` stamps the passed prefix onto each Worktree so `label`
    strips it."""
    wts = worktrees_basic(cockpit_repo.repo, "khivi/")
    assert all(wt.branch_prefix == "khivi/" for wt in wts)


def test_workspace_name_is_bare_label(tmp_path):
    """`workspace_name` is the bare branch label with no `sidebar_tag` set — no
    unconditional `[<repo>]` prefix, since the repo is conveyed by
    `sidebar_color` unless the repo opts into a tag."""
    wt = Worktree(
        path=tmp_path / "pe-4516",
        branch="khivi/pe-4608-understand-dag-builder",
        branch_prefix="khivi/",
        repo_name="cockpit",
    )
    assert wt.label == "understand-dag-builder"
    assert wt.workspace_name == "understand-dag-builder"
    detached = Worktree(path=tmp_path / "d", branch="", repo_name="cockpit")
    assert detached.workspace_name == ""


def test_workspace_name_primary_uses_repo_name(tmp_path):
    """A primary checkout (notably a `use_worktree: false` repo's in-place
    session) is named after the repo, not its `master` label — the `f` focus
    path looks it up by repo name, so spawning under `master` would double-spawn.
    Falls back to the label when `repo_name` is unset."""
    wt = Worktree(
        path=tmp_path / "needl-ai",
        branch="master",
        is_primary=True,
        repo_name="needl-ai",
    )
    assert wt.workspace_name == "needl-ai"
    no_name = Worktree(path=tmp_path / "x", branch="master", is_primary=True)
    assert no_name.workspace_name == "master"


def test_worktrees_basic_threads_repo_name(cockpit_repo):
    """`worktrees_basic` stamps the passed repo name onto each Worktree for the
    `git-repo` cell."""
    wts = worktrees_basic(cockpit_repo.repo, "khivi/", "cockpit")
    assert all(wt.repo_name == "cockpit" for wt in wts)


def test_tag_workspace_name_is_a_no_op_without_a_tag():
    """Opt-in: an unset `sidebar_tag` must return the name byte-identical, or
    rolling this out would rename every existing workspace."""
    assert tag_workspace_name("fix-retry") == "fix-retry"
    assert tag_workspace_name("fix-retry", "") == "fix-retry"


def test_tag_workspace_name_prefixes_the_tag():
    assert (
        tag_workspace_name("fix-retry", "infra") == f"infra{SIDEBAR_TAG_SEP}fix-retry"
    )


@pytest.mark.covers("sidebar-tag.separator~1")
def test_an_emoji_tag_takes_a_space_not_the_separator():
    """`🎛️·dot` reads as a bare leading dot, because the sidebar renders the
    glyph as an icon rather than as a run of text for the separator to part."""
    assert tag_workspace_name("dot", "🎛️") == "🎛️ dot"
    assert tag_workspace_name("stale", "🏢") == "🏢 stale"


@pytest.mark.covers("sidebar-tag.separator~1")
def test_a_tag_ending_in_text_keeps_the_separator():
    """The `{repo}`-expanded form ends in the repo name, so it stays parted —
    dropping the separator there would run two words together."""
    assert (
        tag_workspace_name("stale", "🛡️ mlops-os") == f"🛡️ mlops-os{SIDEBAR_TAG_SEP}stale"
    )


def test_tag_workspace_name_leaves_an_empty_name_alone():
    """A detached worktree has no label; tagging one would invent a workspace
    named after nothing but its repo."""
    assert tag_workspace_name("", "infra") == ""


@pytest.mark.covers("sidebar-tag.token~1")
def test_tag_workspace_name_does_not_expand_the_repo_token():
    """`{repo}` is expanded exactly once, at load time, by
    `config.expand_sidebar_tags` — never by `tag_workspace_name` itself. This
    is what lets the token be declared on an org block: `apply_org_defaults`
    copies a scalar verbatim, so an org-level `sidebar_tag` of `"{repo}"`
    would label the whole org rather than each member unless something
    resolves it to the member's own repo name before it reaches this
    function. `tag_workspace_name` must stay dumb about the token and treat
    it as ordinary text.

    `{repo}` ends in `}`, a non-alnum character, so the last-char separator
    rule (`sidebar-tag.separator.last-char`) applies here too: the prefix
    takes a plain space, not `SIDEBAR_TAG_SEP`.
    """
    assert tag_workspace_name("fix-retry", "{repo}") == "{repo} fix-retry"


def test_workspace_name_applies_the_repos_sidebar_tag(tmp_path):
    wt = Worktree(
        path=tmp_path / "pe-4516",
        branch="khivi/pe-4608-understand-dag-builder",
        branch_prefix="khivi/",
        repo_name="cockpit",
        sidebar_tag="ckp",
    )
    # The label itself is untouched — the tag is a sidebar-naming concern only,
    # so the TUI's Workspace column and the cwd→path matching stay as they were.
    assert wt.label == "understand-dag-builder"
    assert wt.workspace_name == f"ckp{SIDEBAR_TAG_SEP}understand-dag-builder"


def test_workspace_name_never_tags_a_primary_checkout(tmp_path):
    """The primary checkout is already named after the repo, so a tag would
    print the repo twice — and `_workspace_ref_by_name` looks it up by the bare
    repo name, so a tagged one would never match and `f` would double-spawn."""
    wt = Worktree(
        path=tmp_path / "needl-ai",
        branch="master",
        is_primary=True,
        repo_name="needl-ai",
        sidebar_tag="ndl",
    )
    assert wt.workspace_name == "needl-ai"


def test_worktrees_basic_threads_sidebar_tag(cockpit_repo):
    wts = worktrees_basic(cockpit_repo.repo, "khivi/", "cockpit", "ckp")
    assert all(wt.sidebar_tag == "ckp" for wt in wts)
    assert all(
        wt.workspace_name.startswith(f"ckp{SIDEBAR_TAG_SEP}")
        for wt in wts
        if not wt.is_primary and wt.label
    )


def test_has_remote_branch_exact_match(cockpit_repo, push_branch):
    push_branch("khivi/cship")
    assert has_remote_branch(cockpit_repo.repo, "khivi/cship") is True


def test_has_remote_branch_returns_false_for_unrelated_suffix(
    cockpit_repo, push_branch
):
    """`refs/heads/khivi/foo/cship` exists on origin; querying for bare
    `cship` must return False."""
    push_branch("khivi/foo/cship")
    assert has_remote_branch(cockpit_repo.repo, "cship") is False


def test_has_remote_branch_false_when_missing(cockpit_repo):
    assert has_remote_branch(cockpit_repo.repo, "no-such-branch") is False


def test_fetch_remote_branch_does_not_match_suffix(cockpit_repo, push_branch):
    """The original bug: ls-remote suffix-matched `*/cship` then `fetch
    origin cship:cship` blew up. With the fix, this returns False cleanly."""
    push_branch("khivi/foo/cship")
    assert _fetch_remote_branch(cockpit_repo.repo, "cship") is False


def test_fetch_remote_branch_real_match(cockpit_repo, push_branch):
    push_branch("khivi/cship")
    assert _fetch_remote_branch(cockpit_repo.repo, "khivi/cship") is True
    assert _has_local_branch(cockpit_repo.repo, "khivi/cship") is True


def test_branch_exists_local(cockpit_repo):
    subprocess.run(
        ["git", "-C", str(cockpit_repo.repo), "branch", "local-only", "main"],
        check=True,
    )
    assert branch_exists(cockpit_repo.repo, "local-only") is True


def test_branch_exists_remote(cockpit_repo, push_branch):
    push_branch("remote-only")
    assert branch_exists(cockpit_repo.repo, "remote-only") is True


def test_branch_exists_neither(cockpit_repo):
    assert branch_exists(cockpit_repo.repo, "nope") is False


def test_behind_of_base_counts_commits(cockpit_repo, push_branch):
    """Branch carved at seed; main advances by 2 commits on origin. Branch
    must report behind_of_base == 2 after fetching origin/main."""
    import os

    repo = cockpit_repo.repo
    env = {
        **os.environ,
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
    }

    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)

    push_branch("khivi/stale")  # carved off seed before main advances
    (repo / "a").write_text("a")
    _git("add", "a")
    _git("commit", "-q", "-m", "a")
    (repo / "b").write_text("b")
    _git("add", "b")
    _git("commit", "-q", "-m", "b")
    _git("push", "-q", "origin", "main")
    _git("fetch", "-q", "origin", "khivi/stale:khivi/stale")
    _git("checkout", "-q", "khivi/stale")
    assert behind_of_base(repo, "main") == 2


def test_behind_of_base_zero_when_no_base(cockpit_repo):
    assert behind_of_base(cockpit_repo.repo, "") == 0


def test_behind_of_base_zero_when_base_unknown(cockpit_repo):
    assert behind_of_base(cockpit_repo.repo, "no-such-base") == 0


def test_ahead_of_base_counts_commits(cockpit_repo, push_branch):
    """Branch carves off main, then adds 2 commits — must report
    ahead_of_base == 2 against origin/main."""
    import os

    repo = cockpit_repo.repo
    env = {
        **os.environ,
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
    }

    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)

    push_branch("khivi/feat")
    _git("checkout", "-q", "khivi/feat")
    (repo / "x").write_text("x")
    _git("add", "x")
    _git("commit", "-q", "-m", "x")
    (repo / "y").write_text("y")
    _git("add", "y")
    _git("commit", "-q", "-m", "y")
    assert ahead_of_base(repo, "main") == 2


def test_ahead_of_base_zero_when_no_base(cockpit_repo):
    assert ahead_of_base(cockpit_repo.repo, "") == 0


def test_ahead_of_base_zero_when_base_unknown(cockpit_repo):
    assert ahead_of_base(cockpit_repo.repo, "no-such-base") == 0


def test_ahead_of_base_counts_against_named_remote(cockpit_repo, tmp_path):
    """Fork scenario: `origin/main` is a stale mirror, `upstream/main` current.
    A branch cut off the current main + 1 commit reads ahead==1 against
    upstream but ahead>1 against the stale origin — proving the `remote` arg
    swaps which remote the count baselines against."""
    import os

    repo = cockpit_repo.repo
    env = {
        **os.environ,
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
    }

    def _git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)

    # Second bare repo = the real upstream. origin already has main at seed.
    upstream = tmp_path / "upstream.git"
    subprocess.run(
        ["git", "-C", str(tmp_path), "init", "--bare", str(upstream)], check=True
    )
    _git("remote", "add", "upstream", str(upstream))
    # Advance main by 2 commits and push ONLY to upstream — origin/main stays stale.
    for f in ("u1", "u2"):
        (repo / f).write_text(f)
        _git("add", f)
        _git("commit", "-q", "-m", f)
    _git("push", "-q", "upstream", "main")
    # Branch off the current main and add one real commit.
    _git("checkout", "-q", "-b", "khivi/feat")
    (repo / "mine").write_text("mine")
    _git("add", "mine")
    _git("commit", "-q", "-m", "mine")
    _git("fetch", "-q", "origin", "main")

    # Stale origin/main is 2 behind, so ahead-of-origin conflates drift + work.
    assert ahead_of_base(repo, "main", remote="origin") == 3
    # Against the current upstream/main, only the one real commit counts.
    assert ahead_of_base(repo, "main", remote="upstream") == 1
    # And staleness vs upstream is 0 (branch is on top of it).
    assert behind_of_base(repo, "main", remote="upstream") == 0


# ────────────────────────────────────────────────────────────────────────────
# Branch-ref reaper leaves: list_local_branches / has_remote_branch /
# branch_commits_ahead (operate on branch refs, no checked-out worktree).
# ────────────────────────────────────────────────────────────────────────────


def test_list_local_branches_lists_heads(cockpit_repo):
    repo = cockpit_repo.repo
    subprocess.run(
        ["git", "-C", str(repo), "branch", "khivi/one", "main"],
        check=True,
        env=_committer_env(),
    )
    subprocess.run(
        ["git", "-C", str(repo), "branch", "khivi/two", "main"],
        check=True,
        env=_committer_env(),
    )
    assert sorted(list_local_branches(repo)) == ["khivi/one", "khivi/two", "main"]


def test_list_local_branches_empty_on_non_repo(tmp_path, monkeypatch):
    # Strip leaked GIT_* env (a pre-push hook sets GIT_DIR) so git can't resolve
    # the enclosing repo and genuinely fails on the non-repo path → [].
    for var in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_COMMON_DIR",
        "GIT_CONFIG",
    ):
        monkeypatch.delenv(var, raising=False)
    non_repo = tmp_path / "not-a-repo"
    non_repo.mkdir()
    assert list_local_branches(non_repo) == []


def test_has_remote_branch_public_matches_private(cockpit_repo, push_branch):
    push_branch("khivi/pushed")
    assert has_remote_branch(cockpit_repo.repo, "khivi/pushed") is True
    assert has_remote_branch(cockpit_repo.repo, "khivi/never-pushed") is False


def test_branch_commits_ahead_counts_unique_commits(cockpit_repo):
    """A branch carved off main with 2 extra commits reports 2 commits ahead of
    origin/main — computed against the branch ref, with no worktree checkout."""
    repo = cockpit_repo.repo

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args], check=True, env=_committer_env()
        )

    _git("branch", "khivi/work", "main")
    _git("checkout", "-q", "khivi/work")
    (repo / "x").write_text("x")
    _git("add", "x")
    _git("commit", "-q", "-m", "x")
    (repo / "y").write_text("y")
    _git("add", "y")
    _git("commit", "-q", "-m", "y")
    # Switch off the branch so the count is purely ref-based, not HEAD-based.
    _git("checkout", "-q", "main")
    assert branch_commits_ahead(repo, "origin/main", "khivi/work") == 2


def test_branch_commits_ahead_zero_when_contained(cockpit_repo):
    """A branch pointing at the same commit as its base has nothing ahead."""
    repo = cockpit_repo.repo
    subprocess.run(
        ["git", "-C", str(repo), "branch", "khivi/at-base", "main"],
        check=True,
        env=_committer_env(),
    )
    assert branch_commits_ahead(repo, "origin/main", "khivi/at-base") == 0


def test_branch_commits_ahead_minus_one_on_unknown_ref(cockpit_repo):
    """Unknown base SHA / bad ref → -1 so callers refuse to delete."""
    assert branch_commits_ahead(cockpit_repo.repo, "deadbeef", "main") == -1


# ── create_worktree: attach existing prefixed branch (option A) ────────────


def test_create_worktree_attaches_existing_prefixed_branch(cockpit_repo):
    """Reproduces the worktree-gone-but-branch-survives case: a forced
    teardown left `khivi/todo` on disk. `create_worktree("todo", …,
    branch_prefix="khivi/")` must attach to it rather than die on `-b`."""
    repo = cockpit_repo.repo
    subprocess.run(["git", "-C", str(repo), "branch", "khivi/todo", "main"], check=True)
    wt_path = repo.parent / "todo"

    branch = create_worktree(repo, "todo", wt_path, base="main", branch_prefix="khivi/")
    assert branch == "khivi/todo"
    assert wt_path.exists()
    head = subprocess.check_output(
        ["git", "-C", str(wt_path), "rev-parse", "--abbrev-ref", "HEAD"],
        text=True,
    ).strip()
    assert head == "khivi/todo"


def test_create_worktree_creates_fresh_when_no_prefixed_branch(cockpit_repo):
    """Sanity: when neither short nor prefixed exists, the new-branch path
    still fires and applies the prefix."""
    repo = cockpit_repo.repo
    wt_path = repo.parent / "freshfeat"

    branch = create_worktree(
        repo, "freshfeat", wt_path, base="main", branch_prefix="khivi/"
    )
    assert branch == "khivi/freshfeat"
    assert wt_path.exists()
    assert _has_local_branch(repo, "khivi/freshfeat") is True


# ── origin_base_resolves ───────────────────────────────────────────────────


def test_origin_base_resolves_true_for_normal_clone(cockpit_repo):
    """A normal clone has the standard fetch refspec, so origin/main resolves."""
    assert origin_base_resolves(cockpit_repo.repo, "main") is True
    assert origin_base_resolves(cockpit_repo.repo, "no-such-base") is False


def test_origin_base_resolves_false_for_bare_clone(cockpit_repo, tmp_path):
    """`git clone --bare` writes an empty fetch refspec — no
    refs/remotes/origin/* — so origin/main does NOT resolve even though
    refs/heads/main exists. This is the setup that silently breaks worktree
    spawning; the preflight warning keys off exactly this."""
    bare = tmp_path / "bare.git"
    subprocess.run(
        ["git", "clone", "--bare", str(cockpit_repo.origin), str(bare)], check=True
    )
    assert _has_local_branch(bare, "main") is True  # branch is there…
    assert origin_base_resolves(bare, "main") is False  # …but origin/main isn't


# ── bare repo: no worktree is is_primary ───────────────────────────────────


def test_bare_repo_main_worktree_is_not_primary(cockpit_repo, tmp_path):
    """A **main worktree in a bare repo is not `is_primary`** — and is therefore
    a fully removable linked worktree, exempted from renaming only by the
    `MAIN_BRANCHES` half of the guard, never by `is_primary`.

    This pins the regression vector behind two downstream teardown behaviours
    that both key off `is_primary`: the `git worktree remove` gate
    (`teardown.py`, `not is_primary`) and the unlanded-commit-guard relaxation
    (`probe_blockers(is_primary=…)`). If someone ever collapses the naming guard
    `is_primary or branch in MAIN_BRANCHES` down to just `is_primary` (reasoning
    "the primary IS the main branch"), a bare repo's `main` worktree would flip
    to `is_primary=True`, teardown would skip its removal (stale worktree) and
    the pre-check would wave through a close with unlanded commits that teardown
    then deletes. A bare repo has NO primary checkout — nothing sits at the bare
    dir, and the bare dir has no working tree — so every worktree is removable.
    """
    bare = tmp_path / "bare.git"
    subprocess.run(
        ["git", "clone", "--bare", str(cockpit_repo.origin), str(bare)], check=True
    )
    wt = tmp_path / "main-wt"
    subprocess.run(
        ["git", "-C", str(bare), "worktree", "add", str(wt), "main"], check=True
    )

    wts = worktrees_basic(bare)

    # The bare dir itself is skipped (its `worktree list` block has no `branch`
    # line); only the linked `main` worktree surfaces.
    assert [w.branch for w in wts] == ["main"]
    main_wt = wts[0]
    assert main_wt.is_primary is False  # ← the invariant
    assert main_wt.branch in MAIN_BRANCHES  # exempt from rename via THIS, not primary

    # And it is genuinely removable — the `not is_primary` teardown gate must be
    # able to run `git worktree remove` on it, or the worktree leaks on disk.
    subprocess.run(["git", "-C", str(bare), "worktree", "remove", str(wt)], check=True)
    assert not wt.exists()


# ── remove_worktree: double-force + lock-reason logging ────────────────────


def test_remove_worktree_force_removes_locked_worktree(cockpit_repo) -> None:
    """`force=True` passes `--force --force`, which is what lets git override
    its refusal to remove a locked worktree."""
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "lock", "--reason", "test", str(wt)],
        check=True,
    )

    ok, _ = gitlib.remove_worktree(repo, wt, force=True)

    assert ok is True
    assert not wt.exists()


def test_remove_worktree_no_force_removes_clean_worktree(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )

    ok, _ = gitlib.remove_worktree(repo, wt, force=False)

    assert ok is True
    assert not wt.exists()


def test_remove_worktree_no_force_fails_on_locked_worktree(cockpit_repo) -> None:
    """Without `--force`, git refuses to remove a locked worktree — proves
    the force flag is what's doing the work in the test above."""
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "lock", "--reason", "test", str(wt)],
        check=True,
    )

    ok, _ = gitlib.remove_worktree(repo, wt, force=False)

    assert ok is False
    assert wt.exists()


def test_remove_worktree_force_logs_lock_reason(cockpit_repo, capsys) -> None:
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "lock",
            "--reason",
            "checkout in progress",
            str(wt),
        ],
        check=True,
    )

    gitlib.remove_worktree(repo, wt, force=True)

    captured = capsys.readouterr()
    assert "preempting checkout in progress" in captured.err


# ── worktrees(): is_primary tagging ────────────────────────────────────────


def test_worktrees_primary_is_repo_dir(cockpit_repo) -> None:
    """The worktree whose path equals the repo dir passed to `worktrees()`
    is the trunk; any sibling added later must not be flagged primary."""
    repo = cockpit_repo.repo
    sibling = repo.parent / "sibling"
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "worktree",
            "add",
            "-b",
            "khivi/feat",
            str(sibling),
            "main",
        ],
        check=True,
    )

    wts = gitlib.worktrees(repo)
    by_branch = {w.branch: w for w in wts}
    assert by_branch["main"].is_primary is True
    assert by_branch["khivi/feat"].is_primary is False


def test_worktrees_bare_repo_sibling_on_main_is_not_primary(
    tmp_path, monkeypatch
) -> None:
    """Bare-repo case (the real-world Cockpit setup): the bare dir is the
    primary, and a sibling checkout on `main` reports is_primary=False.

    Stub `run()` because building a full bare repo with two worktrees on
    `main` requires the rest of the test scaffolding; the parser is what
    matters here."""
    bare = tmp_path / "Cockpit"
    sibling = tmp_path / "ex-feat"
    bare.mkdir()
    sibling.mkdir()
    (sibling / ".git").write_text(f"gitdir: {bare}/worktrees/ex-feat\n")
    porcelain = (
        f"worktree {bare}\nbare\n\n"
        f"worktree {sibling}\nHEAD aa10472\nbranch refs/heads/main\n"
    )
    monkeypatch.setattr(gitlib, "run", lambda *_a, **_kw: porcelain)
    # Stub the per-worktree stat callouts so they don't shell out.
    monkeypatch.setattr(gitlib, "count_dirty", lambda *_a, **_kw: 0)
    monkeypatch.setattr(gitlib, "count_unlanded", lambda *_a, **_kw: 0)

    wts = gitlib.worktrees(bare)

    assert len(wts) == 1, "bare entry has no branch and is skipped"
    assert wts[0].branch == "main"
    assert wts[0].is_primary is False


def test_remove_worktree_force_no_lock_file_is_quiet(cockpit_repo, capsys) -> None:
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )

    ok, _ = gitlib.remove_worktree(repo, wt, force=True)

    assert ok is True
    assert not wt.exists()
    captured = capsys.readouterr()
    assert "preempting" not in captured.err


def test_worktrees_basic_skips_dirty_unlanded_stats(cockpit_repo) -> None:
    """`worktrees_basic` reports identity but never runs the per-worktree
    `count_dirty` / `count_unlanded` forks — even a dirty worktree reads
    dirty_count==0, where `worktrees()` would report the real count."""
    repo = cockpit_repo.repo
    wt = repo.parent / "wt-dirty"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "feat", str(wt), "main"],
        check=True,
    )
    (wt / "scratch.txt").write_text("uncommitted\n")  # untracked → dirty

    basic = {w.short: w for w in worktrees_basic(repo)}
    full = {w.short: w for w in worktrees(repo)}

    assert basic["wt-dirty"].branch == "feat"
    assert basic["wt-dirty"].dirty_count == 0, "basic must not stat the worktree"
    assert full["wt-dirty"].dirty_count > 0, "full listing does stat it"


# ── is_ancestor: reachability gate for autoclose ───────────────────────────


def test_is_ancestor_true_for_head_itself(cockpit_repo) -> None:
    """A commit is reachable from itself — the merged-and-untouched case."""
    repo = cockpit_repo.repo
    head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    assert is_ancestor(repo, head) is True


def test_is_ancestor_true_for_older_commit(cockpit_repo) -> None:
    """The merge head stays reachable after the branch advances on top of it —
    the squash-merge + pull-main case that must still reap."""
    repo = cockpit_repo.repo
    old_head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    env = _committer_env()
    (repo / "more").write_text("more")
    subprocess.run(["git", "-C", str(repo), "add", "more"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "more"], check=True, env=env
    )
    assert is_ancestor(repo, old_head) is True


def test_is_ancestor_false_for_divergent_lineage(cockpit_repo) -> None:
    """The reused-branch nuke (#81 → todo): the old merge head lives on a
    lineage HEAD no longer descends from, so it is NOT an ancestor."""
    repo = cockpit_repo.repo
    env = _committer_env()
    # Commit on a side branch carved at seed, capture its SHA, then discard it
    # from HEAD's history by returning to main and advancing separately.
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-b", "side"], check=True, env=env
    )
    (repo / "side").write_text("side")
    subprocess.run(["git", "-C", str(repo), "add", "side"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "side"], check=True, env=env
    )
    side_head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "main"], check=True, env=env
    )
    assert is_ancestor(repo, side_head) is False


def test_is_ancestor_false_for_unknown_sha(cockpit_repo) -> None:
    """An unresolvable SHA (e.g. a coworker's merge head never fetched) returns
    False so it never triggers a teardown."""
    assert (
        is_ancestor(cockpit_repo.repo, "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef")
        is False
    )


def test_require_git_exits_when_missing(monkeypatch, capsys):
    """A missing `git` binary surfaces a structured install hint and exit code 2,
    not a bare FileNotFoundError deep inside a daemon cycle.
    """

    def _raise_fnf(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr("cockpit.lib.git.subprocess.run", _raise_fnf)
    with pytest.raises(SystemExit) as excinfo:
        require_git()
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "git" in err
    assert "https://git-scm.com" in err


def test_require_git_returns_when_present(monkeypatch):
    monkeypatch.setattr("cockpit.lib.git.subprocess.run", lambda *_a, **_kw: None)
    require_git()


# ── prune_worktrees: drop admin entries for deleted dirs ───────────────────


def _branch_names(repo) -> set[str]:
    return {wt.branch for wt in worktrees(repo)}


def test_prune_worktrees_removes_stale_entry(cockpit_repo) -> None:
    """A worktree dir deleted on disk is still listed until prune runs."""
    import shutil

    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )
    shutil.rmtree(wt)  # delete out-of-band, leaving stale .git/worktrees entry

    assert "wtbr" in _branch_names(repo), "stale entry should linger pre-prune"
    prune_worktrees(repo)
    assert "wtbr" not in _branch_names(repo), "prune should drop the stale entry"


# ── delete_local_branch: -D force-delete ───────────────────────────────────


def _local_branches(repo) -> set[str]:
    res = subprocess.run(
        ["git", "-C", str(repo), "branch", "--format=%(refname:short)"],
        capture_output=True,
        text=True,
    )
    return {ln.strip() for ln in res.stdout.splitlines() if ln.strip()}


def test_delete_local_branch_success(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    subprocess.run(["git", "-C", str(repo), "branch", "feature"], check=True)
    assert "feature" in _local_branches(repo)

    ok, err = delete_local_branch(repo, "feature")

    assert ok is True
    assert err == ""
    assert "feature" not in _local_branches(repo)


def test_delete_local_branch_force_deletes_unmerged(cockpit_repo) -> None:
    """`-D` removes a branch with commits not on the default branch — the
    squash-merge case `-d` would refuse. Proven here with genuinely unmerged
    work, which is the strongest form of "not merged into HEAD"."""
    repo = cockpit_repo.repo
    env = _committer_env()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-b", "feature"], check=True, env=env
    )
    (repo / "f.txt").write_text("work\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "unmerged work"], check=True, env=env
    )
    subprocess.run(["git", "-C", str(repo), "checkout", "main"], check=True, env=env)

    ok, _ = delete_local_branch(repo, "feature")

    assert ok is True
    assert "feature" not in _local_branches(repo)


def test_delete_local_branch_failure_on_missing(cockpit_repo) -> None:
    repo = cockpit_repo.repo

    ok, err = delete_local_branch(repo, "no-such-branch")

    assert ok is False
    assert err != ""


# ── checkout_branch: move HEAD (used before deleting a primary's feature ref) ──


def test_checkout_branch_moves_head(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    env = _committer_env()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-b", "feature"], check=True, env=env
    )
    assert current_branch(repo) == "feature"

    ok, _ = checkout_branch(repo, "main")

    assert ok is True
    assert current_branch(repo) == "main"


def test_checkout_branch_then_delete_own_branch(cockpit_repo) -> None:
    """The teardown sequence for a primary checkout: git refuses `branch -D` of
    the checked-out branch, so move to the default branch first, then delete."""
    repo = cockpit_repo.repo
    env = _committer_env()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-b", "feature"], check=True, env=env
    )
    # Deleting while it's HEAD fails...
    fail_ok, _ = delete_local_branch(repo, "feature")
    assert fail_ok is False

    # ...but succeeds after moving HEAD to main.
    assert checkout_branch(repo, "main")[0] is True
    ok, _ = delete_local_branch(repo, "feature")
    assert ok is True
    assert "feature" not in _local_branches(repo)


def test_checkout_branch_failure_on_missing(cockpit_repo) -> None:
    repo = cockpit_repo.repo

    ok, err = checkout_branch(repo, "no-such-branch")

    assert ok is False
    assert err != ""


def test_prune_worktrees_keeps_live_worktree(cockpit_repo) -> None:
    """Prune only removes entries whose dir is gone — never a live worktree."""
    repo = cockpit_repo.repo
    wt = repo.parent / "wt"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-b", "wtbr", str(wt), "main"],
        check=True,
    )

    prune_worktrees(repo)

    assert wt.is_dir()
    assert "wtbr" in _branch_names(repo)


def test_prune_worktrees_warns_not_raises_on_failure(
    tmp_path, capsys, _clean_git_env
) -> None:
    """A non-repo path makes git exit non-zero; prune warns, never raises.

    `_clean_git_env` strips ambient GIT_DIR (pre-commit exports it), so git
    targets the tmpdir and fails cleanly instead of finding the host repo.
    """
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()

    prune_worktrees(not_a_repo)  # must not raise

    assert "worktree prune failed" in capsys.readouterr().err


# ── worktree_age_seconds ────────────────────────────────────────────────────


def test_worktree_age_seconds_uses_now_relative_to_creation(tmp_path):
    """Age is `now - creation`; a `now` well past creation yields that delta."""
    wt = tmp_path / "fresh"
    wt.mkdir()
    created = wt.stat().st_birthtime if hasattr(wt.stat(), "st_birthtime") else None
    base = created if created is not None else wt.stat().st_ctime
    # 2 hours after creation.
    assert worktree_age_seconds(wt, now=base + 7200) == pytest.approx(7200, abs=1)


def test_worktree_age_seconds_never_negative(tmp_path):
    """A `now` before the creation stamp clamps to 0 rather than going negative."""
    wt = tmp_path / "fresh"
    wt.mkdir()
    assert worktree_age_seconds(wt, now=0) == 0.0


@pytest.mark.covers("spawn.adopt-grace~1")
def test_worktree_age_seconds_missing_path_fails_open(tmp_path):
    """An un-stat-able path returns inf so the orphan nudge isn't silently muted."""
    assert worktree_age_seconds(tmp_path / "nope") == float("inf")


# ── count_unlanded: the commit guard behind `c`/`C` close ─────────────────────


def _run(repo, *args):
    """`git -C repo …` with a committer identity (CI runners have none)."""
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=_committer_env(),
    ).stdout.strip()


def _commit(repo, name, body="x\n"):
    (repo / name).write_text(body)
    _run(repo, "add", ".")
    _run(repo, "commit", "-qm", f"add {name}")


def _stack_repo(repo, base="khivi/fnox", top="khivi/stacked", base_n=3, top_n=2):
    """Build `base` (pushed, NOT merged to main) with `top` stacked on it.

    This is the shape that made every branch based on something other than the
    default branch unclosable: the base's commits are equally "not in main", so
    a `origin/<default>` baseline counted them as the top branch's own work.
    Leaves `top` checked out, fully pushed, with `origin/HEAD` → main.
    """
    _run(repo, "remote", "set-head", "origin", "main")
    for branch, n, start in ((base, base_n, "main"), (top, top_n, base)):
        _run(repo, "checkout", "-q", "-b", branch, start)
        for i in range(n):
            _commit(repo, f"{branch.replace('/', '-')}-{i}.txt", f"{i}\n")
        _run(repo, "push", "-q", "origin", branch)


def test_count_unlanded_ignores_the_base_branchs_commits(cockpit_repo) -> None:
    """The regression: a branch stacked on a non-default base counts only its
    own commits, not the base's — otherwise it could never be closed."""
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)

    assert gitlib.count_unlanded(repo, "khivi/stacked") == 2


def test_count_unlanded_still_blocks_when_pushed_but_unmerged(cockpit_repo) -> None:
    """Pushing does not clear the guard — the worktree is held until the work
    lands, which is the whole point of the check."""
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)
    ahead = _run(repo, "rev-list", "--count", "origin/khivi/stacked..HEAD")
    assert ahead == "0", "precondition: nothing left to push"

    assert gitlib.count_unlanded(repo, "khivi/stacked") == 2


def test_count_unlanded_clears_once_the_work_lands_on_main(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)
    _run(repo, "push", "-q", "origin", "khivi/stacked:main")
    _run(repo, "fetch", "-q", "origin")

    assert gitlib.count_unlanded(repo, "khivi/stacked") == 0


def test_count_unlanded_recognizes_a_cherry_picked_commit(cockpit_repo) -> None:
    """Patch-id half: work cherry-picked onto the default branch under a new sha
    is landed, even though sha-reachability alone cannot see it."""
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)
    first_of_mine = _run(repo, "rev-parse", "HEAD~1")
    _run(repo, "checkout", "-q", "main")
    _run(repo, "cherry-pick", first_of_mine)
    _run(repo, "push", "-q", "origin", "main")
    _run(repo, "fetch", "-q", "origin")
    _run(repo, "checkout", "-q", "khivi/stacked")

    assert gitlib.count_unlanded(repo, "khivi/stacked") == 1


def test_count_unlanded_counts_never_pushed_commits(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)
    _commit(repo, "local-only.txt")

    assert gitlib.count_unlanded(repo, "khivi/stacked") == 3


def test_count_unlanded_on_the_default_branch_ignores_other_branches(
    cockpit_repo,
) -> None:
    """A worktree sitting on `main` must not count main's own history just
    because feature branches do not contain it — `origin/HEAD` is excluded from
    the negatives alongside `origin/<branch>`, so only local-only commits count.
    """
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)
    _run(repo, "checkout", "-q", "main")

    assert gitlib.count_unlanded(repo, "main") == 0


def test_count_unlanded_detached_head_falls_back_to_patch_id_half(
    cockpit_repo,
) -> None:
    """No branch ref of its own to spare → the patch-id half answers alone."""
    repo = cockpit_repo.repo
    _stack_repo(repo, base_n=3, top_n=2)

    assert gitlib.count_unlanded(repo, None) == 5  # 3 base + 2 mine


def test_count_unlanded_no_origin_head_returns_zero(cockpit_repo) -> None:
    """Off-GitHub / no `origin/HEAD` → 0, matching the pre-existing contract.

    Uses `cockpit_repo` rather than a hand-rolled `git init` under `tmp_path`:
    the fixture strips the `GIT_*` env vars, without which a run under a git
    hook (the pre-push suite) leaks `GIT_INDEX_FILE`/`GIT_DIR` into these
    subprocesses and stages changes against the *outer* repo.
    """
    repo = cockpit_repo.repo  # fixture never runs `git remote set-head`
    assert gitlib.origin_head_branch(repo) is None, "precondition: no origin/HEAD"

    assert gitlib.count_unlanded(repo, "main") == 0


def test_commits_only_local_lets_a_reviewed_coworker_branch_close(
    cockpit_repo,
) -> None:
    """Someone else's pushed PR branch is theirs, safe on its own remote — the
    review is over, so nothing holds the worktree (contrast `count_unlanded`,
    which deliberately keeps ours)."""
    repo = cockpit_repo.repo
    _stack_repo(repo, base="alice/base", top="alice/feat", base_n=2, top_n=3)

    assert gitlib.commits_only_local(repo, "alice/feat") == 0
    assert gitlib.count_unlanded(repo, "alice/feat") == 3


def test_commits_only_local_still_blocks_our_local_review_fixup(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    _stack_repo(repo, base="alice/base", top="alice/feat", base_n=2, top_n=3)
    _commit(repo, "fixup.txt", "review note\n")

    assert gitlib.commits_only_local(repo, "alice/feat") == 1


# ── ff_default_branch_worktrees ──────────────────────────────────────────────


def _behind_main(cockpit_repo):
    """Leave `cockpit_repo.repo` on `main`, one commit behind `origin/main`."""
    repo = cockpit_repo.repo
    _commit(repo, "ahead.txt")
    _run(repo, "push", "-q", "origin", "main")
    _run(repo, "reset", "-q", "--hard", "HEAD~1")
    return Worktree(path=repo, branch="main")


def test_ff_advances_a_clean_default_branch_worktree(cockpit_repo):
    wt = _behind_main(cockpit_repo)

    assert gitlib.ff_default_branch_worktrees(
        cockpit_repo.repo, [wt], default="main"
    ) == [(wt, 1)]
    assert (cockpit_repo.repo / "ahead.txt").exists()


def test_ff_dry_reports_without_moving_the_worktree(cockpit_repo):
    wt = _behind_main(cockpit_repo)

    assert gitlib.ff_default_branch_worktrees(
        cockpit_repo.repo, [wt], default="main", dry=True
    ) == [(wt, 1)]
    assert not (cockpit_repo.repo / "ahead.txt").exists()


def test_ff_skips_a_dirty_or_off_default_worktree(cockpit_repo):
    repo = cockpit_repo.repo
    dirty = Worktree(path=repo, branch="main", dirty_count=1)
    other = Worktree(path=repo, branch="khivi/feat")

    assert (
        gitlib.ff_default_branch_worktrees(repo, [dirty, other], default="main") == []
    )


def test_a_diverged_worktree_is_not_reported_as_advanced(cockpit_repo):
    """`--ff-only` refuses a diverged history, so the worktree never moves —
    reporting it would make `log_ff_advances` claim an advance that didn't
    happen."""
    wt = _behind_main(cockpit_repo)
    _commit(cockpit_repo.repo, "local.txt")

    assert (
        gitlib.ff_default_branch_worktrees(cockpit_repo.repo, [wt], default="main")
        == []
    )


def test_a_failed_fetch_skips_the_worktree(cockpit_repo, monkeypatch, tmp_path):
    """An unreachable origin must not fall through to the behind-count, which
    would read a stale `origin/main` and fast-forward on outdated information."""
    wt = _behind_main(cockpit_repo)
    _run(cockpit_repo.repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))

    def _never(*args, **kwargs):
        raise AssertionError("behind-count reached despite a failed fetch")

    monkeypatch.setattr(gitlib, "_rev_list_count", _never)

    assert (
        gitlib.ff_default_branch_worktrees(cockpit_repo.repo, [wt], default="main")
        == []
    )


def test_ff_resolves_origin_head_when_no_default_is_passed(cockpit_repo):
    _run(cockpit_repo.repo, "remote", "set-head", "origin", "main")
    wt = _behind_main(cockpit_repo)

    assert gitlib.ff_default_branch_worktrees(cockpit_repo.repo, [wt]) == [(wt, 1)]


def test_ff_is_a_no_op_when_origin_head_is_unresolvable(cockpit_repo):
    wt = Worktree(path=cockpit_repo.repo, branch="main")

    assert gitlib.ff_default_branch_worktrees(cockpit_repo.repo, [wt]) == []


# ── create_worktree: pr_num path (resolution order 1 of 5) ───────────────────
#
# The only one of the five resolution paths with no prior coverage. It fetches
# `+refs/pull/{N}/head:refs/heads/{branch}` and hands off to `git worktree
# add`, returning `branch` verbatim — the fetch a synthesized trunk-headed PR
# branch (`pr_worktree_branch` turning a `main`/`master` head into
# `pr-<N>-<base-slug>`) depends on to materialise locally.


def _push_as_pr_head(repo, pr_num: str, filename: str, body: str) -> str:
    """Commit `body` to `filename` on a throwaway branch cut from `main`, push
    it to `origin` as `refs/pull/{pr_num}/head` (a plain bare repo accepts a
    push to any ref path), then clean the throwaway branch off `repo` so it
    never contaminates local branch resolution. Returns the commit sha."""
    _run(repo, "checkout", "-q", "-b", f"pr-source-{pr_num}")
    _commit(repo, filename, body)
    sha = _run(repo, "rev-parse", "HEAD")
    _run(repo, "push", "-q", "origin", f"HEAD:refs/pull/{pr_num}/head")
    _run(repo, "checkout", "-q", "main")
    _run(repo, "branch", "-D", f"pr-source-{pr_num}")
    return str(sha)


def test_create_worktree_pr_num_fetches_pr_head_into_named_branch(
    cockpit_repo, tmp_path
) -> None:
    """With `pr_num` set, the PR head ref is fetched into a *local* branch
    named `branch` and a worktree is added at `wt_path` — the function
    returns `branch` verbatim."""
    repo = cockpit_repo.repo
    pr_sha = _push_as_pr_head(repo, "13", "pr-change.txt", "pr content\n")

    wt_path = tmp_path / "wt"
    branch = create_worktree(repo, "feature-13", wt_path, base="main", pr_num="13")

    assert branch == "feature-13"
    assert _run(repo, "rev-parse", "feature-13") == pr_sha
    assert _run(wt_path, "rev-parse", "HEAD") == pr_sha
    assert (wt_path / "pr-change.txt").read_text() == "pr content\n"


def test_create_worktree_pr_num_trunk_headed_branch_never_resolves_to_main(
    cockpit_repo, tmp_path
) -> None:
    """The trunk-headed case: `pr_worktree_branch` upstream synthesizes a
    `pr-<N>-<base-slug>` name so a PR whose GitHub head is literally `main`
    never becomes the worktree branch. `create_worktree` must materialise
    that synthesized name pointing at the PR's own head commit — never at
    local `main`, which is the whole point of the synthesis — and return the
    name unchanged."""
    repo = cockpit_repo.repo
    pr_sha = _push_as_pr_head(repo, "21", "pr-change.txt", "pr content\n")

    # Advance main independently so a worktree that wrongly fell back to it
    # would be unmistakably distinguishable from the PR head.
    _commit(repo, "main-advance.txt", "main content\n")
    _run(repo, "push", "-q", "origin", "main")
    main_sha = _run(repo, "rev-parse", "main")
    assert pr_sha != main_sha  # sanity: the two heads are unrelated commits

    wt_path = tmp_path / "wt"
    synthesized = "pr-21-main"
    branch = create_worktree(repo, synthesized, wt_path, base="main", pr_num="21")

    assert branch == synthesized
    assert _run(repo, "rev-parse", synthesized) == pr_sha
    assert _run(repo, "rev-parse", synthesized) != main_sha
    assert _run(wt_path, "rev-parse", "HEAD") == pr_sha
    assert not (wt_path / "main-advance.txt").exists()


def test_create_worktree_pr_num_short_circuits_the_other_four_paths(
    cockpit_repo, monkeypatch, tmp_path
) -> None:
    """`pr_num` must short-circuit before any of the local / remote /
    local-prefixed / new-branch resolution paths run. Pinned by spying on the
    module-level `_git` helper: every one of those four paths opens with
    `_git(repo, "fetch", "origin", base)`, while the `pr_num` branch calls
    only `run` and returns immediately — so a real short-circuit means `_git`
    is never invoked at all. `base` also names a branch absent from both
    local and origin, so if the fetch ever ran it could not silently resolve
    to something real."""
    repo = cockpit_repo.repo
    pr_sha = _push_as_pr_head(repo, "34", "pr-change.txt", "pr content\n")

    calls: list[tuple[object, ...]] = []
    real_git = gitlib._git

    def _spy(*args, **kwargs):
        calls.append(args)
        return real_git(*args, **kwargs)

    monkeypatch.setattr(gitlib, "_git", _spy)

    wt_path = tmp_path / "wt"
    branch = create_worktree(
        repo, "feature-34", wt_path, base="nonexistent-base", pr_num="34"
    )

    assert branch == "feature-34"
    assert not any("fetch" in c for c in calls)
    assert _run(repo, "rev-parse", branch) == pr_sha


def test_create_worktree_pr_num_fast_forwards_a_stale_local_branch(
    cockpit_repo, tmp_path
) -> None:
    repo = cockpit_repo.repo
    old = _run(repo, "rev-parse", "main")
    _run(repo, "branch", "feature-41", "main")
    pr_sha = _push_as_pr_head(repo, "41", "pr-change.txt", "pr content\n")

    create_worktree(repo, "feature-41", tmp_path / "wt", base="main", pr_num="41")

    assert old != pr_sha
    assert _run(repo, "rev-parse", "feature-41") == pr_sha


def test_create_worktree_pr_num_keeps_local_commits_ahead_of_pr_head(
    cockpit_repo, tmp_path
) -> None:
    repo = cockpit_repo.repo
    pr_sha = _push_as_pr_head(repo, "42", "pr-change.txt", "pr content\n")
    _run(repo, "branch", "feature-42", pr_sha)
    _run(repo, "checkout", "-q", "feature-42")
    _commit(repo, "local.txt", "unpushed\n")
    local = _run(repo, "rev-parse", "HEAD")
    _run(repo, "checkout", "-q", "main")

    create_worktree(repo, "feature-42", tmp_path / "wt", base="main", pr_num="42")

    assert _run(repo, "rev-parse", "feature-42") == local


def test_create_worktree_pr_num_refuses_to_overwrite_a_diverged_local_branch(
    cockpit_repo, tmp_path
) -> None:
    repo = cockpit_repo.repo
    _run(repo, "checkout", "-q", "-b", "feature-43")
    _commit(repo, "local.txt", "unpushed\n")
    local = _run(repo, "rev-parse", "HEAD")
    _run(repo, "checkout", "-q", "main")
    _push_as_pr_head(repo, "43", "pr-change.txt", "pr content\n")

    with pytest.raises(RuntimeError, match="diverged"):
        create_worktree(repo, "feature-43", tmp_path / "wt", base="main", pr_num="43")

    assert _run(repo, "rev-parse", "feature-43") == local
    assert not (tmp_path / "wt").exists()


# ── worktree_root: sibling of main_worktree_path ─────────────────────────────


def test_worktree_root_from_worktree_root_itself(cockpit_repo):
    """From a worktree's own root, returns that root, resolved."""
    repo = cockpit_repo.repo
    assert worktree_root(repo) == repo.resolve()


def test_worktree_root_from_subdirectory_returns_the_root_not_the_subdir(
    cockpit_repo,
):
    """The distinction the docstring exists for: cmux keys the diff-comment
    store by repo root, so a subdirectory must resolve UP to the worktree
    root rather than being returned verbatim."""
    repo = cockpit_repo.repo
    subdir = repo / "subdir"
    subdir.mkdir()
    assert worktree_root(subdir) == repo.resolve()


def test_worktree_root_from_linked_worktree_differs_from_main_worktree_path(
    cockpit_repo,
):
    """From a LINKED worktree (not the main checkout), `worktree_root` returns
    that linked worktree's own root, while `main_worktree_path` on the same
    cwd still returns the main checkout — the whole point of the pair."""
    repo = cockpit_repo.repo
    wt_path = repo.parent / "linked-feat"
    create_worktree(repo, "linked-feat", wt_path, base="main")

    assert worktree_root(wt_path) == wt_path.resolve()
    assert main_worktree_path(wt_path) == repo.resolve()
    assert worktree_root(wt_path) != main_worktree_path(wt_path)


def test_worktree_root_outside_any_repo_is_none(tmp_path):
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    assert worktree_root(outside) is None


def test_worktree_root_defaults_cwd_to_dot(cockpit_repo, monkeypatch):
    repo = cockpit_repo.repo
    monkeypatch.chdir(repo)
    assert worktree_root(None) == repo.resolve()


# ── collision_free: -2/-3 escalation ────────────────────────────────────────


def test_collision_free_returns_unchanged_when_path_is_free(tmp_path):
    candidate = tmp_path / "foo"
    assert collision_free(candidate) == candidate


def test_collision_free_appends_dash_2_when_occupied(tmp_path):
    candidate = tmp_path / "foo"
    candidate.mkdir()
    assert collision_free(candidate) == tmp_path / "foo-2"


def test_collision_free_escalates_to_dash_3_when_both_occupied(tmp_path):
    candidate = tmp_path / "foo"
    candidate.mkdir()
    (tmp_path / "foo-2").mkdir()
    assert collision_free(candidate) == tmp_path / "foo-3"


# ── ahead_of_origin / behind_of_origin: empty-branch guard ──────────────────


def test_ahead_of_origin_returns_zero_for_empty_branch_without_a_git_call(
    cockpit_repo, monkeypatch
):
    def _fail_if_called(*args, **kwargs):
        raise AssertionError("git should not be invoked for an empty branch")

    monkeypatch.setattr(gitlib, "_rev_list_count", _fail_if_called)
    assert ahead_of_origin(cockpit_repo.repo, "") == 0


def test_behind_of_origin_returns_zero_for_empty_branch_without_a_git_call(
    cockpit_repo, monkeypatch
):
    def _fail_if_called(*args, **kwargs):
        raise AssertionError("git should not be invoked for an empty branch")

    monkeypatch.setattr(gitlib, "_rev_list_count", _fail_if_called)
    assert behind_of_origin(cockpit_repo.repo, "") == 0


# ── origin_host: the host every `gh api` call has to state ──────────────────


def _repo_with_origin(tmp_path, url: str, name: str = "r"):
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    if url:
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", url], check=True
        )
    gitlib.origin_host.cache_clear()
    return repo


@pytest.mark.covers("gh.host-from-origin~1")
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://vectorwave-corporation.ghe.com/Eng/pkg.git",
            "vectorwave-corporation.ghe.com",
        ),
        (
            "git@vectorwave-corporation.ghe.com:Eng/pkg.git",
            "vectorwave-corporation.ghe.com",
        ),
        ("ssh://git@ghe.example.org/Eng/pkg.git", "ghe.example.org"),
        ("https://user:tok@ghe.example.org/Eng/pkg.git", "ghe.example.org"),
        ("https://GHE.EXAMPLE.ORG/Eng/pkg.git", "ghe.example.org"),
        # github.com in every spelling is "" — the sentinel for "state no host",
        # so a github.com call path stays byte-identical.
        ("https://github.com/khivi/cockpit.git", ""),
        ("git@github.com:khivi/cockpit.git", ""),
        ("https://www.github.com/khivi/cockpit.git", ""),
        # Unparsable and non-GitHub-shaped remotes fail to "": a wrong host is
        # worse than the default one.
        ("/srv/mirrors/pkg.git", ""),
        ("", ""),
    ],
)
def test_origin_host_reads_the_remote(tmp_path, url, expected):
    assert gitlib.origin_host(_repo_with_origin(tmp_path, url)) == expected


# ── mid-rebase / detached worktrees in worktrees_basic ───────────────────────


def _stop_mid_rebase(repo, tmp_path, *rebase_args):
    """Linked worktree on `feat` stopped on a conflicting `git rebase`."""
    wt = tmp_path / "wt-feat"
    _run(repo, "worktree", "add", "-b", "feat", str(wt))
    (wt / "README.md").write_text("feat side\n")
    _run(wt, "commit", "-qam", "feat change")
    (repo / "README.md").write_text("main side\n")
    _run(repo, "commit", "-qam", "main change")
    res = subprocess.run(
        ["git", "-C", str(wt), "rebase", *rebase_args, "main"],
        capture_output=True,
        text=True,
        env=_committer_env(),
    )
    assert res.returncode != 0, "precondition: the rebase must stop on a conflict"
    return wt


@pytest.mark.parametrize(
    "rebase_args, state_dir",
    [((), "rebase-merge"), (("--apply",), "rebase-apply")],
)
def test_worktrees_basic_names_a_mid_rebase_worktree_by_its_branch(
    cockpit_repo, tmp_path, rebase_args, state_dir
) -> None:
    """Git lists a mid-rebase worktree as `detached`; the branch survives only
    in `<gitdir>/rebase-*/head-name`, which `_rebase_head_name` reads."""
    repo = cockpit_repo.repo
    wt = _stop_mid_rebase(repo, tmp_path, *rebase_args)
    gitdir = gitlib._gitdir(wt)
    assert gitdir is not None and (gitdir / state_dir / "head-name").exists()

    for lister in (worktrees_basic, worktrees):
        found = {w.path.resolve(): w for w in lister(repo)}
        got = found[wt.resolve()]
        assert got.branch == "feat"
        assert got.rebasing is True
        assert got.is_primary is False
        assert found[repo.resolve()].rebasing is False


def test_worktrees_basic_skips_a_plain_detached_worktree(
    cockpit_repo, tmp_path
) -> None:
    """Detached with no rebase in flight has no branch to report → omitted."""
    repo = cockpit_repo.repo
    wt = tmp_path / "wt-detached"
    _run(repo, "worktree", "add", "--detach", str(wt))

    paths = {w.path.resolve() for w in worktrees_basic(repo)}
    assert wt.resolve() not in paths
    assert repo.resolve() in paths


def test_rebase_head_name_ignores_a_non_branch_ref(tmp_path) -> None:
    """A head-name that is not `refs/heads/...` (e.g. `detached HEAD`) → None."""
    (tmp_path / "rebase-merge").mkdir()
    (tmp_path / "rebase-merge" / "head-name").write_text("detached HEAD\n")
    assert gitlib._rebase_head_name(tmp_path) is None


def test_worktrees_basic_flags_a_mid_merge_worktree(cockpit_repo, tmp_path) -> None:
    """A conflicted `git merge` leaves MERGE_HEAD in the gitdir → merging=True,
    with the branch still reported (a merge does not detach HEAD)."""
    repo = cockpit_repo.repo
    wt = tmp_path / "wt-merge"
    _run(repo, "worktree", "add", "-b", "feat", str(wt))
    (wt / "README.md").write_text("feat side\n")
    _run(wt, "commit", "-qam", "feat change")
    (repo / "README.md").write_text("main side\n")
    _run(repo, "commit", "-qam", "main change")
    res = subprocess.run(
        ["git", "-C", str(wt), "merge", "main"],
        capture_output=True,
        text=True,
        env=_committer_env(),
    )
    assert res.returncode != 0, "precondition: the merge must stop on a conflict"

    got = {w.path.resolve(): w for w in worktrees_basic(repo)}[wt.resolve()]
    assert got.branch == "feat"
    assert got.merging is True
    assert got.rebasing is False


def test_hung_network_git_times_out_and_kills_its_ssh_grandchild(tmp_path, monkeypatch):
    """An ssh that never answers must not hold the slow tick: the grandchild
    keeps stdout open, so only a process-group kill lets `_git` return."""
    import time

    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "git"
    fake.write_text("#!/bin/sh\nsleep 60 &\nsleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:/usr/bin:/bin")
    monkeypatch.setattr(gitlib, "_NETWORK_TIMEOUT_SECONDS", 0.5)

    start = time.monotonic()
    res = gitlib._git(tmp_path, "ls-remote", "origin")

    assert time.monotonic() - start < 10
    assert res.returncode == 124
    assert "timed out" in res.stderr


def test_count_dirty_git_failure_is_zero_by_default_none_when_strict(tmp_path) -> None:
    """Display callers keep 0; destructive guards (`strict=True`) get None."""
    notrepo = tmp_path / "not-a-repo"
    notrepo.mkdir()
    assert gitlib.count_dirty(notrepo) == 0
    assert gitlib.count_dirty(notrepo, strict=True) is None


def test_count_dirty_strict_counts_real_changes(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    assert gitlib.count_dirty(repo, strict=True) == 0
    (repo / "new.txt").write_text("x")
    assert gitlib.count_dirty(repo, strict=True) == 1


def test_resync_to_origin_refuses_when_dirty_state_unknown(tmp_path) -> None:
    notrepo = tmp_path / "not-a-repo"
    notrepo.mkdir()
    assert gitlib.resync_to_origin(notrepo, "b", expected_head="abc") is False


# ── exclude_plan_file: the seeded plan never blocks a close ────────────────


@pytest.mark.covers("spawn.plan-excluded~1")
def test_excluded_plan_file_leaves_the_worktree_closable(cockpit_repo):
    repo = cockpit_repo.repo
    wt_path = repo.parent / "planned"
    create_worktree(repo, "planned", wt_path, base="main")
    exclude_plan_file(repo)
    (wt_path / "plan.md").write_text("# plan\n")

    assert count_dirty(wt_path, strict=True) == 0
    ok, err = remove_worktree(repo, wt_path)
    assert ok, err
    assert not wt_path.exists()


@pytest.mark.covers("spawn.plan-excluded~1")
def test_exclude_plan_file_writes_the_rule_once(cockpit_repo):
    repo = cockpit_repo.repo
    exclude = repo / ".git" / "info" / "exclude"
    exclude.write_text("*.log")
    exclude_plan_file(repo)
    exclude_plan_file(repo)
    assert exclude.read_text().splitlines() == ["*.log", "/plan.md"]


@pytest.mark.covers("spawn.plan-excluded~1")
def test_excluded_plan_file_does_not_hide_a_tracked_plan(cockpit_repo):
    repo = cockpit_repo.repo
    (repo / "plan.md").write_text("tracked\n")
    subprocess.run(["git", "-C", str(repo), "add", "plan.md"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "plan",
        ],
        check=True,
    )
    exclude_plan_file(repo)
    (repo / "plan.md").write_text("edited\n")
    assert count_dirty(repo, strict=True) == 1


@pytest.mark.covers("brief.commits~2")
def test_log_since_reads_origin_head_after_the_cutoff(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    assert gitlib.log_since(repo, "2000-01-01") is None, "no origin/HEAD yet"
    _run(repo, "remote", "set-head", "origin", "main")

    lines = (gitlib.log_since(repo, "2000-01-01") or "").splitlines()
    assert lines and all(len(line.split("\t")) == 3 for line in lines)
    assert gitlib.log_since(repo, "2099-01-01T00:00:00") == ""


@pytest.mark.covers("pills.locked~1")
def test_worktrees_basic_reports_lock_state(cockpit_repo) -> None:
    repo = cockpit_repo.repo
    plain, reasoned, bare_lock = (repo.parent / n for n in ("wt-a", "wt-b", "wt-c"))
    for i, wt in enumerate((plain, reasoned, bare_lock)):
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "worktree",
                "add",
                "-b",
                f"lk{i}",
                str(wt),
                "main",
            ],
            check=True,
        )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "lock", "--reason", "usb", str(reasoned)],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "lock", str(bare_lock)], check=True
    )

    locked = {wt.path.name: wt.locked for wt in gitlib.worktrees_basic(repo)}

    assert locked["wt-a"] is False
    assert locked["wt-b"] is True
    assert locked["wt-c"] is True
    assert gitlib.is_locked(reasoned) is True
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "unlock", str(reasoned)], check=True
    )
    assert gitlib.is_locked(reasoned) is False
    assert gitlib.is_locked(plain) is False


def test_head_contained_in_true_when_head_is_behind(cockpit_repo) -> None:
    """A review worktree that never pulled the author's later pushes: HEAD is
    behind the merge head, which `is_ancestor` alone misreads."""
    repo = cockpit_repo.repo
    env = _committer_env()
    behind = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    (repo / "later").write_text("later")
    subprocess.run(["git", "-C", str(repo), "add", "later"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "later"], check=True, env=env
    )
    merge_head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.run(
        ["git", "-C", str(repo), "reset", "-q", "--hard", behind], check=True, env=env
    )
    assert is_ancestor(repo, merge_head) is False
    assert head_contained_in(repo, merge_head) is True


def test_head_contained_in_false_for_divergent_lineage_and_unknown_sha(
    cockpit_repo,
) -> None:
    repo = cockpit_repo.repo
    env = _committer_env()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "-b", "side"], check=True, env=env
    )
    (repo / "side").write_text("side")
    subprocess.run(["git", "-C", str(repo), "add", "side"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "side"], check=True, env=env
    )
    side_head = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    subprocess.run(
        ["git", "-C", str(repo), "checkout", "-q", "main"], check=True, env=env
    )
    (repo / "fresh").write_text("fresh")
    subprocess.run(["git", "-C", str(repo), "add", "fresh"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", "fresh"], check=True, env=env
    )
    assert head_contained_in(repo, side_head) is False
    assert head_contained_in(repo, "deadbeef" * 5) is False


def test_commits_only_local_never_pushed_branch_counts_as_unlanded(cockpit_repo):
    repo = cockpit_repo.repo
    _run(repo, "remote", "set-head", "origin", "main")
    _run(repo, "checkout", "-q", "-b", "alice/local")
    _commit(repo, "only-here.txt")
    assert gitlib.commits_only_local(repo, "alice/local") == 1


def test_ff_skips_an_up_to_date_default_worktree(cockpit_repo):
    wt = Worktree(path=cockpit_repo.repo, branch="main")
    assert gitlib.ff_default_branch_worktrees(wt.path, [wt], default="main") == []


def test_resync_to_origin_refuses_when_origin_lacks_the_branch(cockpit_repo):
    repo = cockpit_repo.repo
    _run(repo, "checkout", "-q", "-b", "khivi/unpushed")
    head = gitlib.head_oid(repo)
    assert gitlib.resync_to_origin(repo, "khivi/unpushed", expected_head=head) is False
    assert gitlib.head_oid(repo) == head


def test_fetch_remote_branch_raises_when_local_fetch_is_refused(cockpit_repo):
    repo = cockpit_repo.repo
    # Fetching into the checked-out branch is refused by git.
    with pytest.raises(RuntimeError, match="git fetch origin main failed"):
        _fetch_remote_branch(repo, "main")


def test_worktree_for_branch_finds_the_checkout(cockpit_repo):
    repo = cockpit_repo.repo
    wt_path = repo.parent / "wt-b"
    create_worktree(repo, "khivi/b", wt_path, base="main")
    assert gitlib.worktree_for_branch(repo, "khivi/b") == wt_path.resolve()
    assert gitlib.worktree_for_branch(repo, "khivi/none") is None


def test_outside_a_repo_readers_return_their_empty_value(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert gitlib.count_status(tmp_path) == gitlib.GitStatusCounts(0, 0, 0)
    exclude_plan_file(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_current_branch_is_empty_on_a_detached_head(cockpit_repo):
    _run(cockpit_repo.repo, "checkout", "-q", "--detach")
    assert current_branch(cockpit_repo.repo) == ""


def test_user_name_reads_config_and_is_empty_when_unset(cockpit_repo, monkeypatch):
    repo = cockpit_repo.repo
    _run(repo, "config", "user.name", "Pat")
    assert gitlib.user_name(repo) == "Pat"
    _run(repo, "config", "--unset", "user.name")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    assert gitlib.user_name(repo) == ""


@pytest.mark.covers("teardown.autoclose-unfetched-head~1")
def test_fetch_missing_commit_pulls_a_head_only_origin_holds(cockpit_repo) -> None:
    """The merged head was pushed from elsewhere and its branch deleted; only a
    `refs/pull/N/head`-style ref on origin still holds it."""
    repo = cockpit_repo.repo
    env = _committer_env()
    other = cockpit_repo.repo.parent / "other"
    subprocess.run(
        ["git", "clone", "-q", "-b", "main", str(cockpit_repo.origin), str(other)],
        check=True,
        env=env,
    )
    (other / "later").write_text("later")
    subprocess.run(["git", "-C", str(other), "add", "later"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(other), "commit", "-q", "-m", "later"], check=True, env=env
    )
    subprocess.run(
        ["git", "-C", str(other), "push", "-q", "origin", "HEAD:refs/pull/1/head"],
        check=True,
        env=env,
    )
    merge_head = subprocess.check_output(
        ["git", "-C", str(other), "rev-parse", "HEAD"], text=True
    ).strip()
    assert head_contained_in(repo, merge_head) is False

    fetch_missing_commit(repo, merge_head)

    assert head_contained_in(repo, merge_head) is True


@pytest.mark.parametrize(("n", "workers"), [(0, 1), (3, 3), (20, 8)])
def test_worktree_stats_fan_out_is_capped(monkeypatch, tmp_path, n, workers):
    # Each worker forks two git processes, so one per worktree is unbounded.
    seen: list[int] = []
    real = gitlib.ThreadPoolExecutor

    def spy(max_workers):
        seen.append(max_workers)
        return real(max_workers=max_workers)

    wts = [Worktree(path=tmp_path / str(i), branch=f"b{i}") for i in range(n)]
    monkeypatch.setattr(gitlib, "ThreadPoolExecutor", spy)
    monkeypatch.setattr(gitlib, "worktrees_basic", lambda *a, **k: wts)
    monkeypatch.setattr(gitlib, "count_dirty", lambda p: 0)
    monkeypatch.setattr(gitlib, "count_unlanded", lambda p, b: 0)
    assert gitlib.worktrees(tmp_path) == wts
    assert seen == [workers]
