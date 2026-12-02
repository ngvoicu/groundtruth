# Input windows on the Codex login, 2026-12-02

The input window that the ChatGPT plan's backend accepts through the Codex login, measured with `harness/limits.py`
through a scratch Provimux 8.1.8-pmx.3 (`3ff7e74d3`) on port 18530, holding the Codex CLI login's access token
(`harness/codex_cache_ab.py gateway-up`; refreshed first by one Codex CLI request in its own state folder). Responses
format, `"Reply with just OK." + " hello" × N`, a 16-token reply. `run.sh` is the script, as run.

Per model: one request with a 10,000,000-token output cap, then N = 921,000 first (`--check-lo`), then N = 923,000
(expected refused), then halving between the two until the accepted and refused sizes are at most 200 apart. A
refusal is free; only accepted requests cost quota. Each model's rows are in `<model>.jsonl`, the first row naming the
route, the client and the Provimux version.

## A0, 08:00: GPT-6.2 Sol, GPT-6.2 Astra, GPT-6 Sol

| Model | Accepted | Refused | Refused at N |
|---|---|---|---|
| `gpt-6.2-sol` | 921,511 | 921,636 | 921,625 |
| `gpt-6.2-astra` | 921,511 | 921,636 | 921,625 |
| `gpt-6-sol` | 921,761 | 921,886 | 921,875 |

Tokens are the backend's own count of each accepted request (`promptTokens`). A refusal gives no count ("Your input
exceeds the context window of this model."): its size is converted from N with the accepted requests of the same walk,
which all count N + 11 tokens (921,000 → 921,011, 921,500 → 921,511, and for GPT-6 Sol 921,750 → 921,761).

- All three refuse below the documented maximum input of 922,000. The walks of 2026-11-17 on this login (GPT-6.1 Sol,
  GPT-6 Astra, GPT-6 Luna) refused 922,300 and accepted 921,500, without a request in between.
- **No output limit:** the request with a 10,000,000-token output cap was accepted (status 200) for each model, so the
  backend named no output limit and this walk gives none.

These three rows are in `observed.json` (`limits`, route `codex-subscription`, client `cliproxyapi`).
