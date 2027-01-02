#!/usr/bin/env python3
"""From a working-day run's raw files to its record, run.json (docs/benchmark/working-day.md, sections 1.3 to 1.8
and 3.5).

    python3 harness/workday_report.py results/workday/<run>            # writes requests.jsonl per arm and run.json
    python3 harness/workday_report.py results/workday/<run> --check    # exit 1 when they differ from a fresh build
    python3 harness/workday.py report results/workday/<run>            # the same, from the runner's command

It reads the run's folder and sends nothing:
- `manifest.json` (the runner's, docs/benchmark/schema/workday-manifest.schema.json): the run's id, kind, scenario,
  route, models, start, pins, and each arm as built: its packages, the settings written before its first request,
  its sessions' models and windows, its extension's log, and any settings change the runner saw;
- `prices.json`: the snapshot of providers.dev read at the start, the run's `prices` block;
- `notes.json` (docs/benchmark/schema/workday-notes.schema.json), the one hand-written file: what did not run,
  the caveats, the account's word, and the recall scores by hand;
- per arm: `steps.jsonl` (the runner's line per step: id, to, kind, recall, scheduled, t_sent, t_first, t_done, ok,
  context, answer), `<session>-recorder.jsonl` (harness/parity_recorder.ts), `<session>-events.jsonl` (the
  client's compactions and refusals) and the extension's log the manifest names (its keep-warm refreshes);
- the scenario, plan/workday/<id>-<version>.json, whose sha256 must be the manifest's.

It writes each arm's requests.jsonl and the run's run.json, valid by harness/workday_schema.py or not written at all,
and the request count in the run's README.md (between README_BEGIN and README_END): counted, never typed.
"""
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import workday_price as wp  # noqa: E402,F401  (as `iso`: a name of this module, for its readers)
import workday_schema as ws  # noqa: E402
from workday_schema import iso, read_json, read_jsonl, ts_of  # noqa: E402,F401
from workday_requests import (EDGE, MIN_READ_SHARE, MIN_READ_TOKENS, REWRITE_SHARE, SENT_GRACE_S,  # noqa: E402
                              SETTLE_GRACE_S, TTL_UNITS, _miss_usd, _pi_write_split, _price_service_tier, _prompt,
                              _refusals, _session_of_model, asked_of, breaks_of, day_bounds, day_refusals, entry_for,
                              events_of, inherited_keep_warm_impact, judge, misses_of, outcome, points_of, price_row,
                              public_row, requests_of, safe_lifetime, step_row, steps_of, tokens_of_usage, ttl_seconds,
                              usd_of)

MARGIN_FLOOR_PCT = 5.0
MARGIN_PROVISIONAL_PCT = 10.0
T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228,
        12: 2.179, 15: 2.131, 20: 2.086, 30: 2.042}   # Student's t, 97.5%, by degrees of freedom
ANSWER_CUT = ws.ANSWER_CUT
REPO_URL = "https://github.com/ngvoicu/groundtruth"


# ---------------------------------------------------------------------------------------------------------------
# Recall

def _question_of(step_id, scenario, raw):
    if raw.get("question"):
        return raw["question"]
    base = step_id.split("@", 1)[0]
    by = {s["id"]: s for s in scenario["steps"]}
    if base in by:
        return by[base]["question"]
    qs = {q["id"] for q in scenario["recall"]["questions"]}
    if base in qs:
        return base
    m = re.search(r"(\d+)$", base)     # run 1's day script: r-cmp-<n>, the n-th after-compaction question
    after = scenario["recall"]["after_compaction"]
    if m and 1 <= int(m.group(1)) <= len(after):
        return after[int(m.group(1)) - 1]
    return None


def rule_score(question, answer, decline):
    """By rule (section 1.6): right when an accept pattern matches, declined when none does and a decline pattern
    does, wrong otherwise; None (by hand) for a key read from the arm's records, or for an answer that matches and
    also holds a second, different value of the key's shape."""
    key = question["key"]
    if key["kind"] != "fixed":
        return None
    text = answer or ""
    if any(re.search(p, text, re.I) for p in key["accept"]):
        if key["shape"]:
            values = {m.group(0) for m in re.finditer(key["shape"], text, re.I)}
            others = {v for v in values if not any(re.fullmatch(p, v, re.I) or re.search(p, v, re.I) for p in key["accept"])}
            if others:
                return None
        return "right"
    if any(re.search(p, text, re.I | re.S) for p in decline):
        return "declined"
    return "wrong"


def score_recall(scenario, steps, notes, arm_id=None):
    """Each recall answer right, wrong or declined: by the key's patterns where the key is fixed, from notes.json
    where it is read from the arm's records or where an answer holds a second value of the key's shape. An answer
    that needs a hand score and has none in notes.json stops the report."""
    questions = {q["id"]: q for q in scenario["recall"]["questions"]}
    hand = {(h["arm"], h["step"]): h for h in notes.get("recall", [])}
    by_step = {s["step"]: s for s in steps}
    answers = []
    for s in [x for x in steps if x["extra"]] + [x for x in scenario["steps"] if x["kind"] == "recall"]:
        if isinstance(s, dict) and "at_min" in s:     # a scenario step
            st = by_step.get(s["id"])
            sid, extra = s["id"], False
        else:
            st, sid, extra = s, s["step"], True
        raw = st["_raw"] if st else {}
        qid = _question_of(sid, scenario, raw)
        if qid not in questions:
            raise SystemExit(f"arm {arm_id}: step {sid}: no question of the scenario")
        q = questions[qid]
        if st is None or st["status"] != "sent":
            answers.append({"step": sid, "question": qid, "extra": extra, "outcome": "not_asked", "by": None,
                            "key": None, "note": None, "answer": None})
            continue
        text = raw.get("answer") or ""
        h = hand.get((arm_id, sid))
        score = rule_score(q, text, scenario["recall"]["decline"])
        if h is not None:
            outcome, by, key, note = h["outcome"], "hand", h["key"], h["note"]
        elif score is not None:
            outcome, by, key, note = score, "rule", q["key"]["answer"], None
        else:
            raise SystemExit(f"arm {arm_id}: step {sid} ({qid}) needs a score by hand in notes.json: "
                             f"{text[:200]!r}")
        answers.append({"step": sid, "question": qid, "extra": extra, "outcome": outcome, "by": by, "key": key,
                        "note": note, "answer": text[:ANSWER_CUT]})
    main = [a for a in answers if not a["extra"]]
    extra = [a for a in answers if a["extra"]]
    for (a, sid) in hand:
        if a == arm_id and not any(x["step"] == sid for x in answers):
            raise SystemExit(f"notes.json: a hand score for {a} {sid}, which is no recall answer of the arm")
    return {"asked": sum(1 for a in main if a["outcome"] != "not_asked"),
            "right": sum(1 for a in main if a["outcome"] == "right"),
            "wrong": sum(1 for a in main if a["outcome"] == "wrong"),
            "declined": sum(1 for a in main if a["outcome"] == "declined"),
            "extra_asked": len(extra), "extra_right": sum(1 for a in extra if a["outcome"] == "right"),
            "answers": answers}


# ---------------------------------------------------------------------------------------------------------------
# Margin and comparisons

def margin(calibration_runs):
    """The margin in force for a scenario major, in percent, and its basis: t x sqrt(2) x s from the pooled
    calibration runs, never under MARGIN_FLOOR_PCT; MARGIN_PROVISIONAL_PCT while there is none.

    `calibration_runs` is a list of runs' records of kind calibration. Returns (margin_pct, basis, run ids,
    spread_pct, arms)."""
    groups = []
    for r in calibration_runs:
        totals = [a["totals"]["usd"] for a in r["arms"] if a["status"] == "ran" and a["totals"]]
        if len(totals) >= 2:
            groups.append(totals)
    if not groups:
        return MARGIN_PROVISIONAL_PCT, "provisional", [], None, None
    # pooled relative spread: each run's deviations from its own mean, as shares of that mean
    ss, dof, n = 0.0, 0, 0
    for totals in groups:
        mean = sum(totals) / len(totals)
        ss += sum(((t - mean) / mean) ** 2 for t in totals)
        dof += len(totals) - 1
        n += len(totals)
    s = math.sqrt(ss / dof) * 100
    t = T975.get(dof) or T975[max(k for k in T975 if k <= dof)]
    m = max(MARGIN_FLOOR_PCT, t * math.sqrt(2) * s)
    return round(m, 2), "calibration", [r["id"] for r in calibration_runs], round(s, 3), n


def verdict(pct, margin_pct):
    if pct < -margin_pct:
        return "less"
    if pct > margin_pct:
        return "more"
    return "not_told_apart"


def compare(arms, margin_pct, profiles=None):
    """Each arm that ran against the baseline, and the three checks of the arm through Provimux against the direct
    one (section 1.7). An arm that is not `ran` is in no comparison; a variant is also compared with its parent
    (section 1.9). Returns (comparisons, through_provimux)."""
    profiles = profiles or {}
    ran = {a["id"]: a for a in arms if a["status"] == "ran"}
    base = next((a for a in arms if profiles.get(a["profile"], {}).get("baseline")), None)
    comps = []

    def one(a, b):
        usd = a["totals"]["usd"] - b["totals"]["usd"]
        pct = 100 * usd / b["totals"]["usd"] if b["totals"]["usd"] else 0.0
        return {"arm": a["id"], "against": b["id"], "usd": round(usd, 6), "pct": round(pct, 2),
                "verdict": verdict(pct, margin_pct), "margin_pct": margin_pct}

    if base is not None and base["id"] in ran:
        for a in arms:
            if a["id"] != base["id"] and a["id"] in ran:
                comps.append(one(a, base))
    for a in arms:
        if a["variant_of"] and a["id"] in ran and a["variant_of"] in ran and a["variant_of"] != (base or {}).get("id"):
            comps.append(one(a, ran[a["variant_of"]]))
    tp = None
    gw = next((a for a in arms if a["through"] == "provimux" and a["variant_of"] is None), None)
    if gw is not None:
        direct = next((a for a in arms if a["through"] == "direct" and a["profile"] != gw["profile"]
                       and sorted(p["name"] for p in a["packages"]) == sorted(p["name"] for p in gw["packages"]
                                                                              if p["name"] != "pi-provimux")), None)
        if direct is not None and gw["id"] in ran and direct["id"] in ran:
            c = one(gw, direct)
            colder = [b2["break"] for b1, b2 in zip(direct["breaks"], gw["breaks"])
                      if b1["first_request"] == "hit" and b2["first_request"] == "miss"]
            within = c["pct"] <= margin_pct
            unexplained = gw["totals"]["unexplained_misses"]
            tp = {"arm": gw["id"], "against": direct["id"], "usd": c["usd"], "pct": c["pct"], "within_margin": within,
                  "colder_breaks": colder, "unexplained_misses": unexplained,
                  "holds": within and not colder and unexplained == 0}
    return comps, tp


# ---------------------------------------------------------------------------------------------------------------
# The run

def _arm_record(run_dir, man_arm, scenario, prices, notes):
    a = man_arm["id"]
    base = {"id": a, "profile": man_arm["profile"], "label": man_arm["label"], "variant_of": man_arm["variant_of"],
            "status": "not_run", "reason": man_arm.get("reason"), "evidence": man_arm.get("evidence"),
            "client": man_arm["client"], "packages": man_arm["packages"], "through": man_arm["through"],
            "settings": man_arm["settings"], "settings_changed": man_arm["settings_changed"], "sessions": [],
            "totals": None, "points": [], "steps": [], "breaks": [], "events": [], "misses": [], "recall": None,
            "files": []}
    if man_arm["status"] == "not_run":
        return base, []
    arm_dir = os.path.join(run_dir, a)
    rows, sessions = requests_of(arm_dir, prices, man_arm)
    steps = steps_of(arm_dir, scenario, rows, [s["session"] for s in man_arm["sessions"]])
    lifetimes = {s["session"]: s["lifetime_s"] for s in sessions}
    brks = breaks_of(scenario, rows, lifetimes, steps, prices)
    misses = misses_of(rows, lifetimes, prices)
    recall = score_recall(scenario, steps, notes, a)
    kw = [r for r in rows if r["kind"] == "keep-warm"]
    cp = [r for r in rows if r["kind"] == "compaction"]
    priced = [r for r in rows if r["tokens"]]
    first_reads = 0
    for s in sessions:
        srows = [r for r in priced if r["session"] == s["session"]]
        if srows:
            first_reads += srows[0]["tokens"]["cache_read"]
    failed = sum(1 for s in steps if s["status"] == "failed")
    skipped = sum(1 for s in steps if s["status"] == "skipped")
    status, reason = "ran", None
    if skipped or failed > 2:
        status, reason = "partial", f"{failed} steps failed, {skipped} skipped"
    if man_arm.get("stopped"):
        status, reason = "partial", man_arm["stopped"]
    if not priced:
        status, reason = "failed", man_arm.get("stopped") or "no request was answered"
    totals = {
        "usd": round(sum(usd_of(r) for r in rows), 6), "requests": len(rows),
        "steps_sent": sum(1 for s in steps if s["status"] == "sent"), "steps_skipped": skipped,
        "tokens": {k: sum(r["tokens"][k] for r in priced) for k in ("uncached", "cache_read", "cache_write", "output")},
        "keep_warm_usd": round(sum(usd_of(r) for r in kw), 6), "keep_warm_count": len(kw),
        "compaction_usd": round(sum(usd_of(r) for r in cp), 6), "compaction_count": len(cp),
        "after_compaction_recall_usd": round(sum(s["usd"] for s in steps if s["extra"]), 6),
        "misses_at_breaks": sum(1 for m in misses if m["during"] == "break"),
        "misses_at_work": sum(1 for m in misses if m["during"] == "work"),
        "unexplained_misses": sum(1 for m in misses if not m["explained"]),
        "miss_usd": round(sum(m["usd_over_hit"] for m in misses), 6),
        "first_request_read_tokens": first_reads}
    files = sorted(os.path.relpath(os.path.join(arm_dir, f), run_dir) for f in os.listdir(arm_dir)
                   if os.path.isfile(os.path.join(arm_dir, f)))
    if "requests.jsonl" not in [os.path.basename(f) for f in files]:
        files = sorted(files + [f"{a}/requests.jsonl"])
    base.update({"status": status, "reason": reason, "sessions": sessions, "totals": totals,
                 "points": points_of(scenario, steps, rows),
                 "steps": [{k: v for k, v in s.items() if not k.startswith("_")} for s in steps],
                 "breaks": brks, "events": events_of(rows), "misses": misses, "recall": recall, "files": files})
    return base, rows


def calibration_runs(root, scenario_major, exclude=None):
    import glob
    out = []
    for p in sorted(glob.glob(os.path.join(root, "results", "workday", "*", "run.json"))):
        r = read_json(p)
        if r["id"] != exclude and r["kind"] == "calibration" and r["scenario"]["version"].split(".")[0] == str(scenario_major):
            out.append(r)
    return out


def noise_when_made(root, scenario_major, run_id):
    """The manifest's `noise`: the calibration runs of the major the repository holds now (the run's own excluded)
    and the margin they give. The runner writes it before the first request; the report copies it into run.json and
    never works it out again, so that a later calibration changes no earlier run's margin or verdicts."""
    m, basis, ids, spread, arms = margin(calibration_runs(root, scenario_major, exclude=run_id))
    return {"margin_pct": m, "basis": basis, "calibration_runs": ids, "spread_pct": spread, "arms": arms}


def build(run_dir, root=None):
    """The run's record from its folder, and each arm's request rows. Returns (record, rows by arm); writes
    nothing."""
    run_dir = os.path.abspath(run_dir)
    root = root or os.path.dirname(os.path.dirname(os.path.dirname(run_dir)))
    man = read_json(os.path.join(run_dir, "manifest.json"))
    notes = read_json(os.path.join(run_dir, "notes.json"))
    prices = read_json(os.path.join(run_dir, "prices.json"))
    for name, doc, schema in (("manifest.json", man, "workday-manifest-1"), ("notes.json", notes, "workday-notes-1")):
        problems = ws.check_shape(doc, schema)
        if problems:
            raise SystemExit(f"{name}: " + "; ".join(problems[:10]))
    problems = ws.check_shape(prices, "workday-run-1", "#/properties/prices")
    if problems:
        raise SystemExit("prices.json: " + "; ".join(problems[:10]))
    if os.path.basename(run_dir) != man["id"]:
        raise SystemExit(f"{run_dir}: the folder is not the manifest's run {man['id']}")
    spath = ws.scenario_path(root, man["scenario"]["id"], man["scenario"]["version"])
    if ws.sha256_file(spath) != man["scenario"]["sha256"]:
        raise SystemExit(f"{spath}: its sha256 is not the one the run ran")
    scenario = read_json(spath)
    profiles = {p["id"]: p for p in scenario["arms"]}
    refused = day_refusals(prices, [s["entry"] for a in man["arms"] if a["status"] == "started" for s in a["sessions"]
                                    if s["entry"]], man["date"], man["clock"]["timezone"])
    if refused:
        raise SystemExit("prices: " + "; ".join(refused))
    arms, rows = [], {}
    for man_arm in man["arms"]:
        rec, arm_rows = _arm_record(run_dir, man_arm, scenario, prices, notes)
        arms.append(rec)
        rows[man_arm["id"]] = arm_rows
    # the margin the run was made with, as its manifest recorded it: never worked out again from the calibrations
    # the repository holds now (a later one would change an earlier run's verdicts)
    m, basis, cal_runs = man["noise"]["margin_pct"], man["noise"]["basis"], list(man["noise"]["calibration_runs"])
    own_spread = None
    if man["kind"] == "calibration":
        _, _, _, own_spread, _ = margin([{"id": man["id"], "arms": arms}])
        comps, tp = [], None
    else:
        comps, tp = compare(arms, m, profiles)
    all_rows = [r for rs in rows.values() for r in rs]
    base = next((a for a in arms if profiles.get(a["profile"], {}).get("baseline")), None)
    counts = man["kind"] != "pilot" and base is not None and base["status"] == "ran" and not any(
        c["id"] == "no-comparison" for c in notes["caveats"])
    not_run = list(notes["not_run"])
    caveats = list(notes["caveats"]) + unknown_compaction_caveat(rows)
    record = {
        "schema": "workday-run-1", "id": man["id"], "kind": man["kind"], "scenario": man["scenario"],
        "date": man["date"],
        "clock": {"timezone": man["clock"]["timezone"], "start": man["clock"]["start"],
                  "first_request": min((r["at"] for r in all_rows), default=None),
                  "last_request": max((r["at"] for r in all_rows), default=None)},
        "route": man["route"], "models": man["models"], "thinking": man["thinking"], "prices": prices,
        "pins": man["pins"], "arms": arms, "comparisons": comps, "through_provimux": tp,
        "noise": {"margin_pct": m, "basis": basis, "calibration_runs": cal_runs, "spread_pct": own_spread},
        "account_free": notes["account_free"], "not_run": not_run,
        "caveats": caveats, "counts": counts,
        "raw": {"folder": f"results/workday/{man['id']}/", "url": f"{REPO_URL}/tree/main/results/workday/{man['id']}"}}
    return record, rows


def unknown_compaction_caveat(rows):
    """The caveat the report adds where a client compacted by itself and gave no usage for it: those compactions are
    counted, and their cost is not known and in no total."""
    unknown = {}
    for a, arm_rows in rows.items():
        for r in arm_rows:
            if r["kind"] == "compaction" and r.get("cost_unknown"):
                unknown.setdefault(a, []).append(r)
    if not unknown:
        return []
    words = "; ".join(f"{a}: {len(rs)} ({', '.join(sorted({r['session'] for r in rs}))})" for a, rs in sorted(unknown.items()))
    return [{"id": "compaction-cost-unknown",
             "text": f"Compactions the client made by itself and reported no usage for ({words}): each is counted as a "
                     "compaction of its session, and its cost is not known, so it is in no total (usd null)."}]


def render(record, rows):
    """The bytes of run.json and of each arm's requests.jsonl."""
    files = {"run.json": json.dumps(record, indent=1, ensure_ascii=False) + "\n"}
    for a, arm_rows in rows.items():
        if arm_rows:
            files[f"{a}/requests.jsonl"] = "".join(json.dumps(public_row(r), ensure_ascii=False) + "\n" for r in arm_rows)
    return files


README_BEGIN = "<!-- the request count: written by harness/workday_report.py from the requests, never by hand -->"
README_END = "<!-- end of the request count -->"


def _count_words(n, one, many):
    return f"{n} {one if n == 1 else many}"


def requests_words(rows):
    """The run's model requests counted from its rows, in words: the README's paragraph between README_BEGIN and
    README_END."""
    def per_arm(pick):
        counts = [(a, sum(1 for r in rs if pick(r))) for a, rs in rows.items()]
        return [(a, n) for a, n in counts if n]
    parts = []
    for pick, one, many in (
            (lambda r: r["asked_recorded"], "recorded as sent", "recorded as sent"),
            (lambda r: not r["asked_recorded"] and r["kind"] == "keep-warm", "keep-warm refresh", "keep-warm refreshes"),
            (lambda r: not r["asked_recorded"] and r["kind"] == "compaction", "compaction", "compactions"),
            (lambda r: not r["asked_recorded"] and r["kind"] not in ("keep-warm", "compaction"), "other", "others")):
        arms = per_arm(pick)
        total = sum(n for _, n in arms)
        if total:
            parts.append(f"{_count_words(total, one, many)} ({', '.join(f'{a} {n}' for a, n in arms)})")
    total = sum(len(rs) for rs in rows.values())
    text = (f"**Model requests.** {total} in all, one line each in `<arm>/requests.jsonl`: "
            + (", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else "".join(parts)) + ".")
    import textwrap
    return "\n".join(textwrap.wrap(text, 118, break_on_hyphens=False, break_long_words=False))


def readme_text(current, rows):
    """The run's README.md with its request count written again from the rows, or None where it has no place for one
    (no README_BEGIN ... README_END)."""
    if current is None or README_BEGIN not in current or README_END not in current:
        return None
    head, rest = current.split(README_BEGIN, 1)
    _, tail = rest.split(README_END, 1)
    return f"{head}{README_BEGIN}\n{requests_words(rows)}\n{README_END}{tail}"


def write(run_dir, root=None, check=False):
    record, rows = build(run_dir, root)
    files = render(record, rows)
    readme = os.path.join(run_dir, "README.md")
    current = None
    if os.path.exists(readme):
        with open(readme) as f:
            current = f.read()
    text = readme_text(current, rows)
    if text is not None:
        files["README.md"] = text
    problems = ws.check_shape(record, "workday-run-1")
    if not problems:
        parsed = {a: [json.loads(l) for l in files.get(f"{a}/requests.jsonl", "").splitlines()] for a in rows}
        problems = ws.check_record(record, parsed, root=root or os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(run_dir)))))
    if problems:
        raise SystemExit("the record is not valid; nothing written:\n  " + "\n  ".join(problems[:40]))
    stale = []
    for rel, text in files.items():
        path = os.path.join(run_dir, rel)
        current = open(path).read() if os.path.exists(path) else None
        if current != text:
            stale.append(rel)
            if not check:
                with open(path, "w") as f:
                    f.write(text)
    return record, stale


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        raise SystemExit(__doc__)
    check = "--check" in argv
    run_dir = next(a for a in argv if not a.startswith("--"))
    record, stale = write(run_dir, check=check)
    if check:
        if stale:
            raise SystemExit(f"{run_dir}: out of date: {', '.join(stale)} (python3 harness/workday_report.py {run_dir})")
        print(f"{run_dir}: run.json, requests.jsonl and README.md's request count are up to date")
        return
    for a in record["arms"]:
        t = a["totals"]
        print(f"{a['id']:>3} {a['status']:<8} " + (f"${t['usd']:.2f}, {t['requests']} requests, "
                                                    f"recall {a['recall']['right']}/{a['recall']['asked']}" if t else (a["reason"] or "")))
    by_arm_rows = {a["id"]: read_jsonl(os.path.join(run_dir, a["id"], "requests.jsonl")) for a in record["arms"]
                   if a["totals"]}
    impact = inherited_keep_warm_impact(by_arm_rows, record["prices"])
    if impact["writes_count"]:
        detail = ", ".join(f"{a}: {v['writes_count']} ({v['write_tokens']:,} tok, {v['delta_usd']:+.6f} USD)"
                           for a, v in sorted(impact["by_arm"].items()) if v["writes_count"])
        print(f"note: {impact['writes_count']} keep-warm write row(s) inherited session answered lifetime "
              f"({detail}; total {impact['delta_usd']:+.6f} USD vs default)")
    print(("wrote " + ", ".join(stale)) if stale else "nothing changed")


if __name__ == "__main__":
    main()
