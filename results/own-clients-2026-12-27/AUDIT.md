# Own-client night audit: passed

Run: 2026-12-27, one run by day, `CX-ASTRA` (Codex CLI, `gpt-6.3-astra`), 15:20:23 to 18:32:16 UTC.
Audited: 2026-12-27, after the run had ended, on the computer that ran it.
Who audited: an AI reviewer that did not run the measurement. It read every row with scripts and recomputed every count from the raw file.

## The run

Warm counts cover on-time timed checks. The 30-second control is counted separately. Ages are measured from the start of priming.

| Run | Verdict | Warm / usable | Observed cache lifetime and qualifications |
|---|---|---:|---|
| CX-ASTRA | With notes | 45/58 | Every check was warm from 2.5m through 30m (34 of 34, six of six at 30m). Two of six were warm at 40m. Hits were mixed from 50m through 120m, and no tested age was all cold. Two of the four 120m samples were primed but never checked. |

Nothing is excluded (unlike `docs/own-clients-RUN.md`'s default of excluding runs that ended early, this run is kept under `runs` because 120m retains two on-time checks and lies well past `first_miss_s`, so the two missing 120m checks cannot change `all_warm_through_s`, `first_miss_s`, `last_warm_s`, or `first_all_cold_s`).

**The early end.** The run stopped by the day rule: `harness/day.py` sends nothing from 20:30 local time (18:30 UTC). The last two 120m checks came due after it, the first of them at 18:32:16 UTC, when the run ended. The final model scan was written first. The public `stop` line names no reason, because `day-end` is not in the public allowlist. It is the only stop reason of the harness that is not, so the missing reason identifies it. 120m keeps two on-time checks, and it lies past the first miss (40m), so the two missing checks cannot change the value the run gives.

## Checklist

- A. Raw results: checked. All 183 rows were read: 1 start, 1 baseline, 61 primings, 59 checks, 60 model scans and 1 stop. Passed through the probe's own allowlist again, no row changed and no field was left out. Every check records one call, `model_matches: true` and `model_evidence: own-turn`. There is no late, invalid, failed or retried row. All 60 model scans, the final one included, show 0 other models and no unreadable session. Wall-clock and monotonic ages agree to the second on all 59 checks, and no check was more than 2s from its target. `warm`, `late` and `unique` were recomputed for every check and all agree.
- B. Codex session files: checked. The run left 62 files, one for the baseline and one for each priming. All 121 measured turns match a public row by session order, time, input tokens and cached tokens, and every check is the resume of its own priming. Every line could be read. The files name only the run's model, at effort `low`, and contain no reroute.
- C. Console log and private record: checked in part. The run was started by hand with `harness/probe.py`, not by `harness/night.py`, and its console output was not kept, so there is no console log to read. What the log is read for was taken from the session files instead: the session of every row, the models named and the client version. The private record is mode 600 and names the same client version as all 62 session files. No version, session handle, path or account identifier is in the public file.
- D. Scans and everyday report: checked in part. Both own-client scans, of the repository and of this folder, end with `CLEAN`. No everyday report exists for this run, because `harness/night.py` takes its snapshot before a night and this run was not one. The run was confined as its start line says: no file written under the home folder but the state folder, the throwaway home and the temporary folder.
