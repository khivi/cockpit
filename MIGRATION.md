# Migrating

## To the cockpit mod

The footer, the idle pills, the slash commands and delivery to sessions now come from one Claude Code mod that ships inside the cockpit package. It needs Claude Code 2.1.352 or newer; `cockpit watch` warns when yours is older.

**What changes for you:**

- `cockpit setup` writes one entry in `~/.claude/settings.json`: an `env` block that adds the mod's directory to `CLAUDE_CODE_PLUGIN_DIRS` and sets `COCKPIT_ARGV`. It no longer writes a statusLine, hooks or `~/.claude/commands/` files.
- The first `cockpit setup`, or the first `cockpit watch` after the upgrade, removes what the old setup wrote: cockpit's hooks, its statusLine and its six command files. Your own hooks, statusLine and commands stay. `settings.json` is backed up first.
- cship and starship are no longer needed. `use_cship` is ignored, and cockpit warns until you remove it. `~/.config/cship.toml` is unused; delete it if nothing else reads it. A `starship.toml` that calls `cockpit starship <field>` now prints nothing. Cockpit warns at startup while either file still names it, and never edits them.
- The footer is a band below the prompt, not Claude Code's statusLine. If you had your own statusLine, it is untouched and both show.
- On cmux, cockpit no longer types into sessions. It queues each line, and the session takes it when it is free. Toasts and `cockpit broadcast` say "queued for" instead of "sent to". `cockpit status` lists what is still queued.
- `/cockpit-seed` is gone: a seeded prompt now arrives whole.

Restart running Claude sessions after the upgrade so they load the mod. Until then they show no footer and keep no pills, because the old statusLine and hook commands now do nothing.

`cockpit teardown` removes the mod entry and leaves the rest of `settings.json` alone.

## From the plugin to Homebrew

Cockpit used to ship as a Claude Code plugin + uv-tool that self-updated in place. It's now a Homebrew formula updated with `brew upgrade`. Its Claude Code footprint is whatever `cockpit setup` writes: the statusLine + idle/stop hooks in `~/.claude/settings.json`, and `/cockpit-new` + `/cockpit-close` + `/cockpit-broadcast` + `/cockpit-diff` in `~/.claude/commands/` (hyphenated — colon-namespacing like `/cockpit:new` is plugin-only). `/cockpit:review` is replaced by the built-in `/review`.

Do this once. **Remove the old plugin *before* installing the new one** — otherwise the plugin's hooks and the new `settings.json` hooks both fire (doubled statusline / idle-pill).

> **Linux prerequisite:** Homebrew runs on Linux (Linuxbrew), but it isn't there by default. If `brew` isn't already on your PATH, [install Homebrew](https://brew.sh) first, then add it to your PATH by running the `brew shellenv` line the installer prints under "Next steps" (append it to your `~/.zshrc` or `~/.bashrc`) and open a new shell — before step 2.

### 1. Remove the old install

First **stop the running daemon** so it releases its pidfile: `uv tool uninstall` deletes the binary, but a live `cockpit watch` keeps running on the now-deleted interpreter and still holds the pidfile. Press `q` in its TUI, or:

```bash
kill "$(cat ~/.config/cockpit/cockpit.pid)"   # clean SIGTERM exit
```

Then, in a Claude Code session (or the `claude` CLI):

```text
/plugin                                   # uninstall "cockpit"
claude plugin marketplace remove <name>   # if you added one just for cockpit
```

Then the uv-tool:

```bash
uv tool uninstall cockpit
```

### 2. Install via Homebrew

```bash
brew tap khivi/cockpit
brew trust khivi/cockpit   # recent Homebrew refuses to load a formula from an untrusted third-party tap
brew install cockpit
cockpit setup              # loads the cockpit mod into Claude Code
```

Restart your Claude Code sessions so the mod loads, then `cockpit watch`. Confirm you're on the Homebrew build and not a leftover uv shim:

```bash
which cockpit      # → …/linuxbrew/bin/cockpit  (or /opt/homebrew/bin on macOS)
cockpit --version
```

`cockpit setup` is idempotent, and backs up `settings.json` before writing.

### What's preserved

Your `~/.config/cockpit/config.json`, worktrees, branches, and cmux/limux workspaces are untouched — this swaps how cockpit is *installed*, not the state it manages. The only removed config key is `check_update` (a leftover value is ignored).

### Updating

`brew upgrade cockpit`. No `u` key, no `cockpit update` — new tagged releases land in the tap (`khivi/homebrew-cockpit`) automatically.

### Uninstalling

Run `cockpit teardown` **before** `brew uninstall cockpit`. Brew removes only the Cellar files, so without teardown `CLAUDE_CODE_PLUGIN_DIRS` keeps pointing at a missing mod.
