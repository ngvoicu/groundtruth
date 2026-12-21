"""Offline replay and fake-clock helpers for cache-parity windows (sends nothing)."""
import datetime as dt
import json
import re


class _At:
    """A clock that stands at one time (a replay sends nothing and waits for nothing)."""

    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t

    def sleep(self, s):
        pass


def _epoch(iso):
    return dt.datetime.fromisoformat(iso).timestamp()


def replay_window(raw_path, window_cls, rounds=None, default_rounds=12):
    """A window rebuilt from its `raw.jsonl`, its samples judged again by Window.judge from the answers each driver
    reported (the request rows), as the window wrote them: (the window, the outcomes as the window wrote them, by
    arm). Only the rounds below `rounds` (default: the window's planned rounds). Sends nothing."""
    with open(raw_path) as f:
        rows = [json.loads(x) for x in f if x.strip()]
    start = next(r for r in rows if r.get("kind") == "start")
    sizes = next(r for r in rows if r.get("kind") == "sizes")
    pair = {k: start.get(k) for k in ("route", "model", "lifetime", "effort", "arms", "reference", "ages_s",
                                      "documented_s", "expected", "size")}
    rounds = rounds or start.get("rounds") or default_rounds
    w = window_cls(pair, {a: None for a in pair["arms"]}, lambda rec: None, clock=_At(_epoch(start["t"])),
                   rounds=rounds, tag=start.get("tag"), say=lambda *a: None, extend=False)
    w.planned = rounds
    w.baseline = dict(sizes["baselines"])
    w.sizes = {k: v for k, v in sizes.items() if k != "kind"}
    reqs = {}
    for r in rows:
        if r.get("kind") != "request":
            continue
        sid = r["sample"]
        reqs.setdefault(sid, []).append(r)
        s = w.sent.setdefault(sid, {"arm": r["arm"], "role_hint": "baseline" if r["role"] == "baseline" else
                                    "control" if re.search(r"-c-\d+$", sid) else None, "requests": 0,
                                    "expected": {"prime": 0, "check": 0}})
        if r["role"] != "keep-warm" and r.get("calls"):
            s["requests"] += r["calls"]
            s["expected"]["check" if r["role"] in ("check", "control") else "prime"] += 1
        w.requests_by_arm[r["arm"]] = w.requests_by_arm.get(r["arm"], 0) + (r.get("calls") or 0)
    before = {}
    for r in rows:
        if r.get("kind") != "sample" or r["round"] >= rounds:
            continue
        rec = dict(r)
        w.samples[rec["sample"]] = rec
        o = before.setdefault(rec["arm"], {})
        o[rec["outcome"]] = o.get(rec["outcome"], 0) + 1
        if rec["outcome"] not in ("counted", "not counted"):
            continue
        mine = reqs.get(rec["sample"], [])
        pr = next((x for x in mine if x["role"] == "prime"), None)
        cr = next((x for x in mine if x["role"] == "check"), None)
        if not pr or not cr:
            continue
        pr = dict(pr, t0=_epoch(pr["t"]))
        cr = dict(cr, t0=_epoch(cr["t"]))
        if rec["arm"].startswith("session"):
            cr["keep_warm"] = [x for x in mine if x["role"] == "keep-warm"]
        w.judge(rec, pr, cr, cr["t0"])
    return w, before


def replay(raw_path, logs, window_cls, rounds=None, pairs=(("session", "gw"),), default_rounds=12):
    """A window's records judged again, with what the runner reads today: its `raw.jsonl` (replay_window) and the
    scratch gateway's request logs (`logs`, private; read in memory, never copied), which name the account of a
    gateway arm's answer that reached the window unnamed (Window.name_accounts); then the comparisons made again: each
    arm against the reference, and `pairs` ([(arm, reference)], keyed `arm~reference|size|age`). Sends nothing.
    Returns {"rounds", "named", "before": the outcomes by arm as the window wrote them, "outcomes": as judged again,
    "comparisons", "broken", "upstream": the rows' summary}: counts only, no id."""
    import parity_upstream as U
    w, before = replay_window(raw_path, window_cls, rounds=rounds, default_rounds=default_rounds)
    up = U.window_rows(logs, w.sent)[0]
    named = w.name_accounts(up)
    outcomes = {}
    for rec in w.samples.values():
        o = outcomes.setdefault(rec["arm"], {})
        o[rec["outcome"]] = o.get(rec["outcome"], 0) + 1
    comparisons = dict(w.comparisons())
    comparisons.update(w.comparisons(pairs=list(pairs), rounds=w.planned))
    return {"rounds": w.planned, "named": named, "before": before, "outcomes": outcomes, "comparisons": comparisons,
            "broken": w.broken_arms() or None, "upstream": U.summary(up)}
