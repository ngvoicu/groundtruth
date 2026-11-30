# The 12-hour cache request on the Codex plan: GPT-6.1 Terra and GPT-6.2 Astra (2026-11-30)

The same single request `gpt-6.2-sol` got on 2026-11-29 (`results/codex-cache-ab-2026-11-29/ttl-probe.jsonl`), now for
the plan's other two current models: Pi 1.7.0 straight to the Codex backend over SSE (`codex_cache_ab.py` arm f,
`--smoke`, now with `--model`), on the harness's own Codex CLI login (ChatGPT Pro plan), reasoning low, with
`prompt_cache_options: {"ttl": "12h"}` added to the body by the recorder (`GT_CACHE_TTL=12h`). Route
`codex-subscription`. Sent between parity windows (none running).

| Model | Time (UTC) | `prompt_cache_options` sent | Answer | Result |
|---|---|---|---|---|
| `gpt-6.1-terra` | 09:18:49 | `{"ttl": "12h"}` | HTTP 400, `prompt_cache_options is not supported on this model` | **refused** |
| `gpt-6.2-astra` | 09:18:51 | `{"ttl": "12h"}` | HTTP 400, `prompt_cache_options is not supported on this model` | **refused** |

The upstream record (the recorder's row of the request Pi sent) shows the field in the body of each request
(`cache_options_sent`), the model named as asked, one model request each. No answer, so nothing was cached or billed
as a write; nothing was checked later. As for Sol, the message refuses the field itself, not the value: on the Codex
plan none of Sol, Terra and Astra offers a way to ask for a cache lifetime.

**Before these, the login had to be refreshed.** The first two requests (09:17:45 and 09:17:48 UTC) got HTTP 401,
`Your authentication token has expired`, though the access token's own expiry was three days ahead; Codex CLI's status
command did not refresh it (last refresh 2026-11-23). One Codex CLI request in its state folder (09:18:42, `--arms a
--smoke`, `gpt-6.1-terra`, answered, 14,741 input tokens) refreshed it, as `handoff.check_fresh` says to do; then the
two requests above were sent again. Those files: `*.expired-401.jsonl` and `refresh-codex-cli.jsonl`.

Files: `ttl-probe-gpt-6.1-terra.jsonl`, `ttl-probe-gpt-6.2-astra.jsonl` (the results), the two `*.expired-401.jsonl`,
`refresh-codex-cli.jsonl`, `run.sh`. Published by `codex_cache_ab.py publish`: the account is a label, Pi's error
output is kept private but for the answer's own error line, the quota meters only.
