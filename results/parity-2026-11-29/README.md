# Cache parity, first real window: Codex plan · `gpt-6.1-terra` · no lifetime · `real` (24k)

Window `2026-11-29T1745-codex-subscription-gpt-6.1-terra`, run with `harness/parity.py --go` at `e83b125`.
Started 17:45:54, ended 18:56:29 local (Bucharest); **stopped by hand** (the window's stop mark) after the 12 planned
rounds had all been checked, when the runner had added 12 more rounds of its own (below).

Files (the public projection only; the gateway's request log, the private upstream rows and the raw file stay in
the window's scratch folder under `$G`):

- `codex-terra.jsonl`: the window's records with ids cut to the sample label, without limit headers or account values
  (`account_named` says whether an account was named on the answer).
- `codex-terra-upstream-public.jsonl`: the runner's public projection of the upstream record (section 3.6).
- `codex-terra-summary.json`: per-arm counts and the rule of section 4.1 over rounds 0 to 11 (the 12 planned).

## Results over the 12 planned rounds (warm / counted)

| Arm | Control (30 s) | 5 min | 30 min |
|---|---|---|---|
| `own` Codex CLI | warm (24,064 of 24,314) | 10 / 12 (two misses read 14,720 and 12,288: the shared prefix only) | 12 / 12 |
| `pi` Pi direct | warm (24,576 of 24,720) | 12 / 12 | 12 / 12 |
| `gw` Pi + scratch Provimux | warm (24,576 of 24,711) | 12 / 12 | 12 / 12 |
| `session` Pi long session + pi-cache-keeper | warm (23,808 of 23,955) | 0 counted (12 / 12 warm, not counted) | 0 counted (10 / 12 warm, two reads of 0, not counted) |

The rule, 12 rounds, one day:

| Comparison | 5 min | 30 min |
|---|---|---|
| `gw` against `own` | undecided: n 12, b 0, c 2 (the arm warmer twice) | **same**: n 12, b 0, c 0 |
| `pi` against `own` | undecided: n 12, b 0, c 2 | **same**: n 12, b 0, c 0 |
| `session` against `gw` | undecided: n 0 (no session sample counted) | undecided: n 0 |

## What did not go as written

- **The session arm counts nothing**: every one of its primings and checks was refused with "no account named on the
  answer" (the WebSocket answer's account marker is not read). So its comparisons have no rounds.
- **The runner extended the window to 24 rounds by itself** (`extend`: session short of counted rounds). The extra
  rounds can not fix that, so the window was stopped with its stop mark at 18:56; rounds 12 to 17 were primed and
  their 5-minute checks taken (own, pi, gw all 6 / 6 warm), not used in the rule above.
- **Upstream record incomplete**: 107 rows for 147 gateway requests. `gw`: every priming and check of rounds 0 to 11
  has its row, but its baseline is recorded with role `check`, so it shows as a missing priming. `session`: 30 rows
  "not split" (WebSocket), plus the baseline and the primings stopped mid-extension.
- **Vendor floor**: Codex CLI's baseline was 15,677 tokens, so F = 18,000 = 75% of `real`: by section 3.2 a `floor`
  window is due (the design expected F about 19k and none).
- Meter (weekly, `x-codex-primary-used-percent`): 43% fresh before, 46% after; 293 requests; projected 3.67 points
  for 12 rounds.

# Claude plan smoke run (P7's first window): `claude-opus-5-5` · `1h` · baselines only

Window `2026-11-29T1926-claude-subscription-claude-opus-5-5`, `harness/parity.py --go --smoke` at `d230e69` (branch
`parity-smoke-end`: a smoke run is planned as setup and baselines, not as a whole window). Sent 19:26:44 to 19:27:05
local, 5 requests, one baseline per arm. **Run as an exception to section 5.3's six hours before a Team vs Solo round
on the same login** (round at 22:00), by the chief's decision (m-18855).

Files: `claude-opus-smoke.jsonl` (the window's records, sample labels cut, accounts as `account_named`, limit headers
by name only) and `claude-opus-smoke-upstream-public.jsonl` (the runner's public upstream projection, section 3.6).

| Arm | Baseline input | Cache read | Written 1 h | Written 5 m | Login |
|---|---|---|---|---|---|
| `own` Claude Code (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`, set by the pair) | 21,066 | 17,502 | 3,562 | 0 | setup-token, `oauth_token` |
| `pi` Pi direct (`PI_CACHE_RETENTION=long`) | 2,489 | 0 | 2,485 | 0 | the same token |
| `gw` Pi + scratch Provimux | 2,639 | 0 | 2,637 | 0 | the same token, `oauth` |
| `session` | 2,638 | 1,479 | 1,157 | 0 | as `gw` |
| `session-keepwarm` | 2,644 | 1,479 | 1,163 | 0 | as `gw` |

- **Sizes**: F = 23,000 (Claude Code's 21,066 + 1,700, rounded up), so `real` is 24,000 and stands for `floor`
  (F > 75% of `real`): no `floor` window.
- **Lifetimes asked**: every arm wrote 1 h only. Through Provimux the upstream asks `cache_control.ttl` `1h` with 4
  marks (`system[-1]`, `tools[-2]`, `messages[-1]`, `messages[-3]`). Claude Code's lifetime *without* the setting was
  not observed: the runner sets `CLAUDE_CODE_PROMPT_CACHE_TTL` to the pair's lifetime.
- **The meter header**: `anthropic-ratelimit-unified-7d-utilization` (a fraction; reset in
  `anthropic-ratelimit-unified-7d-reset`), with `anthropic-ratelimit-unified-representative-claim: seven_day` and
  overage rejected. Seen on Pi direct's answer only; Claude Code's records and the gateway arms' records carried no
  limit headers. Named in `plan/parity.json` on `parity-smoke-end`.
- **Upstream**: complete (3 rows for 3 gateway requests). The gateway replaces Pi's tools with renamed ones
  (`mcp__…`), replaces `system` and `messages`, and adds `context_management`, `diagnostics`, `metadata`.
- No Keychain dialog; no `security` executed (the barrier).

# Claude plan, first window: `claude-opus-5-5` · `1h` · `real` (24k): stopped at the controls

Window `2026-11-30T0806-claude-subscription-claude-opus-5-5`, `harness/parity.py --go` at groundtruth `main`
`a79dfa2` (smoke-run planning, the Claude meter header, no measuring budgets). Arms `own`, `pi`, `gw`, `session`,
`session-keepwarm` (the two session arms in 4 of 12 rounds: the 24-process cap). Sent 08:06:37 to 08:10:31 local,
22 requests. **Stopped by the rule of 3.4 before any round**: the reference arm `own` (Claude Code 2.1.332) has no
observable cache, both controls cold. Files: `claude-opus-1h-w1.jsonl`, `claude-opus-1h-w1-upstream-public.jsonl`.

| Arm | Baseline | Priming (control) | Control at 30 s: read / input | Written at the check (1 h) | Warm |
|---|---|---|---|---|---|
| `own` Claude Code | 21,768 | 24,026 / 23,979 | 22,214 / 24,049 and 22,167 / 24,002 | 1,831 and 1,831 | no, no |
| `pi` | 2,491 | 23,843 | 23,839 / 23,865 | 22 | yes |
| `gw` | 2,641 | 24,056 | 23,118 / 24,079 | 957 | yes |
| `session` | 2,640 | 23,917 | 22,979 / 23,940 | 957 | yes |
| `session-keepwarm` | 2,646 | 23,940 | 23,002 / 23,963 | 957 | yes |

- **Why `own` is cold by the rule**: warm needs the read to cover the baseline and half the block. Claude Code's
  baseline is 21,768, so at 24k its block is about 2,250 tokens; its check read stops a constant ~1,812 tokens short
  of its priming (1,831 written again at the check in both controls, whatever the block's length). It is warm for
  92% of its prompt, but below baseline + half the block. Through the gateway the check rewrites a constant 957.
- F = 24,000 (21,768 + 1,700, rounded up): `real` stands for `floor`.
- Every write was 1 h; no 5-minute write. Meter `anthropic-ratelimit-unified-7d-utilization`: 67% at the first answer
  and at the last (48% at the smoke run the evening before; Team vs Solo ran in between). Upstream complete: 12 rows
  for 12 gateway requests.

# Claude plan: `claude-opus-5-5` · `1h` · `real` at 32k (2026-11-30)

Window `2026-11-30T0816-claude-subscription-claude-opus-5-5`, `harness/parity.py --go` at groundtruth `main`
`de1daf5` (the Claude plan's realistic size 32,000, the chief's m-19433, after the stopped 24k window above). 08:16:36
to 09:47:12 local, 284 requests, 132 samples, **all counted**. Files: `claude-opus-1h-32k.jsonl`,
`claude-opus-1h-32k-upstream-public.jsonl`, `claude-opus-1h-32k-summary.txt`.

Baselines: Claude Code 21,765, Pi 2,491, gw 2,645, session 2,644, session-keepwarm 2,650; F 24,000, `real` 32,000, no
`floor` window (F is not below 75% of 32k). Controls warm in every arm (Claude Code 30,344 of 32,178).

| Arm | 55 min | 60 min | 65 min |
|---|---|---|---|
| `own` Claude Code | 12 / 12 (read 29,924 - 30,146) | 12 / 12 (29,931 - 30,174) | 0 / 12 (19,444: its shared prefix) |
| `pi` Pi direct | 12 / 12 (31,976 - 32,261) | 12 / 12 (31,995 - 32,305) | 0 / 12 (2,364) |
| `gw` Pi + scratch Provimux | 12 / 12 (30,766 - 31,104) | 12 / 12 (30,932 - 31,187) | 0 / 12 (1,483) |
| `session` (owner's settings) | 4 / 4 | 4 / 4 | 0 / 4 (1,483) |
| `session-keepwarm` | 4 / 4 | 4 / 4 | 4 / 4 (30,894 - 31,150; 8 keep-warm requests) |

The rule (4.1), one day: `pi` and `gw` against `own` **same** at 55, 60 and 65 min (n 12, no discordant round);
`session` and `session-keepwarm` undecided (4 rounds each: the 24-process cap; 12 would take 3 windows), keep-warm
warmer than `gw` in 4 of 4 at 65 min. Every write was 1 h (4.78 M tokens), none 5 min. Upstream complete (140 rows for
132 gateway requests, 8 keep-warm). Meter `anthropic-ratelimit-unified-7d-utilization`: 68% at the first answer,
74% at the last (6 points for 284 requests of about 32k); no reading after the window (the Claude plan has no usage
endpoint; the last answer's stands).

# Claude plan: `claude-fable-5-2` · `1h` · `real` at 32k (2026-11-30): stopped on a rate limit

Window `2026-11-30T0954-claude-subscription-claude-fable-5-2`, `harness/parity.py --go` at `main` `de1daf5`. 09:54:06
to 11:17:24 local, 260 requests. **Stopped at 11:17:07 on a limit sign**: the 65-minute check of `session-keepwarm`
in round 7 was answered 429 `rate_limit_error` four times (Pi's retries), the plan's unified status `rejected`, with a
wait of 452,572 s (to 2026-12-05 16:59 local). The 7-day meter read 88% at the last answer before. 107 of 132 samples
counted, 25 not checked; nothing was sent after. Files: `claude-fable-1h-32k.jsonl`,
`claude-fable-1h-32k-upstream-public.jsonl`, `claude-fable-1h-32k-summary.txt`.

Baselines: Claude Code 23,121, Pi 2,490, gw 2,643, session 2,642, session-keepwarm 2,648; F 25,000, `real` 32,000.
Controls warm in every arm (Claude Code 30,124 of 31,957).

| Arm | 55 min | 60 min | 65 min |
|---|---|---|---|
| `own` Claude Code | 12 / 12 (read 30,191 - 30,351) | 10 / 10 (30,242 - 30,347) | 0 / 7 (20,802: its shared prefix) |
| `pi` Pi direct | 12 / 12 (31,987 - 32,325) | 10 / 10 (31,870 - 32,305) | 0 / 7 (2,364) |
| `gw` Pi + scratch Provimux | 12 / 12 (30,914 - 31,284) | 10 / 10 (30,752 - 31,201) | 0 / 8 (1,482) |
| `session` | 4 / 4 | 3 / 3 | 0 / 3 |
| `session-keepwarm` | 4 / 4 | 3 / 3 | 0 / 2 (no keep-warm request was sent) |

The rule: `pi` and `gw` against `own` **same** at 55 min (n 12); undecided at 60 (n 10, below 11 counted) and 65 min
(n 7), with no discordant round; the session arms undecided. All writes 1 h (4.42 M tokens). Upstream complete for
the requests sent (125 rows for 122 gateway requests, the 429s included). Meter: 75% at the first answer, 88% at the
last one that carried it (13 points for 260 requests).
