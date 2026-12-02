# Input windows on the OpenAI API key, 2026-12-02

`harness/limits.py` straight to `api.openai.com` (Responses format, client `direct`, no gateway) with the OpenAI API
key, from 08:07. Per model: one request with a 10,000,000-token output cap, then halving between N = 100,000 and
1,100,000 until the accepted and refused sizes are at most 1,000 apart.

| Model | Accepted | Refused | Refused at N |
|---|---|---|---|
| `gpt-6.2-sol` | 921,299 | 922,276 | 922,265 |
| `gpt-6.2-astra` | 921,299 | 922,276 | 922,265 |
| `gpt-6.1-terra` | refused on billing | | |
| `gpt-6-luna` | refused on billing | | |

A refusal gives no count ("Your input exceeds the context window of this model."): its size is N + 11, as every
accepted request of the walk (600,000 → 600,011, …, 921,288 → 921,299). The documented 922,000 lies between the bounds.
The output request was accepted for Sol and Astra, so the API named no output limit.

At 08:10 the key ran out of credit: Terra's and Luna's first request (the output one) got HTTP 429 "You have no
credits remaining", and the walk ended there (`gpt-6.1-terra.jsonl`, `gpt-6-luna.jsonl` hold that row only). The
day's other OpenAI-key windows (Luna at 12 hours and at 30 minutes) stopped or never started for the same reason.

Cost at list price: 4,204,176 input tokens accepted per model (five context requests and the output one); at the
long-context prices above 272,000 tokens ($4 and $16 per million), about $16.8 for Sol and $67.3 for Astra.
