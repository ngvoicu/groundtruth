#!/bin/bash
# DRAFT plan for Anthropic API key (route: anthropic-api), Sunday 13 December 2026 (EET) and adjacent days.
# Offline --dry-run verified against providers.dev API v2 snapshot ca8e5ab9d8746019 (2026-12-08T22:13:26Z),
# replaying reference run 2026-12-01-openai-api-gpt-6.2-astra. Do NOT pass --go until a human approves
# the exact model, arm list, Anthropic credit balance, and CEILING_USD.
#
# Same-day mutual exclusion (do NOT mix on one calendar date):
#   workday.guard_account_day and parity.workday_day_refusal enforce at most ONE working-day run
#   (including working-day-smoke-1.0) per account per calendar day, and forbid sharing a calendar date
#   with any parity window on the same route (anthropic-api). Schedule on distinct days:
#     - Sat 2026-12-12  optional tiny Haiku smoke (SMOKE-AC ~$0.13, or SMOKE-ALL ~$0.30)
#     - Sun 2026-12-13  WDB-07 Cell 5 full working day on anthropic-api (choose ONE: WDB07-OPUS or WDB07-OPUS-NO-C)
#     - Mon 2026-12-14  companion anthropic-api cache-parity windows (default arms: pi, gw)
#     - Tue 2026-12-15+ optional follow-up working days (WDB07-SONNET or WDB07-HAIKU, one per day)
#
# Usage:
#   plan/day-2026-12-13-anthropic.sh list
#   plan/day-2026-12-13-anthropic.sh dry [parity|workday|<id>] [extra flags...]
#   SITE_DATA=/path/to/v2 plan/day-2026-12-13-anthropic.sh dry <id>
#   CEILING_USD=<approved-usd> plan/day-2026-12-13-anthropic.sh go <id>
#
# Ports: loopback 18530..18538 only (inside 18500..18599; never 8317 or 8787). CONSENSFLOW_* and CF_* unset.
# Credential: <client-home>/keys.env holding ANTHROPIC_API_KEY (mode 600; never copied into the repo).
#
# Explicit released tool pins (matching the /api/v2 stack):
#   @earendil-works/pi-coding-agent=1.8.0
#   pi-provimux=105.1.2
#   pi-cache-keeper=0.13.0
#   pi-cached-compaction=0.2.0
#   provimux=v8.1.17-pmx.1
#   @anthropic-ai/claude-code=2.1.335
#
# Offline replayed cost estimates (dataset ca8e5ab9d8746019, recommended ceiling = ceiling x 1.3):
#   SMOKE-AC         Haiku 5.5 (A,C)              expected/ceil $0.13   rec --ceiling-usd 0.17
#   SMOKE-KKPC       Haiku 5.5 (K,KP,C)           expected/ceil $0.18   rec --ceiling-usd 0.23
#   SMOKE-ALL        Haiku 5.5 (A,N,K,KP,C)       expected/ceil $0.30   rec --ceiling-usd 0.39
#   WDB07-OPUS       Opus 5.5 / Sonnet 5.5 (5)    expected/ceil $83.67  rec --ceiling-usd 108.77
#   WDB07-OPUS-NO-C  Opus 5.5 / Sonnet 5.5 (4)    expected/ceil $57.08  rec --ceiling-usd 74.20
#   WDB07-SONNET     Sonnet 5.5 / Haiku 5.5 (5)   expected/ceil $41.66  rec --ceiling-usd 54.16
#   WDB07-HAIKU      Haiku 5.5 / Haiku 5.5 (5)    expected/ceil $10.04  rec --ceiling-usd 13.05
set -uo pipefail
cd "$(dirname "$0")/.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done

G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
export GROUNDTRUTH_CLIENT_HOME="$G"

PI_VER="1.8.0"
PMX_EXT_VER="105.1.2"
CK_VER="0.13.0"
CC_EXT_VER="0.2.0"
PMX_TAG="v8.1.17-pmx.1"
CLAUDE_VER="2.1.335"

PIN_PI="--pin @earendil-works/pi-coding-agent=$PI_VER"
PIN_PMX_EXT="--pin pi-provimux=$PMX_EXT_VER"
PIN_CK="--pin pi-cache-keeper=$CK_VER"
PIN_CC_EXT="--pin pi-cached-compaction=$CC_EXT_VER"
PIN_PMX="--pin provimux=$PMX_TAG"
PIN_CLAUDE="--pin @anthropic-ai/claude-code=$CLAUDE_VER"

PINS_ALL="$PIN_PI $PIN_PMX_EXT $PIN_CK $PIN_CC_EXT $PIN_PMX $PIN_CLAUDE"
PINS_NO_C="$PIN_PI $PIN_PMX_EXT $PIN_CK $PIN_CC_EXT $PIN_PMX"
PINS_AC="$PIN_PI $PIN_CLAUDE"
PINS_KKPC="$PIN_PI $PIN_PMX_EXT $PIN_CK $PIN_PMX $PIN_CLAUDE"

WD="python3 harness/workday.py --route anthropic-api"

pinned_ext() { echo "$G/pi-extensions-2026-12-08/$1/node_modules/$1"; }
PMX_BIN="$G/bin/provimux-$PMX_TAG"
PAR="python3 harness/parity.py --route anthropic-api --extension $(pinned_ext pi-provimux) --cache-keeper $(pinned_ext pi-cache-keeper) --provimux $PMX_BIN"

# kind | id | start | date | rec_ceiling | what | command (without --dry-run / --go / --ceiling-usd)
ENTRIES=(
  # --- Optional pre-day Haiku smokes (run on Sat 2026-12-12, NOT the same day as WDB-07) ---
  "workday|SMOKE-AC|08:30|2026-12-12|0.17|Smoke: Haiku 5.5, arms A,C (~\$0.13)|$WD --scenario working-day-smoke-1.0 --model claude-haiku-5-5 --side-model claude-haiku-5-5 --arms A,C --start 08:30 $PINS_AC"
  "workday|SMOKE-KKPC|08:30|2026-12-12|0.23|Smoke: Haiku 5.5, arms K,KP,C (~\$0.18)|$WD --scenario working-day-smoke-1.0 --model claude-haiku-5-5 --side-model claude-haiku-5-5 --arms K,KP,C --start 08:30 --port 18530 $PINS_KKPC"
  "workday|SMOKE-ALL|08:30|2026-12-12|0.39|Smoke: Haiku 5.5, all 5 arms A,N,K,KP,C (~\$0.30)|$WD --scenario working-day-smoke-1.0 --model claude-haiku-5-5 --side-model claude-haiku-5-5 --start 08:30 --port 18530 $PINS_ALL"

  # --- Sun 2026-12-13: WDB-07 Cell 5 (pick ONE entry for the day) ---
  "workday|WDB07-OPUS|08:30|2026-12-13|108.77|WDB-07 Cell 5: Opus 5.5 (side Sonnet 5.5), 5 arms A,N,K,KP,C (~\$83.67)|$WD --scenario working-day-1.0 --model claude-opus-5-5 --side-model claude-sonnet-5-5 --start 08:30 --port 18530 $PINS_ALL"
  "workday|WDB07-OPUS-NO-C|08:30|2026-12-13|74.20|WDB-07 Cell 5 alt: Opus 5.5 (side Sonnet 5.5), 4 arms A,N,K,KP (~\$57.08)|$WD --scenario working-day-1.0 --model claude-opus-5-5 --side-model claude-sonnet-5-5 --arms A,N,K,KP --start 08:30 --port 18530 $PINS_NO_C"

  # --- Mon 2026-12-14: companion anthropic-api parity windows (default arms: pi, gw; never same day as WDB-07) ---
  "parity|P-OPUS-5M|08:30|2026-12-14|-|Parity: Opus 5.5, 5m, default arms pi,gw|$PAR --model claude-opus-5-5 --lifetime 5m --rounds 12 --port 18531 --no-extend"
  "parity|P-OPUS-1H|09:30|2026-12-14|-|Parity: Opus 5.5, 1h, default arms pi,gw|$PAR --model claude-opus-5-5 --lifetime 1h --rounds 12 --port 18532 --no-extend"
  "parity|P-FABLE-5M|11:30|2026-12-14|-|Parity: Fable 5.2, 5m, default arms pi,gw|$PAR --model claude-fable-5-2 --lifetime 5m --rounds 12 --port 18533 --no-extend"
  "parity|P-FABLE-1H|12:30|2026-12-14|-|Parity: Fable 5.2, 1h, default arms pi,gw|$PAR --model claude-fable-5-2 --lifetime 1h --rounds 12 --port 18534 --no-extend"
  "parity|P-SONNET-5M|14:30|2026-12-14|-|Parity: Sonnet 5.5, 5m, default arms pi,gw|$PAR --model claude-sonnet-5-5 --lifetime 5m --rounds 12 --port 18535 --no-extend"
  "parity|P-SONNET-1H|15:30|2026-12-14|-|Parity: Sonnet 5.5, 1h, default arms pi,gw|$PAR --model claude-sonnet-5-5 --lifetime 1h --rounds 12 --port 18536 --no-extend"
  "parity|P-HAIKU-5M|17:30|2026-12-14|-|Parity: Haiku 5.5, 5m, default arms pi,gw|$PAR --model claude-haiku-5-5 --lifetime 5m --rounds 12 --port 18537 --no-extend"
  "parity|P-HAIKU-1H|18:30|2026-12-14|-|Parity: Haiku 5.5, 1h, default arms pi,gw|$PAR --model claude-haiku-5-5 --lifetime 1h --rounds 12 --port 18538 --no-extend"

  # --- Tue 2026-12-15+: optional follow-up working days (one per calendar day) ---
  "workday|WDB07-SONNET|08:30|2026-12-15|54.16|Optional: Sonnet 5.5 (side Haiku 5.5), 5 arms A,N,K,KP,C (~\$41.66)|$WD --scenario working-day-1.0 --model claude-sonnet-5-5 --side-model claude-haiku-5-5 --start 08:30 --port 18530 $PINS_ALL"
  "workday|WDB07-HAIKU|08:30|2026-12-16|13.05|Optional: Haiku 5.5 (side Haiku 5.5), 5 arms A,N,K,KP,C (~\$10.04)|$WD --scenario working-day-1.0 --model claude-haiku-5-5 --side-model claude-haiku-5-5 --start 08:30 --port 18530 $PINS_ALL"
)

run_entry() {   # mode (dry or go), entry, [extra flags...]
  local mode=$1 entry=$2 kind id at day rec what cmd
  shift 2
  IFS='|' read -r kind id at day rec what cmd <<< "$entry"
  echo "== $id  $day $at  [$kind]  $what"
  if [ "$kind" = workday ]; then
    local extra=()
    if [ -n "${SITE_DATA:-}" ]; then extra+=(--site-data "$SITE_DATA"); fi
    if [ "$mode" = dry ]; then
      if [ -n "${CEILING_USD:-}" ]; then extra+=(--ceiling-usd "$CEILING_USD"); fi
      $cmd --dry-run "${extra[@]}" "$@"
    else
      if [ -z "${CEILING_USD:-}" ]; then
        echo "$id: set CEILING_USD=<approved-usd> (recommended: $rec; replace placeholder before --go): refused"
        return 2
      fi
      $cmd --go --ceiling-usd "$CEILING_USD" "${extra[@]}" "$@"
    fi
  else
    if [ "$mode" = dry ]; then
      $cmd --dry-run --at "$at" "$@" 2>&1 \
        | grep -E "arms:|reference:|ages:|rounds:|requests|scratch gateway|^  at |refused|REFUSED|lifetime|port"
    else
      $cmd --go "$@"
    fi
  fi
}

case "${1:-}" in
  list)
    for e in "${ENTRIES[@]}"; do
      IFS='|' read -r kind id at day rec what _ <<< "$e"
      printf "%s %s  %-7s  %-16s  rec-ceil=%-6s  %s\n" "$day" "$at" "$kind" "$id" "$rec" "$what"
    done
    ;;
  dry)
    shift
    filter=""
    if [ $# -gt 0 ] && [[ "$1" != -* ]]; then filter=$1; shift; fi
    matched=0
    for e in "${ENTRIES[@]}"; do
      IFS='|' read -r kind id _ <<< "$e"
      if [ -z "$filter" ] || [ "$filter" = "$kind" ] || [ "$filter" = "$id" ]; then
        matched=1
        run_entry dry "$e" "$@"
      fi
    done
    if [ "$matched" -eq 0 ]; then echo "no entry matching $filter"; exit 2; fi
    ;;
  go)
    id=${2:?an entry id}
    shift 2
    for e in "${ENTRIES[@]}"; do
      IFS='|' read -r _ eid _ <<< "$e"
      if [ "$eid" = "$id" ]; then run_entry go "$e" "$@"; exit $?; fi
    done
    echo "no entry $id"; exit 2
    ;;
  *)
    echo "usage: $0 list | dry [parity|workday|<id>] [extra flags...] | go <id> [extra flags...]"
    exit 2
    ;;
esac
