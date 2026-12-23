---
paths:
  - "cockpit/tui/widgets/{tickets_screen,repo_pick_screen,check_progress_screen}.py"
  - "cockpit/tui/app.py"
  - "cockpit/lib/{ticket_check,mcp}.py"
---

# Ticket inbox screen rules

The daemon half (collect, publish, `in_flight`, filters) is in `.claude/rules/tickets.md`.

## `TicketsScreen`

- The screen reads payloads only: no fetch, no git, no `load_config` per keypress, no cell. Tracker text passes `strip_control` (`cache.py`), because it bypasses `read_text`.
- The app computes routing candidates (`app._ticket_routes`) and passes them as `routes`. **Do not** derive them in the screen, because `find_repos_by_ticket_key` reads `load_config()` per call. **Do not** call `narrow_repos` for a marker, because it is the paid stage.
- Give the columns explicit widths. **Do not** go back to `add_columns`: an auto column resizes on idle while the cell render cache ignores the width, so rows cache at a stale width. Ellipsize each cell to the column cap plus 1, since `_ellipsize` leaves a string one over the limit alone.
- Each org is a fold toggled by `enter` through `_rebuild()`. Every org starts folded except a lone one. Folds are session-only.
- `tickets_screen.py::ticket_source` returns the ticket's URL, falling back to its id, and `app._start_ticket` shells out to `cockpit new` with it, because `owner/repo#N` does not classify.
- `enter` posts `TicketsScreen.Start` and the overlay stays up. Only `escape` dismisses. **Do not** give the screen a dismiss value. It is a `ModalScreen[None]` pushed with no callback.
- A started row shows `STARTED_STATE` and a second `enter` is a no-op, because `cockpit new` runs detached and a double-tap cuts a `-2` path. Key `_started` by spawn source, not row key. The mark is optimistic, so every declining path (the `--dry` gate, an unroutable ticket, a cancelled picker) releases it through `app._release_ticket` → `TicketsScreen.release`. **Do not** make the mark a payload field.
- `_start_ticket` passes `--repo` explicitly (`_with_repo`, shell-quoted) and refuses when routing cannot resolve one, because its cwd is the daemon's own. Route through `tickets.route_ticket_repos` (shares `ticket_repo_candidates` with `cockpit new`) from a `@work(thread=True)` worker. A URL with its own nwo is still checked against the config. **Do not** re-add a per-provider waiver. **Do not** default to the cursor row's repo.
- `_route_ticket` branches on the surviving set: one name spawns, none refuses through `_refuse_ticket`, several ask through `_pick_ticket_repo` → `RepoPickScreen`. Never re-derive the set. Treat a raised route as no candidates. The picker pre-selects nothing, because a seeded `Select` posts `Changed` on mount. Compare against `Select.NULL`. **Do not** use `Select.BLANK`, which is a plain `False` in Textual 8.x.
- The Ticket column shows `?` (ambiguous) or `!` (nothing claims it) from stage one only, so opening the modal reaches no network. A ticket stage one cannot answer for is absent from `routes`, not `[]`. The marker takes its width from the handle's budget (`_MARK_SLOT`) and **must never widen a column**. **Do not** add a Repo column.
- The inbox is passive: no daemon-derived cell, no send, no config field. `T` is not `--dry` gated. `_start_ticket` is.

## `c` in the inbox — `lib/ticket_check.py`, the only ticket surface that may ask a tracker a question the daemon never asks

- Ask through the `TicketProvider`, never a provider name. `whoami` runs first. `verify_scopes` runs only on a pass and asks about the declared `tickets.keys` / `tickets.board`, never for a listing, because a paginated listing can push a scope onto page two and report it missing.
- `None` and `[]` stay distinct into the report. `unknown_scopes is None` renders as "not checked", never "all fine".
- Report a credential by env var NAME, as `bool(os.environ.get(name))`. A value never enters the report.
- `lib/mcp.py` probes the declared MCP server through `claude mcp list`, cockpit's one probe, allowed because it gates nothing. It returns **None** for "couldn't read it", never `{}`. `_mcp_verdict` reports "not listed" as a probable miss, never a verdict. Run it in the repo's cwd, deduped per cwd across a bucket, and skipped for a repo declaring no server. **Do not** let it reach a tick, a cell, or any gate.
- The check is read-only and not `--dry` gated. It writes no cell, pill, `pill_state` or tracker state.
- `check_bucket` has one `on_repo` hook, read by `CheckProgressScreen`, for progress and cancel. Push the overlay on the UI thread before the worker starts. Cancel by raising out of the hook. **Do not** use `worker.cancel()`, which stops only a queued worker. A cancelled run pushes **no report**.
- Check per repo, not per credential, so a repo whose `tickets` block overrides the org's is reported. `c` on an empty inbox checks every bucket.
