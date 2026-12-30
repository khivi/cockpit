---
paths:
  - "cockpit/lib/config.py"
  - "cockpit/mod_cmd.py"
  - "cockpit/mod/**"
---

# Config-loader and Claude-mod rules

## The cockpit mod's pills and its one settings entry

The mod (`cockpit/mod/hooks/register.tsx`) owns the `idle=` and `blocked=` pills through `cockpit mod state` and `cockpit mod stop`. `session.state` busy clears both; `classic.PermissionRequest` sets `blocked=`; `classic.Stop` clears `blocked=` and always sets `idle=` (a cron or background subagent never holds it, so a parked session stays nudgeable). **Do not** add a settings.json hook for a pill: the mod is the only writer.

- The mod holds no cockpit logic. Each listener runs `$COCKPIT_ARGV mod <verb>` with an argv list, never a shell string.
- `install_mod` writes exactly two `env` keys: `CLAUDE_CODE_PLUGIN_DIRS` gains `mod_dir()`, and `COCKPIT_ARGV` holds the pinned `-P` argv. A malformed file or a non-string value is left byte-identical. `uninstall_mod` is its inverse.
- `migrate_claude_integration` removes a pre-mod install (command files, then hooks, then statusLine) before writing the mod entry. `_COCKPIT_HOOK_CMD_RE` matches only the old `cockpit statusline` and `cockpit idle-pill` commands, so a user's own hooks survive. `watch` runs it only when `claude_integration_present`.
- `cockpit statusline`, `idle-pill` and `seed` stay as no-op shims (`cli._RETIRED_SHIMS`) for a session started before the upgrade. **Do not** give them behaviour back.
- A loaded mod survives a `brew upgrade`: swapping the path it loaded from does not reload it. A running session keeps the old module until `/reload-plugins` or a restart.
- Mods do not load under `--safe-mode`, `disableAllHooks`, `allowManagedModsOnly` or Desktop over WSL/SSH. Those sessions get no footer, pills or delivery. Cockpit cannot detect this, so preflight checks only the Claude Code version floor.

## `orgs` is a load-time defaults layer; nothing below `load_config` knows orgs exist

`config.py::apply_org_defaults` merges an org block into each member inside `load_config()`. **Do not** add an org-aware reader, an `org_*` field, or a `repo_org(...)` helper.

- One level deep, repo wins; a block unions per field. **Do not** make it recursive or a whole-block override. Rebuild each block into a fresh dict, never alias it.
- **Do not** persist it or add a writer that serializes `load_config()`'s dict.
- Validate effective values: `_validate_orgs` first (an undefined org hard-fails), then the merge.
- Orgs affect TUI ordering only: no org header row, no cross-repo workspace-group, no park-the-whole-org key.
