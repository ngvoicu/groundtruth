#!/usr/bin/env python3
"""Run 1 of the working-day benchmark (2026-12-01, GPT-6.2 Astra on the OpenAI key), from before the runner, into
the benchmark's run folder (docs/benchmark/working-day.md, section 9).

    python3 scripts/import_working_day_2026_12_01.py <published> <records>

- <published>: pi-cache-keeper's docs/working-day-2026-12-01/, the run's raw files as published: per arm its steps,
  both sessions' recorder files, its settings and its extension's log (K's models.json too).
- <records>: the run's own scratch results, whose <arm>/records/<session>-events.jsonl are Pi's RPC events. Only
  what the report reads is kept of them: the compactions (compaction_start; compaction_end with the summary
  request's usage, the context before and the estimate after, without the summary's text) and a command the client
  refused, with its words. Every other event (messages, tool output) stays out: it holds the work's files and paths.

The published `.jsonl` files pass through `harness/workday_arms.py`'s public scrubber (`copy_jsonl_public`, so raw
gateway account markers, raw provider `response_id` values, and `*-ratelimit-*` header values are stripped/hashed).
manifest.json, prices.json, notes.json and README.md are written by hand beside them; then
`python3 harness/workday_report.py <run folder>` builds requests.jsonl and run.json.
"""
import json
import os
import shutil
import sys

RUN = "2026-12-01-openai-api-gpt-6.2-astra"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))
import workday_arms as WA  # noqa: E402
ARMS = {"A": [], "N": ["cached-compaction.jsonl"], "K": ["cache-keeper.jsonl", "models.json"],
        "KP": ["cache-keeper.jsonl"]}
COPIED = ["steps.jsonl", "main-recorder.jsonl", "side-recorder.jsonl", "settings.json"]
KEPT_RESULT = ("tokensBefore", "estimatedTokensAfter", "usage")


def reduce_events(src, dst):
    kept = 0
    with open(src) as f, open(dst, "w") as out:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = e.get("type")
            if t == "compaction_start":
                row = {k: e[k] for k in ("at", "type", "reason") if k in e}
            elif t == "compaction_end":
                row = {k: e[k] for k in ("at", "type", "reason", "aborted", "willRetry", "errorMessage") if k in e}
                if isinstance(e.get("result"), dict):
                    row["result"] = {k: e["result"][k] for k in KEPT_RESULT if k in e["result"]}
            elif t == "response" and e.get("success") is False:
                row = {k: e[k] for k in ("at", "type", "command", "success", "error") if k in e}
            else:
                continue
            out.write(json.dumps(row) + "\n")
            kept += 1
    return kept


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    published, records = (os.path.abspath(p) for p in sys.argv[1:])
    run_dir = os.path.join(ROOT, "results", "workday", RUN)
    for arm, extra in ARMS.items():
        d = os.path.join(run_dir, arm)
        os.makedirs(d, exist_ok=True)
        for name in COPIED + extra:
            src_f, dst_f = os.path.join(published, arm, name), os.path.join(d, name)
            if name.endswith("-recorder.jsonl"):
                WA.copy_jsonl_public(src_f, dst_f)
            else:
                shutil.copyfile(src_f, dst_f)
        for sess in ("main", "side"):
            n = reduce_events(os.path.join(records, arm, "records", f"{sess}-events.jsonl"),
                              os.path.join(d, f"{sess}-events.jsonl"))
            print(f"{arm}/{sess}-events.jsonl: {n} events kept")
    print(f"copied into results/workday/{RUN}/")


if __name__ == "__main__":
    main()
