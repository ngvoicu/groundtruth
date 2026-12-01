#!/bin/bash
# 2026-12-02 (W0-7): one request asking the 12-hour retention (prompt_cache_options.ttl "12h") on the Codex plan for
# gpt-6-luna, Pi straight to the Codex backend (arm f, the baseline only), as results/codex-12h-2026-11-30 for
# gpt-6.1-terra and gpt-6.2-astra: an HTTP 400 is expected ("prompt_cache_options is not supported on this model").
# No gateway; never port 8317 or 8787. S is a new scratch folder under $GROUNDTRUTH_CLIENT_HOME.
#   results/codex-12h-2026-12-02/run.sh            DRY=1 results/codex-12h-2026-12-02/run.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
for v in $(env | sed -n 's/^\(CONSENSFLOW_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(CF_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
T="python3 harness/codex_cache_ab.py"
O=results/codex-12h-2026-12-02
if [ -n "${DRY:-}" ]; then
  echo "W0-7 dry run: $T setup --scratch <G>/codex-12h-2026-12-02; $T run --arms f --smoke --model gpt-6-luna" \
       "(one request, the baseline, with prompt_cache_options.ttl 12h; 400 expected); publish into $O. Nothing sent."
  exit 0
fi
G="${GROUNDTRUTH_CLIENT_HOME:?the clients folder (GROUNDTRUTH_CLIENT_HOME)}"
S="$G/codex-12h-2026-12-02"
left=$(python3 - "$G" <<'PY'
import base64, json, os, sys, time
t = json.load(open(os.path.join(sys.argv[1], "codex-cli", "auth.json")))["tokens"]["access_token"]
p = t.split(".")[1]; p += "=" * (-len(p) % 4)
print(int((json.loads(base64.urlsafe_b64decode(p))["exp"] - time.time()) // 3600))
PY
)
$T setup --scratch "$S"
if [ "$left" -lt 1 ]; then
  $T run --scratch "$S" --arms a --smoke --model gpt-6-luna --outfile "$S/refresh-codex-cli.jsonl"
fi
$T run --scratch "$S" --arms f --smoke --model gpt-6-luna --outfile "$S/ttl-probe-gpt-6-luna.jsonl"
$T publish --out "$O" "$S/ttl-probe-gpt-6-luna.jsonl"
