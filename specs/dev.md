# Docs, dev, release and the suite — behavior spec

## Docs

- [docs.guide-url~1] `FEATURE_GUIDE_URL` reads from `main`. The release notes
  open the unpinned releases index. Neither URL is pinned to a tag.
- [docs.backticks~1] Every backticked snake_case symbol and file path in a
  comment, docstring, AGENTS.md or specs/ resolves somewhere in the tree. A
  name that is deliberately gone goes unbackticked.

## Capabilities

- [capabilities.degrade~1] Given a cmux missing a required verb, preflight
  prints a warning. The warning names the verb and the tier it disables.
  Preflight does not raise.
- [capabilities.tiers~1] The required set names no tier cockpit never built.
  The two removed ids stay pinned out. The set carries the workspace-groups
  capability. `workspace-group` stays off the verb axis.

## dev.sh and --dry

- [dev-script.git-refusal~1] Given `dev.sh -- new` or `-- close`, it exits 2
  and refuses to run. It creates no sandbox.
- [dev-script.claude-sandbox~1] Given `dev.sh --claude` with no seeded sandbox,
  it exits 2. Given a seeded sandbox, it execs `claude` with `COCKPIT_HOME`,
  `TMPDIR` and `COCKPIT_RUNTIME_DIR` inside the sandbox. Its
  `CLAUDE_CODE_PLUGIN_DIRS` keeps the other mods and swaps in only this
  worktree's cockpit mod.
- [dry.row-keys~1] Given `watch --dry`, a TUI action that reaches outside
  cockpit shows one warning and calls nothing. These actions are `f`, Enter
  and double-click on a row, `a`, `A`, `h`, `n`, and starting a ticket.
- [dry.surfaces~1] Given a dry fast tick, no live cmux call is made. The
  rename and recolor passes do not run. The local disk republish still runs.
- [dry.threading~1] `_build_state(dry)` reaches `cycle_all`'s `dry` kwarg for
  both values.
- [dry.read-keys~1] Given `watch --dry`, the ticket inbox and its `c` check
  still run.

## Release

- [release.tag-yml~1] `tag.yml`'s checkout never sets
  `persist-credentials: false`. `zizmor.yml` keeps `tag.yml` on the
  `artipacked` ignore list.
- [release.main-provenance~1] `release.yml` and `publish.yml` fail before
  any secret or OIDC use unless the tagged commit is an ancestor of
  `origin/main`.
- [release.pinned-merge~1] The release-please auto-merge reads the release
  PR's head sha before it waits on checks. It merges with
  `--match-head-commit` on that sha, so a later push aborts the merge.

## The suite's own rules

- [suite.isolation~1] Exec'ing the real cmux raises "blocked". A hand-rebuilt
  write into the real `$COCKPIT_HOME` raises too. The guard sits below every
  fixture. `real_backend` is the only opt-out.
