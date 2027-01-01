# Gemini Helium on Google AI Ultra (`pi` direct), 2027-01-01

Direct Pi `1.12.0` window on the Google AI Ultra plan login (`route: "google-ai-ultra"`, `arm: "pi"`,
`client: "pi"`), exported offline with `scripts/export_public_window.py` from the sanitized run record. There is no
gateway (`gw`) arm.

## Method & settings

- **Route, client & model**: `google-ai-ultra` (login), Pi `1.12.0` direct (`client: "pi"`), `gemini-helium`,
  `effort: "low"` (`reasoning: "low"`), target prompt size `24,000` tokens (`real_tokens: 24000`, baseline `1,425`
  tokens).
- **Schedule**: the `extended` ladder of `10` ages (`150 s`, `300 s`, `450 s`, `600 s`, `900 s`, `1200 s`, `1800 s`,
  `3600 s`, `4500 s`, `7200 s`), `3` rounds spaced by `120 s` (`round_gap_s: 120`), `30` planned samples.
- **Window**: `2027-01-01T10:23:04+00:00` to `2027-01-01T12:27:43+00:00`, status `done`, `stopped: false`. `64` HTTP
  200 requests (`1` baseline + `2` control primes + `1` control check + `30` sample primes + `30` sample checks), all
  with `model_ok: true`, `transport_ok: true`, and `account_named: true`.

## Results

- **Control (`30.0 s`)**: initial control prime `pi-c-1` measured `25,204` input tokens (`+5.02%` above target,
  outside the `3%` tolerance); replacement control prime `pi-c-2` measured `23,739` tokens (`-1.09%`). The `30.0 s`
  control check hit warm with `21,684 / 23,805` cached tokens (`91.09%`).
- **Counting rules (`docs/counting-rules.md`)**: `counts = true`, `stands = true`, `not_counted = 0`,
  `all_warm_through_s = 1200` (`20m`), `first_miss_s = 1800` (`30m`), `unchecked_between_s = null`,
  `proof.met = false` (no gateway arm).

| Target age | Target (s) | Warm / Counted | Warm by round (0, 1, 2) | Notes |
|---|---:|---:|:---|:---|
| `2.5m` | 150 | 3 / 3 | yes, yes, yes | `21,956/24,049`, `21,945/24,027`, `22,034/24,137` cached |
| `5m` | 300 | 3 / 3 | yes, yes, yes | `22,157/24,246`, `22,156/24,237`, `22,090/24,171` cached |
| `7.5m` | 450 | 3 / 3 | yes, yes, yes | `22,148/24,229`, `22,110/24,228`, `22,145/24,226` cached |
| `10m` | 600 | 3 / 3 | yes, yes, yes | `22,041/24,147`, `22,107/24,208`, `22,109/24,190` cached |
| `15m` | 900 | 3 / 3 | yes, yes, yes | `22,100/24,205`, `22,183/24,281`, `22,162/24,245` cached |
| `20m` | 1200 | 3 / 3 | yes, yes, yes | `22,104/24,185`, `22,123/24,259`, `22,067/24,171` cached |
| `30m` | 1800 | 2 / 3 | no, yes, yes | first miss (`r0`); `0/24,190`, `21,997/24,078`, `22,204/24,299` cached |
| `1h` | 3600 | 2 / 3 | yes, yes, no | `22,073/24,154`, `21,943/24,037`, `0/24,183` cached |
| `75m` | 4500 | 0 / 3 | no, no, no | `0/24,159`, `0/24,255`, `0/24,083` cached |
| `2h` | 7200 | 0 / 3 | no, no, no | `0/24,178`, `0/24,319`, `0/24,116` cached |

## Transparent notes

- **Earlier windows the same day**: a control smoke and a separate 10-minute `quick` ladder ran earlier the same day.
  `gemini-helium` stayed warm through `10m`, so this `extended` ladder of `10` ages followed. Both earlier runs were
  separate and are not published here.
- **Mixed ages after the first miss**: `30m` and `1h` each hit in `2` of `3` rounds, so a prompt can stay cached past
  `20m`, but not every time. `75m` and `2h` were cold in every round. The published value is `20m`, the last age before
  the first miss.
- **Request count (`64` vs `63` estimated)**: replacing the oversized initial control prime (`25,204` tokens) added one
  calibration prime, bringing the window to `64` HTTP 200 requests against `63` estimated.
- **Direct-only scope**: this window covers Pi direct (`pi`) without a Pi-through-Provimux (`pi+cliproxyapi`) arm, so
  cross-client proof is not met (`proof.met = false`).

## Files

- `gemini-helium-pi.json`: sanitized offline public window export (`sha256: e7731bd8b3e8300899a028a5d979fe93d7bfa90a50e37d7fd30af092eca1d189`).
