# Privacy & Internal References

This is a public repository. **Never** include any of these in commits, PRs, code comments, or documentation:

- Internal ticket IDs (Linear `ENG-123`, Jira `PROJ-456`)
- Internal GitHub PR/issue URLs from private repos
- Real names of teammates (use roles: "the reviewer", "the on-call engineer")
- Internal Slack channels, wiki URLs, tool links, hostnames, service names, infra identifiers
- Customer names or company-specific identifiers

In commits and PRs, say what changed and why, not which ticket tracks it; reference public GitHub issues only. If the context needs an internal ticket, summarize the requirement. Before you commit, scan for what gitleaks cannot catch: your team's ticket prefixes, and `@firstname` references that are not GitHub handles.

## Worktree discipline

Use a dedicated git worktree for every code change. **Never** commit directly to `main`/`master` in the primary checkout. **Never** edit in place on a feature branch without a sibling worktree. cockpit derives per-branch state from `git worktree list`, so an unisolated branch is misattributed.

Before any Edit or Write, run `git branch --show-current` and `git worktree list`. If HEAD is `main`/`master` or the tree is the primary checkout (first entry), spawn a worktree with `cockpit new` first. If HEAD is already a non-main branch in a sibling worktree, proceed and do **not** spawn another.

## Architecture notes

Each `###` is one invariant: the rule and its enforcing `file::symbol`. Obey the **Never** / **Do not** lines. `docs/state-machine.md` holds the control-flow half as Mermaid diagrams.

Subsystem rules live in `.claude/rules/`. Claude Code loads each file when a session touches a file its `paths` frontmatter matches. Other agents: open the file for the area you change.

- `.claude/rules/tui.md`: the `cockpit watch` TUI, row keys, header, brief.
- `.claude/rules/sidebar.md`: the `pr` pill, stacked-PR groups, review and snoozed folds, workspace names.
- `.claude/rules/cmux.md`: nudge idle-gate, delivery through the mod's queue, the two automatic sends, events, diff, broadcast, nudge prefs, capabilities.
- `.claude/rules/tickets.md`: `tickets` config and routing, devdone, done-on-merge, failed spawns, ticket inbox.
- `.claude/rules/tickets-ui.md`: the ticket inbox screen, its repo picker and the `c` check.
- `.claude/rules/github.md`: `gh api` host, PR-per-branch, check suites, stale-branch updates.
- `.claude/rules/gh-pr.md`: trunk-headed PR branches, the `reviewDecision` fallback.
- `.claude/rules/spawn.md`: background worktree creation.
- `.claude/rules/prompts.md`: prompt templates, the Slack source, session-scoped cells, `wt-cost`.
- `.claude/rules/config.md`: the cockpit mod's pills and settings entry, the `orgs` defaults layer.
- `.claude/rules/teardown.md`: the two destructive primitives.
- `.claude/rules/testing.md`: test layout, suite isolation, test style by layer.

### Shared rules

- Match a workspace to a repo by cwd against that repo's own `worktrees()`. **Never** use a path-prefix test, because a worktree usually lives in a sibling directory.
- An extracted helper takes its input and does not fetch it, or it silently un-mocks every caller's test stubs.
- `None` means "couldn't ask". `[]` means "answered with nothing". **Never** collapse them, or a network blip reads as an empty result.
- Fold and snooze membership comes from the render's own record. **Never** re-derive it, because it partitions per chain, not per row.
- Updates are brew's job. **Do not** add a version check, a `u` key, a re-exec, or an `update` subcommand.
- A new `~/.claude` install target needs an inverse in `teardown_claude_integration`, or `cockpit teardown` leaves it behind.
- Package layering is declared in `pyproject.toml` `[tool.importlinter]` and gated by the `import-linter` hook. A new command module joins both command-module lists there. **Never** loosen a contract because it fired: fix the import.

### Keep `docs/state-machine.md` in sync — a stale diagram is worse than none

When you change `match_worktrees`, `_spawn_missing_workspaces`, `nudge_if_idle`, `_track_dev_done`, `_maybe_autoclose`, the `cache.py` cell writers, tick cadence, or the spawn/teardown/nudge/devdone/color rules, update the matching diagram in the same PR.

### Docs have four altitudes — put a fact at exactly one of them

`FEATURES.md` (user), `README.md` (visitor), `docs/config.md` (operator), and `AGENTS.md` + `.claude/rules/` + `docs/state-machine.md` + `specs/` (you: rulebook, control flow, behavior ledger). **A change to user-visible behaviour updates `FEATURES.md` in the same PR.** Nothing fails when it is skipped. **Don't restate across altitudes**: duplicated prose drifts silently. A user-facing doc names capabilities, never `file::symbol`. `FEATURE_GUIDE_URL` points at `main`: **do not** pin it to a tag, or it 404s during the release-PR window.

### Inventory is derived every cycle, never stored

Each cycle re-reads `git worktree list` and cmux's workspace list. Only PR payloads are cached, because each is a network round-trip. **Never** add a stored identity file.

### Packaged as the `cockpit` console script — invoke by subcommand, never by file path

- **Add entry points as `cockpit <sub>` in `cli.py`**, never as file-path invocations. A new argparse parser goes in `cli.py::parsers`, which the `doc-cli-drift` pre-commit hook reads to reject docs naming a flag that no longer exists.
- **`teardown`** (`config.teardown_claude_integration`) inverts `setup`'s `~/.claude` writes. Run it *before* `brew uninstall`.
- **Claude footprint:** `setup` idempotently writes the mod entry (two `env` keys in `~/.claude/settings.json`) and cmux's `sidebar.showPullRequests`, each inverted by `teardown_claude_integration`. It first removes a pre-mod install (`migrate_claude_integration`).
- **Distribution** is a brew formula whose source of truth is the tap repo `khivi/homebrew-cockpit`. **Do not** vendor it here. There is no marketplace and no self-update path: one mod, loaded by path from the installed package (`config.mod_dir`). The version is static in `pyproject.toml`, and `preflight._warn_cockpit_not_on_path` only warns.
- **The mod is the only Claude-side code** (`cockpit/mod/`). It draws the footer band, owns the `idle=`/`blocked=` pills, submits queued deliveries and registers the slash commands. Each hook shells out to `cockpit mod <verb>`, so the logic stays in Python. **Do not** add a settings.json hook or statusLine beside it. hatchling ships only VCS-tracked files, so `git add` a new mod file.
- **`{python}` pin:** the mod's `COCKPIT_ARGV` uses `{python} -P -m cockpit.cli <sub>`, pinned at setup to `config.stable_python`, which maps a brew `Cellar/<formula>/<version>` interpreter to its unversioned `opt/<formula>` symlink so `brew upgrade` cannot dangle it. **Never run setup from inside a worktree venv**: it bakes in an ephemeral `.venv/bin/python`. `watch` re-pins `COCKPIT_ARGV` through `migrate_claude_integration`.
- **`-P` stays**, because it runs in the session cwd, often a PR head, and `-m` would import a planted `cockpit/` package from it. **Do not** drop it.
- **Slash commands are mod commands** (`$.command.register`), and each runs its `cockpit <sub>` with the typed words as argv, never through a shell. A bare `--context` becomes a prompt that asks the session to write the context and re-run, because only the session holds it. `parse_args` still **errors** on a bare `--context`: **do not** teach the CLI to synthesize its own context.
- **Cockpit ships no agent skill.** **Do not** add one for a gesture the daemon already sends a command for: it delivers review notes by sending the literal `DIFF_COMMENTS_NUDGE`, which a typed command serves.

### Only the daemon writes the cache; renderers read

`lib/footer.py` field printers are strictly read-only. The slow tick (300s, `cycle.py::cycle_all`) is the full reconcile. The fast tick (30s, `cockpit.py::_fast_tick`) is network-free, and its cmux writes are `dry`-gated. A new cell needs a writer in `cache.py` and a call site in a tick. **Never** let a renderer read source state directly.

Cell text is externally authored. `cache.py::strip_control` neutralizes it inside `read_text`, because Rich's `Text` strips BEL but not ESC, so a title could inject its own OSC 8 link.

- Keep it in `read_text`, the one seam every renderer shares. **Do not** re-implement it per renderer or move it to the writers, which would leave older cells raw.
- Strip whitespace first, then replace control characters one-for-one, never drop them, because `_ellipsize` and `_STATUS_SLOT` count codepoints.
- Payload-derived text never passes a flat cell and needs its own call: `_ticket_ids`, the ticket half of `_cell_links`, and anchor text in `diff_comments.py`.

Key every flat cell by worktree path (`cache.py::cwd_cache`) or session id. **Never** key by branch: same-named worktrees in different repos would merge.

- Use the worktree, not repo+branch: only the path is held by all three renderers (TUI, mod footer, `restamp_pref`).
- The path travels in the PR payload (`write_pr_cache`'s `cwd`), because `republish_pr_caches_from_disk` has only the JSON. Dedup per worktree.
- A PR with no local worktree writes no cells, but its JSON snapshot is still written.
- `find_pr_payload_for_cwd` prefers the snapshot stamped with this worktree and falls back to a branch match only among unstamped payloads. A snapshot stamped with another worktree is that worktree's. Callers pass the worktree root, never the shell cwd.
- A stamp is live only while the worktree holds the snapshot's branch, because a checkout away leaves it behind. Both readers match the branch too, and the fast tick hands `republish_pr_caches_from_disk` the branch each worktree holds. **Never** trust a `cwd` stamp alone.

### `$COCKPIT_HOME` may be inside a file-sync folder — write pid-scoped, warn on conflicts

- `config.py::_atomic_write_text` puts `os.getpid()` in its temp name, because a fixed `<name>.tmp` lets the losing process's content land under the winner's name. **Do not** go back to a fixed suffix or re-inline the write at a `config.py` call site. A sibling module with its own state dir may repeat the pattern, as `deliver.enqueue` does.
- `preflight._warn_sync_conflicts` only surfaces a conflicted copy. Match only `conflicted copy` and `.sync-conflict-`, because other spellings look like ordinary filenames and a false alarm trains the user to ignore a real warning.

### Machine-local runtime state lives in `$COCKPIT_RUNTIME_DIR`, never `$COCKPIT_HOME`

`config.COCKPIT_RUNTIME_DIR` owns `PID_FILE`, `daemon_signal.STATE_DIR` and `deliver.STATE_DIR`. It does not follow `COCKPIT_HOME`. These files key on local cmux refs, so under a synced home machines would fight over one pidfile, drain each other's close queue and type each other's prompts.

- **Not** `$TMPDIR` (the pidfile is an IPC rendezvous and `TMPDIR` resolves per launch context) or a hostname stamp (`gethostname()` drifts on macOS).
- Name the legacy files, never read or delete them: reading honours a close from an unknown machine, and another machine may still use them.
- Tests set the env var, not only module attributes, because fixtures reload `lib.config`, and fixtures isolating only `COCKPIT_HOME` do not cover the runtime dir. The two `COCKPIT_HOME`-inspecting `preflight` warnings need a hermetic home.

### Config surface has three faces — keep them in sync

`cockpit/lib/config.py` is the authoritative reader. Its mirrors are `cockpit/config.example.json` (documentation only, never installed) and `docs/config.md`. Provider ticket fields also flow through the provider's `CONFIG_FIELDS`. Update all three in the same PR. `tests/test_config_faces.py` fails on a key `config.py` reads, or a `CONFIG_FIELDS` entry, with no `docs/config.md` row. Prose and the example's coverage stay unchecked.

## Dev setup and common commands

```bash
./setup.sh                    # once after cloning: wires pre-commit hooks
./dev.sh                      # this worktree's build in a throwaway sandbox (never `uv run cockpit watch`)
pytest tests/test_spawn.py::test_linear_key_routes_to_matching_repo_without_repo_flag   # serial, a small selection
pytest -n auto                # whole suite; addopts omits -n because worker boot taxes a single test
pytest -n auto --cov --cov-report=term-missing   # coverage; coverage.yml runs it nightly
mypy cockpit/
uv run lint-imports           # layering contracts in pyproject.toml
pre-commit run ruff ruff-format --files <changed paths>
pre-commit run zizmor --all-files   # after touching .github/
```

**Never** lint or format with `uvx ruff` or a global `ruff`: its rules drift from the pinned version and rewrite files you never touched. The pinned hook is what CI enforces.

An agent that drives a nanolize review of this repo passes the arguments in `.nanolize/review.json` and runs its post-delivery checks on the delivered candidate.

### `./dev.sh` — five isolation axes, and none of them is optional

`uv run cockpit watch` shares all state with the installed daemon. `dev.sh` seeds a `.cockpit-dev/` sandbox, and each axis blocks a different path to real damage:

- **`COCKPIT_HOME`** → `config.json` and the PR cache.
- **`COCKPIT_RUNTIME_DIR`** → `cockpit.pid` and `close-requests/`. It does not follow `COCKPIT_HOME`. If shared, every `cockpit close` routes into the dev build and runs the real `teardown`.
- **`TMPDIR`** → flat cells live under `tempfile.gettempdir()`, so isolating only the home leaves the fast tick repainting the live footer.
- **`tool: none`** → every cmux write becomes a no-op through the existing gates. **Not** a dev-only code branch.
- **`--dry`** → also suppresses cache writes, so snapshot mode copies the real PR JSONs in. It covers what `tool: none` misses: `_maybe_autoclose` (removes worktrees, `git branch -D`) and tracker writes. It gates the reconcile cycle (`ctx.dry`), the fast tick (`state["dry"]`) and the TUI row keys that reach outside (`n`/`f`/`h`/`a`, via `_blocked_by_dry`), not `c`/`C` (they only enqueue) or `m`/`z` (they touch only `COCKPIT_HOME`). **Do not** narrow it back to the cycle.

`dev.sh` forces `--dry` onto every `watch`. **Do not** re-hardcode `dry=False` in `cockpit.py` or add a second dev-only suppression path. It refuses `setup` (bakes a dying `.venv/bin/python`), `new` and `close` (`tool: none` and `--dry` do not gate git, and its config points at real repos). **Do not** add a subcommand that mutates through git without a refusal beside it. The one exception is `--claude`: its `/cockpit-new` and `/cockpit-close` run real git on purpose, to try the new code, and it warns on launch.

### `.claude/skills/` is repo-local dev tooling — never an install target

Nothing in `.claude/skills/` ships in the wheel (`packages = ["cockpit"]`) or owes a teardown inverse, so do not confuse it with cockpit's `~/.claude` footprint. A skill wraps a command instead of reimplementing it. Keep its `description` under 250 bytes (it loads into every session, so put the procedure in the body) and set `allowed-tools` to least privilege. A skill fits only a judgment nothing else can enforce (`coverage-audit` guards `COVERAGE_FLOOR`, which no hook can). **Do not** put a rule here that a hook, a test, or this file would hold better.

### `.github/workflows/tag.yml`'s checkout must keep its credentials

`tag.yml` is exempt from zizmor's `artipacked` rule: its checkout credentials authenticate the `git push origin "v$v"` that fires `release.yml` and `publish.yml`. Adding `persist-credentials: false` breaks every release silently, and zizmor accepts it. **Do not** "fix" it.

## Release versioning

Release mechanics live in `docs/releasing.md`. Read it before touching any release workflow or `release-please-config.json`.

- **Never** hand-edit `CHANGELOG.md`: release-please owns it.
- **Never** remove `skip-github-release`, `skip-labeling` or the `chore(main): release` guard from `release-please.yml`, or `create-branch: false` from `release.yml` (the tap's `main` is protected): releases break silently.
- **Never** edit `publish.yml` to fix a PyPI `invalid-publisher` failure. The fix is on the PyPI side.

## Commit / PR-title convention

We squash-merge, so the PR title becomes the commit subject on `main`. Use [Conventional Commits](https://www.conventionalcommits.org/): `feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert`. `pr-title.yml` enforces it as the required `lint-pr-title` check. Local WIP messages are unconstrained.

Branch protection plus a repository ruleset guard `main`, so a plain `gh pr merge` fails even when green. The ruleset requires approving and code-owner review (`gh api repos/khivi/cockpit/rulesets`). A solo author cannot approve, so merge with `gh pr merge <N> --squash --admin`.

## Invariant coverage — `specs/` is the ledger, and every bullet must be claimed

`specs/*.md` is the human-owned behavior spec: `- [<id>~<rev>] <what the system does>`. This file holds the rule and its **Never**; the bullet holds the behavior. A test claims a bullet with `@pytest.mark.covers("<id>~<rev>")`. `tests/test_invariant_coverage.py` fails on an unknown id and on an unwaived bullet no test claims. Bullets flow spec to test, never the other way. Editing the spec is how you demand a test; `rg 'covers\(' tests/` maps test to id.

- A plan for a behaviour change lists the bullets it adds or bumps (`<id>~<rev>`), what is out of scope, and the open questions, before any code, so the design review judges the promises, not the diff.
- Bump `~<rev>` only when a bullet's claim changes: every test still claiming the old revision fails until re-checked.
- **Never** add or reword a bullet to describe a test you just wrote. A bullet written from a test inherits the test's blind spots, and the gate then proves nothing. If a test asserts something no bullet says, stop and propose the bullet to the user.
- **A test written for a spec id is written blind.** That task gets the bullet text and the public signatures it names, and nothing else. It does **not** read function bodies or existing tests, because a test that shares the implementation's assumptions cannot catch them. Writing the test and making it pass are separate agent runs: the first commits a red test, the second gets that test and may not edit it.
- `(untested: <reason>)` waives a bullet nothing runnable can assert. Adding one is a deliberate edit to `WAIVED_PER_FILE`, which pins the count per spec file. A test claiming a waived bullet fails.
- A test that claims no bullet is an orphan. `ORPHAN_COUNT` pins the orphans and only falls: tag or delete one, then lower it. **Never** raise it for a new test. **Do not** exempt a directory.
- A claim proves a guard exists, not that it is strong. `spec-audit` is the advisory check: it proposes, never edits, and never gates a merge.
- **Do not** generate the spec from the markers, because that reviews nothing.

`docs/specs.md` covers the procedure.

## Sync

AGENTS.md is canonical for the core. Subsystem rules live in `.claude/rules/*.md`. `CLAUDE.md` imports AGENTS.md and `.github/copilot-instructions.md` symlinks to it. Edit the file that holds the rule.
