# Cache parity on the OpenAI API key at 12 hours: GPT-6.2 Sol, GPT-6.2 Astra, GPT-6.1 Terra (2026-12-01)

Route `openai-api`, one key for every arm, `real` size 24,000 tokens, reasoning low, lifetime `12h` asked with
`prompt_cache_options.ttl` (added by the recorder to every request of both arms). Arms `pi` (Pi direct, the
reference) and `gw` (Pi through a scratch Provimux). The three models ran side by side, each in its own window,
scratch folder and gateway (ports 18511, 18512, 18513). `harness/parity.py --go --rounds 11` at the parity runner of
2026-11-30 evening (the plan's 12h ages, the planned end at the last check, request timeouts capped by the time left
in the day). Scratch gateway: Provimux **8.1.8-pmx.2, commit `048bf6d24`**, as shipped. Each file's first line has
its `provimux` version and no added setting, so there is no Codex cloaking setting.

Ages: 11 h 45, 12 h (the lifetime asked) and 12 h 05 (the one age after it the rule needs). 11 rounds 120 s apart:
the controls and baselines at 08:00:01, the primings from 08:01:14 to 08:21:28, the checks from 19:46 to 20:26.
All three windows ended by 20:26:22 local.

## Warm at 12 hours, cold at 12 h 05, in both arms

Warm / counted; the check's cache read (min to max).

| Model | Arm | 11 h 45 | 12 h | 12 h 05 |
|---|---|---|---|---|
| GPT-6.2 Sol | `pi` | 11 / 11 (23,989 - 24,193) | 11 / 11 (23,982 - 24,203) | 0 / 11 (0) |
| | `gw` | 5 / 5 (23,914 - 24,124) | 11 / 11 (23,939 - 24,105) | 0 / 11 (0) |
| GPT-6.2 Astra | `pi` | 11 / 11 (23,875 - 24,240) | 11 / 11 (23,865 - 24,112) | 0 / 11 (0) |
| | `gw` | 5 / 5 (24,005 - 24,062) | 11 / 11 (23,971 - 24,139) | 0 / 11 (0) |
| GPT-6.1 Terra | `pi` | 11 / 11 (23,951 - 24,203) | 11 / 11 (23,868 - 24,086) | 0 / 11 (0) |
| | `gw` | 5 / 5 (23,962 - 24,118) | 11 / 11 (23,890 - 24,128) | 0 / 11 (0) |

- **`gw` against `pi`** (the rule of 4.1, one day): same at 12 h and 12 h 05 (n 11, b 0, c 0), on all three models.
  At 11 h 45 there is no discordant round, but only 5 rounds count, so it is undecided.
- **The lifetime**: every check inside 12 hours was warm (114 of 114 counted checks). At 12 h 05 every check read 0
  tokens, so the cache ends hard at 12 hours, Terra included (12 hours is not documented for GPT-6.1).
- **What OpenAI wrote**: every write was 12 h (`cache_write_12h`; no 30-minute write in any answer). The public
  upstream rows carry the writes and their lifetime.
- **Upstream** complete: 63, 63 and 64 rows for as many gateway requests. `prompt_cache_options.ttl` `12h` on every
  row, `session-id` and `prompt_cache_key` equal to Pi's session id, and every check's prefix equal to its priming's.

## The six `gw` checks that do not count, per window

These are the 11 h 45 checks of rounds 0 to 5, due from 19:46 to 19:56. Pi through the gateway sent no request for
them ("0 model requests"; nothing reached the gateway). The windows load pi-provimux from the workspace's shared
checkout, which got new commits during the day. The new version, offline (the runner sets `PI_OFFLINE`), no longer
used the model list the window had saved at 08:00: that list carried no key fingerprint and no values tag. With no
model list, Pi registered no model and sent nothing. At 19:56:28 the two fields were added to each window's own
saved list, in its scratch folder; every `gw` check after that was answered. `pi` was not affected. A runner that pins
pi-provimux for the length of a window would avoid this.

## The cost, at OpenAI's list price (the usage of every answer)

| Window | Answers | Input (read / written 12h) | Output | $ |
|---|---|---|---|---|
| Sol | 133 | 3,155,966 (963,014 / 2,192,553) | 665 | 11.07 |
| Astra | 133 | 3,154,590 (961,671 / 2,192,520) | 665 | 44.26 |
| Terra | 133 | 3,152,505 (961,932 / 2,190,174) | 665 | 5.53 |
| **Total** | | | | **60.86** |

Prices in $ per million tokens (input, cache read, write 12h, output): Sol 2 / 0.1 / 5 / 10, Astra 8 / 0.4 / 20 /
40, Terra 1 / 0.05 / 2.5 / 5.

## Files

Per window: `openai-<model>-12h.jsonl` (the runner's raw file, sample ids without their tag, limit headers by name,
accounts as named or not), `openai-<model>-12h-upstream-public.jsonl` (the public projection) and
`openai-<model>-12h-summary.txt`. The gateways' request logs stay private in each window's scratch folder.
