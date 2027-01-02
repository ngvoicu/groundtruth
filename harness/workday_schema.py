#!/usr/bin/env python3
"""The working-day benchmark's validator (docs/benchmark/working-day.md, section 3.6).

    python3 harness/workday_schema.py plan/workday/working-day-1.0.json
    python3 harness/workday_schema.py results/workday/<run>
    python3 harness/workday_schema.py workday.json                 # exit 0 when valid or absent, 1 with the reasons
    python3 harness/workday_schema.py --all                        # every scenario, every run folder, workday.json

The shapes are stated once, in docs/benchmark/schema/*.schema.json; this module reads those files and enforces them
with the standard library. They use a small part of JSON Schema on purpose: type, required, properties,
additionalProperties false, enum, const, pattern, items, minItems, minimum, anyOf, and $ref (inside a file by
#/$defs/, and to another of the schema files by its name). A keyword outside that part in a schema file is refused,
so that nothing is silently unchecked.

Why no JSON Schema library: the repository has no Python dependency and CI installs none; the part of the language
the schemas use is about eighty lines to enforce; and a library would accept keywords this checker refuses (a
`format` or an `if` that a reader takes for checked). The test suite holds the checker to every keyword it accepts.
"""
import datetime as dt
import hashlib  # noqa: F401  (the imports marked F401: names of this module, for its readers)
import json  # noqa: F401
import math  # noqa: F401
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HALF_CENT = 0.005
DAY_START, DAY_END = dt.time(8, 0), dt.time(20, 30)      # harness/day.py's day rule, Bucharest time
SETTINGS_RULE_FROM = "2026-12-03"                          # one level, one settings file: runs from this date on
ANSWER_CUT = 1000


# ---------------------------------------------------------------------------------------------------------------
# A scenario

def check_scenario(scenario):
    """Beyond the shape: step ids once each, times not decreasing per session, every break, point and question
    naming steps that exist, every recall step naming a question, one baseline arm."""
    out = check_shape(scenario, "workday-scenario-1")
    if out:
        return out
    sessions = {s["id"] for s in scenario["sessions"]}
    steps = scenario["steps"]
    ids = [s["id"] for s in steps]
    by_id = {s["id"]: s for s in steps}
    questions = {q["id"]: q for q in scenario["recall"]["questions"]}
    for sid in sorted({i for i in ids if ids.count(i) > 1}):
        out.append(f"step {sid}: more than once")
    last = {}
    for s in steps:
        if is_extra(s["id"]):
            out.append(f"step {s['id']}: an after-compaction id in the script")
        if s["session"] not in sessions:
            out.append(f"step {s['id']}: session {s['session']!r} is not a session of the scenario")
        if s["at_min"] < last.get(s["session"], 0):
            out.append(f"step {s['id']}: its time is before the session's previous step")
        last[s["session"]] = s["at_min"]
        if s["kind"] == "recall":
            if s["question"] not in questions:
                out.append(f"step {s['id']}: a recall step whose question {s['question']!r} is not in recall")
            elif questions[s["question"]]["text"] != s["text"]:
                out.append(f"step {s['id']}: its text is not its question's")
        elif s["question"] is not None:
            out.append(f"step {s['id']}: a {s['kind']} step names a question")
        if (s["kind"] == "compact") != (s["text"] is None):
            out.append(f"step {s['id']}: a compact step has no text, and every other step has one")
    if steps and steps[0]["at_min"] != 0:
        out.append("the first step is not at minute 0")
    if steps and max(s["at_min"] for s in steps) != scenario["clock"]["last_step_min"]:
        out.append("clock.last_step_min is not the last step's time")
    if scenario["clock"]["end_min"] < scenario["clock"]["last_step_min"]:
        out.append("clock.end_min is before the last step")
    order = {sid: i for i, sid in enumerate(ids)}
    for b in scenario["breaks"]:
        for k in ("after_step", "before_step"):
            if b[k] not in by_id:
                out.append(f"break {b['id']}: {k} {b[k]!r} is not a step")
        if b["after_step"] in by_id and b["before_step"] in by_id:
            a, z = by_id[b["after_step"]], by_id[b["before_step"]]
            if a["session"] != b["session"] or z["session"] != b["session"]:
                out.append(f"break {b['id']}: its steps are not in its session")
            if order[a["id"]] >= order[z["id"]]:
                out.append(f"break {b['id']}: before_step does not follow after_step")
            if z["at_min"] - a["at_min"] != b["planned_min"]:
                out.append(f"break {b['id']}: planned_min is not the time between its steps")
    for p in scenario["points"]:
        if p["after_step"] not in by_id:
            out.append(f"point {p['id']}: after_step {p['after_step']!r} is not a step")
    for qid in scenario["recall"]["after_compaction"]:
        if qid not in questions:
            out.append(f"recall.after_compaction: {qid!r} is not a question")
    for q in scenario["recall"]["questions"]:
        key = q["key"]
        if key["kind"] == "fixed" and (not key["answer"] or not key["accept"] or key["from_arm"] is not None):
            out.append(f"question {q['id']}: a fixed key needs answer and accept, and no from_arm")
        if key["kind"] == "from_arm" and (key["from_arm"] is None or key["answer"] is not None or key["accept"]):
            out.append(f"question {q['id']}: a from_arm key states its rule, and no answer or accept")
        for pat in key["accept"] + ([key["shape"]] if key["shape"] else []):
            try:
                re.compile(pat)
            except re.error as e:
                out.append(f"question {q['id']}: pattern {pat!r}: {e}")
    for pat in scenario["recall"]["decline"]:
        try:
            re.compile(pat)
        except re.error as e:
            out.append(f"recall.decline: pattern {pat!r}: {e}")
    arms = scenario["arms"]
    arm_ids = [a["id"] for a in arms]
    if sum(1 for a in arms if a["baseline"]) != 1:
        out.append("not exactly one baseline arm")
    for aid in sorted({a for a in arm_ids if arm_ids.count(a) > 1}):
        out.append(f"arm {aid}: more than once")
    for a in arms:
        if a["variant_of"] is not None:
            parent = next((p for p in arms if p["id"] == a["variant_of"]), None)
            if parent is None:
                out.append(f"arm {a['id']}: variant_of {a['variant_of']!r} is not an arm")
            elif parent["packages"] != a["packages"] or parent["client"] != a["client"]:
                out.append(f"arm {a['id']}: a variant installs what its parent installs")
            if not a["tests"]:
                out.append(f"arm {a['id']}: a variant says what it tests")
    return out


# ---------------------------------------------------------------------------------------------------------------
# A run

NPM_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
BINARY_VERSION = re.compile(r"^\d+\.\d+\.\d+(-pmx\.\d+)?$")    # Provimux's release tags: v<upstream>-pmx.<n>
NPM_INTEGRITY = re.compile(r"^sha(256|384|512)-[A-Za-z0-9+/]+=*$")
BINARY_INTEGRITY = re.compile(r"^sha256:[0-9a-f]{64}$")
CLIENT_VERSION = re.compile(r"^\d+(\.\d+){1,3}$")


def check_pins(pins, arm_ids):
    """Section 3.6, point 6: exact released versions, an integrity for every npm package and binary."""
    out = []
    for p in pins:
        where = f"pin {p['name']}@{p['version']}"
        if p["kind"] == "npm":
            if not NPM_VERSION.match(p["version"]):
                out.append(f"{where}: not an exact released npm version")
            if not p["integrity"] or not NPM_INTEGRITY.match(p["integrity"]):
                out.append(f"{where}: no npm integrity")
        elif p["kind"] == "binary":
            if not BINARY_VERSION.match(p["version"]):
                out.append(f"{where}: not a released binary's version")
            if not p["integrity"] or not BINARY_INTEGRITY.match(p["integrity"]):
                out.append(f"{where}: no sha256 of the released binary")
        elif p["kind"] == "client" and not CLIENT_VERSION.match(p["version"]):
            out.append(f"{where}: not a client's reported version")
        for a in p["used_by"]:
            if a not in arm_ids:
                out.append(f"{where}: used_by {a!r} is not an arm of the run")
    return out


def check_run(run_dir, root=ROOT):
    """Section 3.6, points 1 to 9, for a run's folder: run.json's shape, and from the raw files the report wrote
    (requests.jsonl) and the snapshot (prices.json): the sums priced again, the script against the scenario, the
    clock, the outcomes worked out again, the pins, the verdicts' words, one cache level per session and one
    settings file per arm, and no identity anywhere."""
    path = os.path.join(run_dir, "run.json")
    if not os.path.exists(path):
        return [f"{path}: missing"]
    run = read_json(path)
    out = check_shape(run, "workday-run-1")
    if out:
        return out
    for name, schema in (("manifest.json", "workday-manifest-1"), ("notes.json", "workday-notes-1")):
        p = os.path.join(run_dir, name)
        if os.path.exists(p):
            problems = check_shape(read_json(p), schema)
            out += [f"{name}: {r}" for r in problems]
            if name == "manifest.json" and not problems:
                out += check_noise(run, read_json(p)["noise"])
        else:
            out.append(f"{name}: missing")
    prices_path = os.path.join(run_dir, "prices.json")
    if not os.path.exists(prices_path) or read_json(prices_path) != run["prices"]:
        out.append("prices.json: missing, or not the run's prices")
    rows = {a["id"]: read_jsonl(os.path.join(run_dir, a["id"], "requests.jsonl")) for a in run["arms"]}
    out += check_record(run, rows, root=root)
    out += check_quota_files(run_dir, run)
    out += check_public_words(run_dir, run)
    readme = os.path.join(run_dir, "README.md")
    if os.path.exists(readme):
        from workday_report import README_BEGIN, README_END
        with open(readme) as f:
            text = f.read()
        if README_BEGIN not in text or README_END not in text:
            out.append("README.md: no request count written by the report (README_BEGIN ... README_END): a count is "
                       "never typed")
    out += check_identity(run_dir)
    return out


def check_noise(run, made_with):
    """Section 1.5: a run keeps the margin it was made with. Its record's margin, basis and calibration runs are the
    manifest's, written when the run was made, whatever calibrations the repository holds since."""
    n = run["noise"]
    out = []
    for k in ("margin_pct", "basis", "calibration_runs"):
        if n[k] != made_with[k]:
            out.append(f"noise.{k} is {n[k]!r}, the manifest's (what the run was made with) is {made_with[k]!r}")
    return out


def extra_steps_problems(where, steps, compactions, scenario):
    """The after-compaction questions (section 1.6): each group follows a compaction of the main session, a
    request row of kind `compaction` (Pi's, an extension's, or the arm's own client's), and holds the scenario's
    questions."""
    out = []
    main_compactions = sorted(ts_of(r["at"]) for r in compactions if r["session"] == "main")
    groups = {}
    for s in steps:
        if s["extra"]:
            groups.setdefault(after_of(s["step"]), []).append(s)
    used = 0
    for after, group in groups.items():
        anchor = next((x for x in steps if x["step"] == after), None)
        if anchor is None:
            out.append(f"{where}: extra steps after {after!r}, which is not a step of the arm")
            continue
        if len(group) != len(scenario["recall"]["after_compaction"]):
            out.append(f"{where}: after {after}: not the scenario's {len(scenario['recall']['after_compaction'])} after-compaction questions")
        done = ts_of(anchor["sent"]) + (anchor["settled_s"] or 0) if anchor["sent"] else None
        before = [c for c in main_compactions if done is not None and c <= done + 1]
        if len(before) <= used:
            out.append(f"{where}: extra steps after {after} follow no compaction of the main session")
        used = len(before)
    return out


def check_record(run, rows, root=ROOT, scenario=None):
    """The checks of a run's record against its scenario and its request rows (per arm), without the folder."""
    from workday_report import EDGE, day_refusals, entry_for, judge, price_row, verdict
    out = []
    # 2. the prices: the same all the run's day (no introductory price, no dated change inside it)
    out += [f"prices: {why}" for why in day_refusals(run["prices"], [e["ref"] for e in run["prices"]["entries"]],
                                                     run["date"], run["clock"]["timezone"])]
    # 3. the scenario is the file it names, by its hash
    if scenario is None:
        spath = scenario_path(root, run["scenario"]["id"], run["scenario"]["version"])
        if not os.path.exists(spath):
            return [f"scenario {run['scenario']['id']}-{run['scenario']['version']}: no such file"]
        if sha256_file(spath) != run["scenario"]["sha256"]:
            out.append("scenario: the sha256 is not the file's")
        scenario = read_json(spath)
    if run["date"] != run["id"][:10]:
        out.append("date: not the run id's")
    arm_ids = [a["id"] for a in run["arms"]]
    if len(set(arm_ids)) != len(arm_ids):
        out.append("arms: an id more than once")
    out += check_pins(run["pins"], arm_ids)
    profiles = {a["id"]: a for a in scenario["arms"]}
    steps_by_id = {s["id"]: s for s in scenario["steps"]}
    margin = run["noise"]["margin_pct"]
    tz = run["clock"]["timezone"]
    first_reqs, last_reqs = [], []
    sent_times = {}
    for arm in run["arms"]:
        a = arm["id"]
        where = f"arm {a}"
        if arm["profile"] not in profiles:
            out.append(f"{where}: profile {arm['profile']!r} is not an arm of the scenario")
        if arm["status"] == "not_run":
            if arm["totals"] is not None or arm["steps"] or rows.get(a):
                out.append(f"{where}: not run, yet it has totals, steps or requests")
            continue
        arm_rows = rows.get(a, [])
        tot = arm["totals"]
        if tot is None:
            out.append(f"{where}: it started and has no totals")
            continue
        # 2. the sums: every row priced again from the snapshot
        total = 0.0
        tokens = {"uncached": 0, "cache_read": 0, "cache_write": 0, "output": 0}
        for r in arm_rows:
            if "service_tier" in r and (not isinstance(r["service_tier"], str) or not r["service_tier"]):
                out.append(f"{where}: request at {r['at']}: service_tier must be a non-empty string")
                continue
            entry = entry_for(run["prices"], r["entry"])
            if entry is None:
                out.append(f"{where}: request at {r['at']}: entry {r['entry']!r} is not in the snapshot")
                continue
            if r["tokens"] is None:
                # no usage: no dollars, or, for a compaction the client made and gave no usage for, not known (null)
                if r["usd"] not in (0, 0.0) and not (r["usd"] is None and r["kind"] == "compaction"):
                    out.append(f"{where}: request at {r['at']}: no tokens, priced {r['usd']}")
                continue
            try:
                again = price_row(entry, r)
            except SystemExit as e:
                out.append(f"{where}: {e}")
                continue
            if abs(again - r["usd"]) > 1e-6:
                out.append(f"{where}: request at {r['at']}: priced {r['usd']}, the snapshot gives {again}")
            total += again
            for k in tokens:
                tokens[k] += r["tokens"][k]
        if abs(total - tot["usd"]) > HALF_CENT:
            out.append(f"{where}: total {tot['usd']} is not the sum of its requests, {round(total, 6)}")
        if tokens != tot["tokens"]:
            out.append(f"{where}: token totals are not the sums of its requests")
        if tot["requests"] != len(arm_rows):
            out.append(f"{where}: totals.requests is not the number of its requests")
        if arm["points"] and arm["points"][-1]["usd"] is not None and abs(arm["points"][-1]["usd"] - tot["usd"]) > HALF_CENT:
            out.append(f"{where}: the last point's running total is not the total")
        if arm["steps"] and abs(arm["steps"][-1]["running_usd"] - tot["usd"]) > HALF_CENT:
            out.append(f"{where}: the last step's running total is not the total")
        running = 0.0
        for s in arm["steps"]:
            running += s["usd"] + s["idle_usd"]
            if abs(running - s["running_usd"]) > HALF_CENT:
                out.append(f"{where}: step {s['step']}: running_usd is not the sum of the steps before it")
                break
        extra_usd = sum(s["usd"] for s in arm["steps"] if s["extra"])
        if abs(extra_usd - tot["after_compaction_recall_usd"]) > HALF_CENT:
            out.append(f"{where}: after_compaction_recall_usd is not the sum of its extra steps")
        kw = [r for r in arm_rows if r["kind"] == "keep-warm"]
        cp = [r for r in arm_rows if r["kind"] == "compaction"]
        if tot["keep_warm_count"] != len(kw) or abs(tot["keep_warm_usd"] - sum(r["usd"] or 0.0 for r in kw)) > HALF_CENT:
            out.append(f"{where}: keep-warm totals are not its keep-warm requests")
        if tot["compaction_count"] != len(cp) or abs(tot["compaction_usd"] - sum(r["usd"] or 0.0 for r in cp)) > HALF_CENT:
            out.append(f"{where}: compaction totals are not its compaction requests")
        # 3. the script
        seen = [s["step"] for s in arm["steps"]]
        for sid in sorted({x for x in seen if seen.count(x) > 1}):
            out.append(f"{where}: step {sid} more than once")
        for s in scenario["steps"]:
            if s["id"] not in seen:
                out.append(f"{where}: step {s['id']} is missing (sent, failed or skipped)")
        for s in arm["steps"]:
            if s["extra"] != is_extra(s["step"]):
                out.append(f"{where}: step {s['step']}: `extra` does not follow its id")
            if not is_extra(s["step"]) and s["step"] not in steps_by_id:
                out.append(f"{where}: step {s['step']} is not in the scenario")
            if not is_extra(s["step"]) and s["step"] in steps_by_id and s["session"] != steps_by_id[s["step"]]["session"]:
                out.append(f"{where}: step {s['step']}: not in its scenario session")
            if s["status"] == "sent" and s["sent"] is None:
                out.append(f"{where}: step {s['step']}: sent, with no time")
            if s["sent"]:
                sent_times.setdefault(s["step"], []).append((a, ts_of(s["sent"]), s["late_s"]))
        out += extra_steps_problems(where, arm["steps"], cp, scenario)
        # 4. the clock
        for r in arm_rows:
            t = local_time(ts_of(r["at"]), tz).time()
            if t < DAY_START or t >= DAY_END:
                out.append(f"{where}: a request at {r['at']}, outside 08:00 to 20:30 local")
        if arm_rows:
            first_reqs.append(min(r["at"] for r in arm_rows))
            last_reqs.append(max(r["at"] for r in arm_rows))
        # 5. the outcomes, worked out again
        by_session = {}
        for r in arm_rows:
            by_session.setdefault(r["session"], []).append(r)
        sessions = {s["session"]: s for s in arm["sessions"]}
        unexplained = 0
        for sess, srows in by_session.items():
            if sess not in sessions:
                out.append(f"{where}: requests of session {sess!r}, which the arm does not list")
                continue
            info = sessions[sess]
            srows.sort(key=lambda r: ts_of(r["at"]))
            prior = None
            asked = set()
            for r in srows:
                if r["tokens"] is None:
                    continue
                want = judge(r["tokens"], prior, info["cached_reported"])
                if want != r["outcome"]:
                    out.append(f"{where}: request at {r['at']}: outcome {r['outcome']}, worked out {want}")
                prompt = r["tokens"]["uncached"] + r["tokens"]["cache_read"] + r["tokens"]["cache_write"]
                if r["prior_prompt_tokens"] != (prior if prior is not None else None):
                    out.append(f"{where}: request at {r['at']}: prior_prompt_tokens is not the previous request's prompt")
                prior = prompt
                if r.get("asked_recorded"):
                    asked.add(r["asked"])
            # 8. the level
            if info["one_level"] != (len(asked) <= 1):
                out.append(f"{where}: session {sess}: one_level is {info['one_level']}, its requests asked {sorted(map(str, asked))}")
            if len(asked) == 1 and info["cache_asked"] != next(iter(asked)):
                out.append(f"{where}: session {sess}: cache_asked is not what its requests asked")
        for m in arm["misses"]:
            if m["lifetime_s"] is not None and m["explained"] != (m["idle_s"] > m["lifetime_s"]):
                out.append(f"{where}: miss at {m['at']}: `explained` does not follow its idle time and lifetime")
            if m["lifetime_s"] is None and m["explained"]:
                out.append(f"{where}: miss at {m['at']}: explained with no lifetime known")
            unexplained += 0 if m["explained"] else 1
        n_miss = sum(1 for r in arm_rows if r["outcome"] == "miss")
        if n_miss != len(arm["misses"]):
            out.append(f"{where}: {len(arm['misses'])} misses listed, {n_miss} among its requests")
        if tot["unexplained_misses"] != unexplained:
            out.append(f"{where}: totals.unexplained_misses is not its unexplained misses")
        if tot["misses_at_breaks"] + tot["misses_at_work"] != len(arm["misses"]):
            out.append(f"{where}: misses at breaks and at work are not its misses")
        for b in arm["breaks"]:
            if b["idle_s"] is None or b["lifetime_s"] is None:
                want = "unknown"
            elif b["idle_s"] < (1 - EDGE) * b["lifetime_s"]:
                want = "warm"
            elif b["idle_s"] > (1 + EDGE) * b["lifetime_s"]:
                want = "cold"
            else:
                want = "edge"
            if b["expected"] != want:
                out.append(f"{where}: break {b['break']}: expected {b['expected']}, worked out {want}")
            if b["first_request"] == "hit" and b["miss_usd"] not in (0, 0.0):
                out.append(f"{where}: break {b['break']}: a hit with a miss's cost")
        if [b["break"] for b in arm["breaks"]] != [b["id"] for b in scenario["breaks"]]:
            out.append(f"{where}: its breaks are not the scenario's, in order")
        if [p["point"] for p in arm["points"]] != [p["id"] for p in scenario["points"]]:
            out.append(f"{where}: its points are not the scenario's, in order")
        # 8. one level, one settings file
        if (any(not s["one_level"] for s in arm["sessions"]) or arm["settings_changed"]) and arm["status"] == "ran" \
                and run["date"] >= SETTINGS_RULE_FROM:
            out.append(f"{where}: ran, with more than one cache level or a settings change")
        # recall
        rec = arm["recall"]
        if rec is not None:
            main_ans = [x for x in rec["answers"] if not x["extra"]]
            extra_ans = [x for x in rec["answers"] if x["extra"]]
            if rec["asked"] != sum(1 for x in main_ans if x["outcome"] != "not_asked"):
                out.append(f"{where}: recall.asked is not its answers")
            for k in ("right", "wrong", "declined"):
                if rec[k] != sum(1 for x in main_ans if x["outcome"] == k):
                    out.append(f"{where}: recall.{k} is not its answers")
            if rec["extra_asked"] != len(extra_ans) or rec["extra_right"] != sum(1 for x in extra_ans if x["outcome"] == "right"):
                out.append(f"{where}: recall's extra counts are not its answers")
            for x in rec["answers"]:
                if x["answer"] is not None and len(x["answer"]) > ANSWER_CUT:
                    out.append(f"{where}: answer at {x['step']}: longer than {ANSWER_CUT} characters")
                if x["by"] == "hand" and not x["note"]:
                    out.append(f"{where}: answer at {x['step']}: scored by hand with no note")
                if x["outcome"] != "not_asked" and x["by"] is None:
                    out.append(f"{where}: answer at {x['step']}: scored by nobody")
        # status
        failed = sum(1 for s in arm["steps"] if s["status"] == "failed")
        skipped = sum(1 for s in arm["steps"] if s["status"] == "skipped")
        if arm["status"] == "ran" and (failed > 2 or skipped):
            out.append(f"{where}: ran, with {failed} failed and {skipped} skipped steps")
        if tot["steps_sent"] != sum(1 for s in arm["steps"] if s["status"] == "sent") or tot["steps_skipped"] != skipped:
            out.append(f"{where}: totals' step counts are not its steps")
        if tot["first_request_read_tokens"] != sum(srows[0]["tokens"]["cache_read"] for srows in by_session.values()
                                                   if srows and srows[0]["tokens"]):
            out.append(f"{where}: first_request_read_tokens is not its sessions' first reads")
    # 4. the same step's sending times lie within the arms' own lateness
    for sid, times in sent_times.items():
        if is_extra(sid) or len(times) < 2:
            continue
        spread = max(t for _, t, _ in times) - min(t for _, t, _ in times)
        late = max((l or 0) for _, _, l in times)
        if spread > late + 2:
            out.append(f"step {sid}: sent {spread:.0f} s apart across the arms, more than their lateness")
    if first_reqs and run["clock"]["first_request"] != min(first_reqs):
        out.append("clock.first_request is not the first request")
    if last_reqs and run["clock"]["last_request"] != max(last_reqs):
        out.append("clock.last_request is not the last request")
    # 7. the words
    by_arm = {a["id"]: a for a in run["arms"]}
    baseline = next((a for a in run["arms"] if profiles.get(a["profile"], {}).get("baseline")), None)
    counts_want = run["kind"] != "pilot" and baseline is not None and baseline["status"] == "ran" and not any(
        c["id"] == "no-comparison" for c in run["caveats"])
    if run["counts"] != counts_want:
        out.append(f"counts is {run['counts']}, worked out {counts_want}")
    if run["kind"] == "calibration":
        if run["comparisons"]:
            out.append("calibration: a calibration run carries no comparisons")
        if run["through_provimux"] is not None:
            out.append("calibration: a calibration run carries no through_provimux checks")
    for c in run["comparisons"]:
        arm, against = by_arm.get(c["arm"]), by_arm.get(c["against"])
        if arm is None or against is None:
            out.append(f"comparison {c['arm']} against {c['against']}: not arms of the run")
            continue
        if arm["status"] != "ran" or against["status"] != "ran":
            out.append(f"comparison {c['arm']} against {c['against']}: an arm that is not `ran` is compared")
            continue
        usd = arm["totals"]["usd"] - against["totals"]["usd"]
        pct = 100 * usd / against["totals"]["usd"] if against["totals"]["usd"] else 0.0
        if abs(c["usd"] - usd) > HALF_CENT or abs(c["pct"] - pct) > 0.05:
            out.append(f"comparison {c['arm']} against {c['against']}: not the difference of the totals")
        if c["margin_pct"] != margin:
            out.append(f"comparison {c['arm']} against {c['against']}: not the margin in force")
        if c["verdict"] != verdict(pct, margin):
            out.append(f"comparison {c['arm']} against {c['against']}: verdict {c['verdict']}, worked out {verdict(pct, margin)}")
    tp = run["through_provimux"]
    if tp is not None:
        if tp["holds"] != (tp["within_margin"] and not tp["colder_breaks"] and tp["unexplained_misses"] == 0):
            out.append("through_provimux.holds does not follow from its three checks")
        if tp["within_margin"] != (tp["pct"] <= margin):
            out.append("through_provimux.within_margin does not follow from its pct and the margin")
        gw, direct = by_arm.get(tp["arm"]), by_arm.get(tp["against"])
        if gw and direct and gw["totals"] and direct["totals"]:
            want = [b2["break"] for b1, b2 in zip(direct["breaks"], gw["breaks"])
                    if b1["first_request"] == "hit" and b2["first_request"] == "miss"]
            if tp["colder_breaks"] != want:
                out.append(f"through_provimux.colder_breaks is {tp['colder_breaks']}, worked out {want}")
            if tp["unexplained_misses"] != gw["totals"]["unexplained_misses"]:
                out.append("through_provimux.unexplained_misses is not the arm's")
    if run["noise"]["basis"] == "provisional" and (run["noise"]["calibration_runs"] or margin != 10.0):
        out.append("noise: a provisional margin is 10% and rests on no calibration")
    if run["noise"]["basis"] == "calibration" and (not run["noise"]["calibration_runs"] or margin < 5.0):
        out.append("noise: a margin from calibration rests on a calibration run and is never under 5%")
    if run["id"] in run["noise"]["calibration_runs"]:
        out.append("noise: a run's margin never rests on the run itself")
    if run["kind"] != "calibration" and run["noise"]["spread_pct"] is not None:
        out.append("noise.spread_pct is a calibration run's own result")
    for where in quota_fields(run):
        out.append(f"{where}: a plan's quota is never in a run's record")
    if run["raw"]["folder"] != f"results/workday/{run['id']}/":
        out.append("raw.folder is not the run's folder")
    return out


PUBLIC_EVENT_TYPES = ("compaction_start", "compaction_end", "native_compaction", "response")


def check_public_words(run_dir, run):
    """No provider's or client's words in a run's raw files: a step's `error` is a failure's category, a step that
    failed has no answer, the client's events are those the report reads with a refusal by its category (or Pi's own
    `Nothing to compact`), and a recorder's error row carries its category only."""
    step_reason = re.compile(load_schema(SCHEMAS["workday-run-1"])["$defs"]["step_reason"]["pattern"])
    out = []
    for a in run["arms"]:
        d = os.path.join(run_dir, a["id"])
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            rel = f"{a['id']}/{name}"
            if name == "steps.jsonl":
                for i, s in enumerate(read_jsonl(os.path.join(d, name)), 1):
                    if s.get("error") is not None and not FAILURE_RE.match(str(s["error"])):
                        out.append(f"{rel}:{i}: `error` is not a failure's category")
                    if s.get("skipped") is not None and not step_reason.match(str(s["skipped"])):
                        out.append(f"{rel}:{i}: `skipped` is not one of the runner's sentences")
                    if s.get("ok") is False and s.get("answer"):
                        out.append(f"{rel}:{i}: a failed step carries an answer")
            elif name.endswith("-events.jsonl"):
                for i, e in enumerate(read_jsonl(os.path.join(d, name)), 1):
                    if e.get("type") not in PUBLIC_EVENT_TYPES:
                        out.append(f"{rel}:{i}: an event of type {str(e.get('type'))[:40]!r} is not published")
                    for k in ("error", "errorMessage"):
                        w = e.get(k)
                        if w is not None and not (FAILURE_RE.match(str(w)) or PI_OWN_RE.match(str(w))):
                            out.append(f"{rel}:{i}: `{k}` is not a failure's category")
            elif name.endswith("-recorder.jsonl"):
                for i, r in enumerate(read_jsonl(os.path.join(d, name)), 1):
                    if r.get("ev") == "error" and r.get("text") is not None and not FAILURE_RE.match(str(r["text"])):
                        out.append(f"{rel}:{i}: an error row carries words, not a failure's category")
    return out


def check_quota_files(run_dir, run):
    """No plan quota in the run's folder's JSON files the record is made of (the manifest, the notes, each arm's
    settings files), any more than in the record."""
    names = ["manifest.json", "notes.json", "prices.json"]
    for a in run["arms"]:
        d = os.path.join(run_dir, a["id"])
        if os.path.isdir(d):
            names += [os.path.join(a["id"], f) for f in sorted(os.listdir(d)) if f.endswith(".json")]
    out = []
    for rel in names:
        p = os.path.join(run_dir, rel)
        if os.path.exists(p):
            out += [f"{rel}: {where}: a plan's quota is never in a run's files" for where in quota_fields(read_json(p))]
    return out


OPT_IN_SCAN = ("SCAN_CLIENT_KEYS", "SCAN_KEYS_FILE", "SCAN_LOGINS", "SCAN_CONFIG", "SCAN_FINGERPRINTS")


def check_identity(path):
    """Section 3.6, point 9: harness/scan_secrets.py over the folder or file. Its findings name files, never values."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for var in OPT_IN_SCAN:
        if var in env and env[var] is not None:
            env[var] = env[var].strip()
    if all(not env.get(v) or env[v] == "/nonexistent" or env[v].startswith("/nonexistent/") for v in OPT_IN_SCAN):
        env.pop("GROUNDTRUTH_CLIENT_HOME", None)
    proc = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "harness", "scan_secrets.py"), path],
                          capture_output=True, text=True, env=env)
    if proc.returncode == 0:
        return []
    lines = [l for l in (proc.stdout + proc.stderr).splitlines() if l.strip()]
    return ["identity: " + l for l in lines[-20:]] or ["identity: harness/scan_secrets.py refused the folder"]


# ---------------------------------------------------------------------------------------------------------------
# The published file

def check_published(doc):
    """Beyond the shape: every index row names a run in `runs`, one `latest` per scenario major, route and model
    among the benchmark runs that count (never a calibration or pilot), every standing difference backed by its runs,
    a pilot in no index row."""
    out = check_shape(doc, "workday-1")
    out += [f"{where}: a plan's quota is never published" for where in quota_fields(doc)]
    if out:
        return out
    runs = {r["id"]: r for r in doc["runs"]}
    if len(runs) != len(doc["runs"]):
        out.append("runs: an id more than once")
    for r in doc["runs"]:
        for a in r["arms"]:
            for x in (a["recall"] or {}).get("answers", []):
                if x["answer"] is not None and len(x["answer"]) > ANSWER_CUT:
                    out.append(f"run {r['id']}: arm {a['id']}: an answer longer than {ANSWER_CUT} characters")
    scen = {(s["id"], s["version"]) for s in doc["scenarios"]}
    for r in doc["runs"]:
        if (r["scenario"]["id"], r["scenario"]["version"]) not in scen:
            out.append(f"run {r['id']}: its scenario is not in `scenarios`")
    majors = {int(s["version"].split(".")[0]) for s in doc["scenarios"]}
    noise = [n["scenario_major"] for n in doc["noise"]]
    if sorted(noise) != sorted(majors):
        out.append("noise: not one item per scenario major")
    rows = doc["index"]
    if sorted(x["run"] for x in rows) != sorted(r["id"] for r in doc["runs"] if r["kind"] != "pilot"):
        out.append("index: not one row per run that is not a pilot")
    if [x["run"] for x in rows] != sorted((x["run"] for x in rows), key=lambda i: (runs[i]["date"], i) if i in runs else ("", i),
                                          reverse=True):
        out.append("index: not newest first")
    latest = {}
    for x in rows:
        r = runs.get(x["run"])
        if r is None:
            out.append(f"index {x['run']}: not in runs")
            continue
        if r["kind"] == "pilot":
            out.append(f"index {x['run']}: a pilot")
        if r["kind"] == "calibration":
            if x["baseline"] is not None or x["baseline_usd"] is not None:
                out.append(f"index {x['run']}: calibration carries a baseline")
            if x["through_provimux_holds"] is not None:
                out.append(f"index {x['run']}: calibration carries through_provimux_holds")
            for a in x["arms"]:
                if a["pct"] is not None or a["verdict"] is not None:
                    out.append(f"index {x['run']}: calibration arm {a['id']} carries pct or verdict")
        if x["counts"] != r["counts"]:
            out.append(f"index {x['run']}: counts is not the run's")
        if x["latest"]:
            if not r["counts"]:
                out.append(f"index {x['run']}: latest, and does not count")
            if r["kind"] != "benchmark":
                out.append(f"index {x['run']}: latest, and is a {r['kind']}")
            key = (x["scenario"].split(".")[0], x["route"], x["model"])
            if key in latest:
                out.append(f"index {x['run']}: a second latest for {key}")
            latest[key] = x["run"]
    for x in rows:
        r = runs.get(x["run"])
        if r is None or not r["counts"] or r["kind"] != "benchmark":
            continue
        key = (x["scenario"].split(".")[0], x["route"], x["model"])
        if key not in latest:
            out.append(f"index {x['run']}: no latest for {key}")
    from workday_report import verdict
    noise_by_major = {n["scenario_major"]: n["margin_pct"] for n in doc["noise"]}
    for s in doc["standing"]:
        days = set()
        margin_pct = noise_by_major.get(s["scenario_major"])
        for rid in s["runs"]:
            r = runs.get(rid)
            if r is None or not r["counts"]:
                out.append(f"standing {s['arm']} against {s['against']}: run {rid} is not a run that counts")
                continue
            days.add(r["date"])
            c = next((c for c in r["comparisons"] if c["arm"] == s["arm"] and c["against"] == s["against"]), None)
            want = verdict(c["pct"], margin_pct) if c is not None and margin_pct is not None else (c["verdict"] if c is not None else None)
            if c is None or want != s["verdict"]:
                out.append(f"standing {s['arm']} against {s['against']}: run {rid} does not show it")
        if len(days) < 2:
            out.append(f"standing {s['arm']} against {s['against']}: not two runs on different days")
    return out


# ---------------------------------------------------------------------------------------------------------------

def validate(path, root=ROOT):
    """The reasons `path` (a scenario, a run folder, or workday.json) is not valid; [] when it is or is absent."""
    if os.path.isdir(path):
        return check_run(path, root=root)
    if not os.path.exists(path):
        return []
    doc = read_json(path)
    schema = doc.get("schema") if isinstance(doc, dict) else None
    if schema == "workday-scenario-1":
        return check_scenario(doc)
    if schema == "workday-1":
        return check_published(doc) + check_identity(path)
    if schema == "workday-run-1":
        return check_run(os.path.dirname(os.path.abspath(path)), root=root)
    return [f"{path}: not a scenario, a run or workday.json (schema {schema!r})"]


def every_path(root=ROOT):
    import glob
    return (sorted(glob.glob(os.path.join(root, "plan", "workday", "*.json")))
            + sorted(d for d in glob.glob(os.path.join(root, "results", "workday", "*")) if os.path.isdir(d))
            + [os.path.join(root, "workday.json")])


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--root"]:
        root, argv = os.path.abspath(argv[1]), argv[2:]
    else:
        root = ROOT
    paths = every_path(root) if argv == ["--all"] or not argv else argv
    bad = 0
    for p in paths:
        reasons = validate(p, root=root)
        rel = os.path.relpath(p, root) if os.path.isabs(p) else p
        if reasons:
            bad += 1
            print(f"{rel}: not valid", file=sys.stderr)
            for r in reasons:
                print(f"  {r}", file=sys.stderr)
        else:
            print(f"{rel}: valid" + ("" if os.path.exists(p) else " (absent)"))
    if bad:
        raise SystemExit(1)


sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from workday_jsonschema import (ANNOTATIONS, CHECKED, FAILURE, FAILURE_CATEGORIES, FAILURE_RE, PI_OWN_RE,  # noqa: E402
                                QUOTA_KEY, SCHEMAS, SCHEMA_DIR, TYPES, _AUTH, _BILLING, _BROKEN_PIPE, _CLIENT_EXITED,
                                _PLAN, _RATE, _STATUS, _TIMEOUT, _check, _collect, _kind, _loaded, _short, _type_ok,
                                _vet, after_of, check_shape, failure_category, is_extra, iso, load_schema, local_time,
                                public_failure, public_refusal, quota_fields, read_json, read_jsonl, scenario_path,
                                sha256_file, ts_of)

if __name__ == "__main__":
    main()
