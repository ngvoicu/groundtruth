# The working-day benchmark: design

A design, of 2026-12-02. Nothing here is built yet, and nothing was sent to a model to write it. It turns the
working day measured on 2026-12-01 ("run 1") into a standing benchmark: the same scripted day, run on several models
and routes, in several arms side by side, published on providers.dev with its method and its raw data.

**What it measures.** One person's working day with a coding agent: 56 messages over 9 hours 10 minutes, with a
coffee, a stand-up, lunch, a teammate, a client call and a side session. For each arm: what the day cost at list
price, which breaks its cache survived, what it compacted, and what it still remembered.

**What was read.**
- Run 1: its raw files (four arms, 629 requests), its report and its plan; the scripts that ran it, which are not
  in this repository yet (section 3.7).
- groundtruth at `69f36ff`: `harness/parity.py`, `harness/day.py`, `harness/clients.py`,
  `docs/counting-rules.md`, `docs/cache-parity.md`.
- providers.dev: its API on 2026-12-02 (dataset `aaaeeb1260bba29a`, generated 2026-12-01 22:42 UTC), its reading
  rules (`/docs/api/#reading`, R1 to R8), and the rules of its site.

**The files of this design.**

| File | What it fixes |
|---|---|
| `docs/benchmark/working-day.md` | This document: the method, the matrix, the harness, publication, the tasks |
| `plan/workday/working-day-1.0.json` | Scenario 1.0: run 1's day as data, every message as it was sent |
| `docs/benchmark/schema/workday-scenario.schema.json` | The shape of a scenario |
| `docs/benchmark/schema/workday-run.schema.json` | The shape of a run's record, `run.json` |
| `docs/benchmark/schema/workday.schema.json` | The shape of `workday.json`, the file providers.dev reads |
| `harness/workday*.py`, `scripts/build_workday.py` | The harness's frame: modules and signatures, no behaviour |

## 0. The decisions

| # | Question | Decision |
|---|---|---|
| 1 | What is a version | The scenario file. `major.minor`: anything that changes what an arm is sent or how it is scored is a new major; a new arm is a new minor. Runs are compared only inside one major |
| 2 | What may change inside a version | The model and route, the start time (08:00 to 11:15), the released versions of the tools, the prices, which arms run |
| 3 | The arms | A plain Pi (the baseline), N Pi with pi-cached-compaction, K Pi with pi-cache-keeper, KP the same through Provimux, C the vendor's own client. A key route runs A, N, K, KP and C where the vendor's client takes the key; through December 15, 2026, a subscription's day ran C, K, and KP; starting December 23, 2026, it runs A, K, and KP so the day has a baseline for comparison |
| 4 | The clock | All arms of a run on one clock, one credential, each in its own home and clone. An arm is never run later and added |
| 5 | Prices | providers.dev's list prices read at the run's start and stored with the run, applied per request by R3 to R5. A subscription is counted at its reference price, with the plan's meter read before and after the run |
| 6 | A cache miss | A request that read less than half of what its session had just sent. Judged per request; a break's outcome is its first request's. A miss is "explained" when the idle time was longer than the lifetime in effect |
| 7 | Noise | A calibration run of four identical arms gives the spread `s`. Two arms of one run differ when their totals are more than `M = t × √2 × s` apart, never under 5%; 10% until the first calibration. A standing difference needs two runs on different days |
| 8 | Recall | 9 fixed questions, each right, wrong or declined, by a rule where one can decide and by hand otherwise, every answer published. Two arms differ on recall only by 2 questions or more |
| 9 | An arm that fails | Published as it ended, with the failure's category and HTTP status, never the provider's words. The other arms stand. Nothing is re-run to replace a number: a second run is a second run |
| 10 | Through Provimux | Three checks per run, each published: KP no dearer than K beyond the margin, no break KP came back cold from and K warm, no unexplained miss in KP |
| 11 | The harness | In groundtruth: one command per run, `--dry-run` prices it and sends nothing, `--go` runs it. Released packages only, pinned by exact version |
| 12 | The dry run's price | Run 1's requests replayed at the target's prices and cache lifetime: an expected figure and a ceiling. A run is approved by its ceiling |
| 13 | The data | `results/workday/<run>/`: the raw files, `notes.json` (the only hand-written file) and `run.json`, built from them. `workday.json` at the root, built from every run, is what providers.dev reads |
| 14 | Published JSON data | Yes. Static snapshot at `/data/benchmarks/working-day.json` (API v1 was retired on 2026-12-07); each run's JSON keeps the margin it was made with, while the pages apply the scenario major's current margin from `workday.json` to every run of that major |
| 15 | The pages | `/benchmarks/working-day/`, `/benchmarks/working-day/runs/<run>/`, `/benchmarks/working-day/methodology/` |
| 16 | One level, one settings file | An arm keeps one cache retention level and one settings file from its first request to its last. Levels are compared as variants in one run, or as runs. An arm that changed either is in no comparison (section 1.2) |
| 17 | Keep-warm | Not a variable of the benchmark. K's 240 minutes is above the longest break, and the number of refreshes is the tool's own: about the write price over the read price, whatever the context's size |
| 18 | A candidate setting | Released first, off by default; tested as a settings variant of an arm on the same pinned version, against its parent, and turned on only when two runs on different days agree. Arm D, pi-cache-keeper as installed, is the parent of what acts on a cold cache (section 1.9) |
| 19 | Version 2 | The night: the same day, the sessions closed at 20:25, then the next morning at 08:00, inside OpenAI's 12 hours. The 12-hour level runs as variants beside the 30-minute arms. Parallel sessions are version 3. A price-tier day is not planned: Claude Haiku 5.5 crosses its tier in version 1 |
| 20 | OpenAI's 12-hour cache | Two things are not known and are measured first, for at most $10: whether a read restarts the 12 hours, on which version 2's night depends, and what 12 hours asked late bills, on which nothing depends now (section 5.2) |
| 21 | The cadence | Seasons of three months. Two headline cells monthly, the others once a season, and one run after a release that touches caching, at most one every two weeks |

## 1. The method

### 1.1 The scenario is data, with a version

A scenario is one file, `plan/workday/<id>-<major>.<minor>.json`, by `workday-scenario.schema.json`. It holds:

- **the work**: a public repository at one commit, the commands that prepare a clone, the task;
- **the steps**: each user message whole, its session (`main` or `side`) and its time in minutes from the first;
- **the breaks and the timeline's named points**;
- **the recall questions** with their answers and scoring rules;
- **the arms**: what each installs and the settings it changes from the defaults;
- the thinking level, and the context size at which an arm that compacts when full does so.

A run records the scenario's id, version and the sha256 of the file it ran.

**Scenario 1.0 is run 1's day**: `plan/workday/working-day-1.0.json`, written from the script that ran on
2026-12-01, every text unchanged. 56 steps: 51 to the main session (9 of them recall questions), 5 to the side
session. Eight breaks:

| Break | Between the steps' times |
|---|---|
| coffee | 21 min |
| stand-up | 30 min |
| bathroom | 12 min |
| lunch | 136 min |
| a teammate | 27 min |
| a client call | 54 min |
| the last coffee | 22 min |
| the side session, left alone | 85 min |

The idle time an arm really had is measured from its own requests, and is shorter by the time its last answer took.

**A step is sent at its time, or as soon as the arm's previous step has settled if that is later.** A person waits
for the answer.

**What may change without a new version.** These are recorded with each run and are what a run is about:

- the main and the side model, and the route;
- the start, from 08:00 to 11:15 local, so that the day ends inside the day rule (run 1 started at 11:00);
- the released versions of Pi, the extensions, Provimux and the vendors' clients;
- the prices;
- which of the scenario's arms run.

**What makes a new major version.** A step's text, order or time; the repository's commit; a break; a recall
question, its answer or its scoring; the thinking level; the compaction point; an existing arm's settings; the
definition of a miss or of the margin. Totals of two majors are never put in one table.

**What makes a new minor version.** A new arm. The arms that existed keep their numbers.

**The compaction point is a number of tokens, not a share of a window.** Run 1 showed why: K's "50%" was 136,000
tokens by Pi's catalog and 461,000 by providers.dev's window for the same model. Scenario 1.0 says 136,000 tokens.
Arms that have no such setting (A, N, C) compact by their own rules.

### 1.2 The arms

| Arm | What runs | Changed from the defaults |
|---|---|---|
| A | Pi alone. The baseline | nothing |
| D | Pi with pi-cache-keeper as installed (from scenario 1.1) | nothing |
| N | Pi with pi-cached-compaction | nothing |
| K | Pi with pi-cache-keeper | `keepWarmMinutes: 240`, `compactAtTokens: 136000` |
| KP | Arm K with pi-provimux, through a scratch Provimux as released, holding the same credential | as K |
| C | The vendor's own client alone: Claude Code on Anthropic's routes, the Codex CLI on OpenAI's | nothing; its thinking level set to the scenario's |

**One level, one settings file, the whole run.**
- An arm's settings are written before its first request and are not touched until its last. The runner keeps the
  file's sha256 from the start and compares it at every break and at the end.
- An arm keeps **one cache retention level**: every request of a session asks the cache for the same thing, from
  the first to the last. Nothing switches a level during a session, for a break or for the night; pi-cache-keeper
  0.12 itself sends no refresh or summary whose lifetime differs from the one it was quoted at.
- **Levels are compared as variants** in one run (section 1.9), or as runs. They are never compared inside one arm.
- An arm whose settings file changed, or one of whose sessions asked for more than one level, is `partial` from
  that moment and is in no comparison. Run 1 was made before this rule: its K and KP got a setting at 13:35 and
  keep their comparison, with that as a caveat (section 9).

**Keep-warm is not a variable.** No arm or variant differs by how long or how often it keeps warm.
- K's `keepWarmMinutes: 240` is a time limit above the scenario's longest break (136 minutes), the same on every
  route and in every version.
- The number of refreshes is the tool's own rule: as many as one cache miss pays for. A miss costs the context at
  the write price less the read price, and a refresh costs it at the read price, so the count is about the write
  price over the read price, less one, **whatever the context's size**. It needs no tuning per model or per day.

  | Model, at its level | Refreshes one miss pays for | They cover about |
  |---|---|---|
  | GPT-6.2 Astra, GPT-6.2 Sol, GPT-6.1 Terra, 30 minutes | 24 | 12 hours |
  | GPT-6 Luna, 30 minutes | 11 | 5 hours |
  | Claude Opus 5.5, Sonnet 5.5, 1 hour | 39 | a day and a half |
  | Claude Fable 5.2, 1 hour | 79 | three days |
  | Claude Haiku 5.5, 1 hour | 19 | 19 hours |
  | Claude Opus 5.5, Sonnet 5.5, 5 minutes | 24 | 2 hours |

  At 30 minutes and at an hour every break of season 1 ends before either limit: the longest is 136 minutes. At
  5 minutes lunch does not. On 2026-12-23 K kept Claude Opus 5.6 at 5 minutes: it sent the 23 refreshes its log gives
  as the limit, stopped after about 1 h 45 min, and the 2 h 16 min lunch ended cold. The run records, per break, the
  refreshes sent and what they cost.

**Per route:**

| Route | Arms | Why |
|---|---|---|
| A key (OpenAI, Anthropic, OpenRouter) | A, N, K, KP, and C where the vendor's client accepts the key | The full comparison, on money |
| A subscription (Claude, Codex) | A, K, KP (C, K, KP through 2026-12-15) | Through December 15, 2026, a subscription's day ran C, K, and KP; starting December 23, 2026, it runs A, K, and KP so plain Pi gives the day a baseline against Pi with the stack, direct and through Provimux. Three arms keep the plan's meter for its owner |
| Devin | not in season 1 | Pi has no provider for it, so only C and KP could run, and the Devin CLI reports no cached tokens on GPT models |

**K on the Codex subscription has one setting more, `transport: sse`.** pi-cache-keeper refreshes a direct Codex login
only over SSE. A keeps Pi's default, WebSocket first, so on that route K and A differ by the extension and by the
transport, and a result must say so.

An arm that cannot run on a route is listed as not run, with the reason, every time (section 1.8). On the OpenAI key
C is attempted with one request at each run: OpenAI refused Codex on this organisation's keys on 2026-11-30 and
2026-12-01, and the page says so until that changes.

**One clock, one credential, apart in everything else.** Every arm of a run starts on the same schedule, with the
same key or the same login, on the same machine. Each has its own home folder, client state, sessions, temporary
folder and clone, so its system prompt names its own working folder and no arm reads another's cache. The report
checks it: the first request of every session must read 0 tokens from the cache (run 1: 0 in all eight sessions).
A run where one does not is published with that as a caveat.

**Recording stays inside the client.** Pi's arms record every request with `harness/parity_recorder.ts`, an
extension that only observes. Run 1's plan found that a recording proxy in front of the provider changed what
pi-cache-keeper did, so no proxy stands between a client and the provider. C's usage comes from the client's own
records, as `harness/clients.py` reads them.

### 1.3 Prices

**List prices, from providers.dev, on the run date.** At its start the run reads the provider's v3 readings from
`https://providers.dev/api/v3/readings/{provider}` (pinned against `https://providers.dev/api/v3/meta` for snapshot
consistency: `contract_version`, `dataset_version`, and `generated_at`) and stores what it needs of them in the run:
`dataset_version`, `generated_at`, and per entry the rates in effect, the price by size and the safe cache
lifetimes. A run's dollars are never worked out again from later prices; the tokens are published, so anyone can.

**Per request, by the reading rules.**
- The price by size of that request (R3): its input tokens, cached ones included, choose the tier.
- A dated change (R4) by the request's own time.
- The cache-write rate of the lifetime the answer reported writing, else the one the request carried, else the
  entry's default (R5). On Anthropic's routes the request carries it as its breakpoints' `cache_control.ttl`, which
  the recorder keeps (`cache_ttl`): a 1-hour request whose answer gives no split by lifetime is priced at the
  1-hour rate, and so is a keep-warm refresh of its session.

The decision tables from `/api/v3/readings/{provider}` are evaluated directly by `harness/workday_price.py` and held
offline to every worked example in `/api/v3/examples.json` (pinned in `harness/reading-examples.pin.json`). Entries
whose price providers.dev flags promotional (`price.promotional: true`), with an active introductory price, or with a
dated or time-of-day price change falling inside the run's day, are refused. A price's `conditions` are words for
people: they never refuse an entry on their own.

**A subscription** is counted at its entry's reference price (`billing: reference`, `price_from` naming the API
entry), which is the API list price of the same model. It is labelled as a reference, never as what the plan costs.
The plan's own meter is read before the first request, at every break and after the last, as a guard (the reserve,
other use of the account). Its readings are never published, not even as an empty field (the owner, 2026-12-02):
they stay in the run's private records, outside the repository.

**What is in a total.** Everything the arm sent between the day's first and last step: its steps, its keep-warm
requests, its compactions, and the four extra recall questions an arm is asked after a compaction (6 cents in each
of run 1's three compacting arms). Those four are also published apart (`after_compaction_recall_usd`).

### 1.4 What a cache miss is

Judged per request, in each session, against the session's previous request. `P` is a request's whole prompt as
the provider counted it: uncached, read and written tokens together.

| Outcome | When |
|---|---|
| `first` | The session's first request. Not judged |
| `rewrite` | The prompt is under half of the previous one: the context was replaced (a compaction, a new conversation). Not judged; what it wrote is the price of the new context |
| `hit` | It read at least half of the previous request's prompt from the cache, and at least 500 tokens |
| `miss` | Anything else. A partial read is a miss, with what it read |
| `not_reported` | The route's answers report no cached tokens. Unknown, never counted either way |

- **What a miss cost**: the tokens it could have read and did not, at the write rate less the read rate.
- **A break's outcome** is the outcome of the session's first request after it. What the arm sent during the break
  (refreshes, a compaction) is the break's `spent_usd`. A refresh that missed is a miss too.
- **Explained or not.** The lifetime in effect is providers.dev's safe lifetime, on the run date, for the lifetime
  the request asked (R5). A miss after an idle time longer than that is explained. A miss inside it is
  **unexplained**, and is listed on the run's page with its time and tokens. Run 1 has one: KP at 19:50, 18 minutes
  idle, 8,431 of 64,203 tokens read.
- **At the edge.** A break whose idle time is within 10% of the lifetime is marked `edge`: either outcome is the
  backend's, and says nothing about the arm. Scenario 1.0's stand-up is one on a 30-minute cache (every arm of run
  1 stayed warm through it).

The half-and-500 rule is groundtruth's rule for a warm check, used here unchanged.

### 1.5 Noise, repeats, and the margin

A total is not exact: the model answers each arm differently, so contexts drift apart, and a best-effort cache
misses at random. Run 1 gives a first reading. Until 12:09 its four arms had been treated alike, and their totals
stood at $2.78, $2.76, $2.94 and $2.79: a standard deviation of 3.0% of the mean, over the first third of the day.

**The calibration run.** Four identical arms (A four times), one clock, one key, the whole day. Its spread `s` is
the standard deviation of the four totals as a share of their mean. At least one is run per scenario major, on a cheap
model that works like the dear ones (GPT-6.2 Sol, about $13), and again when a season's first calibration is older
than six months. Calibration runs of one major are pooled. A calibration run is not a comparison: its record carries
no `comparisons` and no `through_provimux` checks, and its index row carries no `baseline`, `pct`, `verdict` or
`latest` flag.

**The margin.** Two arms of one run are called different when their totals differ by more than

`M = t × √2 × s`

where `t` is Student's 97.5% point for the calibration's degrees of freedom (3.18 for four arms, 2.45 for eight).
`M` is never under 5%, and is 10% until the first calibration exists. With `s` at 3%, one calibration gives 13.5%
and two give 10.4%. Inside the margin the page says "not told apart", with both numbers.

**Each `run.json` keeps the margin it was made with; the pages and standing differences use the current margin.** The
runner writes into the manifest, before the first request, the calibration runs of the major the repository holds then
and the margin they give (`noise`); the report copies them into `run.json` and never works them out again, and the
validator holds the record to the manifest. A calibration made later leaves earlier `run.json` records unchanged.
`workday.json`'s `noise` per major holds the newest pooled calibration, and both the site's pages and `workday.json`'s
`standing` differences apply that current margin to every run of that major, earlier ones included.

**What the margin assumes**, said on the methodology page: that an arm with an extension is as noisy as plain Pi,
and that one model's spread holds for another. Neither is known; an arm whose single compaction lands a step
earlier or later may spread more, and a calibration rests on one model, one access method and four plain Pi runs on
one day.

**Repeats.** A run stands on its own, labelled as one run. The index states a standing difference between two arms
on a model and route only when two runs on different days, of the same major, show it beyond the margin in the same
direction. Season 1 repeats its two headline cells (section 2).

**Between runs.** Totals of different runs are shown side by side and never called different by the margin: the
day, the versions and often the prices differ.

**Misses are compared one by one**, not by a margin: a break is warm or cold.

### 1.6 Recall

Scenario 1.0 asks 9 questions from memory, without tools: 4 after lunch and 5 at the end, over 8 facts. Each fact
lies past the first 2,000 characters of a tool result the script made the arm read, or is a decision of the
morning; one is a control that lies inside the first 2,000 characters. An arm that compacted is asked 4 of them
once more at its next step.

**Each answer is right, wrong or declined.**

| Key | Scored |
|---|---|
| `fixed`: the same answer in every arm | By rule. Right when one of the key's `accept` patterns matches. Declined when none does and a `decline` pattern matches. Wrong otherwise. An answer that matches and also holds a second, different value of the same kind (`shape`) goes to scoring by hand |
| `from_arm`: read from the arm's own records | By hand, against the arm's own record: its first test run's totals, its own PLAN.md. Run 1 showed the need: two arms saw 45 skipped tests and two saw 56, and each remembered its own |

- A hedged answer that states the right value and no other is right.
- Every score carries `by` (`rule` or `hand`), the key it was scored against and, by hand, a note. The hand scores
  are written in the run's `notes.json`.
- Every answer is published, cut at 1,000 characters in `run.json` and whole in the arm's `steps.jsonl`.

**The score** is the count right of the 9, with wrong and declined apart; the extra questions are a second count.
Two arms differ on recall only by 2 questions or more in one run. In run 1 the arms differ by one (A 9 of 9, the
others 8), which is published as it is and called no difference.

### 1.7 Through Provimux, no worse than direct

Each run with K and KP publishes three checks and one word, `holds`:

1. **The total.** KP's is not above K's by more than the margin.
2. **The breaks.** There is no break after which KP missed and K hit.
3. **The misses.** KP has no unexplained miss.

In its own record (made under the provisional 10% margin), run 1 fails all three: $8.91 against $7.39 (+20.52%), cold
after lunch, the client call, the side session's idle gap and the last coffee, and one unexplained miss. Under the
20.75% margin measured on 2027-01-02, the total check passes by 0.23 percentage points while the breaks and misses
checks still fail and Through Provimux still does not hold.

A difference of "about 5%" between two arms cannot be shown by one run while the spread is near 3%. Checks 2 and 3
are exact, and they are what a single run can prove.

### 1.8 When something does not run

- **An arm that never starts** (the provider refuses the credential, the client is missing): `not_run`, with the
  reason. The other arms run and stand.
- **A failure is published by its category, never in the provider's words.** A refusal can carry a plan's quota
  ("5-hour limit: 73% used"), and the site publishes none, so no public file tries to filter one out of the words:
  an arm's `reason` and `evidence`, a step's `error` and `reason`, `not_run` in `notes.json`, the events and the
  day's log carry one of `rate_limited`, `plan_limit`, `billing`, `auth`, `provider_error`, `timeout`, `client_exited`,
  with the HTTP status when known (`rate_limited (HTTP 429)`; `client_exited` carries no HTTP status), and, where a
  person wrote one in `notes.json`, the provider's error
  code (letters and underscores, no figure: `auth: codex_byok_restricted_by_api_credit_promo`). The provider's or
  the client's own words go to `<client-home>/workday/<run>/failures.jsonl` only, private. The validator and the
  site's schema accept nothing else in those fields.
- **A step that fails** is recorded as failed, and the arm goes on. An arm with more than two failed steps, or any
  step never sent, is `partial`.
- **An arm that stops** (a crash, an exhausted plan, an outage): `partial`. Its steps up to then are published with
  the total so far, and it is in no comparison.
- **The baseline is not `ran`**: the run is published, has no comparison, and does not count for the index.
- **The day ends** (nothing is sent from 20:30): the steps left are `skipped`, each with that reason.
- **The meter reaches the reserve** on a subscription: the run stops as above.
- **A run is never mended.** No arm is run later and added, and no step is sent again. A second run is a new run,
  and both stay in the index, where `latest` marks the newest that counts.
- **Every arm of the route is always in the table**, in the order A, N, K, KP, C, whatever it shows.

What did not run is written by hand in the run's `notes.json` and published in `not_run`; what a reader must know
before comparing the run (a setting changed during the day, a known gap of a version) in `caveats`.

### 1.9 Testing a candidate setting

The benchmark can decide whether a behaviour a tool does not have by default should become its default. "Released
software only" stays whole:

- **The candidate is released first, switched off.** It ships in an ordinary release of the package as a setting
  that is off by default and documented as experimental. A pre-release, a branch build or a local path is never
  measured: the pins rule of section 3.3 does not bend for a candidate.
- **A candidate arm is a settings variant.** It is an arm of the scenario with `variant_of` naming its parent and
  `tests` saying what it tests and how it is decided, written before its first run. It installs the same packages
  at the same pinned versions as its parent and differs only by the settings its profile adds. The harness refuses
  a variant whose parent is not in the run, or whose versions differ from its parent's.
- **One candidate per arm**, so a difference has one cause.
- **The parent is the arm in which the candidate acts.** Arm K keeps its cache warm for four hours and compacts at
  136,000 tokens, so a behaviour that acts on a cold or expiring cache never fires in it. Such a candidate is
  tested against **arm D, pi-cache-keeper as installed**, nothing changed. D is an arm in its own right: it is what
  a user has after `pi install`, and K is the tuned profile.
- **Compared with its parent** in the same run: the totals by the margin of section 1.5, the breaks one by one, and
  recall.
- **Decided by two runs on different days that agree.** The candidate becomes the default when either holds in
  both:
  - its total is lower than its parent's beyond the margin, and its recall is not lower by 2 questions or more;
  - where its effect is at breaks: those breaks turn from a miss to a hit, and what the arm paid for it over the
    run (what it sent in the breaks; for a level, its cache writes at the dearer rate less the same tokens at its
    parent's) is less than what the misses cost its parent.

  Anything else, "not told apart" included, leaves it off: a default has to earn its place.
- **The page** labels a candidate arm "a setting that is off by default in" the package and version.
- A variant is a new arm, so a new minor version of the scenario. It leaves the runs once its candidate is decided.

**The three candidates for pi-cache-keeper 0.13**, with what run 1 says to expect on GPT-6.2 Astra:

| Candidate | Arm | Where it acts | Expected | What decides it |
|---|---|---|---|---|
| **Compaction before expiry on OpenAI's routes.** 0.12 does it only where the answer reports a lifetime split it reads. OpenAI's answers carry one: every answer in run 1's records has `ttl_30m_tokens` and `ttl_12h_tokens` | D1, a variant of D | Scenario 1.x, at lunch: D's context is near 148,000 tokens, over the 140,000 from which it compacts before expiry | Near N's day, which does the same: $8.59 against plain Pi's $12.74, a third less | The total against D |
| **The cheap cold compactor**: a cheaper model writes the summary once the cache has gone cold (removed in 0.12) | D2, a variant of D | Scenario 1.x, the first message after lunch, if it acts by itself on a cold cache. The side session's `/compact` cannot test it: that session is too small to compact | Lunch's cold rewrite ($1.49) becomes a read by the cheap model (2 cents) and a write of the summary's context (about $0.31): about $1.20 less, and a total near D1's | The total against D, and recall: a cheaper model wrote the summary |
| **The 12-hour level only where it pays**: a retention level that asks 12 hours for the conversation on OpenAI's routes, on every request of the session. 0.12 has none for GPT-6.2 Sol or Astra | D3, a variant of D, and K3, a variant of K: the level where nothing keeps warm, and where keep-warm is on | Scenario 1.x: every write of the day, and the breaks past 30 minutes. Scenario 2.0: the night | D3: lunch and the client call turn warm, $11.48 against $12.74. K3: nothing to save and every write at twice the rate, $9.28 against $7.39 (section 5.1) | D3 by its breaks and what the level cost; K3 by the total. The night of scenario 2.0 adds the morning. "Where it pays" is then a rule on the session's settings, set before it starts |

- **D1 and D2 will not be told apart by their totals**: both compact around lunch, one from the warm cache with
  the main model (about 12 cents), one from the cold with a cheap model (about 2 cents). Recall separates them only
  at 2 questions or more. What does separate them is outside scenario 1.x: compaction before expiry needs the
  machine awake at the expiry, and the cold compactor does not. In version 1 the machine is awake through every
  break; a break with the laptop asleep is a candidate for version 3.
- **A level is a variant like any other**: D3 and K3 differ from their parents by the one setting, and keep it from
  the first request to the last (section 1.2). K3 keeps K's `keepWarmMinutes`; on a 12-hour cache no refresh comes
  due inside it.
- **Where they run**: on GPT-6.2 Sol on the OpenAI key, the calibration's model, so the margin is the measured one:
  arms A, D, D1, D2, D3, K and K3, about $18 a run, twice.
- **The order**: a pi-cache-keeper release that carries the candidates as settings, off; scenario 1.1 with arm D
  and the variants, naming the settings as released; the two runs; for the level, scenario 2.0's night; the release after it turns on what won and
  removes what did not.

## 2. Season 1: models and routes

Season 1 is December 2026 to February 2027, on scenario 1.x. The order is by what people use, then by cost.

**How the costs were made.** Run 1's 629 requests, replayed request by request at each model's list prices from
providers.dev on 2026-12-02:

- **expected**: run 1's own hits and misses, where the route's cache lasts 30 minutes or more;
- **ceiling**: every idle time longer than the lifetime in effect goes cold, and nothing warms it.

The two differ little at 30 minutes and widely at 5. Scenario 1.0 sends a message about every 6 minutes, so on a
5-minute cache with nothing warming it, 37 of plain Pi's requests would rewrite the whole context. Pi's own idle
warming is expected to hold those gaps, and the run will show whether it does.

The replay assumes the same tokens for every model. A model that reads more, answers longer or counts tokens
differently will differ, so each figure is good to about a third.

**Prices used**, dollars per million tokens (input, cache read, cache write, output):

| Model | Input | Read | Write | Output | By size |
|---|---|---|---|---|---|
| GPT-6.2 Astra | 8 | 0.40 | 10 (30 min) | 40 | doubles above 272,000 |
| GPT-6.2 Sol | 2 | 0.10 | 2.50 (30 min) | 10 | doubles above 272,000 |
| GPT-6.1 Terra | 1 | 0.05 | 1.25 (30 min) | 5 | doubles above 272,000 |
| GPT-6 Luna | 0.10 | 0.01 | 0.125 (30 min) | 0.50 | doubles above 272,000 |
| Claude Fable 5.2 | 8 | 0.20 | 10 (5 min), 16 (1 h) | 40 | none |
| Claude Opus 5.5 | 4 | 0.20 | 5 (5 min), 8 (1 h) | 20 | none |
| Claude Sonnet 5.5 | 2 | 0.10 | 2.50 (5 min), 4 (1 h) | 10 | none |
| Claude Haiku 5.5 | 0.10 | 0.01 | 0.125 (5 min), 0.20 (1 h) | 0.50 | five times above 100,000 |

**The matrix.**

| # | Main model (side model) | Route | Arms | Expected | Ceiling | Needs |
|---|---|---|---|---|---|---|
| 1 | GPT-6.2 Sol (GPT-6 Luna) | OpenAI key | A four times: the calibration | $13 | $13 | nothing |
| 2 | GPT-6.2 Astra (GPT-6.2 Sol) | OpenAI key | A, N, K, KP; C attempted | $38 | $39 | the released fix of the Provimux arm, or KP repeats run 1's gap |
| 3 | Claude Opus 5.5 (Sonnet 5.5) | Claude subscription | C, K, KP | $17 at the reference price; about 3 to 4 points of the week's meter | $18 | the plan's meter under its reserve |
| 4 | GPT-6.2 Sol (GPT-6 Luna) | Codex subscription | C, K, KP | $7 at the reference price; the meter is not known: 4 to 32 points | $37 | a pilot first |
| 5 | Claude Opus 5.5 (Sonnet 5.5) | Anthropic key | A, N, K, KP, C | $28 | $68 | credits |
| 6 | Claude Sonnet 5.5 (Haiku 5.5) | Claude subscription | C, K, KP | $9 at the reference price; about 2 points | $9 | |
| 7 | GPT-6.1 Terra (GPT-6 Luna) | OpenAI key | A, N, K, KP; C attempted | $5 | $5 | |
| 8 | Claude Haiku 5.5 (Haiku 5.5) | Anthropic key | A, N, K, KP, C | $4 | $9 | credits |
| 9 | Claude Fable 5.2 (Sonnet 5.5) | Claude subscription | C, K, KP | $25 at the reference price; about 6 points | $27 | |
| 10 | GPT-6 Luna (GPT-6 Luna) | OpenAI key | A, N, K, KP; C attempted | $1 | $1 | |
| 11 | One open model, chosen then by OpenRouter's own coding ranking | OpenRouter key | A, N, K, KP | $5 | $49 | at DeepSeek V4 Pro's prices; the ceiling is with nothing read from the cache |
| 2b | Cell 2 again, on another day | | | $38 | $39 | |
| 12, 12b | GPT-6.2 Sol (GPT-6 Luna): the candidates of section 1.9, on two days | OpenAI key | A, D, D1, D2, D3, K, K3 | $18 each | $19 each | a pi-cache-keeper release with the candidates as settings; scenario 1.1 |
| 3b | Cell 3 again, in another week | | | 3 to 4 points | | |

This 2026-12-02 matrix keeps the original C, K, KP subscription estimates; starting December 23, 2026, subscription
days run A, K, KP (section 1.2).

**Per arm, expected**, where the cell has the four Pi arms: A, N, K, KP.

| Cell | A | N | K | KP |
|---|---|---|---|---|
| 2 Astra, key | $12.74 | $8.59 | $7.39 | $8.91 as run 1; near K's once fixed |
| 5 Opus, key | $6.41 (ceiling $27.27) | $5.12 | $4.34 | $5.60 |
| 7 Terra, key | $1.59 | $1.07 | $0.92 | $1.11 |
| 8 Haiku, key | $1.15 (ceiling $3.51) | $0.65 | $0.47 | $0.50 |
| 10 Luna, key | $0.25 | $0.18 | $0.15 | $0.17 |

On the subscriptions C is taken as plain Pi with a 1-hour cache: $6.64 to $7.84 on Opus, $9.51 to $11.95 on
Fable, $3.27 to $3.87 on Sonnet. Claude Code's own prompt is larger than Pi's, so that is a floor.

**The season in all.**

| Account | Expected | Ceiling |
|---|---|---|
| OpenAI key (cells 1, 2, 2b, 7, 10, 12, 12b, and section 5.2's measurement) | $137 | $145 |
| Anthropic key (cells 5, 8) | $32 | $77 |
| OpenRouter key (cell 11) | $5 | $49 |
| Claude plan's meter (cells 3, 3b, 6, 9), each in its own week | about 15 points | |
| Codex plan's meter (cell 4) | not known before the pilot | |

**The meters.**
- **Claude.** One point of the week's meter was about $5 at list price in the side-by-side windows of 2026-11-30
  (Opus about $5.70, Fable about $4.20).
- **Codex.** Those windows measured 0.018 points for a request of 24,000 tokens. A day's three arms send about 42
  million input tokens, nearly all of them cache reads. If the meter counts a cached token in full, that is 32
  points; if at a tenth, about 4. So cell 4 starts with a **pilot**: arm C alone through the first work block (12
  steps, 70 minutes), the meter read before and after. The pilot's rate sizes the day, and the day runs only if it
  ends under the reserve. `--skip-pilot` overrides that gate when the owner accepts a day without a pilot's
  projection: the reserve alone then stops it.
- On the Codex plan providers.dev's safe short lifetime for GPT-6.2 Sol is 150 seconds, so nearly every step may
  come back cold in every arm. The ceiling is that case.

**Not in season 1.** Gemini and Antigravity (postponed by the owner). Devin (section 1.2). A second OpenRouter
model.

## 3. The harness

### 3.1 Where it lives

In groundtruth, beside the cache-parity runner, whose scratch gateway, credentials, guards and meter it uses.

| Path | What |
|---|---|
| `harness/workday.py` | The command: the dry run, the run, the pilot; the day's schedule and the stop at its end |
| `harness/workday_arms.py` | An arm: its home, clone, pinned installs and settings; the drivers that send a step to Pi, Claude Code or the Codex CLI |
| `harness/workday_price.py` | The price snapshot from providers.dev, the price of one request, and the dry run's replay |
| `harness/workday_report.py` | From a run's raw files to `run.json`: requests, steps, breaks, misses, recall, comparisons |
| `harness/workday_schema.py` | The validator: the schema files, and the checks no schema can say |
| `scripts/build_workday.py` | From every `run.json` to `workday.json`; `--check` in the pre-commit hook and in CI |
| `plan/workday/` | The scenarios |
| `results/workday/<run>/` | A run: raw files, `notes.json`, `prices.json`, `run.json`, `README.md` |
| `workday.json` | The published file, at the root beside `observed.json` |

### 3.2 One command per run

```sh
python3 harness/workday.py --scenario working-day-1.0 --route openai-api --model gpt-6.2-astra --dry-run
python3 harness/workday.py --scenario working-day-1.0 --route openai-api --model gpt-6.2-astra --go --ceiling-usd 45
```

| Option | Meaning |
|---|---|
| `--scenario` | A file of `plan/workday/`, by id and version |
| `--route`, `--model`, `--side-model` | The route as `plan/parity.json` names it; the main model; the side model (by default the provider's next cheaper current model, stated in the dry run) |
| `--arms` | By default the route's arms (section 1.2). `A,A,A,A` is a calibration |
| `--start` | The first step's local time, 08:30 by default |
| `--dry-run` | Prints everything below and sends nothing |
| `--go` | Runs the day. Refuses without `--ceiling-usd` on a key, and without `--reserve` and `--account-free` on a subscription |
| `--ceiling-usd N` | The most the run may cost: a positive finite amount. Below the dry run's ceiling the run does not start; the dry run recommends its ceiling × 1.3. During the day a plain monitor holds it (section 3.3): a step is sent only while the priced spend is below it, and the day stops the moment the spend reaches it |
| `--reserve N`, `--account-free "who, when"` | On a subscription: the meter reading at which the run stops, and who said the account is free that day |
| `--pilot` | The first work block only, for one arm: a subscription's meter rate |
| `--skip-pilot` | The Codex plan's day with no pilot first, the owner's choice: no projection, the reserve alone stops it. Not with `--pilot` |

Other commands: `report <run>` (build `run.json` again from the raw files, offline),
`publish <run id or work folder>` (a finished day's public files made, scanned and copied again from its raw ones, then
the report, offline: for a day the secret scan held; never a pilot), `validate <run or workday.json>`,
`gateway-down <run id or work folder>` (after a crash: the scratch gateway down, the arms' credentials deleted, but the Codex plan's login of arm C).

**What the dry run prints**, having sent nothing to a model:

1. The schedule in local time, and whether it keeps the day rule.
2. The arms, and for each the exact versions it would install, read from the npm registry and from the released
   binaries on disk; it refuses a version that is not released.
3. The entries that will price the run and their rates, read from providers.dev now.
4. The price: per arm and in all, **expected** and **ceiling**, by replaying the reference run (section 3.4), and
   the **recommended `--ceiling-usd`**, the ceiling × 1.3. On a subscription also the meter's last reading and, once
   a pilot exists, the projected use.
5. Every guard's answer (section 3.3).

**The test of the dry run's price**: on run 1's own cell, with run 1 as the reference, it gives run 1's totals,
$12.74, $8.59, $7.39 and $8.91, to the cent; and the expected and ceiling figures of section 2 within rounding.

### 3.3 The guards, before anything is sent

- **The day rule.** `harness/day.py`: a run starts from 08:00 and sends nothing from 20:30, Bucharest time. The
  scenario's `latest_start` keeps its last step inside. A step whose time has passed the end is skipped.
- **The account.** One working-day run per account per day. On a subscription the run needs `--account-free`, takes
  the login's lock as the parity runner does, and refuses while a parity window or a night holds it. It reads the
  meter fresh before the first request, at every break, and after the last, into the run's private records
  (`<client-home>/workday/<run>/`, never committed). If the meter moves more than the run's own requests explain, the
  run goes on and carries that as a caveat, in words, without the readings.
- **The reserve.** On a subscription the run stops when the meter reaches `--reserve`.
- **The dollar ceiling.** On a key, `--ceiling-usd`, held by a plain monitor with no projection: a step is sent only
  while the priced spend so far is below the ceiling; every request is priced as it is recorded (Pi's as its answer
  ends, the vendor's client's as its own record shows it, an extension's refreshes within ten seconds), and the
  moment the spend reaches the ceiling every session is aborted and the day stops, as a stop. **The bound**: the
  overshoot is at most the requests already in flight at that moment, one per arm session, since a session sends one
  request at a time: with four Pi arms of two sessions each, at most eight requests. The dry run's recommended
  ceiling, × 1.3 its own, leaves the reference day room to run to its end.
- **The ports.** 18500 to 18599 only; never 8317 or 8787 (`check_port`).
- **Released packages only.** Every npm package by exact version, with the registry's `dist.integrity`; Provimux as
  a released binary by tag, with its sha256; the vendors' clients by their reported version. A range, a dist-tag, a
  path, a commit or a pre-release is refused. The pins are in `run.json`. A variant arm takes its parent's pins, and
  is refused without its parent in the run (section 1.9). Pi loads those packages and nothing else: an arm's settings
  that name a local extension, skill, prompt or theme, or a package that is not one of the run's pins, are refused
  in the scenario, at the guards and in the settings file as generated.
- **One level, one settings file.** The runner writes an arm's settings once, before its first request, and never
  again. It refuses a scenario whose arm would ask two levels in one session.
- **Isolation.** Every process runs with its own home, state and temporary folder, under a sandbox profile that
  forbids writing under the user's home outside the run's folder (run 1's `sandbox-exec` profile). The everyday
  folders of Pi, Claude Code and Codex are never touched.
- **The day's end, at the moment of sending.** The time is read again just before a command is written to a client;
  from 20:30 nothing is written, and a session opened after the end's sweep is aborted as it opens.
- **Keep-warm refused.** After the first answered message of an arm with pi-cache-keeper the runner reads the
  extension's log: a refusal to keep the cache warm is a WARNING in `day.log` at once, and an alert on macOS. The day
  goes on.
- **Secrets.** A key or token is never printed, and never in the environment of an arm's client: every command the
  arm's model runs would inherit it, and on macOS a process list can show it to another arm (on 2026-12-26 one did). It
  is written only to files of the run's folder, mode 600:
  - a direct arm's `<arm>/agent/auth.json`, where Pi keeps its own credentials: the Codex plan's as a login with no
    refresh token, every other as a key. The runner deletes it when the day ends, on an error or a SIGTERM too;
  - the scratch gateway's credential, removed with the gateway;
  - a file of arm C's state folder, where its client reads it: `auth.json` (the Codex CLI, the plan's login or the
    key), `.credentials.json` (Claude Code, the plan's token) or `.claude.json` (Claude Code, the key). The runner
    deletes it when the day ends, except the Codex plan's login. On 2026-12-29, on loopback and with made-up
    credentials, Codex CLI 0.180.0 and Claude Code 2.1.358 sent the same requests as with the credential in their
    environment; no provider was asked. A version that does not read its file fails its first step as not logged in.

    A credential the runner cannot delete stops nothing: every other is deleted, and the run names it in `day.log` and
    exits with an error.

  The run's public files are made in the work folder first (no home folder path, no e-mail address, no plan's quota
  field or figure) and pass `harness/scan_secrets.py`, its secrets from the run's own credential files only, before
  anything is copied into `results/`. A finding stops the copy and the publication, and is named in
  `<client-home>/workday/<run>/`, never in the repository.
- **Two runs a day at most on this machine**, on different accounts, until a day with two shows no late step.

### 3.4 The dry run's price

The reference run is the newest run of the scenario's major that counts, on whatever route it ran. For each arm, the
replay walks the reference arm's requests in order, per session:

- **expected**: a request keeps its hit or miss where the target's lifetime in effect is at least the reference's;
  where it is shorter, a request whose idle time is longer than the target's lifetime goes cold unless the
  reference arm warmed that gap;
- **ceiling**: every request whose idle time is longer than the target's lifetime goes cold: all of its prompt is
  written and nothing is read.

Both are priced by section 1.3's rules from the snapshot just read. An arm the reference lacks (C) is priced as A
with the lifetime its client asks for, and marked as such.

- **The lifetime an arm writes** is its level's on the target: Pi asks the short level, and pi-cache-keeper asks its
  `cacheRetention` (by default short since 0.15.0) — except through Provimux on a Claude login (KP), where the
  gateway promotes bare cache markers to the hour (long); on OpenAI's routes both are the 30 minutes, on Anthropic's
  5 minutes and the hour. The lifetime in effect is providers.dev's safe lifetime for it (R5): 150 seconds for GPT-6.2
  Sol on the Codex plan. Arm C asks the hour on the Claude plan, 5 minutes on the Anthropic key, 30 minutes on
  OpenAI's routes.
- **Keep-warm is pi-cache-keeper's own rule**, not run 1's times: in each idle period between two steps it refreshes
  5% of the lifetime (at least 25 seconds) before the cache expires, at most as many times as one miss pays for, and
  only while the cache would expire inside `keepWarmMinutes`; none while a step runs and none after a compaction.
  On run 1's own lifetime the reference's refreshes stand (the rule gives the same 11 there).
- **Pi's built-in cache warmer (`cacheWarming: "idle"`)** is modeled in `expected` only on models where Pi's catalog
  declares a cache lifetime (Claude models on Anthropic's routes in Pi 1.11.0, never GPT/Codex): refreshes at 90%
  of the catalog TTL (at least 10 seconds before expiry) up to the fixed safety cap (30 minutes idle at 15%
  continuation probability, 60 minutes while streaming) whenever expected savings meet the $0.05 threshold. `ceiling`
  keeps the no-Pi-warmer worst-case bound.
- **A compaction before expiry** is kept where the reference had it, sent before the target's expiry.
- **The ceiling is never below the expected**, gap by gap: the reference's misses stay misses in both.
- A price the rules leave unknown (a cache-write price providers.dev does not publish) refuses the dry run's price,
  and with it `--go`.
- A reference request of unknown cost (a vendor's client's own compaction with no usage, `tokens` null) is carried
  as unknown: in neither figure, and said as a caveat under the price.

### 3.5 The data

**A run's folder**, `results/workday/<run>/`. The run's id is `<date>-<route>-<main model>`, with `-2` for a second
run of the cell that day.

| File | Written by | What |
|---|---|---|
| `<arm>/steps.jsonl` | the runner | One line per step: its time, when it was sent, the first answer, when it settled, the context after it, the answer's text |
| `<arm>/<session>-recorder.jsonl` | the recorder extension | Every request's cache fields as sent and the provider's usage as answered. Never a body, a header's value or a token |
| `<arm>/<session>-events.jsonl` | the runner | The client's own events the report reads: its compactions, and a command it refused, by its category (Pi's own "Nothing to compact" as it is). No message, tool output, notice or provider's words. Arm C's client compacts by itself (Claude Code's `compact_boundary`, the Codex CLI's compacted record): the runner adds a `native_compaction` line, which the report counts as a compaction of the session, with its cost unknown (`usd` null, in no total, a `compaction-cost-unknown` caveat) where the client gives no usage for it |
| `<arm>/settings.json`, the extension's log | the runner | As run 1 kept them |
| `<arm>/requests.jsonl` | the report | Every model request of the arm, in one shape (below) |
| `manifest.json` | the runner | What the run was made of: its id and kind, the scenario's hash, the route and models, the start, the pins, and each arm as built (its settings before the first request, its sessions' models, entries and windows, its extension's log, any settings change). By `workday-manifest.schema.json` |
| `prices.json` | the runner | What was read from providers.dev, as answered, with its `dataset_version` |
| `notes.json` | a person | The only hand-written file: `not_run`, `caveats`, the recall scores by hand, `account_free` |
| `run.json` | the report | The run's record, by `workday-run.schema.json` |
| `README.md` | a person | What ran, what did not, in a few lines. Its request count is the report's, written between two markers and checked with the record: counted, never typed |

A client's session files hold its whole system prompt and are never committed, as everywhere in this repository.

**A row of `requests.jsonl`:**

| Field | Meaning |
|---|---|
| `at`, `session`, `step` | When it left, in which session, for which step (null during a break) |
| `kind` | `work`, `keep-warm` (by `extension` or by `client` for Pi's built-in `cache_warm` refreshes) or `compaction` |
| `model`, `status` | As answered |
| `tokens` | `uncached`, `cache_read`, `cache_write`, `output`, as the provider reported them |
| `write_lifetime_s` | The lifetime written, and `write_lifetime_from`: `answer`, `request`, `session_answer` (unsplit keep-warm rows inheriting the session's answered write lifetime) or `default` (R5) |
| `asked` | What the request asked of the cache, as sent. A session whose requests differ in it has `one_level: false` in `run.json` |
| `idle_s`, `prior_prompt_tokens` | Since the session's previous request, and that request's prompt |
| `outcome` | `first`, `rewrite`, `hit`, `miss` or `not_reported` (section 1.4) |
| `usd` | By section 1.3 |

**`run.json`** holds everything a page shows and everything the index needs: the scenario's hash, the route and
models, the price snapshot, the pins, and per arm its status, settings, totals, the running total at each named
point, every step, every break, every idle-time event, every miss and every recall answer; then the comparisons,
the Provimux checks, the margin in force, what did not run and the caveats. No plan's meter reading. The schema is the contract.
Every key is always present: `null` is "not known", `[]` is "none". That is providers.dev's rule for everything it
publishes, kept here so the file passes through unchanged.

At each named point, `usd` counts requests from both sessions whose answers had finished by `at`. A step's
`running_usd` includes its `idle_usd` up to the next step. A refresh or summary during a break therefore counts
in the preceding step's running total and appears only at points reached after the request finishes.

**`workday.json`** holds the scenarios whole, the margin per major, an index row per run, the standing differences
and every run's record. A recall answer is cut at 1,000 characters there. providers.dev refuses a file over 8 MiB;
a run's record is about 110 kB, so the file is split by season before it holds 60 runs.

### 3.6 The validator

`python3 harness/workday_schema.py <file or run folder>`: exit 0 when valid, 1 with the reasons. It runs in the
report before `run.json` is written, in the pre-commit hook on the staged tree, and in CI.

1. **The schemas.** It reads the schema files (the three above, and `workday-manifest.schema.json` and
   `workday-notes.schema.json` for a run's two input files) and enforces them with the standard library: they use a small
   part of JSON Schema on purpose (`type`, `required`, `properties`, `additionalProperties: false`, `enum`,
   `const`, `pattern`, `items`, `minItems`, `minimum`, `anyOf` with null, `$ref`). There is one statement of the
   shape, and no second one in code.
2. **The sums.** An arm's total is the sum of its rows of `requests.jsonl`, each priced again from the snapshot, to
   half a cent. The last point's running total is the arm's total. The token totals are the rows' sums.
3. **The script.** Every step of the scenario is in every arm that started, once, as sent, failed or skipped; the
   extra steps are the scenario's after-compaction questions and follow a compaction; the scenario's hash is the
   file's.
4. **The clock.** No request before 08:00 or from 20:30 local. The same step's sending times across the arms lie
   within the arms' own lateness.
5. **The outcomes.** Every request's outcome, every break's, and every miss's `explained` are worked out again and
   must agree.
6. **The pins.** Exact versions, an integrity for every npm package, nothing unreleased.
7. **The words.** The verdicts follow from the totals and the margin in force; `holds` from its three checks;
   `counts` from the statuses.
8. **The level.** Every request of a session asked the cache for the same thing, or the session's `one_level` is
   false. An arm with `one_level` false or a settings change is not `ran`, except in a run dated before 2026-12-03.
9. **No identity.** No e-mail address, credential, account id or home-folder path anywhere (`scan_secrets.py`).
10. **No provider's words.** Every field that says why something failed, in the record and in the raw files, is a
   failure's category or one of the runner's own sentences (section 1.8).

### 3.7 What is reused of run 1's scripts

Run 1's scripts are in a scratch folder outside this repository, untracked, and import the parity runner from
another worktree by an absolute path. Moving them here is the harness's first task.

| Run 1 | Becomes | Reused |
|---|---|---|
| `day-script.json` | `plan/workday/working-day-1.0.json` | Done here: every text, time and answer |
| `setup.py` | `harness/workday_arms.py` | The homes, the clone at a commit with its own `node_modules`, `pi install` of a pinned package, the settings; made general over route, model and pins |
| `day.py` | `harness/workday.py`, `harness/workday_arms.py` | Pi's RPC driver, the rule "at its time or when the last step settles", the after-compaction questions, the stop at the day's end, the sandbox profile, the scratch gateway with Provimux's own model lists on, the Codex CLI driver |
| `recorder.ts` | `harness/parity_recorder.ts`, as it is | It was a copy of it |
| `report.py` | `harness/workday_report.py` | Pricing OpenAI's raw usage and Pi's usage, counting a refresh once, attributing a request to a step or to the idle time after it. New: prices from the snapshot, breaks, misses, recall, comparisons |
| `recproxy.py` | nothing | A proxy changed the arm it recorded |
| `expect.py` | nothing | The dry run replays a real run |
| `capture.py` | nothing here | Screenshots of a card are an article's, not the benchmark's |
| `morning.sh` | the one command | |

New: the Claude Code driver for arm C (a long resumed session in its own state folder, from the isolation of
`harness/clients.py`'s `Claude`), the meter guard on a whole day (from `parity.py`'s `Meter`), the pins, the
replay, the validator.

## 4. Publication

### 4.1 In providers.dev's API

Yes. The site's rule is that a page shows only what the API serves and works nothing out, and the benchmark is on
providers.dev itself, so its results are API data.

| Path | Answers |
|---|---|
| `GET /data/benchmarks/working-day.json` | The benchmark snapshot: the margin per scenario major, the scenarios, the index rows, every run's record, and the standing differences (API v1 benchmark paths were retired with API v1 on 2026-12-07) |

- They are new paths: a minor version step of the API, with the structure record updated in the same commit.
- **The source**: `data/sources/workday.json`, fetched by `npm run sync` from groundtruth's `main` beside
  `observed.json`, checked against a schema that mirrors `workday.schema.json`, refused when it shrinks. While the
  file is absent, the index page says that no run is published yet.
- **Nothing is worked out on the site.** Percentages, verdicts, the cost of a miss, `latest` and the standing
  differences are fields of the file.
- **Raw data** stays in groundtruth. A run's page links to its folder there.
- **The plan's meter is never published** (the owner, 2026-12-02). The site publishes no plan allowances or quota
  data, and the benchmark makes no exception: `run.json`, `workday.json` and the API carry no meter field at all, not
  even `null`. The runner reads the meter as a guard and keeps the readings in the run's private records, outside
  the repository. Nor by any other name, anywhere in a run, a client's settings included: the validator, and the
  site's schema check by the same rule, refuse a key that names a quota, an allowance, a rate limit (`rate_limit*`,
  `*ratelimit*`), a utilization or a used share, or a weekly or 5-hour window's figure.

### 4.2 The pages

| Page | Shows |
|---|---|
| `/benchmarks/working-day/` | What the benchmark is, in two sentences. The newest run that counts per model and route: each arm's total, its difference from the baseline with the verdict's word, its misses at breaks, its recall. The margin in force. Every run, newest first, with what did not count and why |
| `/benchmarks/working-day/runs/<run>/` | The arms and their versions and settings. The totals. **The timeline**: the day's points along the clock, each arm's running cost on it, the breaks shaded. The breaks table: idle time, lifetime, what was spent, warm or cold, the first message's cost and time. Every miss. Every refresh and compaction. Recall, each answer. The Provimux checks. What did not run. The caveats. The prices used. The raw files |
| `/benchmarks/working-day/methodology/` | Sections 1.1 to 1.9 for a reader: the day, the arms, prices, a miss, the margin, recall, failures, candidate settings; and what a run cannot tell (one account, one day, one task, one person's pace) |

Each page has its markdown twin, as every page of the site. The methodology's text is a reference document of the
site, written from this design; its numbers (the margin, the spread) are the API's.

### 4.3 Links from the other sites and READMEs

The link is always to `https://providers.dev/benchmarks/working-day/`, or to a run's page for a number. A number
quoted elsewhere names its run's model and date, since the index moves on.

| Where | Says |
|---|---|
| pi-cache-keeper: README, site, `docs/live-tests.md` | K against A on a named run. The section "A measured working day" stays as run 1's record and gains a line to the run's page |
| pi-provimux and Provimux: READMEs and site | That whether a day costs the same through Provimux is measured there. A number only from a run where `holds` is true, or with the gap said |
| ngvoicu.dev | The benchmark under Work, and beside the cost-audit offer |
| groundtruth: README | A section: the harness, the scenario, how to run a day with one's own key |
| The article that tells one run as a story | Links to that run's page |

## 5. Version 2: harder days, and OpenAI's 12-hour cache

### 5.1 What run 1 says about the 12-hour cache

Nothing asked for it in run 1: every cache write of the day was on the 30-minute tier. No released setting of Pi
or of pi-cache-keeper 0.12 asks 12 hours for the conversation on GPT-6.2 Sol or Astra; Pi's long retention is 30
minutes there. On OpenAI a 12-hour write costs twice a 30-minute one ($20 against $10 per million on GPT-6.2
Astra). Run 1's requests, replayed with the 12-hour cache asked on every request, from the first to the last:

| Arm | As run | 12 hours on every request | Why |
|---|---|---|---|
| A, Pi alone | $12.74 | $11.48, $1.26 less | Its two cold rewrites, after lunch and after the client call, are gone: 177,000 tokens written instead of 491,000, at twice the rate |
| N | $8.59 | $10.33, $1.75 more | It had one miss to save, and pays double on every write |
| K | $7.39 | $9.28, $1.88 more | It had no miss to save: its refreshes cost $0.15 for the day, and the 212,000 tokens it wrote would cost $2.03 more |
| KP | $8.91 | $9.51, $0.60 more | It had three misses to save |

So inside one day the 12-hour level pays for a client that keeps nothing warm and carries a large context through
its breaks, and costs one that keeps warm and compacts. A night adds the morning's first message, from run 1's last
contexts on Astra:

| Arm | Its context at the day's end | Written again cold, next morning | Read warm |
|---|---|---|---|
| A | 164,000 | $1.64 | $0.07 |
| K | 60,000 | $0.60 | $0.02 |

**The level is not switched.** An arm keeps one level for its whole run (section 1.2), so "12 hours only when it
pays" is a rule that chooses the level before a session starts, from how the session is set up (whether it keeps
warm, where it compacts), and not a request sent when the user leaves. The levels are measured side by side, as
variants (sections 1.9 and 5.4).

**What is not known**, and section 5.2 measures:

1. **Whether a read restarts the 12 hours.** A prefix written once at 12 hours ends hard at 12 hours (warm in 114
   of 114 checks inside, cold at 12 h 05, on 2026-12-01). A day's context is written piece by piece from the
   morning on and read at every request. If a read does not restart the clock, its first pieces are gone 12 hours
   after the day began, and no level carries a working day's context through the night.
2. **What 12 hours asked late bills**: a request that asks 12 hours on a prefix already cached for 30 minutes. No
   arm of the benchmark does this, so nothing here depends on it; it says whether a switch during a session could
   ever be worth building.

### 5.2 The measurement: OpenAI's 12 hours, touched

One cheap measurement on the OpenAI key, in two parts that share one new step of the direct probe (`src/`): a
touch between the priming and the check. It follows groundtruth's rules: every sample has its own prefix and is
checked once, at the realistic size of 24,000 tokens.

**Part 1: does a read restart the 12 hours?** Version 2's night depends on it. On GPT-6.2 Sol, over one evening and
the next morning, every send inside the day rule:

| Samples | Primed, asking 12 hours | Touched | Checked at 08:10 the next day | Expected |
|---|---|---|---|---|
| 4 | 19:00 | 20:25: the same request again, asking 12 hours, one output token | 13 h 10 after the priming, 11 h 45 after the touch | the question |
| 2 | 19:00 | not touched | 13 h 10 after the priming | cold: the control |
| 2 | 20:25 | not touched | 11 h 45 after the priming | warm: the control |

- **Warm** in the touched samples: a read restarts the 12 hours, and a context on the 12-hour level reaches the
  morning.
- **Cold**: the 12-hour level cannot carry a night that follows a working day. Version 2's night then shows only
  what each arm's context costs to write again, and its page says why.
- **Cost:** at most $3 (a 12-hour write of 24,000 tokens on Sol is 12 cents).

**Part 2: 12 hours asked late.** Each sample is primed asking 30 minutes, touched once at 25 minutes, and checked
once.

| Kind of touch at 25 minutes | Checked | Samples on GPT-6.2 Sol | On GPT-6.2 Astra |
|---|---|---|---|
| The same request again, asking 12 hours, one output token | 45 minutes after the touch | 4 | 2 |
| The same | 4 hours after the touch | 2 | |
| The request with one new message of about 1,000 tokens, asking 12 hours | 45 minutes after | 4 | |
| The same request again, asking 30 minutes: today's refresh, the control | 45 minutes after | 4 | 2 |
| No touch | 70 minutes after priming | 2 | |

- **What it tells.** The touch's usage says what was billed: the prefix read, or written again at the 12-hour
  rate. The check at 45 minutes says whether the prefix was promoted: one whose 30 minutes merely started again is
  cold by then (on 2026-11-30 the key's cache was warm in 12 of 12 rounds at 30 minutes and in 0 of 12 at 32.5),
  and the control shows it. The check at 4 hours says the promotion is to the 12-hour tier.
- **The three answers.** Read and promoted: a late ask would be nearly free. Written again: it would cost twice
  the cold rewrite it avoids ($1.21 against $0.60 for K's context on Astra). Read and not promoted: 12 hours can
  only be had from the first write on.
- **Cost:** at most $7 (20 samples, if every touch writes its whole prefix at the 12-hour rate). About 5 hours on
  the clock.

**For both parts.** Recorded for every priming, touch and check: the provider's usage whole (`cached_tokens`, and
the cache writes by `ttl_30m_tokens` and `ttl_12h_tokens`) and what the request asked. The result is
`results/openai-12h-touch-<date>/`, with a README that states each answer per model. At most $10 in all.

### 5.3 The candidates

| Candidate | What it shows | Cost | Decision |
|---|---|---|---|
| **The night** (section 5.4) | Whether a client carries its cache through a night, and what the morning costs when it does not | About 15% more tokens, and two days of one account | **Version 2.0** |
| **Several sessions at once**, driven by the script: the side session becomes a second workstream in a second clone through the afternoon | Keep-warm across sessions, many small contexts going cold | About 40% more; the runner must drive sessions in parallel in every client | **Version 3**, once the spread is known |
| **Sub-agents the model starts itself** | How a client's own fan-out caches | The model decides how many, so the spread grows and clients are hard to compare | Not planned |
| **A day across a price tier**: contexts past 272,000 tokens on OpenAI | Whether a tool knows the price doubles | About twice the tokens for the baseline | Not planned. Claude Haiku 5.5's tier is at 100,000 tokens and scenario 1.0 passes it in every arm: cell 8 shows the case for $4 |

### 5.4 Version 2.0: the night

- **Day one is scenario 1.0, byte for byte**, started at 11:10, so its last step is at 20:20. Its day-one totals
  stand beside version 1's runs.
- **The user leaves.** The last message already says so ("That's it for today"). At 20:25 every session is closed
  the way a person closes it. Nothing is sent from 20:30: the day rule is also what a closed laptop does, so no arm
  can keep a cache warm through the night.
- **The morning**, 08:00 the next day: the sessions are resumed; "where were we", the recall questions on
  yesterday's work, and about an hour of further work. The night is 11 hours 35 to 40 minutes, inside the 12 hours.
- **The night is one more break**, judged as every break: warm or cold, exactly, with what the first message cost.
  On Anthropic nothing survives a night, and the morning shows what each arm's context costs to write again.
- **The morning is reported apart**: its cost, its misses, its recall, beside day one's.
- **On OpenAI the 12-hour level decides the night**, and runs as variants, each on its level from its first request
  to its last: K3 beside K, and D3 beside D (section 1.9). No arm switches level when the user leaves, and no arm
  is made by the harness: every one is a released package with a released setting.
- **The side session grows** past the size below which a client refuses to compact it (in run 1, 11,000 tokens
  against Pi's 20,000 of kept messages), so that its `/compact` on a cold cache is a real step.

**What to expect on GPT-6.2 Astra**, from run 1's replay, if a read restarts the 12 hours (D stands as plain Pi
does on OpenAI's routes, where 0.12 neither compacts before expiry nor keeps warm by default):

| Arm | Level | The day | The morning's first message | Both |
|---|---|---|---|---|
| D | 30 minutes | $12.74 | $1.64, cold | $14.38 |
| D3 | 12 hours | $11.48 | $0.07, warm | $11.55 |
| K | 30 minutes | $7.39 | $0.60, cold | $7.99 |
| K3 | 12 hours | $9.28 | $0.02, warm | $9.30 |

So the rule that would come out is the one section 5.1 reads from run 1: 12 hours where nothing keeps the cache
warm, 30 minutes where keep-warm is on. The runs decide it, not this table.

Version 2.0 is designed in January 2027, after cells 1 to 4 are published, the first calibration is in and section
5.2 is measured, and is first run in season 2 (March 2027). It needs the runner to close and resume sessions, which
version 1 does not.

## 6. The cadence

- **Seasons** of three months. A season has one matrix, decided at its start.
- **Monthly**: the two headline cells, cell 2 (Astra on the OpenAI key, about $38) and cell 3 (Opus on the Claude
  subscription, 3 to 4 points).
- **Once a season**: every other cell, and a calibration when a scenario major is new.
- **After a release**: one run of cell 2 after a release that touches caching of
  - Pi (a minor or major version);
  - pi-cache-keeper or pi-provimux (a minor or major version, or a patch whose changelog names caching, keep-warm,
    compaction or the request's shape);
  - Provimux (a release that changes request shaping, caching or a transport).

  At most one such run in two weeks; releases in between share it. A release run counts as that month's.
- **A new top model** of a vendor in the matrix takes its predecessor's cell within two weeks of its release.
- **No run** after a price change or a new version of a vendor's client. The monthly runs pick those up, and a run
  keeps the prices of its day.
- A run goes on the board from this schedule, on the first measuring day its account is free.

## 7. The tasks

In order. One worker each. Tasks on one line of the table can run side by side.

| Step | Task | Worker | After |
|---|---|---|---|
| 1 | **WDB-02a The runner**: `workday.py` and `workday_arms.py` from run 1's scripts, for any route and model: arms A, N, K, KP; the pins; the guards; the day rule; the scenario loader. Ends with a smoke day on GPT-6 Luna: a 20-minute script, every arm, a few cents | The worker who ran run 1 | this design |
| 1 | **WDB-02b The format**: `workday_schema.py`, `workday_report.py`, `build_workday.py`, tests, the pre-commit and CI checks | A second worker | this design |
| 1 | **WDB-04a The site's data**: the sync of `workday.json`, its schema, the three API paths, the structure record, the version step, against a file made by hand from the schema | A site worker | this design |
| 1 | **The 12-hour measurement** of section 5.2: the probe's one new step, part 1 (8 samples, an evening and the next morning) and part 2 (20 samples, 5 hours) on the OpenAI key, the result written up | A worker who knows the probe | this design; days the key has no working-day run |
| 2 | **WDB-03 Run 1 imported**: its raw files into `results/workday/2026-12-01-openai-api-gpt-6.2-astra/`, `notes.json` with its caveats and hand scores, `run.json` valid, `workday.json` built | The worker of 02b | 02b |
| 2 | **WDB-02c Arm C**: the Claude Code and Codex CLI drivers, the meter guard on a day, the pilot | The worker of 02a | 02a |
| 3 | **WDB-02d The dry run's price**: `workday_price.py`, the snapshot and the replay, with section 3.2's test | The worker of 02b | 03 |
| 3 | **WDB-04b The pages**: index, run, methodology, with run 1 as the first run | The frontend designer | 03, 04a |
| 4 | **A review of the harness** against this design, and of the pages against the site's rules | A reviewer | 02a to 02d, 04b |
| 5 | **Cell 1, the calibration** | The runner's worker | the review |
| 5 | **WDB-05 The links** | One worker per site | 04b live |
| 6 | **WDB-06 Cell 2**, Astra on the OpenAI key | | cell 1; the released Provimux fix |
| 6 | **WDB-08 Cell 3**, Opus on the Claude subscription | | 02c; the meter's word |
| 7 | **WDB-09 Cell 4**, the pilot and then Sol on the Codex subscription | | 02c |
| 7 | **WDB-07 Cell 5**, Opus on the Anthropic key | | credits |
| 8 | **WDB-10 Cells 6 to 11**, and 2b and 3b | | as accounts are free |
| 9 | **WDB-11 The schedule** of section 6, standing | | cell 2 published |
| 6 | **Scenario 1.1**: arm D and the variants D1, D2, D3 and K3, naming the settings as released | The architect | a pi-cache-keeper release that carries the candidates as settings, off by default |
| 7 | **Cells 12 and 12b**, the candidates on Sol, on two days | | cell 1; scenario 1.1 |
| 9 | **Version 2.0's design**: the night, with the level's variants D3 and K3 where part 1 of the measurement found that a read restarts the 12 hours | The architect | cells 1 to 4 published; the 12-hour measurement |

Runs on different accounts can share a day, two at most (section 3.3).

## 8. What the owner decides

Each has a default the work goes ahead with.

| | Choice | Default |
|---|---|---|
| O1 | The plan's meter reading on providers.dev, an exception to the site's rule against quota data | Decided 2026-12-02: never published, no field at all; read only as a guard, kept private |
| O2 | Arm C on the Anthropic key: Claude Code billed per token, about $6 to $27 more on Opus | Run it: it is how many people use Claude Code |
| O3 | The Codex cell's model: GPT-6.2 Sol, whose cache on the plan is measured at 2.5 minutes, or Astra, at 20 | Sol, as the spec says; Astra is a later cell |
| O4 | Anthropic credits for cells 5 and 8 | $80, the two ceilings |
| O5 | The calibration, $13 on the OpenAI key | Run it before cell 2 |
| O6 | Part 2 of the 12-hour measurement, at most $7: with one level per run, nothing in the benchmark depends on what a late ask bills | Run it with part 1: it is the same probe step, and it says whether a switch during a session is ever worth building |

## 9. What run 1's import must say

Run 1 is scenario 1.0's first run and is imported as it is. Its record carries these as caveats:

1. **pi-cache-keeper 0.11.3**, with `compactAtPercent: 50` and a fallback compaction model set (neither had an
   effect; 0.12 has no fallback model).
2. **K and KP got `compactAtTokens: 136000` at 13:35**, not from the first message: they compacted at 147,000
   tokens at 13:36, about one step later than the scenario's point. The run was made before the rule that an
   arm's settings do not change during a run (section 1.2), and keeps its comparisons.
3. **Through Provimux, nothing kept the cache warm** (pi-provimux 105.0.10, Provimux 8.1.8-pmx.2), and KP has one
   unexplained miss.
4. **The day started at 11:00.**
5. **Arm C did not run**: OpenAI refused Codex on both keys: `auth`, with its error code
   `codex_byok_restricted_by_api_credit_promo`.
6. **The side session's `/compact` was refused in every arm** ("Nothing to compact"): the step is in the scenario
   and stays; it is recorded as sent and refused.
7. **Recall was scored by hand**, before these rules; the import scores it again by section 1.6 and says where the
   two differ.
8. **The prices** are those of 2026-12-01, which the report held as constants; the import stores them as the
   snapshot of dataset `2fdedcfad0a038dc`, the one K's own log names.

Run 1's published totals ($12.74, $8.59, $7.39, $8.91) must come out of the import unchanged.
