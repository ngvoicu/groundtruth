# GPT-6.2 Sol through Provimux on the Codex login, again (2026-12-03): Wednesday's cold gateway arm

This window repeats one arm of window A1 of 2026-12-02 (`results/parity-2026-12-02-codex/`). That window dropped its
`gw` arm after two cold 30-second controls, so the arm measured nothing. A reading of every request of that window
found the most likely cause was a burst of backend misses in its first ten minutes (inferred, not proven): from 08:46
to 08:55, 4 of 9 checks were cold across three arms (`gw`, `pi` and `session`). This window asks one question: is the
gateway path on Sol cold, or was Wednesday a burst? Its three arms are published in `observed.json`.

## Setting: Wednesday's pins

- Route `codex-subscription`, the Codex CLI login (the measuring login of Wednesday's plan), `real` size 24,000
  tokens, reasoning low, no lifetime asked; ages 5 and 30 minutes, 12 rounds 120 s apart, each sample in its own new
  session and checked once, SSE on both Pi arms.
- Wednesday's harness, run from the commit Wednesday's plan ran. That commit has one change to `harness/parity.py`
  that `main` does not have: the `gw` arm runs Pi online (without it, pi-provimux 105.0.12 registers no gateway
  model and the arm ends before its first request). The harness code was not changed for this window.
- Pi's extensions: **pi-provimux 105.0.12** and **pi-cache-keeper 0.12.1**, from the pinned folder of 2026-12-02. The
  scratch gateway: **Provimux 8.1.8-pmx.3** (`3ff7e74d3`), the same downloaded copy, on a port in 18500 to 18599.
- Arms **`own`, `pi`, `gw`**. The task asked for `pi` and `gw` only, but the harness refuses a window without the
  route's reference arm (`own`, the Codex CLI), so this is the closest it can run: 154 requests instead of about 102.
- **One difference from Wednesday.** The scratch gateway copies the live configuration's request-shaping settings.
  Wednesday it copied `routing.session-affinity` and `requests.payload` (hash `52aecc9d301d`). Today it copied
  `routing.session-affinity` only (`e9d5db61638a`): the live configuration no longer has `requests.payload`. What the
  gateway changed in the requests is the same on both days (the upstream record's `changed_by_gateway`: Codex headers
  and `instructions` added, four headers removed, `originator` and `user-agent` replaced).
- The Codex CLI was 0.173.0 (Wednesday's window ran 0.172.0).
- `harness/parity.py --go`, started 11:07 EET, ended 12:01:54. The Muse measurement day ran on the same machine with a
  different login. Its three Muse Code ladders ran from 11:35:00 to 11:36:45, during this window's rounds, and its next
  window started at 12:02, after this one ended.

## Results (warm / counted)

| Arm | 30 s control | 5 min | 30 min |
|---|---|---|---|
| `own` (Codex CLI, the reference) | warm (24,192 of 24,251) | 8 / 12 | 10 / 12 |
| `pi` (Pi direct) | warm (23,552 of 23,796) | 12 / 12 | 10 / 12 |
| `gw` (Pi through Provimux) | **warm at the first control** (24,576 of 24,725) | **10 / 12** | **10 / 12** |

- All 72 samples were counted. The harness compared each arm with `own`, and every comparison was `undecided`:
  pi at 5 min b 0 c 4, gw at 5 min b 2 c 4, and both at 30 min b 1 c 1 and b 2 c 2.
- `gw` against `pi`, round by round: at 5 minutes, pi was warm and gw cold in 2 rounds and never the other way
  (p 0.5); at 30 minutes, 2 rounds each way (p 1.0). There is no difference at this size. This sign test is outside
  the harness rule.
- The cold checks were spread across the window, with no burst: gw at 09:17, 09:31, 09:39 and 09:47 UTC; pi at 09:45
  and 10:01; own six times from 09:19 to 10:01. Every cold Pi check, direct or through the gateway, read 0, the same
  full miss as Wednesday's cold controls and Wednesday's cold Pi checks. Every cold Codex CLI check read only its own
  prompt and tools (13,696 or 16,000).
- The gateway: 51 requests, none retried. All 51 had the session affinity and `prompt_cache_key` equal to the
  sample's session, and all 25 checks had the same prefix as their priming. No WebSocket was used.

## Verdict

**Wednesday was a burst, not a fault in the gateway path.** With the same Pi, plugin and gateway pins, the `gw` arm's
first control was warm. Its rounds matched Pi direct's (10/12 and 10/12 against 12/12 and 10/12) and missed no more
often than the Codex CLI's own (8/12, 10/12). Its misses were the same full misses (read 0) that Pi direct also had.
One caveat: the live configuration no longer gave the gateway `requests.payload`. The recorded changes to the requests
are identical on both days, so it most likely played no part, but this window does not prove that.

## Cost

The meter (`x-codex-primary-used-percent`, the week) read 1 % at the start and 1 % at the end, the same on every one
of the 52 answers that carried it (the week was reset after Wednesday). The plan's projection, 0.018 points a
request, was about 2.75 points for 154 requests; the meter stayed under one point.

## Files

`codex-sol.jsonl` holds the runner's raw file, projected as Wednesday's files are: sample ids without their tag,
accounts as named or not, limit headers by name. `codex-sol-upstream-public.jsonl` is the public projection of the
gateway's upstream record. `codex-sol-summary.txt` has the controls, the counts, both comparisons and the requests.
The private raw file and the gateway's log stay in
`<G>/parity/2026-12-03T1107-codex-subscription-gpt-6.2-sol/`.
