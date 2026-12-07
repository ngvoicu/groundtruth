# Parity weekend audit: passed (2026-12-05 and 2026-12-06, Claude subscription)

- **Scope**: `claude-20261205` (`CHK-sat`, `B1`, `B2`, `B6` — 252 samples) and `claude-20261206` (`CHK-sun`, `B4`,
  `B7`, `B8`, `B9` — 360 samples); total **612 samples** across 7 parity windows (`plan/day-2026-12-05-claude.sh`,
  harness commit `708e9a2`).
- **Exit codes & scheduling**: all 9 entries exited `0`; `launchd.out` and `launchd.err` empty (`0` bytes) on both
  days; zero `REFUSED` or `DEFERRED` records; zero `watcher.tripped`; zero quiet-hour violations (all requests inside
  08:00–20:30 EET).
- **Controls & counting rules**: all 17 arm 30-second controls were warm on the first try (`30.1–30.2 s`). All
  **612 / 612** samples counted (`0` not counted, `0` late under `counting_rules.late`). Every counted priming was a
  single HTTP 200 model request within 3% of the 32,000-token target (`31,579–32,372`). Every `5m` window wrote only
  `cache_write_5m` (`0` tokens `1h`); every `1h` window wrote only `cache_write_1h` (`0` tokens `5m`).
- **Gateway upstream records (`B2`, `B7`, `B9`)**: complete on all three 1-hour windows (`75 / 75` HTTP 200 rows each,
  `0` retries, `0` keep-warm/other rows, `0` missing). Every request carried `cache_control.ttl: "1h"` on 4 breakpoints
  and kept `x-claude-code-session-id` identical to priming.
- **Isolation & pinned versions**: launched under an isolated pinned Pi `1.7.0` bundle (SHA-256 verified before each
  job) and pinned Claude Code `2.1.335` (`DISABLE_AUTOUPDATER=1`), with `pi-provimux` `105.0.13`, `pi-cache-keeper`
  `0.12.1`, and `Provimux` `8.1.8-pmx.4` (`0bff7cce1`, SHA-256 verified). No `session` arm ran; every Pi arm used only
  its per-window isolated `settings.json` (`cacheWarming: "off"`, `transport: "sse"`, `retry.enabled: false`,
  `defaultThinkingLevel: "low"`). No personal-settings path deviation (unlike excluded `spark-evening-2026-12-03`).
- **`B7` `3600s` handling**: Sonnet 5.5 at 1 hour recorded `9/12` warm on `own` (misses in rounds 4, 7, 8 at
  `3606.9s`, `3608.4s`, `3615.9s`), `11/12` on `pi` (miss in round 8 at `3618.5s`), and `11/12` on `gw` (miss in round
  8 at `3605.1s`). Kept accurately as `all_warm_through_s = 3300` / `first_miss_s = 3600` in `observed.json` and
  `undecided` (`n=12, b=0, c=2, p=0.5, next_stage=24`) in parity comparisons.
- **Billing state / usage credits**: The measuring account stayed on included plan usage throughout (usage credits
  were disabled); the usage-credits cache case remains unmeasured.
- **Sanitization**: sample tags (`gt-<tag>-`) stripped; `account` replaced with `account_named`; `limit_headers`
  reduced to sorted `limit_header_names`; `meter-reading` rows omitted; meter quota numbers nulled across `.jsonl`
  files and omitted from summaries and documentation. Zero credentials, tokens, cookies, non-public emails, home paths,
  or session files.
- **Excluded sibling run**: `spark-evening-2026-12-03` (`M1e`) remains excluded (default personal settings/launcher
  deviation on `session` arm and undecided at `n=20`).
