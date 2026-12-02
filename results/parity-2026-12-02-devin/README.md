# Cache parity on the Devin login: Opus 5.5, Sonnet 5.5, Haiku 5.5, Fable 5.2 (2026-12-02)

Route `devin`, the Devin login for both arms, `real` size 24,000 tokens. Arms: `own` (the Devin CLI, in-process,
keepalive off; the reference) and `gw` (Pi through a scratch Provimux **8.1.8-pmx.3**, pi-provimux **105.0.12** pinned
from npm). `harness/parity.py --go`, ages 4, 5 and 6.5 minutes (around the 5 minutes Devin serves from Anthropic), 12
rounds 120 s apart, each sample its own new session checked once.

## Results, Pi through Provimux (warm / counted)

| Model (start) | 4 min | 5 min | 6.5 min |
|---|---|---|---|
| Opus 5.5 (09:00) | 11 / 11 | 11 / 12 | 0 / 10 |
| Sonnet 5.5 (09:45) | 12 / 12 | 12 / 12 | 0 / 12 |
| Haiku 5.5 (10:30) | 12 / 12 | 12 / 12 | 0 / 12 |
| Fable 5.2 (11:15) | 12 / 12 | 12 / 12 | 0 / 12 |

Every cold check read 1,310 tokens (the gateway's own prompt), every warm one about 24,000: the 5-minute cache, ending
hard between 5 and 6.5 minutes. Fable on Devin is new; for Opus, Sonnet and Haiku the denser older runs still stand
(docs/counting-rules.md, I5).

**The Devin CLI's arm is not published.** Its controls were warm, but none of its 36 checks per window counted: no
answer was shown to be from the requested model ("the answer is not shown to be claude-…"), so no comparison was made.

## The rest of the day on Devin

- SWE-2.1 (08:00): stopped at once, the Devin CLI's two controls cold (no observable cache).
- GPT-6.1 Terra (12:00) and GPT-6 Luna (13:05): stopped, fewer than two arms with an observable cache.
- Gemini 4 Neon (14:10): **refused**, HTTP 429 "You have reached the rate limit for this model … reset in 1 hour".
  By the day's rule the group stopped: Gemini 4 Argon and the five Devin CLI ladders were not run.

Cost at Devin's prices: about 150 requests a window at 24,000 tokens, mostly cache reads; not metered by the runner.

## Files

Per window: `devin-<model>.jsonl` (the runner's raw file, public projection), `devin-<model>-upstream-public.jsonl`
and `devin-<model>-summary.txt`.
