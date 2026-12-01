#!/usr/bin/env python3
"""When a cache measurement counts: one set of rules, applied once, here. docs/counting-rules.md is the design.

The cases every function must give are in test/fixtures/counting-rules.json (test/test_counting_rules.py, and
test/schedule.test.ts for the TypeScript probe's copy of `jumps`).

What it decides, for scripts/build_observed.py and for the runners (nothing here sends anything, nothing reads a
file):

- `read_run`: what one run's control and checks give: whether the run counts, its safe value, its first miss, and
  the marks on it (ages checked too thinly, ages not checked).
- `setting_id`: which runs are one request setting, so one published item.
- `standing`: which run of a setting gives the setting's value.
- `jumps` and `require_dense`: which planned ages a runner refuses.
- `unfinished`: which ages of a run still need a sample.

providers.dev reads the results from observed.json and applies none of these rules itself.
"""

import hashlib
import json

import documented_ages as DA

# The owner's choices (docs/counting-rules.md, section 7). Each is one constant: a different choice changes it here,
# the cases of test/fixtures/counting-rules.json that the document names, and nothing else.
CONTROL = "walk"    # "walk": a control that missed ends the run at once. "gate": one warm control is enough.
MIN_SAMPLES = 2     # on-time checks an age needs before "every check hit" says anything about it
SPARSE_RATIO = 3    # the next age checked is more than this many times the value: nothing was checked between
REVIVE = True       # a newest run that does not count leaves the older run of its setting standing

RULES_VERSION = 1   # written into observed.json (`counting_rules.version`); raised when a rule changes a value

WHY_NOT = ("thin", "no_timed_check")  # why a run gives no value; None on a run that counts

# The standard ladder (harness/probe.py's and src/schedule.ts's long schedule, and 24 hours): where `unfinished`
# takes the ages a run skipped over a jump. Its widest step is 2 times.
LADDER_S = (150, 300, 450, 600, 900, 1200, 1500, 1800, 2400, 3000, 3600, 4500, 5400, 7200, 14400, 28800, 43200, 86400)


def late(age_s, target_s):
    """The lateness rule of harness/agent_gateway.py's checks and controls (the TypeScript probe's): more than 30
    seconds or 10 % of the age after it. The runner gates and tallies by it, and scripts/build_observed.py reads a
    published file by it (gateway_late): one definition, here, where nothing Unix-only is imported."""
    return age_s - target_s > max(30, round(target_s * 0.1))


def by_age(checks):
    """{age_s: (warm, total)} of the ages with at least one on-time check, from either form `read_run` takes (or a
    list of [age_s, warm, total], the fixture's)."""
    if isinstance(checks, dict):
        pairs = ((a, w, t) for a, (w, t) in checks.items())
    else:
        pairs = ((c["age_s"], c["warm"], c["total"]) if isinstance(c, dict) else tuple(c) for c in checks or ())
    return {a: (w, t) for a, w, t in pairs if t}


def control_missed(control, control_rule=CONTROL):
    """Whether the run ends at its control: "walk", any control was cold; "gate", none was warm."""
    warm, total = control or (0, 0)
    if control_rule not in ("walk", "gate"):
        raise ValueError(f"control_rule {control_rule!r}: walk or gate")
    if not total:
        return False
    return warm < total if control_rule == "walk" else warm == 0


def read_run(control, checks, control_rule=CONTROL, min_samples=MIN_SAMPLES, sparse_ratio=SPARSE_RATIO):
    """What a run's on-time checks give, by the walk of docs/counting-rules.md, section 2.5.

    `control`: (warm, total) over every valid control of the run and of the runs it continues.
    `checks`: {age_s: (warm, total)} or a list of observed.json's checks ({age_s, warm, total}), merged over the
    chain; late and invalid checks are already left out.

    Returns a dict with exactly these keys:
      counts               bool: the run gives a value
      all_warm_through_s   int or None: the safe value; 0 is a value; None exactly when `counts` is False
      first_miss_s         int or None: the age of the first miss; 0 = a control; None = no miss
      tested_from_s        int or None: the youngest age with an on-time check
      why_not              one of WHY_NOT, or None when the run counts
      thin_ages_s          list of int: ages above the value, below the first miss, with fewer than `min_samples`
                           on-time checks, all warm
      unchecked_between_s  [value, next age checked] or None: the next age checked after the value is more than
                           `sparse_ratio` times the value
    """
    ages = by_age(checks)
    order = sorted(ages)
    out = {"counts": True, "all_warm_through_s": None, "first_miss_s": None,
           "tested_from_s": order[0] if order else None, "why_not": None, "thin_ages_s": [],
           "unchecked_between_s": None}
    if control_missed(control, control_rule):  # K2: the control is the first step of the walk
        return {**out, "all_warm_through_s": 0, "first_miss_s": 0}
    if not order:  # K4
        return {**out, "counts": False, "why_not": "no_timed_check"}
    value, thin = None, []
    for age in order:
        warm, total = ages[age]
        if warm < total:  # S2: one cold check is a miss
            out["first_miss_s"] = age
            break
        if total < min_samples:  # S3: thin, passed over
            thin.append(age)
        else:  # S1: holds; the thin ages before it are covered
            value, thin = age, []
    if value is None:
        if thin:  # S4: held back, not 0
            return {**out, "counts": False, "why_not": "thin", "thin_ages_s": thin}
        return {**out, "all_warm_through_s": 0}  # the youngest age missed
    after = [a for a in order if a > value]
    jump = [value, after[0]] if after and after[0] > sparse_ratio * value else None
    return {**out, "all_warm_through_s": value, "thin_ages_s": thin, "unchecked_between_s": jump}


# The prompt size is part of the setting (the chief's decision of 2026-12-01, D3): the size decides on several
# backends, so a 2.9k run and a 24k run are two settings, never one replacing the other. Bands, by the whole prompt
# the provider counted at priming (`prompt_tokens`): [from, label). A run whose size is not known has no band.
SIZE_BANDS = ((0, "<6k"), (6000, "6k-16k"), (16000, "16k-48k"), (48000, "48k+"))


def size_band(prompt_tokens):
    """The size band of a run's whole prompt (SIZE_BANDS); None when the size is not known."""
    if type(prompt_tokens) is not int or prompt_tokens <= 0:
        return None
    return [label for low, label in SIZE_BANDS if prompt_tokens >= low][-1]


def setting_id(options, added_by_proxy=None, band=None):
    """The id of a request setting: the first 12 hex digits of the SHA-256 of
    json.dumps([options, added_by_proxy or {}], sort_keys=True, separators=(",", ":"), ensure_ascii=False),
    with the size band as a third element where it is known ([options, added_by_proxy or {}, band]).
    Two runs of one route, client and model are one published item exactly when their ids are equal."""
    parts = [options or {}, added_by_proxy or {}] + ([band] if band is not None else [])
    text = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def standing(runs, revive=REVIVE):
    """The run of one setting that gives its value. `runs`: the runs of one route, client, model and setting, each a
    dict with `id`, `started` and `counts`, and optionally `parity` (an arm of a side-by-side window) and `ages` (its
    ages with an on-time check). Returns the id of the newest run that counts; None when none counts. With `revive`
    False: the id of the newest run when it counts, else None.

    A side-by-side window gives a comparison, not a ladder (the chief's decision of 2026-12-01, D3): its arm never
    stands over a run of the same setting that counts, is no parity arm and checked more ages. There the newest such
    run stands."""
    newest_first = sorted(runs, key=lambda r: r["started"], reverse=True)
    if not revive:
        newest_first = newest_first[:1]
    pick = next((r for r in newest_first if r["counts"]), None)
    if pick is not None and pick.get("parity"):
        denser = [r for r in sorted(runs, key=lambda r: r["started"], reverse=True)
                  if r["counts"] and not r.get("parity") and (r.get("ages") or 0) > (pick.get("ages") or 0)]
        if denser:
            pick = denser[0]
    return pick["id"] if pick else None


def jumps(ages_s, sparse_ratio=SPARSE_RATIO):
    """The pairs of neighbouring planned ages (a, b), a < b, with b more than `sparse_ratio` times a. [] for a dense
    plan. The first age is where the run is tested from: nothing is asked of it."""
    order = sorted(set(ages_s))
    return [[a, b] for a, b in zip(order, order[1:]) if b > sparse_ratio * a]


def require_dense(ages_s, who="the run", sparse_ratio=SPARSE_RATIO):
    """Refuse a plan with a jump (SystemExit, naming each pair), as documented_ages.require_documented refuses one
    that misses a documented lifetime."""
    found = jumps(ages_s, sparse_ratio)
    if found:
        pairs = ", ".join(f"{DA.label(a)} to {DA.label(b)}" for a, b in found)
        raise SystemExit(f"{who}: its ages jump from {pairs}: no age may be more than {sparse_ratio:g} times the one "
                         "before it, or a value there says nothing about the ages between (harness/counting_rules.py, "
                         "docs/counting-rules.md U4)")


def dense_between(low, high, sparse_ratio=SPARSE_RATIO):
    """The ages a dense plan checks strictly between `low` and `high`: the standard ladder's, then doubling where the
    ladder has none, until no step is more than `sparse_ratio` times."""
    out = [a for a in LADDER_S if low < a < high]
    points = [low, *out, high]
    while True:
        gap = next(((a, b) for a, b in zip(points, points[1:]) if b > sparse_ratio * a), None)
        if not gap:
            return [a for a in points if low < a < high]
        points = sorted({*points, gap[0] * 2})


def unfinished(control, checks, documented_s=(), control_rule=CONTROL, min_samples=MIN_SAMPLES, sparse_ratio=SPARSE_RATIO):
    """The ages a run that counts, or is held back as thin, still needs a sample at, for a continuation to take:
    {age_s: samples missing}. Its thin ages (up to `min_samples` each), the ages a dense plan has between the value
    and the next age checked, and each documented lifetime it has not finished with
    (documented_ages.unchecked_documented_ages). {} for a run that ended at its control and for one with none of
    these."""
    got = read_run(control, checks, control_rule, min_samples, sparse_ratio)
    if got["first_miss_s"] == 0 or got["why_not"] == "no_timed_check":
        return {}
    ages = by_age(checks)
    need = {a: min_samples - ages[a][1] for a in got["thin_ages_s"]}
    if got["unchecked_between_s"]:
        for a in dense_between(*got["unchecked_between_s"], sparse_ratio=sparse_ratio):
            need[a] = max(need.get(a, 0), min_samples)
    for L in DA.unchecked_documented_ages(ages, list(documented_s)):
        need[L] = max(need.get(L, 0), min_samples)
    return dict(sorted(need.items()))
