#!/bin/bash
# Wednesday 2 December 2026: the measurement plan's day (EET, Bucharest). Every entry keeps the day rule (harness/day.py,
# harness/parity.py): it starts from 08:00 to 20:00 and is planned to end by 20:30; nothing is sent after 20:30.
# Scratch gateways only, ports 18500 to 18599 (never 8317 or 8787); CONSENSFLOW_* and CF_* unset for every runner.
#
#   plan/day-2026-12-02.sh dry           # every entry's own dry run at its planned time: nothing is sent
#   plan/day-2026-12-02.sh list          # the entries
#   plan/day-2026-12-02.sh go A1         # one entry, for real (at its time)
#
# Groups run side by side: they share no account and no rate limit. A: the Codex login. C: the Devin login (no cap on
# its windows since 2026-12-01). D: the OpenAI key (money on the key: runs once the chief approves it, the plan's D5).
# Not today: B (the Claude plan, from Sat 5 Dec 17:00), E (OpenRouter: the plan's D5, and the TypeScript probe has no
# day rule yet), F, G, K (blocked on credentials); D1b and the gateway ladders of C2 (Terra, Luna) need a scratch
# gateway for limits and gateway ladders (the plan's W0-5); D2 has no runner.
set -uo pipefail
cd "$(dirname "$0")/.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
G="${GROUNDTRUTH_CLIENT_HOME:-$HOME/groundtruth-clients}"
export GROUNDTRUTH_CLIENT_HOME="$G"
OWN=results/own-clients-2026-12-02
PAR="python3 harness/parity.py"
PROBE="python3 harness/probe.py --client-home $G --out $OWN"
LADDER="10m,15m,20m,25m,30m,32.5m,40m,50m,60m,75m,90m,120m"   # with 2.5, 5 and 7.5 minutes, always added
DEVIN_LADDER="10m,15m,20m,25m,30m,40m,50m,60m"

# id | start | group | what | the command (without --go / --dry-run)
ENTRIES=(
  "A0|08:00|A|Codex windows: gpt-6.2-sol, gpt-6.2-astra, gpt-6-sol (limits)|LIMITS"
  "A1|08:45|A|Sol parity, small rows|$PAR --route codex-subscription --model gpt-6.2-sol --small"
  "A2|09:55|A|Astra parity|$PAR --route codex-subscription --model gpt-6.2-astra"
  "A3|11:00|A|Terra parity, day 2|$PAR --route codex-subscription --model gpt-6.1-terra"
  "A3L|12:05|A|Luna parity|$PAR --route codex-subscription --model gpt-6-luna"
  "A4-sol|13:10|A|Codex CLI ladder, Sol (6 at 2.5-7.5)|$PROBE --harness codex --model gpt-6.2-sol --ages $LADDER --edge 2.5m,5m,7.5m --label A4-sol"
  "A4-luna|13:10|A|Codex CLI ladder, Luna (6 at 2.5-7.5)|$PROBE --harness codex --model gpt-6-luna --ages $LADDER --edge 2.5m,5m,7.5m --label A4-luna"
  "A4-astra|13:10|A|Codex CLI ladder, Astra (6 at 20-32.5)|$PROBE --harness codex --model gpt-6.2-astra --ages $LADDER --edge 20m,25m,30m,32.5m --label A4-astra"
  "A4-terra|13:10|A|Codex CLI ladder, Terra (6 at 20-32.5)|$PROBE --harness codex --model gpt-6.1-terra --ages $LADDER --edge 20m,25m,30m,32.5m --label A4-terra"
  "A5|15:45|A|Codex windows again: gpt-6.1-terra, gpt-6-luna (limits)|LIMITS gpt-6.1-terra gpt-6-luna"
  "W0-7|16:35|A|Codex 12h refusal, gpt-6-luna (one request, 400 expected)|TWELVE"
  "C1|08:00|C|SWE-2.1 parity, small rows|$PAR --route devin --model swe-2-1 --small"
  "C-Opus|09:00|C|Opus 5.5 on Devin|$PAR --route devin --model claude-opus-5-5"
  "C-Sonnet|09:45|C|Sonnet 5.5 on Devin|$PAR --route devin --model claude-sonnet-5-5"
  "C-Haiku|10:30|C|Haiku 5.5 on Devin|$PAR --route devin --model claude-haiku-5-5"
  "C-Fable|11:15|C|Fable 5.2 on Devin|$PAR --route devin --model claude-fable-5-2"
  "C-Terra|12:00|C|Terra on Devin (reference gw)|$PAR --route devin --model gpt-6-1-terra"
  "C-Luna|13:05|C|Luna on Devin (reference gw)|$PAR --route devin --model gpt-6-luna"
  "C-Neon|14:10|C|Gemini 4 Neon on Devin (reference gw)|$PAR --route devin --model gemini-4-neon"
  "C-Argon|15:00|C|Gemini 4 Argon on Devin (reference gw)|$PAR --route devin --model gemini-4-argon"
  "C2-neon|15:50|C|Devin CLI ladder, Neon|$PROBE --harness devin --model gemini-4-neon --ages $DEVIN_LADDER --label C2-neon"
  "C2-argon|15:50|C|Devin CLI ladder, Argon|$PROBE --harness devin --model gemini-4-argon --ages $DEVIN_LADDER --label C2-argon"
  "C2-swe21|15:50|C|Devin CLI ladder, SWE-2.1|$PROBE --harness devin --model swe-2-1 --ages $DEVIN_LADDER --label C2-swe21"
  "C2-flash|15:50|C|Devin CLI ladder, SWE-2 Flash|$PROBE --harness devin --model swe-2-flash --ages $DEVIN_LADDER --label C2-flash"
  "C2-light|15:50|C|Devin CLI ladder, SWE-2.1 Lightning|$PROBE --harness devin --model swe-2-1-lightning --ages $DEVIN_LADDER --label C2-light"
  "D5|08:00|D|Luna 12h on the OpenAI key, 11 rounds (checks 19:45-20:29)|$PAR --route openai-api --model gpt-6-luna --lifetime 12h --rounds 11"
  "D1|08:05|D|Windows and output on the OpenAI key, four models (limits, direct)|KEYLIMITS"
  "D4|08:35|D|Luna 30m on the OpenAI key|$PAR --route openai-api --model gpt-6-luna"
)

key_limits() {   # D1: straight to api.openai.com with the key from <G>/keys.env, into the environment only
  local mode=$1 at=$2
  for m in gpt-6.2-sol gpt-6.2-astra gpt-6.1-terra gpt-6-luna; do
    local cmd=(python3 harness/limits.py --base-url https://api.openai.com/v1 --format responses --model "$m"
               --key-env OPENAI_API_KEY --lo 100000 --hi 1100000 --tol 1000 --tag route=openai-api --tag client=direct
               --out results/limits-openai-key-2026-12-02/$m.jsonl)
    if [ "$mode" = dry ]; then "${cmd[@]}" --dry-run --at "$at" | head -1
    else OPENAI_API_KEY="$(sed -n 's/^OPENAI_API_KEY=//p' "$G/keys.env" | tr -d "\"'")" "${cmd[@]}"; fi
  done
}

run_entry() {   # mode (dry or go), the entry
  local mode=$1 id at group what cmd
  IFS='|' read -r id at group what cmd <<< "$2"
  echo "== $id  $at  [$group]  $what"
  case "$cmd" in
    LIMITS*) if [ "$mode" = dry ]; then DRY=1 AT=$at results/limits-codex-2026-12-02/run.sh ${cmd#LIMITS}
             else results/limits-codex-2026-12-02/run.sh ${cmd#LIMITS}; fi ;;
    TWELVE)  if [ "$mode" = dry ]; then DRY=1 results/codex-12h-2026-12-02/run.sh
             else results/codex-12h-2026-12-02/run.sh; fi ;;
    KEYLIMITS) key_limits "$mode" "$at" ;;
    *harness/parity.py*)
             if [ "$mode" = dry ]; then $cmd --dry-run --at "$at" 2>&1 | grep -E "arms:|ages:|^  at |refused|REFUSED"
             else $cmd --go; fi ;;
    *harness/probe.py*)
             if [ "$mode" = dry ]; then $cmd --dry-run --at "$at" 2>&1 | grep -E "samples|planned to end"
             else $cmd; fi ;;
  esac
}

case "${1:-}" in
  list) for e in "${ENTRIES[@]}"; do IFS='|' read -r id at group what _ <<< "$e"; echo "$at  $group  $id  $what"; done | sort ;;
  dry)  for e in "${ENTRIES[@]}"; do run_entry dry "$e"; done ;;
  go)   e=$(printf '%s\n' "${ENTRIES[@]}" | grep "^${2:?an entry id}|") || { echo "no entry $2"; exit 2; }
        run_entry go "$e" ;;
  *)    echo "usage: $0 list | dry | go <id>"; exit 2 ;;
esac
