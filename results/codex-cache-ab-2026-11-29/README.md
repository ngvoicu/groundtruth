# Codex subscription cache, side by side: 2026-11-29

Why did gpt-6.2-sol on the owner's ChatGPT plan (Codex) hold its cache through Codex CLI
(`own-clients-2026-11-24/CX1`: warm 3 of 3 at 10 minutes) and not through Pi + Provimux
(`agent-gateway-2026-11-27/S2`: cold 0 of 3 from 10 minutes)? Five ways to reach the same login, interleaved in one
window (11:41 to 11:55 UTC), made with `harness/codex_cache_ab.py`. Not for `observed.json`: a diagnostic, not a
lifetime measurement.

- **Arms**: (a) Codex CLI 0.172.0, through `harness/clients.py`'s Codex driver (its state folder, throwaway HOME
  and sandbox, as on the own-client nights); (b) Pi 1.7.0 straight to the Codex backend over SSE; (c) the same over
  WebSocket; (d) Pi with pi-provimux 105.0.8 through a scratch Provimux 8.1.8-pmx.1 on its own loopback port (default
  configuration, request log on, one credential), over SSE as in S2; (e) (b) plus the request header
  `thread-id: <Pi's session id>`.
- **One login**: every arm used the Codex CLI login of the own-client nights (`codex-login-1`). Pi's arms were given
  its access token as the `openai-codex` provider's key, and the scratch gateway the same token without its refresh
  token, so only Codex CLI can ever refresh it. The scratch gateway's account (`scratch-provimux-account-1`) is that
  credential.
- **Method**: gpt-6.2-sol, reasoning low, cache warming off. The same prompt block for every arm: harness/probe.py's
  prime prompt, 3,000 random words (about 7,200 tokens). Per arm: a baseline (the client's own prompt without a
  block), a control (primed, checked at 30 seconds), then 5 samples, each its own session, primed in turn (arm order
  rotated each round) and resumed once at 10 minutes with "Reply with OK only. Do not use any tools.". Warm, as in
  probe.py and agent_gateway.py: the cache read covers the arm's baseline and at least half of the block. A check
  counts when its priming and itself were one model request each, answered by gpt-6.2-sol (Pi: the answer's
  `response.model`; Codex CLI: the session file's own turn), over the arm's transport, by the same account, not late.

| Arm | Baseline (tokens) | Prompt at priming | Control (30 s) | 10 min, warm / counted | Cached at 10 min |
|---|---:|---:|---|---:|---|
| a Codex CLI | 17,167 | ~24,300 | warm (24,192 of 24,267) | **5 / 5** | 24,192 ×5 |
| b Pi direct, SSE | 1,234 | ~8,400 | warm (8,192 of 8,444) | **4 / 5** | 8,192 ×4, 0 |
| c Pi direct, WebSocket | 1,234 | ~8,350 | warm (8,192 of 8,318) | **5 / 5** | 8,192 ×5 |
| d Pi + scratch Provimux, SSE | 1,152 | ~8,320 | warm (8,192 of 8,378) | **4 / 5** | 7,936, 8,192, 8,192, 0, 7,936 |
| e Pi direct, SSE + thread-id | 1,234 | ~8,350 | warm (8,192 of 8,393) | **4 / 5** | 8,192 ×4, 0 |

All 30 controls and checks counted (65 requests, none failed). The three cold checks (b, d and e, one each) were
three of four checks sent between 11:55:00 and 11:55:07 UTC (checked at 607 to 609 s), from samples primed in
the same 10 seconds; the Codex CLI check sent in between (11:55:05) and the WebSocket check after them (11:55:12) were
warm.

**The keys.** Every Pi request carried `prompt_cache_key` equal to its Pi session id (the recorder extension compared
them, `keys.prompt_cache_key_eq`); Pi builds `session-id` from the same value (seen on a dry run). Arm e carried
`thread-id` equal to the session id; b, c and d did not. The scratch gateway's request log, read by
`codex_cache_ab.py keys` (counts only): for all 14 model requests it forwarded, the upstream `prompt_cache_key` and
`Session-Id` were **equal** to the session id Pi sent (14 of 14 each; 13 of them from this run, 1 from the smoke
request).

**Reading.** Every arm was warm at 10 minutes, including Pi through Provimux, which S2 found cold at 10 minutes
(0 of 3) on 2026-11-27. By the brief's key, "all warm: size or the day": the gateway, Pi's request, the transport and
the `thread-id` header do not explain S2 on this day. At equal size (AB2, ~24k) the arms still agree, and Pi at
~8.4k (AB1) was as warm as at ~24k. Size below that is not ruled out: S2's whole prompt was about 2,850 tokens
(Pi 1.6.0's 1,111 plus a 700-word block). Nor are the versions (Pi 1.6.0
→ 1.7.0, pi-provimux 105.0.7 → 105.0.8, Provimux 8.1.7-pmx.3 → 8.1.8-pmx.1) or the live gateway's own configuration
(the scratch one ran Provimux's defaults).

**Quota.** `x-codex-primary-used-percent` 32 at the first answer, 33 at the last (weekly window); secondary 0. No
answer reported a limit, a wait or a refusal.

**Prompt size, and the second round (AB2, 12:01 to 12:14 UTC).** In AB1 the block was the same (about 7,150
tokens) but the prompts were not: Codex CLI's about 24,300 tokens (its own 17,167, of which about 14,000 is a prefix
every Codex CLI session shares), Pi's about 8,400 (its own 1,234; through Provimux 1,152). AB2 repeated a to d with
the **same prompt size**, about 24,100 to 24,350 tokens in every arm: Codex CLI's block 3,000 words as before, Pi's
9,700 words (about 23,000 tokens), 3 samples per arm at 10 minutes. In both rounds a check is warm only when the cache
read covers the arm's own prompt and at least half of its test block: Codex CLI's must read at least about 20,750
tokens, so its shared prefix alone (13,952 on every priming) is cold.

| Arm (AB2, ~24.2k tokens each) | Control (30 s) | 10 min, warm / counted | Cached at 10 min |
|---|---|---:|---|
| a Codex CLI | warm (24,192) | **3 / 3** | 24,192 ×3 |
| b Pi direct, SSE | warm (24,064) | **3 / 3** | 24,064, 23,808, 24,064 |
| c Pi direct, WebSocket | warm (24,064) | **2 / 3** | 24,064, 0, 24,064 |
| d Pi + scratch Provimux, SSE | warm (24,064) | **3 / 3** | 23,808, 24,064, 24,064 |

All 16 controls and checks counted (37 requests). The plan's backend reports `cache_write_tokens` 0 on every answer,
primings included (with `ttl_30m_tokens` and `ttl_12h_tokens` both 0): it does not report cache writes.

**Session ids, per request (AB2).** What Pi sends (b, c): a dry run (no backend) showed `session-id` and
`x-client-request-id` equal to Pi's session id on the SSE request and on the WebSocket upgrade alike, and the same
value as `prompt_cache_key`; Pi sends no `x-request-id` and no `thread-id`. Arm d, from the scratch gateway's request
log, one row per upstream request (`AB2-gateway-requests.jsonl`, 9 of AB2 and the gateway's smoke request): the
upstream `Session-Id` **equal** to Pi's session id 10 of 10, `prompt_cache_key` **equal** 10 of 10; no `x-request-id`
in the upstream request or answer (the answer carries `X-Oai-Request-Id`, present 10 of 10); no `x-codex-turn-state`
sent upstream; every answer has its own response id (10 distinct; published as hashes); `service_tier` not asked for,
answered `default` (the stream's first events say `auto`). Pi received no `x-request-id` from the gateway either.
Pi's own records (b, c, d) show `service_tier` `default` and a response id on every answer.

**S2's size (AB3, 12:16 to 12:28 UTC).** Arms a, b and d again, with S2's block: 700 words (about 1,690 tokens) in
every arm, 5 samples per arm at 10 minutes, interleaved as in AB2. Pi's whole prompt was then 2,777 to 2,929 tokens
(S2: 2,836 to 2,858); Codex CLI's stays about 18,850, because its own prompt is 17,165.

| Arm (AB3, 700-word block) | Whole prompt | Control (30 s) | 10 min, warm / counted | Cached at 10 min |
|---|---:|---|---:|---|
| a Codex CLI | ~18,850 | warm (18,816 of 18,867) | **5 / 5** | 18,816 ×5 |
| b Pi direct, SSE | ~2,910 | warm (2,560 of 2,912) | **2 / 5** | 0, 0, 2,816, 0, 2,816 |
| d Pi + scratch Provimux, SSE | ~2,820 | warm (2,560 of 2,799) | **2 / 5** | 2,560, 0, 0, 0, 2,560 |

All 18 controls and checks counted (36 requests). A cold Pi check read nothing at all (0), not even Pi's own
1,234-token prompt. Arm d's upstream rows (`AB3-gateway-requests.jsonl`, 13 requests, all of this run): `Session-Id`
and `prompt_cache_key` equal to Pi's session id 13 of 13; no `x-request-id`; `X-Oai-Request-Id` in every answer; no
`x-codex-turn-state`; 13 distinct response ids; `service_tier` answered `default`.

Reading: at S2's size Pi goes cold at 10 minutes in 3 of 5 checks, **straight to Codex as much as through Provimux**,
while Codex CLI, with the same 700-word block in a prompt about 6.5 times larger, stays 5 of 5. Between the rounds
only the size changed (same login, model, hour, method): Pi at ~2.9k tokens 4 of 10, at ~8.4k 8 of 10, at ~24k 6
of 6 (direct and gateway arms together). The gap S2 showed is the size of the whole prompt, not the gateway, Pi's
request, the transport or `thread-id`. S2's 0 of 3 against today's 4 of 10 leaves room for the day as well, at
these sample sizes. The vendor's own client cannot be run at ~2.9k: its own prompt is 17k.

**The 12-hour retention (arm f, added on request).** OpenAI's docs name it `prompt_cache_options: {"ttl": "12h"}`
(Responses API, GPT-5.6 and later; `30m` is the default). One request at 11:58:38 UTC, Pi straight to the Codex
backend over SSE (as b) with that field added to the body by the recorder (`GT_CACHE_TTL=12h`), on the same login
and model: **refused**, HTTP 400, `prompt_cache_options is not supported on this model` (`ttl-probe.jsonl`). No
answer, so nothing was cached or billed as a write; the arm was skipped, nothing checked at 10 or 30 minutes. The
message refuses the field itself, not the value, so the plan's backend offers no way to ask for a lifetime.

**Not as a night run**: the baselines of b to e show 2 model requests: their per-invocation record files had the
same names as the smoke run's in the same scratch folder, so the smoke request is counted with them (the tool now
names them by session). Baselines are not judged by that count.

Files: `AB1.jsonl`, `AB2.jsonl` and `AB3.jsonl` (one invocation or decision per line), `AB2-gateway-requests.jsonl` and
`AB3-gateway-requests.jsonl` (arm d's upstream requests, from the gateway's log), `ttl-probe.jsonl` (the 12-hour request), `smoke/` (the baselines tried
first), `run.sh`. Response ids are published as hashes and the usage's `attribution` part is dropped.
