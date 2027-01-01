# Tickets — behavior spec

## Schema and providers

- [tickets.fields~1] `dev_done` and `merge_done` validate on Linear, Jira and
  Trello alike. Each concept has one field, never one per provider. GitHub
  accepts `dev_done` and rejects `merge_done`.
- [tickets.schema-composed~1] `token_env` validates for Linear. `key_env`
  validates for Trello and not for Jira. The allowed field set comes from the
  active provider's declarations, never from one merged dict.
- [tickets.provider-select~1] Given a block that declares only `keys`, no
  provider resolves. Nothing guesses a provider from a sibling field.
- [tickets.provider-fields~1] (untested: design rationale) Provider behavior
  hangs off `TicketProvider` fields, never provider-name ternaries.
- [tickets.no-preflight~1] A ticket spawn makes no `claude mcp list`
  subprocess call. Each provider prompt carries its own retry-then-STOP step.
  Asserted structurally: only the ticket check's own leaf shells it. No spawn,
  tick or gate imports that leaf.
- [tickets.url~1] Given a Linear issue URL from the clipboard, `detect_source`
  classifies it into the same mode as the bare id. It extracts the identifier.
  The worktree branch derives from the id, never the URL.
- [tickets.shape-gate~1] Given a bare positional whose key prefix is not 2 to 6
  letters, `detect_source` classifies it as a branch, never a ticket.

- [tickets.footer-parse-total~1] A PR-body footer the parsers cannot read is
  dropped, never raised. This covers a malformed link host, an issue number
  past the int digit limit, and a Linear id too large for a float.
- [tickets.footer-anchored~1] Every ticket provider (Linear, Jira, Trello,
  GitHub Issues) delivers a ticket only through its delivery line. A Linear,
  Jira or Trello footer counts only at the start of a line. A GitHub closing
  keyword counts anywhere in the body. A bare mention delivers nothing. Each
  ticket is delivered once, in first-seen order.

## Credentials

- [tickets.credential-envs~1] Every variable that a provider's
  `credential_envs` declares is in the spawn stripper's `credential_env_names`
  set.
- [tickets.credential-warning~1] Given a GitHub-provider repo with no
  credential env, preflight prints nothing. The provider declares its own empty
  variable set. The warning has no provider-name ternary.
- [tickets.config-verb~1] `cockpit config tickets` names a credential's
  variable and its set/unset state. It never prints the value.
- [tickets.spawn-env-strip~1] Given ticket credentials named on repo, org and
  global blocks, `_bg_spawn_pr` launches its child with none of them set. Every
  other variable reaches the child.
- [tickets.session-env-strip~1] Every claude session launch strips every
  `credential_env_names` variable. Asserted structurally: each launch call's
  `strip_env` comes from `credential_env_names`.
- [tickets.identity-cache-secret~1] Given two orgs whose credentials resolve to
  different secrets, the viewer-id cache keeps one entry per secret. One org
  never reads the other's viewer id.

## Inspection

- [tickets.config-cwd~1] Given no repo named, `cockpit config tickets` answers
  for the repo that owns the cwd. Given a cwd outside every configured repo, it
  exits 2. It never reports an unconfigured tracker for that cwd.

## Routing

- [tickets.routing-survivors~1] Given two repos that declare the same keys and
  no project tiebreak, the route returns both names. The survivors reach the
  caller's picker and never collapse into a bare "unroutable".
- [tickets.jira~1] `narrow_repos` is a passthrough for GitHub and Jira. Jira
  has no paid second stage and no duplicated matcher.
- [ticket-routing.no-waiver~1] Given an ambiguous Trello card (a short link
  with no key, two repos that declare boards), starting it never reaches the
  spawn. Routing waives no provider.
- [ticket-routing.explicit-repo~1] Given a ticket that no candidate claims, the
  start refuses loudly and launches nothing. It never falls through to the
  daemon's own cwd.
- [ticket-routing.free-first~1] Given exactly one free-match candidate, routing
  returns it and makes no provider fetch.
- [ticket-routing.never-zero~1] Given a failed fetch, an answer no candidate
  claims, or no candidate declaring a project or board, `narrow_repos` returns
  the candidates unchanged. It never returns an empty set.
- [ticket-routing.casefold~1] Linear narrowing matches the ticket's project
  casefolded. Trello narrowing matches the card's board casefolded.
- [ticket-routing.credential-groups~1] Given candidates on two credentials,
  narrowing asks each group with its own credential. A candidate never matches
  on another group's answer. A group with an unset credential is skipped.
- [ticket-routing.one-fetch~1] Given candidates that share one credential,
  narrowing costs one fetch.
- [ticket-routing.provider-on-candidates~1] Given a provider declared only on
  a repo block, key routing still returns that repo. The routing gate asks the
  matched candidates about their provider, never the global block alone.
- [ticket-routing.trello-opt-in~1] Given no repo that declares `tickets.board`, a
  Trello card has no candidates. Given one declarer, the route names it.
- [ticket-routing.trello-label~1] Given a board tie where some repo claims a
  label the card carries, the route keeps only the claimers. Given no carried
  label claimed, the route keeps the repos that claim no label.
- [ticket-routing.label-fetch-gated~1] The label fetch runs only on a board tie
  where some repo claims a label. A lone board match never fetches labels.
- [ticket-routing.label-couldnt-ask~1] Given a failed label fetch, the board match
  survives whole. Given every repo claiming a label and none carried, the board
  match survives whole.
- [ticket-start.route~1] Given a ticket that routes to one repo, the app starts
  it with `--repo <name>`. Given several, it opens a repo picker and starts
  nothing until a pick.
- [ticket-start.github-url~1] Given a GitHub issue URL, the app starts it in the
  configured repo for that host and `owner/name`. An unconfigured repo starts
  nothing.

## devdone and the inbox

- [devdone.batch-fetch~1] Given due tickets across several PRs, one batched
  fetch serves the union. Each PR's block is assembled from the shared result.
  There is never a fetch per PR.
- [ticket-inbox.axes~1] Given one org bucket that spans two credential env
  names, the fetch runs once per credential. The payload still merges into the
  one org bucket.
- [ticket-inbox.fetch~1] Given a provider that answers `[]`, the bucket is
  written empty. Given a failed fetch (`None`), only that fetch's bucket is
  suspended. A suspended bucket keeps the payload it had.
- [ticket-inbox.screen~1] Opening the inbox reaches no network, however many
  tickets it holds. The app computes the routing markers and hands them in.
  Asserted structurally: `tickets_screen.py` never references `narrow_repos`.
- [ticket-inbox.markers~1] The three-way routing answer is a one-cell marker in
  the handle's ellipsis budget, never a Repo column.
- [ticket-inbox.start~1] Enter on a ticket row starts it and keeps the inbox
  open. A second Enter on a started row starts nothing. A refused or cancelled
  start frees the row.
- [ticket-inbox.rows~1] The inbox lists no ticket that already has a worktree.
  Given one ticket under two orgs, the inbox lists it under each.
- [ticket-inbox.neutralized~1] Given a ticket title with control characters, the
  inbox row shows none of them.
- [devdone.all-delivered~1] Given several delivered tickets, the pill rises only
  when every one equals `dev_done_value`, casefolded. One ticket in another
  state clears the pill.
- [devdone.footers-only~1] Given a PR body with no delivery footer, the prefetch
  makes no fetch and the pill stays down.
- [devdone.carry-forward~1] Given unchanged footer ids inside the TTL, the
  prefetch reuses the cached block without a fetch. A changed footer or an
  expired TTL refetches.
- [ticket-inbox.partial~1] Given an incomplete cycle, `publish` writes no bucket
  and deletes no bucket.
- [ticket-inbox.stale-bucket~1] Given a complete cycle, `publish` deletes a bucket
  the config no longer produces.
- [ticket-inbox.drop-done~1] Given no `inbox_states`, the inbox drops tickets whose
  state matches `dev_done` or `merge_done`, casefolded. A bucket the drop empties
  is still written.
- [ticket-inbox.states-replace~1] Given `inbox_states`, the fetch receives the
  union across its group. The done drop does not run.
- [ticket-inbox.dedup~1] Given one ticket seen by two fetch groups, the bucket
  lists it once. The bucket lists tickets newest first.
- [ticket-inbox.in-flight~1] `publish` stamps `in_flight` on every ticket,
  `False` included. It matches a worktree's ticket id casefolded.
- [ticket-inbox.trello-scope~1] Given a Trello repo that declares no board, the
  inbox fetch answers `[]` and makes no network call.
- [ticket-inbox.trello-names~1] Given a failed board-and-list names call, the
  Trello inbox fetch answers `None`. It drops cards on an archived board. It
  keeps cards on an unknown board.
- [ticket-inbox.trello-handle~1] A Trello inbox row's handle is `#<idShort>`. Its
  `id` stays the card's short link.

## The per-org check

- [ticket-check.bucket~1] The check resolves a bucket to the repos whose org
  matches it, in config order. A repo that declares no org matches by its own
  name.
- [ticket-check.no-provider~1] A repo that tracks no tickets reaches no
  tracker. The check reports it as contributing none.
- [ticket-check.credentials-by-name~1] The check reports a credential as set or
  unset by env var name. The value never reaches the report.
- [ticket-check.connection-first~1] Given a credential that cannot
  authenticate, the check reports the connection failed. It claims no scope
  verdict.
- [ticket-check.scope-names~1] Given a declared scope that the tracker does not
  recognise, the check names that scope.
- [ticket-check.couldnt-ask~1] The check reports a scope it could not ask about
  as unchecked, never as fine.
- [ticket-check.mcp-probe~1] The check probes a declared MCP server through
  `claude mcp list` and reports its health. It does not probe a repo that
  declares none. Repos in one bucket at one cwd share one probe.
- [ticket-check.mcp-probe-never-gates~1] The probe gates nothing. "The listing
  did not name it" is reported as a probable miss. "The probe could not be
  read" is reported as unchecked. The two never merge.
- [ticket-check.read-only~1] The check writes nothing: no cache cell, no
  config, no tracker mutation.
- [ticket-check.cancel~1] Given an `on_repo` hook that raises, `check_bucket`
  checks no later repo and returns no result.
- [ticket-check.config-order~1] `check_bucket` walks a bucket's repos in config
  order and fires `on_repo` once per repo.
- [ticket-inbox.check~1] `c` in the inbox checks the org under the cursor. Given
  an empty inbox, `c` checks every org. Escape stops the check at the next repo.

## Orgs

- [orgs.merge~1] Given an org block and a repo block that carry the same nested
  dict field, the merge unions one level and does not descend. The repo's inner
  dict wins whole.
- [orgs.not-persisted~1] Given an org-inherited value that `load_config` shows,
  the value never lands back in `config.json` on disk.
- [tickets.mcp-server-org~1] An MCP server name declared on an org block
  resolves for every member repo through the ordinary per-field merge.
- [orgs.transparent~1] (untested: design rationale) Nothing below
  `load_config` knows orgs exist: no org-aware reader, `org_*` field, or
  resolution helper.
