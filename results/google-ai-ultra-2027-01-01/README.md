# Google AI Ultra (`pi` direct), 2027-01-01

Three direct Pi `1.12.0` windows on the Google AI Ultra plan login (`route: "google-ai-ultra"`, `arm: "pi"`,
`client: "pi"`), each exported offline with `scripts/export_public_window.py` from its sanitized run record. None has a
gateway (`gw`) arm. The folder is dated by the UTC day on which the windows started.

| Model | Started (UTC) | Counted samples | Every check warm through | First miss |
|---|---:|---:|---:|---:|
| `gemini-helium` | 10:23 | 30 / 30 | `20m` | `30m` |
| `gemini-4-neon` | 20:30 | 42 / 42 | `90m` | `2h` |
| `gemini-4-hydrogen` | 22:36 | 42 / 42 | `50m` | `1h` |

## Gemini Helium (`gemini-helium`)

### Method & settings

- **Route, client & model**: `google-ai-ultra` (login), Pi `1.12.0` direct (`client: "pi"`), `gemini-helium`,
  `effort: "low"` (`reasoning: "low"`), target prompt size `24,000` tokens (`real_tokens: 24000`, baseline `1,425`
  tokens).
- **Schedule**: the `extended` ladder of `10` ages (`150 s`, `300 s`, `450 s`, `600 s`, `900 s`, `1200 s`, `1800 s`,
  `3600 s`, `4500 s`, `7200 s`), `3` rounds spaced by `120 s` (`round_gap_s: 120`), `30` planned samples.
- **Window**: `2027-01-01T10:23:04+00:00` to `2027-01-01T12:27:43+00:00`, status `done`, `stopped: false`. `64` HTTP
  200 requests (`1` baseline + `2` control primes + `1` control check + `30` sample primes + `30` sample checks), all
  with `model_ok: true`, `transport_ok: true`, and `account_named: true`.

### Results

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

### Transparent notes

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

## The two night windows (Neon and Hydrogen)

- **A one-time exception**: they ran at night, back to back, under a one-time exception to our own rules for this route:
  one model a day, at most 100 requests a day, and daytime hours only. The rule that the first refusal stops a window,
  with no retries, stayed on. Neither window was refused.
- **A test before each**: each model first got a separate 2-request test at the window's prompt size (one priming and
  one re-send 30 seconds later): Neon's at 20:04 UTC, Hydrogen's at 22:35 UTC. Both were warm. Neither is published
  here.
- **Two starts that sent nothing**: two starts of Hydrogen's window stopped on a folder name already taken by its test
  run of the same minute, before sending any request. The third start is the window published here.
- **No quota figures** are recorded or published.

## Gemini 4 Neon (`gemini-4-neon`)

### Method & settings

- **Route, client & model**: `google-ai-ultra` (login), Pi `1.12.0` direct (`client: "pi"`), `gemini-4-neon`,
  `effort: "low"` (`reasoning: "low"`), target prompt size `24,000` tokens (`real_tokens: 24000`, baseline `1,430`
  tokens).
- **Schedule**: the `standard` ladder of `14` ages (`150 s`, `300 s`, `450 s`, `600 s`, `900 s`, `1200 s`, `1500 s`,
  `1800 s`, `2400 s`, `3000 s`, `3600 s`, `4500 s`, `5400 s`, `7200 s`), `3` rounds spaced by `120 s`
  (`round_gap_s: 120`), `42` planned samples.
- **Window**: `2027-01-01T20:30:02+00:00` to `2027-01-01T22:35:09+00:00`, status `done`, `stopped: false`. `88` HTTP
  200 requests (`1` baseline + `2` control primes + `1` control check + `42` sample primes + `42` sample checks), all
  with `model_ok: true`, `transport_ok: true`, and `account_named: true`.

### Results

- **Control (`30.0 s`)**: initial control prime `pi-c-1` measured `25,107` input tokens (`+4.61%` above target,
  outside the `3%` tolerance); replacement control prime `pi-c-2` measured `23,923` tokens (`-0.32%`). The `30.0 s`
  control check hit warm with `21,868 / 23,973` cached tokens (`91.22%`).
- **Counting rules (`docs/counting-rules.md`)**: `counts = true`, `stands = true`, `not_counted = 0`,
  `all_warm_through_s = 5400` (`90m`), `first_miss_s = 7200` (`2h`), `unchecked_between_s = null`,
  `proof.met = false` (no gateway arm).

| Target age | Target (s) | Warm / Counted | Warm by round (0, 1, 2) | Notes |
|---|---:|---:|:---|:---|
| `2.5m` | 150 | 3 / 3 | yes, yes, yes | `22,118/24,290`, `22,060/24,166`, `22,059/24,229` cached |
| `5m` | 300 | 3 / 3 | yes, yes, yes | `22,084/24,258`, `22,129/24,309`, `21,885/23,983` cached |
| `7.5m` | 450 | 3 / 3 | yes, yes, yes | `21,996/24,173`, `22,063/24,168`, `22,069/24,241` cached |
| `10m` | 600 | 3 / 3 | yes, yes, yes | `21,976/24,081`, `21,986/24,093`, `21,934/24,041` cached |
| `15m` | 900 | 3 / 3 | yes, yes, yes | `22,138/24,275`, `21,963/24,068`, `22,107/24,213` cached |
| `20m` | 1200 | 3 / 3 | yes, yes, yes | `22,033/24,138`, `21,968/24,074`, `21,954/24,052` cached |
| `25m` | 1500 | 3 / 3 | yes, yes, yes | `22,057/24,163`, `22,083/24,257`, `21,980/24,086` cached |
| `30m` | 1800 | 3 / 3 | yes, yes, yes | `21,984/24,158`, `22,100/24,207`, `21,953/24,060` cached |
| `40m` | 2400 | 3 / 3 | yes, yes, yes | `22,087/24,194`, `22,207/24,305`, `22,036/24,141` cached |
| `50m` | 3000 | 3 / 3 | yes, yes, yes | `22,008/24,146`, `22,030/24,135`, `21,970/24,075` cached |
| `1h` | 3600 | 3 / 3 | yes, yes, yes | `22,055/24,228`, `21,937/24,116`, `22,075/24,181` cached |
| `75m` | 4500 | 3 / 3 | yes, yes, yes | `21,975/24,113`, `21,975/24,113`, `22,107/24,213` cached |
| `90m` | 5400 | 3 / 3 | yes, yes, yes | `21,974/24,155`, `22,032/24,206`, `22,018/24,124` cached |
| `2h` | 7200 | 1 / 3 | no, yes, no | first miss (`r0`); `0/24,204`, `22,077/24,215`, `0/24,146` cached |

### Transparent notes

- **Only the oldest age missed**: every check through `90m` was warm. At `2h`, `1` of `3` rounds hit, so a prompt can
  stay cached that long, but not every time. Nothing older than `2h` was tested. The published value is `90m`, the last
  age before the first miss.
- **Request count**: replacing the oversized initial control prime (`25,107` tokens) added one calibration prime, for
  `88` requests under a cap of `90`.
- **Direct-only scope**: this window covers Pi direct (`pi`) without a Pi-through-Provimux (`pi+cliproxyapi`) arm, so
  cross-client proof is not met (`proof.met = false`).

## Gemini 4 Hydrogen (`gemini-4-hydrogen`)

### Method & settings

- **Route, client & model**: `google-ai-ultra` (login), Pi `1.12.0` direct (`client: "pi"`), `gemini-4-hydrogen`,
  `effort: "low"` (`reasoning: "low"`), target prompt size `24,000` tokens (`real_tokens: 24000`, baseline `1,429`
  tokens).
- **Schedule**: the `standard` ladder of `14` ages (`150 s`, `300 s`, `450 s`, `600 s`, `900 s`, `1200 s`, `1500 s`,
  `1800 s`, `2400 s`, `3000 s`, `3600 s`, `4500 s`, `5400 s`, `7200 s`), `3` rounds spaced by `120 s`
  (`round_gap_s: 120`), `42` planned samples.
- **Window**: `2027-01-01T22:36:52+00:00` to `2027-01-02T00:41:34+00:00`, status `done`, `stopped: false`. `88` HTTP
  200 requests (`1` baseline + `2` control primes + `1` control check + `42` sample primes + `42` sample checks), all
  with `model_ok: true`, `transport_ok: true`, and `account_named: true`.

### Results

- **Control (`30.0 s`)**: initial control prime `pi-c-1` measured `25,029` input tokens (`+4.29%` above target,
  outside the `3%` tolerance); replacement control prime `pi-c-2` measured `24,200` tokens (`+0.83%`). The `30.0 s`
  control check hit warm with `22,145 / 24,226` cached tokens (`91.41%`).
- **Counting rules (`docs/counting-rules.md`)**: `counts = true`, `stands = true`, `not_counted = 0`,
  `all_warm_through_s = 3000` (`50m`), `first_miss_s = 3600` (`1h`), `unchecked_between_s = null`,
  `proof.met = false` (no gateway arm).

| Target age | Target (s) | Warm / Counted | Warm by round (0, 1, 2) | Notes |
|---|---:|---:|:---|:---|
| `2.5m` | 150 | 3 / 3 | yes, yes, yes | `21,816/23,897`, `21,808/23,889`, `21,850/23,931` cached |
| `5m` | 300 | 3 / 3 | yes, yes, yes | `21,846/23,927`, `21,837/23,918`, `21,895/23,976` cached |
| `7.5m` | 450 | 3 / 3 | yes, yes, yes | `21,770/23,851`, `21,793/23,874`, `21,838/23,919` cached |
| `10m` | 600 | 3 / 3 | yes, yes, yes | `21,870/23,951`, `21,734/23,815`, `21,881/23,962` cached |
| `15m` | 900 | 3 / 3 | yes, yes, yes | `21,924/24,095`, `21,837/23,918`, `21,807/23,888` cached |
| `20m` | 1200 | 3 / 3 | yes, yes, yes | `21,974/24,055`, `21,885/23,966`, `21,921/24,002` cached |
| `25m` | 1500 | 3 / 3 | yes, yes, yes | `21,860/23,941`, `21,803/23,884`, `21,786/23,885` cached |
| `30m` | 1800 | 3 / 3 | yes, yes, yes | `21,840/23,921`, `21,870/23,951`, `21,816/23,897` cached |
| `40m` | 2400 | 3 / 3 | yes, yes, yes | `21,826/23,907`, `21,814/23,895`, `21,781/23,862` cached |
| `50m` | 3000 | 3 / 3 | yes, yes, yes | `21,857/23,938`, `21,795/23,876`, `21,874/23,955` cached |
| `1h` | 3600 | 2 / 3 | no, yes, yes | first miss (`r0`); `0/23,941`, `21,776/23,857`, `21,870/23,951` cached |
| `75m` | 4500 | 3 / 3 | yes, yes, yes | `21,758/23,839`, `21,879/23,960`, `21,781/23,862` cached |
| `90m` | 5400 | 1 / 3 | yes, no, no | `21,849/24,021`, `0/23,863`, `0/23,875` cached |
| `2h` | 7200 | 2 / 3 | no, yes, yes | `0/23,981`, `21,770/23,851`, `21,758/23,839` cached |

### Transparent notes

- **Mixed from `1h` on, not simply cold**: `2` of `3` rounds hit at `1h`, `3` of `3` at `75m`, `1` of `3` at `90m` and
  `2` of `3` at `2h`. A prompt can stay cached well past `50m`, even for `2h`, but not every time. The published value
  is `50m`, the last age before the first miss; the warm ages after it do not raise it.
- **Dated by its start**: the window started on 1 January (UTC) and ended on 2 January.
- **Request count**: replacing the oversized initial control prime (`25,029` tokens) added one calibration prime, for
  `88` requests under a cap of `90`.
- **Direct-only scope**: this window covers Pi direct (`pi`) without a Pi-through-Provimux (`pi+cliproxyapi`) arm, so
  cross-client proof is not met (`proof.met = false`).

## Files

- `gemini-4-neon-pi.json`: sanitized offline public window export (`sha256: 8c5f24214b60ec6c47f9edf8dcba452715dc2e8b186f776d86e8dee682afcea0`).
- `gemini-4-hydrogen-pi.json`: sanitized offline public window export (`sha256: 90111869ed3bf51595e6bd63ab3c7f7b84b67e5cecf313a23efcfd173e9333d0`).
- `gemini-helium-pi.json`: sanitized offline public window export (`sha256: e7731bd8b3e8300899a028a5d979fe93d7bfa90a50e37d7fd30af092eca1d189`).
