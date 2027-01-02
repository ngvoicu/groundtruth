#!/usr/bin/env python3
"""The working-day benchmark: one scripted day on one route and model, its arms side by side on one clock
(docs/benchmark/working-day.md).

    python3 harness/workday.py --scenario working-day-1.0 --route openai-api --model gpt-6.2-astra --dry-run
    python3 harness/workday.py --scenario working-day-1.0 --route openai-api --model gpt-6.2-astra --go --ceiling-usd 45
    python3 harness/workday.py --scenario working-day-smoke-1.0 --route openai-api --model gpt-6-luna \
        --start now --go --ceiling-usd 5                                 # the runner's smoke day
    python3 harness/workday.py --scenario working-day-1.0 --route claude-subscription --model claude-opus-5-5 \
        --go --reserve 80 --account-free "the owner, 2026-12-09"         # a subscription: A, K and KP
    python3 harness/workday.py --scenario working-day-1.0 --route codex-subscription --model gpt-6.2-sol \
        --pilot --dry-run                                                 # the pilot: arm C, the first work block
    python3 harness/workday.py report results/workday/<run>             # run.json again from the raw files; sends nothing
    python3 harness/workday.py publish <run id or work folder>          # a finished day's public files and report again
    python3 harness/workday.py validate <run folder or workday.json>
    python3 harness/workday.py gateway-down <run id or work folder>     # after a crash

What a run does, in order (the design's section 3):
1. The guards, before anything is sent (`guards`): the day rule (harness/day.py), one run per account per day and two
   per machine, the Team vs Solo lock, the login's lock and the meter on a subscription, the ports, released packages
   only, one level and one settings file per arm, the isolation, the credential, the ceiling.
2. The price snapshot from providers.dev and the dry run's price. `--dry-run` ends here, having sent nothing.
3. The arms (harness/workday_arms.py): Pi and Provimux at their pins in the run's work folder, each arm its own home,
   clone, packages and settings; the scratch gateway for the arm that goes through Provimux, down at the end, always.
4. The day (`run_day`): every arm gets every step at its time, or as soon as its previous step has settled if that is
   later; after a compaction of its main session an arm gets the scenario's after-compaction questions at its next
   step; nothing is sent from the scenario's end or from 20:30. An arm's settings file is hashed before its first
   request and checked at every break and at the end.
5. The public raw files into results/workday/<run>/ (a smoke scenario's into results/workday-smoke/): manifest.json
   (docs/benchmark/schema/workday-manifest.schema.json), prices.json and each arm's steps, recorder, events, settings
   and extension log, each made first in <work>/public through the public filter (no home folder path, no plan's
   quota); the secret scan over that, its secrets from the run's own credential files only, and only when it is clean
   the copy into results/ (a finding stops the copy, named privately in <client-home>/workday/<run>/); then the
   report (harness/workday_report.py), which builds run.json.
   manifest.json is written into the results folder before the first request, and completed after the last.

A plan's meter readings are never published, not even as an empty field (the owner, 2026-12-02): on a subscription the
runner reads the meter as a guard and keeps the readings in <client-home>/workday/<run>/meter.jsonl (mode 600,
private_dir), never in the repository, and never prints them: what it prints and logs is in words (under the reserve,
at it, not read). The guard (`DayMeter`): a fresh reading before the first request, at every break and after the
last, and every reading the clients' own answers carry in between; the run stops when a reading reaches --reserve.
The Codex plan's meter is read fresh from its usage endpoint (harness/parity.py's codex_usage, not a model request);
the Claude plan's has no such endpoint for the setup token (it lacks the user:profile scope), so its readings are
the ones its answers carry: Claude Code's rate_limit_event and the anthropic-ratelimit-unified-7d-utilization header
that Pi's recorder sees, and before the first request the newest saved reading of the plan's current week.

The pilot (`--pilot`, section 2): arm C alone through the scenario's first work block, the meter read before and
after; its rate, kept in <client-home>/workday/pilots.jsonl, sizes the day, and a Codex plan's day starts only when the
pilot projects it to end under the reserve, or when the owner accepts a day without a pilot (`--skip-pilot`: no
projection, the reserve alone stops it). Its raw files stay in the work folder: a pilot is not a run.

The work folder (homes, clones, sessions, the gateway) is outside the home folder, under /tmp, so that no path of a
child names the user. Session files stay there and are never copied into the repository.
"""
import argparse
import datetime as dt  # noqa: F401
try:
    import fcntl
except ImportError:
    fcntl = None
import functools
import glob
import hashlib  # noqa: F401
import inspect  # noqa: F401
import json
import math  # noqa: F401
import os
import shutil
import signal
import subprocess
import sys
import threading  # noqa: F401  (the tests reach it here)
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import day as D  # noqa: E402
import parity as P  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_day as _day  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_schema as WS  # noqa: E402,F401  (as the others marked F401: a name of this module)
from workday_day import (DayMeter, METER_EVERY_S, SPEND_EVERY_S, _accepts_kw, arm_files_stat,  # noqa: E402
                         critical_alert, iso, own_tokens, priced_spend, say)
from workday_guards import (CEILING_HEADROOM, CLIENT_LEVEL, KEEP_WARM_NOT_YET, KEY_ROUTES, LATE_START_S,  # noqa: E402
                            OWN_CLIENT_STATE, PI_LEVEL_S, PI_WARMER_TTL_S, PLAN_DIR, RESULTS, SUBSCRIPTION_ROUTES,
                            _UNSET, _positive_s, arm_instances, arm_level, ceiling_arg, ceiling_problem, default_arms,
                            first_block, guard_arms, guard_ceiling, guard_credential, guard_day_rule, guard_isolation,
                            guard_levels, guard_lifetimes, guard_pins, guard_ports, guard_subscription, guard_tvs, hm,
                            is_smoke, keep_warm_minutes, keep_warm_refusal, load_scenario, meter_limits, own_words,
                            pi_cache_warming_mode, pi_warmer_ttl_s, print_plan, private_dir, private_write_row,
                            profile_of, read_rows, recommended_ceiling, ref_tokens, route_kind, saved_reading,
                            scenario_path, scenario_problems, schedule, write_lifetime)

MACHINE_RUNS_PER_DAY = 2          # two runs a day at most on this machine, on different accounts (section 3.3)
SMOKE_RESULTS = os.path.join(ROOT, "results", "workday-smoke")
WORK_ROOT = "/tmp/groundtruth-workday"
SIDE_MODEL = {                    # the side model by default: the provider's next cheaper current model (section 2)
    "gpt-6.2-astra": "gpt-6.2-sol", "gpt-6.2-sol": "gpt-6-luna", "gpt-6.1-terra": "gpt-6-luna",
    "gpt-6-luna": "gpt-6-luna", "claude-fable-5-2": "claude-sonnet-5-5", "claude-opus-5-6": "claude-sonnet-5-6",
    "claude-opus-5-5": "claude-sonnet-5-5", "claude-sonnet-5-6": "claude-haiku-5-5",
    "claude-sonnet-5-5": "claude-haiku-5-5", "claude-haiku-5-5": "claude-haiku-5-5"}


def results_folder(scenario):
    return SMOKE_RESULTS if is_smoke(scenario) else RESULTS


# --- the guards (section 3.3): the run's claim on its day ---------------------------------------------------------

def ledger_path(g):
    return os.path.join(g, "workday", "runs.jsonl")


def ledger(g):
    try:
        return [json.loads(x) for x in open(ledger_path(g)) if x.strip()]
    except (OSError, ValueError):
        return []


def guard_account_day(route, date, g, results=(RESULTS,)):
    """One working-day run per account per day; and the account has no parity window that day."""
    if not g:
        return ("account's day", False, "GROUNDTRUTH_CLIENT_HOME is not set: the account's runs cannot be read")
    mine = [r for r in ledger(g) if r.get("date") == date and r.get("route") == route]
    if mine:
        return ("account's day", False, f"{route} has a working-day run on {date} already ({mine[0].get('run')})")
    for root in results:
        if os.path.isdir(root) and any(n.startswith(f"{date}-{route}-") for n in os.listdir(root)):
            return ("account's day", False, f"{route} has a working-day run on {date} in {os.path.relpath(root, ROOT)}")
    pdir = os.path.join(g, "parity")
    if os.path.isdir(pdir) and any(n.startswith(date + "T") and f"-{route}-" in n for n in os.listdir(pdir)):
        return ("account's day", False, f"{route} has a parity window on {date}")
    return ("account's day", True, f"no other working-day run or parity window of {route} on {date} so far")


def guard_machine_day(route, date, g):
    """Two working-day runs a day at most on this machine, on different accounts."""
    if not g:
        return ("machine's day", False, "GROUNDTRUTH_CLIENT_HOME is not set")
    today = [r for r in ledger(g) if r.get("date") == date]
    if len(today) >= MACHINE_RUNS_PER_DAY:
        return ("machine's day", False, f"{len(today)} working-day runs on this machine on {date} already")
    return ("machine's day", True, f"{len(today)} other working-day run(s) on this machine on {date}")


def claim(g, row, *, check_guards=False, results=(RESULTS,)):
    """The run's line in <client-home>/workday/runs.jsonl (mode 600), appended under an exclusive flock on
    runs.jsonl.lock so concurrent invocations cannot double-claim the same day."""
    if fcntl is None:
        P.ports.require_mac("workday")
        raise SystemExit("workday: refused: file locking requires POSIX fcntl")
    path = ledger_path(g)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    lock_path = path + ".lock"
    lfd = os.open(lock_path, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(lfd, "a") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            if check_guards:
                ok, why = guard_account_day(row["route"], row["date"], g, results=results)[1:]
                if not ok:
                    raise SystemExit(f"--go: refused, nothing sent: {why}")
                ok, why = guard_machine_day(row["route"], row["date"], g)[1:]
                if not ok:
                    raise SystemExit(f"--go: refused, nothing sent: {why}")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps(row) + "\n")
                f.flush()
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


# --- the price: the reference run replayed (section 3.4) ----------------------------------------------------------

def reference_of(scenario):
    """The reference run (find_reference) as the replay reads it, or None."""
    d = find_reference(scenario)
    return WP.read_reference(d) if d else None


def project_points(pilot, scenario, arms, reference=None):
    """What the day would move the meter by, from the pilot's rate (points per input token, C's own tokens) and the
    reference run's input tokens per arm (arm C as the reference's A, scaled by how much more or less arm C sent in
    the pilot's block than A did in the same block). None without a pilot or a reference."""
    ref = reference if reference is not None else reference_of(scenario)
    if not pilot or not ref:
        return None
    block = {st["id"] for st in first_block(scenario)}
    a_block = ref_tokens(ref, "A", block)
    if not a_block or not pilot["tokens"]:
        return None
    rate = pilot["points"] / float(pilot["tokens"])
    scale = pilot["tokens"] / float(a_block)
    day = 0.0
    for a in arms:
        base = a.split(".")[0]
        day += ref_tokens(ref, "A") * scale if base == "C" else ref_tokens(ref, base if base in ref["arms"] else "A")
    return day * rate


def guard_meter(route, reserve, g, scenario, arms, model, now, pilot_mode=False, skip_pilot=False):
    """The plan's meter before the day, in words (no reading is printed): the newest saved reading of the current
    period under --reserve; on the Codex plan, a pilot of the model whose projection keeps the day under the reserve
    (the pilot itself needs none; --skip-pilot waives it, the reserve alone guards the day). --go reads the meter
    fresh again before the first request (DayMeter.start)."""
    if route_kind(route) == "key":
        return ("meter", True, "a key: no plan's meter")
    if reserve is None:
        return ("meter", False, "no --reserve")
    saved = saved_reading(g, route, now)
    if saved and saved[0] >= reserve:
        return ("meter", False, f"the newest saved reading ({D.local(saved[1]):%Y-%m-%d %H:%M}) is at or above the "
                                "reserve")
    words = (f"the newest saved reading ({D.local(saved[1]):%Y-%m-%d %H:%M}) is under the reserve" if saved
             else "no saved reading of the current period")
    src = ("read fresh from the plan's usage endpoint before the first request, at every break and after the last"
           if route == "codex-subscription" else
           "read from the answers (Claude Code's rate_limit_event, the 7-day header Pi's recorder sees); no endpoint "
           "answers the setup token, so the first fresh reading is the first answer's")
    words += f"; {src}; readings private, in <client-home>/workday/<run>/meter.jsonl"
    if pilot_mode or route != "codex-subscription":
        return ("meter", True, words)
    if skip_pilot:
        return ("meter", True, words + "; the pilot was skipped by --skip-pilot: no projection sizes the day, the "
                                       "reserve alone stops it")
    pilot = latest_pilot(g, route, model)
    if not pilot:
        return ("meter", False, words + "; no pilot of this model yet: the day is sized by a pilot first (--pilot)")
    projected = project_points(pilot, scenario, arms)
    if projected is None:
        return ("meter", False, words + f"; the pilot of {pilot.get('date')} cannot be projected (no reference run)")
    if saved and saved[0] + projected >= reserve:
        return ("meter", False, words + f"; the pilot of {pilot.get('date')} projects the day past the reserve")
    return ("meter", True, words + f"; the pilot of {pilot.get('date')} projects the day to end under the reserve"
            + ("" if saved else " from the fresh reading, checked again by --go"))


def guards(args, scenario, plan):
    """Every guard's answer, as (name, ok, words). A run starts only when all are ok; the dry run prints them all."""
    go = bool(getattr(args, "go", False))
    sched = plan["schedule"]
    date = sched["date"] if isinstance(sched, dict) else D.local(plan["now"]).date().isoformat()
    g = plan["client_home"]
    return [
        guard_day_rule(sched, plan["now"], go),
        guard_account_day(args.route, date, g),
        guard_machine_day(args.route, date, g),
        guard_tvs(P.tvs_lock_path()),
        guard_subscription(args.route, getattr(args, "reserve", None), getattr(args, "account_free", None), g,
                           plan["now"]),
        guard_meter(args.route, getattr(args, "reserve", None), g, scenario, plan["arms"], args.model, plan["now"],
                    pilot_mode=bool(getattr(args, "pilot", False)),
                    skip_pilot=bool(getattr(args, "skip_pilot", False))),
        guard_ports(plan["port"]),
        guard_pins(plan["pins"]),
        guard_levels(scenario, plan["arms"], plan["pins"]),
        guard_isolation(plan["workdir"]),
        guard_arms(plan["arms"], plan["not_run"], args.route),
        guard_credential(args.route, g),
        guard_ceiling(args.route, getattr(args, "ceiling_usd", None), plan["estimate"], go,
                      prices=plan.get("prices"), prices_error=plan.get("prices_error")),
        guard_lifetimes(plan, scenario, args.route),
    ]


def find_reference(scenario, results_root=RESULTS):
    """The reference run (section 3.4): the newest benchmark run of the scenario's major that counts, from its
    run.json; a smoke scenario takes its day's. Calibration runs are skipped so later dry runs still replay a real
    day. None where there is none."""
    major = scenario["version"].split(".")[0]
    base = scenario["id"][:-len("-smoke")] if is_smoke(scenario) else scenario["id"]
    best = None
    for rid in sorted(os.listdir(results_root)) if os.path.isdir(results_root) else []:
        path = os.path.join(results_root, rid, "run.json")
        if not os.path.exists(path):
            continue
        with open(path) as f:
            run = json.load(f)
        sc = run.get("scenario") or {}
        if (sc.get("id") == base and str(sc.get("version", "")).split(".")[0] == major
                and run.get("counts") and run.get("kind") == "benchmark"):
            if best is None or (run["date"], rid) > best[0]:
                best = ((run["date"], rid), os.path.join(results_root, rid))
    return best and best[1]


def replay_arms(scenario, arms, route, entries, reference_arms):
    """What the replay needs of each arm: the reference arm it replays (an arm the reference lacks, the baseline,
    marked), the lifetime its requests write per role, its keep-warm window, and Pi's built-in warmer parameters."""
    out = []
    for a in arms:
        p = profile_of(scenario, a)
        base = a.split(".")[0]
        level = arm_level(p, route)
        as_, marked = base, None
        if base not in reference_arms:
            as_ = next(x["id"] for x in scenario["arms"] if x.get("baseline"))
            marked = f"priced as arm {as_} of the reference, with the {level} level its client asks for"
        out.append({"id": a, "as": as_, "marked": marked, "level": level,
                    "write_lifetime_s": {r: write_lifetime(e, level) for r, e in entries.items()},
                    "keep_warm_minutes": keep_warm_minutes(p),
                    "pi_cache_warming": pi_cache_warming_mode(p),
                    "pi_warmer_ttl_s": {r: pi_warmer_ttl_s(p, e, level) for r, e in entries.items()}})
    return out


def estimate(scenario, prices, models, arms, route="openai-api", start_ts=None, reference=None):
    """The dry run's price per arm and in all (section 3.4): the reference run's requests replayed per request at the
    target's prices and lifetimes (workday_price.replay), an expected and a ceiling. A scenario other than the
    reference's (a smoke day) replays the reference's rows of its own steps, moved to its own times. None where there
    is no reference run or no prices; a price the rules leave unknown is said in `refused`."""
    ref_dir = reference if reference is not None else find_reference(scenario)
    if ref_dir is None or not prices:
        return None
    ref = WP.read_reference(ref_dir) if isinstance(ref_dir, str) else ref_dir
    by_model = {e["ref"].split("/", 1)[1]: e for e in prices["entries"]}
    entries = {r: by_model[models[r]] for r in ("main", "side")}
    start_ts = time.time() if start_ts is None else start_ts
    tz = (scenario.get("clock") or {}).get("timezone")
    end_min = (scenario.get("clock") or {}).get("end_min") or 0
    end_ts = start_ts + end_min * 60
    if tz:
        day_first, day_last = WP.day_bounds_of(start_ts, tz)
        seen_refs = set()
        for e in entries.values():
            if e["ref"] in seen_refs:
                continue
            seen_refs.add(e["ref"])
            why = WP.day_refusal(e, min(day_first, start_ts), max(day_last, end_ts))
            if why:
                return {"per_arm": {}, "expected": None, "ceiling": None, "recommended": None, "refused": why,
                        "method": None, "unknown": 0}
    rows_of = None
    if ref["scenario"]["id"] != scenario["id"] or scenario.get("_pilot"):     # a smoke day, or a pilot's block
        rows_of = lambda rows: WP.retime(rows, scenario["steps"], start_ts)  # noqa: E731
    plan = replay_arms(scenario, arms, route, entries, ref["arms"])
    try:
        res = WP.replay(ref, plan, entries, at=start_ts, rows_of=rows_of, end_at=end_ts)
    except WP.Refused as e:
        return {"per_arm": {}, "expected": None, "ceiling": None, "recommended": None, "refused": str(e),
                "method": None, "unknown": 0}
    per_arm = {}
    for x in plan:
        v = res[x["id"]]
        per_arm[x["id"]] = {"expected": round(v["expected"], 2), "ceiling": round(v["ceiling"], 2), "as": v["as"],
                            "marked": v["marked"], "level": x["level"], "lifetime_s": v["lifetime_s"],
                            "write_lifetime_s": v["write_lifetime_s"], "refreshes": v["refreshes"], "cold": v["cold"],
                            "unknown": v["unknown"]}
    ceiling = round(sum(v["ceiling"] for v in res.values()), 2)
    return {"per_arm": per_arm, "expected": round(sum(v["expected"] for v in res.values()), 2),
            "ceiling": ceiling, "recommended": recommended_ceiling(ceiling), "refused": None,
            "unknown": sum(v["unknown"] for v in res.values()),
            "method": f"run {ref['run']} replayed per request" + (", its rows of this scenario's steps" if rows_of else "")}


# --- the plan of a run ----------------------------------------------------------------------------------------------

def run_id(date, route, model, results_root):
    base = f"{date}-{route}-{model}"
    n, rid = 1, base
    while os.path.exists(os.path.join(results_root, rid)):
        n += 1
        rid = f"{base}-{n}"
    return rid


def make_plan(args, scenario, now=None, resolve=None, snap=None):
    """Everything the guards and the dry run need, read and resolved, nothing sent to a model: the schedule, the
    arms, the pins, the price snapshot and the estimate, the port, the work folder."""
    now = time.time() if now is None else now
    route_kind(args.route)
    pilot_mode = bool(getattr(args, "pilot", False))
    if pilot_mode:
        if args.arms and args.arms != "C":
            raise SystemExit("--pilot: arm C alone")
        arms, not_run = ["C"], []
    elif args.arms:
        arms, not_run = arm_instances(args.arms.split(",")), []
    else:
        arms, not_run = default_arms(scenario, args.route)
    for a in arms:
        profile_of(scenario, a)
    try:
        sched = schedule(scenario, args.start or scenario["clock"]["default_start"], now)
    except SystemExit as e:
        sched = str(e)
    models = {"main": args.model, "side": args.side_model or SIDE_MODEL.get(args.model, args.model)}
    try:
        wanted = dict(p.split("=", 1) for p in (args.pin or []))
        pins = (resolve or WA.resolve_pins)(scenario, sorted({a.split(".")[0] for a in arms}), args.route, wanted)
        for p in pins:     # instances of one arm share its pins
            p.used_by = sorted({i for i in arms if i.split(".")[0] in p.used_by})
    except SystemExit as e:
        pins = str(e)
    prices_error = None
    try:
        site_data = getattr(args, "site_data", None)
        if snap is not None:
            prices = snap(args.route, [models["main"], models["side"]])
        else:
            prices = WP.snapshot(args.route, [models["main"], models["side"]], site_data=site_data)
    except SystemExit as e:
        prices = None
        prices_error = str(e) or "providers.dev prices unavailable"
        say(f"prices: {e}")
    start_ts = sched["t0"] if isinstance(sched, dict) else now
    est = estimate(scenario, prices, models, arms, args.route, start_ts) if prices else None
    date = sched["date"] if isinstance(sched, dict) else D.local(now).date().isoformat()
    results = results_folder(scenario)
    rid = run_id(date, args.route, args.model, results)
    if pilot_mode:
        rid = f"{date}-{args.route}-{args.model}-pilot"
    port = None
    if any(profile_of(scenario, a).get("through") == "provimux" for a in arms):
        port = args.port if args.port is not None else P.free_port()
    g = args.client_home or P.client_home()
    return {"now": now, "arms": arms, "not_run": not_run, "schedule": sched, "models": models, "pins": pins,
            "prices": prices, "prices_error": prices_error, "estimate": est, "run_id": rid,
            "results": None if pilot_mode else os.path.join(results, rid),
            "workdir": os.path.join(args.workdir or WORK_ROOT, rid), "port": port, "client_home": g,
            "pilot": pilot_mode}


def pilot_scenario(scenario):
    """The pilot's day: the scenario's first work block (first_block) and nothing else; it ends where the first break
    would end. Arm C only. The scenario's hash and name are kept: the pilot names what it was cut from."""
    s = dict(scenario)
    block = first_block(scenario)
    ids = {st["id"] for st in block}
    s["steps"] = block
    s["breaks"] = []
    s["points"] = [p for p in scenario["points"] if p["after_step"] in ids]
    end = scenario["breaks"][0]["before_step"] if scenario["breaks"] else None
    end_min = next((st["at_min"] for st in scenario["steps"] if st["id"] == end), block[-1]["at_min"] + 5)
    s["clock"] = dict(scenario["clock"], last_step_min=block[-1]["at_min"], end_min=end_min)
    s["_pilot"] = True
    return s


def dry_run(args, scenario=None, plan=None, out=print):
    """Prints the schedule, the arms with their pins, the entries and rates read from providers.dev, the price
    (expected and ceiling, per arm and in all) and every guard's answer. Sends nothing to a model."""
    scenario = scenario or load_scenario(args.scenario)
    if getattr(args, "pilot", False) and not scenario.get("_pilot"):
        scenario = pilot_scenario(scenario)
    plan = plan or make_plan(args, scenario)
    checks = guards(args, scenario, plan)
    print_plan(args, scenario, plan, checks, out)
    out("")
    out("Nothing was sent to a model." + ("" if all(ok for _, ok, _ in checks) else
                                          " --go would refuse: " + ", ".join(n for n, ok, _ in checks if not ok)))
    return checks


def make_meter(route, reserve, private, g, clock=time.time, say=print, login=None, projected=None, fresh=None):
    """The run's DayMeter: on the Codex plan its fresh reader is the usage endpoint (with the login's access token);
    on the Claude plan it has none (its readings are the answers')."""
    if fresh is None and route == "codex-subscription" and login is not None:
        url = meter_limits(route).get("usage_url")
        if url:
            fresh = lambda: P.codex_usage(url, login)  # noqa: E731
    return DayMeter(route, reserve, private, fresh=fresh, clock=clock, say=say, projected=projected)


def pilots_path(g):
    return os.path.join(g, "workday", "pilots.jsonl")


def latest_pilot(g, route, model):
    """The newest pilot of the route and model with a rate (its meter moved and its tokens are known), or None."""
    rows = [r for r in read_rows(pilots_path(g)) if r.get("route") == route and r.get("model") == model
            and isinstance(r.get("points"), (int, float)) and r.get("tokens")] if g else []
    return rows[-1] if rows else None


def day_projection(args, g, scenario, arms):
    """What the pilot projects the day to move the Codex plan's meter by (DayMeter's `projected`); None on another
    route, for the pilot itself, and with --skip-pilot (the reserve alone guards the day)."""
    if args.route != "codex-subscription" or getattr(args, "pilot", False) or getattr(args, "skip_pilot", False):
        return None
    return project_points(latest_pilot(g, args.route, args.model), scenario, arms)


# --- the day (from run 1's day.py) --------------------------------------------------------------------------------

def alert_unexpected_exit(arm, name, detail, run_id=None, popen=None):
    return critical_alert(f"Workday Pi exited unexpectedly ({arm}/{name})",
                          f"[{arm}/{name}] Pi exited unexpectedly ({detail}). "
                          "No auto-restart — remaining steps on this session will fail.", run_id, popen)


def alert_keep_warm_refused(arm, step, why, run_id=None, popen=None):
    return critical_alert(f"Workday keep-warm refused ({arm})",
                          f"[{arm}] pi-cache-keeper refused keep-warm after {step}: {why}. "
                          "The arm goes on without its refreshes.", run_id, popen)


class Day(_day.Day):
    """The day (workday_day.Day), its spend priced by this module's `priced_spend`."""

    def price_arm(self, arm):
        return priced_spend(self.workdir, [arm], self.s, self.models, self.route, self.prices)


def run_day(args):
    """The day: the guards, the arms built, the scratch gateway up, the arms' threads on one clock, the stop at the
    end (or at the plan's reserve), the gateway down at the end, always. Writes the run's raw files and copies the
    public ones into the repository's results. Refuses a ceiling above --ceiling-usd on a key, and a subscription
    without --reserve and --account-free, or with the login's lock held, or whose meter is at the reserve before the
    first request. With --pilot: arm C alone, the first work block, nothing into the repository (pilot)."""
    os.environ.pop("GT_KEY", None)  # never inherit an ambient GT_KEY across parent state or helper children
    pilot_mode = bool(getattr(args, "pilot", False))
    scenario = load_scenario(args.scenario)
    if pilot_mode:
        scenario = pilot_scenario(scenario)
    plan = make_plan(args, scenario)
    checks = guards(args, scenario, plan)
    print_plan(args, scenario, plan, checks)
    refused = [f"{n}: {w}" for n, ok, w in checks if not ok]
    if refused:
        raise SystemExit("--go: refused, nothing sent: " + "; ".join(refused))
    g, wd, sched = plan["client_home"], plan["workdir"], plan["schedule"]
    sub = route_kind(args.route) == "subscription"
    night = P.NightLock(g, SUBSCRIPTION_ROUTES[args.route], time.time()).take(P.launcher_identity()) if sub else None
    gateway = meter = None
    records = {}
    claimed = False
    day_started = False
    log = os.path.join(wd, "day.log")
    def _sigterm_handler(_signum, _frame):
        raise SystemExit(143)
    prev_sigterm = None
    if threading.current_thread() is threading.main_thread():
        prev_sigterm = signal.signal(signal.SIGTERM, _sigterm_handler)
    try:
        os.makedirs(wd, mode=0o700)
        P.keep_awake()
        with open(os.path.join(wd, "prices.json"), "w") as f:
            json.dump(plan["prices"], f, indent=1)
        login = None
        if sub:
            import handoff as H
            H.refresh(args.route, g, ROOT)      # the client's own status in its state folder, as a parity window
            login = H.read_login(args.route, g)
            H.check_fresh(login, sched["end"])
            meter = make_meter(args.route, args.reserve, private_dir(g, plan["run_id"]), g,
                               say=lambda *a: say(*a, log=log), login=login,
                               projected=day_projection(args, g, scenario, plan["arms"]))
        say("installing the arms' clients and Provimux at their pins", log=log)
        tools = WA.install_tools(wd, plan["pins"])
        WA.install_recorder(wd)
        src = WA.prepare_source(wd, scenario["work"])
        credential = P.credential_env(args.route, g, login)
        for a in plan["arms"]:
            say(f"building arm {a}", log=log)
            records[a] = WA.build_arm(wd, a, profile_of(scenario, a), scenario, args.route, plan["pins"], tools, src, g,
                                      login, credential)
        if plan["port"] is not None:
            gateway = WA.scratch_gateway(wd, args.route, credential, tools["provimux"], plan["port"], login).up()
            say(f"KP's scratch Provimux up on {plan['port']}", log=log)
        if args.start == "now":
            sched = schedule(scenario, "now")
        ok, words = guard_day_rule(sched, time.time(), True)[1:]
        if not ok:
            raise SystemExit(f"--go: the arms were ready too late: {words}")
        envs = []
        for a in plan["arms"]:
            prof, ad = profile_of(scenario, a), os.path.join(wd, a)
            envs.append(WA.own_env(ad, args.route) if prof["client"] == "own" else
                        WA.arm_env(ad, prof, os.path.dirname(tools["pi"]), gateway))
        ok, words = guard_ports(plan["port"], envs)[1:]
        if not ok:
            raise SystemExit(f"--go: {words}")
        if meter is not None:
            why = meter.start(saved_reading(g, args.route, time.time()))
            if why:
                raise SystemExit(f"--go: refused, nothing sent: {why}")
        ceiling = args.ceiling_usd if route_kind(args.route) == "key" else None
        write_manifest(wd, manifest(scenario, plan, args, sched, records, wd))
        early = None
        if not pilot_mode:
            early = os.path.join(wd, "public-manifest")
            os.makedirs(early, exist_ok=True)
            WA.copy_text_public(os.path.join(wd, "manifest.json"), os.path.join(early, "manifest.json"))
            clean, _ = scan_or_hold(early, g, args.route, plan["run_id"])
            if not clean:
                raise SystemExit("--go: refused, nothing sent: the secret scan found something in manifest.json; "
                                 "named in <client-home>/workday/<run>/scan-findings.txt (private)")
        alerts = {}
        if sys.platform == "darwin" and getattr(args, "go", False):
            alerts = {"on_unexpected_exit": functools.partial(alert_unexpected_exit, run_id=plan["run_id"]),
                      "on_keep_warm_refused": functools.partial(alert_keep_warm_refused, run_id=plan["run_id"])}
        day = Day(scenario, sched, wd, plan["models"], args.route, tools, credential, gateway, records, meter=meter,
                  ceiling_usd=ceiling, prices=plan["prices"], private=private_dir(g, plan["run_id"]),
                  **alerts)
        # Claim the account's day only immediately before Day.run(), under runs.jsonl.lock, so any pre-flight
        # refusal (day rule, ports, meter, manifest scan) never burns the day's lock or publishes a 0-request folder.
        claim(g, {"date": sched["date"], "route": args.route, "run": plan["run_id"], "workdir": wd,
                  "scenario": scenario["_name"], "kind": "pilot" if pilot_mode else "run", "claimed": iso(time.time())},
              check_guards=True)
        claimed = True
        if not pilot_mode:
            os.makedirs(plan["results"], exist_ok=True)
            shutil.copy2(os.path.join(early, "manifest.json"), os.path.join(plan["results"], "manifest.json"))
        say(f"the day starts at {sched['start']}; manifest.json written", log=log)
        day_started = True
        day.run(plan["arms"], meter_limits(args.route).get("header"))
        if day.stop_reason:
            for a in plan["arms"]:
                records[a].setdefault("stopped", day.stop_public)
    finally:
        # first: no failure below may leave a credential behind
        left = [path for a in plan["arms"] for path in WA.remove_credential(os.path.join(wd, a))]
        if left:
            say(credentials_left(left, plan["run_id"]), log=log)
        if gateway:
            say(P.gateway_down(os.path.join(wd, "KP", "gw")), log=log)
        if meter is not None:
            meter.end()
        for a, r in records.items():
            if r.get("login_sha256"):
                say(f"[{a}] " + WA.login_back(os.path.join(wd, a), g, r["login_sha256"]), log=log)
        if night is not None:
            night.release()
        if records and isinstance(sched, dict):
            write_manifest(wd, manifest(scenario, plan, args, sched, records, wd))
        published = None
        if pilot_mode:
            if day_started:
                write_pilot(g, plan, args, scenario, meter, wd)
        elif day_started and claimed and records:
            published = publish(wd, plan, records, g, args.route)
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
    if published is False:
        raise SystemExit("the day is over, but nothing was copied into results/ and nothing is published: the secret "
                         "scan found something in the run's raw files (named in <client-home>/workday/<run>/"
                         "scan-findings.txt, private); once the public filter covers it: workday.py publish <run>")
    if pilot_mode:
        say("the pilot is over: its rate is in <client-home>/workday/pilots.jsonl (private); its raw files stay in "
            "the work folder", log=log)
    else:
        say(f"the day is over: raw files in {os.path.relpath(plan['results'], ROOT)}", log=log)
        first_report(plan["results"])
    if left:
        raise SystemExit(credentials_left(left, plan["run_id"]))


def credentials_left(left, run):
    return (f"CREDENTIALS NOT DELETED in the work folder: {'; '.join(left)}. Delete them by hand, or try again: "
            f"workday.py gateway-down {run}")


def write_pilot(g, plan, args, scenario, meter, wd):
    """The pilot's private row in <client-home>/workday/pilots.jsonl: the meter before and after, what it moved, and
    the input tokens arm C sent: the rate the day is sized by (project_points)."""
    first = getattr(meter, "first", None)
    last = getattr(meter, "last", None)
    points = None if first is None or last is None or last < first else round(last - first, 4)
    private_write_row(pilots_path(g), {
        "route": args.route, "model": args.model, "run": plan["run_id"], "at": time.time(),
        "date": plan["schedule"]["date"] if isinstance(plan["schedule"], dict) else None,
        "scenario": scenario["_name"], "steps": [st["id"] for st in scenario["steps"]],
        "first": first, "last": last, "points": points, "tokens": own_tokens(os.path.join(wd, "C")),
        "stopped": getattr(meter, "stopped", None), "caveats": getattr(meter, "caveats", [])})


def manifest(scenario, plan, args, sched, records, wd, written_by=None):
    """manifest.json (docs/benchmark/schema/workday-manifest.schema.json): what the run was made of, written before
    the first request and completed after the last with the settings changes the runner saw. No meter reading."""
    kind = "calibration" if len(plan["arms"]) > 1 and len({a.split(".")[0] for a in plan["arms"]}) == 1 else "benchmark"
    provider = WP.ROUTE_PROVIDER.get(args.route)
    by_name = {p.name: p for p in plan["pins"]}
    arms = []
    for a in plan["arms"]:
        prof = profile_of(scenario, a)
        r = records.get(a, {})
        changed = []
        checks = os.path.join(wd, a, "records", "settings-checks.jsonl")
        if os.path.exists(checks):
            for row in (json.loads(x) for x in open(checks) if x.strip()):
                if not row["same"] and not any(c["what"].endswith(f"({row['sha256']})") for c in changed):
                    changed.append({"at": row["at"], "what": f"the settings file changed, seen {row['where']} "
                                                             f"({row['sha256']})",
                                    "why": "not known: the runner never writes it after the first request"})
        logs = sorted(f for f in os.listdir(os.path.join(wd, a, "agent")) if f.endswith(".jsonl")) \
            if os.path.isdir(os.path.join(wd, a, "agent")) else []
        never = r.get("not_run") or {}
        arms.append({"id": a, "profile": prof["id"], "label": prof["label"], "variant_of": prof.get("variant_of"),
                     "status": "not_run" if never else "started", "reason": never.get("reason"),
                     "evidence": never.get("evidence"), "stopped": r.get("stopped"),
                     "client": r.get("client") or {"name": "pi" if prof["client"] == "pi" else
                                                   WA.CLIENT_ID.get(WA.OWN_CLIENT.get(args.route), prof["client"]),
                                                   "version": r.get("pi")},
                     "packages": [{"name": n, "version": by_name[n].version} for n in prof.get("packages") or []],
                     "through": prof.get("through", "direct"), "settings": r.get("settings") or {},
                     "settings_sha256": r.get("settings_sha256"), "settings_changed": changed,
                     "sessions": [{"session": s["id"], "model": plan["models"][s["role"]],
                                   "entry": f"{provider}/{plan['models'][s['role']]}", "window_tokens": None}
                                  for s in scenario["sessions"]],
                     "extension_log": logs[0] if logs else None})
    for a, why in plan["not_run"]:
        prof = profile_of(scenario, a)
        name = WA.CLIENT_ID.get(WA.OWN_CLIENT.get(args.route), prof["client"]) if prof["client"] == "own" else "pi"
        arms.append({"id": a, "profile": prof["id"], "label": prof["label"], "variant_of": prof.get("variant_of"),
                     "status": "not_run", "reason": why, "evidence": None, "stopped": None,
                     "client": {"name": name, "version": None}, "packages": [],
                     "through": prof.get("through", "direct"), "settings": {}, "settings_sha256": None,
                     "settings_changed": [], "sessions": [], "extension_log": None})
    return {"schema": "workday-manifest-1", "id": plan["run_id"], "kind": kind,
            "written_by": written_by or f"harness/workday.py at {git_head()}",
            "scenario": {"id": scenario["id"], "version": scenario["version"], "sha256": scenario["_sha256"]},
            "date": sched["date"], "clock": {"timezone": scenario["clock"]["timezone"], "start": sched["start"]},
            "route": {"id": args.route, "kind": route_kind(args.route), "provider": provider, "plan": None},
            "models": plan["models"], "thinking": scenario["thinking"],
            "pins": [p.json() for p in plan["pins"]], "noise": noise_of(plan, scenario), "arms": arms}


def noise_of(plan, scenario):
    """The calibration evidence available when the run is made (section 1.5): read once, at the first manifest, and
    kept, so that the manifest completed after the last request says the same; the report never works it out again."""
    if "noise" not in plan:
        import workday_report as WR
        plan["noise"] = WR.noise_when_made(ROOT, int(scenario["version"].split(".")[0]), plan["run_id"])
    return plan["noise"]


def git_head():
    env = {k: v for k, v in os.environ.items() if k != "GT_KEY"}
    p = subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"], env=env, capture_output=True, text=True)
    return p.stdout.strip() or "an unknown commit"


def write_manifest(wd, doc):
    with open(os.path.join(wd, "manifest.json"), "w") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")


def run_credentials(g, route):
    """The run's own credential files, which the secret scan takes its secrets from (and from nothing else): the
    route's key file, or the plan's login."""
    if not g:
        return []
    if route_kind(route) == "key":
        return [os.path.join(g, "keys.env")]
    import handoff as H
    return [os.path.join(g, H.LOGIN_FILES[route][1])]


def scan(folder, g, route, runner=subprocess.run):
    """harness/scan_secrets.py over `folder`, its secrets from the run's own credential files only (--credentials):
    no file of the home folder is read. (clean, its output); the output names files and kinds, never a value."""
    argv = [sys.executable, os.path.join(HERE, "scan_secrets.py")]
    for c in run_credentials(g, route):
        argv += ["--credentials", c]
    if len(argv) == 2:
        argv += ["--credentials", os.devnull]
    env = {k: v for k, v in os.environ.items() if k != "GT_KEY" and not k.startswith(("SCAN_", "GIT_"))}
    if g:
        env["GROUNDTRUTH_CLIENT_HOME"] = g
    p = runner(argv + [folder], capture_output=True, text=True, env=env)
    return p.returncode == 0, (p.stdout or "") + (p.stderr or "")


def scan_or_hold(folder, g, route, run, scanner=None):
    """The scan over `folder`; a finding is written, privately, into <client-home>/workday/<run>/scan-findings.txt
    (mode 600), never into the repository nor the day's log. (clean, where the finding was written or None)."""
    clean, out = (scanner or scan)(folder, g, route)
    if clean:
        return True, None
    path = os.path.join(private_dir(g, run), "scan-findings.txt") if g else None
    if path:
        private_write_row(path, {"at": iso(time.time()), "scanned": folder, "findings": out[-20000:]})
    return False, path


def publish(wd, plan, records, g=None, route=None, scanner=None):
    """The public raw files, staged in the work folder (<work>/public: each file through the public filter), then
    the secret scan over that stage, and only when it is clean, the stage copied into the repository's results
    folder. A finding stops the copy and the publication: nothing more goes into results/ (the manifest copied there
    before the first request is taken back; a run already published stays as it is), the finding is named privately
    (scan_or_hold), and False is returned."""
    dest = plan["results"]
    stage = os.path.join(wd, "public")
    if os.path.isdir(stage):
        shutil.rmtree(stage)
    os.makedirs(stage)
    for f in ("manifest.json", "prices.json", "day.log"):
        if os.path.exists(os.path.join(wd, f)):
            WA.copy_text_public(os.path.join(wd, f), os.path.join(stage, f))
    for a in records:
        WA.copy_public(os.path.join(wd, a), os.path.join(stage, a))
    clean, where = scan_or_hold(stage, g, route, plan["run_id"], scanner)
    if not clean:
        if os.path.isdir(dest) and os.listdir(dest) == ["manifest.json"]:
            shutil.rmtree(dest)
        say("secret scan: FINDINGS: nothing copied into results/, nothing published; named privately in "
            "<client-home>/workday/<run>/scan-findings.txt")
        return False
    shutil.copytree(stage, dest, dirs_exist_ok=True)
    say("secret scan: clean; the raw files copied into", os.path.relpath(dest, ROOT))
    return True


# --- the other commands ---------------------------------------------------------------------------------------------

def report(run_dir):
    import workday_report as WR
    return WR.write(run_dir) if hasattr(WR, "write") else WR.build(run_dir)


def first_report(run_dir):
    """The report right after the public files are copied: they stand without it, so a failure is only said."""
    try:
        report(run_dir)
    except (SystemExit, Exception) as e:  # noqa: BLE001
        say(f"the report did not build run.json ({str(e)[:300]}): run it again with `report` once notes.json is written")


def work_folder(which, g):
    """A run's work folder, given as itself or by the run's id (from the ledger)."""
    if os.path.isdir(which):
        return which
    rows = [r for r in ledger(g or "") if r.get("run") == which]
    if not rows:
        raise SystemExit(f"no run {which} in the ledger and no such folder")
    return rows[-1]["workdir"]


def publish_again(which, g=None):
    """A finished day's public files made again from its raw ones, which are only read, then its report: for a day the
    secret scan held, once the public filter covers what it found. The scan is the day's own, so it needs the run's
    credential files. Refuses a pilot, and a folder without an arm's raw steps (a published run, a day that never
    started). Sends nothing."""
    g = g or P.client_home()
    wd = work_folder(which, g)
    with open(os.path.join(wd, "manifest.json")) as f:
        man = json.load(f)
    if man["id"].endswith("-pilot"):
        raise SystemExit("publish: a pilot is never published")
    built = [a["id"] for a in man["arms"] if os.path.isdir(os.path.join(wd, a["id"], "records"))]
    if not any(os.path.isfile(os.path.join(wd, a, "records", "steps.jsonl")) for a in built):
        raise SystemExit(f"publish: no arm's raw steps in {wd}: give the run id or its work folder")
    route = man["route"]["id"]
    credentials = run_credentials(g, route)
    if not credentials or not all(os.path.isfile(c) for c in credentials):
        raise SystemExit("publish: the secret scan needs the run's own credential files: set GROUNDTRUTH_CLIENT_HOME")
    plan = {"run_id": man["id"], "results": os.path.join(results_folder(man["scenario"]), man["id"])}
    if not publish(wd, plan, built, g, route):
        raise SystemExit("publish: held by the secret scan, nothing copied into results/")
    first_report(plan["results"])


def gateway_down(which, g=None):
    """After a crash: a run's scratch gateway down and its arms' credentials deleted, by the run's id or work folder."""
    wd = work_folder(which, g or P.client_home())
    left = [path for records in sorted(glob.glob(os.path.join(wd, "*", "records")))
            for path in WA.remove_credential(os.path.dirname(records))]
    said = P.gateway_down(os.path.join(wd, "KP", "gw"))
    if left:
        raise SystemExit(f"{said}; {credentials_left(left, which)}")
    return said


def pilot(args):
    """The pilot (section 2): arm C alone through the scenario's first work block on a subscription, the meter read
    before and after; with --dry-run it prints what it would do and sends nothing, with --go it runs (run_day)."""
    if route_kind(args.route) != "subscription":
        raise SystemExit("--pilot: a subscription's meter rate; a key has no meter")
    if args.dry_run:
        return dry_run(args)
    return run_day(args)


def parser():
    """--scenario, --route, --model, --side-model, --arms, --start, --dry-run, --go, --ceiling-usd, --reserve,
    --account-free, --pilot or --skip-pilot, --pin, --port, --workdir, --client-home; the commands report, publish,
    validate, gateway-down."""
    ap = argparse.ArgumentParser(prog="workday.py", description="The working-day benchmark's runner.")
    ap.add_argument("--scenario", required=True, help="a file of plan/workday/, as <id>-<major>.<minor>")
    ap.add_argument("--route", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--side-model")
    ap.add_argument("--arms", help="by default the route's arms; A,A,A,A is a calibration")
    ap.add_argument("--start", help="the first step's local time, HH:MM (the scenario's default_start), or now")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--go", action="store_true")
    pilot_choice = ap.add_mutually_exclusive_group()
    pilot_choice.add_argument("--pilot", action="store_true",
                              help="arm C alone through the first work block, the meter read before and after (with "
                                   "--dry-run or --go)")
    pilot_choice.add_argument("--skip-pilot", action="store_true",
                              help="the Codex plan's day without a pilot's projection, the owner's choice: the "
                                   "reserve alone stops it")
    ap.add_argument("--ceiling-usd", type=ceiling_arg)
    ap.add_argument("--reserve", type=float)
    ap.add_argument("--account-free")
    ap.add_argument("--pin", action="append", help="name=exact version (provimux=<tag>); else the newest released")
    ap.add_argument("--port", type=int, help="the scratch gateway's port, 18500 to 18599")
    ap.add_argument("--workdir", help=f"the work folder's parent (default {WORK_ROOT})")
    ap.add_argument("--client-home", help="default: GROUNDTRUTH_CLIENT_HOME")
    ap.add_argument("--site-data", help="local providers.dev API v3 snapshot folder (offline pricing)")
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("report", "publish", "validate", "gateway-down"):
        if len(argv) != 2:
            raise SystemExit(f"usage: workday.py {argv[0]} <run>")
        if argv[0] == "report":
            return report(argv[1])
        if argv[0] == "publish":
            return publish_again(argv[1])
        if argv[0] == "validate":
            import workday_schema as WS
            return WS.main([argv[1]])
        print(gateway_down(argv[1]))
        return None
    args = parser().parse_args(argv)
    if args.pilot:
        return pilot(args)
    if args.dry_run:
        dry_run(args)
        return None
    return run_day(args)


if __name__ == "__main__":
    main()
