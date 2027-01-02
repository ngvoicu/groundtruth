# Calibration of 2027-01-02, GPT-6.2 Sol on the OpenAI key

Scenario 1.0's first calibration run on the OpenAI API key, 08:30 to 17:40 EET: four identical instances of Pi 1.11.0
alone (`A`, `A.2`, `A.3`, `A.4`) side by side on one clock, with GPT-6.2 Sol on the main session and GPT-6 Luna on the
side session. No arm ran `pi-cache-keeper` or Provimux. The run measures run-to-run spread on Scenario 1.0 and sets its
calibrated margin.

| Arm | The day, at API price | Requests | Read from the cache | Breaks that ended cold, of 8 | Recall |
|---|---|---|---|---|---|
| A | $4.03 | 168 | 97.5% | 3 | 8 of 9, one without a reference |
| A.2 | $3.72 | 158 | 97.3% | 3 | 8 of 9, one without a reference |
| A.3 | $3.75 | 163 | 97.4% | 3 | 8 of 9, one without a reference |
| A.4 | $3.62 | 160 | 97.5% | 3 | 8 of 9, one without a reference |

**Total cost:** $15.11 across all four arms (mean $3.78, range $3.62 to $4.03, or 10.8% of the mean). **Read the caveats
in `notes.json` before using a figure.**

## Spread and calibrated margin

Across the four identical arms (`df = 3`, two-sided 95% `t = 3.182`):

- **Relative sample standard deviation (`s`):** 4.611%
- **Calibrated margin (`t * sqrt(2) * s`):** **20.75%** (replacing the provisional 10% margin for Scenario 1.0)

With a single four-arm calibration (`df = 3`), the `t` factor (`3.182`, making `t * sqrt(2) = 4.50`) turns a 4.611%
spread into a 20.75% margin. A second four-arm calibration run pools to `df = 6` (`t = 2.447`).

## Where the dollars went

| | A | A.2 | A.3 | A.4 |
|---|---|---|---|---|
| Read from the cache | $2.36 | $2.13 | $2.16 | $2.11 |
| Written to the cache (30 min) | $1.41 | $1.35 | $1.36 | $1.30 |
| Output | $0.25 | $0.24 | $0.23 | $0.21 |
| **In all** | **$4.03** | **$3.72** | **$3.75** | **$3.62** |

Plain uncached input cost under a cent in every arm ($0.0009 to $0.0010); on the OpenAI API key, OpenAI reports cache
writes, priced at $2.50 a million tokens on GPT-6.2 Sol ($0.125 on GPT-6 Luna). No arm compacted and no arm sent
keep-warm refreshes.

The spread between `A` ($4.03) and `A.4` ($3.62) comes from the model's own choices across the day: `A` sent 8 more
requests (168 against 160) and ended the main session at 202,362 tokens against `A.4`'s 187,338, so it read more cached
tokens on every turn ($0.25 more in cache reads), wrote more new tokens ($0.12 more in cache writes, including slightly
larger prompts after the two main-session cold breaks), and wrote slightly more output ($0.04 more).

## Breaks

Every arm had the exact same break outcomes — 5 hits and 3 misses, all explained by OpenAI's 30-minute cache lifetime,
and 0 unexplained misses:

- **Hit in all four arms:** coffee (21 min), stand-up (29.8 min edge break), bathroom (11 min), teammate (23 min) and
  last coffee (16 min).
- **Missed in all four arms (0 tokens read):** lunch (136 min, $0.39 to $0.42 over a hit), client call (54 min, $0.40
  to $0.45 over a hit) and the side session's idle gap (86 min, under $0.01 over a hit).

The first request of every session read 0 tokens from the cache in every arm, and no arm's settings changed during the
day.

## Recall, retried 503, and the step Pi refused

- **Transient HTTP 503 on `A.3`:** At 09:15:03 EET (`07:15:03Z`) during step `b1-08`, arm `A.3` received one transient
  HTTP 503 from OpenAI (`$0.00`, no tokens billed). Pi retried automatically 12 seconds later and hit the cache
  (`118,902` of `118,905` prior prompt tokens read), so step `b1-08` finished normally. That retried attempt is counted
  in `A.3`'s 163 recorded requests (`162` answered HTTP 200 and `1` retried HTTP 503). No other request returned a
  non-200 status.
- **Recall:** 8 confirmed right of 9 in all four arms, 0 wrong. At step `b1-06`, `npx vitest run` timed out before
  printing suite-wide totals in every arm (240 seconds in `A`, `A.2` and `A.3`; 200 seconds in `A.4`). Every arm
  truthfully reported the timeout and its partial skip count at `r-lunch-3`, entered as `declined` (no reference).
- **Step `s-04`:** The side session's `/compact` (16:40 EET) was sent and refused by Pi itself in all four arms:
  "Nothing to compact (session too small)". No model request was recorded for it. The other 55 steps were answered in
  every arm.

## The files

`run.json` is the record: `python3 harness/workday.py report` builds it from the files here.

<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->
**Model requests.** 649 in all, one line each in `<arm>/requests.jsonl`: 649 recorded as sent (A 168, A.2 158, A.3
163, A.4 160).
<!-- end of the request count -->
