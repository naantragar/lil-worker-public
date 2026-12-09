#!/bin/bash
# Restart bots only when they are IDLE - never in the middle of a turn.
#
#   bot/restart_when_idle.sh main twin twin2 ...      (main = me, the rest are instance names)
#
# Run it detached so it outlives the turn that launches it:
#   systemd-run -p KillMode=process --unit=krevetka-idle-restart-$(date +%H%M%S) \
#       ~/lil_worker/bot/restart_when_idle.sh main twin
#
# Why (09.12.2026): a self-restart on a fixed 45 s timer landed while the launching turn was still
# running (a Stop hook had extended it) and killed it before its answer was sent - the owner never
# got the report of the work. A bot is idle when its process has no children: every turn is a
# `claude -p` child, an idle bot has none. Each bot is restarted once it has been idle for
# IDLE_SEC in a row (the owner often replies within a minute of an answer). After MAX_WAIT a bot
# that never went idle is left alone and logged - a skipped restart is recoverable, a killed turn
# is not.
set +e
DIR=~/lil_worker/bot
LOG="$DIR/restart_when_idle.log"
IDLE_SEC=${IDLE_SEC:-20}
MAX_WAIT=${MAX_WAIT:-3600}
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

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
    "$DIR/restart_crab.sh"
  else
    (cd "$DIR" && ./instance.sh restart "$name" >/dev/null 2>&1)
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
