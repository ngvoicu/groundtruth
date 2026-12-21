# Gemini 4 Hydrogen on the Gemini API (`generateContent`), 2026-12-20

Plain probe (`src/cli.ts`, `0.3.7`) straight to `https://generativelanguage.googleapis.com/v1beta`
(`POST /models/gemini-4-hydrogen:generateContent`) with a Gemini API key, no proxy in between
(route `google-api`, client `direct`; `x-cpa-auth-kind` absent on all 86 replies).

## Method & settings

- **Format & model**: `generate-content`, `model: "gemini-4-hydrogen"`, `thinkingConfig.thinkingLevel: "LOW"`
  (`reasoning: "low"`), `maxOutputTokens: 16`, `stream: false`, no cache key or session ID (`cacheKey: "none"`,
  `sessionId: "none"`), no extra body fields.
- **Prompt size**: target ~24,000 tokens of words filler (`22,558`–`22,821` measured prompt tokens across the 42
  sample primings; median `22,680`). Warm threshold `0.5` (`>= 50%` of the prompt and `>= 500` cached tokens).
- **Schedule**: standard ladder (`std`, 14 ages from `2.5m` to `2h`), `3` replicas per age.
- **Window**: `2026-12-20T10:39:17.589Z` to `2026-12-20T12:39:49.801Z`, status `completed`. `86` answered requests
  (`2` control + `42` primes + `42` checks), `0` errors, `0` late checks, `modelVersion: "gemini-4-hydrogen"` on
  every recorded priming and check.

## Results

- **Control (immediate re-send)**: prime `0 / 22,708` cached; re-send `20,639 / 22,708` (`90.89%`, warm).
- **Counting rules (`docs/counting-rules.md`)**: `counts = true`, `all_warm_through_s = 3600` (`1h`),
  `first_miss_s = 4500` (`75m`), `unfinished = {}`.

| Target age | Target (s) | Warm / Checks | Actual ages (s) | Notes |
|---|---:|---:|---|---|
| `2.5m` | 150 | 3 / 3 | 150.0, 152.5, 154.2 | all warm (`90.8%`–`90.9%` cached) |
| `5m` | 300 | 3 / 3 | 300.0, 302.1, 304.8 | all warm |
| `7.5m` | 450 | 3 / 3 | 450.0, 451.6, 452.6 | all warm |
| `10m` | 600 | 3 / 3 | 600.0, 601.9, 603.2 | all warm |
| `15m` | 900 | 3 / 3 | 900.0, 902.9, 914.7 | all warm |
| `20m` | 1200 | 3 / 3 | 1200.0, 1201.1, 1203.1 | all warm |
| `25m` | 1500 | 3 / 3 | 1500.0, 1501.3, 1507.2 | all warm |
| `30m` | 1800 | 3 / 3 | 1800.0, 1801.4, 1802.5 | all warm |
| `40m` | 2400 | 3 / 3 | 2400.0, 2401.7, 2404.7 | all warm |
| `50m` | 3000 | 3 / 3 | 3000.0, 3001.5, 3003.4 | all warm |
| `1h` | 3600 | 3 / 3 | 3600.0, 3601.8, 3603.2 | all warm (`33 / 33` warm through `1h`) |
| `75m` | 4500 | 1 / 3 | 4500.0, 4502.4, 4504.1 | first miss (r1, r2 cold; r3 warm) |
| `90m` | 5400 | 1 / 3 | 5400.0, 5401.3, 5403.1 | mixed (r1 warm; r2, r3 cold) |
| `2h` | 7200 | 3 / 3 | 7200.0, 7202.1, 7203.0 | all warm again (non-monotonic tail) |

Every check from `2.5m` through `1h` (`33 / 33`) hit warm. Misses appeared at `75m` (`1 / 3`) and `90m` (`1 / 3`),
while all three checks at `2h` hit warm again; the counting rules stop at the first miss (`4500 s`), giving a safe
lifetime of **`1h` (`3600 s`)**.

## Scope & tariff notes

- **Direct API ladder only**: C3 parity (Pi direct / Pi through Provimux) was skipped by owner decision; this
  direct `generateContent` ladder is published standalone.
- **Tariff boundary**: Measured under Google's pre-2027-01-12 free-write tariff (until `2027-01-11`); re-evaluate
  when Google's `1.25x` cache-write pricing starts on `2027-01-12`.

## Files

- `gemini-4-hydrogen-generate-content-low-2026-12-20T10-39-17.json`: sanitized TypeScript probe `0.3.7` result file.
