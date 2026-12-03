# Cache parity on the Codex login: GPT-6.2 Sol and GPT-6 Luna (2026-12-02)

Route `codex-subscription`, the Codex CLI login for every arm, `real` size 24,000 tokens, reasoning low, no lifetime
asked (the plan documents none). Arms: `own` (the Codex CLI 0.172.0, the reference), `pi` (Pi direct, provider
`openai-codex`), `gw` (Pi through a scratch Provimux **8.1.8-pmx.3**, commit `3ff7e74d3`, a pinned copy) and `session`
(Pi through the gateway with pi-cache-keeper; not published as a cache run). Pi's extensions were the released
**pi-provimux 105.0.12** and **pi-cache-keeper 0.12.1** from npm, installed in a folder of the day's own and recorded in
each file's start line (`drivers.session.extensions`), never the shared checkouts. `harness/parity.py --go`, ages 5
and 30 minutes, 12 rounds 120 s apart, each sample its own new session checked once.

Two ages give a floor and a comparison, not the value: where no lifetime is documented, the value is the dense Codex
CLI ladder's (docs/counting-rules.md, I5: an arm of a window never stands over a denser run of its setting).

## Results (warm / counted)

| Model | Arm | 5 min | 30 min | Against `own` (parity rule, one day) |
|---|---|---|---|---|
| GPT-6.2 Sol (08:45) | `own` | 20 / 22 | 14 / 23 | reference |
| | `pi` | 20 / 22 | 21 / 23 | same at 5 min; at 30 min a candidate for warmer (b 1, c 9; extended 12 rounds) |
| | `gw` | — | — | not measured: dropped after two cold controls in a burst of backend misses (see below); measured again on 2026-12-03 |
| GPT-6 Luna (12:05) | `own` | 10 / 12 | 10 / 12 | reference (first control cold, a second in a new session warm) |
| | `pi` | 12 / 12 | 12 / 12 | undecided (b 0, c 2) |
| | `gw` | 11 / 12 | 12 / 12 | undecided |

- The Codex CLI misses at random on this backend (Sol 9 of 23 cold at 30 minutes, Luna 2 of 12 at each age; its cold
  checks read 11,648 to 16,256 tokens, about the client's own prompt and tools, never the sample's block): its arm's safe value is 0 on both, the rule's reading
  of one cold check. Pi, on the same login and in the same rounds, missed less.
- Sol's `small` rows (Pi direct at 2,900 and 8,400 tokens, 30 minutes) are another setting and not published as this
  run: 0 of 24 warm at 2,900 and 17 of 24 at 8,400. Size decides here, as in docs/cache-parity.md, section 1.1.
- Pi through Provimux on Sol was **not measured**. This README said before that the `gw` arm read no cache; that was
  wrong. The arm was dropped after its two 30-second controls (08:46 and 08:47) read 0 cached tokens, and the window
  ran without it. Those controls fell in a burst of backend misses that also hit Pi direct and the session arm: from
  08:46 to 08:55, 4 of the window's 9 checks were cold across three arms (`gw` twice, `pi` once, `session` once);
  from 08:57 to 09:20, 1 of 33. Not a refusal; the same arm was warm on Luna four hours later. Measured again on
  3 December with the same pins ([`parity-2026-12-03-codex-sol-gw/`](../parity-2026-12-03-codex-sol-gw/)): its
  first control was warm, and it was warm 10 of 12 at 5 minutes and 10 of 12 at 30, against Pi direct's 12 of 12
  and 10 of 12 in the same rounds.

## Stopped windows

GPT-6.2 Astra (09:55, run at 10:33) and GPT-6.1 Terra (11:00) stopped before any sample: the gateway arm's first
requests got HTTP 502 `server_is_overloaded` from the Codex backend (retry-after about 5 minutes); no account refusal,
the meter at 7 to 8 % of the week. Terra was not run again: no window fit before 20:30 (refused at 20:29 by the day
rule).

Astra was run again from 18:59 and is **not published**: GPT-6.2 Astra's turns were slow that evening, so 54 of its 72
samples were checked late (39 of the 48 at 5 minutes) and left out by the rule, and the day ended at 20:30 with 24
samples not yet primed or checked (stopped, upstream record incomplete: 81 rows for 84 gateway requests). Its 18
counted checks were all warm but one (the session arm at 30 minutes); too few for a reading. The Codex CLI ladder of
Astra that afternoon ran late in the same way. Meter 21 → 24 %.

**Load on the measuring machine, 20:14 to about 20:21.** Another task ran a heavy test suite on this computer then
(3 cores, about 5.5 minutes) while this Astra window ran. The runner sent no request from 20:10:45 to 20:19:20
(8.5 minutes, from before the load began). Its samples in that span, marked here as **affected by load on the
measuring machine**:

- 6 checks at 5 minutes, due 20:14:50 to 20:15:27, sent 20:19:20 to 20:19:57 (555 to 571 s after priming): **late**
  by the runner's own rule, so not counted (pi r7 and r8, gw r7 and r8, own r8, session r8). All warm.
- 8 checks at 30 minutes, due 20:19:31 to 20:20:14, sent 20:20:03 to 20:20:37 (1,818 to 1,836 s): on time by the
  rule, counted, all warm (own, pi, gw, session r6 and r7).
- 4 primings at 20:20:40 to 20:20:52 (5-minute samples r9), checked at 20:29:21 to 20:29:36 (521 to 525 s): late,
  not counted.

None of these is dropped from the record or kept without this mark; the window is not published either way. The load
does not explain the window: the other 44 of its 54 late samples were primed from 19:03:38 to 20:09, before the load began.

## Cost

The plan's meter (`x-codex-primary-used-percent`, the week): Sol 5 → 7 %, Luna 10 → 11 %. At the plan's 0.018 points
a request of 24,000 tokens: Sol 398 requests, about 7 points; Luna 206, about 3.7.

## Files

Per window: `codex-<model>.jsonl` (the runner's raw file, sample ids without their tag, accounts as named or not,
limit headers by name), `codex-<model>-upstream-public.jsonl` (the public projection of the gateway's upstream record)
and `codex-<model>-summary.txt`.
