# The 12-hour retention on the Codex login: GPT-6 Luna (2026-12-02)

One request, Pi straight to the Codex backend (arm `f` of `harness/codex_cache_ab.py`, the baseline only) with
`prompt_cache_options.ttl` `12h`, at 17:31: **HTTP 400, "prompt_cache_options is not supported on this model"**, as
GPT-6.1 Terra and GPT-6.2 Astra on 2026-11-30. The Codex plan does not take the 12-hour lifetime on GPT-6 Luna either.
`run.sh` is the script, as run; `ttl-probe-gpt-6-luna.jsonl` the published record (the client's own error text stays
private; `error_text` is the backend's message). A refusal costs nothing.
