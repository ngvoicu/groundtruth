# The working day of 2026-12-23, Claude Opus 5.6 on the Claude subscription

Scenario 1.0 on the Claude plan, 08:30 to 17:40 EET: Pi 1.11.0 alone (A), with pi-cache-keeper 0.16.0 (K), and K through
Provimux 8.1.33-pmx.3 with pi-provimux 105.1.8 (KP). Claude Opus 5.6 ran the main session and Claude Sonnet 5.6 the
side session. All three arms ran the whole day, so the run counts for the index.

| Arm | The day, at list price | Against A | Requests | Read from the cache | Breaks that ended cold, of 8 | Recall |
|---|---|---|---|---|---|---|
| A | $14.21 | | 177 | 97.8% | 3 | 9 of 9 |
| K | $8.18 | -42.4% | 255 | 96.8% | 1 | 8 of 9 |
| KP | $7.91 | -44.3% | 137 | 95.3% | 0 | 9 of 9 |

The dollars are API list prices used as a reference, never what the plan costs. The run says nothing about what a
subscription costs or how fast its limits are used. It is one run on one day. **Read the caveats in `notes.json` before
using a figure.**

## Where the dollars went

| | A | K | KP |
|---|---|---|---|
| Read from the cache | $8.40 | $3.73 | $2.16 |
| Written to the cache | $4.64 | $3.05 | $4.26 |
| Output | $1.16 | $1.40 | $1.49 |
| **In all** | **$14.21** | **$8.18** | **$7.91** |
| Of it, refreshes | $3.56 (68) | $1.62 (119) | $0.05 (4) |
| Of it, compactions | none | $0.27 (3) | $0.30 (3) |

Input that was neither read from the cache nor written to it cost under a cent in each arm.

Most of the distance from A is cached tokens read again with every request. A never compacted, and its main session grew
to 320,171 tokens; K and KP compacted three times each, when a step ended with more than 136,000. The share read from
the cache does not show this: A has the highest share and the dearest day. K and KP both compact and keep the cache
warm, so the run does not say how much each of the two is worth alone.

## Pi keeps its own cache warm

A is Pi as installed, not a Pi that lets its cache expire at every pause. On Claude models Pi 1.11.0 refreshes its cache
by default (`cacheWarming`: `idle`). In A it sent 68 refreshes for $3.56, all in the main session, and all of them hit.

It stopped about 27 minutes into a long pause: at 12:41 EET at lunch and at 16:03 in the client call. Both breaks ended
cold and cost $1.37 and $1.44 over a hit. The side session got no refresh and was cold after its idle time too ($0.05).

Pi does this only where its catalog states a cache lifetime, which it does for Claude models and not for GPT models. The
difference from A measured here does not carry over to GPT.

## Five minutes in K, an hour in KP

A and K wrote the cache for 5 minutes and KP for 1 hour, all day. None of the requests recorded as they left Pi named a
lifetime. The hour is Provimux's: on a Claude login it turns a cache marker without a lifetime into a 1-hour one. A
write for the hour costs $8 a million tokens on Claude Opus 5.6, against $5 for 5 minutes, and needs fewer refreshes.

Lunch, 136 minutes, is where it showed:

| Arm | Refreshes during lunch | The last one, EET | First request after: read from the cache | Over a hit |
|---|---|---|---|---|
| A | 6, $0.34 | 12:41 | 0 of 286,095 | $1.37 |
| K | 23, $0.55 | 13:59 | 0 of 120,103 | $0.57 |
| KP | 2, $0.05 | 14:08 | 120,214 of 120,956 | none |

K stopped by pi-cache-keeper's own rule: it sends as many refreshes as one cache miss pays for, and its log gives that
number as 23. At 5 minutes they covered 1 hour 45 minutes of the break. It did not compact before the cache expired
either, because the context held 120,000 tokens, under its `minContextTokens` of 140,000. This is K's only miss of the
day. No arm had a miss that its idle time does not explain.

**KP against K: not told apart.** KP came out $0.27 or 3.3% under K, inside the measured 20.75% margin (the provisional
margin was 10% when the run was made). KP spent less on
refreshes and had no miss; it paid more for its cache writes, though it wrote fewer tokens. The comparison is of two
lifetimes as well as two routes. The three checks of the arm through Provimux hold: its total is within the margin, no
break ended cold in KP and warm in K, and KP has no unexplained miss.

## Compactions and recall

The compactions came early. The first step alone left 94,200 tokens of context in K and 112,275 in KP, and both
compacted for the first time 18 minutes into the day, after b1-04.

- **The score of 9.** K's one wrong answer is on what the OpenAPI texts say the API is not (r-end-1). It says that it
  cannot quote the text, in words that match none of the scenario's patterns for a declined answer, so the rule counts
  it wrong. One question apart is no difference by the benchmark's rule, which asks for two.
- **The questions after a compaction**, 12 in each of K and KP, are a second count: K 6 right, KP 9. Three of them asked
  for the morning's decision before step b1-10 had made it, so they have no reference. The record enters them as
  `declined`, its only outcome that is neither right nor wrong.
- **Their cost** is in the totals of K ($0.62) and KP ($1.19), and A has none. Most of it is the first request after
  each compaction, which writes the new context whatever the message is. That request read 12,860 tokens from the cache
  in K and 1,486 in KP; why they differ is not in the run's records.

## The step Pi refused

The side session's `/compact` (s-04) was sent and refused by Pi itself in all three arms: "Nothing to compact (session
too small)". No model request was recorded for it. The other 55 steps were answered in every arm.

## The files

`run.json` is the record: `python3 harness/workday.py report` builds it from the files here.

**Made again after the run**, from its saved raw data and with no model request. Four of KP's answers quoted the author
address of the arm's own commits, and the secret scan held the run for it. The public files were written again by the
runner's own code, with the address cut to `<email>`.

<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->
**Model requests.** 569 in all, one line each in `<arm>/requests.jsonl`: 441 recorded as sent (A 177, K 134, KP 130),
122 keep-warm refreshes (K 118, KP 4) and 6 compactions (K 3, KP 3).
<!-- end of the request count -->
Pi's own refreshes (A 68, K 1) passed the recorder and are among the requests recorded as sent. pi-cache-keeper's did
not: they are read from its log.
