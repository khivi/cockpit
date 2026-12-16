---
paths:
  - "cockpit/lib/{tickets,linear,jira,trello,github_issues,ticket_check,mcp,spawn_results,config}.py"
  - "cockpit/orchestrators/{ticket_inbox,spawn_failures,cycle}.py"
  - "cockpit/spawn.py"
  - "cockpit/tui/widgets/{tickets_screen,spawn_failures_screen,check_progress_screen}.py"
---

# Ticket provider, routing and inbox rules

## `tickets` config — the one provider selector

`tickets` is an object `{provider, close_on_merge, dev_done, merge_done}` plus per-provider extras. A bare string is shorthand for `{provider: …}`. Fields and defaults live in `docs/config.md`.

- One field per concept across providers. **Do not** re-split `dev_done`/`merge_done`/`token_env` per provider. `project` and `board` stay distinct. GitHub rejects `merge_done`.
- **Do not** re-add an alias arg or guess the provider from a sibling field.
- Resolve per field: repo block, global block, default. Provider selection uses `_tickets_block`, where the repo's whole block wins.
- `tickets::provider_for(cfg, repo_entry)` returns the `TicketProvider`, the single source for `dev_done_value`, `parse_footers`, `fetch_states`, `fetch_titles` and `narrow_repos`. **Do not** add `provider == "github" ? …` ternaries. Add a `TicketProvider` field.
- `spawn.py` picks the prompt from `_TICKET_PROMPTS`, a `(mode, provider)` table. It reads `repo_tickets`, **never** the global `tickets()`, and runs **after** every routing hop, or it resolves the cwd's repo, not the target's; the ticket-key routing gate is per-repo for the same reason. With no matching pair it falls to `_plan_only_prompt(..., source=…)`. **Do not** drop the `source` slot.
- Credentials are env-only. Config, warnings, logs and errors name the variable, never the value.
- `start_label` is the one spawn-time tracker write (GitHub, opt-in, best-effort).
- `linear_team_keys` is provider-neutral, since Jira declares `keys` too. Pair it with the resolved provider.
- A new setting goes in the provider's `CONFIG_FIELDS` plus a reader in `config.py`. **Do not** use a hardcoded preflight list or a top-level flat key. **Do not** flatten the per-provider schemas into one dict, since names repeat across providers.

**Ticket→repo routing has two stages: a free match, then a paid tiebreak.** `find_repos_by_ticket_key` over `tickets.keys` is offline. `TicketProvider.narrow_repos` (on `tickets.project`, one fetch) runs **only when the free match returned more than one**, and never narrows to zero. It groups candidates by resolved credential, because a team key is workspace-scoped and another workspace answers about a different issue with the same identifier. **Do not** collapse this to one key read off `candidates[0]`.

`spawn.py` must not branch on a provider name. `_route_by_ticket` is the shared tail.

- Linear: free-match `keys`, tiebreak on `project`. The shape gate stays `LINEAR_RE_CI`, because widening it reclassifies branches like `feature2-1` as tickets.
- Jira: free-match the same `keys` field and reader; stays `_no_narrow`. **Do not** give it a `project` field or duplicate `find_repos_by_ticket_key`.
- Trello: no free match. The `tickets.board` opt-in (a list is allowed) is the discriminator. With none declared, the spawn makes zero network calls.
- GitHub needs neither stage.

**Trello alone has a third stage, `tickets.label` (`tickets::_narrow_by_label`), for two repos on one board.** Routing never uses the card's list, because the list is `state`.

- It runs only on a board tie where some repo claims a label. A repo with no label is the board's default and takes every unclaimed card. A claimed label beats the default.
- It never narrows to zero. An inconclusive fetch or unmatched card leaves the board match, and the caller refuses.
- `fetch_card_labels` returns `None` for "couldn't ask" and `[]` for "no labels". **Do not** collapse them, or an API blip hands the card to the default repo.
- It is its own `GET`. **Do not** add it to `fetch_card_board`, which must cost one fetch. It never reaches the inbox scope, where `board` stays the only scope.

**A ticket URL is a first-class source for every provider.** Linear and Jira URLs extract the identifier. **Do not** pass them verbatim the way `slack`/`trello` mode does, or `git worktree add -b <URL>` fails.

**Per-org credentials come from the env-name indirection** (`_tickets_field`), so an org block covers its members.

- Identity caches key on the resolved secret (`_secret_fingerprint`), not the variable name, or org B reads org A's viewer id.
- Spawned sessions get no ticket credentials. `_bg_spawn_pr` passes the env minus `config.credential_env_names(cfg)`, because a `review_prs` session runs over an untrusted diff. Strip by resolved name, never a prefix guess, and touch nothing else.
- The first-turn prompt states the repo's tracker identity (`spawn.py::_tickets_block`) and names no credential variable.
- An unset credential warns at startup through `TicketProvider.credential_envs`; the provider names its own variables. **Do not** add a provider-name ternary. Resolution is the repo's. Keep it in step with `credential_env_names`, which a test pins.

## `devdone=` pill — the ticket provider is the one auxiliary (read-only) state source

The pill needs `repo_tickets(...) != "none"` and a PR-body delivery footer. Use footers only (`provider.parse_footers`), never a branch slug or bare mention. The `{provider, tickets, fetched_at}` block is cached in the PR JSON under `ticket`.

`_prefetch_linear_blocks` decides refetch or carry-forward per PR (footer-id change or TTL) and resolves the union of due ids through `provider.fetch_states`, before the write loop. A per-source failure isolates to its own ids. **Do not** fall back to a per-PR fetch fan-out. `title` never feeds a decision. `_track_dev_done` raises the pill only when every delivered ticket equals `provider.dev_done_value(...)`, casefolded. The pill never sends.

## done-on-merge — the daemon's only sanctioned tracker *writes*, dispatched per provider

Opt-in via `tickets.close_on_merge`. `_transition_merged_tickets` dispatches on `provider.name`, fired on `_is_post_merge_stale` independent of teardown. Each writer is guarded by a per-run marker in `pill_state`, viewer-gated, idempotent and logged.

- Linear: `issueUpdate` to `merge_done`. Skip unless assigned to the API-key `viewer`, or if already at target or canceled (both are `completed`, so name equality decides). Cache the viewer id and team state maps; fetch the viewer lazily.
- GitHub: `gh issue close` on each delivered issue still open and assigned to the auth login.
- Jira: REST transitions API.
- Trello: move the card to the list named `merge_done` (no default). Skip unless I'm a member.

Never cache a failed identity fetch. A failed write clears the marker to retry. Any future daemon tracker write must be opt-in, viewer-gated, idempotent and logged.

## Failed background spawns — the other surface NOT derived from `git worktree list`

A PR whose daemon-launched `cockpit new --pr` child failed has no worktree, hence no row. The child records why, the daemon publishes it, the TUI shows it.

- **The child writes its own verdict.** `spawn.py::main` wraps `_run` for `--pr` only. A failure writes `$COCKPIT_RUNTIME_DIR/spawn-results/<repo>__<N>.json` (`lib/spawn_results.py`) with a consecutive `failures` count. A success deletes it. **Do not** write one for another source mode.
- **Key by the repo's nwo plus the PR number**, as `NudgePref` does. The config `name` is the fallback when `gh` cannot say, so the daemon matches either. **Do not** key by number alone.
- **Machine-local**, in the runtime dir and never `$COCKPIT_HOME`, for the `seed_queue` reason. `tests/conftest.py::_isolate_runtime_dir` redirects `spawn_results.STATE_DIR`.
- **Only the daemon writes the cache and retires markers.** `orchestrators/spawn_failures.py` is shaped like `ticket_inbox`: the per-repo pass `add()`s, `publish()` drains once, only when `only_repo is None`. **Do not** add a network call.
- **Retire** a marker when its PR is no longer open or its branch has a worktree. A repo that did not report keeps its markers. `iter_pending` returns `None` for "couldn't list" and `[]` for none, and `None` writes nothing. `SpawnFailures.partial` suppresses the write, as `TicketInbox.partial` does.
- **`SpawnFailuresScreen` and `#header-failures` read the payload only.** The segment is auto-width and absent at zero, so **do not** give it a `1fr` or place it right of `#header-status`. Feed the count from `app._render_table`, never `_refresh_footer_caps`, which runs on every arrow key. Text passes `strip_control`.
- **Do not** add a retry or back-off here. That is `_bg_spawn_pr`'s in-flight guard.

## The ticket inbox — one of two surfaces NOT derived from `git worktree list`

`T` opens `TicketsScreen`: tickets assigned to me, active, with no worktree. `cycle.py::_collect_ticket_inbox` collects per repo, `orchestrators/ticket_inbox.py::publish` drains once, `cockpit/tui/widgets/tickets_screen.py` renders.

- Shape it like `ReviewFolds`: the per-repo pass only records, the cross-repo pass fetches, built only when `only_repo is None`.
- Group the fetch on `(provider, credential, bucket)`: credential because the wrong workspace answers about a different issue with the same identifier, bucket because the payload keys by org. **Do not** collapse the two axes. The group key is the env-var NAME (`TicketProvider.credential_envs`), never the secret.
- `fetch_my_open` returns `None` for "couldn't ask" and `[]` for "answered with nothing" (see Shared rules). `None` reaches `TicketInbox.partial`: an incomplete cycle suspends every bucket, a failed group the buckets it feeds, and a suspended bucket keeps its old payload. **Do not** re-key this on the bucket being empty.
- The collector never branches on a provider name. `inbox_scopes` is a `TicketProvider` field.
- An empty scope means "ask about everything" except for Trello, where it means "ask about nothing" (`tickets._trello_my_open`), because a Trello account spans every board its owner joined. `tickets.board` is required and takes a list (`config.py::trello_boards`). Undeclared returns `[]`, not None.
- The inbox is a payload, never a flat cell (`cache.py::write_ticket_inbox`), because an unstarted ticket has no worktree path or session id. It has no TTL.
- Stamp `in_flight` on both ticks and always write it, including `False` (the `_stamp_ticket_urls` rule). `publish` stamps on the slow tick, `cache.py::stamp_inbox_in_flight` on the fast tick, both through `ticket_inbox.py::active_ids`, which fetches nothing (see Shared rules).
- `ticket_inbox.py::_drop_done` drops tickets whose `state` matches `TicketProvider.done_values`, casefolded (the user's `dev_done` and `merge_done`), so it takes **no config field of its own**. A bucket it empties is still written, because `[]` is an answer.
- `tickets.inbox_states`, when set, IS the whole filter and skips `_drop_done`, because half-replacing would re-hide a state the user listed. `config.ticket_inbox_states` resolves per repo and a fetch group takes the union. Linear filters server-side, case-exact: **do not** add client-side casefolding. Jira and Trello filter client-side, casefolded. GitHub ignores it, and `preflight._validate_inbox_states` warns.
- `trello.py::_board_and_list_names` resolves names, because `/members/me/cards` returns ids and ignores `board=true` / `list=true`. A failed names call returns **None**, not partial cards. Archived boards drop their cards. An unknown board id is not archived. A Trello row shows `#<idShort>` as `handle`, and `id` stays the key for every join, dedup and `in_flight` match.
- The screen reads payloads only: no fetch, no git, no `load_config` per keypress, no cell. Tracker text passes `strip_control` (`cache.py`), because it bypasses `read_text`.
- The app computes routing candidates (`app._ticket_routes`) and passes them as `routes`. **Do not** derive them in the screen, because `find_repos_by_ticket_key` reads `load_config()` per call. **Do not** call `narrow_repos` for a marker, because it is the paid stage.
- Give the columns explicit widths. **Do not** go back to `add_columns`: an auto column resizes on idle while the cell render cache ignores the width, so rows cache at a stale width. Ellipsize each cell to the column cap plus 1, since `_ellipsize` leaves a string one over the limit alone.
- Each org is a fold toggled by `enter` through `_rebuild()`. Every org starts folded except a lone one. Folds are session-only.
- `tickets_screen.py::ticket_source` returns the ticket's URL, falling back to its id, and `app._start_ticket` shells out to `cockpit new` with it, because `owner/repo#N` does not classify.
- `enter` posts `TicketsScreen.Start` and the overlay stays up. Only `escape` dismisses. **Do not** give the screen a dismiss value. It is a `ModalScreen[None]` pushed with no callback.
- A started row shows `STARTED_STATE` and a second `enter` is a no-op, because `cockpit new` runs detached and a double-tap cuts a `-2` path. Key `_started` by spawn source, not row key. The mark is optimistic, so every declining path (the `--dry` gate, an unroutable ticket, a cancelled picker) releases it through `app._release_ticket` → `TicketsScreen.release`. **Do not** make the mark a payload field.
- `_start_ticket` passes `--repo` explicitly (`_with_repo`, shell-quoted) and refuses when routing cannot resolve one, because its cwd is the daemon's own. Route through `spawn.route_ticket_repos` (shares `ticket_repo_candidates` with `cockpit new`) from a `@work(thread=True)` worker. A URL with its own nwo is still checked against the config. **Do not** re-add a per-provider waiver. **Do not** default to the cursor row's repo.
- `_route_ticket` branches on the surviving set: one name spawns, none refuses through `_refuse_ticket`, several ask through `_pick_ticket_repo` → `RepoPickScreen`. Never re-derive the set. Treat a raised route as no candidates. The picker pre-selects nothing, because a seeded `Select` posts `Changed` on mount. Compare against `Select.NULL`. **Do not** use `Select.BLANK`, which is a plain `False` in Textual 8.x.
- The Ticket column shows `?` (ambiguous) or `!` (nothing claims it) from stage one only, so opening the modal reaches no network. A ticket stage one cannot answer for is absent from `routes`, not `[]`. The marker takes its width from the handle's budget (`_MARK_SLOT`) and **must never widen a column**. **Do not** add a Repo column.
- The inbox is passive: no daemon-derived cell, no send, no config field. `T` is not `--dry` gated. `_start_ticket` is.

**`c` in the inbox diagnoses one bucket — `lib/ticket_check.py`, the only ticket surface that may ask a tracker a question the daemon never asks.**

- Ask through the `TicketProvider`, never a provider name. `whoami` runs first. `verify_scopes` runs only on a pass and asks about the declared `tickets.keys` / `tickets.board`, never for a listing, because a paginated listing can push a scope onto page two and report it missing.
- `None` and `[]` stay distinct into the report. `unknown_scopes is None` renders as "not checked", never "all fine".
- Report a credential by env var NAME, as `bool(os.environ.get(name))`. A value never enters the report.
- `lib/mcp.py` probes the declared MCP server through `claude mcp list`, cockpit's one probe, allowed because it gates nothing. It returns **None** for "couldn't read it", never `{}`. `_mcp_verdict` reports "not listed" as a probable miss, never a verdict. Run it in the repo's cwd, deduped per cwd across a bucket, and skipped for a repo declaring no server. **Do not** let it reach a tick, a cell, or any gate.
- The check is read-only and not `--dry` gated. It writes no cell, pill, `pill_state` or tracker state.
- `check_bucket` has one `on_repo` hook, read by `CheckProgressScreen`, for progress and cancel. Push the overlay on the UI thread before the worker starts. Cancel by raising out of the hook. **Do not** use `worker.cancel()`, which stops only a queued worker. A cancelled run pushes **no report**.
- Check per repo, not per credential, so a repo whose `tickets` block overrides the org's is reported. `c` on an empty inbox checks every bucket.
