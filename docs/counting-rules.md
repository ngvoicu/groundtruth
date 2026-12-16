# When a cache measurement counts

A design, of 2026-11-29. Nothing here is built yet. It sets one set of rules for when a cache run gives a value and
what that value is, decided once, in groundtruth's builder; providers.dev reads the result and decides none of it
again.

**Why.** The cache inventory of 2026-11-29 found published values that rest on rules the two sides apply
differently, or on too little (its issues I-10, I-12, I-16 and I-22):

- **The control.** groundtruth gives a cold first control one more control in a fresh session and reads the run from
  its ages. providers.dev walks the control first and stops at any miss. So `A2`, `DV13`, `CL4` and `DV16` say
  different things in the two places.
- **One sample.** Codex GPT-6.1 Sol's published 7.5 minutes rests on one on-time sample per age (`CX3`).
- **Mixed settings.** Devin Nemotron's published 0 is the lowest of a reasoning-medium run and a reasoning-none run,
  shown as one row.
- **Sparse ages.** Meta Spark's long lifetime (5 minutes) is below its short one (7.5 minutes), because the run
  checked nothing between 5 minutes and 1 hour.

**What was read.** groundtruth at `17ba787` (`scripts/build_observed.py`, `harness/documented_ages.py`,
`harness/probe.py`, `observed.json`: 242 cache runs, 206 of them latest, 196 of those read by providers.dev),
providers.dev's site at `bf63b1a` (`src/core/resolve.ts`, `cache.ts`, `safe.ts`, `render.ts`, the methodology), and
providers.dev's public API for the seven entries below (its dataset of 2026-11-29 19:23 UTC). Nothing was sent to a
model. Every "after" below was worked out from `observed.json` as it is.

## 0. In short

1. **The control is the first step of the walk.** A control that missed ends the run at once: its value is 0, its
   first miss is "at once". A second control that hits does not take the first one's miss back. (K)
2. **An age needs two on-time checks.** With fewer, all warm, the age says nothing: it neither holds nor ends the
   lifetime. One cold check is always a miss. A run whose youngest ages are all too thin is **held back**: it gives
   no value. (S)
3. **One request setting per published row.** A setting is the whole of a run's `options` and `added_by_proxy`,
   reasoning included. The entry's value is the lowest row of the kind that counts, and it names that row's setting.
   A newer run that is held back replaces nothing: the newest run of the setting that counts still stands. (I)
4. **Ages not checked are said, and the numbers stay.** A documented lifetime that was not checked (the rule that
   exists), and now a jump: the next age checked is more than three times the value. The runners refuse a plan with
   either, and a run with either is not finished. (U)

All four are worked out in `harness/counting_rules.py`, written into `observed.json` by `build_observed.py`, and
read by providers.dev (section 4).

**The owner's choices** (section 7; each has a default the work goes ahead with):

| | Choice | Default (recommended) | The other way |
|---|---|---|---|
| O1 | What a missed control does | Ends the run at once (the site's walk) | One warm control is enough (groundtruth's reading today) |
| O2 | On-time checks an age needs | 2 | 3 |
| O3 | The newest run of a setting is held back | The older run that counts stands | Nothing older stands |
| O4 | Several settings on one entry | The lowest is the value, with its setting named | One default setting per client gives the value |
| O5 | A value short of an age that was not checked | Published, with the mark | Held back |

## 1. Words

- **Check**: one re-send of a primed prompt that was one model request, answered by the requested model and the
  intended account, made on time. A late check and an invalid one are not checks (`late_excluded`, `not_counted`);
  nothing here changes that.
- **Control**: the check made at once (30 seconds), on a sample of its own. A run has one; a second one, in a
  fresh session, only after a first that was cold (`harness/probe.py` rule 3, `harness/agent_gateway.py`).
- **Age**: a timed age with at least one check. Its **samples** are its on-time checks (`total`).
- **Run**: one entry of `observed.json`'s `cache`. A run that `continues` another carries the checks and the
  controls of the whole chain, as today.
- **Setting**: a run's `options` and `added_by_proxy`, whole.
- **Row**: on providers.dev, one client with one setting on one entry (`CacheLifetimeItem`).
- **Counts**: the run gives a value. A value can be 0.
- **Held back**: the run gives no value, because what it has is too thin to say one.

## 2. The rules

### 2.1 The control (K)

- **K1.** A run's controls are every valid control of the run and of the runs it continues (unchanged). A run made
  since 14 November 2026 has one or is refused (unchanged). No published run is without a control.
- **K2.** Every control is read as a check at age 0, before every age. If one missed, the run ends there:
  `all_warm_through_s` is 0 and `first_miss_s` is 0. The run counts: 0 is its value. Its ages stay published, and no
  rule reads them.
- **K3.** The second control keeps its two jobs. It lets the run go on, so that its ages are recorded. And an
  own-client run's samples are published only beside a warm control (`docs/own-clients.md`, rule 9; the builder's
  refusal stays). It does not undo the first control's miss.
- **K4.** A run whose controls all hit and that has no age says that the prompt is cached and nothing about how
  long: it does not count (`why_not: "no_timed_check"`).

Why the walk and not the gate (O1). A second control is taken only after a miss, so "1 of 2" always holds a real
miss, and everywhere else in the method one miss ends the lifetime (2 of 3 at 2.5 minutes gives 0). The four
published runs with a mixed control all miss at random at their later ages too (`A2`: 1/3 at 35 and 65 minutes;
`DV13`: 0/3 at 7.5 minutes, single hits after; `DV16`: 2/3 at 2.5 minutes, 0/3 at 5; `CL4`: 1/3 at 2.5 minutes): in
4 of 4 the cold control was the route, not chance. And it is what providers.dev's methodology says in public: "the
oldest age up to which every check hit, from the immediate re-send on".

### 2.2 Samples per age (S)

`MIN_SAMPLES = 2`.

- **S1.** An age **holds** when it has at least 2 on-time checks and all were warm.
- **S2.** An age **misses** when any on-time check was cold. One is enough, whatever the count.
- **S3.** An age is **thin** when it has fewer than 2 on-time checks and all were warm. It says nothing: the walk
  passes it. An age that holds after it covers it.
- **S4.** A run with no age that holds, and a thin age before its first miss (or no miss), is **held back**
  (`why_not: "thin"`): it gives no value, not 0. A 0 says that a check missed at once or at the youngest age; here
  none did.
- **S5.** Thin ages between the value and the first miss do not change the value. They are named
  (`thin_ages_s`), because the value may fall short only for them.

Why 2 (O2). One check at an age is one request: `CX3` has that at 2.5, 5 and 7.5 minutes because 11 of its 51
checks were late. Two is the smallest count that is more than one request, and the nights of 7 to 10 November 2026
were made with 2 per age on purpose (14 latest runs have at most 2 checks at every age). With 3, ten more settings
are held back and two entries lose their only value (section 7).

### 2.3 One setting per row (I)

- **I1.** A setting is `options` and `added_by_proxy`, whole: the reasoning level, the lifetime asked, who asked
  it, and every other request field a run records. `setting_id` names it (section 4.1). It is the key the builder
  already uses for `latest` (`same_setting`), without route, client and model.
- **I2.** providers.dev makes one row per entry, client and `setting_id`. Today its key is the lifetime asked and
  who asked it only, so six rows hold two settings each: Devin Nemotron (Devin CLI: reasoning medium and none; Pi:
  low and none), Devin GLM-5.3 (Devin CLI in process and as a daemon), Anthropic key Opus through the proxy (with
  and without the beta header), and two OpenRouter models (two prompt sizes).
- **I3.** The entry's value is still the lowest row of the kind of client that counts, and the page names the
  setting of that row. A row of another setting is "Counts too", with its own value.
- **I4. The run that stands.** For one route, client, model and setting, the run that gives the value is the
  newest that counts (`stands`). `latest` stays what it is: the newest. Where the newest is held back, the older run
  stands and both are published: the older with its value and its date, the newer with why it gives none. Where no
  run of the setting counts, none stands and the row has no value.

- **I5. The size and the kind of run** (the chief's decision of 2026-12-01, D3). The prompt's size band is part of
  the setting: `<6k`, `6k-16k`, `16k-48k`, `48k+`, by the whole prompt the provider counted at priming
  (`prompt_tokens`: a parity window's target, harness/agent_gateway.py's, or the median of a harness/probe.py run's
  primings). A 2.9k run and a 24k run are two settings, so two rows, and neither replaces the other. A run whose
  size is not known keeps its old `setting_id`, and a newer run of the same options at any size still replaces it
  (`latest`, and `stands` where that run counts). An arm of a side-by-side window (`parity_arm`) gives a comparison,
  not a ladder: it never stands over a run of its setting that counts, is no parity arm and checked more ages; that
  run stands, and the arm stays published as the newest run (`latest`). Test: `test/test_parity_ladder.py`, the
  Codex plan's own arm at 24k against CX1.
- **I6. Stale runs** (the chief's brief of 2026-12-02, the plan's G5). A run is **stale** when it was measured before
  2026-11-24, or went through a gateway older than Provimux 8.1.8 (CLIProxyAPI 8.0.53, Provimux 8.1.7, or a
  gateway whose version the run does not record). A stale run is **replaced, for the proof only**, once a newer run
  of its setting exists that is not stale itself, counts by the current rules and itself stands once the replaced
  runs are set aside, at any size (the size band set aside: a current 24k run replaces a stale 11k one). A newer run
  that is held back replaces nothing (Codex GPT-6.1 Sol through the Codex CLI: CX3 is held back, H1 is not
  replaced), and neither does one that a denser current run of its setting stands over (a parity arm, I5).
  (Replacing a run can only let others stand, and bringing one back only take standing from them: the builder sets
  aside every stale run with a newer current run that counts, then brings back each whose newer current runs all
  fail to stand, until none changes.) Replacement **never changes `stands` or `latest`**, which decide what is
  published: they are computed with no run set aside, so no reading leaves the publication because of it (the
  chief's brief of 2026-12-03: a stale run may be marked replaced for the proof label, and must not lose its
  published reading). Only the proof reads the standing with the replaced runs set aside: a replaced run gives
  `stale` as a reason, and its replacement is judged as the run that stands (the Devin gw arms of 2026-12-02 over
  H8, D1p and D2p, which still give their published readings). `stale` says why the run is stale and `replaced_by`
  names the newest current run of its setting that replaces it.
  Test: `test/test_proof.py` (`StaleRuns`).

A value of 0 counts, so a newer run that ended at its control does replace an older value.

### 2.4 Ages not checked (U)

- **U1. A documented lifetime** (the rule of `harness/documented_ages.py`, unchanged): a run warm at every age
  below a documented lifetime, not fully warm at the first age above it, that never checked the lifetime itself, is
  marked `unchecked_documented_age_s`.
- **U2. A jump.** `SPARSE_RATIO = 3`. A run whose next age checked after its value is more than three times the
  value is marked `unchecked_between_s: [value, next age checked]`. `meta-24h-2026-11-10/M3`: warm at 5 minutes,
  next checked at 1 hour: `[300, 3600]`. No mark on a value of 0 (`tested_from_s` already says where the run began)
  and none where the value is the oldest age checked.
- **U3. The numbers stay** (O5), as they do for U1 since 2026-11-29. A marked value is a true floor: every check
  hit up to it. The mark says why it may be short, and the page says it in words.
- **U4. The runners.** A plan with a jump between two neighbouring ages is refused (`require_dense`), as one
  without a documented lifetime is (`require_documented`). The standard ladder has none (its widest step is 2 times);
  three times allows the old 5, 15, 30 minute ladders. The first age is free: it is where the run is tested from.
- **U5. Not finished.** A run with a thin age, a jump or an unchecked documented lifetime is not finished: the
  ages it still needs are `unfinished(...)`, and a run that `continues` it takes them (the same setting; the
  builder merges the checks). So `CX3` needs 2.5, 5 and 7.5 minutes again, not its 12 hours.

### 2.5 The walk, once

`read_run(control, checks)`, over the on-time checks of the chain:

1. A control missed: the run counts, value 0, first miss 0. Stop.
2. No age: the run does not count, `no_timed_check`. Stop.
3. The ages in order. Cold check at an age: that age is the first miss; stop walking. Fewer than 2 checks, all
   warm: thin; go on. Else the age holds: it is the value so far, and the thin ages before it are forgotten.
4. No age held. A thin age was passed: the run does not count, `thin`. Else (the youngest age missed): the run
   counts, value 0.
5. An age held: the run counts, the value is the oldest age that held before the first miss. The thin ages after it
   are `thin_ages_s`. The next age checked after it more than three times the value: `unchecked_between_s`.

`test/fixtures/counting-rules.json` holds 23 cases of it, 13 of them published runs.

## 3. Before and after

"Site" is providers.dev as its public API gave it on 2026-11-29. "After" is with every default of section 7.

| Run | groundtruth today | Site today | After, in both places |
|---|---|---|---|
| **A2** `agent-gateway-2026-11-27/A2`, Pi through Provimux, Codex GPT-6.2 Astra; control 1 of 2 (with `A1`) | `all_warm_through_s` 25 min | Row 0, first miss at once, For comparison. The entry's short value is 20 min, from Codex CLI `CX2` | **0**, first miss at once. The entry stays 20 min from `CX2` |
| **DV13** `own-clients-2026-11-24/DV13`, Devin CLI, Gemini 4 Argon on Devin; control 1 of 2 | 5 min | 0, first miss at once; sets the entry's short value | **0**, first miss at once. The entry stays 0, "No safe lifetime" |
| **CL4** `logins-long-2026-11-17/CL4`, the probe through Provimux, Codex GPT-6 Luna; control 1 of 2 (with `LC4`) | none (`null`); by its ages the first miss is 2.5 min | Row 0, first miss at once, For comparison. The entry is 2.5 min from Codex CLI `CX6` | **0**, first miss at once. The entry stays 2.5 min from `CX6` |
| **DV16** `own-clients-2026-11-24/DV16`, Devin CLI, Muse Wonder on Devin; control 1 of 2 | none (`null`); by its ages the first miss is 2.5 min | 0, first miss at once; sets the entry's short value | **0**, first miss at once. The entry stays 0 |
| **CX3** `own-clients-2026-11-24/CX3`, Codex CLI, GPT-6.1 Sol; one on-time check at 2.5, 5 and 7.5 min, 1 of 3 at 10 min | 7.5 min | 7.5 min; sets the entry's short value | **Held back**, first miss 10 min. `harness-2026-11-07/H1` (same client and setting, three checks an age) stands: the entry is **5 min**, first miss 15 min, dated 2026-11-07 |
| **N1c / DV11** Devin CLI, Nemotron 3.5 Super on Devin; `N1c` reasoning medium, control 0 of 1; `DV11` reasoning none, 51 of 51 warm to 12 h | Two settings, both latest: `N1c` none (`null`), `DV11` 12 h | One row of both runs: 0, first miss at once; sets the entry's short value | **Two rows.** Reasoning medium: 0, first miss at once (`N1c`), sets the value. Reasoning none: 12 h (`DV11`), counts too. The entry stays **0**, and now says "reasoning medium" |
| **M3 / LM2** Meta Muse Spark 1.3, 24 h asked by Provimux; `meta-24h-2026-11-10/M3` (Pi) 3/3 at 5 min, 0/3 at 1 h; `logins-2026-11-17/LM2` (the probe) warm through 10 min, 2/3 at 15 | `M3` 5 min, `LM2` 10 min | Long 5 min from `M3`; `LM2` 10 min counts too. Short 7.5 min from `cpa-8.0.53/M3` | **The numbers stay**: long 5 min from `M3`, marked `[5 min, 1 h]`: "Nothing was checked between 5 min and 1 h." `LM2` 10 min, no mark. Long stays below short until a run checks the ages between |

What else moves, over all 242 runs: nothing on providers.dev. The entry of Codex GPT-6.1 Sol is the only one whose
value changes (7.5 min to 5 min). `H1` is the only run that stands without being the latest, and every setting has a
run that counts. Three runs that stand carry the jump mark (`M3`, `ember-2026-11-10/E1`, `harness-2026-11-07/H8`),
four the documented one (as today: `F1`, `R1h`, `K1-nobeta`, `P2`); none has a thin age after its value. Six rows
become twelve (I2), with no value changed.

In groundtruth's own file, `all_warm_through_s` changes on 72 of the 242 runs: `A2` (25 min) and `DV13` (5 min)
become 0, `CX3` (7.5 min) becomes `null`, and 69 runs that have `null` today, because their control or their
youngest age missed, get the 0 that providers.dev already reads there. The other 170 keep their number.

The page's sentence for Spark's long value is wrong today in another way, and the mark shows it: it reads "Every
check hit up to 5 min. The first miss came at 15 min", with the 5 minutes of `M3` and the 15 minutes of `LM2`
(finding 4 of section 8).

## 4. Where each rule lives

### 4.1 `observed.json`

At the top, the rules in force, so that a reader need not know this document:

```json
"counting_rules": {"version": 1, "control": "walk", "min_samples": 2, "sparse_ratio": 3, "revive": true,
                   "doc": "docs/counting-rules.md"}
```

On every cache run, always present (`null`, `[]` or `false` where there is nothing):

| Field | What | Rule |
|---|---|---|
| `counts` | The run gives a value | K2, K4, S4 |
| `all_warm_through_s` | **The safe value, by these rules.** A number when the run counts, 0 included; `null` exactly when it does not. Today it ignores the control and writes `null` for 0 | K2, S1 to S4 |
| `first_miss_s` | The age of the first miss. 0 = a control. `null` = no miss. New | K2, S2 |
| `tested_from_s` | The youngest age with an on-time check. New | |
| `why_not` | Why the run gives no value: `"thin"` or `"no_timed_check"`. `null` when it counts. New | S4, K4 |
| `thin_ages_s` | Ages with fewer than `min_samples` on-time checks, all warm, above the value and below the first miss; on a held-back run, the thin ages it was held back for. New | S4, S5 |
| `unchecked_between_s` | `[value, next age checked]` where that age is more than `sparse_ratio` times the value. New | U2 |
| `unchecked_documented_age_s` | As today; from now on always present, `null` where there is none | U1 |
| `setting_id` | 12 hex digits: the SHA-256 of the canonical JSON of `[options, added_by_proxy or {}]`. New | I1 |
| `stands` | The run gives its setting's value: the newest of its route, client, model and setting that counts. New | I4 |
| `stale`, `replaced_by` | Only on a stale run: why it is stale, and the newer current run of its setting that replaces it for the proof (absent when none does); neither changes `stands` or `latest` | I6 |
| `tools_missing` | Only where a version the run's client needs is not recorded: `{key: why}` | docs/proof.md |
| `proof` | Whether the value meets the owner's bar: `met`, `clients_present`, `clients_missing`, `reasons` (cache runs only; `limits` rows carry none) | docs/proof.md |
| `latest` | As today: the newest of its route, client, model and setting | |
| `last_warm_s`, `first_all_cold_s`, `control`, `checks`, `late_excluded` | As today: raw counts, read by no rule here | |

`all_warm_through_s` keeps its name and its place as the file's safe value, and changes for the runs the rules
change (section 3: `A2` and `DV13` to 0, `CX3` to `null`, 69 runs from `null` to 0).

The builder computes all of it in one place: `summarize` gives way to `counting_rules.read_run`, and the loop that
sets `latest` also sets `setting_id` and `stands`. The refusals stay where they are: the manifest's rules, the
own-client rule 9, the ladder's start, the audit gate.

### 4.2 What providers.dev reads, and what it drops

It reads, per run: `counts`, `all_warm_through_s`, `first_miss_s`, `tested_from_s`, `why_not`, `thin_ages_s`,
`unchecked_between_s`, `unchecked_documented_age_s`, `setting_id`, `stands`; and `counting_rules` once.

It drops (in the original v1 per-run hand-off; superseded for cache lifetimes by the pooled rule below):

| Where | Today | After (v1 hand-off) |
|---|---|---|
| `src/core/cache.ts`, `evaluationLifetime` | Walks the control and the ages itself | Returns what the evaluation carries from the run. `null` when `counts` is false |
| `src/core/resolve.ts`, the loop over `observed.cache` | Takes the `latest` runs | Takes the runs that are `latest` or `stands` |
| `src/core/resolve.ts`, `controlMissed` and the `lifetime-differs` warning | Compares its own walk with groundtruth's number, except where the control missed | Gone: there is one number. `src/core/schema.ts` refuses a run that contradicts itself instead (`counts` false with a number, a value above 0 that is not below its first miss, `stands` on a run that does not count) |
| `src/core/cache.ts`, `cacheLifetime`, the row's key | Profile, lifetime asked, client, kind, who asked | Profile, client, kind, `setting_id`. A row's members are the runs that stand (in v1; under the pooled rule below, `chosen` reflects `activePool` and the profile's `measured_s` comes from `pooledLifetime`, without requiring `stands`) |
| `src/core/safe.ts`, `measuredLifetime` | Counts every evaluation its own walk gives a value | Counts the evaluations with `counts` and `stands` (in v1; under the pooled rule below, reads the binding pool from `activePool` / `pooledLifetime` across all counted eligible runs, without requiring `stands`) |

The table above reflects the original v1 per-run hand-off. What `providers.dev` keeps, because these are about
the entry and across runs rather than about a single run: which entry a run lands on, the retention profile
(`profileOf`), which kind of client counts (`countingKind` for limits; for cache lifetimes, `activePool` /
`pooledLifetime` pools all counted eligible runs across client kinds on logins — including non-standing parity
arms, without requiring `stands`), whether a documented lifetime is contradicted, and — across runs — the
published pooled safe lifetime (`rely_on_s`), `hit_rate_inside`, and any proven-lower client per
[`/docs/methodology/#pooled-lifetime`](https://providers.dev/docs/methodology/#pooled-lifetime).
Per-run facts (`counts`, `all_warm_through_s`, `first_miss_s`, `stands`, `stale`, `replaced_by`) remain decided
once in `harness/counting_rules.py` and `scripts/build_observed.py`, and are never re-decided per run by
providers.dev.

The API grows and nothing in it changes type (a minor step from 1.11.1, with the structure record):

- every cache evaluation gains `counts`, `lifetime_s` (number or `null`), `first_miss_s`, `tested_from_s`,
  `why_not`, `thin_ages_s`, `unchecked_documented_age_s`, `unchecked_between_s`, `setting_id` and `stands`;
- every measured lifetime item gains `setting_id` and `request_settings` (the whole setting, for the row's words);
- providers.dev's build reads `counting_rules`, as groundtruth gives it, so that the methodology prints the 2 and
  the 3 from the data and has no number of its own (API v3's `/api/v3/meta` does not carry it).

A held-back evaluation is in no lifetime item, as an evaluation with no age is today: `lifetime_s` of an item stays
a number.

## 5. What the pages say

Fixed words, from the fields; a page works nothing out.

| Case | Where | Words |
|---|---|---|
| A control missed (`first_miss_s` 0) | The band's line, as today | "A check missed when the prompt was sent again at once." The control's cell shows the share (50 %, 1/2) |
| Held back, thin (`why_not: "thin"`) | Under *Other evaluations*, the evaluation's line | "Held back: only one check was on time at 2.5 min, 5 min and 7.5 min. One check per age is not enough." Its results by age stay beside it |
| The row's value is an older run's (`stands`, not `latest`) | The row, under its date | "A newer evaluation of 2026-11-24 is held back." |
| No run of the client's setting counts | The band, one line | "Codex CLI was evaluated on 2026-11-24 and is held back: one check per age is not enough." |
| Thin ages after the value (`thin_ages_s`) | Under the row | "5 min and 7.5 min had one on-time check each, which is not enough to count." |
| A documented lifetime not checked | Under the row | "60 min was not checked." |
| A jump (`unchecked_between_s`) | Under the row | "Nothing was checked between 5 min and 1 h." |
| More than one setting on the entry | Each row's label; the band's line | "Devin CLI · reasoning medium". "The lowest of 2 settings: reasoning medium." |
| A control hit and no age | *Other evaluations*, as today | "In no lifetime" |

The mark of a held-back evaluation is "Held back", never "Not counted". The methodology gains one paragraph under
*Cache lifetimes* (the control, two checks an age, held back, the two marks) and one sentence under *Cache
evaluations* (a row is one client with one setting, reasoning included); its sentence "the lowest across
evaluations" stays true.

## 6. The work, in order

Each task names its test. G1 to G3 are groundtruth's, S1 and S2 the site's, M1 to M3 measure.

| # | Task | Its test | After |
|---|---|---|---|
| G1 | `harness/counting_rules.py`: fill `read_run`, `setting_id`, `standing` (the frame is on this branch) | `test/test_counting_rules.py`: every case of `test/fixtures/counting-rules.json` (`cases`, `settings`, `stands`), and `read_run` with `control_rule="gate"`, `min_samples=3` on the cases section 7 names | |
| G2 | `scripts/build_observed.py` writes the fields of 4.1; `observed.json` rebuilt; the README's `observed.json` section, with the kind order corrected (finding 1) | `test/test_build_observed.py`: a manifest of made runs gives each field; over the real file: `A2`, `DV13`, `CL4`, `DV16` are 0 with `first_miss_s` 0; `CX3` `counts` false, `thin`, and `H1` `stands`; `N1c` and `DV11` differ in `setting_id`; `M3` has `unchecked_between_s` `[300, 3600]` and `LM2` none; exactly one run stands for every setting with a run that counts. `build_observed.py --check` in CI | G1 |
| G3 | The runners: `jumps`, `require_dense`, `unfinished`; every planner calls `require_dense` beside `require_documented` (`src/schedule.ts`, `harness/probe.py`, `agent_gateway.py`; not `parity.py`, see below); `scripts/documented_age_gaps.py` lists thin ages and jumps too | The `dense` cases of the fixture in Python and in `test/schedule.test.ts`; a dry run of each runner refuses the plan `5m, 1h, 4h, 24h`; `unfinished` of `CX3` is 2.5, 5 and 7.5 min | G1 |
| S1 | The site reads the fields (4.2): schema, `resolve.ts`, `cache.ts`, `safe.ts`; the API's new properties and its structure record | `tests/resolve.test.ts`: a made file gives the seven cases of section 3; a run that contradicts itself is refused; no `lifetime-differs` is raised. The contract test (fixed keys). `npm run check` | G2 on GitHub's `main` |
| S2 | The pages and their markdown: the words of section 5; the methodology | `tests/pages.test.ts`, `tests/agents.test.ts`; the entries of section 3 looked at in a browser | S1 |
| M1 | `CX3`'s thin ages: a run that continues it at 2.5, 5 and 7.5 minutes (about a dozen requests on the Codex plan) | `CX3` (the chain) counts; `H1` no longer stands | G3 |
| M2 | Meta Spark with 24 h asked, on the standard ladder to 1 hour | `unchecked_between_s` is `null` on the run that stands; long is not below short, or a miss says why | G3 |
| M3 | The other marked runs, as their own specs reach them (`F1`, `R1h`, `E1`) | No run that sets a value carries a mark | G3 |

`harness/parity.py` does not call `require_dense`: its ages are a pair's, around the documented lifetime, and 7 of its plan's 17 pairs would be refused (5 to 30 minutes, 5 to 20). From 2026-11-30 a window's `own`, `pi` and `gw` arms are published as cache runs (`docs/cache-parity.md`, section 7, amended): read by these rules like any run, tested from their youngest age, with the jump mark (U2) where it applies.

G2 can land before S1. Between the two, the site still publishes its own walk, and its build raises one warning
(`lifetime-differs` on `CX3`: its walk says 7.5 minutes, the file says none); no published value changes until S1.
M1 to M3 send requests and need the chief's word.

A different choice in section 7 changes a constant in `harness/counting_rules.py`, the fixture cases named there,
and one line of words. It moves no task.

## 7. The owner's choices

**O1. What a missed control does.** Default: it ends the run at once (K2). The other way (the gate): a run counts
when one control hit, and a missed one is shown and ends nothing. That way `A2` is 25 minutes (tested from 25
minutes, 1/3 at 35), `DV13` is 5 minutes and sets Devin Gemini 4 Argon's short value (0 today), `CL4` and `DV16` stay
0 with the first miss at 2.5 minutes, and the site's methodology changes its public sentence. Recommended: the
default, for the reasons under K. Constant `CONTROL`.

**O2. On-time checks an age needs.** Default: 2. With 3: `CX3` is held back all the same, and so are ten more
settings whose youngest age has 2 checks: Devin GPT-6.1 Terra loses its only value (30 minutes, `H10`) and Meta Ember
its short one (5 minutes, `E1`); the other eight rows lose theirs with no entry's value changed (`L1b`, `L2`, `H8`,
`D1p`, `D2p`, `D4p`, `D7p`, `N1p`). Recommended: 2 for what is published, 3 as what every run plans. Constant
`MIN_SAMPLES`.

**O3. The newest run of a setting is held back.** Default: the older run that counts stands (I4): Codex GPT-6.1 Sol
shows 5 minutes from `H1` of 2026-11-07, with `CX3` beside it as held back. The other way: nothing older stands.
Then Codex CLI has no value for the model, the site's order goes on to the proxies, and the entry shows 0 from the
probe's `CL1`, a 2,700-token prompt, which the inventory's I-09 says is cold for its size. Recommended: the default.
`H1` is older and from before the own-client rules; its date is on the row, and M1 replaces it. Constant `REVIVE`.

**O4. Several settings on one entry.** Default: the lowest row of the kind that counts is the value, and names its
setting (I3). So Devin Nemotron stays 0, because with reasoning medium the re-send at once was cold (`N1c`; Pi's
`D11p` with reasoning low shows the same), and the page says 12 hours for reasoning none beside it. The other way:
each client has one default setting, which alone gives the value, and the others are for comparison. No run records
which setting is a client's default, so that needs a field in the manifest and a decision per client. Recommended:
the default now; the other way is a later design if the owner wants a value "as the client ships".

**O5. A value short of an age that was not checked.** Default: published, with the mark (U3). The other way: a
marked run is held back. That would lift Meta Spark's long value to 10 minutes (`LM2`), leave Meta Ember without a
short value (`E1` is its only short run), and take the value from `F1` and `R1h`, the two other marked runs that set
a value today: their entries would then show what else states one. Recommended: the default. A floor is true and worth
publishing, the documented-age rule already works this way, and the cure is the missing ages (M2, M3).

Decided here and not the owner's: `all_warm_through_s` follows the rules (it is the file's safe value, and two safe
values in one file is the fault this design removes); the jump is three times; a held-back run stays in `cache`, not
in `excluded` (its ages past the thin ones are sound, and the page shows them).

## 8. Found on the way

1. **The kind order is written two ways.** groundtruth's README and a comment in `build_observed.py` say that on a
   login the kinds count in the order direct, own client, proxy. providers.dev applies own client, direct, proxy
   (`kindOrder` in `src/core/safe.ts`), and its methodology says so. The site's is the rule; groundtruth's text is
   wrong. Rework: one sentence in each, in G2. It costs nothing and removes a second statement of a rule.
2. **No page says a documented lifetime was not checked.** `unchecked_documented_age_s` has been in `observed.json`
   since 2026-11-29; no branch of the site reads it (nor `prompt_tokens`, nor `not_counted`). S1 and S2 read the
   first; the other two belong to their own specs.
3. **Two rules for "late".** The TypeScript probe and `agent_gateway.py`: more than 30 seconds or 10 % of the age.
   `harness/probe.py`: more than 1.1 times the age plus 90 seconds. And only the TypeScript probe primes an overdue
   sample again; the two Python runners lose it. "On time" in this design is each harness's own rule. One rule
   would be a design of its own; `CX3` lost 11 of 51 checks to it, so it is worth one.
4. **The band's sentence joins two runs.** On the site the measured statement's `value` is one evaluation's and
   its `below` is the youngest miss of any evaluation of the kind, and `restsOn` prints them as one sentence (Spark
   long: 5 minutes of `M3`, 15 minutes of `LM2`). Rework, in S2: the sentence gives the named evaluation's own first
   miss (`first_miss_s`), and `below` stays in the API as it is. It buys a sentence that is true of one run.
5. **The transition raises one warning** (section 6): `lifetime-differs` on `CX3`, between G2 and S1.
6. **The local checkout of groundtruth is behind.** Its `main` is 37 commits behind the server's; this design was
   read and written from the server's `main` (`17ba787`) in a worktree of its own. Nothing was pulled.
