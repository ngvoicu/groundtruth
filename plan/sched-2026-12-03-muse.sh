#!/bin/bash
# The timer of Thursday 3 December 2026 (EET): plan/day-2026-12-03-muse.sh's entries, one at its time, in one
# sequence (one account: the Muse subscription). A refusal sign of the account (quota, rate, billing, a limit or wait
# sign) in an entry's output stops every entry after it. Nothing starts before its time; an entry whose time has
# passed starts when the one before it ends, and the window's own day rule (08:00 to 20:30) decides whether it runs.
#
#   nohup caffeinate -i -s plan/sched-2026-12-03-muse.sh <log folder> > <log folder>/sched.out 2>&1 &
#
# The log folder is the scheduler's own: sched.log (one line an event), <entry>.log (an entry's whole output),
# REFUSED (the sign that stopped the day, when one did).
set -uo pipefail
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
L="${1:?the log folder of this scheduler}"
mkdir -p "$L" && L="$(cd "$L" && pwd)"
cd "$(dirname "$0")/.." || exit 1
DAY=2026-12-03
PLAN=plan/day-2026-12-03-muse.sh
REFUSAL='(HTTP|status|code)[^0-9]{0,4}429|Too Many Requests|insufficient_quota|billing|usage[_ ]limit|rate[_ ]limit|limit, quota or wait sign|exceeded your|quota exceeded'

log() { echo "$(date '+%F %T') $*" >> "$L/sched.log"; }
wait_until() {   # HH:MM on DAY, local time
  local t now; t=$(date -j -f "%Y-%m-%d %H:%M:%S" "$DAY $1:00" +%s); now=$(date +%s)
  if [ "$now" -lt "$t" ]; then log "waiting for $DAY $1"; sleep $((t - now)); fi
}

run() {   # an entry id
  local id=$1
  if [ -e "$L/REFUSED" ]; then log "$id: skipped (a refusal sign stopped the day)"; return; fi
  log "$id: start"
  "$PLAN" go "$id" > "$L/$id.log" 2>&1 </dev/null
  local rc=$?
  log "$id: end rc=$rc"
  if grep -E -i -q "$REFUSAL" "$L/$id.log"; then
    grep -E -i "$REFUSAL" "$L/$id.log" | head -5 > "$L/REFUSED"
    log "$id: REFUSAL sign, the day stopped: $(head -1 "$L/REFUSED")"
  fi
}

log "scheduler up (pid $$), $PLAN at $(git rev-parse --short HEAD 2>/dev/null)"
wait_until 07:55; run V
wait_until 08:00; run M0
wait_until 08:20; run M1
wait_until 09:25; run M2
wait_until 10:30; run M3
wait_until 11:35
for id in MC-spark MC-ember MC-wonder; do run "$id" & done
wait
log "done"
