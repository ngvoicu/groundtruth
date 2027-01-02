# Run 1: the working day of 2026-12-01, GPT-6.2 Astra on the OpenAI key

Scenario 1.0's first run, imported as it ran (docs/benchmark/working-day.md, section 9). Four arms on one key and
one clock, 11:00 to 20:10 EET: Pi alone (A), with pi-cached-compaction 0.2.0 (N), with pi-cache-keeper 0.11.3 (K),
and K through Provimux 8.1.8-pmx.2 with pi-provimux 105.0.10 (KP). Arm C, the Codex CLI, did not run: OpenAI refused
Codex on the organisation's keys. GPT-6.2 Sol ran the side session.

| Arm | The day, at list price | Of it, the questions after a compaction | Recall |
|---|---|---|---|
| A | $12.74 | none | 9 of 9 |
| N | $8.59 | $0.06 | 8 of 9; 3 of 4 after its compaction |
| K | $7.39 | $0.06 | 8 of 9; 3 of 4 |
| KP | $8.91 | $0.06 | 8 of 9; 3 of 4 |

`run.json` is the record (`python3 harness/workday_report.py` builds it from the files below); its caveats are in
`notes.json`. The day was first published in pi-cache-keeper's `docs/live-tests.md` ("A measured working day").

**KP against K.** KP ($8.91) cost $1.52 or 20.52% more than K ($7.39). Under the wide 20.75% margin measured on
2027-01-02, the total check passes by 0.23 percentage points; $1.48 of that $1.52 comes from the four breaks where KP
came back cold and K warm. The run's own record (made under the provisional 10% margin) marks the total check as failed,
and Through Provimux still does not hold because of the four colder breaks and one unexplained miss.

**What is here, and from where.**
- `<arm>/steps.jsonl`, `<arm>/settings.json`, the extension's log (`cache-keeper.jsonl`, `cached-compaction.jsonl`)
  and `K/models.json`: byte for byte as published with pi-cache-keeper's record of the day
  (`docs/working-day-2026-12-01/`). K's and KP's `settings.json` are as they stood after 13:35; `manifest.json` holds
  them as written before the first message.
- `<arm>/main-recorder.jsonl`, `<arm>/side-recorder.jsonl`: imported from pi-cache-keeper's record
  (`docs/working-day-2026-12-01/`) with three fields scrubbed to match `docs/benchmark/working-day.md` (sections
  3.5–3.6) and the parity results: `response_id` hashed to `sha12:<sha256[:12]>`, `provimux_account` relabelled to
  `account-1`, and numeric `limit_headers` values cleared while keeping `header_names`.
- `<arm>/main-events.jsonl`, `<arm>/side-events.jsonl`: Pi's events of the day, reduced by
  `scripts/import_working_day_2026_12_01.py` to what the report reads: the compactions (with the summary request's
  usage, without the summary) and the refused `/compact`. The rest held the work's files and output.
- `manifest.json`, `prices.json` and `notes.json`: written by hand at the import, from the day's setup script, its
  `versions.json`, the npm registry's integrity of each package, Homebrew's sha256 of Provimux's release archive
  (darwin, arm64) and pi-cache-keeper's copy of providers.dev's dataset `2fdedcfad0a038dc`.
- `<arm>/requests.jsonl` and `run.json`: built by the report.

<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->
**Model requests.** 643 in all, one line each in `<arm>/requests.jsonl`: 629 recorded as sent (A 152, N 156, K 160, KP
161), 11 keep-warm refreshes (K 11) and 3 compactions (N 1, K 1, KP 1).
<!-- end of the request count -->
The refreshes and the compactions passed no recorder: Pi sends them past its provider hooks. The day's own report
also counted them in the totals.
