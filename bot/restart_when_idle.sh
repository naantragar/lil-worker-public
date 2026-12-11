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

# ONE summary instead of a «запущен» from every bot (owner, 10.12.2026). Every bot restarted from
# here starts quiet (krevetka.py pops the flag at once, so it never reaches a turn); at the end one
# message goes to the main bot's chat with the main token: who came back, who was busy, who did not
# start, whether the main bot was rolled back. A bot started any other way still announces itself.
# «Up» means the bot itself confirmed it reached Telegram (it writes <data dir>/startup_ok after
# get_me), not just a live pid: python can be alive and still die before polling.
# The reason is the MAIN bot's restart_reason.txt, read right before main is restarted (main
# deletes it on start) and shown only when main was restarted in this run; otherwise the file is
# left for main's own next start.
export KREVETKA_QUIET_START=1
REASON=""; ROLLED=""
UP=(); SLOW=(); BUSY=(); FAILED=()
STARTUP_WAIT=${STARTUP_WAIT:-90}

read_reason() {  # first 1500 CHARACTERS, never a cut UTF-8 letter (Telegram rejects the whole text)
  python3 -c 'import sys
try: print(open(sys.argv[1], encoding="utf-8", errors="ignore").read()[:1500].strip())
except OSError: pass' "$DIR/restart_reason.txt" 2>/dev/null
}

datadir() { [ "$1" = main ] && echo "$DIR" || echo "$DIR/instances/$1"; }

env_get() {  # read ONE key from bot/.env without sourcing it
  local v; v="$(grep -E "^$1=" "$DIR/.env" 2>/dev/null | tail -n1 | cut -d= -f2-)"
  v="${v%$'\r'}"; v="${v%\"}"; v="${v#\"}"; printf '%s' "$v"
}

send_summary() {
  local total=$(( ${#UP[@]} + ${#SLOW[@]} + ${#BUSY[@]} + ${#FAILED[@]} )) head msg token chat i text
  [ "$total" -gt 0 ] || return 0
  head="🔄 Перезапуск: ${#UP[@]} из $total подняты"
  [ ${#UP[@]} -gt 0 ] && head+=$'\n'"✅ ${UP[*]}"
  [ ${#SLOW[@]} -gt 0 ] && head+=$'\n'"⚠️ ${SLOW[*]} - процесс жив, но связь с Telegram не подтвердил за ${STARTUP_WAIT} с"
  [ ${#BUSY[@]} -gt 0 ] && head+=$'\n'"⏳ ${BUSY[*]} - заняты ходом, не тронуты (ждал $(( (MAX_WAIT + 59) / 60 )) мин)"
  [ ${#FAILED[@]} -gt 0 ] && head+=$'\n'"❌ ${FAILED[*]} - не запустились"
  [ -n "$ROLLED" ] && head+=$'\n'"↩️ main упал на старте и откачен на bot/backups/last_good"
  msg="$head"
  [ -n "$REASON" ] && msg+=$'\n\n'"$REASON"
  if [ "${DRY:-0}" = 1 ]; then printf '%s\n' "$msg"; return 0; fi
  token="$(env_get TELEGRAM_BOT_TOKEN)"
  chat="$(env_get ALLOWED_USERS | cut -d, -f1 | tr -d ' ')"
  if [ -z "$token" ] || [ -z "$chat" ]; then log "summary NOT sent: no token or chat in bot/.env"; return 0; fi
  for i in 1 2 3; do   # token never on a command line (curl -K from stdin), as boot_notice.sh
    text="$msg"; [ "$i" = 3 ] && text="$head"   # last try without the free text, in case IT is refused
    if printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$token" \
       | timeout 20 curl -s -f -o /dev/null -K - --data-urlencode "chat_id=$chat" \
                         --data-urlencode "text=$text"; then
      log "summary sent (try $i): up=${UP[*]} slow=${SLOW[*]} busy=${BUSY[*]} failed=${FAILED[*]}"; return 0
    fi
    [ "$i" -lt 3 ] && sleep 10
  done
  log "summary NOT sent after 3 tries: up=${UP[*]} slow=${SLOW[*]} busy=${BUSY[*]} failed=${FAILED[*]}"
}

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

# Every bot is handled in PARALLEL since 10.12.2026 (owner): each waits for its OWN 20 s of idleness
# and restarts on its own, so a full run takes ~one bot's time (~40-60 s) instead of the sum
# (~3.5 min for seven). Safe only because instance.sh matches its process exactly (anchored
# pattern, same day) - before that, restarting twin also killed twin2 and twin3. Each worker writes
# its verdict to $RES/<name>; main also writes the reason and the rollback flag there.
RES="$(mktemp -d /tmp/krevetka-restart-XXXXXX)"

restart_one() {   # $1 = name; runs in a background subshell
  local name=$1 okfile state waited pid
  if ! wait_idle "$name"; then
    log "$name: still busy after ${MAX_WAIT}s - NOT restarted"
    echo busy > "$RES/$name"; return
  fi
  okfile="$(datadir "$name")/startup_ok"
  rm -f "$okfile"
  if [ "$name" = main ]; then
    read_reason > "$RES/reason"
    rm -f "$DIR/restart_rolled_back"
    in_scope main "$DIR/restart_crab.sh"
    [ -f "$DIR/restart_rolled_back" ] && touch "$RES/rolled" && rm -f "$DIR/restart_rolled_back"
  else
    (cd "$DIR" && in_scope "$name" ./instance.sh restart "$name" >/dev/null 2>&1)
  fi
  state=dead; waited=0
  while [ $waited -lt "$STARTUP_WAIT" ]; do   # pid file and Telegram both take a few seconds
    sleep 3; waited=$((waited + 3))
    pid=$(cat "$(pidfile "$name")" 2>/dev/null)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      state=alive
      [ "$(cut -d' ' -f1 "$okfile" 2>/dev/null)" = "$pid" ] && { state=ok; break; }
    else
      state=dead
    fi
  done
  case $state in
    ok)    log "$name: restarted, pid $pid, Telegram confirmed" ;;
    alive) log "$name: pid $pid alive but no startup_ok after ${STARTUP_WAIT}s" ;;
    *)     log "$name: restart FAILED - not running after ${STARTUP_WAIT}s" ;;
  esac
  echo "$state" > "$RES/$name"
}

NAMES=()   # a name given twice must not get two workers racing on one bot
for name in "$@"; do [[ " ${NAMES[*]} " == *" $name "* ]] || NAMES+=("$name"); done
for name in "${NAMES[@]}"; do restart_one "$name" & done
wait
for name in "${NAMES[@]}"; do   # verdicts in the order the names were given
  case "$(cat "$RES/$name" 2>/dev/null)" in
    ok)    UP+=("$name") ;;
    alive) SLOW+=("$name") ;;
    busy)  BUSY+=("$name") ;;
    *)     FAILED+=("$name") ;;
  esac
done
REASON="$(cat "$RES/reason" 2>/dev/null)"
[ -f "$RES/rolled" ] && ROLLED=1
rm -rf "$RES"
send_summary
