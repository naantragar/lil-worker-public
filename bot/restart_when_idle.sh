#!/bin/bash
# Restart bots only when they are IDLE - never in the middle of a turn.
#
#   bot/restart_when_idle.sh main twin twin2 ...      (main = me, the rest are instance names)
#
# From a turn, detached so it outlives the turn (it calls systemd-run itself, stamped):
#   bot/restart_when_idle.sh --detach main twin
# Synchronously (bots that are idle right now, e.g. the twins from my own turn):
#   IDLE_SEC=4 bot/restart_when_idle.sh twin twin2
#
# Why (09.12.2026): a self-restart on a fixed 45 s timer landed while the launching turn was still
# running (a Stop hook had extended it) and killed it before its answer was sent - the owner never
# got the report of the work. A bot is idle when its process has no children: every turn is a
# `claude -p` child, an idle bot has none. Each bot is restarted once it has been idle for
# IDLE_SEC in a row (the owner often replies within a minute of an answer). After MAX_WAIT a bot
# that never went idle is left alone and logged - a skipped restart is recoverable, a killed turn
# is not.
# Second incident, same day (09.12.2026 06:35): unattended-upgrades + needrestart restarted the old
# transient krevetka-idle-restart-* units, because every bot started from them still lived in their
# cgroup ("left-over process") and used upgraded libraries. Each re-run restarted the main bot
# again - five restarts in four minutes, two of them racing each other. Two guards since:
#   1. a detached run carries KREVETKA_RESTART_AT; a run started by systemd without a FRESH
#      stamp is a re-run, not a request, and does nothing;
#   2. every restarted bot is put into its own `systemd-run --scope`, so it never stays in the
#      cgroup of the unit that restarted it (a scope cannot be "restarted" by anything).
set +e
DIR=~/lil_worker/bot
LOG="$DIR/restart_when_idle.log"
IDLE_SEC=${IDLE_SEC:-20}
MAX_WAIT=${MAX_WAIT:-3600}
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }
# A systemd unit starts with no HOME, and every bot restarted from it inherited none: git then
# refused the repo as «dubious ownership» (its safe.directory lives in ~/.gitconfig), so a commit
# from any door failed. Found 10.12.2026 — all seven bots restarted on 09.12 ran without HOME.
export HOME="${HOME:-$(getent passwd "$(id -un)" | cut -d: -f6)}"

if [ "$1" = "--detach" ]; then
  shift
  exec systemd-run -p KillMode=process --collect --quiet \
    --unit="krevetka-idle-restart-$(date +%H%M%S)" -E KREVETKA_RESTART_AT="$(date +%s)" \
    "$DIR/restart_when_idle.sh" "$@"
fi
# Started by systemd itself (parent = PID 1) = a unit run. INVOCATION_ID cannot tell: every bot
# started from such a unit, and every shell of its turns, inherits it.
if [ "$PPID" = 1 ]; then
  age=$(( $(date +%s) - ${KREVETKA_RESTART_AT:-0} ))
  if [ "$age" -gt $(( MAX_WAIT + 300 )) ]; then
    log "re-run of a finished restart unit ignored (args: $*, stamp age ${age}s) - nothing restarted"
    exit 0
  fi
fi

in_scope() {   # run "${@:2}" in a fresh transient scope; plainly only if systemd-run is missing
  # (no `|| fallback` on the exit code: a failing restart would then run twice)
  if command -v systemd-run >/dev/null; then
    systemd-run --scope --collect --quiet --unit="krevetka-bot-$1-$(date +%s%N)" -- "${@:2}"
  else
    "${@:2}"
  fi
}

pidfile() { [ "$1" = main ] && echo "$DIR/lil_worker.pid" || echo "$DIR/instances/$1/lil_worker.pid"; }

wait_idle() {   # $1 = name; returns 0 once idle IDLE_SEC in a row, 1 on MAX_WAIT
  local name=$1 quiet=0 waited=0 pid
  while [ $waited -lt $MAX_WAIT ]; do
    pid=$(cat "$(pidfile "$name")" 2>/dev/null)
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then return 0; fi   # not running: nothing to interrupt
    if [ -z "$(pgrep -P "$pid")" ]; then quiet=$((quiet + 2)); else quiet=0; fi
    [ $quiet -ge $IDLE_SEC ] && return 0
    sleep 2; waited=$((waited + 2))
  done
  return 1
}

for name in "$@"; do
  if ! wait_idle "$name"; then
    log "$name: still busy after ${MAX_WAIT}s - NOT restarted"
    continue
  fi
  if [ "$name" = main ]; then
    in_scope main "$DIR/restart_crab.sh"
  else
    (cd "$DIR" && in_scope "$name" ./instance.sh restart "$name" >/dev/null 2>&1)
  fi
  ok=""
  for _ in 1 2 3 4 5 6 7 8 9 10; do   # the pid file can lag the start by a few seconds
    sleep 3
    pid=$(cat "$(pidfile "$name")" 2>/dev/null)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then ok=1; break; fi
  done
  if [ -n "$ok" ]; then log "$name: restarted, pid $pid"
  else log "$name: restart FAILED - not running after 30s"; fi
done
