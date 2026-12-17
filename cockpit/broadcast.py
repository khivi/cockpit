"""`cockpit broadcast` — send a line of text to every idle Claude session.

A one-shot admin gesture (typically a slash command like `/compact`) fanned
out to every workspace cmux/limux knows about, so one command reaches every
open session instead of clicking through each one by hand.

`--repo NAME` narrows that fan-out to one configured repo, and `--worktree
PATH` to the sessions rooted at one worktree. Both are *filters over the same
loop*, not a second delivery path: every ref that survives one still goes
through `nudge_if_idle` unchanged.

`--worktree` is the narrowest scope there is, and it exists so reaching one
session is a *target* rather than a coincidence — without it the only way down
to a single workspace was a `--repo` that happened to have exactly one open,
which is a blast radius that silently widens the moment a second worktree
opens. It matches the cwd exactly, never by prefix: a subdirectory of a
worktree is a different session's business, and a `use_worktree: false` repo
deliberately hosts several sessions at one cwd, all of which are in scope.

Reuses the two existing primitives in `cockpit.lib.cmux` rather than building
a parallel send path:

  - `workspace_cwds()` enumerates every OTHER workspace (it excludes the
    caller's own by default — never broadcast into the daemon/TUI's own
    session).
  - `nudge_if_idle(ref, message, dry=..., tag="broadcast", skips=...)` is the
    entire safety story: it refuses a mid-turn (`Running`) session, refuses the
    ambiguous `Needs input` state (a pending y/n permission — typing into it
    would answer the prompt, not deliver the message), and skips a
    `parked=` session. Called with no `pref_key` it bypasses PR mute/snooze,
    which is correct here — mute is a PR-nudge concept, not an admin-command
    one. Its `skips` out-dict carries the per-ref reason, so this module can
    report an accurate breakdown without a second `list-status` or a second
    copy of the gate.

A plain-text message goes out behind `cmux.FAN_OUT_MARKER`, so a receiving
session knows not to relay it; a slash command goes out verbatim.

This module writes no cache cell, pill, `pill_state` or config. Under
`--worktree` a ref refused only as busy (`rest_pending`) is handed to
`ask_queue`, so the daemon delivers it once the session is at rest, exactly as
for `a`. That is what lets one agent hand a line to a sibling's session. The
wider scopes still print skips and forget them: one marker per ref means a
fan-out would overwrite any `a` line already queued there.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from cockpit.lib import ask_queue
from cockpit.lib.cmux import (
    CmuxUnavailable,
    fan_out_text,
    nudge_if_idle,
    refs_at,
    rest_pending,
    skip_summary,
    workspace_cwds,
)
from cockpit.lib.config import load_config
from cockpit.lib.git import repo_worktree_paths, worktrees


def _repo_label(repo: dict) -> str:
    # One axis only: under bare clones every basename is `.bare`.
    return repo.get("name") or Path(os.path.expanduser(repo["path"])).name


def _repo_paths(name: str) -> set[Path]:
    repos = load_config().get("repos", [])
    for repo in repos:
        if _repo_label(repo).casefold() == name.casefold():
            path = Path(os.path.expanduser(repo["path"]))
            return repo_worktree_paths(
                path, worktrees(path, repo.get("branch_prefix", ""))
            )
    known = ", ".join(sorted(_repo_label(r) for r in repos))
    raise LookupError(f"unknown repo {name!r}; configured: {known or '(none)'}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit broadcast",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "message",
        help="Text to send + enter to every idle workspace (e.g. '/compact').",
    )
    p.add_argument(
        "--dry",
        action="store_true",
        help="Report which workspaces would receive the message without sending.",
    )
    group = p.add_mutually_exclusive_group()
    group.add_argument(
        "--repo",
        metavar="NAME",
        help="Only send to workspaces in this configured repo, named as the "
        "dashboard names it (case-insensitive). Default: every idle workspace.",
    )
    group.add_argument(
        "--worktree",
        metavar="PATH",
        help="Only send to the session(s) rooted at this worktree, matched by "
        "exact directory. The narrowest scope there is.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cwds = workspace_cwds()
    except CmuxUnavailable as e:
        print(f"cockpit broadcast: workspace backend unavailable: {e}", file=sys.stderr)
        return 1

    scope = ""
    target: Path | None = None
    refs = sorted(cwds)
    if args.repo:
        try:
            paths = _repo_paths(args.repo)
        except LookupError as e:
            print(f"cockpit broadcast: {e}", file=sys.stderr)
            return 2
        except (RuntimeError, OSError) as e:
            print(
                f"cockpit broadcast: could not enumerate {args.repo} worktrees: {e}",
                file=sys.stderr,
            )
            return 1
        refs = refs_at(cwds, paths)
        scope = f" in {args.repo}"
    elif args.worktree:
        target = Path(os.path.expanduser(args.worktree)).resolve()
        if not target.is_dir():
            print(
                f"cockpit broadcast: no such worktree: {args.worktree}", file=sys.stderr
            )
            return 2
        refs = refs_at(cwds, [target])
        scope = f" in {target}"
    if not refs:
        print(f"cockpit broadcast: no other workspaces{scope or ' found'}")
        return 0

    text = fan_out_text(args.message)
    skips: dict[str, str] = {}
    sent = sum(
        1
        for ref in refs
        if nudge_if_idle(ref, text, dry=args.dry, tag="broadcast", skips=skips)
    )

    # Only --worktree queues busy refs: one marker per ref would overwrite an `a` line in a fan-out.
    queued = []
    if target is not None and not args.dry:
        queued = [
            ref
            for ref, reason in sorted(skips.items())
            if rest_pending(reason)
            and ask_queue.enqueue(ref, text, str(target)) is not None
        ]
        for ref in queued:
            del skips[ref]

    if args.dry:
        print(
            f"cockpit broadcast: dry-run — {len(refs) - len(skips)}/{len(refs)} "
            f"workspace(s){scope} would receive it"
        )
    else:
        print(f"cockpit broadcast: sent to {sent}/{len(refs)} workspace(s){scope}")
    if queued:
        print(f"  queued until idle ({len(queued)}): {', '.join(queued)}")
    if skips:
        print(f"  skipped {len(skips)}{'' if args.dry else ' — re-run to retry'}:")
        for reason, group_refs in skip_summary(skips):
            print(f"    {reason} ({len(group_refs)}): {', '.join(group_refs)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
