#!/bin/bash
# 2026-11-30: one request each asking the 12-hour retention (prompt_cache_options.ttl "12h") on the Codex plan,
# Pi straight to the Codex backend, as gpt-6.2-sol on 2026-11-29. S is a new scratch folder under
# $GROUNDTRUTH_CLIENT_HOME. No gateway; never port 8317 or 8787.
cd "$(dirname "$0")/../.."
T="python3 harness/codex_cache_ab.py"
O=results/codex-12h-2026-11-30
$T setup --scratch $S
# 09:17 UTC: both refused with HTTP 401 (the login's token expired); kept as *.expired-401.jsonl
$T run --scratch $S --arms f --smoke --model gpt-6.1-terra --outfile $S/ttl-probe-gpt-6.1-terra.expired-401.jsonl
$T run --scratch $S --arms f --smoke --model gpt-6.2-astra --outfile $S/ttl-probe-gpt-6.2-astra.expired-401.jsonl
# 09:18 UTC: one Codex CLI request in its own state folder refreshes the login
$T run --scratch $S --arms a --smoke --model gpt-6.1-terra --outfile $S/refresh-codex-cli.jsonl
# 09:18 UTC: the two requests again: both HTTP 400, "prompt_cache_options is not supported on this model"
$T run --scratch $S --arms f --smoke --model gpt-6.1-terra --outfile $S/ttl-probe-gpt-6.1-terra.jsonl
$T run --scratch $S --arms f --smoke --model gpt-6.2-astra --outfile $S/ttl-probe-gpt-6.2-astra.jsonl
for f in ttl-probe-gpt-6.1-terra ttl-probe-gpt-6.2-astra ttl-probe-gpt-6.1-terra.expired-401 \
         ttl-probe-gpt-6.2-astra.expired-401 refresh-codex-cli; do
  $T publish --out $O $S/$f.jsonl
done
