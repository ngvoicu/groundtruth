# Cache parity on the Claude subscription: Sonnet 5.5 1-hour standalone re-measure (2026-12-08, B7b)

Standalone 1-hour cache-parity window (`plan/day-2026-12-08-claude-b7.sh`, `B7b`) for `claude-sonnet-5-5` on `claude-subscription`, measured side by side across Claude Code (`own`, reference), Pi direct (`pi`), and Pi through a scratch Provimux gateway (`gw`) on Tuesday 8 December 2026 (`16:25–17:55 EET`, `14:25:05–15:55:03 UTC`). All **108 of 108 samples** counted across 12 rounds (`36` per arm), superseding Sunday 6 December's `B7` (`results/parity-2026-12-05-claude/claude-sonnet-1h.jsonl`) and moving standing 1-hour retention from `3300s` (55 min) to **`3600s` (60 min)** across all three arms.

`B7b` is published **standalone** (not pooled via `continues` with Dec 6 `B7`) because `provimux`, `pi-provimux`, and `pi` upgraded from the v1 stack (`8.1.8-pmx.4`, `105.0.13`, `1.7.0`) to the released v2 stack (`8.1.17-pmx.1`, `105.1.2`, `1.8.0`) after `/api/v1` retirement stopped an earlier `14:30 EET` attempt at baseline with `0` samples.

## Setting and pinned versions

- **Route**: `claude-subscription`, one isolated `claude setup-token` login (`claude-parity.json`), one window under the login lock, inside daytime hours (`08:00–20:30 EET`).
- **Prompt size**: `real` target **32,000 tokens** (3% tolerance); every counted priming landed between `31,766` and `32,360` tokens.
- **Lifetime & ages**: `1h`, ages **3,300 s, 3,600 s, 3,900 s** (55, 60, 65 min), 12 rounds 120 s apart. Arms `own` (`CLAUDE_CODE_PROMPT_CACHE_TTL=1h`), `pi` (`PI_CACHE_RETENTION=long`), and `gw` (Pi + `pi-provimux` through scratch Provimux on `127.0.0.1:18520`, copying `routing.session-affinity` only, hash `e9d5db61638a`).
- **Concurrent check dispatch**: bounded pool `MAX_CHECK_WORKERS = 12` in `harness/parity.py`, keeping every `3600s` check within `3600.0–3600.2s` (compared to up to `3618.5s` under serial dispatch on Dec 6 `B7`). All 5 cold `3600s` checks on Dec 6 `B7` fired late (`3605.1–3618.5s`: `own` 3 cold at `3606.9–3615.9s`, `pi` 1 cold at `3618.5s`, `gw` 1 cold at `3605.1s`), which is why `B7b` re-tested exact `3600.0–3600.2s`.
- **Pi settings**: SSE transport, `cacheWarming: "off"`, retries disabled, `defaultThinkingLevel: "low"`. (`efforts_sent` reports `"none"` because the recorder inspects OpenAI Responses' `reasoning.effort` field.)
- **Pinned versions** (recorded in `versions.json` and the window's `versions` row):
  - **Claude Code**: `2.1.335` (`DISABLE_AUTOUPDATER=1`, launcher SHA-256 `b76fab0438c7...`)
  - **Pi**: `1.8.0` (`@earendil-works/pi-coding-agent`, `package.json` SHA-256 `c6cea1d1b729...`)
  - **pi-provimux**: `105.1.2` (`pi-extensions-2026-12-08`)
  - **pi-cache-keeper**: `0.13.0` (`pi-extensions-2026-12-08`; unused, no `session` arm ran)
  - **Provimux**: `8.1.17-pmx.1` (commit `1e4556a63`, gateway protocol 3, SHA-256 `1884898050eb...`)

## Results (warm / counted)

| Window | Date (EET start) | Model | Arm | 30 s control (read / input) | 55 min (`3300s`) | 60 min (`3600s`) | 65 min (`3900s`) | Against `own` (`parity_rule.py`) |
|---|---|---|---|---|---:|---:|---:|---|
| `B7b` | 2026-12-08 16:25 | Sonnet 5.5 | `own` | warm (30,271 / 32,106) | 12 / 12 | 12 / 12 | 0 / 12 | reference |
| `B7b` | 2026-12-08 16:25 | Sonnet 5.5 | `pi` | warm (31,979 / 32,005) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |
| `B7b` | 2026-12-08 16:25 | Sonnet 5.5 | `gw` | warm (31,229 / 32,201) | 12 / 12 | 12 / 12 | 0 / 12 | `same` at 3300s, 3600s, 3900s |

- All 36 checks at `3600s` ran at **`3600.0–3600.2s`** and hit (`12/12` per arm; `own` `3600.0–3600.1s`, `pi` `3600.1–3600.2s`, `gw` `3600.1–3600.2s`).
- At `3900s`, all 36 checks missed the conversation block, reading only each arm's shared prompt/tools prefix (`own`: `19,590`, `pi`: `2,375`, `gw`: `1,481`).
- Every write across the window used the 1-hour cache tier (`3,699,074` tokens `cache_write_1h`, `0` tokens `cache_write_5m`).
- Paired comparisons against `own`: `b=0, c=0, p=1.0` (`same`) for both `pi` and `gw` at `3300s`, `3600s`, and `3900s`.
- Gateway upstream records: `75 / 75` HTTP 200 rows (`0` retries), `cache_control.ttl: "1h"` on 4 breakpoints, `x-claude-code-session-id` affinity equal on every request.

## Gateway account recovery disclosure

Under Provimux `8.1.17-pmx.1` gateway protocol 3 (`X-Provimux-Protocol: 3`), legacy `X-Provimux-Account` response headers are omitted and the answering account marker is carried in a terminal `event: provimux.answered_attempt` SSE frame. The live run recorded all `75 / 75` verbatim wire receipts in `pmx/writable/logs/v1-messages-*.log`, and `gw`'s `36` samples were recovered offline via `harness/parity_upstream.py` + `harness/parity.py` (`replay_window` / `Window.name_accounts`) against a temporary copy (`75 / 75` exact `request_id == X-Provimux-Request-Id` matches, `0` nulls, `0` mismatches, `1` distinct hashed account marker `sha12:f0c616f4f30a`, single auth `claude-parity.json`, `1` distinct upstream organization ID and `1` distinct upstream workspace ID). See `AUDIT.md` for full details.

## Billing state

Included plan usage throughout (`billing_mode: "included"` on all `75 / 75` gateway receipts; usage credits disabled). The usage-credits cache case remains unmeasured.

## Files

- `claude-sonnet-1h.jsonl`: public projection of the replayed window (`gt-acc1feaf-` tag stripped, `account` replaced with `account_named`, recovered `gw` samples and requests tagged with `account_from: "the gateway's log"`, plan usage headers and readings omitted).
- `claude-sonnet-1h-upstream-public.jsonl`: `75` public upstream request rows emitted by `parity_upstream.project()` (hashed `account: "sha12:f0c616f4f30a"`).
- `claude-sonnet-1h-summary.txt`: text summary matching the window's public projection.
- `versions.json`: pinned client, extension, and gateway versions and SHA-256 digests.
- `AUDIT.md`: pre-publication audit and protocol-3 recovery disclosure.
