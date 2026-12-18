"""`cockpit diff` — open this worktree's diff in cmux's viewer, from the shell.

The CLI sibling of the TUI's `d` row action, and it exists for the same reason
`cockpit close` does: a Claude session parked *inside* a worktree should be able
to read its own diff without reaching for the dashboard, finding its row, and
pressing a key — for a gesture that is entirely about the worktree you are
already standing in.

Two things make this more than an alias for `cmux diff`:

  - **The PR diff.** cmux has no PR source; `gh pr diff` piped to `cmux diff -`
    is what the TUI's `d` adds, and there was no CLI route to it. That is the
    default here, since the PR is what you review. With no PR it falls back to
    `--branch`, or to `--unstaged` on a trunk branch, where a branch diff can
    only show unpushed commits.
  - **`--comments` / `--ack`.** The notes you leave in the viewer are collected
    by `lib.diff_comments` — cmux folds them into the next message its own
    composer submits, and a cockpit workspace is a terminal running Claude's
    TUI, which has no composer, so nothing ever read them. In-workspace you
    *are* the session, so the whole review loop closes here: leave the notes in
    the viewer, `--comments` to read them, address them, `--ack` to retire them
    and put the diff away. The two are separate on purpose — see
    `_show_comments`.
  - **A tab, not a split.** `cmux diff` only knows how to cut a pane beside the
    terminal it was called from; the viewer is re-homed into that terminal's own
    pane, so a diff gets the full width and one keystroke puts it aside. See
    `cmux._move_diff_to_caller_pane`.

Everything else (`--branch`, `--staged`, `--unstaged`, `--last-turn`) is handed
straight to cmux, which already resolves merge bases and owns the `last-turn`
agent-turn baseline that cockpit cannot reconstruct.

Resolution is all cwd and needs **no cockpit config** — a repo does not have to
be registered to diff it. `git.worktree_root` finds the enclosing worktree,
`cache.find_pr_payload_for_cwd` supplies the PR number for the title from disk
(no network; a miss just means a less specific title).

Writes NOTHING durable: no cache cell, no pill, no `pill_state`. Like
`broadcast`, a one-shot gesture — the read-only rule `d` already follows.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from cockpit.lib import diff_comments
from cockpit.lib.cache import find_pr_payload_for_cwd
from cockpit.lib.cmux import close_diff_viewers, render_diff
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.git import (
    branch_label,
    current_branch,
    main_worktree_path,
    worktree_root,
)

_SOURCES = ("branch", "staged", "unstaged", "last-turn")


def _pr_patch(root: Path) -> tuple[str, str]:
    """`(patch, error)` from bare `gh pr diff`: no color (the viewer highlights), no number (gh resolves the PR)."""
    try:
        res = subprocess.run(
            ["gh", "pr", "diff"],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return "", f"gh failed: {e}"
    if res.returncode != 0:
        return "", res.stderr.strip() or "gh pr diff failed"
    return res.stdout, ""


def _pending(root: Path) -> list:
    # Which of the two checkouts cmux files a worktree under is undocumented.
    return diff_comments.pending([root, main_worktree_path(root)])


def _format_comment(c: diff_comments.Comment) -> str:
    span = f"{c.line}-{c.end_line}" if c.end_line > c.line else f"{c.line}"
    side = {"additions": " (new side)", "deletions": " (old side)"}.get(c.side, "")
    head = f"{c.file}:{span}{side} — {c.message}"
    return f"{head}\n    │ {c.line_text}" if c.line_text else head


def _show_comments(root: Path) -> int:
    """Marks nothing: reading must stay repeatable until `--ack`."""
    pend = _pending(root)
    if not pend:
        print("cockpit diff: no pending diff comments for this worktree")
        return 0
    for c in pend:
        print(_format_comment(c))
    print(
        f"\n{len(pend)} pending. Address them, then run `cockpit diff --ack` "
        "so they stop being offered."
    )
    return 0


def _ack_comments(root: Path) -> int:
    pend = _pending(root)
    if not pend:
        print("cockpit diff: nothing to acknowledge")
        return 0
    diff_comments.mark_delivered([c.id for c in pend])
    for c in pend:
        print(f"acked {c.file}:{c.line}")
    print(f"\n{len(pend)} comment(s) marked delivered.")
    if closed := close_diff_viewers():
        print(f"closed {closed} diff tab(s).")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit diff",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sources = p.add_mutually_exclusive_group()
    for name in _SOURCES:
        sources.add_argument(
            f"--{name}",
            action="store_const",
            const=name,
            dest="source",
            help=f"Show cmux's `{name}` diff instead of the PR.",
        )
    sources.add_argument(
        "--comments",
        action="store_true",
        help="Print the notes left in the diff viewer for this worktree, "
        "instead of opening a diff. Marks nothing — see --ack.",
    )
    sources.add_argument(
        "--ack",
        action="store_true",
        help="Mark this worktree's pending notes delivered, once you have "
        "addressed them, so they stop being offered.",
    )
    p.add_argument(
        "--base",
        metavar="REF",
        help="Base ref for --branch (default: cmux's origin/HEAD or main).",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = worktree_root()
    if root is None:
        print("cockpit diff: not in a git repo", file=sys.stderr)
        return 2
    if args.comments:
        return _show_comments(root)
    if args.ack:
        return _ack_comments(root)

    branch = current_branch(root)
    label = branch_label(branch) or root.name
    source, patch = args.source, None
    if source is None:
        patch, err = _pr_patch(root)
        if err:
            # Trunk: a branch diff against origin/HEAD would only show unpushed commits.
            source = "unstaged" if branch in MAIN_BRANCHES else "branch"
            patch = None
            print(f"cockpit diff: no PR diff ({err}) — showing --{source} instead")
        else:
            num = (find_pr_payload_for_cwd(root, branch) or {}).get("number")
            label = f"PR #{num} — {label}" if num else f"PR — {label}"
    if source is not None:
        label = f"{source} — {label}"

    # No workspace/surface named: cmux's own env defaults are right when run inside the target.
    err = render_diff(patch, source=source, base=args.base, cwd=root, title=label)
    if err:
        print(f"cockpit diff: {err}", file=sys.stderr)
        return 1
    print(f"cockpit diff: opened {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
