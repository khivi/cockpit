# TUI — behavior spec

## Table

- [table.links~1] A `link` span in a rendered DataTable line comes out as a
  real OSC 8 escape. The test pins this against the actual render. The hover
  tooltip names the destination.
- [table.ports~1] A worktree whose workspace has dev servers listening shows
  `:<first port>` after its name, plus `+N` for the rest, linked to
  `http://localhost:<first port>`. The tooltip lists every port. A worktree
  with none shows nothing and no link. The daemon writes the cell from the
  workspaces whose cwd is exactly the worktree's.
- [table.locked~1] A worktree held by `git worktree lock` shows 🔒 before
  its Workspace label. An unlocked worktree shows no glyph there.
- [table.status-slot~1] A belled row, a muted row and a quiet row all start
  their label at the same cell column. The status glyph sits in a fixed-width
  slot. A glyphless row pays in blanks. The slot is measured in cells, not
  bytes.
- [table.review-glyph~2] A coworker's PR shows 👓 in the status slot, and
  its hover names the author. 🔇 and 🔔 win over it. A snoozed coworker PR
  still shows 👓. My own PR never shows it.
- [table.answer-glyph~1] With no dialog open, the ✋ column shows ● for an
  unread answer and ○ for a read one. Its tooltip starts with "New answer"
  or "Last answer" and carries the body. A dialog glyph wins over both.
- [table.held-glyph~1] A worktree held by a session from another workspace
  shows ⇢ in the ✋ column, and its tooltip names the holder's cwd. `f` on it
  focuses the holder instead of spawning. The daemon writes the `held-by` cell
  each fast tick; an unreadable projects dir leaves the cell as it was.
- [table.ticket-state~1] A ticket whose state is the repo's resolved
  dev-done state shows 🤝, and its resolved merge-done state shows 🟢,
  whatever the state is named. A state that could not be fetched shows a red
  `!`. Every other state maps by name.
- [table.ticket-link~1] The ticket cell's link is the `url` the daemon cached.
  A renderer never resolves its own. Asserted structurally: `worktree_table.py`
  never calls the live ticket-URL resolver.
- [table.cursor-start~1] The cursor starts on the first worktree row. Given rows
  that shift a header under the cursor, the cursor steps off it.
- [table.payload-read~1] The table reads each repo's PR data by its git
  `owner/name`, never its display label. A worktree on a blank branch borrows no
  payload.
- [table.cell-links~1] Given a cached PR, the PR cell links to the PR, CI to its
  checks and Author to the profile. Workspace, dirty and diff-note cells never
  link.
- [table.status-glyphs~1] A muted PR shows 🔇 in the status slot. An unmuted PR
  with a nudge issue shows 🔔. 🔇 wins over 🔔, snoozed or not.
- [table.columns~1] The Ticket and Status columns show only when a repo has a
  ticket provider. The `$` column shows only when a session reports spend. Every
  row's cells align to the headers.
- [table.truncate~1] Given a Title, Ticket or Workspace value over its cap, the
  cell ends in an ellipsis. The tooltip carries the full text.
- [table.tooltips~1] Hovering a cell shows its decoded value, or the column's
  meaning when nothing decodes. Tooltip and overlay text never parses as markup
  and carries no ESC byte.

## Header bar

- [header.countdowns~1] Given the cursor row's repo name growing much longer,
  the countdown segment's painted x-position does not move. `#header-repo`
  owns the bar's one flexible slot.
- [header.failures~1] The `N spawns failed` segment shows only above zero and
  moves no countdown when it appears. The failures overlay lists each failed
  spawn with its error and reads only the payload.
- [brief.baseline~1] Records roll `last` into `baseline` once per day, on the
  first record of a new date. Only a full, non-dry cycle records.
- [brief.diff~1] The brief diff names new and gone PRs, `state`, `ci` and
  `review` flips, a rise in review comments, and a snooze that woke. It names
  nothing for an unchanged PR.
- [brief.live~1] The brief shows only PRs the last full cycle saw open in a
  configured, unparked repo. A stale snapshot on disk never reaches it, and a
  cycle where any repo failed to report records nothing.
- [brief.needs-you~1] "Needs you" lists open PRs with a nudge issue that are
  neither muted nor snoozed.
- [brief.screen~1] The brief overlay groups rows by repo, strips control
  characters from titles, and says so when no baseline exists yet.
- [brief.start-here~1] "Start here" ranks blocked or errored sessions, then
  nudged PRs, then failed spawns, then new tickets. It keeps each kind's order
  and caps the list, counting what it dropped.
- [brief.commits~2] The day view lists commits on each repo's `origin/HEAD`
  after the baseline, by anyone but the repo's `user.name`, without fetching. It drops a squash-merge
  whose PR the PR section already reports.
- [brief.tickets~1] The baseline carries every ticket's state from the inbox and
  delivered PR tickets. The day view names tickets that are new or changed
  state, and says nothing about a ticket that disappeared.
- [brief.fold~1] Each section after Start here is a fold titled with its row
  count, folded by default. Commits show five per repo and count the rest. Gone PRs
  collapse into one count per repo.
- [brief.click~1] A click on a Day row with a worktree focuses it, as `f`
  does. A click on an inbox ticket starts it, as `enter` in the inbox does. A
  row with no target takes no click.
- [brief.footer~1] `d` opens the day view and shows in the footer. `F` stays
  bound but footerless, and `b` is unbound.
- [header.brand~1] `brand_text` links the version to exactly the URL it is
  handed. It carries no link at all when the URL is empty. The bar never
  drifts off the destination the palette's "What's new" opens.
- [header.guide-entry~1] The feature-guide action opens exactly
  `FEATURE_GUIDE_URL`. That URL is an `https://` URL. The action never opens a
  local file path.
- [header.tick-glyphs~1] The tooltip spells out both tick glyphs by word. It
  reads them from the same constants the bar renders. The two glyphs measure
  the same cell width. The pair never misaligns against itself.
- [header.repo-segment~1] (untested: design rationale) The header segment
  names the cursor row's repo. A Repo column never does. `DataTable.fixed_rows`
  never does.
- [header.upgrade-toast~1] The upgrade toast compares cockpit against its own
  last run. It never becomes a version check, a `u` key, or a re-exec.
- [header.menu~1] The header's menu segment is the palette's visible entry
  point. The header does not print the key beside it. The segment never moves
  into the footer.
- [header.tick-state~1] Given a slow tick blocked on the tick lock, the header
  shows waiting. While the slow tick runs, the header shows its step.
- [header.countdown-reset~1] A full-cycle kick resets the header countdown. A
  repo-scoped kick leaves it.
- [header.teardown-safe~1] Given the app shutting down, a late countdown, repo
  or version change raises nothing.

## Palette, global keys, footer

- [tui.output-escapes~1] Captured tick output keeps only SGR colour, newlines
  and tabs before it reaches the Output overlay or watch.log. Any other escape,
  an OSC 8 link included, becomes U+FFFD. The overlay applies the same filter
  to every body it shows.

- [palette.order~1] `discover` yields `COMMANDS` in tuple order. That order
  runs in-app overlays, then `$EDITOR`, then the browser pair. An entry
  appended to the end fails.
- [palette.discover~1] Every entry appears on an empty palette via
  `discover`. A provider that implements `search` alone shows none of
  cockpit's entries.
- [globalkeys.sync~1] The palette offers Output as its only in-app route. The
  palette does not offer Sync. Sync has the `s` key. Each action has one
  surface.
- [footer.tooltips~1] Hovering any footer segment, key or label, sets the
  bar's tooltip to that action's explanation. The tooltip reads the segment's
  own `@click` meta. The footer is one widget, never a widget per key.
- [hidden.h-key~1] `h` is the one park key. It expands or collapses the hidden
  section, un-parks a revealed repo, or parks the cursor row's repo. A second
  key for reveal never exists.
- [hidden.park-closes~1] Parking a repo closes its idle workspaces. It never
  closes the daemon's own workspace or another repo's. Un-parking closes
  nothing.
- [hidden.disclosure~1] Given parked repos, the table shows one disclosure row.
  Enter or a click expands it into parked repo rows. `h` on a parked repo
  un-parks it.
- [footer.row-gating~1] The footer shows PR, Mute and Snooze only on a row with
  a PR. It shows Ticket only on a row with a ticket. It shows Focus only under
  cmux or limux.
- [footer.header-row~1] Given a repo header row, the footer shows only Ask and
  Hide among the row keys. It shows `A` only beside a snoozed fold, never under
  limux.
- [footer.label-flips~1] Mute reads Unmute on a muted row. Snooze reads Wake on
  a snoozed row.

## App plumbing

- [tui.on-repo-done~1] Given the slow tick's per-repo hook firing, no cache
  write occurs. The republish repaints the table and writes nothing.
- [tui.signals~1] Signal handlers install through `loop.add_signal_handler`.
  Installing one off the main thread cannot raise. Asserted structurally:
  `signal.signal(` appears nowhere in `tui/app.py`.
- [tui.diff-key~1] No row key opens a diff. The `d` key does not exist.
  Asserted structurally: `render_diff` appears nowhere under `cockpit/tui/`.
- [tui.focus-limux~1] Given limux, `f` selects the row's workspace, or the one
  it just spawned, as on cmux. A select that the backend refuses shows a
  warning toast that names the backend. That toast never says "focused".
- [tui.nudge-key~1] (untested: design rationale) There is no manual nudge key
  with a canned message. A manual send is `a`'s typed line.
- [stdout.queue-writer~1] One process-wide `_QueueWriter` captures every tick
  print. Asserted structurally: `redirect_stdout(` appears nowhere under
  cockpit/.
- [ask.line~1] Given pending diff comments, the ask box still opens empty. `a`
  sends exactly what you type. `cockpit diff --comments` reads the notes in
  the workspace instead.
- [tui.startup~1] At startup the table shows rows from git and the cache before
  the first slow tick ends. The fast tick starts only after that tick, even when
  the republish raises.
- [tui.slow-gate~1] Given a slow tick waiting or running, a new kick starts
  nothing. `s` kicks one full cycle for every repo.
- [tui.fast-kick-owed~1] Given a workspace event during a fast tick, the app
  runs one more fast tick after it.
- [tui.watch-log~1] Tick output lands in `watch.log`. The file keeps only the
  newest 200 lines.
- [config.edit~1] Given an `$EDITOR` edit with invalid JSON, the app keeps the
  old config and toasts the error.

## Row keys

- [row.focus~1] Given a row whose workspace exists, `f`, Enter and a
  double-click select that workspace. A single click only moves the cursor.
- [row.focus-spawn~1] Given a row with no workspace, `f` spawns a PR workspace
  when a PR is cached and an orphan otherwise. Under `tool: none`, `f` does
  nothing.
- [row.close~1] Given no blocker, `c` enqueues a close for the cursor row. An
  open PR blocks `c`. `C` passes an open PR and still refuses uncommitted or
  unlanded work.
- [row.close-merged~1] Given a PR that resolves as merged live, `c` skips the
  unlanded check and deletes the branch.
- [row.close-gone~1] Given `c` on a row whose worktree vanished, the app shows
  an error toast. A closed workspace that maps to no worktree shows no toast.
- [row.mute~1] Given a row with a PR, `m` toggles its mute under the repo's
  `owner/name`. It kicks a slow cycle scoped to that repo. A row with no PR
  writes nothing.
- [row.snooze~1] `z` writes a snooze with wake snapshots from the payload cached
  under the repo's `owner/name`. On a muted row, `z` also clears the mute. `z`
  kicks a full slow cycle.
- [row.restamp~1] `m` and `z` repaint the row's cells at the keypress.
- [row.new~1] `n` opens the new-workspace box on the cursor row's repo. A blank
  Enter or Escape spawns nothing. A bare name spawns in the repo the box shows.
- [row.new-checkout~1] Given a `use_worktree: false` repo, the box prefills the
  repo name and spawns one named workspace on the checkout. A second create
  shows an error.
- [row.new-failed~1] Given a spawn that exits non-zero with no error line, the
  error toast names the exit code and `spawn.log`.
- [row.open~1] `p` opens the cached PR URL. `t` opens the ticket URL the
  provider yields. A row with neither shows a warning toast and opens nothing.

## Ask box

- [ask.box~1] The ask box is one focused input line that opens holding any
  stashed draft. Escape sends nothing and keeps the text as the draft. A blank
  Enter drops the draft.
- [ask.no-focus~1] Given `a` on one row, the app sends the line and never
  focuses that workspace.
- [ask.fan-out~1] Given `a` on a repo header, the app sends to every session in
  the repo except its own. A partial fan-out keeps the draft. A retry sends only
  to the missed sessions.
- [ask.fold~1] Given `A` on a snoozed fold row or its header, the app sends to
  the snoozed sessions only. A snooze never stops that send.
- [ask.requires-cmux~1] Given limux, `a` sends nothing and shows a toast.

## Bands and row-action kicks

- [bands.snoozed~1] Given a snoozed row whose nudge cell is set, the row
  paints no glyph at all, and no 🔔. The hover text says snoozed. Dropping the
  glyph does not drop the suppression.
- [rowaction.z-folds~1] Given a repo-scoped cycle, no `ReviewFolds` is built.
  The cross-repo reconcile is never reached.
- [rowaction.z-tick~1] The fast tick never rebuilds a trailing fold from its
  network-free inputs. It only replays a standing record. Asserted
  structurally: `_reconcile_review_groups` is unreachable from the fast tick's
  call graph. The create-only `restore_trailing_folds` is reachable.
- [bands.order~1] The table lists my live PRs first, then coworker PRs under
  review, then snoozed rows. A muted row stays in my band. Rows in one band keep
  git order.
- [bands.stack-tip~1] Given a snooze on a chain member below the tip, the chain
  keeps its band. Only a snoozed tip moves the chain.
- [bands.snoozed-fold~1] Given snoozed rows, the table folds them behind one `▸
  N snoozed` row. `z`, Enter or a click opens the fold. `z` shuts it.
- [bands.fold-cursor~1] Given a snooze that folds its row away, the cursor lands
  on the fold row. A row action on the fold row does nothing.

## Tickets screen

- [tickets-screen.widths~1] Given a fold opened by a rebuild that never
  yields to idle, a revealed Title is not clipped to the column label's width.
  A routing marker never widens the Ticket column. Widths are explicit. Every
  cell is ellipsized to the cap its column is sized from.
