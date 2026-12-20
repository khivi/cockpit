---
paths:
  - "tests/**"
  - "conftest.py"
---

# Test rules

## Test layout

New modules get their own `test_<name>.py`. Do not append tests for a new source file to an unrelated module. Shell hooks under `cockpit/hooks/` live as `tests/test_<hook>.py` with no Python source mirror.

## The suite cannot reach the live machine — `tests/conftest.py`, and it is not per-test

`cmux create` and `cmux send` act on the live sidebar and cannot be redirected. `_no_live_backend` + `_isolate_cockpit_home` block them, and `tests/test_suite_isolation.py` pins the property.

- **An extracted helper takes its input; it does not fetch it** (see Shared rules). Patching a name in one module never rebinds another's copy, so a helper that fetches its own input goes live under tests. `refs_at`, `skip_summary` and `git.repo_worktree_paths` are pure for this reason. **Do not** make one call `workspace_cwds()` or `worktrees()`.
- Three layers block the backend: `subprocess.Popen`, `shutil.which` for cmux/limux, and `config._atomic_write_text` (raises inside the real `$COCKPIT_HOME`).
- The guard fails loud, never inert: `cmux(..., check=False)` returns `""` on a missing binary, which hides the leak.
- It keys on where the executable resolves, not its name. A test may build its own fake `cmux` under `tmp_path` (as `tests/lib/test_events.py` does).
- `@pytest.mark.real_backend` is the only opt-out, used by `tests/e2e/`. **Append** it (`pytestmark = [pytestmark, ...]`), because a second `pytestmark =` replaces the first.

## Test style by layer

- **Leaf modules** (`cockpit/lib/*` wrapping `git`, `gh`, `cmux`, `subprocess.run`) test against the real tool on `tmp_path`. Stubbing the command tests the stub.
- **Orchestrators** mock collaborators to assert ordering and gating; **CLI entry-points** mock at the orchestrator boundary.
- **TUI** (`tests/tui/*`) drive the app via `App.run_test()`/Pilot with the ticks and `load_config` injected.
- **End-to-end** (`tests/e2e/*`) run real binaries, for cross-layer behaviour only.
- **A gate that stands in for a third party's readiness must verify the outcome, not trust the proxy.** A `cmux` stub only re-asserts the belief it was written from. **Do not** add a call site that infers a third party's readiness from a signal it emits about itself and then acts irreversibly. Confirm the effect, and report when it cannot be confirmed.
- `tests/e2e/test_followup_delivery.py` mutates live state, so it needs `COCKPIT_E2E_LIVE_DELIVERY=1` on top of `real_backend` and cannot ride `pytest -n auto`. **Do not** promote it to a regression test for the readiness race, and **do not** read a green run as proof the race is handled.
- `tests/e2e/test_bg_tasks_live.py` opts in the same way with `COCKPIT_E2E_LIVE_IDLE=1`. Run it after a cmux upgrade.
- Repo-wide invariant tests (`tests/e2e/test_cmux_surface.py`, `tests/test_comment_references.py`) assert facts about the tree; the latter checks that every `backticked` symbol and path resolves, in code comments, `AGENTS.md` and `.claude/rules/`. Leave a retired name unbackticked. **Do not** park a stale reference in their allowlists.
