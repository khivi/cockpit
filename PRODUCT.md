# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Static HTML/CSS in `site/`, no build step, published by Netlify (`netlify.toml`, `docs/site-publishing.md`).

## Users

Primary: developers already running several Claude Code sessions at once, one per git
worktree, who lose track of which session needs them, which PR went red, and which
worktree is dirty.

Secondary: engineers on a team who also juggle coworker PR reviews, tickets (Linear, Jira,
GitHub Issues, Trello) and Slack threads alongside their own changes.

## Product Purpose

Cockpit is a terminal dashboard (`cockpit watch`) with one row per change. Each row joins
the git worktree, the Claude session running in it, the GitHub PR and the ticket, live.
Success: you run five to ten parallel sessions without being the clerk who tracks them.

## Positioning

It coordinates context, not agents. It does not plan, split or assign work. It tells you
whose turn it is, starts a briefed session from one argument, and nudges an idle session
when its PR needs a fix. Every row is re-derived each cycle from git, GitHub and the
terminal backend, so nothing is stored and nothing drifts.

## Operating Context

macOS with cmux (Linux with limux), `gh` authenticated, Claude Code, git ≥ 2.30. Installed
with Homebrew (`brew tap khivi/cockpit`, `brew install cockpit`) or PyPI (`cmux-cockpit`),
then `cockpit setup`.

## Capabilities and Constraints

- One row per change across every repo, sorted by whose turn it is.
- `cockpit new <branch | #PR | ticket | Slack link | failed CI run>` cuts the worktree,
  opens a terminal and briefs the agent.
- The nudge: on red CI, open review threads or a conflict, an idle session is told what to
  fix. Never mid-turn, never at a permission prompt, only your own PRs, only reviewers who
  can push. `m` mutes, `z` snoozes.
- Broadcast: one line (e.g. `/compact`) to every idle session.
- Review agent per coworker PR, dry-run, never posted without you.
- Closing refuses to lose work; merged PRs clean themselves up.
- Statusline inside each Claude session.
- Limits (state them honestly): review is still on you; 5-10 live rows is realistic; no
  history; a nudged agent may take shortcuts; you bring the terminal; no auto-post,
  auto-merge, or self-update; no telemetry.
- MIT license.

## Brand Commitments

Name: Cockpit (command `cockpit`). Voice: plain, direct, honest about trade-offs, no hype.

## Evidence on Hand

`docs/cockpit-tui.png` (2000x1450 TUI screenshot). README and FEATURES.md copy and terminal
snippets. No testimonials, star counts, user numbers or benchmarks: do not fabricate any.

## Product Principles

- The developer decides; cockpit does the bookkeeping.
- Never speak over a working session or post on your behalf.
- Derived, never stored: what the row shows is true now.
- Honest limits are part of the pitch.
