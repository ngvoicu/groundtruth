# The Muse day, Thursday 3 December 2026

The Muse subscription (`meta-subscription`) measured side by side: Muse Code itself, Pi through a scratch Provimux and
Pi's long session through it, on the measuring setup's own Muse login (`plan/day-2026-12-03-muse.sh`,
`plan/muse-login.md`). Two windows measured something and are published in `observed.json`, one arm each (`gw`):

| window | model | ended | `gw` (Pi through Provimux) 5 min | 30 min | in `observed.json` |
|---|---|---|---|---|---|
| M2r | Muse Ember 1.0 | done: 48 samples, 48 counted | **12 / 12** | **11 / 12** | `parity-2026-12-03-muse/ember-gw` |
| M3r | Muse Wonder 1.0 | stopped at 13:55 EET by an HTTP 429 (retry-after about 4 h); 43 of 48 samples counted | **9 / 11** | **6 / 11** | `parity-2026-12-03-muse/wonder-gw` |
| M1r | Muse Spark 1.3 | stopped before any sample (sizing) | | | nothing |

**The finding: Muse Code caches at most its own ~32k system prompt, never the conversation.** Its 30-second controls
were cold on all three models, at low and at its default effort: a check read 0, or only Muse Code's own prefix
(16,244 to 31,604 tokens of about 35,000), never the conversation. Run H5 of 2026-11-07 recorded the same ("caches its
own system prompt but never the conversation"). So Muse Code was not sampled at 5 or 30 minutes and has no run in
`observed.json` from this day; the windows compared the long session against `gw` instead.

## Setting

- Route `meta-subscription`, one Muse login for every arm. Realistic size: the 24k block on top of each client's own
  prompt, raised to the vendor floor because Muse Code's own prompt is about 32,400 tokens: every sample primed at
  about **35,000 tokens** (the window's `sizes` row: `vendor_floor` and `real` 35,000; 3% tolerance). No lifetime
  asked (Meta documents none for its default); ages 5 and 30 minutes, 12 rounds 120 s apart, each sample in its own
  new session and checked once.
- **Muse Code** 1.4.25-R9361.1 (pinned, no auto-update), `--reasoning-effort low`, in `harness/clients.py`'s isolation.
- **Pi** with **pi-provimux 105.0.13** and **pi-cache-keeper 0.12.1** (npm's released packages, pinned in a folder of
  their own). The scratch gateway: **Provimux 8.1.8-pmx.4** (`0bff7cce1`), the release's darwin_aarch64 binary
  checked against its checksums, on a port in 18500 to 18599, on Provimux's defaults: no request-shaping setting
  copied from the live configuration (its 24-hour rule for `muse-*` is not in the scratch gateway). `versions.json`
  has the versions as read at 07:55.
- **Pi's arms ask no thinking level, and so send Pi's default, effort `medium`, after their first requests**
  (`harness/parity.py --pi-thinking none`: no `--thinking`, no `defaultThinkingLevel`). Through Provimux 8.1.8-pmx.4 a
  Meta login names no providers.dev entry before an answer, so pi-provimux 105.0.13 first registers the Muse models
  with `reasoning: false` (their only level: `off`), and its one-shot guard refuses `pi -p --thinking low` before
  sending anything. Asking no level does not keep the reasoning field off: once an answer has named the model's entry,
  pi-provimux registers the model with its levels and Pi applies its own default, `medium`. Pi's requests as the
  recorder saw them (`reasoning.effort`, by window; found after publishing, 2026-12-03 evening):

  | window | Pi requests | no field | effort `medium` |
  |---|---|---|---|
  | M2r Ember (12:04) | 104 (gw 52, session 52) | 2 (gw's baseline and first priming) | 102 |
  | M3r Wonder (12:59) | 110 (gw 53, session 57) | 2 (gw's baseline and first priming) | 108 |
  | M1r Spark (12:02, stopped before its rounds) | 8 (gw 4, session 4) | 2 (gw's baseline and first priming) | 6 |

  Every sample of both published windows (each priming and check, on `gw` and on `session`) was sent with effort
  `medium`. The scratch gateway passed it on (Ember's request log carries `"reasoning":{"effort":"medium"}`; the
  upstream rows' `changed by the gateway` removes nothing). Muse Code's arm kept `--reasoning-effort low`. The start
  lines' `thinking` note and the summaries' `thinking:` line ("Pi arms no reasoning field") are the runner's words at
  the time, kept as written; this paragraph replaces them.
  In `observed.json` the two runs (`parity-2026-12-03-muse/ember-gw`, `…/wonder-gw`) still say `options.reasoning:
  "low"` (with the `setting_id` made from it) and, in their `note`, "Pi's arms send no reasoning field"; their warm
  counts, ages and lifetimes do not change. Correcting those two fields is a separate step.
- **The reference is `gw`** (`harness/parity.py --reference gw --reference-why …`; the start line's `reference` and
  `reference_why`): Muse Code (`own`) stays in each window as a compared arm, its cold controls are recorded
  (`observable.own: false` in the end line) and, like any arm with no observable cache, it is left out of the rounds.
- Arms `own`, `gw`, `session` (Pi as a user runs it: one long session with pi-cache-keeper, through the same gateway;
  not published as a cache run, its keep-warm requests are no lifetime). One window at a time, after the Codex window
  of the same morning (`results/parity-2026-12-03-codex-sol-gw/`) had ended.

To run them again from `main`: `plan/day-2026-12-03-muse.sh go M2r` (and `M3r`, `M1r`), after `plan/muse-login.md`.

## Results (warm / counted)

| window | arm | 30 s control (read of about 35,000) | 5 min | 30 min | against `gw` (harness/parity_rule.py) |
|---|---|---|---|---|---|
| M2r Ember | `gw` (reference) | warm (34,932) | 12 / 12 | 11 / 12 | |
| M2r Ember | `session` | warm (34,676) | 12 / 12 | 12 / 12 | 5 min same (n 12); 30 min undecided (n 12, b 0, c 1) |
| M2r Ember | `own` (Muse Code) | cold: 0, then 23,540 | not sampled | not sampled | |
| M3r Wonder | `gw` (reference) | warm (34,676) | 9 / 11 | 6 / 11 | |
| M3r Wonder | `session` | warm (33,652) | 9 / 10 | 6 / 11 | 5 min undecided (n 9); 30 min undecided (n 11, b 4, c 4) |
| M3r Wonder | `own` (Muse Code) | cold: 24,436, then 20,340 | not sampled | not sampled | |

- **Ember**: complete, every sample counted. The one cold `gw` check (30 minutes, round 8) read 0.
- **Wonder**: stopped at 13:55 EET in its last round: the session arm's 30-minute check of round 11 was answered
  HTTP 429 with `retry-after: 14681` (about 4 h 05 min), a limit sign, so the window ended and nothing more was sent
  that day (the day's refusal rule). Of its 48 samples 43 counted: 3 not counted (a priming or check that took 2 or 3
  model requests; one session priming at 36,063 tokens, outside 3%) and 2 not checked (round 11 at 30 minutes, after
  the stop). The `gw` run counts 22 checks and says `not_counted` 2.
- Wonder's checks read either about the whole prefix (34,676) or nothing (0, or 1,908), at 5 minutes as at 30, on
  both Pi arms: misses that do not follow age. By the counting rules the `gw` run's value is 0 (a miss at its first
  age); its note says what the misses were.
- **Spark (M1r)**: stopped at 12:04 before any sample: the session arm's corrected priming was 36,646 tokens, 4.7% off
  35,000 (the 3% rule). Its controls had been `own` cold (0 and 0 reads), `gw` warm. A window stopped before its rounds
  publishes nothing. After the 429 Spark was not run again.
- The gateway: Ember 104 upstream rows, all 200; Wonder 110, one 429 (the stop). What the gateway changed in the
  requests is in each summary (`changed by the gateway`).

## Muse Code's controls, all of the day

| model | at low (`--reasoning-effort low`) | at high (Muse Code's default) |
|---|---|---|
| Spark 1.3 | 0, 0 (MC-spark, 11:35); 0, 0 (M1r, 11:48) | 0, 0 (11:37) |
| Ember 1.0 | 0, 0 (MC-ember, 11:35); 0, 23,540 (M2r) | 16,244, 31,604 (11:40) |
| Wonder 1.0 | 31,604, 31,604 (MC-wonder, 11:35); 24,436, 20,340 (M3r) | not run |

**The Muse Code ladders of 11:35** (MC-spark, MC-ember, MC-wonder: Muse Code alone, 2.5 minutes to 1 hour, at
`--reasoning-effort low`) each stopped after five requests on two cold 30-second controls (`no-observable-cache`).
A ladder with no warm control measures no lifetime; they are not published.

## Before the measurement (superseded, no values published)

- **08:00 to 10:30, the scheduled windows M0 to M3**: each stopped within ~10 s with `gw: no baseline; 0 samples`
  (the gateway arm sent nothing: pi-provimux refused `--thinking low`, above). Each sent one request: Muse Code's
  baseline.
- **11:36 to 11:43, the first re-runs** (superseded): no level asked on any arm (`--effort none`, since replaced by
  `--pi-thinking none`), so Muse Code ran at its own default (`high`); start lines `"effort": null`. M0r (smoke) had
  all three baselines (own 32,379 in, gw 2,135, session 2,134); M1r (Spark, 11:37) and M2r (Ember, 11:40) stopped on
  "the reference arm own has no observable cache (both controls cold)", 0 samples. Their controls: Spark own 0 and 0,
  gw 34,929, session 34,673; Ember own 16,244 and 31,604, gw 34,932, session 34,932.
- **11:48 to 11:51, the re-run as decided with `own` as reference** (superseded): M1r (Spark) with Muse Code at low
  stopped the same way (own 0 and 0; gw and session 34,929), 0 samples. From then on the windows took `gw` as
  reference.

These attempts are recorded here only: none of them is in `observed.json`.

## Files

- `muse-ember.jsonl`, `muse-wonder.jsonl`: the runner's raw file of M2r and M3r, projected as the other parity files
  are (sample ids without their tag, accounts as named or not, limit headers by name).
- `muse-ember-upstream-public.jsonl`, `muse-wonder-upstream-public.jsonl`: the public projection of the scratch
  gateway's upstream record.
- `muse-ember-summary.txt`, `muse-wonder-summary.txt`: controls, counts, comparisons, requests and the gateway's rows.
- `versions.json`: the versions read before the day.

The private raw files and the gateway's logs stay in `<G>/parity/2026-12-03T1204-meta-subscription-muse-ember-1.0/`,
`<G>/parity/2026-12-03T1259-meta-subscription-muse-wonder-1.0/` and, for Spark,
`<G>/parity/2026-12-03T1202-meta-subscription-muse-spark-1.3/`.
