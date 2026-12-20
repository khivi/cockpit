#!/bin/bash
# Claude Code hook -> cmux pills. stop|prompt|resume|blocked. Must print nothing:
# PermissionRequest reads stdout as a decision.
#   idle=idle        parked at the prompt; only the key's presence is read (cmux wants a non-empty value)
#   blocked=<why>    a permission/question/plan dialog is up; Esc/deny leaves it till the next prompt
# Wiring (_COCKPIT_HOOKS):  Stop, StopFailure -> stop   UserPromptSubmit -> prompt
#                           PostToolUse(+Failure) -> resume   PermissionRequest -> blocked
# idle= is set at Stop, not PreToolUse: withholding it on a Stop that armed a /loop wakeup is the
# only /loop suppression, and no event fires when the model decides not to reschedule.
set -eu

[ -z "${CMUX_WORKSPACE_ID:-}" ] && exit 0

# Skip a closed/recreated workspace. --json is required: the plain listing has refs, not UUIDs.
# Quotes in the pattern stop an id matching as a substring; a failed listing fails open.
if live=$(command cmux workspace list --json 2>/dev/null); then
  case "$live" in
    *"\"$CMUX_WORKSPACE_ID\""*) ;;
    *) exit 0 ;;
  esac
fi

# Mirrors config.py's COCKPIT_HOME default.
LOG="${COCKPIT_HOME:-$HOME/.config/cockpit}/cmux-idle-pill.err"
LOCKDIR="$LOG.lock.d"
mkdir -p "$(dirname "$LOG")" 2>/dev/null || exit 0

# Size-bounded log rotate; mkdir is the atomic lock (flock is not portable to macOS).
if [ -d "$LOCKDIR" ] && [ -n "$(find "$LOCKDIR" -maxdepth 0 -mmin +5 2>/dev/null)" ]; then
  rmdir "$LOCKDIR" 2>/dev/null
fi
if mkdir "$LOCKDIR" 2>/dev/null; then
  if [ -f "$LOG" ] && [ "$(wc -c <"$LOG" 2>/dev/null || echo 0)" -gt 65536 ]; then
    tmp="$LOG.tmp.$$"
    if tail -c 16384 "$LOG" >"$tmp" 2>/dev/null; then mv "$tmp" "$LOG"; else rm -f "$tmp"; fi
  fi
  rmdir "$LOCKDIR" 2>/dev/null
fi

CMUX_VERIFY_TRIES="${CMUX_VERIFY_TRIES:-5}"
CMUX_VERIFY_SLEEP="${CMUX_VERIFY_SLEEP:-1}"

has_pill() {
  command cmux list-status --workspace "$CMUX_WORKSPACE_ID" 2>/dev/null | grep -qE "^[[:space:]]*$1="
}

# verify set|clear KEY [VALUE COLOR]: write then read back, retrying, since cmux drops writes under
# contention; detached so the hook returns at once.
verify() {
  mode="$1"; key="$2"; value="${3:-}"; color="${4:-}"
  (
    i=0
    while [ "$i" -lt "$CMUX_VERIFY_TRIES" ]; do
      if [ "$mode" = set ]; then
        command cmux set-status "$key" "$value" --workspace "$CMUX_WORKSPACE_ID" \
          --color "$color" </dev/null >/dev/null 2>>"$LOG" || true
        has_pill "$key" && exit 0
      else
        command cmux clear-status "$key" --workspace "$CMUX_WORKSPACE_ID" \
          </dev/null >/dev/null 2>>"$LOG" || true
        has_pill "$key" || exit 0
      fi
      i=$((i + 1))
      [ "$i" -lt "$CMUX_VERIFY_TRIES" ] && sleep "$CMUX_VERIFY_SLEEP"
    done
    verb="not confirmed"; [ "$mode" = set ] || verb="still present"
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) [${CMUX_WORKSPACE_ID}] WARN: ${key}= $verb after ${CMUX_VERIFY_TRIES} tries" >>"$LOG"
  ) </dev/null >/dev/null 2>&1 &
}

# py CODE PAYLOAD: -I so a planted json.py in the session cwd (maybe a PR head) is not imported.
py() { python3 -I -c "$1" "$2" 2>/dev/null; }

# Exit 0 iff a loop wakeup is armed (last assistant turn called ScheduleWakeup/CronCreate)
# or a subagent/workflow is still running: the session is not at rest.
not_at_rest() {
  py '
import json, os, sys
try:
    p = json.loads(sys.argv[1])
except Exception:
    sys.exit(1)
if any(isinstance(t, dict) and t.get("type") in ("subagent", "workflow") and t.get("status") == "running"
       for t in p.get("background_tasks") or []):
    sys.exit(0)
path = p.get("transcript_path")
if not path or not os.path.isfile(path):
    sys.exit(1)
last = []
for line in open(path):
    try:
        d = json.loads(line)
    except Exception:
        continue
    if d.get("type") == "assistant":
        last = [c.get("name") for c in (d.get("message") or {}).get("content") or []
                if isinstance(c, dict) and c.get("type") == "tool_use"]
sys.exit(0 if {"ScheduleWakeup", "CronCreate"} & set(last) else 1)
' "$1"
}

# Exit 0 iff the prompt is a built-in slash command that runs no model turn (no Stop follows).
# An allowlist: custom commands and skills run full turns.
no_turn_builtin() {
  py '
import json, sys
BUILTINS = {"/compact", "/model", "/clear", "/config", "/cost", "/status", "/help", "/context",
     "/permissions", "/hooks", "/mcp", "/memory", "/usage", "/doctor", "/resume", "/rewind",
     "/export", "/theme", "/vim", "/agents", "/add-dir", "/ide", "/statusline",
     "/release-notes", "/fast", "/output-style", "/login", "/logout"}
try:
    words = json.loads(sys.argv[1]).get("prompt", "").split()
except Exception:
    sys.exit(1)
sys.exit(0 if words and words[0] in BUILTINS else 1)
' "$1"
}

blocked_reason() {
  py '
import json, sys
try:
    tool = json.loads(sys.argv[1]).get("tool_name")
except Exception:
    tool = None
print({"AskUserQuestion": "question", "ExitPlanMode": "plan"}.get(tool, "permission"))
' "$1" || echo permission
}

case "${1:-}" in
  stop)
    verify clear blocked
    hook_input="$(cat)"
    if [ -n "$hook_input" ] && not_at_rest "$hook_input"; then
      verify clear idle
      exit 0
    fi
    verify set idle idle "#6b7280"
    ;;
  prompt)
    hook_input="$(cat)"
    if [ -n "$hook_input" ] && no_turn_builtin "$hook_input"; then
      exit 0
    fi
    verify clear idle
    verify clear blocked
    ;;
  resume)
    # fires on every tool call: skip when no dialog pill is up. A parallel tool may clear another
    # call's dialog pill; the gate still refuses, as idle= stays cleared and native is not Idle.
    has_pill blocked || exit 0
    verify clear blocked
    ;;
  blocked)
    verify clear idle
    verify set blocked "$(blocked_reason "$(cat)")" "#f59e0b"
    ;;
esac

exit 0
