#!/bin/bash
# A launchd one-shot's sequence of plan entries (EET), one account: each entry at its time, one after the other; a
# refusal sign of the account in an entry's output (429, quota, credit, a limit or wait sign) stops every entry after
# it, for the day. An entry marked `check` must end as a smoke with no refusal sign, or nothing after it runs.
#
#   plan/sched-entries.sh <log folder> <plan file> <YYYY-MM-DD> <HH:MM>=<entry>[:check] ...
#
# Nothing runs on another date; an entry whose time has passed starts when the one before it ends, and the window's
# own day rule (08:00 to 20:30) decides whether it runs. The log folder: sched.log (one line an event), <entry>.log
# (an entry's whole output), REFUSED (the sign that stopped the day), DEFERRED (entries that missed day's available
# time before sending), STARTED (a second start of the job does nothing).
set -uo pipefail
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
L="${1:?the log folder}"; PLAN="${2:?the plan file}"; DAY="${3:?the date}"; shift 3
mkdir -p "$L" && L="$(cd "$L" && pwd)"
cd "$(dirname "$0")/.." || exit 1
REFUSAL='(HTTP|status|code)[^0-9]{0,4}(402|429)|Too Many Requests|insufficient[_ ](quota|credit)|billing|out of credits|credit balance|usage[_ ]limit|rate[_ ]limit|limit, quota or wait sign|exceeded your|quota exceeded|the plan.s overage'
NO_TIME='^--go: (the window is planned to end at .*, after .* local|a window starts only from .* local)'
log() { echo "$(date '+%F %T') $*" >> "$L/sched.log"; }
[ "$(date +%F)" = "$DAY" ] || { log "not $DAY: nothing done"; exit 0; }
[ -e "$L/STARTED" ] && { log "already started once: nothing done"; exit 0; }
date '+%F %T' > "$L/STARTED"
log "scheduler up (pid $$), $PLAN at $(git rev-parse --short HEAD 2>/dev/null): $*"
for item in "$@"; do
  at=${item%%=*}; rest=${item#*=}; id=${rest%%:*}; kind=""; [ "$rest" != "$id" ] && kind=${rest#*:}
  if [ -e "$L/REFUSED" ]; then log "$id: skipped (the day stopped: $(head -1 "$L/REFUSED"))"; continue; fi
  t=$(date -j -f "%Y-%m-%d %H:%M:%S" "$DAY $at:00" +%s); now=$(date +%s)
  if [ "$now" -lt "$t" ]; then log "waiting for $DAY $at ($id)"; sleep $((t - now)); fi
  [ "$(date +%F)" = "$DAY" ] || { log "$id: skipped (the calendar date changed)"; break; }
  log "$id: start"
  "$PLAN" go "$id" > "$L/$id.log" 2>&1 </dev/null
  rc=$?
  log "$id: end rc=$rc: $(grep -E '^(end|window):' "$L/$id.log" | tr '\n' ' ' | cut -c1-300)"
  if grep -E -i -q "$REFUSAL" "$L/$id.log"; then
    grep -E -i "$REFUSAL" "$L/$id.log" | head -5 > "$L/REFUSED"
    log "$id: REFUSAL sign, the day stopped: $(head -1 "$L/REFUSED")"
  elif [ "$kind" = check ]; then
    if [ "$rc" -ne 0 ] || ! grep -q '^end: smoke:' "$L/$id.log" \
      || ! grep -qx 'account check: one model request, HTTP 200' "$L/$id.log"; then
      echo "$id: the check did not prove a single HTTP 200 model request (rc=$rc)" > "$L/REFUSED"
      log "$id: the check did not confirm the login: the day stopped"
    fi
  elif [ "$rc" -ne 0 ] && grep -Eq "$NO_TIME" "$L/$id.log"; then
    echo "$id" >> "$L/DEFERRED"
    log "$id: deferred without sending (outside today's available time)"
  fi
done
log "done"
