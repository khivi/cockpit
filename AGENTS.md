# Privacy & Internal References

This is a public repository. **Never** include any of these in commits, PRs, code comments, or documentation:

- Internal ticket IDs (Linear `ENG-123`, Jira `PROJ-456`)
- Internal GitHub PR/issue URLs from private repos
- Real names of teammates (use roles: "the reviewer", "the on-call engineer")
- Internal Slack channels, wiki URLs, tool links, hostnames, service names, infra identifiers
- Customer names or company-specific identifiers

In commit messages and PR descriptions, say what changed and why, not which ticket tracks it. Reference public GitHub issues only. If the context needs an internal ticket, summarize the requirement. Before you commit, scan for what gitleaks cannot catch: your team's ticket prefixes, and `@firstname` references that are not GitHub handles.

## Worktree discipline

Use a dedicated git worktree for every code change. **Never** commit directly to `main`/`master` in the primary checkout. **Never** edit in place on a feature branch without a sibling worktree. cockpit derives per-branch state from `git worktree list`, so an unisolated branch is misattributed or dropped.

Before any Edit or Write, run `git branch --show-current` and `git worktree list`. If HEAD is `main`/`master`, or the tree is the primary checkout (first entry), spawn a worktree with `cockpit new` first. If HEAD is already a non-main branch in a sibling worktree, proceed. Do **not** spawn another.

## Architecture notes

Each `###` is one invariant: the rule and its enforcing `file::symbol`. Obey the **Never** / **Do not** lines. `docs/state-machine.md` holds four Mermaid diagrams, the control-flow half of these rules. Keep both in sync.

Subsystem rules live in `.claude/rules/`. Claude Code loads each file when a session touches a file its `paths` frontmatter matches. Other agents: open the file for the area you change.

- `.claude/rules/tui.md`: the `cockpit watch` TUI, row keys, header, brief.
- `.claude/rules/sidebar.md`: the `pr` pill, stacked-PR groups, review and snoozed folds, workspace names, `orgs`.
- `.claude/rules/cmux.md`: nudge idle-gate, the three automatic sends, events, diff, broadcast, nudge prefs, capabilities.
- `.claude/rules/tickets.md`: `tickets` config and routing, devdone, done-on-merge, failed spawns, ticket inbox.
- `.claude/rules/github.md`: `gh api` host, PR-per-branch, trunk heads, review decision, check suites, stale-branch updates.
- `.claude/rules/spawn.md`: background worktree creation, prompts, Slack source, session cells, `wt-cost`.
- `.claude/rules/teardown.md`: the two destructive primitives.
- `.claude/rules/testing.md`: test layout, suite isolation, test style by layer.

### Shared rules

- Match a workspace to a repo by cwd against that repo's own `worktrees()`. **Never** use a path-prefix test, because a worktree usually lives in a sibling directory.
- An extracted helper takes its input and does not fetch it. A helper that fetches its own input silently un-mocks every caller's test stubs.
- `None` means "couldn't ask". `[]` means "answered with nothing". **Never** collapse them, or a network blip reads as an empty result.
- Fold and snooze membership comes from the render's own record. **Never** re-derive it, because it partitions per chain, not per row.
- Updates are brew's job. **Do not** add a version check, a `u` key, a re-exec, or an `update` subcommand.
- A new `~/.claude` install target needs an inverse in `teardown_claude_integration`, or `cockpit teardown` leaves it behind.

### Keep `docs/state-machine.md` in sync — a stale diagram is worse than none

When you change `match_worktrees`, `_spawn_missing_workspaces`, `nudge_if_idle`, `_track_dev_done`, `_maybe_autoclose`, the `cache.py` cell writers, tick cadence, or the spawn/teardown/nudge/devdone/color rules, update the matching diagram in the same PR.

### Docs have four altitudes — put a fact at exactly one of them

`FEATURES.md` (user), `README.md` (visitor), `docs/config.md` (operator), and `AGENTS.md` + `.claude/rules/` + `docs/state-machine.md` + `specs/` (you: rulebook, control flow, behavior ledger). **A change to user-visible behaviour updates `FEATURES.md` in the same PR.** Nothing fails when it is skipped.

- **Don't restate across altitudes.** Duplicated prose drifts silently.
- `FEATURE_GUIDE_URL` points at `main`. The version bump lands before `tag.yml` pushes the tag, so a pinned URL 404s during the release-PR window. **Do not** pin it to a tag.
- A user-facing doc names capabilities, never `file::symbol`, so it survives renames.

### Inventory is derived every cycle, never stored

Each cycle re-reads `git worktree list` and cmux's workspace list. Only PR payloads are cached (`~/.config/cockpit/cache/<repo>__pr-<N>.json`), because each is a network round-trip. **Never** add a stored identity file.

### Packaged as the `cockpit` console script — invoke by subcommand, never by file path

- **Dispatch:** `cli.py` routes `watch / setup / teardown / statusline / starship / idle-pill / new / close / diff / nudge / status` and `--version`. **Add entry points as `cockpit <sub>` in `cli.py`**, not as file-path invocations. A new subcommand's argparse parser goes in `cli.py::parsers`, which the `doc-cli-drift` pre-commit hook reads to reject docs naming a flag that no longer exists.
- **`teardown`** (`config.teardown_claude_integration`) inverts the `~/.claude` writes of `setup`. Run it *before* `brew uninstall`.
- **Distribution:** a brew formula whose single source of truth is the tap repo `khivi/homebrew-cockpit`. **Do not** vendor it here. There is no plugin, marketplace, or self-update path.
- **Version:** static in `pyproject.toml`, read via `importlib.metadata`. `preflight._warn_cockpit_not_on_path` only warns.
- **Claude footprint:** `cockpit setup` idempotently writes the statusLine command, idle-pill hooks, command templates under `~/.claude/commands/`, and cmux's `sidebar.showPullRequests` (see the `pr` pill section in `.claude/rules/sidebar.md`). Each has an inverse in `teardown_claude_integration`.
- **`_COCKPIT_HOOKS` is exactly six hooks:** `Stop` and `StopFailure` (a turn ended by an API error) → `idle-pill stop`, `PostToolUse` and `PostToolUseFailure` → `idle-pill resume` (clears `blocked=` only), `UserPromptSubmit` → `idle-pill prompt` and `PermissionRequest` → `idle-pill blocked`. Only those have a reader; **do not** add one without a reader. The drop pass in `install_claude_hooks` sweeps every event in the file, since a retired hook sits under an event the template no longer names. An event left with no groups is deleted. `_COCKPIT_HOOK_CMD_RE` still matches `statusline` to clean older installs.
- **`{python}` pin:** starship configs and the statusLine use `{python} -P -m cockpit.cli <sub>`, pinned at setup to `config.stable_python`, which maps a brew `Cellar/<formula>/<version>` interpreter to its unversioned `opt/<formula>` symlink so `brew upgrade` cannot dangle it. **Never run setup from inside a worktree venv**, because it bakes in an ephemeral `.venv/bin/python` that dies on cleanup.
- **`-P` stays.** Both commands run in the shell's or session's cwd, often a PR head, and `-m` would import a planted `cockpit/` package from it. `_repin_text` adds `-P` to an older pin. **Do not** drop it.
- **Pin self-heals:** `cockpit watch` re-pins at startup via `config.repin_interpreter_if_stale`, rewriting only the interpreter prefix and its `-P`.
- **idle-pill hook:** `cockpit/hooks/cmux-idle-pill.sh` ships in the wheel and is `bash`-exec'd, so it needs no exec bit. Its `python3` helpers run with `-I`, because the hook runs in the session cwd, often a PR head.

**Slash commands are user commands, not a plugin.** `cockpit/claude_commands/*.md` wrap `cockpit new/close/broadcast/nudge/diff $ARGUMENTS`. A template documents the CLI and **never** reimplements it. `parse_args` **errors** on a bare `--context`, because an unexpanded flag means the substitution failed. **Do not** teach the CLI to synthesize its own context. Templates install as flat, hyphenated files (`cockpit-new.md` → `/cockpit-new`), since colon-namespacing is plugin-only. hatchling ships only VCS-tracked files, so `git add` a new template.

**Every gesture is a command; cockpit ships no agent skill.** The daemon delivers review notes by sending the literal `DIFF_COMMENTS_NUDGE` string, which a typed command serves. **Do not** add a skill for a gesture the daemon already sends a command for.

### Only the daemon writes the cache; renderers read

`lib/starship.py` field printers are strictly read-only.

- Slow tick (300s), `cycle.py::cycle_all`: full reconcile (gh fetch, base-distance, per-PR JSON, PR flat cells, git-state cells, pills).
- Fast tick (30s), `cockpit.py::_fast_tick`: pidfile re-assert, then a network-free republish of git-state, cost, `session-wait`, `session-answer` and PR cells, plus name and colour reconcile, trailing-fold restore and the `idle=` pill re-assert. The last three write into live cmux and are `dry`-gated. It ends with the diff-comment hand-over and the seed-queue drain, each `dry`-gated through `nudge_if_idle`'s own `dry=`.

A new cell needs a writer in `cache.py` and a call site in a tick. **Never** let a renderer read source state directly.

Cell text is externally authored (PR titles, ticket ids, footer URLs). `cache.py::strip_control` neutralizes it inside `read_text`, because Rich's `Text` strips BEL but not ESC, so a title could inject its own OSC 8 link.

- Keep it in `read_text`, the one seam every flat-cell renderer shares. **Do not** re-implement it per renderer or move it to the writers, which would leave older cells raw.
- Strip whitespace first, then replace control characters one-for-one, never drop them. `_ellipsize` and `_STATUS_SLOT` count codepoints.
- Payload-derived text never passes a flat cell and needs its own call: `_ticket_ids`, the ticket half of `_cell_links`, and anchor text in `diff_comments.py`.

Key every flat cell by worktree path (`cache.py::cwd_cache`) or session id. **Never** key by branch: same-named worktrees in different repos would merge.

- Use the worktree, not repo+branch. Only the path is held by all three renderers (TUI, starship, `restamp_pref`).
- The path travels in the PR payload (`write_pr_cache`'s `cwd`), because `republish_pr_caches_from_disk` has only the JSON. Dedup per worktree.
- A PR with no local worktree writes no cells, but its JSON snapshot is still written.
- `find_pr_payload_for_cwd` prefers the snapshot stamped with this worktree, and falls back to a branch match only among unstamped payloads. A snapshot stamped with another worktree is that worktree's. Callers pass the worktree root, never the shell cwd.
- A stamp is live only while the worktree holds the snapshot's branch. A checkout away leaves it behind with nothing to rewrite it, so both readers match the branch too, and the fast tick hands `republish_pr_caches_from_disk` the branch each listed worktree holds. **Never** trust a `cwd` stamp alone.

### `$COCKPIT_HOME` may be inside a file-sync folder — write pid-scoped, warn on conflicts

- `config.py::_atomic_write_text` puts `os.getpid()` in its temp name. A fixed `<name>.tmp` lets the losing process's content land under the winner's name. **Do not** go back to a fixed suffix. **Do not** re-inline the write at a `config.py` call site. A sibling module owning its own state dir may repeat the pattern, as `seed_queue.enqueue` does. The guard is the literal `os.replace`.
- `preflight._warn_sync_conflicts` only surfaces a conflicted copy, because the process cannot resolve it. Match only `conflicted copy` and `.sync-conflict-`. Other spellings look like ordinary filenames, and a false alarm trains the user to ignore a real warning.

### Machine-local runtime state lives in `$COCKPIT_RUNTIME_DIR`, never `$COCKPIT_HOME`

`config.COCKPIT_RUNTIME_DIR` owns `PID_FILE`, `daemon_signal.STATE_DIR` and `seed_queue.STATE_DIR`. It does not follow `COCKPIT_HOME`. These files key on local cmux refs. Under a synced home, machines would fight over one pidfile, drain each other's close queue and type each other's prompts.

- **Not** `$TMPDIR`: the pidfile is an IPC rendezvous, and `TMPDIR` resolves per launch context.
- **Not** a hostname stamp: `gethostname()` drifts on macOS.
- Name the legacy files, never read or delete them. Reading honours a close from an unknown machine, and another machine may still use them.
- Tests set the env var, not only module attributes, because fixtures reload `lib.config`. Fixtures isolating only `COCKPIT_HOME` do not cover the runtime dir.
- The two `COCKPIT_HOME`-inspecting `preflight` warnings need a hermetic home in tests.

### Config surface has three faces — keep them in sync

`cockpit/lib/config.py` is the authoritative reader. It has two mirrors: `cockpit/config.example.json` (documentation only, never installed) and `docs/config.md`. When you change a config field, update all three in the same PR. `tests/test_config_faces.py` fails on a key `config.py` reads, or a `CONFIG_FIELDS` entry, with no `docs/config.md` row. Prose and the example's coverage stay unchecked. Provider ticket fields also flow through the provider's `CONFIG_FIELDS`.

## Dev setup and common commands

```bash

# One-time after cloning — wires pre-commit hooks for commit + push stages:
./setup.sh

# Run THIS worktree's build against a throwaway sandbox (never `uv run cockpit watch`,
# which shares state with the installed daemon — see below):
./dev.sh

# Run the test suite serially — right for a single test or a small selection:
pytest tests/test_spawn.py::test_linear_key_routes_to_matching_repo_without_repo_flag

# Run the whole suite with -n auto (near-linear parallel speedup).
# `addopts` omits it because worker boot is pure tax on the single-test line above:
pytest -n auto

# Coverage report — `--cov` is not in `addopts` for the same reason.
# `coverage.yml` runs it nightly against a floor:
pytest -n auto --cov --cov-report=term-missing

# Type-check:
mypy cockpit/

# Lint + format via the pinned pre-commit hook, scoped to your files:
pre-commit run ruff ruff-format --files <changed paths>

# Audit the workflows for security issues after touching .github/:
pre-commit run zizmor --all-files
```

**Never** lint or format with `uvx ruff` or a global `ruff`. `uvx` pulls the latest ruff, whose rules drift from the pinned version and rewrite files you never touched. The pinned hook is what CI enforces.

### `./dev.sh` — five isolation axes, and none of them is optional

`uv run cockpit watch` from a worktree is **not** a dev run: it shares all state with the installed daemon. `dev.sh` seeds a `.cockpit-dev/` sandbox. Each axis blocks a different path to real damage:

- **`COCKPIT_HOME`** → `config.json` and the PR cache.
- **`COCKPIT_RUNTIME_DIR`** → `cockpit.pid` and `close-requests/`. It does not follow `COCKPIT_HOME`. If shared, every `cockpit close` in every worktree routes into the dev build and runs the real `teardown`.
- **`TMPDIR`** → the flat cells live under `tempfile.gettempdir()`, not `COCKPIT_HOME`. Isolating only the home leaves the fast tick repainting the user's live footer.
- **`tool: none`** → every cmux write becomes a no-op through the existing gates. Use that validated config value, **not** a dev-only code branch.
- **`--dry`** → `tool: none` does not cover `_maybe_autoclose`, which removes worktrees and runs `git branch -D` through git. `--dry` also gates tracker writes. It covers the reconcile cycle (`ctx.dry`), the fast tick (`state["dry"]`), and the TUI row keys that reach outside (`n`/`f`/`h`/`a`, via `_blocked_by_dry`). It does not gate `c`/`C` (they only enqueue) or `m`/`z` (they touch only `COCKPIT_HOME`). **Do not** narrow the gate back to the cycle.

`dev.sh` forces `--dry` onto every `watch` invocation. **Do not** re-hardcode `dry=False` in `cockpit.py`, and **do not** add a second dev-only suppression path. `--dry` also suppresses cache writes, so snapshot mode copies the real PR JSONs in.

`dev.sh` refuses `cockpit setup` (exit 2), because setup bakes a `.venv/bin/python` that dies on cleanup. It also refuses `new` and `close`, because `tool: none` and `--dry` do not gate git and its config points at the real repos. **Do not** add a subcommand that mutates through git without a refusal beside it.

### `.claude/skills/` is repo-local dev tooling — never an install target

A skill here loads only for people working in this repo. The wheel ships `packages = ["cockpit"]` and `cockpit setup` installs from `cockpit/claude_commands/`, so nothing here is installed and nothing owes a teardown inverse. **Do not** confuse it with cockpit's `~/.claude` footprint.

- A skill wraps a command instead of reimplementing it, like `cockpit-dev` over `./dev.sh`.
- The `description` loads into every session. Keep it under 250 bytes and put the procedure in the body.
- `allowed-tools` is required, with least privilege.
- A skill fits only a judgment nothing else can enforce. A `PreToolUse` hook cannot block an edit to `COVERAGE_FLOOR` in `.github/workflows/coverage.yml`, so `coverage-audit` covers it. **Do not** put a rule here that a hook, a test, or this file would hold better.

### `.github/workflows/tag.yml`'s checkout must keep its credentials

`tag.yml` is exempt from zizmor's `artipacked` rule. Its checkout credentials authenticate the `git push origin "v$v"` that fires `release.yml` and `publish.yml`. Adding `persist-credentials: false` breaks every release silently, and zizmor accepts the change. **Do not** "fix" it.

## Release versioning

Release mechanics live in `docs/releasing.md`. Read it before touching any release workflow or `release-please-config.json`.

- **Never** hand-edit `CHANGELOG.md`. release-please owns it.
- **Never** remove `skip-github-release`, `skip-labeling` or the `chore(main): release` guard from `release-please.yml`. Each removal breaks releases silently.
- **Never** remove `create-branch: false` from `release.yml`. The tap's `main` is protected, so the formula update would never land.
- **Never** edit `publish.yml` to fix a PyPI `invalid-publisher` failure. The fix is on the PyPI side.

## Commit / PR-title convention

We squash-merge, so the PR title becomes the commit subject on `main`. Use [Conventional Commits](https://www.conventionalcommits.org/): `feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert`. `pr-title.yml` enforces it as the required `lint-pr-title` check. Local WIP messages are unconstrained.

Branch protection plus a repository ruleset guard `main`, so a plain `gh pr merge` fails even when green. The ruleset requires approving and code-owner review. A solo author cannot approve, so merge with `gh pr merge <N> --squash --admin`. Check the ruleset with `gh api repos/khivi/cockpit/rulesets`.

## Invariant coverage — `specs/` is the ledger, and every bullet must be claimed

`specs/*.md` is the human-owned behavior spec: `- [<id>~<rev>] <what the system does>`, one bullet per invariant. This file holds the rule and its **Never**; the bullet holds the behavior. A test claims a bullet with `@pytest.mark.covers("<id>~<rev>")`. `rg 'covers\(' tests/` maps test to id.

`tests/test_invariant_coverage.py` fails on a marker naming an unknown id and on an unwaived bullet no test claims. Editing the spec is how you demand a test. Bullets flow spec to test, never the other way.

- A plan for a behaviour change lists the bullets it adds or bumps (`<id>~<rev>`), what is out of scope, and the open questions. Write it before any code, so the design review judges the promises, not the diff.
- Bump `~<rev>` only when a bullet's claim changes. That fails every test still claiming the old revision until you re-check it and bump its marker.
- `(untested: <reason>)` waives a bullet nothing runnable can assert. Waivers count against `WAIVED_COUNT`, so adding one is a deliberate edit there. A test claiming a waived bullet fails.
- A claim proves a guard exists, not that it is strong. The `spec-audit` skill is the advisory check. It proposes, never edits, and never gates a merge.
- **Do not** generate the spec from the markers. That would review nothing.

`docs/specs.md` covers the procedure.

## Sync

AGENTS.md is canonical for the core. Subsystem rules live in `.claude/rules/*.md`. `CLAUDE.md` imports AGENTS.md and `.github/copilot-instructions.md` symlinks to it. Edit the file that holds the rule.
