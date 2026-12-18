from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from .cache import find_pr_payload_for_cwd, load_pr_payloads_by_branch, restamp_pref
from .daemon_signal import kick_running
from .gh import repo_nwo
from .git import _git, current_branch, worktree_root
from .nudges import (
    NudgePref,
    delete_pref,
    list_prefs,
    load_pref,
    parse_duration,
    pref_key,
    save_pref,
    wake_signature,
)
from .stacks import chain_tip


def _infer_pr_number() -> int | None:
    """None: no PR on the branch. RuntimeError: gh could not answer."""
    res = subprocess.run(
        ["gh", "pr", "view", "--json", "number", "-q", ".number"],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        err = (res.stderr or "").strip()
        if "no pull requests found" in err:
            return None
        raise RuntimeError(err or f"gh exited {res.returncode}")
    try:
        return int(res.stdout.strip())
    except ValueError:
        return None


def _resolve_pr(arg_pr: int | None, verb: str) -> tuple[int, str, str]:
    """Exits 2 when the number or the cwd's repo is unresolvable."""
    pr = arg_pr
    if pr is None:
        hint = f"pass the PR number explicitly (e.g. `cockpit nudge {verb} 12345`)"
        try:
            pr = _infer_pr_number()
        except RuntimeError as e:
            print(
                f"could not ask gh for this branch's PR ({e}) — {hint}", file=sys.stderr
            )
            sys.exit(2)
        if pr is None:
            print(
                f"the current branch has no PR, so there is nothing to {verb} — {hint}",
                file=sys.stderr,
            )
            sys.exit(2)
    try:
        repo = "/".join(repo_nwo(Path.cwd()))
    except RuntimeError as e:
        print(
            f"could not resolve the repo for PR #{pr} — nudge prefs are keyed "
            f"per repo, so run this inside the repo's checkout ({e})",
            file=sys.stderr,
        )
        sys.exit(2)
    return pr, repo, pref_key(repo, pr)


def _fmt_until(until: float | None) -> str:
    if until is None:
        return "forever"
    return (
        datetime.fromtimestamp(until, tz=UTC).astimezone().strftime("%Y-%m-%d %H:%M %Z")
    )


def _print_status(pr_number: int, pref: NudgePref) -> None:
    if pref.muted:
        print(f"PR #{pr_number}: muted until {_fmt_until(pref.until)}")
        if pref.reason:
            print(f"  reason: {pref.reason}")
        return
    if pref.snoozed:
        print(f"PR #{pr_number}: snoozed until a new comment or review")
    else:
        print(f"PR #{pr_number}: not muted")
    if pref.last_nudge_at:
        print(f"  last nudge: {int(time.time() - pref.last_nudge_at)}s ago")


def _cmd_mute(args: argparse.Namespace) -> int:
    until: float | None = None
    if args.until:
        try:
            until = time.time() + parse_duration(args.until)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return 2
    pr, _repo, key = _resolve_pr(args.pr, "mute")
    pref = load_pref(key)
    pref.muted, pref.until, pref.reason = True, until, args.reason or ""
    save_pref(key, pref)
    print(f"muted PR #{pr} until {_fmt_until(until)}")
    if args.reason:
        print(f"  reason: {args.reason}")
    return 0


def _cmd_unmute(args: argparse.Namespace) -> int:
    pr, _repo, key = _resolve_pr(args.pr, "unmute")
    pref = load_pref(key)
    if not pref.muted:
        print(f"PR #{pr}: not muted")
        return 0
    pref.muted, pref.until, pref.reason = False, None, ""
    save_pref(key, pref)
    print(f"unmuted PR #{pr}")
    return 0


def _stack_tip_pr(repo: str, branch: str) -> tuple[int, str] | None:
    """The open PR whose snooze decides `branch`'s fold; None when branch is the tip."""
    if not branch:
        return None
    payloads = {
        head: p
        for head, p in load_pr_payloads_by_branch(repo).items()
        if str(p.get("state") or "") == "OPEN"
    }
    tip = chain_tip(
        {head: str(p.get("base") or "") for head, p in payloads.items()}, branch
    )
    number = payloads[tip].get("number") if tip != branch else None
    return (int(number), tip) if number else None


def _warn_split_chain(repo: str, pr: int, branch: str, *, snoozing: bool) -> None:
    """Folds band a chain by its tip, so a per-PR snooze below it would look like a no-op."""
    tip = _stack_tip_pr(repo, branch)
    if tip is None:
        return
    number, tip_branch = tip
    if load_pref(pref_key(repo, number)).snoozed == snoozing:
        return
    state = "is not snoozed" if snoozing else "is still snoozed"
    print(f"  note: #{pr} is stacked under #{number} ({tip_branch}), which {state}.")
    print(
        "  Both folds band a chain by its tip, so this row won't move until: "
        f"cockpit nudge {'snooze' if snoozing else 'wake'} {number}"
    )


def _worktree_cwd() -> Path:
    cwd = Path.cwd()
    return worktree_root(cwd) or cwd


def _cmd_snooze(args: argparse.Namespace) -> int:
    pr, repo, key = _resolve_pr(args.pr, "snooze")
    pref = load_pref(key)
    was_snoozed = pref.snoozed
    cwd = _worktree_cwd()
    branch = current_branch(cwd)
    payload = (find_pr_payload_for_cwd(cwd, branch) if branch else None) or {}
    pref.snoozed = True
    # Without a payload, keep an existing wake_on: blanking it would wake on the next tick.
    if payload or not was_snoozed:
        pref.wake_on = wake_signature(
            int(payload.get("total") or 0), str(payload.get("review") or "")
        )
        pref.wake_nudge = str(payload.get("nudge") or "")
        pref.wake_head = str(payload.get("headRefOid") or "")
    pref.muted, pref.until, pref.reason = False, None, ""
    save_pref(key, pref)
    restamp_pref(repo, pr, cwd, pref)
    kick_running(quiet=True)
    print(
        f"{'re-snoozed' if was_snoozed else 'snoozed'} PR #{pr} — wakes on a new "
        "comment, review, CI/conflict issue, or a push to a PR you're reviewing"
    )
    _warn_split_chain(repo, pr, branch, snoozing=True)
    return 0


def _cmd_wake(args: argparse.Namespace) -> int:
    pr, repo, key = _resolve_pr(args.pr, "wake")
    pref = load_pref(key)
    was_snoozed = pref.snoozed
    cwd = _worktree_cwd()
    pref.snoozed, pref.wake_on, pref.wake_nudge, pref.wake_head = False, "", "", ""
    save_pref(key, pref)
    restamp_pref(repo, pr, cwd, pref)
    kick_running(quiet=True)
    print(f"woke PR #{pr}" if was_snoozed else f"PR #{pr}: already awake — re-stamped")
    _warn_split_chain(repo, pr, current_branch(cwd), snoozing=False)
    return 0


def _cmd_list(_args: argparse.Namespace) -> int:
    muted = {k: p for k, p in list_prefs().items() if p.muted}
    if not muted:
        print("no muted PRs")
        return 0
    for key, pref in sorted(muted.items()):
        repo, _, number = key.rpartition("__")
        line = f"{repo}#{number}  muted  until {_fmt_until(pref.until)}"
        print(line + (f"  — {pref.reason}" if pref.reason else ""))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    pr, _repo, key = _resolve_pr(args.pr, "status")
    _print_status(pr, load_pref(key))
    return 0


def _cmd_forget(args: argparse.Namespace) -> int:
    pr, _repo, key = _resolve_pr(args.pr, "forget")
    print(
        f"deleted nudge file for PR #{pr}"
        if delete_pref(key)
        else f"no nudge file for PR #{pr}"
    )
    return 0


def _cmd_lock(args: argparse.Namespace) -> int:
    verb = args.cmd
    reason = ["--reason", args.reason] if verb == "lock" and args.reason else []
    res = _git(_worktree_cwd(), "worktree", verb, *reason, ".")
    if res.returncode != 0:
        print(
            (res.stderr or "").strip() or f"git worktree {verb} failed", file=sys.stderr
        )
        return 2
    kick_running(quiet=True)
    print(f"{verb}ed {_worktree_cwd()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit nudge",
        description="Manage cockpit nudge mutes (persisted under ~/.config/cockpit/cache/nudges/).",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def verb(name, func, help, *, pr=True):
        sp = sub.add_parser(name, help=help)
        if pr:
            sp.add_argument(
                "pr",
                type=int,
                nargs="?",
                help="PR number (default: current branch's PR)."
                if name == "mute"
                else None,
            )
        sp.set_defaults(func=func)
        return sp

    mute = verb("mute", _cmd_mute, "Mute all nudges for a PR.")
    mute.add_argument(
        "--until", help="Duration before auto-unmute (e.g. 30m, 2h, 7d, 1w)."
    )
    mute.add_argument("--reason", help="Free-text note shown in `list` / `status`.")
    verb("unmute", _cmd_unmute, "Resume nudges for a PR.")
    verb(
        "snooze",
        _cmd_snooze,
        "Snooze a PR until it changes (new comment, review, or issue).",
    )
    verb("wake", _cmd_wake, "Clear a PR's snooze.")
    verb("list", _cmd_list, "Show currently muted PRs.", pr=False)
    verb("status", _cmd_status, "Show mute / last-nudge state for a PR.")
    verb(
        "forget",
        _cmd_forget,
        "Delete the on-disk nudge file for a PR (clears rate-limit timer too).",
    )
    verb(
        "lock",
        _cmd_lock,
        "`git worktree lock` this worktree, so close refuses it.",
        pr=False,
    ).add_argument("--reason", help="Passed to `git worktree lock --reason`.")
    verb("unlock", _cmd_lock, "`git worktree unlock` this worktree.", pr=False)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))
