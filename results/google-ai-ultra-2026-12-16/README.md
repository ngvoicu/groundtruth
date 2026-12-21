# Gemini 4 Carbon on Google AI Ultra (`pi` direct), 2026-12-16

Direct Pi `1.10.0` window on the Google AI Ultra plan login (`route: "google-ai-ultra"`, `arm: "pi"`,
`client: "pi"`), exported offline with `scripts/export_public_window.py` from the sanitized run record. There is no
gateway (`gw`) arm.

## Method & settings

- **Route, client & model**: `google-ai-ultra` (login), Pi `1.10.0` direct (`client: "pi"`), `gemini-4-carbon`,
  `effort: "low"` (`reasoning: "low"`), target prompt size `24,000` tokens (`real_tokens: 24000`, baseline `1,432`
  tokens).
- **Schedule**: `4` ages (`150 s`, `300 s`, `450 s`, `600 s`), `3` rounds spaced by `120 s` (`round_gap_s: 120`),
  `12` planned samples.
- **Window**: `2026-12-16T08:35:24+00:00` to `2026-12-16T08:50:17+00:00`, status `done`, `stopped: false`. `28` HTTP
  200 requests (`1` baseline + `2` control primes + `1` control check + `12` sample primes + `12` sample checks), all
  with `model_ok: true`, `transport_ok: true`, and `account_named: true`.

## Results

- **Control (`30.0 s`)**: initial control prime `pi-c-1` measured `25,484` input tokens (`+6.18%` above target,
  outside the `3%` tolerance); replacement control prime `pi-c-2` measured `23,676` tokens (`-1.35%`). The `30.0 s`
  control check hit warm with `21,619 / 23,702` cached tokens (`91.21%`).
- **Counting rules (`docs/counting-rules.md`)**: `counts = true`, `stands = true`, `not_counted = 0`,
  `all_warm_through_s = 150` (`2.5m`), `first_miss_s = 300` (`5m`), `proof.met = false` (no gateway arm).

| Target age | Target (s) | Warm / Counted | Warm by round (0, 1, 2) | Notes |
|---|---:|---:|:---|:---|
| `2.5m` | 150 | 3 / 3 | yes, yes, yes | `21,898/23,981`, `21,869/23,952`, `21,877/23,960` cached |
| `5m` | 300 | 2 / 3 | no, yes, yes | first miss (`r0`: `0/24,339`, `+443` vs prime `23,896`; see below) |
| `7.5m` | 450 | 2 / 3 | no, yes, yes | `r0` cold (`0/24,524`); `r1`, `r2` warm (`21,850/23,933`, `21,929/24,012`) |
| `10m` | 600 | 1 / 3 | no, no, yes | `r0`, `r1` cold (`0/24,493`, `0/24,430`); `r2` warm (`21,952/24,035`) |

## Transparent notes

- **First `300 s` check anomaly (`pi-real-300s-r0`)**: the first `300 s` check reported zero cached tokens and rose
  from `23,896` input tokens at priming to `24,339` at check (`+443` tokens, which is `417` unexplained extra input
  tokens above the `+26`-token increase observed on every other check) despite the usual client payload growth. The
  cause is unknown. All `12` checks remain counted.
- **Request count (`28` vs `27` approved)**: replacing the oversized initial control prime (`25,484` tokens) added one
  calibration prime, bringing the window to `28` HTTP 200 requests against `27` approved. The earlier smoke was
  separate.
- **Direct-only scope**: this window covers Pi direct (`pi`) without a Pi-through-Provimux (`pi+cliproxyapi`) arm, so
  cross-client proof is not met (`proof.met = false`).

## Files

- `gemini-4-carbon-pi.json`: sanitized offline public window export (`sha256: fa5d5cf5f806674e67de76e53169283eeeaee60f4bf057a19e5242f2653f6998`).
