# Teardown and diff — behavior spec

## Teardown

- [teardown.close-funnel~1] When cockpit closes a workspace, the call goes
  through `cmux_close_workspace_best_effort`. That funnel records the
  self-close. `cmux events` reads the close as cockpit's own and never as the
  user's sidebar ✕. The call never goes through a raw close-workspace call.
- [teardown.merged-is-this-branch~2] Given a live worktree, a MERGED verdict
  for a close holds only when the merged PR's head is in its history. No
  unpushed commit may sit past that head. Otherwise the state reads as unknown
  and the unlanded guard applies. A local merge commit from pulling main does
  not count. Given a gone worktree, a cached MERGED verdict holds and no live
  PR lookup runs.
- [teardown.unlanded~1] Given my own branch with unlanded commits, the commit
  guard blocks via `count_unlanded`. It never consults the coworker baseline.
  Given a coworker's branch whose commits exist only locally, the guard blocks
  via `commits_only_local`. Pushing clears neither block.
- [teardown.drain-ownership~1] A close queued for a coworker's branch is
  re-checked at drain time with the coworker guard, as it was when queued. The
  drain never applies the own-branch guard to it. A request queued by an older
  build reads as my own branch.
- [teardown.close-verdict~1] With a daemon running, `cockpit close` waits for
  the drain's verdict. A refusal prints its blockers and exits 1. A request
  still queued after the wait exits 0 and names watch.log.
- [teardown.autoclose-behind~1] Given a clean worktree whose HEAD is behind
  its merged PR's head, with no commit of its own, autoclose treats it as
  merged. A branch reused for new commits outside that head is kept.
- [teardown.autoclose-unfetched-head~1] Given a merged PR head missing from
  the local repo, the slow tick fetches it from origin by SHA. A worktree at
  or behind that head then autocloses.
- [teardown.mute-holds~1] Given a clean worktree whose PR merged, autoclose
  skips it while the PR is muted, mine or a coworker's, and logs the skip. A
  snoozed PR, or one with no pref, is torn down as before.
- [teardown.busy-defers~1] Given a clean worktree whose PR merged, autoclose
  defers while its workspace's session is mid-turn or awaiting permission, and
  logs the deferral. Any other session state, including no Claude session,
  is torn down as before.
- [teardown.locked-holds~1] Given a worktree held by `git worktree lock`,
  the close guard refuses it with a blocker naming `git worktree unlock`,
  merged PR or not. Autoclose skips it and logs the skip.
- [teardown.port-warning~1] Given a TCP listener whose cwd is inside the
  worktree, `c` and `cockpit close` name its port, command and pid. The warning never refuses the close and never kills
  the process. A worktree beside it is not blamed. When lsof cannot be asked,
  no warning shows.
- [teardown.close-queue-nested~1] A close queued with a git `owner/name` repo
  is drained, listed and pruned like any other, though its marker sits one
  folder deeper. A stray `.json` directly in the queue folder is not a marker.
- [teardown.close-queue-delete-branch~1] A queued close keeps its
  delete-branch choice through the queue. A merged PR closed with `c` or
  `cockpit close` deletes its local branch.

## cockpit diff

- [diff.render~1] Given `cockpit diff --branch` run inside a worktree,
  `render_diff` names neither a workspace nor a surface. It passes the
  worktree root as `cwd`. It never passes the invoking directory.
- [diff.pr-fallback~1] Given no PR on the branch, the default opens a local
  diff and does not exit. It names which diff it substituted. On a trunk
  branch the substitute is `--unstaged`. On any other branch it is `--branch`.
- [diff.source-flags~1] Given any of `--branch`, `--staged`, `--unstaged` or
  `--last-turn`, the flag goes over as cmux's own `--source` with no patch.
  The command never reaches `gh`.
- [diff.viewer~1] (untested: design rationale) There is no second in-overlay
  renderer. There is no `delta` dependency. Both were tried and removed.
- [diff.resolution~1] `cockpit diff` works in any git repo, registered or not.
  Resolution is `git.worktree_root` alone. Asserted structurally: `diff.py`
  names neither `load_config` nor `_resolve_target`.
- [diff.comments~1] Given a pending note, `--comments` prints it with the
  `--ack` hint. It marks nothing and opens no diff. `--ack` marks exactly the
  pending ids as delivered. It puts the viewer tab away and never opens one.
  Given nothing pending, `--ack` closes nothing.
- [diff.comments-anchor~1] A printed note carries the side that its line number
  belongs to. It carries the text that the note was written against. A dragged
  range keeps its span. A record with none of the three prints as it did
  before they existed.
- [diff.comments-neutralized~1] The output neutralizes the anchored text.
