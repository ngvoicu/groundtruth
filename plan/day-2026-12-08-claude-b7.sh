#!/bin/bash
# Tuesday 8 December 2026: companion 1-hour parity window for claude-sonnet-5-5 (B7b, EET). Runs 12 rounds
# (expected end ~17:57 EET) after fixing serial head-of-line blocking in harness/parity.py.
# Note on software versions: B7b runs on the released /api/v2 stack (Pi 1.8.0 via scheduler PATH,
# Provimux 8.1.17-pmx.1, pi-provimux 105.1.2, pi-cache-keeper 0.13.0) after providers.dev retired /api/v1
# (410 Gone stopped the 14:30 attempt); this diverges from Sunday 6 December's B7, which ran on the /api/v1
# stack (Pi 1.7.0, Provimux 8.1.8-pmx.4, pi-provimux 105.0.13, pi-cache-keeper 0.12.1).
#
#   plan/day-2026-12-08-claude-b7.sh list | dry [extra parity.py flags...] | go <id>
#
# Keeps the day rule (start 08:00 to 20:00, planned end by 20:30, nothing sent after it). Scratch gateway on
# fixed loopback port 18520 (inside 18500 to 18599, never 8317 or 8787); CONSENSFLOW_* and CF_* unset. Holds the
# Claude login's lock for the duration of the window.
#
# The Claude login: <client-home>/claude-code/oauth-token (mode 600).
# Pinned (released /api/v2 stack; Claude Code unchanged from plan/day-2026-12-05-claude.sh): Claude Code 2.1.335
# (first on PATH, DISABLE_AUTOUPDATER=1 in harness/clients.py); Pi 1.8.0 (first on scheduler PATH);
# pi-provimux 105.1.2 and pi-cache-keeper 0.13.0 (npm, pi-extensions-2026-12-08);
# Provimux 8.1.17-pmx.1 (darwin_aarch64 binary).
#
#   B7b   1 hour (`--lifetime 1h`), claude-sonnet-5-5, arms own, pi, gw; ages 55, 60 and 65 minutes,
#         12 rounds, 32k, port 18520 (16:25 to ~17:57 EET; released v2 stack)
set -uo pipefail
cd "$(dirname "$0")/.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
export GROUNDTRUTH_CLIENT_HOME="$G"
pinned() { echo "$G/pi-extensions-2026-12-08/$1/node_modules/$1"; }
PMX="$G/bin/provimux-v8.1.17-pmx.1"
CLAUDE_VERSION=2.1.335
CLAUDEPATH="$G/bin/claude-$CLAUDE_VERSION.path"
PAR="python3 harness/parity.py --route claude-subscription --extension $(pinned pi-provimux) --cache-keeper $(pinned pi-cache-keeper) --provimux $PMX"

# id | start | day | what | the command (without --go / --dry-run)
ENTRIES=(
  "B7b|16:25|tue|Sonnet 5.5, 1 hour companion (v2 stack; diverges from Dec 6 B7 v1 stack): Claude Code, Pi, Pi through Provimux|$PAR --model claude-sonnet-5-5 --lifetime 1h --rounds 12 --port 18520"
)

claude_pinned() {
  [ -x "$CLAUDEPATH/claude" ] && [ "$(cat "$CLAUDEPATH/.claude-version" 2>/dev/null)" = "$CLAUDE_VERSION" ]
}

run_entry() {   # mode (dry or go), the entry, [extra dry-run args...]
  local mode=$1 entry=$2 id at day what cmd
  shift 2
  IFS='|' read -r id at day what cmd <<< "$entry"
  echo "== $id  $at  [$day]  $what"
  if [ "$mode" = dry ]; then
    PATH="$CLAUDEPATH:$PATH" $cmd --dry-run --at "$at" "$@" 2>&1 \
      | grep -E "arms:|reference:|ages:|rounds:|requests|scratch gateway|^  at |refused|REFUSED|lifetime|port"
  else
    if ! claude_pinned; then echo "$id: $CLAUDEPATH does not hold Claude Code $CLAUDE_VERSION: refused"; return 2; fi
    PATH="$CLAUDEPATH:$PATH" $cmd --go
  fi
}

case "${1:-}" in
  list) for e in "${ENTRIES[@]}"; do IFS='|' read -r id at day what _ <<< "$e"; echo "$day $at  $id  $what"; done ;;
  dry)  shift; for e in "${ENTRIES[@]}"; do run_entry dry "$e" "$@"; done ;;
  go)   e=$(printf '%s\n' "${ENTRIES[@]}" | grep "^${2:?an entry id}|") || { echo "no entry $2"; exit 2; }
        run_entry go "$e" ;;
  *)    echo "usage: $0 list | dry [extra parity.py flags...] | go <id>"; exit 2 ;;
esac
