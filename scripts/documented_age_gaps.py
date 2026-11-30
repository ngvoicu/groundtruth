#!/usr/bin/env python3
"""The published cache runs that never checked a documented lifetime they reached (harness/documented_ages.py).

    python3 scripts/documented_age_gaps.py                         # the list, from observed.json
    python3 scripts/documented_age_gaps.py --json                  # as JSON
    python3 scripts/documented_age_gaps.py --site-index index.json # with what providers.dev shows (a copy of its
                                                                   # /data/index.json; nothing is fetched)
    python3 scripts/documented_age_gaps.py --check                 # fail unless observed.json marks exactly these

A run is listed when every age it checked below a documented lifetime of its route (or of the lifetime it asked) was
fully warm, the first age it checked above was not, and the lifetime itself was not checked. Its numbers stay as
measured; observed.json marks it with `unchecked_documented_age_s`. A second list holds the runs the counting rules
mark (harness/counting_rules.py, docs/counting-rules.md): thin ages (`thin_ages_s`, too few on-time checks, a
held-back run's included) and jumps (`unchecked_between_s`, nothing checked between the value and an age more than
three times it), with the ages each run still needs (`unfinished`). Nothing is sent.
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))
import counting_rules as R  # noqa: E402
import documented_ages as D  # noqa: E402

# observed.json's route -> providers.dev's provider id of that route.
SITE_PROVIDER = {"anthropic-api": "anthropic", "openai-api": "openai", "openrouter": "openrouter",
                 "claude-subscription": "claude-subscription", "codex-subscription": "openai-codex",
                 "devin": "devin", "meta-subscription": "meta-subscription", "antigravity": "antigravity"}


def gaps(observed):
    """One row per published run with the gap, in observed.json's order."""
    out = []
    for c in observed.get("cache") or []:
        if R.control_missed(control_of(c)):
            continue  # it ended at its control: checking the age would not change it
        lifetimes = lifetimes_of(c)
        found = D.unchecked_documented_ages(c["checks"], lifetimes)
        if not found:
            continue
        ages = [x["age_s"] for x in c["checks"] if x["total"]]
        for L in found:
            below = max(a for a in ages if a < L)
            above = min(a for a in ages if a > L)
            first = next(x for x in c["checks"] if x["age_s"] == above)
            out.append({"id": c["id"], "route": c["route"], "client": c["client"], "model": c["model"],
                        "options": c.get("options") or {}, "latest": c.get("latest"),
                        "last_warm_s": below, "first_miss_s": above,
                        "first_miss": f"{first['warm']}/{first['total']}", "documented_s": L,
                        "marked_s": c.get("unchecked_documented_age_s")})
    return out


def control_of(c):
    control = c.get("control") or {}
    return control.get("warm", 0), control.get("total", 0)


def lifetimes_of(c):
    return D.documented_lifetimes(c["route"], c["model"], c.get("options"), written_ttl=c.get("written_ttl"))


def sparse(observed):
    """One row per published run with thin ages or a jump, by the counting rules, in observed.json's order."""
    out = []
    for c in observed.get("cache") or []:
        control = control_of(c)
        got = R.read_run(control, c["checks"])
        if not got["thin_ages_s"] and not got["unchecked_between_s"]:
            continue
        out.append({"id": c["id"], "route": c["route"], "client": c["client"], "model": c["model"],
                    "options": c.get("options") or {}, "latest": c.get("latest"), "stands": c.get("stands"),
                    "counts": got["counts"], "value_s": got["all_warm_through_s"], "first_miss_s": got["first_miss_s"],
                    "thin_ages_s": got["thin_ages_s"], "unchecked_between_s": got["unchecked_between_s"],
                    "needs": R.unfinished(control, c["checks"], lifetimes_of(c)),
                    "marked": {"thin_ages_s": c.get("thin_ages_s"), "unchecked_between_s": c.get("unchecked_between_s")}})
    return out


def site_view(index, row):
    """What providers.dev shows for the run: its measured item (lifetime, chosen) and its entry's safe value."""
    entries = {(e.get("provider"), e.get("model")): e for e in index.get("entries") or []}
    e = entries.get((SITE_PROVIDER.get(row["route"]), row["model"]))
    if not e or not e.get("cache_lifetime"):
        return "not on providers.dev"
    cl = e["cache_lifetime"]
    for item in cl.get("lifetimes") or []:
        if row["id"] in item.get("evaluation_ids") or []:
            prof = item["retention_profile"]
            safe = cl.get(prof) or {}
            return (f"{prof}: this client {D.label(item['lifetime_s']) if item['lifetime_s'] else '0'}"
                    f"{' (chosen)' if item.get('chosen') else ' (not chosen)'}; the entry's safe value "
                    f"{D.label(safe['safe_s']) if safe.get('safe_s') else safe.get('safe_s')} ({safe.get('basis')})")
    return "the run is not among the entry's evaluations"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--observed", default=os.path.join(ROOT, "observed.json"))
    ap.add_argument("--site-index", help="a copy of providers.dev's /data/index.json")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true", help="fail unless observed.json marks exactly these runs")
    a = ap.parse_args(argv)
    with open(a.observed) as f:
        observed = json.load(f)
    rows = gaps(observed)
    thin = sparse(observed)
    if a.site_index:
        with open(a.site_index) as f:
            index = json.load(f)
        for r in rows:
            r["providers_dev"] = site_view(index, r)
    if a.check:
        marked = {c["id"]: c.get("unchecked_documented_age_s") for c in observed["cache"]
                  if c.get("unchecked_documented_age_s") is not None}
        found = {}
        for r in rows:
            found.setdefault(r["id"], r["documented_s"])
        if marked != found:
            raise SystemExit(f"observed.json marks {marked}, the runs show {found}: rebuild it")
        marked = {c["id"]: [c.get("thin_ages_s"), c.get("unchecked_between_s")] for c in observed["cache"]
                  if c.get("thin_ages_s") or c.get("unchecked_between_s")}
        found = {r["id"]: [r["thin_ages_s"], r["unchecked_between_s"]] for r in thin}
        if marked != found:
            raise SystemExit(f"observed.json marks thin ages and jumps on {marked}, the runs show {found}: rebuild it")
        print(f"observed.json marks the {len(rows)} runs with an unchecked documented age, and the {len(thin)} with "
              "thin ages or a jump")
        return 0
    if a.json:
        print(json.dumps({"documented": rows, "thin_or_jump": thin}, indent=1))
        return 0
    print("| Run | Route | Client | Model | Options | Last warm | First miss | Documented, not checked |"
          + (" providers.dev today |" if a.site_index else ""))
    print("|---|---|---|---|---|---|---|---|" + ("---|" if a.site_index else ""))
    for r in rows:
        opts = ", ".join(f"{k}={json.dumps(v) if not isinstance(v, str) else v}" for k, v in r["options"].items())
        print(f"| {r['id']} | {r['route']} | {r['client']} | {r['model']} | {opts or '-'} | "
              f"{D.label(r['last_warm_s'])} | {D.label(r['first_miss_s'])} ({r['first_miss']}) | "
              f"{D.label(r['documented_s'])} |" + (f" {r['providers_dev']} |" if a.site_index else ""))
    print()
    print("| Run | Route | Client | Model | Value | First miss | Thin ages | Nothing checked between | Stands | Still needs |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    span = lambda v: "-" if v is None else D.label(v) if v else "0"  # noqa: E731
    for r in thin:
        value = span(r["value_s"]) if r["counts"] else "held back"
        print(f"| {r['id']} | {r['route']} | {r['client']} | {r['model']} | {value} | {span(r['first_miss_s'])} | "
              f"{', '.join(D.label(x) for x in r['thin_ages_s']) or '-'} | "
              f"{' and '.join(D.label(x) for x in r['unchecked_between_s'] or []) or '-'} | "
              f"{'yes' if r['stands'] else 'no'} | "
              f"{', '.join(f'{D.label(x)} x{n}' for x, n in r['needs'].items()) or '-'} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
