#!/usr/bin/env python3
"""Builds workday.json, the working-day benchmark as providers.dev reads it, from plan/workday/*.json and
results/workday/*/run.json (docs/benchmark/working-day.md, sections 3.5 and 4.1).

    python3 scripts/build_workday.py            # writes workday.json at the repository's root
    python3 scripts/build_workday.py --check    # exit 1 when the committed file differs from a fresh build
    python3 scripts/build_workday.py --check --root <tree>    # the same over another tree (the pre-commit hook's)

The file holds the scenarios whole, the margin per scenario major (the newest pooled calibration: what a run made
now would get; each run keeps in its record the margin it was made with), one index row per run (newest first, `latest` on
the newest benchmark run that counts of its major, route and model), the standing differences (two runs or more on different days,
beyond the margin, in the same direction) and every run's record, a recall answer cut at 1,000 characters. A plan's
meter readings are never published, not even as null (the owner, 2026-12-02): no record carries them, and the builder
drops any that one might.
Nothing is read but the repository's own files; nothing is sent.

`generated_at` and `built_from` say when and from which commit the file was built. They are kept as they are when
nothing else in the file changes, so a build with nothing new writes nothing, and `--check` compares everything
else. A scenario whose id ends in `-smoke` (the runner's short test day) and its runs are never published.
"""
import glob
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))

import workday_report as WR  # noqa: E402
import workday_schema as WS  # noqa: E402

OUT = "workday.json"
REPOSITORY = "https://github.com/ngvoicu/groundtruth"
BENCHMARK = {"id": "working-day", "title": "The working-day benchmark",
             "design": f"{REPOSITORY}/blob/main/docs/benchmark/working-day.md"}
STAMPS = ("generated_at", "built_from")
INPUTS = ("plan/workday", "results/workday", "docs/benchmark/schema")


def major(version):
    return int(version.split(".")[0])


def published(scenario_id):
    return not scenario_id.endswith("-smoke")


def index_row(run, latest=False, profiles=None):
    """A run's row of the index: what the index page prints, and nothing a page would have to work out."""
    profiles = profiles or {}
    calibration = run["kind"] == "calibration"
    base = None if calibration else next((a for a in run["arms"] if profiles.get(a["profile"], {}).get("baseline")), None)
    comps = {} if calibration else {c["arm"]: c for c in run["comparisons"] if base is not None and c["against"] == base["id"]}
    arms = []
    for a in run["arms"]:
        t, c = a["totals"], comps.get(a["id"])
        arms.append({"id": a["id"], "label": a["label"], "status": a["status"],
                     "usd": round(t["usd"], 6) if t else None,
                     "pct": c["pct"] if c else None, "verdict": c["verdict"] if c else None,
                     "misses_at_breaks": t["misses_at_breaks"] if t else None,
                     "recall_right": a["recall"]["right"] if a["recall"] else None,
                     "recall_asked": a["recall"]["asked"] if a["recall"] else None})
    tp = None if calibration else run["through_provimux"]
    return {"run": run["id"], "date": run["date"], "kind": run["kind"], "scenario": run["scenario"]["version"],
            "route": run["route"]["id"], "route_kind": run["route"]["kind"], "provider": run["route"]["provider"],
            "model": run["models"]["main"], "counts": run["counts"], "latest": latest,
            "baseline": base["id"] if base else None,
            "baseline_usd": round(base["totals"]["usd"], 6) if base and base["totals"] else None,
            "arms": arms, "through_provimux_holds": tp["holds"] if tp else None,
            "caveats": len(run["caveats"]), "not_run": len(run["not_run"])}


def standing(runs, margins=None):
    """The differences that hold in two runs or more of one scenario major, route and model: the same verdict,
    beyond the margin in force, on two days or more, and no run that counts showing the opposite."""
    groups = {}
    for r in runs:
        if not r["counts"] or r["kind"] != "benchmark":
            continue
        mj = major(r["scenario"]["version"])
        for c in r["comparisons"]:
            key = (mj, r["route"]["id"], r["models"]["main"], c["arm"], c["against"])
            groups.setdefault(key, []).append((r, c))
    out = []
    for (mj, route, model, arm, against), items in sorted(groups.items()):
        margin_pct = margins.get(mj) if margins is not None else None
        verdicts = [(r, c, WR.verdict(c["pct"], margin_pct) if margin_pct is not None else c["verdict"])
                    for r, c in items]
        for word, other in (("less", "more"), ("more", "less")):
            same = [(r, c) for r, c, v in verdicts if v == word]
            if len({r["date"] for r, _ in same}) < 2 or any(v == other for _, _, v in verdicts):
                continue
            pcts = [c["pct"] for _, c in same]
            out.append({"scenario_major": mj, "route": route, "model": model, "arm": arm, "against": against,
                        "verdict": word, "runs": sorted(r["id"] for r, _ in same),
                        "pct_low": min(pcts), "pct_high": max(pcts)})
    return out


def noise(scenarios, runs):
    out = []
    for mj in sorted({major(s["version"]) for s in scenarios}):
        cal = [r for r in runs if r["kind"] == "calibration" and major(r["scenario"]["version"]) == mj]
        m, basis, ids, spread, arms = WR.margin(cal)
        out.append({"scenario_major": mj, "margin_pct": m, "basis": basis, "calibration_runs": ids,
                    "spread_pct": spread, "arms": arms})
    return out


def _run_for_publication(run):
    run = json.loads(json.dumps(run))
    run.pop("meter", None)       # the owner, 2026-12-02: a plan's quota is never published, not even as null
    for a in run["arms"]:
        for x in (a["recall"] or {}).get("answers", []):
            if x["answer"] is not None:
                x["answer"] = x["answer"][:WS.ANSWER_CUT]
    return run


def build(root):
    """The published document, valid by harness/workday_schema.py, without its stamps."""
    scenarios = []
    for p in sorted(glob.glob(os.path.join(root, "plan", "workday", "*.json"))):
        s = WS.read_json(p)
        if isinstance(s, dict) and s.get("schema") == "workday-scenario-1" and published(s["id"]):
            scenarios.append(s)
    scenarios.sort(key=lambda s: (s["id"], [int(x) for x in s["version"].split(".")]))
    known = {(s["id"], s["version"]): s for s in scenarios}
    runs = []
    for p in sorted(glob.glob(os.path.join(root, "results", "workday", "*", "run.json"))):
        r = WS.read_json(p)
        if not published(r["scenario"]["id"]):
            continue
        if (r["scenario"]["id"], r["scenario"]["version"]) not in known:
            raise SystemExit(f"{os.path.relpath(p, root)}: its scenario is not in plan/workday/")
        runs.append(_run_for_publication(r))
    runs.sort(key=lambda r: (r["date"], r["id"]), reverse=True)
    latest = {}
    for r in runs:      # newest first: the first benchmark run that counts of its major, route and model
        key = (major(r["scenario"]["version"]), r["route"]["id"], r["models"]["main"])
        if r["counts"] and r["kind"] == "benchmark" and key not in latest:
            latest[key] = r["id"]
    index = []
    for r in runs:
        if r["kind"] == "pilot":
            continue
        key = (major(r["scenario"]["version"]), r["route"]["id"], r["models"]["main"])
        profiles = {a["id"]: a for a in known[(r["scenario"]["id"], r["scenario"]["version"])]["arms"]}
        index.append(index_row(r, latest.get(key) == r["id"], profiles))
    noise_rows = noise(scenarios, runs)
    margins = {n["scenario_major"]: n["margin_pct"] for n in noise_rows}
    return {"schema": "workday-1", "generated_at": None, "built_from": None, "benchmark": BENCHMARK,
            "scenarios": scenarios, "noise": noise_rows, "index": index, "standing": standing(runs, margins),
            "runs": runs}


def stamps(root):
    """When and from which commit: HEAD, and whether the inputs differ from it."""
    import datetime as dt
    head = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", root, "status", "--porcelain", "--", *INPUTS],
                           capture_output=True, text=True).stdout.strip() != ""
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return now, {"repository": REPOSITORY, "commit": head, "dirty": dirty}


def _without_stamps(doc):
    return {k: v for k, v in doc.items() if k not in STAMPS}


def render(doc):
    return json.dumps(doc, indent=1, ensure_ascii=False) + "\n"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    root = os.path.abspath(argv[argv.index("--root") + 1]) if "--root" in argv else ROOT
    target = os.path.join(root, OUT)
    fresh = build(root)
    current = WS.read_json(target) if os.path.exists(target) else None
    if "--check" in argv:
        if current is None:
            if fresh["runs"]:
                raise SystemExit(f"{OUT} is missing and there are runs to publish: run python3 scripts/build_workday.py")
            print(f"{OUT}: absent, and no run to publish")
            return
        if _without_stamps(current) != _without_stamps(fresh):
            raise SystemExit(f"{OUT} is out of date: run python3 scripts/build_workday.py")
        problems = WS.check_published(current)
        if problems:
            raise SystemExit(f"{OUT} is not valid:\n  " + "\n  ".join(problems[:30]))
        print(f"{OUT} is up to date and valid")
        return
    if current is not None and _without_stamps(current) == _without_stamps(fresh):
        print(f"{OUT}: nothing changed")
        return
    fresh["generated_at"], fresh["built_from"] = stamps(root)
    doc = {k: fresh[k] for k in ("schema", "generated_at", "built_from", "benchmark", "scenarios", "noise", "index",
                                 "standing", "runs")}
    problems = WS.check_published(doc)
    if problems:
        raise SystemExit(f"{OUT} would not be valid; nothing written:\n  " + "\n  ".join(problems[:30]))
    with open(target, "w") as f:
        f.write(render(doc))
    size = os.path.getsize(target)
    print(f"wrote {OUT}: {len(doc['runs'])} runs, {len(doc['scenarios'])} scenarios, {size / 1024:.0f} kB")
    if size > 8 * 1024 * 1024:
        raise SystemExit(f"{OUT} is over providers.dev's 8 MiB: split it by season")


if __name__ == "__main__":
    main()
