# Cache parity on the OpenAI API key: GPT-6.2 Sol, GPT-6.2 Astra, GPT-6.1 Terra (2026-11-30)

Spec cache-openai-key, item OPENAI-KEY-01. Route `openai-api`, one key (`<G>/keys.env`,
`OPENAI_API_KEY`) for every arm, `real` size 24,000 tokens, reasoning low, default lifetime (nothing asked).
`harness/parity.py --go` at groundtruth `e5efba3` (branch `openai-key-parity`: `07182af` plus the key route's scratch
gateway, P9 for this key). Arms: `pi` Pi direct (the reference: a key route has no vendor client), `gw` Pi through a
scratch Provimux (`v8.1.8-pmx.1`, `0fb41cc64`, pi-provimux 105.0.10), `session` the long session through the same
gateway (pi-cache-keeper 0.11.1, the owner's three cache settings; 10 of 12 rounds: the 24-process cap).

## The gateway runs with Codex cloaking off

As shipped (and with the owner's copied settings, which leave `upstream.codex` alone) Provimux sends an API-key
request to `api.openai.com/v1/responses` with Codex's `originator` and `User-Agent`. OpenAI refuses every such
request of this key: HTTP 400, `codex_byok_restricted_by_api_credit_promo` ("This organization cannot be used for
Codex usage because it is enrolled in the monthly API Credits benefit with ChatGPT subscriptions"). See
`smoke-12h-sol-cloaked*.jsonl` (the gateway's baseline: status 400, `replaced: header:originator, header:user-agent`).
With `upstream.codex.disable-codex-cloaking: true` the same request is answered. Every window below ran with it
(`plan/parity.json`, `openai-api.gateway_add`; each file's first line: `"added": ["upstream.codex.disable-codex-cloaking"]`).
The owner's live gateway would hit the same refusal with this key: a Provimux fix (no Codex cloaking for an API key
on api.openai.com), not done here.

## The default lifetime: warm through 30 minutes, cold at 32.5, in every arm

Ages by the documented-ages rule: 5 min, 30 min (OpenAI's documented 30 minutes) and 32.5 min. Warm / counted;
the check's cache read (min to max) of a whole prompt of about 24,000 tokens.

| Model | Arm | 5 min | 30 min | 32.5 min |
|---|---|---|---|---|
| GPT-6.2 Sol | `pi` | 12 / 12 (24,002 - 24,210) | 12 / 12 (23,976 - 24,289) | 0 / 12 (0) |
| | `gw` | 12 / 12 (24,016 - 24,213) | 12 / 12 (23,937 - 24,166) | 0 / 12 (0) |
| | `session` | 10 / 10 (23,990 - 24,056) | 10 / 10 (23,943 - 24,277) | 0 / 10 (0) |
| GPT-6.2 Astra | `pi` | 12 / 12 (23,876 - 24,025) | 12 / 12 (23,875 - 24,085) | 0 / 12 (0) |
| | `gw` | 12 / 12 (23,955 - 24,185) | 12 / 12 (23,988 - 24,176) | 0 / 12 (0) |
| | `session` | 10 / 10 (23,897 - 24,082) | 10 / 10 (23,878 - 24,108) | 0 / 10 (0) |
| GPT-6.1 Terra | `pi` | 12 / 12 (24,002 - 24,268) | 12 / 12 (24,016 - 24,270) | 0 / 12 (0) |
| | `gw` | 12 / 12 (23,950 - 24,192) | 12 / 12 (23,952 - 24,173) | 0 / 12 (0) |
| | `session` | 10 / 10 (24,018 - 24,231) | 10 / 10 (24,021 - 24,238) | 0 / 10 (0) |

Sol's first window carried the `small` rows (`pi` and `gw` at 2.9k and 8.4k, at 32.5 min only): 0 / 12 and 0 / 11
(one `gw` priming at 2,993 tokens, outside 3%) at 2.9k, 0 / 12 and 0 / 12 at 8.4k.

- **The rule (4.1), one day**: `gw` against `pi` **same** at every age for all three models (n 12, b 0, c 0), and at
  both small sizes for Sol. `session` against `pi`: no discordant round (n 10, b 0, c 0), undecided only because 10
  rounds are below the first stage of 12.
- **Short of the documented lifetime (4.2)**: no; every check inside 30 minutes was warm. At 32.5 minutes the cache
  read was 0 in every check, Pi's own prefix included: a hard 30-minute expiry.
- **Every sample counted** but one (Sol: 149 of 150; Astra and Terra 102 of 102). Upstream complete in every window
  (188, 139 and 138 rows for as many gateway requests); 0 retries; no keep-warm request.
- **What the gateway sends** (upstream record): `session-id` and `prompt_cache_key` equal Pi's session id on every
  request; the prefix of every check equals its priming's; no lifetime asked; `instructions` added; through the
  long session's WebSocket `previous_response_id` removed and the input replaced by the whole conversation.
- **What OpenAI writes**: every uncached input is written with the 30-minute lifetime (`cache_write_tokens`,
  `ttl_30m_tokens`) and billed at the 30-minute write price.
- Pi direct sends its effort as `configuration_update` items with `reasoning.effort` fixed at `medium` (pi-ai's
  `supportsMidConvoEffort`); through the gateway `reasoning.effort` is `low`. The level asked is low in both.

## 12 hours: the `ttl` reaches OpenAI, and OpenAI writes 12 hours on all three models

`--lifetime 12h --smoke` (the baselines of `pi` and `gw`, `prompt_cache_options.ttl: "12h"` added by the recorder),
one per model, 14:14 to 14:18 local. The gateway's upstream record of each (`smoke-12h-<model>-upstream-public.jsonl`):

```json
{"arm": "gw", "role": "baseline", "upstream": {"path": "/v1/responses", "transport": "sse", "format": "responses", "status": 200, "attempts": 1}, "lifetime": {"asked": "12h", "field": "prompt_cache_options.ttl", "marks": 0, "mark_places": []}, "auth_kind": "apikey"}
```

OpenAI's answer, `pi` and `gw` alike, on Sol, Astra and Terra: `prompt_cache_options: {"ttl": "12h", "mode":
"implicit"}` and every written token in `ttl_12h_tokens` (Terra too, where 12 hours is not documented). The warm and
cold checks of 12 hours (11 h 45, 12 h, 12 h 15) are not run: see the task's result.

## The cost, at OpenAI's list price (the usage of every answer; standard tier, under 272k)

| Window | Answers | Input (read / written 30m / 12h) | Output | $ |
|---|---|---|---|---|
| Sol, 11:22 - 12:19 | 312 | 5,691,024 (1,710,998 / 3,979,090 / 0) | 1,560 | 10.14 |
| Astra, 12:20 - 13:17 | 215 | 5,102,461 (1,705,929 / 3,395,887 / 0) | 1,075 | 34.69 |
| Terra, 13:17 - 14:14 | 214 | 5,093,998 (1,711,779 / 3,381,577 / 0) | 1,070 | 4.32 |
| The five smoke runs and one probe | 13 | | | 0.09 |
| **Total** | | | | **49.24** |

Prices ($ per million tokens: input, cache read, write 30m, write 12h, output): Sol 2 / 0.1 / 2.5 / 5 / 10, Astra
8 / 0.4 / 10 / 20 / 40, Terra 1 / 0.05 / 1.25 / 2.5 / 5 (providers.dev's site data, `data/upstream/providers/openai.json`).

## Files

Per window `openai-<model>.jsonl` (the runner's raw file, sample ids without their tag, limit headers by name,
accounts as named or not), `openai-<model>-upstream-public.jsonl` (the public projection of 3.6) and
`openai-<model>-summary.txt`. The smoke runs: `smoke-default-sol*`, `smoke-12h-sol-cloaked*` (the refusal), and
`smoke-12h-{sol,astra,terra}*`. The gateways' request logs stay private in each window's scratch folder under `<G>`.

**Rebuilt 2026-11-30 evening (after review).** The `*-upstream-public.jsonl` files first carried `cache_write: 0`
on every row (`parity_upstream.usage_of` dropped an OpenAI key's writes). They are rebuilt from the same private
gateway logs with `openai-key-parity` `64322cd`: every field but `usage` is unchanged (checked row by row), and
`usage` now has `cache_write`, `cache_write_30m`, `cache_write_12h` and `output` (Sol 2,494,529 written over its 188
gateway rows, Astra 2,194,765, Terra 2,172,320; the 12h smokes 1,161, 1,160 and 1,111, all 12 h).

**The cost from the committed files.** The raw files' request rows give $10.14 Sol, $34.69 Astra, $4.32 Terra, and
$0.08 for the smoke runs. Two answers are not in them with their writes: the cloaked smoke's `pi` baseline (it ran
before the runner read OpenAI's writes, so its row says `cache_write: 0`) and the hand probe through a gateway with
cloaking off (not a runner window: no raw file). Both are in `probe-usage.jsonl`, from their recorder files: $0.0063
and $0.0058. Total $49.24.
