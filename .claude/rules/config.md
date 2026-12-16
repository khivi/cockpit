---
paths:
  - "cockpit/lib/config.py"
  - "cockpit/hooks/**"
  - "cockpit/claude_commands/**"
---

# Config-loader and Claude-hook rules

## `idle-pill` hooks

`_COCKPIT_HOOKS` (`config.py`) is exactly six: `Stop` and `StopFailure` (a turn ended by an API error) → `idle-pill stop`; `PostToolUse` and `PostToolUseFailure` → `idle-pill resume` (clears `blocked=` only); `UserPromptSubmit` → `idle-pill prompt`; `PermissionRequest` → `idle-pill blocked`. The drop pass deletes an event left with no groups. `_COCKPIT_HOOK_CMD_RE` still matches `statusline` to clean older installs.

## `orgs` is a load-time defaults layer; nothing below `load_config` knows orgs exist

`config.py::apply_org_defaults` merges an org block into each member inside `load_config()`. **Do not** add an org-aware reader, an `org_*` field, or a `repo_org(...)` helper.

- One level deep, repo wins; a block unions per field. **Do not** make it recursive or a whole-block override. Rebuild each block into a fresh dict, never alias it.
- **Do not** persist it or add a writer that serializes `load_config()`'s dict.
- Validate effective values: `_validate_orgs` first (an undefined org hard-fails), then the merge.
- Orgs affect TUI ordering only: no org header row, no cross-repo workspace-group, no park-the-whole-org key.
