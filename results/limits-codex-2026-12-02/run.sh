#!/bin/bash
# 2026-12-02, A0 (and A5): the input window the Codex plan's backend accepts, and the output limit, through a
# scratch Provimux on the Codex CLI login of the own-client nights (harness/codex_cache_ab.py gateway-up: the login's
# access token, no refresh token; port 18530, never 8317 or 8787). harness/limits.py per model:
#   1. one request with a 10,000,000-token output cap (refused, free; it names the output limit);
#   2. N = 921,000 first (--check-lo): accepted, the window is searched from 921,000 to 923,000 to 200;
#      refused, a wide search from 250,000 to 921,000 to 1,000 (pi-provimux registers 272,000 or 500,000).
# Each model's rows go to results/limits-codex-2026-12-02/<model>.jsonl, its first row naming the route, the client
# and the scratch Provimux's version. The gateway is taken down at the end, whatever happens.
#
#   results/limits-codex-2026-12-02/run.sh                      # A0: gpt-6.2-sol gpt-6.2-astra gpt-6-sol
#   results/limits-codex-2026-12-02/run.sh gpt-6.1-terra gpt-6-luna    # A5
#   DRY=1 AT=08:00 results/limits-codex-2026-12-02/run.sh       # the plan, nothing sent
set -euo pipefail
cd "$(dirname "$0")/../.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
O=results/limits-codex-2026-12-02
PORT=18530
T="python3 harness/codex_cache_ab.py"
L="python3 harness/limits.py --base-url http://127.0.0.1:$PORT/v1 --format responses --key-env GT_SCRATCH_KEY"
MODELS=("$@")
[ ${#MODELS[@]} -gt 0 ] || MODELS=(gpt-6.2-sol gpt-6.2-astra gpt-6-sol)

if [ -n "${DRY:-}" ]; then
  echo "A0/A5 dry run at ${AT:-now}: $T setup --scratch <G>/limits-codex-2026-12-02; gateway-up --port $PORT; per model:"
  for m in "${MODELS[@]}"; do
    $L --model "$m" --lo 921000 --hi 923000 --tol 200 --check-lo --out "$O/$m.jsonl" --dry-run ${AT:+--at "$AT"} | head -3
    echo "  if 921,000 is refused: --lo 250000 --hi 921000 --tol 1000 --check-lo --no-output"
  done
  echo "then gateway-down (always). Nothing sent."
  exit 0
fi

G="${GROUNDTRUTH_CLIENT_HOME:?the clients folder (GROUNDTRUTH_CLIENT_HOME)}"
S="$G/limits-codex-2026-12-02"
# The login's access token must outlive the walk (2026-11-30: an expired one answered 401). Hours left, no value shown.
left=$(python3 - "$G" <<'PY'
import base64, json, os, sys, time
t = json.load(open(os.path.join(sys.argv[1], "codex-cli", "auth.json")))["tokens"]["access_token"]
p = t.split(".")[1]; p += "=" * (-len(p) % 4)
print(int((json.loads(base64.urlsafe_b64decode(p))["exp"] - time.time()) // 3600))
PY
)
$T setup --scratch "$S"
if [ "$left" -lt 2 ]; then
  echo "the Codex CLI login's token has ${left} h left: one Codex CLI request in its own state folder refreshes it"
  $T run --scratch "$S" --arms a --smoke --model "${MODELS[0]}" --outfile "$S/refresh-codex-cli.jsonl"
fi
trap '$T gateway-down --scratch "$S"' EXIT
$T gateway-up --scratch "$S" --port "$PORT"
GT_SCRATCH_KEY="$(cat "$S/pmx/client.key")"
export GT_SCRATCH_KEY
PMX="$(cat "$S/pmx/version")"
mkdir -p "$O"
for m in "${MODELS[@]}"; do
  tags=(--tag route=codex-subscription --tag client=cliproxyapi --tag "provimux=$PMX" --tag login=codex-cli)
  set +e
  $L --model "$m" --lo 921000 --hi 923000 --tol 200 --check-lo "${tags[@]}" --out "$O/$m.jsonl"
  rc=$?
  if [ $rc -eq 3 ]; then
    $L --model "$m" --lo 250000 --hi 921000 --tol 1000 --check-lo --no-output "${tags[@]}" --out "$O/$m.jsonl"
    rc=$?
  fi
  set -e
  [ $rc -eq 0 ] || echo "$m: limits.py ended with $rc (3: the lower bound refused; 4: the day's end)"
done
