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
