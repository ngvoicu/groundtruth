# GPT-6.3 Astra through the Codex CLI on the ChatGPT plan, 2026-12-27

One run: route `codex-subscription`, client `codex-cli` (0.180.0), model `gpt-6.3-astra`, on the owner's subscription
login in a dedicated state folder. It is the first measurement of this model here. **Every check was warm through
30 minutes; the first misses came at 40.**

It was run by day and by hand, from commit `8b60a14`, not as a night of `harness/night.py`:

```bash
python3 harness/probe.py --harness codex --model gpt-6.3-astra --schedule std --replicas 4 \
  --edge 30m,40m --edge-replicas 6 --label CX-ASTRA
```

Method as the first own-client nights ([`docs/own-clients.md`](../../docs/own-clients.md)): a ~3,000-word block of
random filler per sample, primed in a new session and resumed once at its age; the 30-second control first; effort
`low`; samples of an age in three waves at least five minutes apart. This run takes 4 samples per age, and 6 at 30 and
40 minutes. A check counts only when it is one model request, on time and answered by the requested model.

**Audited** ([`AUDIT.md`](AUDIT.md)): all 183 rows and the 62 Codex session files behind them. The audit says which two
items of the night checklist a run started by hand does not have (a console log and the everyday report).

## What came out

Control 1 of 1 warm. 45 of 58 timed checks warm; none late, invalid, failed or retried.

| Age | Warm / checked |
|---|---:|
| 2.5 min | 4/4 |
| 5 min | 4/4 |
| 7.5 min | 4/4 |
| 10 min | 4/4 |
| 15 min | 4/4 |
| 20 min | 4/4 |
| 25 min | 4/4 |
| 30 min | 6/6 |
| 40 min | 2/6 |
| 50 min | 2/4 |
| 60 min | 2/4 |
| 75 min | 1/4 |
| 90 min | 3/4 |
| 2 h | 1/2 |

- **Safe value: 30 minutes** (`all_warm_through_s` 1,800; `first_miss_s` 2,400). Between 30 and 40 minutes nothing was
  checked.
- **After 30 minutes a hit is a matter of chance.** 11 of 24 checks from 40 minutes to 2 hours were warm, and no tested
  age was all cold, so the run shows no age by which the cache is certainly gone.
- **2 hours has 2 checks of 4.** The day rule (nothing is sent from 20:30 local time) ended the run before the last two
  came due. Both are far past the first miss and could not change the safe value.
- **Warm and cold are far apart.** Primings were 19,360 to 19,517 input tokens (median 19,440), of which the client's own
  shared part is 11,836. Warm checks read 19,200 to 19,510 tokens from the cache, cold ones 9,344 to 11,392 (part of the
  shared prefix only).

## What it does not show

- **Not a proof by the bar of [`docs/proof.md`](../../docs/proof.md).** The prompts are below its realistic size (24,000
  tokens), and neither Pi nor Pi through Provimux has been measured with this model on this login. `observed.json` says
  both in the run's `proof`.
- One client on one login on one day.

## Files

- `CX-ASTRA.jsonl`: the run, written through `harness/probe.py`'s public allowlist (no client version, no client text, a
  session by its number, a reported model only as `model_matches`).
- `AUDIT.md`: the audit.
- Not in the repository: the private run record and the client's state folder.
