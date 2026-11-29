#!/bin/bash
# 2026-11-29: Codex CLI against Pi (SSE, WebSocket, + thread-id) and Pi through a scratch Provimux, one login, one window.
# S is a new scratch folder under $GROUNDTRUTH_CLIENT_HOME; PIPMX the pi-provimux package. Never port 8317 or 8787.
cd "$(dirname "$0")/../.."
T="python3 harness/codex_cache_ab.py"
$T setup --scratch $S
$T gateway-up --scratch $S --port 18517                       # 11:40 UTC
$T run --scratch $S --port 18517 --smoke --outfile $S/smoke.jsonl --extension $PIPMX
$T run --scratch $S --arms a --smoke --outfile $S/smoke.jsonl  # Codex CLI's model check, after a fix
$T run --scratch $S --port 18517 --reps 5 --outfile $S/AB1.jsonl --extension $PIPMX   # 11:41 to 11:55 UTC
$T keys --scratch $S --raw $S/AB1.jsonl                       # equal / not equal, counts only
$T gateway-down --scratch $S                                  # then the scratch gateway's folder was removed
$T publish --out results/codex-cache-ab-2026-11-29 $S/AB1.jsonl   # account ids become labels; quota meters only
# 11:58 UTC, added: one request asking for the 12-hour retention (prompt_cache_options.ttl "12h"): refused, HTTP 400
$T run --scratch $S --arms f --smoke --outfile $S/ttl-probe.jsonl
$T publish --out results/codex-cache-ab-2026-11-29 $S/ttl-probe.jsonl
# (had it been accepted: run --arms bf --ages 600,1800 --reps 3)
# 12:00 UTC, AB2: the same prompt size in every arm (~24.2k tokens: Pi's block 9,700 words), per-request gateway rows
$T setup --scratch $S
$T gateway-up --scratch $S --port 18517
$T run --scratch $S --port 18517 --arms d --smoke --outfile $S/smoke2.jsonl --extension $PIPMX
$T run --scratch $S --port 18517 --arms abcd --reps 3 --words-a 3000 --words-pi 9700 --outfile $S/AB2.jsonl --extension $PIPMX
$T keys --scratch $S --raw $S/AB2.jsonl --rows $S/keys-AB2.private.jsonl   # published with response ids hashed
$T gateway-down --scratch $S                                  # then the scratch gateway's folder was removed
$T publish --out results/codex-cache-ab-2026-11-29 $S/AB2.jsonl
# 12:16 UTC, AB3 (T-899): S2's size, a 700-word block in every arm; Codex CLI as the control
$T setup --scratch $S
$T gateway-up --scratch $S --port 18517
$T run --scratch $S --port 18517 --arms abd --reps 5 --words-a 700 --words-pi 700 --outfile $S/AB3.jsonl --extension $PIPMX
$T keys --scratch $S --raw $S/AB3.jsonl --rows $S/keys-AB3.private.jsonl   # published with response ids hashed
$T gateway-down --scratch $S                                  # then the scratch gateway's folder was removed
$T publish --out results/codex-cache-ab-2026-11-29 $S/AB3.jsonl
