#!/bin/bash
# Detached targeted restart of ONLY the crab (default) lil_worker instance.
# Does NOT touch the shared runtime daemon or the --instance-tag game instance.
set +e
sleep 3                      # let the confirmation message flush first
DIR=~/lil_worker/bot
PY="$DIR/.venv/bin/python"
BOT="$DIR/krevetka.py"
PAT="$PY $BOT"
cd "$DIR" || exit 1

[ -f lil_worker.pid ] && kill "$(cat lil_worker.pid)" 2>/dev/null
pkill -f "${PAT}\$" 2>/dev/null         # anchored: game instance (--instance-tag) survives
sleep 1
pkill -9 -f "${PAT}\$" 2>/dev/null
sleep 0.3

start_bot() {
  # CLEAN env: unset inherited instance/token vars so bot/.env (the main token) is authoritative,
  # even if this restart was triggered from a secondary instance / contaminated environment.
  # KREVETKA_DOOR/KREVETKA_ROOM: same scrub as run.sh — a restart fired from a Matrix turn would
  # otherwise pin the Telegram daemon's durable jobs to that Matrix room for its whole lifetime.
  nohup env -u TELEGRAM_BOT_TOKEN -u ALLOWED_USERS -u CLAUDE_MODEL -u CODEX_MODEL \
    -u CODEX_SANDBOX_MODE -u CODEX_APPROVAL_POLICY -u OPENAI_API_KEY -u OPENAI_VOICE_MODEL \
    -u LIL_WORKER_INSTANCE -u LIL_WORKER_DATA_DIR -u LIL_WORKER_BOT_CWD -u LIL_WORKER_EFFORT \
    -u KREVETKA_DOOR -u KREVETKA_ROOM \
    PYTHONUNBUFFERED=1 "$PY" "$BOT" >> lil_worker.log 2>&1 &
  echo $! > lil_worker.pid
}

start_bot
NEWPID=$(cat lil_worker.pid)
sleep 5
if ! kill -0 "$NEWPID" 2>/dev/null; then
  echo "$(date) [restart_crab] new bot died on startup -> rolling back to last_good" >> lil_worker.log
  cp backups/last_good/krevetka.py krevetka.py 2>/dev/null
  date +%s > restart_rolled_back     # read (and removed) by restart_when_idle.sh for its summary
  start_bot
fi
