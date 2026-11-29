#!/usr/bin/env python3
"""Cache parity: the rule that says whether two arms differ, and the verdict of a pair (docs/cache-parity.md, 4).

Pure functions, no file, no clock, no network. The run (harness/parity.py) and the builder of observed.json use the
same ones, so a published verdict is always the one its counts give.

    compare(rounds, planned=None)       two arms at one age, round by round: same, different, candidate, undecided,
                                        not told apart
    falls_short(checks, expected_s)     the reference misses inside the lifetime it should have
    verdict(pair)                       same, ours, backend or open, from a pair's rounds

**The rounds.** A round primes one sample per arm and checks them at the same age within seconds of each other. For
two arms X and R (the reference) only the rounds where both samples count are used, and of those only the
discordant ones: `b`, R warm and X cold; `c`, X warm and R cold. A burst that makes both cold costs nothing.

**Different**: the exact two-sided sign test on `b` against `c` gives p <= 0.05 (the smallest splits 6-0, 8-1, 10-2,
12-3, 13-4), and the rounds come from at least two days, with the same direction on each day (each day's `b - c` has
the sign of the whole and is not 0). On one day it is a `candidate`.

**Same**: `b` and `c` each at most SAME_MAX[n] (0 of 12, 2 of 24, 7 of 48): the 97.5% upper bound of either one-way
rate is then under 30%, so a difference of 30 points or more is ruled out. Between the stages (rounds that did not
count leave 10 or 11 of 12) the same bound decides: the largest k whose exact (Clopper-Pearson) 97.5% upper bound
over n rounds is under 30%; at 12, 24 and 48 it gives the design's 0, 2 and 7.

**Rounds that count** (the chief, 2026-11-29): "same" needs at least 11 of every 12 planned rounds counted (11 of 12,
22 of 24, 44 of 48: `min_counted`). With fewer, the comparison is `undecided` and says it is short of counted rounds
(`short_of_counted`): the window adds rounds up to the next stage (harness/parity.py) instead of ending undecided. At
12 the bound alone already refuses "same" over 10 rounds; the explicit floor holds the later stages to the same share.

**The stages**: 12 rounds, then 24 (another day), then 48 (two more windows). Anything not decided once 48 rounds
were planned is `not told apart`, published with b, c and n; never "same". That includes a `candidate` (section
4.1: "anything else at 48 rounds"): a split the sign test calls different, seen on one day only or not in the same
direction on every day, is not confirmed, and at the last stage nothing is left to confirm it.

**Falls short**: at an age inside the expected lifetime (strictly below it), the reference missed at least 2 of 12,
3 of 24 or 5 of 48 of its counted checks; a cache that holds 97 times in 100 does that by chance in 4.9%, 3.4% and
1.4% of runs.
"""
import math

STAGES = (12, 24, 48)
ALPHA = 0.05               # the sign test, two-sided
SAME_BOUND = 0.30          # a one-way rate this large or larger is ruled out by "same"
SAME_CONFIDENCE = 0.975    # the one-sided upper bound used for it
SHORT_MISSES = {12: 2, 24: 3, 48: 5}   # falls short: this many misses of the stage's checks, or more
COUNTED_SHARE = (11, 12)                # "same" needs at least 11 of every 12 planned rounds counted

SAME = "same"
DIFFERENT = "different"
CANDIDATE = "candidate"          # different on one day only: the second day decides
UNDECIDED = "undecided"          # more rounds are owed by the stages
NOT_TOLD_APART = "not told apart"

VERDICTS = ("same", "ours", "backend", "open")


# --- exact binomial arithmetic --------------------------------------------------------------------------------------

def binom_pmf(k, n, p):
    if k < 0 or k > n:
        return 0.0
    if p in (0.0, 1.0):
        return 1.0 if (p == 0.0 and k == 0) or (p == 1.0 and k == n) else 0.0
    return math.comb(n, k) * p ** k * (1 - p) ** (n - k)


def binom_cdf(k, n, p):
    return sum(binom_pmf(i, n, p) for i in range(0, min(k, n) + 1))


def sign_test_p(b, c):
    """The exact two-sided sign test of b against c (ties left out): 2 * P(X <= min(b, c)), X ~ Bin(b + c, 1/2)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def upper_bound(k, n, confidence=SAME_CONFIDENCE):
    """The exact (Clopper-Pearson) one-sided upper confidence bound of a rate seen k times in n."""
    if n <= 0:
        return 1.0
    if k >= n:
        return 1.0
    lo, hi = k / n, 1.0
    for _ in range(100):  # bisection on P(X <= k | p) = 1 - confidence
        mid = (lo + hi) / 2
        if binom_cdf(k, n, mid) > 1 - confidence:
            lo = mid
        else:
            hi = mid
    return hi


def same_max(n):
    """The most rounds each way that still say "same" over n rounds: 0 of 12, 2 of 24, 7 of 48. -1: none can."""
    k = -1
    while k + 1 <= n and upper_bound(k + 1, n) < SAME_BOUND:
        k += 1
    return k


def min_counted(planned):
    """The counted rounds "same" needs: 11 of 12, 22 of 24, 44 of 48 (11 of every 12 planned, rounded up)."""
    return -(-planned * COUNTED_SHARE[0] // COUNTED_SHARE[1])


def is_different(b, c):
    return sign_test_p(b, c) <= ALPHA


def stage_of(planned):
    """The stage a number of planned rounds has reached: 12, 24 or 48 (None below 12)."""
    reached = [s for s in STAGES if planned >= s]
    return reached[-1] if reached else None


# --- one comparison -------------------------------------------------------------------------------------------------

def _pair_of(r):
    """(reference warm, arm warm, day) of one round, from {"ref": bool, "arm": bool, "day": "..."}; None when either
    sample did not count (warm None)."""
    ref, arm = r.get("ref"), r.get("arm")
    if ref is None or arm is None:
        return None
    return bool(ref), bool(arm), r.get("day")


def compare(rounds, planned=None):
    """Two arms at one age. `rounds`: [{"ref": warm or None, "arm": warm or None, "day": "YYYY-MM-DD"}], one per
    round; None where that sample did not count. `planned`: the rounds the stages planned so far (default: as many as
    given); `not told apart` once 48 were planned. Returns {result, n, b, c, p, days, by_day, same_max, stage}."""
    used = [x for x in (_pair_of(r) for r in rounds) if x]
    n = len(used)
    b = sum(1 for ref, arm, _ in used if ref and not arm)
    c = sum(1 for ref, arm, _ in used if arm and not ref)
    by_day = {}
    for ref, arm, day in used:
        d = by_day.setdefault(day, {"b": 0, "c": 0, "n": 0})
        d["n"] += 1
        d["b"] += 1 if ref and not arm else 0
        d["c"] += 1 if arm and not ref else 0
    planned = len(rounds) if planned is None else planned
    p = sign_test_p(b, c)
    k = same_max(n)
    out = {"n": n, "b": b, "c": c, "p": round(p, 6), "days": sorted(d for d in by_day if d), "by_day": by_day,
           "same_max": k, "stage": stage_of(planned), "planned": planned}
    if n and p <= ALPHA:
        sign = 1 if b > c else -1
        steady = all((d["b"] - d["c"]) * sign > 0 for d in by_day.values())
        out["direction"] = "reference warmer" if sign > 0 else "arm warmer"
        if len(out["days"]) >= 2 and steady:
            out["result"] = DIFFERENT
        elif planned >= STAGES[-1]:
            # the last stage: a difference not confirmed (one day, or not the same direction every day) never will be
            out["result"] = NOT_TOLD_APART
            out["unconfirmed"] = "one day only" if len(out["days"]) < 2 else "not the same direction every day"
        else:
            out["result"] = CANDIDATE
    elif n and k >= 0 and b <= k and c <= k and n >= min_counted(planned):
        out["result"] = SAME
    elif n < min_counted(planned) and planned < STAGES[-1]:
        out["result"] = UNDECIDED
    elif planned >= STAGES[-1]:
        out["result"] = NOT_TOLD_APART
    else:
        out["result"] = UNDECIDED
    out["min_counted"] = min_counted(planned)
    out["short_of_counted"] = n < out["min_counted"]
    if out["result"] in (UNDECIDED, CANDIDATE):
        nxt = [s for s in STAGES if s > planned]
        out["next_stage"] = nxt[0] if nxt else None
    return out


def arm_result(by_age):
    """One arm against the reference over its ages ({age_s: compare(...)}): different when any age is, same when every
    age is, else the weakest open state (candidate, undecided, not told apart)."""
    results = [r["result"] for r in by_age.values()]
    if not results:
        return UNDECIDED
    if DIFFERENT in results:
        return DIFFERENT
    if all(r == SAME for r in results):
        return SAME
    for r in (CANDIDATE, UNDECIDED, NOT_TOLD_APART):
        if r in results:
            return r
    return UNDECIDED


# --- short of the documented lifetime -------------------------------------------------------------------------------

def short_misses(planned):
    """How many misses of a stage's checks make "falls short": 2 of 12, 3 of 24, 5 of 48 (the stage's)."""
    st = stage_of(planned) or STAGES[0]
    return SHORT_MISSES[st]


def falls_short(checks, expected_s, planned=None):
    """Whether the reference arm misses inside the lifetime it should have. `checks`: [{"age_s", "warm"}] of its
    counted checks (a warm None did not count and is left out). `expected_s`: the expected lifetime in seconds (the
    documented one, or the counted direct run's safe value); None: no expected lifetime, the rule does not apply
    (returns None). `planned`: the rounds planned per age (default: the counted checks of that age).
    Returns {"short": bool, "ages": {age_s: {"missed", "total", "limit", "short"}}} or None."""
    if not expected_s:
        return None
    ages = {}
    for ch in checks:
        if ch.get("warm") is None or ch["age_s"] >= expected_s:
            continue
        a = ages.setdefault(ch["age_s"], {"missed": 0, "total": 0})
        a["total"] += 1
        a["missed"] += 0 if ch["warm"] else 1
    for age, a in ages.items():
        a["limit"] = short_misses(planned if planned is not None else a["total"])
        a["short"] = a["missed"] >= a["limit"]
    return {"short": any(a["short"] for a in ages.values()), "ages": ages}


def chance_short(planned, hold=0.97):
    """The chance that a cache that holds `hold` of the time still falls short by chance at a stage."""
    n = stage_of(planned)
    k = SHORT_MISSES[n]
    return 1 - binom_cdf(k - 1, n, 1 - hold)


# --- the pair -------------------------------------------------------------------------------------------------------

def rounds_of(pair, arm, age_s):
    """The rounds of one arm against the reference at one age, from a pair's rounds."""
    ref = pair["reference"]
    out = []
    for r in pair.get("rounds", []):
        if r.get("age_s") != age_s:
            continue
        w = r.get("warm") or {}
        if ref not in w and arm not in w:
            continue
        out.append({"ref": w.get(ref), "arm": w.get(arm), "day": r.get("day")})
    return out


def verdict(pair):
    """The verdict of a pair at one size (docs/cache-parity.md, 4.3).

    pair = {
      "reference": "own",                                  # the arm every other is compared with
      "arms": {"own": {"kind": "reference"}, "gw": {"kind": "ours"},
               "x-noimg": {"kind": "explaining", "of": "gw", "field": "tools[image_generation]", "where": "provimux"}},
      "observable": {"own": True, "gw": True},             # the control (absent: True)
      "expected_s": 1800 or None,                          # the lifetime the reference should have
      "planned": 12,                                       # rounds planned per age so far (12, 24, 48)
      "rounds": [{"day": "2026-12-03", "age_s": 300, "warm": {"own": True, "gw": False, ...}}, ...],
    }
    A warm value None (or a missing arm) is a sample that did not count.

    same:    every arm of ours is same as the reference, and the reference does not fall short.
    backend: every arm of ours is same as the reference, and the reference falls short of expected_s.
    ours:    an arm of ours is different (two days), and an explaining arm of it that changes one field is same as
             the reference: the cause is that field.
    open:    anything else (a different with no explaining arm, not told apart, more rounds owed, no observable cache
             in the reference)."""
    ref = pair["reference"]
    arms = pair.get("arms", {})
    observable = pair.get("observable", {})
    planned = pair.get("planned")
    ages = sorted({r["age_s"] for r in pair.get("rounds", [])})
    out = {"reference": ref, "arms": {}, "falls_short": None, "cause": None, "why": None}

    def against(arm):
        by_age = {a: compare(rounds_of(pair, arm, a), planned) for a in ages}
        return {"ages": by_age, "result": arm_result(by_age)}

    for arm, info in arms.items():
        if arm == ref:
            continue
        if observable.get(arm, True) is False:
            out["arms"][arm] = {"ages": {}, "result": "no observable cache"}
        else:
            out["arms"][arm] = against(arm)
    ref_checks = [{"age_s": r["age_s"], "warm": (r.get("warm") or {}).get(ref)} for r in pair.get("rounds", [])]
    out["falls_short"] = falls_short(ref_checks, pair.get("expected_s"), planned)
    if observable.get(ref, True) is False:
        out.update(verdict="open", why="no observable cache in the reference")
        return out
    ours = [a for a, i in arms.items() if i.get("kind") == "ours"]
    results = {a: out["arms"][a]["result"] for a in ours}
    if not ours:
        out.update(verdict="open", why="no arm of ours")
        return out
    different = [a for a in ours if results[a] == DIFFERENT]
    if different:
        for a in different:
            for x, info in arms.items():
                if info.get("kind") == "explaining" and info.get("of") == a and out["arms"].get(x, {}).get("result") == SAME:
                    out.update(verdict="ours", cause={"field": info.get("field"), "where": info.get("where"),
                                                      "shown_by": x, "arm": a})
                    return out
        out.update(verdict="open", why="different, and no explaining arm is same as the reference")
        return out
    if all(results[a] == SAME for a in ours):
        short = (out["falls_short"] or {}).get("short")
        out["verdict"] = "backend" if short else "same"
        return out
    out.update(verdict="open", why=", ".join(f"{a}: {results[a]}" for a in ours if results[a] != SAME))
    return out


# --- the design's table, computed exactly ---------------------------------------------------------------------------

def stage_outcomes(pb, pc):
    """What the staged rule does when each round, independently, has R warm and X cold with chance pb and X warm and R
    cold with chance pc (the two-day condition left out, as the design's table): {"same", "different",
    "not_told_apart", "rounds"} (shares, and the mean rounds used). Exact, by the distribution of (b, c)."""
    pn = 1 - pb - pc
    dist = {(0, 0): 1.0}
    done_rounds = 0
    res = {"same": 0.0, "different": 0.0, "not_told_apart": 0.0, "rounds": 0.0}
    for stage in STAGES:
        add = stage - done_rounds
        new = {}
        for (b, c), pr in dist.items():
            for db in range(add + 1):
                for dc in range(add - db + 1):
                    dn = add - db - dc
                    w = math.comb(add, db) * math.comb(add - db, dc) * pb ** db * pc ** dc * pn ** dn
                    if w:
                        new[(b + db, c + dc)] = new.get((b + db, c + dc), 0.0) + pr * w
        done_rounds = stage
        k = same_max(stage)
        dist = {}
        for (b, c), pr in new.items():
            if is_different(b, c):
                res["different"] += pr
                res["rounds"] += pr * stage
            elif b <= k and c <= k:
                res["same"] += pr
                res["rounds"] += pr * stage
            elif stage == STAGES[-1]:
                res["not_told_apart"] += pr
                res["rounds"] += pr * stage
            else:
                dist[(b, c)] = pr
    return res
