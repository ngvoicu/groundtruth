#!/usr/bin/env python3
"""Count a codex_cache_ab results folder and compare its README with the raw files.

    python3 harness/codex_cache_ab_counts.py results/codex-cache-ab-2026-11-29

Reads AB1.jsonl, AB2.jsonl and AB3.jsonl (whichever are there) and the gateway's request rows, prints per run and
arm what the files hold, and checks the README against them:
- every table whose first column is "Arm": baseline tokens, the prompt at priming (a "~N" within half a percent or
  50 tokens of the primings' mean), the control ("warm (X of Y)" or "warm (X)"), the checks warm / counted, and the
  cache reads of the checks (as a multiset; "N ×k" is k times N). A table is AB1's unless its header names AB2 or AB3;
- each "All N controls and checks counted (M requests" sentence, in the order of the runs: N the controls and checks
  counted, M the run's request rows.
Exits 1 on any mismatch, 0 when everything matches. Sends nothing; reads only the folder.
"""
import collections
import json
import os
import re
import sys

RUNS = ("AB1", "AB2", "AB3")


def load(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def num(s):
    return int(s.replace(",", "").strip())


def summarize(rows):
    """Per arm: baseline input, primings' inputs, the control, the checks, in the file's order."""
    arms = collections.OrderedDict()
    for r in rows:
        if r.get("kind") != "request":
            continue
        a = arms.setdefault(r["arm"], {"baseline": None, "primes": [], "controls": [], "checks": []})
        u = r.get("usage") or {}
        if r["role"] == "baseline":
            a["baseline"] = u.get("input")
        elif r["role"] == "prime":
            a["primes"].append(u.get("input"))
        elif r["role"] in ("control", "check"):
            a[r["role"] + "s"].append({"warm": r.get("warm"), "counted": r.get("counted"),
                                       "input": u.get("input"), "cache_read": u.get("cache_read"),
                                       "sample": r.get("sample"), "age_s": r.get("age_s"), "t": r.get("t_start")})
    req = [r for r in rows if r.get("kind") == "request"]
    judged = [r for r in req if r["role"] in ("control", "check")]
    return {"arms": arms, "requests": len(req), "calls": sum(r.get("calls") or 0 for r in req),
            "failed": sum(1 for r in req if not r.get("ok")),
            "judged": len(judged), "judged_counted": sum(1 for r in judged if r.get("counted"))}


def gateway(rows):
    own = [r for r in rows if r.get("pi_session") != "(not this run)"]
    return {"rows": len(rows), "of_this_run": len(own),
            "session_id_equal": sum(r.get("upstream_session_id") == "equal" for r in rows),
            "prompt_cache_key_equal": sum(r.get("upstream_prompt_cache_key") == "equal" for r in rows),
            "x_request_id_upstream": sum(bool(r.get("x_request_id_in_upstream_request")) for r in rows),
            "x_oai_request_id_in_answer": sum(bool(r.get("x_oai_request_id_in_upstream_answer")) for r in rows),
            "x_codex_turn_state_sent": sum(bool(r.get("x_codex_turn_state_in_upstream_request")) for r in rows),
            "distinct_response_ids": len({r.get("response_id_sha12") for r in rows if r.get("response_id_sha12")}),
            "service_tier_answered": dict(collections.Counter(r.get("service_tier_answered") for r in rows))}


def parse_cached(cell):
    out = []
    for item in re.split(r",\s+", cell.strip()):
        m = re.fullmatch(r"([\d,]+)\s*×\s*(\d+)", item.strip())
        if m:
            out += [num(m.group(1))] * int(m.group(2))
        elif item.strip():
            out.append(num(item))
    return sorted(out)


def tables(readme):
    """The README's tables whose first header cell starts with "Arm": (run, header, rows of cells)."""
    out, cur = [], None
    for line in readme.splitlines():
        if not line.startswith("|"):
            cur = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cur is None:
            if cells[0].startswith("Arm"):
                run = next((r for r in RUNS[1:] if r in cells[0]), "AB1")
                cur = (run, cells, [])
                out.append(cur)
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        cur[2].append(cells)
    return out


def check_row(run, header, cells, arm, s, problems):
    where = f"{run} arm {arm}"
    for h, c in zip(header, cells):
        c = c.replace("**", "").strip()
        if h.startswith("Baseline"):
            if num(c) != s["baseline"]:
                problems.append(f"{where}: baseline {c}, the file {s['baseline']}")
        elif h.startswith("Prompt at priming") or h.startswith("Whole prompt"):
            n = num(c.lstrip("~"))
            mean = sum(s["primes"]) / len(s["primes"])
            if abs(mean - n) > max(50, 0.005 * n):
                problems.append(f"{where}: prompt {c}, the primings' mean {mean:.0f}")
        elif h.startswith("Control"):
            m = re.fullmatch(r"(warm|cold) \(([\d,]+)(?: of ([\d,]+))?\)", c)
            ctl = [x for x in s["controls"] if x["counted"]]
            if not m or len(ctl) != 1:
                problems.append(f"{where}: control {c!r}, the file has {len(ctl)} counted controls")
                continue
            x = ctl[0]
            if (m.group(1) == "warm") != bool(x["warm"]) or num(m.group(2)) != x["cache_read"] or \
                    (m.group(3) and num(m.group(3)) != x["input"]):
                problems.append(f"{where}: control {c}, the file {x['cache_read']} of {x['input']} warm={x['warm']}")
        elif "warm / counted" in h:
            m = re.fullmatch(r"(\d+) / (\d+)", c)
            counted = [x for x in s["checks"] if x["counted"]]
            warm = sum(1 for x in counted if x["warm"])
            if not m or (int(m.group(1)), int(m.group(2))) != (warm, len(counted)):
                problems.append(f"{where}: checks {c}, the file {warm} / {len(counted)}")
        elif h.startswith("Cached at"):
            got = sorted(x["cache_read"] for x in s["checks"] if x["counted"])
            if parse_cached(c) != got:
                problems.append(f"{where}: cached {c}, the file {got}")


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    folder = argv[1]
    runs = {r: summarize(load(os.path.join(folder, r + ".jsonl"))) for r in RUNS
            if os.path.exists(os.path.join(folder, r + ".jsonl"))}
    problems = []
    for run, s in runs.items():
        print(f"{run}: {s['requests']} request rows ({s['calls']} model calls, {s['failed']} failed), "
              f"{s['judged_counted']} of {s['judged']} controls and checks counted")
        for arm, a in s["arms"].items():
            checks = [x for x in a["checks"] if x["counted"]]
            ctl = a["controls"][-1] if a["controls"] else {}
            mean = sum(a["primes"]) / len(a["primes"]) if a["primes"] else 0
            print(f"  {arm}: baseline {a['baseline']}, {len(a['primes'])} primings (mean {mean:.0f}), "
                  f"control {ctl.get('cache_read')} of {ctl.get('input')} warm={ctl.get('warm')}, "
                  f"checks warm {sum(1 for x in checks if x['warm'])} / {len(checks)}, "
                  f"cached {[x['cache_read'] for x in checks]}")
    for name in sorted(os.listdir(folder)):
        if name.endswith("-gateway-requests.jsonl"):
            print(f"{name}: {json.dumps(gateway(load(os.path.join(folder, name))))}")
    probe = os.path.join(folder, "ttl-probe.jsonl")
    if os.path.exists(probe):
        for r in load(probe):
            if r.get("kind") == "request":
                print(f"ttl-probe.jsonl: arm {r['arm']}, status {r.get('status')}, ok {r.get('ok')}, "
                      f"sent {r.get('cache_options_sent')}, error {r.get('error_text')!r}")

    readme = open(os.path.join(folder, "README.md")).read()
    seen = []
    for run, header, rows in tables(readme):
        if run not in runs:
            problems.append(f"a table for {run}, and no {run}.jsonl")
            continue
        seen.append(run)
        arms = runs[run]["arms"]
        named = set()
        for cells in rows:
            arm = cells[0].split()[0]
            named.add(arm)
            if arm not in arms:
                problems.append(f"{run}: the table has arm {arm}, the file has not")
                continue
            check_row(run, header, cells, arm, arms[arm], problems)
        if named != set(arms):
            problems.append(f"{run}: the table's arms {sorted(named)}, the file's {sorted(arms)}")
    for run in runs:
        if run not in seen:
            problems.append(f"{run}: no table in the README")
    totals = re.findall(r"All (\d+) controls and checks counted\s+\(([\d,]+) requests", readme)
    if len(totals) != len(runs):
        problems.append(f"the README has {len(totals)} 'All N controls and checks counted' sentences "
                        f"for {len(runs)} runs")
    for (n, m), (run, s) in zip(totals, runs.items()):
        if int(n) != s["judged_counted"] or int(n) != s["judged"]:
            problems.append(f"{run}: 'All {n} controls and checks counted', the file {s['judged_counted']} "
                            f"of {s['judged']}")
        if num(m) != s["requests"]:
            problems.append(f"{run}: '{m} requests', the file {s['requests']} request rows")

    for p in problems:
        print("MISMATCH " + p)
    print("README: " + ("matches the files" if not problems else f"{len(problems)} mismatches"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
