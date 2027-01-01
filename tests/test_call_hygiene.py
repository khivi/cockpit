"""Several AGENTS.md rules ban a symbol from appearing at all — a module that
must never call `signal.signal`, never import `cockpit.lib.cache`, never name
`plan.md`. A behaviour test cannot cover any of these: there is no observable
effect to assert on when the banned thing is simply absent, only the presence
or absence of a reference in source.

Most of these bans are plain "string X must not appear in file(s) Y" — for
those a text search is exactly as strong as an AST walk, since a *ban* is
still enforced even if it happens to also flag a `#` comment mentioning the
banned thing (the `plan.md` row below already worked this way). Those are
one parametrized test over `_BANNED_SUBSTRING_CASES`.

A few rules need real structure — "does this call graph reach that function",
"does this file write a specific cache key", "is this string an actual
shelled-out command rather than prose" — because a plain substring there would
either miss the real violation shape or false-positive on a docstring
explaining the rule. Those keep the `ast`-based helpers below, the same
approach `test_comment_references.py` uses for prose.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
COCKPIT_ROOT = REPO_ROOT / "cockpit"


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(), filename=str(path))


# ── generic AST helpers ──────────────────────────────────────────────────


def _referenced_names(tree: ast.AST) -> set[str]:
    """Every name this tree mentions: identifiers, attribute accesses, and
    the names bound by an import. Broad on purpose — this is the check for
    "does X appear anywhere in this file as a symbol", which is what most of
    the "never references Y" rules mean.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                names.add(alias.asname or alias.name)
    return names


def _called_names(tree: ast.AST) -> set[str]:
    """The callee of every `Call` node: `foo()` -> "foo", `x.foo()` -> "foo".

    Narrower than `_referenced_names` on purpose: a rule phrased as "never
    CALLS X" must not trip on a same-named local variable, which
    `worktree_table.py`'s `ticket_url = strip_control(...)` is exactly.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _imported_module_paths(tree: ast.AST) -> set[str]:
    """Every module path an import statement could resolve to, dotted and
    with leading dots preserved for relative imports.

    `import a.b` -> {"a.b"}. `from a.b import c` -> {"a.b", "a.b.c"} (the
    second form covers `from cockpit.lib import cache` binding the module
    itself under a plain name). `from . import c` -> {".", ".c"}.
    """
    paths: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                paths.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * node.level
            base = f"{prefix}{node.module}" if node.module else prefix
            paths.add(base)
            for alias in node.names:
                paths.add(f"{base}.{alias.name}")
    return paths


def _call_qualname(node: ast.Call) -> str | None:
    """`os.replace(...)` -> "os.replace"; `replace(...)` -> "replace"; a call
    through anything deeper than one attribute hop (`a.b.c()`) -> None,
    which is fine for every exact dotted-call check below (none needs it)."""
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    if isinstance(func, ast.Name):
        return func.id
    return None


def _dotted_calls(tree: ast.AST) -> set[str]:
    return {
        q
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and (q := _call_qualname(node)) is not None
    }


def _call_argument_phrases(tree: ast.AST) -> list[str]:
    """Every Call's positional string-literal arguments, space-joined into
    one phrase per call.

    Models what a real shell-out looks like — `run(["claude", "mcp",
    "list"])` or `run("claude mcp list")` — without matching prose in a
    comment or docstring, neither of which is ever a Call argument.
    """
    phrases: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        parts: list[str] = []
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                parts.append(arg.value)
            elif isinstance(arg, ast.List | ast.Tuple):
                for elt in arg.elts:
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                        parts.append(elt.value)
        if parts:
            phrases.append(" ".join(parts))
    return phrases


def _call_graph(tree: ast.Module) -> dict[str, set[str]]:
    """Map each function/method defined in `tree` to every name it calls
    (including calls made by functions nested inside it).

    A name resolution only within the tree's own defined functions — good
    enough for "does calling A ever reach B" when both live in files this
    module controls; it can't follow a call through an alias or a dict of
    callables, which none of the paths checked below need.
    """
    graph: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            graph[node.name] = _called_names(node)
    return graph


def _merge_graphs(*graphs: dict[str, set[str]]) -> dict[str, set[str]]:
    merged: dict[str, set[str]] = {}
    for graph in graphs:
        for name, called in graph.items():
            merged.setdefault(name, set()).update(called)
    return merged


def _reachable(graph: dict[str, set[str]], start: str) -> set[str]:
    seen: set[str] = set()
    stack = [start]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        stack.extend(graph.get(name, ()))
    return seen


# ── banned substrings: one test per rule that is purely "X never appears" ──

# (target, banned substring, one-sentence why). `target` is either a single
# file or a directory searched recursively for every `.py` under it. A plain
# `in path.read_text()` — no AST — since for a *ban* a comment mentioning the
# banned thing is still a legitimate trip, exactly like the `plan.md` row
# always worked. Each needle was checked against the current tree before
# being added here so it doesn't misfire on a docstring/comment that merely
# *explains* the rule — which is why several carry a trailing `(`: the bare
# word appears in the very prose stating the ban.
_BANNED_SUBSTRING_CASES: tuple[tuple[Path, str, str], ...] = (
    (
        COCKPIT_ROOT / "tui" / "app.py",
        "signal.signal(",
        "signal.signal raises off the main thread; the TUI registers every "
        "handler through loop.add_signal_handler instead.",
    ),
    (
        COCKPIT_ROOT / "tui",
        "render_diff",
        "render_diff has exactly one caller (cockpit/diff.py); a second "
        "caller under cockpit/tui/ would reopen the stale-surface bug the "
        "TUI's own `d` key was removed for.",
    ),
    (
        COCKPIT_ROOT,
        "plan.md",
        "plan.md is a session-written artifact the daemon must never depend "
        "on — no tick, renderer or teardown may even name it, since a "
        "session might not have written one.",
    ),
    (
        COCKPIT_ROOT,
        "redirect_stdout(",
        "One process-wide _QueueWriter captures stdout; a per-tick "
        "redirect_stdout would let the slow and fast tick threads race on "
        "the global stream.",
    ),
    (
        COCKPIT_ROOT / "tui" / "widgets" / "worktree_table.py",
        "ticket_url(",
        "The ticket link is read from the daemon-cached `url` field "
        "(cycle._stamp_ticket_urls); a renderer resolving its own is the "
        "thing this rule bans.",
    ),
    (
        COCKPIT_ROOT / "tui" / "widgets" / "tickets_screen.py",
        "narrow_repos",
        "narrow_repos is the paid tiebreak fetch; the ticket-inbox's `?`/`!` "
        "markers are stage-one-only predictions handed in, so opening the "
        "modal must reach no network however many tickets it holds.",
    ),
    (
        COCKPIT_ROOT / "diff.py",
        "load_config",
        "cockpit diff resolves purely from cwd via git.worktree_root and "
        "must work in any git repo, registered or not, so it may not read "
        "config directly.",
    ),
    (
        COCKPIT_ROOT / "diff.py",
        "_resolve_target",
        "cockpit diff must work in any git repo, registered or not — "
        "routing it through close.py::_resolve_target would require a "
        "configured repo.",
    ),
    (
        COCKPIT_ROOT / "orchestrators" / "cycle.py",
        "is_collapsed",
        "Both trailing folds are born collapsed at create time only; "
        'reading is_collapsed back to "correct" a fold the user '
        "deliberately expanded would slam it shut on the next cycle.",
    ),
)


# `exclude_plan_file` names it to write an ignore rule; it never reads the file.
_BANNED_SUBSTRING_EXEMPT = {"plan.md": {COCKPIT_ROOT / "lib" / "git.py"}}


def _files_for(target: Path) -> list[Path]:
    return [target] if target.is_file() else sorted(target.rglob("*.py"))


@pytest.mark.covers("tui.signals~1")
@pytest.mark.covers("tui.diff-key~1")
@pytest.mark.covers("prompts.plan-unread~2")
@pytest.mark.covers("stdout.queue-writer~1")
@pytest.mark.covers("table.ticket-link~1")
@pytest.mark.covers("ticket-inbox.screen~1")
@pytest.mark.covers("diff.resolution~1")
@pytest.mark.covers("folds.collapse-readback~1")
@pytest.mark.parametrize("target,needle,why", _BANNED_SUBSTRING_CASES)
def test_banned_substring_absent(target: Path, needle: str, why: str) -> None:
    offenders = [
        str(path.relative_to(REPO_ROOT))
        for path in _files_for(target)
        if needle in path.read_text()
        and path not in _BANNED_SUBSTRING_EXEMPT.get(needle, set())
    ]
    assert not offenders, f"{why}\nfound {needle!r} in: {offenders}"


_TICKETS_SCREEN = COCKPIT_ROOT / "tui" / "widgets" / "tickets_screen.py"
_TICKETS_SCREEN_PKG = "cockpit.tui.widgets"
_NETWORK_MODULES = ("subprocess", "urllib", "http", "socket", "requests")
_TRACKER_MODULES = tuple(
    f"cockpit.lib.{m}"
    for m in (
        "tickets",
        "gh",
        "linear",
        "jira",
        "trello",
        "github_issues",
        "mcp",
        "config",
    )
)
_ROUTING_NAMES = {
    "route_ticket_repos",
    "narrow_repos",
    "find_repos_by_ticket_key",
    "load_config",
}


def _absolute_imports(tree: ast.AST, package: str) -> set[str]:
    """Every dotted module an import could bind, relative ones resolved
    against `package` (`from ...lib.tickets import x` -> cockpit.lib.tickets.x)."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*anchor, *([base] if base else [])])
            out.add(base)
            out.update(f"{base}.{a.name}" for a in node.names)
    return out


@pytest.mark.covers("ticket-inbox.screen~1")
def test_tickets_screen_reaches_no_network_or_tracker() -> None:
    """Opening the inbox reaches no network: the screen imports nothing that
    can shell out, open a socket or talk to a tracker, and names none of the
    routing entry points. The app hands the markers in."""
    tree = _parse(_TICKETS_SCREEN)
    banned = (*_NETWORK_MODULES, *_TRACKER_MODULES)
    bad_imports = sorted(
        m
        for m in _absolute_imports(tree, _TICKETS_SCREEN_PKG)
        if any(m == b or m.startswith(b + ".") for b in banned)
    )
    assert not bad_imports, f"tickets_screen.py imports {bad_imports}"
    assert not (_referenced_names(tree) & _ROUTING_NAMES)


@pytest.mark.covers("table.ticket-link~1")
def test_worktree_table_never_reaches_the_ticket_url_resolver() -> None:
    """The substring needle misses `from ... import ticket_url as t; t(...)`
    and `provider.ticket_url` read without a call paren. A *call* of the name,
    by any route, or an import of it, is the violation; the local variable the
    renderer names `ticket_url` for the cached value is not."""
    tree = _parse(COCKPIT_ROOT / "tui" / "widgets" / "worktree_table.py")
    called = {
        n.func.id if isinstance(n.func, ast.Name) else n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name | ast.Attribute)
    }
    imported = {
        a.name.rsplit(".", 1)[-1]
        for n in ast.walk(tree)
        if isinstance(n, ast.Import | ast.ImportFrom)
        for a in n.names
    }
    assert "ticket_url" not in called | imported


# ── cache.renderer-readonly ──────────────────────────────


@pytest.mark.covers("cache.renderer-readonly~2")
def test_footer_is_a_strict_cache_reader() -> None:
    """The footer field printers are read-only: the daemon owns every cell,
    so a renderer that shells out itself would race the writer and could
    show a value the daemon never derived. `GitStatusCounts` is the one
    `.git` import — a plain data type, not a git-shelling call — so it is
    named explicitly rather than banning the whole module."""
    tree = _parse(COCKPIT_ROOT / "lib" / "footer.py")
    referenced = _referenced_names(tree)
    assert "subprocess" not in referenced
    assert "atomic_write" not in referenced
    assert not any(p.endswith(".gh") for p in _imported_module_paths(tree))

    git_tree = _parse(COCKPIT_ROOT / "lib" / "git.py")
    git_symbols = {
        node.name
        for node in git_tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    } - {"GitStatusCounts"}
    leaked = referenced & git_symbols
    assert not leaked, f"lib/footer.py reaches into git.py's I/O surface: {leaked}"


# ── slack.no-preflight ────────────────────────────────────────────────


#: The one source allowed to shell `claude mcp list`. It decides nothing — the
#: ticket check reports what it says to whoever pressed `c`.
_MCP_PROBE = COCKPIT_ROOT / "lib" / "mcp.py"


@pytest.mark.covers("tickets.no-preflight~1")
def test_only_the_diagnostic_leaf_shells_out_to_claude_mcp_list() -> None:
    """`claude mcp list` health-checks by connecting, which false-negatives on
    an async-handshaking managed connector — the exact setup the ticket feature
    targets. So the ban is on a probe that *gates*, repo-wide and
    provider-neutral: Slack, Linear, Jira and Trello all carry the same
    "retry-then-STOP, no pre-flight" rule.

    `lib/mcp.py` is the one exception and stays one by being unreachable from
    anything that decides: only the ticket check imports it, so a spawn, a tick
    or a gate cannot acquire a probe by calling something that calls it.
    `tests/test_spawn.py::test_spawn_never_shells_out_to_claude_mcp_list`
    pins the Linear spawn path at runtime; this is the tree-wide half."""
    offenders: list[str] = []
    for path in sorted(COCKPIT_ROOT.rglob("*.py")):
        if path == _MCP_PROBE:
            continue
        for phrase in _call_argument_phrases(_parse(path)):
            if "claude mcp list" in phrase:
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {phrase!r}")
    assert not offenders, f"shells out to claude mcp list: {offenders}"

    importers = sorted(
        str(path.relative_to(COCKPIT_ROOT))
        for path in COCKPIT_ROOT.rglob("*.py")
        if path != _MCP_PROBE
        and any(p.endswith(".mcp") for p in _imported_module_paths(_parse(path)))
    )
    assert importers == [
        "lib/ticket_check.py"
    ], f"the MCP probe reached a second caller: {importers}"


# ── events.cursor-file ─────────────────────────────────────


@pytest.mark.covers("events.cursor-file~1")
def test_events_py_never_imports_cache_module() -> None:
    """The `cmux events` resume cursor is cmux's own bookmark, not cockpit
    inventory — it must never be routed through `lib.cache`'s flat-cell
    machinery. `cockpit.lib.config` (a different module, `CACHE_DIR` the
    constant) is imported here and is not what this bans. Kept AST rather
    than a substring: `events.py` says "cache" repeatedly in prose (a cached
    payload, a cache cell, `CACHE_DIR`) with no single safe needle that
    catches every import spelling of `cockpit.lib.cache` without also
    matching that prose."""
    tree = _parse(COCKPIT_ROOT / "lib" / "events.py")
    paths = _imported_module_paths(tree)
    assert not any(p == "cockpit.lib.cache" or p.endswith(".cache") for p in paths)


# ── config.write-funnel ──────────────────────────────────────


@pytest.mark.covers("config.write-funnel~1")
def test_atomic_write_text_is_the_only_temp_then_replace_writer() -> None:
    """`config.py::_atomic_write_text` is the one place that performs a
    literal `os.replace(tmp, path)` — every other atomic write (including
    `lib.cache.atomic_write` and `lib.deliver.enqueue`, both PID-suffixed
    temp files too) uses `Path.replace`, a different call node, so this
    checks the exact dotted call rather than the general write shape."""
    config_path = COCKPIT_ROOT / "lib" / "config.py"
    offenders: list[str] = []
    for path in sorted(COCKPIT_ROOT.rglob("*.py")):
        tree = _parse(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if "os.replace" not in _dotted_calls(node):
                continue
            if path == config_path and node.name == "_atomic_write_text":
                continue
            offenders.append(f"{path.relative_to(REPO_ROOT)}::{node.name}")
    assert not offenders, f"os.replace called outside _atomic_write_text: {offenders}"


# ── teardown.close-funnel ────────────────────────────


@pytest.mark.covers("teardown.close-funnel~1")
def test_close_workspace_is_only_called_by_the_self_close_funnel() -> None:
    """`cmux_close_workspace_best_effort` records the self-close before it
    closes, so `cmux events` reads the resulting `workspace.closed` as
    cockpit's own rather than the user's sidebar X — which routes into
    teardown. Unfiltered, parking a repo would tear down every worktree in it.

    Carved out per *function* rather than per file, exactly as
    `config.write-funnel~1` does: a second raw close added to lib/cmux.py, the
    most likely place for one, is still a violation.

    `tests/lib/test_cmux.py::test_close_gone_cwd_workspaces_uses_best_effort_not_raw_cmux`
    pins one call site at runtime; this is the tree-wide half. Matching on the
    call's argument phrase rather than the raw source is what keeps prose
    naming `close-workspace` (this docstring included) from tripping it."""
    funnel = COCKPIT_ROOT / "lib" / "cmux.py"
    offenders: list[str] = []
    for path in sorted(COCKPIT_ROOT.rglob("*.py")):
        for node in ast.walk(_parse(path)):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if path == funnel and node.name == "cmux_close_workspace_best_effort":
                continue
            if any("close-workspace" in p for p in _call_argument_phrases(node)):
                offenders.append(f"{path.relative_to(REPO_ROOT)}::{node.name}")
    assert not offenders, f"raw close-workspace outside the funnel: {offenders}"


# ── cache.session-cells ──────────────────────────────

# Every stem `mod_cmd.py::stash` writes, plus `bg-tasks` from
# `claude.py::stash_bg_tasks` (via `cockpit mod stop`). The daemon may still READ
# "cost" (it derives wt-cost from it) — this set is checked only against
# atomic_write(session_cache(...)) call pairs, never against read_text(...)
# ones, so that exception falls out of the call shape rather than needing an
# explicit carve-out.
_SESSION_CELL_STEMS = frozenset(
    {
        "context",
        "rate-limit-5h",
        "model",
        "permission-mode",
        "transcript-path",
        "cost",
        "bg-tasks",
    }
)


def _session_cell_writes(tree: ast.AST) -> set[str]:
    """Every stem written via `atomic_write(session_cache(stem, ...), ...)`
    in this tree."""
    stems: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _call_qualname(node) == "atomic_write"):
            continue
        if not node.args:
            continue
        inner = node.args[0]
        if not (
            isinstance(inner, ast.Call) and _call_qualname(inner) == "session_cache"
        ):
            continue
        if not inner.args:
            continue
        stem_arg = inner.args[0]
        if isinstance(stem_arg, ast.Constant) and isinstance(stem_arg.value, str):
            stems.add(stem_arg.value)
    return stems


@pytest.mark.covers("cache.session-cells~2")
def test_daemon_never_writes_a_session_scoped_cell() -> None:
    """Session cells are written exactly once, from `mod_cmd.py::stash` off
    the mod's usage events — the daemon has no visibility
    into a session's own context/rate-limit/cost, so a daemon-side write
    would fabricate a value with no source of truth behind it."""
    daemon_files = [
        COCKPIT_ROOT / "cockpit.py",
        *sorted((COCKPIT_ROOT / "orchestrators").glob("*.py")),
    ]
    offenders: dict[str, set[str]] = {}
    for path in daemon_files:
        written = _session_cell_writes(_parse(path)) & _SESSION_CELL_STEMS
        if written:
            offenders[str(path.relative_to(REPO_ROOT))] = written
    assert not offenders, f"daemon writes a session-scoped cell: {offenders}"


# ── rowaction.z-tick ──────────────────────────


@pytest.mark.covers("rowaction.z-tick~1")
def test_fast_tick_never_reaches_reconcile_review_groups() -> None:
    """`_reconcile_review_groups` needs `folds`, which is only built when
    `cycle_all` runs unscoped (`only_repo is None`) — the fast tick never
    passes that, so it must never call anything whose call graph reaches this
    pass. `restore_trailing_folds` IS reachable from `_fast_tick` and is the
    allowed, narrower self-heal (replay only, never a dissolve) — this
    doesn't ban that, only the pass it stands in for."""
    cockpit_graph = _call_graph(_parse(COCKPIT_ROOT / "cockpit.py"))
    cycle_graph = _call_graph(_parse(COCKPIT_ROOT / "orchestrators" / "cycle.py"))
    combined = _merge_graphs(cockpit_graph, cycle_graph)
    reachable = _reachable(combined, "_fast_tick")
    assert "_reconcile_review_groups" not in reachable
    assert "restore_trailing_folds" in reachable  # sanity: the graph isn't empty/broken


# ── update-stale.mutation ────────────────────────────────


@pytest.mark.covers("update-stale.mutation~1")
def test_update_stale_branches_never_shells_a_local_rebase_or_force_push() -> None:
    """`cycle.py::_update_stale_branches` brings a PR's head up to date via
    GitHub's server-side `updatePullRequestBranch` mutation, never a local
    `git rebase` + force-push (see the update-stale-branches section
    in .claude/rules/github.md): a conflicted local rebase could strand a `rebase-merge` state
    that reads as dirty and wedges teardown, and no force-push may originate
    from an unattended process.

    Scoped to what actually RUNS the update — the call graph reachable from
    `_update_stale_branches` across cycle.py, git.py, gh.py and config.py —
    rather than a tree-wide ban on the word "rebase": `git.py::
    resync_to_origin` legitimately runs a plain `reset --hard` after a
    REBASE-method update (local reconciliation of an already server-rewritten
    ref, not the banned mechanism), and `git.py` separately carries unrelated
    rebase-*state* helpers (`_rebase_head_name` reads `rebase-merge/head-name`
    off disk; it shells no git subcommand and isn't reachable from this path
    at all) that a bare `"rebase" not in referenced_names` sweep would trip
    on for no reason.
    """
    files = {
        "cycle": COCKPIT_ROOT / "orchestrators" / "cycle.py",
        "git": COCKPIT_ROOT / "lib" / "git.py",
        "gh": COCKPIT_ROOT / "lib" / "gh.py",
        "config": COCKPIT_ROOT / "lib" / "config.py",
    }
    trees = {name: _parse(path) for name, path in files.items()}
    combined = _merge_graphs(*(_call_graph(tree) for tree in trees.values()))
    reachable = _reachable(combined, "_update_stale_branches")
    assert "resync_to_origin" in reachable  # sanity: the graph isn't empty/broken

    offenders: list[str] = []
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name not in reachable:
                continue
            for phrase in _call_argument_phrases(node):
                tokens = phrase.split()
                shells_rebase = "rebase" in tokens
                shells_force_push = "push" in tokens and (
                    "--force" in tokens or "-f" in tokens
                )
                if shells_rebase or shells_force_push:
                    offenders.append(f"{name}::{node.name}: {phrase!r}")
    assert (
        not offenders
    ), f"update-stale path shells a local rebase or force-push: {offenders}"


# ── tickets.session-env-strip ────────────────────────────


def _strip_env_value_ok(value: ast.expr, fn: ast.AST | None) -> str | None:
    """'source' for credential_env_names(...), 'passthrough' for the enclosing
    function's own `strip_env` parameter, else None."""
    if isinstance(value, ast.Call):
        f = value.func
        name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
        return "source" if name == "credential_env_names" else None
    declared = isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and any(
        a.arg == "strip_env"
        for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)
    )
    if not declared:
        return None
    if isinstance(value, ast.Name) and value.id == "strip_env":
        return "passthrough"
    if isinstance(value, ast.List | ast.Tuple) and value.elts:
        first = value.elts[0]
        if (
            isinstance(first, ast.Starred)
            and isinstance(first.value, ast.Name)
            and first.value.id == "strip_env"
        ):
            return "passthrough"
    return None


@pytest.mark.covers("tickets.session-env-strip~1")
def test_every_session_launch_strips_credential_env_names() -> None:
    bad: list[str] = []
    counts = {"source": 0, "passthrough": 0}
    for path in sorted(COCKPIT_ROOT.rglob("*.py")):
        tree = _parse(path)
        enclosing: dict[ast.AST, ast.AST | None] = {}
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                for child in ast.walk(fn):
                    enclosing[child] = fn  # innermost wins: walk is outer-first
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg != "strip_env":
                    continue
                kind = _strip_env_value_ok(kw.value, enclosing.get(node))
                if kind:
                    counts[kind] += 1
                else:
                    bad.append(f"{path.relative_to(REPO_ROOT)}:{kw.value.lineno}")
    assert not bad, f"strip_env not from credential_env_names: {bad}"
    assert counts["source"] >= 6, counts
