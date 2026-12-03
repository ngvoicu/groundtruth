#!/bin/bash
# The evening of Thursday 3 December 2026 (EET): Muse Spark 1.3 again (plan/day-2026-12-03-muse.sh M1e), after Meta's
# HTTP 429 of 13:55 (retry-after 14,681 s: lifted about 18:00). Started by a launchd one-shot job at 18:01:
#   1. one cheap check that the Muse login answers: the plan's entry CHK, a smoke window of the gw arm alone, one
#      baseline (about 2,100 tokens) through a scratch gateway exactly as the window sends it;
#   2. only when it ended as a smoke with no refusal sign: at 18:05 the window M1e; anything else (429, a quota or
#      credit sign, no answer) stops the evening (REFUSED) and nothing more is sent on this account today.
# A refusal sign in M1e's output is logged as in plan/sched-2026-12-03-muse.sh. Nothing starts after 20:00.
#   plan/sched-2026-12-03-spark-evening.sh <log folder>
set -uo pipefail
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
L="${1:?the log folder of this scheduler}"
mkdir -p "$L" && L="$(cd "$L" && pwd)"
cd "$(dirname "$0")/.." || exit 1
DAY=2026-12-03
PLAN=plan/day-2026-12-03-muse.sh
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
REFUSAL='(HTTP|status|code)[^0-9]{0,4}429|Too Many Requests|insufficient_quota|billing|usage[_ ]limit|rate[_ ]limit|limit, quota or wait sign|exceeded your|quota exceeded'
log() { echo "$(date '+%F %T') $*" >> "$L/sched.log"; }
[ "$(date +%F)" = "$DAY" ] || { log "not $DAY: nothing done"; exit 0; }
[ "$(date +%H%M)" -lt 2000 ] || { log "after 20:00: nothing done"; exit 0; }
[ -e "$L/STARTED" ] && { log "already started once: nothing done"; exit 0; }
date '+%F %T' > "$L/STARTED"
log "scheduler up (pid $$), $PLAN at $(git rev-parse --short HEAD 2>/dev/null)"

log "CHK: start"
"$PLAN" go CHK > "$L/CHK.log" 2>&1 </dev/null
rc=$?
log "CHK: end rc=$rc: $(grep -E '^end:' "$L/CHK.log" | head -1)"
if grep -E -i -q "$REFUSAL" "$L/CHK.log" || [ $rc -ne 0 ] || ! grep -q '^end: smoke:' "$L/CHK.log"; then
  { grep -E -i "$REFUSAL" "$L/CHK.log" | head -5; echo "the check: rc=$rc"; } > "$L/REFUSED"
  log "the check did not answer 200: the evening stopped, nothing more sent on this account today"; exit 0
fi

t=$(date -j -f "%Y-%m-%d %H:%M:%S" "$DAY 18:05:00" +%s); now=$(date +%s)
[ "$now" -lt "$t" ] && { log "waiting for 18:05"; sleep $((t - now)); }
log "M1e: start"
"$PLAN" go M1e > "$L/M1e.log" 2>&1 </dev/null
log "M1e: end rc=$?"
if grep -E -i -q "$REFUSAL" "$L/M1e.log"; then
  grep -E -i "$REFUSAL" "$L/M1e.log" | head -5 > "$L/REFUSED"
  log "M1e: REFUSAL sign, the day stopped: $(head -1 "$L/REFUSED")"
fi
log "done"
