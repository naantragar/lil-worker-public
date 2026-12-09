#!/usr/bin/env bash
# The role register's daily step, run once the footer is pasted (the report's events are FINAL then).
#   tools/identity/after_footer.sh DD.MM
# ingest the day's events (ком склад / накопичувач) → posts named on air → delivery-drone operators
# → one message to the owner in the survey bot about roles that crossed the threshold
# → the battalion atlas (roles in it are fresh now) and its data drop for upstream's «Мапа» (12.11.2026).
#
# Exit code is load-bearing (09.12.2026): the durable job for this step is QUIET ON SUCCESS
# (durable_commands.json "quiet": true) - the owner hears about it only when it fails. So every part
# still runs even if an earlier one failed, but ANY failure makes the script exit non-zero at the end;
# a swallowed failure here would be a failure nobody ever sees.
set -u
cd "$(dirname "$0")/../.." || exit 1
day="${1:?usage: after_footer.sh DD.MM}"
failed=()
python3 tools/identity/roles_db.py ingest --day "$day" || exit 1
python3 tools/identity/posady.py || { echo "posady: failed, the rest goes on" >&2; failed+=(posady); }
python3 tools/identity/bpla_log.py || { echo "bpla_log: failed, the rest goes on" >&2; failed+=(bpla_log); }
python3 tools/identity/roles_db.py notify || { echo "roles notify: failed" >&2; failed+=(notify); }
# the atlas reads the whole corpus (a few minutes); a failure here must not stop the step
if python3 tools/upstream/bat_atlas.py >/dev/null \
   && python3 tools/upstream/bat_atlas.py --export /var/lib/upstream-atlas/atlas.json; then
  :
else
  echo "bat_atlas: failed, upstream keeps yesterday's atlas" >&2
  failed+=(bat_atlas)
fi
if [ ${#failed[@]} -gt 0 ]; then
  echo "after_footer: FAILED parts: ${failed[*]}" >&2
  exit 1
fi
