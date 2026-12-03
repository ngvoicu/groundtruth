#!/bin/bash
# Saturday 5 and Sunday 6 December 2026: the Claude subscription's windows (group B of the measurement plan of
# 2026-12-01), EET. Measures the 5-minute and 1-hour cache lifetimes per client (Claude Code, Pi, Pi through
# Provimux) with the ages of the first misses.
#
#   plan/day-2026-12-05-claude.sh list | dry | go <id>
#
# Every entry keeps the day rule (start 08:00 to 20:00, planned end by 20:30, nothing sent after it). Scratch gateways
# only, ports 18500 to 18599 (never 8317 or 8787); CONSENSFLOW_* and CF_* unset. One window at a time (the login's
# lock). No budgets (the owner, 2026-11-30); the meter is read and recorded, and any limit sign stops a window.
#
# The Claude login: the owner's `claude setup-token` token, <client-home>/claude-code/oauth-token (mode 600).
# Pinned: Claude Code 2.1.335 (a copy of the installed binary of 2026-12-03, first on PATH, DISABLE_AUTOUPDATER=1 in
# every run: harness/clients.py); pi-provimux 105.0.13 and pi-cache-keeper 0.12.1 (npm, the folder of 2026-12-03);
# Provimux 8.1.8-pmx.4 (the release's darwin_aarch64 binary).
#
#   CHK-sat, CHK-sun  the cheap check before each day: a smoke of Pi direct alone on Haiku 5.5 (one baseline, ~2.5k
#                     tokens), the login answering 200 through the client the windows use
#   B1, B4, B6, B8    5 minutes (`--lifetime 5m`: Claude Code with CLAUDE_CODE_PROMPT_CACHE_TTL=5m, Pi direct at its
#                     default), arms own and pi (Pi through Provimux: not in a 5m window, the gateway writes 1 hour);
#                     ages 4, 5 and 6.5 minutes, 12 rounds, 32k
#   B2, B7, B9        1 hour (`--lifetime 1h`), arms own, pi, gw; ages 55, 60 and 65 minutes, 12 rounds, 32k
#   B3 (limits) has no runner for the Claude plan (`parity.py limits`, W0-5): not in this plan. B5 (the long-session
#   arms) is optional and not armed.
set -uo pipefail
cd "$(dirname "$0")/.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
export GROUNDTRUTH_CLIENT_HOME="$G"
pinned() { echo "$G/pi-extensions-2026-12-03/$1/node_modules/$1"; }
PMX="$G/bin/provimux-v8.1.8-pmx.4"
CLAUDE_VERSION=2.1.335
CLAUDEPATH="$G/bin/claude-$CLAUDE_VERSION.path"
PAR="python3 harness/parity.py --route claude-subscription --extension $(pinned pi-provimux) --cache-keeper $(pinned pi-cache-keeper) --provimux $PMX"
CHK_WHY="the day's account check: one baseline of Pi direct, nothing compared"

# id | start | day | what | the command (without --go / --dry-run)
ENTRIES=(
  "CHK-sat|17:01|sat|The login answers: smoke, Pi direct alone, Haiku 5.5|$PAR --model claude-haiku-5-5 --lifetime 5m --arms pi --reference pi --smoke"
  "B1|17:05|sat|Opus 5.5, 5 minutes: Claude Code and Pi|$PAR --model claude-opus-5-5 --lifetime 5m"
  "B2|17:50|sat|Fable 5.2, 1 hour: Claude Code, Pi, Pi through Provimux|$PAR --model claude-fable-5-2 --lifetime 1h"
  "B6|19:30|sat|Haiku 5.5, 5 minutes: Claude Code and Pi|$PAR --model claude-haiku-5-5 --lifetime 5m"
  "CHK-sun|08:00|sun|The login answers: smoke, Pi direct alone, Haiku 5.5|$PAR --model claude-haiku-5-5 --lifetime 5m --arms pi --reference pi --smoke"
  "B4|08:02|sun|Fable 5.2, 5 minutes: Claude Code and Pi|$PAR --model claude-fable-5-2 --lifetime 5m"
  "B7|08:45|sun|Sonnet 5.5, 1 hour: Claude Code, Pi, Pi through Provimux|$PAR --model claude-sonnet-5-5 --lifetime 1h"
  "B8|10:25|sun|Sonnet 5.5, 5 minutes: Claude Code and Pi|$PAR --model claude-sonnet-5-5 --lifetime 5m"
  "B9|11:10|sun|Haiku 5.5, 1 hour: Claude Code, Pi, Pi through Provimux|$PAR --model claude-haiku-5-5 --lifetime 1h"
)

claude_pinned() {
  [ -x "$CLAUDEPATH/claude" ] && [ "$(cat "$CLAUDEPATH/.claude-version" 2>/dev/null)" = "$CLAUDE_VERSION" ]
}

run_entry() {   # mode (dry or go), the entry
  local mode=$1 id at day what cmd
  IFS='|' read -r id at day what cmd <<< "$2"
  echo "== $id  $at  [$day]  $what"
  if ! claude_pinned; then echo "$id: $CLAUDEPATH does not hold Claude Code $CLAUDE_VERSION: refused"; return 2; fi
  local why=(); case "$cmd" in *"--reference "*) why=(--reference-why "$CHK_WHY") ;; esac
  if [ "$mode" = dry ]; then
    PATH="$CLAUDEPATH:$PATH" $cmd "${why[@]+"${why[@]}"}" --dry-run --at "$at" 2>&1 \
      | grep -E "arms:|reference:|ages:|requests|scratch gateway|^  at |refused|REFUSED|lifetime"
  else PATH="$CLAUDEPATH:$PATH" $cmd "${why[@]+"${why[@]}"}" --go; fi
}

case "${1:-}" in
  list) for e in "${ENTRIES[@]}"; do IFS='|' read -r id at day what _ <<< "$e"; echo "$day $at  $id  $what"; done ;;
  dry)  for e in "${ENTRIES[@]}"; do run_entry dry "$e"; done ;;
  go)   e=$(printf '%s\n' "${ENTRIES[@]}" | grep "^${2:?an entry id}|") || { echo "no entry $2"; exit 2; }
        run_entry go "$e" ;;
  *)    echo "usage: $0 list | dry | go <id>"; exit 2 ;;
esac
