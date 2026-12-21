# OpenRouter cache-lifetime measurement (`2026-12-21`)

**Status:** finished (`2026-12-21`, `19:51:59Z` – `21:56:38Z`); `27/27` queued models measured/attempted, `0` skipped. `22` runs are included in `observed/manifest.json` (`13` warm, `9` no-observable-cache) and `5` failed runs are listed in `excluded`.

## Campaign spend reconciliation

| Metric | USD |
|---|---|
| Hard cap | `$3.420000` |
| Emergency stop | `$3.250000` |
| Key usage delta (campaign window) | **`$1.216067`** (`$1.216066544`) |
| Sum of reply `usage.cost` (`958` logged requests) | **`$1.223611`** |
| Sum of `GET /api/v1/generation` `total_cost` (`953/953` replies) | **`$1.223611`** |
| List-price ledger (local usage logs × live `/models`) | `$0.940068` |

The `$0.007545` difference between the key usage delta and the sum of reply/generation costs corresponds to the final requests settling at `21:56Z`. Personal account balances, cumulative key spend, key limits, remaining balances, and free-tier daily quota counters are omitted from this public folder.

## Results (`27/27` queued models; `0` late checks, `0` check errors)

| # | Model | Status | Control | Warm through | First miss | First all cold | Counts | Reqs | Actual USD | Crossings | Upstreams |
|---:|---|---|---|---:|---:|---:|---|---:|---:|---:|---|
| 1 | `thinkingmachines/inkling-2-mini` | `stopped-early` | WARM `3200/3220` | — | `150s` | `450s` | `150s:2/3 300s:2/3 450s:0/3 600s:0/3` | 56 | `$0.01284` | 0 | DeepInfra, Inferact vLLM, Inworld, Io Net, PrimeIntellect |
| 2 | `thinkingmachines/inkling-2-mini:tee` | `no-observable-cache` | COLD `0/3206` | — | — | — | — | 2 | `$0.00039` | 0 | Chutes |
| 3 | `~google/gemini-helium-latest` | `no-observable-cache` | COLD `0/2369` | — | — | — | — | 2 | `$0.00733` | 0 | Google (`google/gemini-helium-20261218`) |
| 4 | `meta/muse-glimmer-1.5` | `stopped-early` | WARM `2688/2747` | `300s` | `450s` | `2400s` | `150s:3/3 300s:3/3 450s:2/3 600s:3/3 900s:3/3 1200s:3/3 1500s:3/3 1800s:2/3 2400s:0/3 3000s:0/3` | 74 | `$0.04629` | 0 | Inworld |
| 5 | `mistralai/mistral-5-flash` | `stopped-early` | WARM `2560/2708` | — | `150s` | `300s` | `150s:2/3 300s:0/3 450s:3/3 600s:1/3 900s:2/3 1200s:0/3 1500s:0/3` | 65 | `$0.01660` | 0 | Mistral |
| 6 | `mistralai/mistral-5-nano` | `no-observable-cache` | COLD `0/2704` | — | — | — | — | 2 | `$0.00029` | 0 | Mistral |
| 7 | `deepseek/deepseek-v4.1-flash-1214` | `completed` | WARM `2432/2478` | — | `150s` | `4500s` | `150s:2/3 300s:2/3 450s:2/3 600s:1/3 900s:2/3 1200s:1/3 1500s:3/3 1800s:3/3 2400s:3/3 3000s:2/3 3600s:1/3 4500s:0/3 5400s:1/3 7200s:1/3` | 86 | `$0.01338` | 3 | 15 upstreams (crossings: `1h-r3`, `75m-r2`, `75m-r3`, all cold) |
| 8 | `deepseek/deepseek-v4.1-flash-1214:tee` | `no-observable-cache` | COLD `0/2540` | — | — | — | — | 2 | `$0.00283` | 0 | Chutes |
| 9 | `meta/muse-ember-1.1` | `completed` | WARM `2548/2620` | `7200s` | — | — | `150s..7200s`: `3/3` at all 14 ages | 86 | `$0.00878` | 0 | Google, Meta |
| 10 | `qwen/qwen4-35b-a3b` | `completed` | WARM `2176/2906` | — | `150s` | `3000s` | `150s:2/3 300s:3/3 450s:2/3 600s:3/3 900s:1/3 1200s:1/3 1500s:1/3 1800s:1/3 2400s:1/3 3000s:0/3 3600s:2/3 4500s:1/3 5400s:0/3 7200s:0/3` | 86 | `$0.01284` | 2 | 8 upstreams (crossings: `75m-r2`, `2h-r2`, all cold) |
| 11 | `qwen/qwen4-35b-a3b:tee` | `no-observable-cache` | COLD `0/2945` | — | — | — | — | 2 | `$0.00022` | 0 | Chutes |
| 12 | `minimax/minimax-m4` | `stopped-early` | WARM `2304/2430` | — | `150s` | `450s` | `150s:2/3 300s:2/3 450s:0/3 600s:1/3 900s:0/3 1200s:0/3` | 62 | `$0.10650` | 1 | Fireworks, Minimax, Modal (crossing: `7.5m-r2`, cold `180/2506`) |
| 13 | `amazon/ergo-1.0` | `completed` | WARM `2368/2385` | `1500s` | `1800s` | `2400s` | `150s..1500s:3/3 1800s:2/3 2400s:0/3 3000s:1/3 3600s:0/3 4500s:2/3 5400s:1/3 7200s:0/3` | 86 | `$0.13642` | 5 | 6 upstreams (crossings: `1h-r2/r3`, `90m-r1/r3`, `2h-r2`, all cold) |
| 14 | `amazon/ergo-1.0:tee` | `no-observable-cache` | COLD `0/2390` | — | — | — | — | 2 | `$0.00415` | 0 | Chutes |
| 15 | `stepfun/step-5` | `no-observable-cache` | COLD `1024/2473` (41.4%) | — | — | — | — | 2 | `$0.00408` | 0 | StepFun |
| 16 | `~moonshotai/kimi-pro-latest` | `completed` | WARM `2304/2683` | `450s` | `600s` | `1800s` | `150s:3/3 300s:3/3 450s:3/3 600s:2/3 900s:1/3 1200s:1/3 1500s:1/3 1800s:0/3 2400s:2/3 3000s:1/3 3600s:0/3 4500s:1/3 5400s:1/3 7200s:1/3` | 86 | `$0.34577` | 7 | 13 upstreams (`moonshotai/kimi-k3.1-pro-20261023`; crossings: `75m-r1/r2`, `90m-r1/r3`, `1h-r3`, `2h-r2/r3`, all cold) |
| 17 | `z-ai/glm-5.4` | `stopped-early` | WARM `2624/2643` | `450s` | `600s` | `3600s` | `150s:3/3 300s:3/3 450s:3/3 600s:2/3 900s:3/3 1200s:3/3 1500s:2/3 1800s:1/3 2400s:2/3 3000s:1/3 3600s:0/3 4500s:0/3` | 80 | `$0.21351` | 0 | Crusoe, Friendli, Modal, PrimeIntellect |
| 18 | `prime-intellect/intellect-4:free` | `failed` | — | — | — | — | HTTP 429 upstream (`PrimeIntellect`) | 1 | `$0.00000` | 0 | — |
| 19 | `scaledown/toolcall-fast:free` | `failed` | — | — | — | — | HTTP 400 requires non-empty `tools` array (`ScaleDown`) | 1 | `$0.00000` | 0 | — |
| 20 | `recursive/flint-v1.1:free` | `stopped-early` | WARM `2176/2215` | — | `150s` | `150s` | `150s:0/3 300s:0/3` | 53 | `$0.00000` | 0 | Recursive |
| 21 | `scaledown/toolcall:free` | `failed` | — | — | — | — | HTTP 400 requires non-empty `tools` array (`ScaleDown`) | 1 | `$0.00000` | 0 | — |
| 22 | `upstage/solar-mini-4-5` | `stopped-early` | WARM `2560/2641` | `150s` | `300s` | `300s` | `150s:3/3 300s:0/3 450s:0/3` | 53 | `$0.00394` | 0 | Upstage |
| 23 | `upstage/solar-pro-4-contributor` | `failed` | — | — | — | — | HTTP 404 paid model training data-policy exclusion | 1 | `$0.00000` | 0 | — |
| 24 | `prime-intellect/intellect-4` | `stopped-early` | WARM `2304/2544` | — | `150s` | `300s` | `150s:2/3 300s:0/3 450s:1/3 600s:1/3 900s:0/3 1200s:0/3` | 62 | `$0.01499` | 0 | PrimeIntellect |
| 25 | `inclusionai/ling-3.2-air` | `failed` | — | — | — | — | HTTP 429 upstream (`Featherless`) | 1 | `$0.00000` | 0 | — |
| 26 | `nex-agi/nex-ic` | `no-observable-cache` | COLD `0/2572` | — | — | — | — | 2 | `$0.00316` | 0 | Nex AGI |
| 27 | `juice/juice-1` | `no-observable-cache` | COLD `0/2546` | — | — | — | — | 2 | `$0.26929` | 0 | Juice |

## Notable observations & hygiene notes

- **Cost vs `/models` listing price:** `~moonshotai/kimi-pro-latest` resolved to `moonshotai/kimi-k3.1-pro-20261023` on `86/86` requests (`$0.34577` actual vs `$0.06256` list ledger, ~5.5×); `thinkingmachines/inkling-2-mini` routed to higher-priced upstreams (`$0.01284` vs `$0.00433`, ~3.0×); `juice/juice-1` ignored `max_output_tokens: 16` and generated `9,260` (`5,668` reasoning) + `5,115` (`5,113` reasoning) output tokens (`$0.26929` for 2 control requests).
- **Alias prefix size:** `~google/gemini-helium-latest` resolved to `google/gemini-helium-20261218` and was probed with a `2,369`-token prefix (below Google's `4,096`-token implicit cache minimum); no 8k follow-up run was executed.
- **Partial control:** `stepfun/step-5` cached `1024/2473` (41.4%) at the immediate control, below the 50% `warmFraction` threshold (`no-observable-cache`); no 8k follow-up run was executed.
- **`:tee` variants:** all four (`inkling-2-mini:tee`, `deepseek-v4.1-flash-1214:tee`, `qwen4-35b-a3b:tee`, `ergo-1.0:tee`) were served exclusively by `Chutes` and returned `0` cached tokens at the control.
- **Redactions & omitted local files:** OpenRouter's `user_id` appeared in the raw HTTP 400 error bodies of `scaledown--toolcall-fast-free` and `scaledown--toolcall-free` (both `failed` with `0` checks) and was replaced with `(redacted)` in those two `.json`/`.md` pairs and in `summary.json`. Local console logs, PID files, raw usage logs (`logs/`), and key-balance readings (`key-readings.jsonl`) are omitted from this public folder.
- **Exact crossings:** see `summary.json` and `upstreams.jsonl` (`953/953` reply IDs resolved via free `GET /api/v1/generation`).

## Run record

1. **Scope & budget:** OpenRouter models released within the 31-day window (`>= 2026-11-20` on `2026-12-21`) with no prior `openrouter` measurement in `observed.json` or site dataset `7bba8912c2877121`, capped at `$3.42` USD total on the campaign's OpenRouter API key (read from the macOS Keychain into the probe environment, never printed or written).
2. **Eligibility (source-before-spend):**
   - Queued via `harness/plan.py --date 2026-12-21 --site-data ../site/data/published/v3` against dataset `7bba8912c2877121` (`site@eb24f03db`).
   - All 27 queued models had `cache: null` on the `openrouter` route and `0` `openrouter` rows in `observed.json`.
   - `thinkingmachines/inkling-2-mini:free` was not offered on live `GET https://openrouter.ai/api/v1/models` (`487` models checked `2026-12-21`) and was absent from `plan.py` and dataset `7bba8912c2877121`.
   - Cross-provider context (different routes, not `openrouter`): `amazon-bedrock` had `30m` (`models.dev`) for `ergo-1.0` and `glm-5.4`; `meta` had empty `in_memory`/`24h` labels for `muse-ember-1.1`; `alibaba` had `5m`/`1h` (`provider-docs`) for `qwen4-35b-a3b`; `openrouter/google/gemini-helium` had `5m` (`models.dev`) and `google/gemini-helium` had `0s` (`measured`, `2026-12-21`).
   - Queue prioritized `thinkingmachines/inkling-2-mini` and `thinkingmachines/inkling-2-mini:tee` (released `2026-11-20`, aging out of the 31-day window on `2026-12-22`).
3. **Versions:** `groundtruth` `c369441c3` (probe `0.3.5`, built locally via `npm run build` -> `dist/cli.js`), Node `v26.15.1`, direct HTTPS to `https://openrouter.ai/api/v1/responses` (no proxy, no Pi).
4. **Prices & cap:** live prices read from `GET https://openrouter.ai/api/v1/models` on `2026-12-21` and saved in `plan.json`. `plan.py` worst-case sum across 27 models: `$3.4211`; live `/models` worst-case sum (`87 * (3000 * max(in, write) + 32 * out) / 1e6`): `$3.4297` (difference: `~moonshotai/kimi-pro-latest` live `$0.2298/$8.991` per 1M -> `$0.0850` vs `plan.py` `$0.207/$8.1` -> `$0.0766`). Launch guard checked `spent_total + running_remaining_worst_case + next_worst_case_87 <= $3.42`, with emergency stop at `$3.25`.
5. **Account isolation:** verified before Request #1 that no other OpenRouter probe was running.

## Method

Same direct method as `results/openrouter-2026-11-18`:
- `node dist/cli.js --base-url https://openrouter.ai/api/v1 --format responses --model <id> --schedule std --stop-on-refusal --label <label> --out results/openrouter-2026-12-21 --usage-log results/openrouter-2026-12-21/logs/<label>.usage.jsonl`
- Free models (`:free`) ran one at a time, paced with `--concurrency 1 --prime-pause 3500` (OpenRouter's 20 req/min free limit).
- Nothing asked about caching (no `ttl`, no `cache_control`, no `provider` pin); per-sample `prompt_cache_key`, ~2,500-token `words` filler, 16 max output tokens, 3 replicas per age, stopping after two consecutive fully cold ages.
