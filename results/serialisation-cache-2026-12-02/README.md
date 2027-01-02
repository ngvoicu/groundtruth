# Re-serialised conversation vs OpenAI's prompt cache (2026-12-02)

**Not yet measured.** The first attempt on 2026-12-02 (09:01 EET) was refused on every request with HTTP 429
`insufficient_quota` / `credit_balance_exhausted` ("You have no credits remaining"). Nothing was billed ($0), and no
cache result exists yet.

- `run.py`: direct HTTP to `https://api.openai.com/v1/responses` (key from `<client-home>/keys.env`, day rule `harness/day.py`,
  per-model flock so a doubled launch sends nothing, `$2.90` budget stop in `spent.json` with in-flight reservation).
  Synthetic prompt of about 40.7k tokens (`--lines 88`): unique first line + instructions + 6 tools, a user message,
  20 × (assistant message with `"logprobs": []`, `read` `function_call` with spaced JSON arguments, its output), and a
  final user message.
- Arms (each: send, wait from first answer's arrival to second send, resend):
  - `A`: byte-identical resend after 18 min (control; must hit or the run is undecided)
  - `B`: every `function_call` argument compacted (`separators=(",", ":")`) after 18 min
  - `C`: as `B`, after 5 min
  - `D`: only `"logprobs"` removed from assistant messages after 18 min
- Verified offline without `--go` (`python3 run.py --round 1 --model gpt-6.2-sol --arms A,B,C,D`):
  - `B`/`C`: 145,890 -> 145,790 bytes, first difference at byte 15,988 (first `function_call`)
  - `D`: 145,890 -> 145,570 bytes, first difference at byte 15,874 (first assistant message)
- Hard-coded prices in `run.py` match `providers.dev` `/api/v3/readings/openai` (dataset `6f655a7669755a93`,
  2027-01-01, standard global `<= 272k`; $/M for input / cache read / write 30m / write 12h / output):
  `gpt-6.2-sol` 2 / 0.1 / 2.5 / 5 / 10; `gpt-6.2-astra` and `gpt-6.3-astra` 8 / 0.4 / 10 / 20 / 40;
  `gpt-6.1-terra` 1 / 0.05 / 1.25 / 2.5 / 5.

Run once approved:

```bash
python3 results/serialisation-cache-2026-12-02/run.py --round 1 --model gpt-6.2-sol --arms A,B,C,D --go
```

Expected cost: about `$0.42` to `$0.72` (worst case `$0.82`, hard stop `$2.90`); duration about 20 minutes.
