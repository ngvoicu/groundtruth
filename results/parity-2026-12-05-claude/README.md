# Cache parity on the Claude subscription: Opus, Sonnet, Haiku 5.5 and Fable 5.2 (2026-12-05 and 2026-12-06)

The Claude subscription weekend (`plan/day-2026-12-05-claude.sh`, group B), measuring the 5-minute and 1-hour cache
lifetimes side by side across Claude Code (`own`, the reference), Pi direct (`pi`), and — for 1-hour windows — Pi
through a scratch Provimux gateway (`gw`). All seven measurement windows (`B1`, `B2`, `B6` on Saturday 5 December;
`B4`, `B7`, `B8`, `B9` on Sunday 6 December) and both morning/afternoon smoke checks (`CHK-sat`, `CHK-sun`) finished
with exit code `0` and **612 of 612 samples counted**. Seventeen arm runs are published in `observed.json`.

Opus 5.5 at 1 hour was already measured completely on 2026-11-30 (`results/parity-2026-11-29/claude-opus-1h-32k.jsonl`,
12/12 warm at 55 and 60 min, 0/12 at 65 min across all three arms) and continues to stand. `B2` repeats Fable 5.2 at
1 hour to completion (108/108 counted), superseding the incomplete 2026-11-30 window that stopped in round 7 on an
HTTP 429.

## Setting and pinned versions

- **Route**: `claude-subscription`, one isolated `claude setup-token` login, one window at a time under the login lock,
  all requests sent inside daytime hours (08:00–20:30 EET; zero quiet-hour violations).
- **Prompt size**: `real` target **32,000 tokens** (3% tolerance; raises the 24k block so Claude Code's ~21.9k–23.4k
  baseline still leaves an ~8.6k–10.1k conversation block, matching `results/parity-2026-11-29/`). Every counted sample
  primed within 3% of 32,000 tokens (31,579–32,372 tokens).
- **Lifetimes & ages**:
  - **5 minutes** (`B1`, `B4`, `B6`, `B8`): ages **240 s, 300 s, 390 s** (4, 5, 6.5 min), 12 rounds 120 s apart. Arms
    `own` (`CLAUDE_CODE_PROMPT_CACHE_TTL=5m`) and `pi` (Pi's default 5-minute retention). Provimux (`gw`) is not run in
    5-minute windows because it marks included-usage Claude login requests for 1 hour (`not_applicable` in
    `observed.json`).
  - **1 hour** (`B2`, `B7`, `B9`): ages **3,300 s, 3,600 s, 3,900 s** (55, 60, 65 min), 12 rounds 120 s apart. Arms
    `own` (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`), `pi` (`PI_CACHE_RETENTION=long`), and `gw` (Pi with `pi-provimux`
    through the scratch gateway on a port in 18500–18599).
- **No long-session arms**: only `own`, `pi`, and `gw` ran, each sample in its own fresh session checked once, over SSE
  with `cacheWarming: "off"`, retries disabled, and `defaultThinkingLevel: "low"`.
- **Effort field note**: Pi's `agent-pi` and `agent-gw` settings requested `defaultThinkingLevel: "low"`. On Anthropic
  Messages (`B2`, `B7`, `B9` gateway logs verified), requests carried `output_config.effort: "low"` and adaptive
  thinking; `efforts_sent` in the window end rows reports `"none"` because the recorder reads OpenAI Responses'
  `reasoning.effort` field.
- **Scratch gateway settings (`B2`, `B7`, `B9`)**: copied `routing.session-affinity` only (hash `e9d5db61638a`),
  matching `results/parity-2026-12-03-codex-sol-gw/`. No credential or client key survived gateway teardown.
- **Pinned versions** (verified by SHA-256 / `package.json` before every run; recorded in `versions.json` and
  `observed/parity-versions.json`):
  - **Claude Code**: `2.1.335` (`DISABLE_AUTOUPDATER=1`, isolated pinned copy)
  - **Pi**: `1.7.0` (`@earendil-works/pi-coding-agent` isolated bundle, SHA-256 `e79626f2dd6f...`)
  - **pi-provimux**: `105.0.13` (pinned npm install)
  - **pi-cache-keeper**: `0.12.1` (pinned npm install; unused since no `session` arm ran)
  - **Provimux**: `8.1.8-pmx.4` (commit `0bff7cce1`, SHA-256 `bf325eb6ba11...`)

## Smoke checks (not published as cache runs)

| Check | Start (EET) | Model | Arm | Baseline input | Result |
|---|---|---|---|---:|---|
| `CHK-sat` | 2026-12-05 17:01 | `claude-haiku-5-5` | `pi` | 2,501 | HTTP 200, `rc=0`, 0 samples |
| `CHK-sun` | 2026-12-06 08:00 | `claude-haiku-5-5` | `pi` | 2,502 | HTTP 200, `rc=0`, 0 samples |

## Results (warm / counted)

### 5-minute windows (`B1`, `B4`, `B6`, `B8`)

| Window | Date (EET start) | Model | Arm | 30 s control (read / input) | 4 min (`240s`) | 5 min (`300s`) | 6.5 min (`390s`) | Against `own` (`parity_rule.py`) |
|---|---|---|---|---|---:|---:|---:|---|
| `B1` | 2026-12-05 17:05 | Opus 5.5 | `own` | warm (30,193 / 31,991) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B1` | 2026-12-05 17:05 | Opus 5.5 | `pi` | warm (31,818 / 31,844) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 240s, 300s, 390s |
| `B6` | 2026-12-05 19:30 | Haiku 5.5 | `own` | warm (30,234 / 32,083) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B6` | 2026-12-05 19:30 | Haiku 5.5 | `pi` | warm (31,958 / 31,984) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 240s, 300s, 390s |
| `B4` | 2026-12-06 08:02 | Fable 5.2 | `own` | warm (30,279 / 32,079) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B4` | 2026-12-06 08:02 | Fable 5.2 | `pi` | warm (31,938 / 31,964) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 240s, 300s, 390s |
| `B8` | 2026-12-06 10:25 | Sonnet 5.5 | `own` | warm (30,327 / 32,132) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B8` | 2026-12-06 10:25 | Sonnet 5.5 | `pi` | warm (31,920 / 31,946) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 240s, 300s, 390s |

Every write in `B1`, `B4`, `B6`, and `B8` was billed to the 5-minute cache tier (`0` tokens in `cache_write_1h`). At
6.5 minutes every check missed the conversation block, reading only the client's shared prompt/tools prefix (`own`:
19,684–21,118 tokens; `pi`: 2,373–2,375 tokens).

### 1-hour windows (`B2`, `B7`, `B9`)

| Window | Date (EET start) | Model | Arm | 30 s control (read / input) | 55 min (`3300s`) | 60 min (`3600s`) | 65 min (`3900s`) | Against `own` (`parity_rule.py`) |
|---|---|---|---|---|---:|---:|---:|---|
| `B2` | 2026-12-05 17:50 | Fable 5.2 | `own` | warm (30,203 / 32,001) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B2` | 2026-12-05 17:50 | Fable 5.2 | `pi` | warm (31,864 / 31,890) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |
| `B2` | 2026-12-05 17:50 | Fable 5.2 | `gw` | warm (31,136 / 32,106) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |
| `B7` | 2026-12-06 08:45 | Sonnet 5.5 | `own` | warm (30,262 / 32,066) | 12 / 12 | **9 / 12** | 0 / 12 | reference |
| `B7` | 2026-12-06 08:45 | Sonnet 5.5 | `pi` | warm (31,947 / 31,973) | 12 / 12 | **11 / 12** | 0 / 12 | `same` at 3300s, 3900s; **`undecided` at 3600s** (b 0, c 2, p 0.5) |
| `B7` | 2026-12-06 08:45 | Sonnet 5.5 | `gw` | warm (31,017 / 31,989) | 12 / 12 | **11 / 12** | 0 / 12 | `same` at 3300s, 3900s; **`undecided` at 3600s** (b 0, c 2, p 0.5) |
| `B9` | 2026-12-06 11:10 | Haiku 5.5 | `own` | warm (30,187 / 32,035) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B9` | 2026-12-06 11:10 | Haiku 5.5 | `pi` | warm (32,062 / 32,088) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |
| `B9` | 2026-12-06 11:10 | Haiku 5.5 | `gw` | warm (31,215 / 32,186) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |

Every write in `B2`, `B7`, and `B9` was billed to the 1-hour cache tier (`0` tokens in `cache_write_5m`). Upstream
records for `gw` are 100% complete (`75 / 75` HTTP 200 rows per window, 0 retries, 0 keep-warm rows), with
`cache_control.ttl: "1h"` on 4 breakpoints and `x-claude-code-session-id` affinity preserved on every request. As in
`results/parity-2026-11-29/`, `prefix_same_as_priming` is `false` on `gw` checks solely because Provimux shifts the
sliding Anthropic `cache_control` markers from `messages[-1], messages[-3]` on prime to `messages[-2], messages[-4]` on
check.

### Note on `B7` (Sonnet 5.5, 1 h) at `3600s`

At 60 minutes (`3600s`), `B7` recorded five cold checks across three rounds (every check was on time under the counting
rule's `max(30, 0.1 * age)` = 360 s tolerance):

- **Round 4**: `own` cold at `3606.9s` (read 19,559); `pi` warm (`3600.0s`), `gw` warm (`3603.7s`).
- **Round 7**: `own` cold at `3608.4s` (read 19,559); `pi` warm (`3600.1s`), `gw` warm (`3603.7s`).
- **Round 8**: all three cold — `own` at `3615.9s` (read 19,559), `pi` at `3618.5s` (read 2,375), `gw` at `3605.1s`
  (read 1,483).

Every remaining `own` check at `3600s` ran at `3600.0–3601.1s` and hit (9/12). Under `counting_rules.py` (one cold
check ends the warm walk), all three `B7` arms give `all_warm_through_s = 3300` (55 min) with `first_miss_s = 3600`
(60 min). Under `harness/parity_rule.py`, both `pi` vs `own` and `gw` vs `own` at `3600s` are **`undecided`** (`n=12`,
`b=0`, `c=2`, `p=0.5`, `next_stage=24`).

## Billing state and usage credits

The measuring account stayed on included plan usage throughout (usage credits were disabled); the usage-credits cache
case remains unmeasured.

## Exclusions noted

- `spark-evening-2026-12-03` (`M1e`, Muse Spark 1.3 evening parity of 3 December) is **excluded** and not published
  (its `session` arm ran under the default personal Pi settings/launcher path and both comparisons ended undecided at
  `n=20`).
- `L24-spark` (`muse-l24-20261204`, Muse Spark 1.3 24-hour probe) is held back from `results/` pending completion of
  the full Muse 24-hour trio (Spark, Ember, Wonder).

## Files

- Per window: `claude-<model>-<ttl>.jsonl` (public projection: `gt-<tag>-` stripped from sample ids, `account` reduced
  to `account_named`, `limit_headers` reduced to sorted `limit_header_names`, `meter-reading` rows omitted, and meter
  quota readings nulled), `claude-<model>-<ttl>-summary.txt`, and (for `1h` windows)
  `claude-<model>-<ttl>-upstream-public.jsonl`.
- `versions.json`: pinned client, extension, and gateway versions and SHA-256 digests.
- `AUDIT.md`: pre-publication audit record for the Dec 5–6 weekend runs.
