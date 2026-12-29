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
import datetime as dt
try:
    import fcntl
except ImportError:
    fcntl = None
import functools
import glob
import hashlib
import inspect
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import day as D  # noqa: E402
import parity as P  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_schema as WS  # noqa: E402

PLAN_DIR = os.path.join(ROOT, "plan", "workday")
RESULTS = os.path.join(ROOT, "results", "workday")
SMOKE_RESULTS = os.path.join(ROOT, "results", "workday-smoke")
WORK_ROOT = "/tmp/groundtruth-workday"
KEY_ROUTES = ("openai-api", "anthropic-api", "openrouter")
SUBSCRIPTION_ROUTES = {"claude-subscription": "claude", "codex-subscription": "codex"}
MACHINE_RUNS_PER_DAY = 2          # two runs a day at most on this machine, on different accounts (section 3.3)
LATE_START_S = 120                # the arms must be ready by the start: later than this, the run does not start
SIDE_MODEL = {                    # the side model by default: the provider's next cheaper current model (section 2)
    "gpt-6.2-astra": "gpt-6.2-sol", "gpt-6.2-sol": "gpt-6-luna", "gpt-6.1-terra": "gpt-6-luna",
    "gpt-6-luna": "gpt-6-luna", "claude-fable-5-2": "claude-sonnet-5-5", "claude-opus-5-6": "claude-sonnet-5-6",
    "claude-opus-5-5": "claude-sonnet-5-5", "claude-sonnet-5-6": "claude-haiku-5-5",
    "claude-sonnet-5-5": "claude-haiku-5-5", "claude-haiku-5-5": "claude-haiku-5-5"}
OWN_CLIENT_STATE = {"claude-subscription": ("claude-code", "oauth-token"), "codex-subscription": ("codex-cli", "auth.json")}
METER_EVERY_S = 900               # the meter is also read this often during the day, between the breaks
SPEND_EVERY_S = 10                # the spend monitor also reads the spend this often, for a refresh between steps
CEILING_HEADROOM = 1.3            # the --ceiling-usd the dry run recommends: its ceiling times this


def say(*a, log=None):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    if log:
        with open(log, "a") as f:
            f.write(line + "\n")


def iso(t):
    return None if t is None else dt.datetime.fromtimestamp(t, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


# --- the scenario ---------------------------------------------------------------------------------------------------

def scenario_path(name, plan_dir=PLAN_DIR):
    return os.path.join(plan_dir, name if name.endswith(".json") else name + ".json")


def scenario_problems(s):
    """What the runner needs of a scenario beyond its shape: step ids once each, every step's session declared,
    times not decreasing per session, the clock's last step and end, every break, point and after-compaction question
    naming what exists, every recall step naming a question, one baseline arm, one level per arm."""
    out = []
    for k in ("id", "version", "clock", "work", "sessions", "thinking", "steps", "breaks", "points", "recall", "arms"):
        if k not in s:
            out.append(f"no {k}")
    if out:
        return out
    ids = [x["id"] for x in s["steps"]]
    if len(ids) != len(set(ids)):
        out.append("a step id is used twice")
    sessions = {x["id"] for x in s["sessions"]}
    last = {}
    for x in s["steps"]:
        if x["session"] not in sessions:
            out.append(f"step {x['id']}: session {x['session']} is not declared")
        if x["at_min"] < last.get(x["session"], 0):
            out.append(f"step {x['id']}: its time goes back")
        last[x["session"]] = x["at_min"]
        if x["kind"] == "recall" and x["question"] not in {q["id"] for q in s["recall"]["questions"]}:
            out.append(f"step {x['id']}: names no question of the scenario")
        if x["kind"] != "compact" and not x.get("text"):
            out.append(f"step {x['id']}: no text")
    c = s["clock"]
    if s["steps"] and max(x["at_min"] for x in s["steps"]) != c["last_step_min"]:
        out.append("clock.last_step_min is not the last step's time")
    if c["end_min"] < c["last_step_min"]:
        out.append("clock.end_min is before the last step")
    for b in s["breaks"]:
        for k in ("after_step", "before_step"):
            if b[k] not in ids:
                out.append(f"break {b['id']}: {k} {b[k]} is not a step")
    for p in s["points"]:
        if p["after_step"] not in ids:
            out.append(f"point {p['id']}: {p['after_step']} is not a step")
    qids = {q["id"] for q in s["recall"]["questions"]}
    for q in s["recall"]["after_compaction"]:
        if q not in qids:
            out.append(f"after_compaction: {q} is not a question")
    if sum(1 for a in s["arms"] if a.get("baseline")) != 1:
        out.append("not exactly one baseline arm")
    for a in s["arms"]:
        why = WA.levels_problem(a)
        if why:
            out.append(why)
        out += WA.loads_problems(a)
    return out


def load_scenario(name, plan_dir=PLAN_DIR):
    """The scenario `plan/workday/<name>.json` with the sha256 of the file's bytes. Refuses a file whose name is not
    its id and version, one the runner's own checks refuse, and one harness/workday_schema.py refuses once built."""
    path = scenario_path(name, plan_dir)
    if not os.path.exists(path):
        raise SystemExit(f"--scenario: no {os.path.relpath(path, ROOT)}")
    raw = open(path, "rb").read()
    s = json.loads(raw)
    if os.path.basename(path) != f"{s.get('id')}-{s.get('version')}.json":
        raise SystemExit(f"--scenario: {os.path.basename(path)} is not named by its id and version")
    problems = scenario_problems(s)
    try:
        import workday_schema as WS
        problems += WS.check_shape(s, "workday-scenario-1") + WS.check_scenario(s)
    except (ImportError, NotImplementedError):
        pass
    if problems:
        raise SystemExit("--scenario: refused: " + "; ".join(problems[:8]))
    s["_sha256"] = hashlib.sha256(raw).hexdigest()
    s["_name"] = f"{s['id']}-{s['version']}"
    return s


def is_smoke(scenario):
    return scenario["id"].endswith("-smoke")


def results_folder(scenario):
    return SMOKE_RESULTS if is_smoke(scenario) else RESULTS


def route_kind(route):
    if route in KEY_ROUTES:
        return "key"
    if route in SUBSCRIPTION_ROUTES:
        return "subscription"
    raise SystemExit(f"--route: {route} is not a route of the working day (keys: {', '.join(KEY_ROUTES)}; "
                     f"subscriptions: {', '.join(SUBSCRIPTION_ROUTES)})")


def default_arms(scenario, route):
    """The arms a route runs when --arms is not given (section 1.2), and those listed as not run with the reason:
    A, N, K, KP and C on a key where the vendor's client takes it (on the OpenAI key C is attempted at every run);
    A, K, KP on a subscription. OpenRouter has no vendor's own client."""
    have = [a["id"] for a in scenario["arms"]]
    want = ("A", "N", "K", "KP", "C") if route_kind(route) == "key" else ("A", "K", "KP")
    arms, not_run = [], []
    for a in want:
        if a not in have:
            continue
        if a == "C" and route not in WA.OWN_CLIENT:
            not_run.append((a, f"the route {route} has no vendor's own client"))
        elif a in WA.BUILT_ARMS:
            arms.append(a)
        else:
            not_run.append((a, "the runner has no driver for this arm"))
    return arms, not_run


def arm_instances(arms):
    """--arms as instances: `A,A,A,A` (a calibration) is A, A.2, A.3, A.4."""
    seen, out = {}, []
    for a in arms:
        seen[a] = seen.get(a, 0) + 1
        out.append(a if seen[a] == 1 else f"{a}.{seen[a]}")
    return out


def profile_of(scenario, instance):
    base = instance.split(".")[0]
    for a in scenario["arms"]:
        if a["id"] == base:
            return a
    raise SystemExit(f"--arms: {base} is not an arm of {scenario['_name']}")


# --- the clock ------------------------------------------------------------------------------------------------------

def hm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def schedule(scenario, start, now=None):
    """Every step's local time for a day started at `start` ("HH:MM" today, Bucharest; "now": the next whole
    minute), and the day's end: the scenario's end or 20:30, the earlier. Refuses a start outside the scenario's
    earliest_start to latest_start, or a day the day rule refuses (harness/day.py's `refusal`)."""
    now = time.time() if now is None else now
    c = scenario["clock"]
    today = D.local(now)
    if start == "now":
        t0 = (today.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)).timestamp()
    else:
        try:
            mins = hm(start)
        except ValueError:
            raise SystemExit(f"--start: {start!r} is not HH:MM or now") from None
        t0 = today.replace(hour=mins // 60, minute=mins % 60, second=0, microsecond=0).timestamp()
    d0 = D.local(t0)
    m0 = d0.hour * 60 + d0.minute
    if not hm(c["earliest_start"]) <= m0 <= hm(c["latest_start"]):
        raise SystemExit(f"the start {d0:%H:%M} is outside the scenario's {c['earliest_start']} to "
                         f"{c['latest_start']} (the day rule keeps its last step inside)")
    t_last = t0 + c["last_step_min"] * 60
    why = D.refusal(t0, t_last, who="the day")
    if why:
        raise SystemExit(why)
    end = min(t0 + c["end_min"] * 60, D.end_of(t0))
    steps = [(x["id"], t0 + x["at_min"] * 60) for x in scenario["steps"]]
    return {"t0": t0, "start": f"{d0:%H:%M}", "date": d0.date().isoformat(), "last": t_last, "end": end,
            "steps": steps}


# --- the guards (section 3.3) ---------------------------------------------------------------------------------------

def private_dir(g, run):
    """The run's private records: a plan's meter readings, kept outside the repository and never published."""
    return os.path.join(g, "workday", run)


def ledger_path(g):
    return os.path.join(g, "workday", "runs.jsonl")


def ledger(g):
    try:
        return [json.loads(x) for x in open(ledger_path(g)) if x.strip()]
    except (OSError, ValueError):
        return []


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


def guard_day_rule(sched, now, go):
    """The day rule and the scenario's clock; for --go the start must lie ahead (the arms are built first)."""
    if isinstance(sched, str):
        return ("day rule", False, sched)
    words = (f"{sched['date']}: first step {sched['start']}, last {D.local(sched['last']):%H:%M}, nothing sent "
             f"from {D.local(sched['end']):%H:%M}")
    if go and sched["t0"] < now - LATE_START_S:
        return ("day rule", False, f"{words}; the start has passed")
    return ("day rule", True, words)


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


def guard_tvs(lock_path):
    """Team vs Solo's real-run lock: nothing runs while a round holds it."""
    if not lock_path:
        return ("Team vs Solo", False, "its lock's folder cannot be found")
    if os.path.lexists(lock_path):
        return ("Team vs Solo", False, "a round holds its lock")
    return ("Team vs Solo", True, "no round holds its lock")


def guard_subscription(route, reserve, account_free, g, now, held=None):
    """On a subscription: --reserve (a reading of the plan's meter, above 0 and at most 100) and --account-free, and
    the login's lock free (no night, no parity window holds it; --go takes it for the day). A key has no meter and no
    login lock."""
    if route_kind(route) == "key":
        return ("account", True, "a key: no meter, no login lock")
    if reserve is None or not account_free:
        return ("account", False, "a subscription needs --reserve and --account-free")
    if not 0 < reserve <= 100:
        return ("account", False, "--reserve is a reading of the plan's meter: above 0, at most 100")
    why = held() if held else (P.NightLock(g, SUBSCRIPTION_ROUTES[route], now).held_by_a_night() if g else "no client home")
    if why:
        return ("account", False, why)
    return ("account", True, f"free, said by {account_free}; the login's lock is free and --go takes it for the day")


# --- the plan's meter on a day (section 3.3): a private guard, never published ------------------------------------

def private_write_row(path, row):
    """One row of a private .jsonl file (folder 700, file 600), on disk when this returns."""
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, (json.dumps(row) + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def read_rows(path):
    try:
        with open(path) as f:
            return [json.loads(x) for x in f if x.strip()]
    except (OSError, ValueError):
        return []


def meter_limits(route):
    """The route's meter as harness/parity.py knows it (plan/parity.json): its header, its usage endpoint."""
    try:
        return P.limits_of(P.load_plan(), route)
    except (OSError, KeyError, SystemExit, ValueError):
        return {}


def saved_reading(g, route, now):
    """The newest saved reading of the plan's meter for its current period, from the private records: this runner's
    (<client-home>/workday/*/meter.jsonl) and the parity windows' (<client-home>/parity/meter.jsonl, a window's last
    reading). (reading, at) or None. A reading whose reset time has passed is the previous period's."""
    if not g:
        return None
    best = None
    import glob
    rows = []
    for path in glob.glob(os.path.join(g, "workday", "*", "meter.jsonl")):
        rows += [(r.get("at"), r.get("reading"), r.get("reset_at")) for r in read_rows(path) if r.get("route") == route]
    for r in read_rows(os.path.join(g, "parity", "meter.jsonl")):
        if r.get("route") == route and r.get("kind") != "request" and r.get("last") is not None:
            at = r.get("at")
            try:
                at = dt.datetime.fromisoformat(at).timestamp() if isinstance(at, str) else at
            except ValueError:
                at = None
            rows.append((at, r.get("after") if r.get("after") is not None else r.get("last"), r.get("reset_at")))
    for at, v, reset in rows:
        if not isinstance(at, (int, float)) or not isinstance(v, (int, float)):
            continue
        if reset is not None and float(reset) <= now:
            continue
        if reset is None and P.Meter.week(at) != P.Meter.week(now):
            continue
        if best is None or at > best[1]:
            best = (float(v), float(at))
    return best


def pilots_path(g):
    return os.path.join(g, "workday", "pilots.jsonl")


def latest_pilot(g, route, model):
    """The newest pilot of the route and model with a rate (its meter moved and its tokens are known), or None."""
    rows = [r for r in read_rows(pilots_path(g)) if r.get("route") == route and r.get("model") == model
            and isinstance(r.get("points"), (int, float)) and r.get("tokens")] if g else []
    return rows[-1] if rows else None


def first_block(scenario):
    """The scenario's first work block: its steps up to its first break (section 2: 12 steps, 70 minutes)."""
    first = scenario["breaks"][0] if scenario["breaks"] else None
    out = []
    for st in scenario["steps"]:
        if first and st["id"] == first["before_step"]:
            break
        out.append(st)
    return out


def ref_tokens(ref, arm, step_ids=None):
    """The input tokens (uncached, read and written) the reference run's arm sent: all its requests (its refreshes
    and compactions too), or those of some steps."""
    total = 0
    for r in (ref or {}).get("arms", {}).get(arm) or []:
        t = r.get("tokens") or {}
        if t and (step_ids is None or r.get("step") in step_ids):
            total += t["uncached"] + t["cache_read"] + t["cache_write"]
    return total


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


class DayMeter:
    """The plan's meter on a whole day (section 3.3): a private guard. Readings come fresh from `fresh()` (the Codex
    plan's usage endpoint: (reading, reset time) or (None, None)) at the start, at every break, every METER_EVERY_S
    and after the last request; and as the answers carry them (`see`: Claude Code's rate_limit_event, the Codex CLI's
    session file, the header Pi's recorder kept). Each is a row of <private>/meter.jsonl (mode 600); none is printed.

    - **The reserve**: a reading at or above it stops the run (`stopped`), in words.
    - **Blind**: with a fresh reader, no reading for BLIND_S stops the run too: the reserve cannot be kept unseen.
    - **Unexplained**: a reading that moved more than UNEXPLAINED_POINTS since the previous one while the run sent no
      step is other use of the account; and at the end, a day that moved the meter by more than twice its pilot's
      projection (plus one point). The run goes on and carries it as a caveat, in words, without the readings."""

    BLIND_S = 45 * 60
    UNEXPLAINED_POINTS = 1.0

    def __init__(self, route, reserve, private, fresh=None, clock=time.time, say=print, projected=None):
        self.route, self.reserve, self.fresh = route, float(reserve), fresh
        self.path = os.path.join(private, "meter.jsonl")
        self.clock, self.say, self.projected = clock, say, projected
        self.first = self.last = self.last_t = None
        self.started_t = None
        self.sent_since = 0
        self.stopped = None
        self.caveats = []
        self.lock = threading.Lock()

    def _row(self, row):
        private_write_row(self.path, {"route": self.route, **row})

    def caveat(self, words):
        if words not in self.caveats:
            self.caveats.append(words)
            self.say(f"caveat: {words}")
            self._row({"at": self.clock(), "caveat": words})

    def sent(self):
        with self.lock:
            self.sent_since += 1

    def see(self, reading, reset_at, source, where="an answer", t=None):
        """One reading. Returns why the run stops, or None."""
        t = self.clock() if t is None else t
        with self.lock:
            if self.last is not None and reading == self.last and where == "an answer":
                self.last_t = t
                return self.stopped
            prev, quiet = self.last, self.sent_since == 0
            self._row({"at": t, "where": where, "source": source, "reading": reading, "reset_at": reset_at})
            if prev is not None and quiet and reading - prev > self.UNEXPLAINED_POINTS:
                self.caveat("the plan's meter moved more than the run's own requests explain (other use of the "
                            f"account), seen {where}")
            self.sent_since = 0
            if self.first is None:
                self.first = reading
            self.last, self.last_t = reading, t
            if reading >= self.reserve and not self.stopped:
                self.stopped = "the plan's meter reached the reserve"
                self.say(f"the run stops: {self.stopped} (seen {where})")
            return self.stopped

    def read(self, where):
        """A fresh reading, where there is a reader. Returns why the run stops, or None."""
        t = self.clock()
        if self.started_t is None:
            self.started_t = t
        if self.fresh is None:
            return self.stopped
        try:
            v, reset = self.fresh()
        except Exception:  # noqa: BLE001 - no reading: recorded as such, the blind rule decides
            v, reset = None, None
        if v is None:
            self._row({"at": t, "where": where, "source": "usage endpoint", "reading": None})
            since = self.last_t if self.last_t is not None else self.started_t
            if t - since > self.BLIND_S and not self.stopped:
                self.stopped = f"the plan's meter could not be read for {self.BLIND_S // 60} minutes"
                self.say(f"the run stops: {self.stopped}")
            return self.stopped
        return self.see(float(v), reset, "usage endpoint", where, t)

    def start(self, saved=None):
        """Before the first request: a fresh reading (the Codex plan: required), else the newest saved one of the
        period (the Claude plan, whose first fresh reading is its first answer's). Why the day must not start, or
        None; in words."""
        self.started_t = self.clock()
        if self.fresh is not None:
            why = self.read("before the first request")
            if self.last is None:
                return "the plan's meter could not be read before the first request"
            if why:
                return why
        elif saved is not None:
            self._row({"at": self.clock(), "where": "saved, before the first request", "source": "saved",
                       "reading": saved[0], "saved_at": saved[1]})
            if saved[0] >= self.reserve:
                return "the newest saved reading of the plan's meter is at or above the reserve"
        if self.projected is not None and self.last is not None and self.last + self.projected >= self.reserve:
            return "the pilot projects the day past the reserve from the reading before the first request"
        self.first = self.last
        self.sent_since = 0
        return None

    def end(self):
        """After the last request: a fresh reading, and the whole day's movement against its projection."""
        self.read("after the last request")
        if self.projected is not None and self.first is not None and self.last is not None \
                and self.last - self.first > 2 * self.projected + 1:
            self.caveat("the plan's meter moved more than twice what the pilot projected for the day")
        self._row({"at": self.clock(), "where": "the end", "moved": None if self.first is None or self.last is None
                   else round(self.last - self.first, 3), "stopped": self.stopped, "caveats": self.caveats})
        return self.caveats


def guard_ports(port, envs=()):
    """The scratch gateway's port from 18500 to 18599, never 8317 or 8787; and no child's environment names either."""
    try:
        if port is not None:
            P.check_port(port)
    except SystemExit as e:
        return ("ports", False, str(e))
    for env in envs:
        for k, v in env.items():
            if any(f":{p}" in str(v) for p in P.FORBIDDEN_PORTS):
                return ("ports", False, f"a child's {k} names a forbidden port")
    return ("ports", True, f"scratch gateway on {port}" if port else "no gateway")


def guard_pins(pins):
    """Released packages only: exact versions with an integrity."""
    if isinstance(pins, str):
        return ("pins", False, pins)
    problems = WA.pins_problems(pins)
    if problems:
        return ("pins", False, "; ".join(problems))
    return ("pins", True, ", ".join(f"{p.name}@{p.version}" for p in pins))


def guard_levels(scenario, arms, pins=None):
    """One level per session, one settings file per arm: no arm's settings may name two levels, nor load anything but
    the run's pinned released packages (a local extension or file, an unpinned package)."""
    for a in arms:
        why = WA.levels_problem(profile_of(scenario, a))
        if why:
            return ("one level", False, why)
        loads = WA.loads_problems(profile_of(scenario, a), pins=pins if isinstance(pins, list) else None)
        if loads:
            return ("one level", False, "; ".join(loads))
    return ("one level", True, "each arm's settings name one level at most and load only the pinned packages; written "
                               "once, checked at every break")


def guard_isolation(workdir, home=None, sandbox=None):
    """A fresh work folder outside the home folder (no child's path names the user) and outside ~/.pi, ~/.claude and
    ~/.codex; sandbox-exec present."""
    home = os.path.realpath(home or os.path.expanduser("~"))
    w = os.path.realpath(workdir)
    for d in (".pi", ".claude", ".codex"):
        if w == os.path.join(home, d) or w.startswith(os.path.join(home, d) + os.sep):
            return ("isolation", False, f"the work folder is under ~/{d}")
    if w == home or w.startswith(home + os.sep):
        return ("isolation", False, "the work folder is under the home folder: its paths would name the user")
    if os.path.exists(w):
        return ("isolation", False, "the work folder exists already: a run starts in a fresh one")
    if sys.platform == "darwin" and not (sandbox or shutil.which("sandbox-exec")):
        return ("isolation", False, "sandbox-exec is missing")
    return ("isolation", True, "a fresh work folder outside the home folder; every child sandboxed, its own HOME")


def guard_arms(arms, not_run, route=None):
    """Only arms whose driver is built, and arm C only on a route with a vendor's own client."""
    bad = [a for a in arms if a.split(".")[0] not in WA.BUILT_ARMS]
    if bad:
        return ("arms", False, f"{', '.join(bad)}: no driver yet")
    if route and any(a.split(".")[0] == "C" for a in arms) and route not in WA.OWN_CLIENT:
        return ("arms", False, f"C: the route {route} has no vendor's own client")
    if route and any(a.split(".")[0] == "KP" for a in arms) and route not in P.KEY_UPSTREAM \
            and route not in SUBSCRIPTION_ROUTES:
        return ("arms", False, f"KP: the scratch gateway holds no credential of route {route} yet")
    words = ", ".join(arms)
    if not_run:
        words += "; not run: " + "; ".join(f"{a} ({why})" for a, why in not_run)
    return ("arms", True, words)


def guard_credential(route, g):
    """The route's key file exists and is private; --go writes it only to private files of the run's folder."""
    if not g:
        return ("credential", False, "GROUNDTRUTH_CLIENT_HOME is not set")
    if route_kind(route) != "key":
        folder, name = OWN_CLIENT_STATE[route]
        path = os.path.join(g, folder, name)
        if not os.path.isfile(path) or os.path.islink(path):
            return ("credential", False, f"<client-home>/{folder}/{name} is missing: the plan's login")
        if os.stat(path).st_mode & 0o077:
            return ("credential", False, f"<client-home>/{folder}/{name} is readable by others")
        return ("credential", True, f"the plan's login, <client-home>/{folder}/{name}, private; --go checks it with the "
                                    "client's own status and hands the arms only what each needs")
    path = os.path.join(g, "keys.env")
    if not os.path.exists(path):
        return ("credential", False, "<client-home>/keys.env is missing")
    if os.stat(path).st_mode & 0o077:
        return ("credential", False, "<client-home>/keys.env is readable by others")
    return ("credential", True, "<client-home>/keys.env, private; never printed; --go writes it only to private files of the run's folder")


def ceiling_problem(ceiling_usd):
    """Why --ceiling-usd is not an amount a run can be held to, or None: it must be a positive finite number."""
    if ceiling_usd is None:
        return None
    if isinstance(ceiling_usd, bool) or not isinstance(ceiling_usd, (int, float)) or not math.isfinite(ceiling_usd) \
            or ceiling_usd <= 0:
        return f"--ceiling-usd {ceiling_usd!r} is not a positive finite number of dollars"
    return None


def ceiling_arg(text):
    """argparse's type for --ceiling-usd: refuses nan, inf, 0 and a negative amount."""
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    why = ceiling_problem(v)
    if why:
        raise argparse.ArgumentTypeError(why)
    return v


_UNSET = object()


def guard_ceiling(route, ceiling_usd, estimate, go, prices=_UNSET, prices_error=None):
    """On a key, --go needs --ceiling-usd, a positive finite amount, and the dry run's ceiling must not be above it.
    On every route (key and subscription alike), a missing price snapshot (`prices is None`) or a refused price
    estimate (G0) refuses the run. The day is held to it too (Day's monitor): nothing is sent once the priced spend
    reaches it."""
    why = ceiling_problem(ceiling_usd)
    if why:
        return ("ceiling", False, why)
    if prices is None or (prices is _UNSET and estimate is None) or (prices_error and not estimate):
        reason = prices_error or "no price snapshot read from providers.dev"
        return ("ceiling", False, f"{reason}: the run cannot start without valid prices")
    if estimate is not None and estimate.get("refused"):
        return ("ceiling", False, f"{estimate['refused']}: the run cannot be approved by its ceiling")
    if route_kind(route) != "key":
        return ("ceiling", True, "a subscription: the reserve rules")
    if estimate is None or estimate.get("ceiling") is None:
        return ("ceiling", False, "no price: the run cannot be approved by its ceiling")
    total = estimate["ceiling"]
    if ceiling_usd is None:
        return ("ceiling", not go, f"ceiling ${total:.2f}; recommended --ceiling-usd {recommended_ceiling(total):.2f}"
                + ("; --go needs --ceiling-usd" if go else ""))
    if total > ceiling_usd:
        return ("ceiling", False, f"ceiling ${total:.2f} is above --ceiling-usd {ceiling_usd:.2f}")
    return ("ceiling", True, f"ceiling ${total:.2f}, within --ceiling-usd {ceiling_usd:.2f}")


def recommended_ceiling(ceiling):
    """The --ceiling-usd the dry run recommends: its ceiling times CEILING_HEADROOM, so that the live monitor, which
    stops at the priced spend, does not stop a day that runs as its reference did."""
    return round(ceiling * CEILING_HEADROOM, 2)


def _positive_s(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def guard_lifetimes(plan, scenario=None, route=None):
    """Fail closed when any active arm lacks a positive safe cache lifetime (`rely_on_s`), preventing a day where
    keep-warm and pre-expiry compaction silently never fire."""
    prices = plan.get("prices")
    if not isinstance(prices, dict):
        return ("lifetimes", True, "no price snapshot to check (refused by ceiling)")
    dataset = prices.get("dataset_version") or "unknown"
    est = plan.get("estimate")
    if est is not None and est.get("refused"):
        return ("lifetimes", True, f"estimate refused in dataset {dataset} (refused by ceiling)")
    arms = plan.get("arms") or []
    roles = ("main",) if plan.get("pilot") else ("main", "side")
    if est is not None:
        per_arm = est.get("per_arm") or {}
        for arm in arms:
            info = per_arm.get(arm)
            lifetimes = info.get("lifetime_s") if isinstance(info, dict) else None
            if not isinstance(lifetimes, dict):
                return ("lifetimes", False, f"arm {arm} has no safe cache lifetimes in dataset {dataset}")
            for role in roles:
                val = lifetimes.get(role)
                if not _positive_s(val):
                    return ("lifetimes", False,
                            f"arm {arm} ({role}) has non-positive safe lifetime {val!r} in dataset {dataset}")
        return ("lifetimes", True, f"all active arms have positive safe cache lifetimes in dataset {dataset}")
    if not arms:
        return ("lifetimes", True, f"no active arms to check in dataset {dataset}")
    entries = prices.get("entries") or []
    by_model = {e["ref"].split("/", 1)[1]: e for e in entries if isinstance(e, dict) and "/" in str(e.get("ref"))}
    if not by_model:
        return ("lifetimes", False, f"no snapshot entries to check safe cache lifetimes in dataset {dataset}")
    models = plan.get("models") or {}
    for arm in arms:
        base = arm.split(".")[0]
        for role in roles:
            model = models.get(role)
            e = by_model.get(model)
            if e is None:
                return ("lifetimes", False,
                        f"model {model!r} ({role}) is missing from price snapshot dataset {dataset}")
            if scenario is not None:
                level = arm_level(profile_of(scenario, arm), route or "")
            else:
                provider = e["ref"].split("/", 1)[0]
                inferred_route = route or next((r for r, p in WP.ROUTE_PROVIDER.items() if p == provider), "")
                if base == "KP" and inferred_route == "claude-subscription":
                    level = "long"
                elif base == "C":
                    level = CLIENT_LEVEL.get(inferred_route, "short")
                else:
                    level = "short"
            val = WP.safe_lifetime(e, write_lifetime(e, level))
            if not _positive_s(val):
                return ("lifetimes", False,
                        f"arm {arm} ({role}, {e['ref']}, level {level}) has non-positive safe lifetime "
                        f"{val!r} in dataset {dataset}")
    return ("lifetimes", True, f"snapshot entries have positive safe cache lifetimes in dataset {dataset}")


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


# --- the price: the reference run replayed (section 3.4) -----------------------------------------------------------

# The lifetime a Pi arm's requests write, by its level (Pi's cache retention: `short` unless PI_CACHE_RETENTION or
# pi-cache-keeper's `cacheRetention` says `long`), per provider of the entry. Pi's long retention on OpenAI's routes is
# their 30 minutes (section 5.1); on Anthropic's it is the hour. Another provider: the entry's own options.
PI_LEVEL_S = {"openai": {"short": 1800, "long": 1800}, "openai-codex": {"short": 1800, "long": 1800},
              "anthropic": {"short": 300, "long": 3600}, "claude-subscription": {"short": 300, "long": 3600}}
# Pi 1.11.0's built-in cache warmer (`cache-warming.js`: `getPromptCacheTtlMs`) only activates on models whose Pi
# catalog entry declares `promptCache` — Claude models on Anthropic's routes only in Pi 1.11.0 (never GPT/Codex).
PI_WARMER_TTL_S = {"anthropic": {"short": 300, "long": 3600}, "claude-subscription": {"short": 300, "long": 3600}}
# The level the vendor's own client asks for (arm C, priced as plain Pi with it): Claude Code an hour on the plan and
# five minutes on a key, the Codex CLI OpenAI's 30 minutes.
CLIENT_LEVEL = {"claude-subscription": "long", "anthropic-api": "short", "codex-subscription": "short",
                "openai-api": "short", "openrouter": "short"}


def find_reference(scenario, results_root=RESULTS):
    """The reference run (section 3.4): the newest run of the scenario's major that counts, from its run.json; a
    smoke scenario takes its day's. None where there is none."""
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
        if sc.get("id") == base and str(sc.get("version", "")).split(".")[0] == major and run.get("counts"):
            if best is None or (run["date"], rid) > best[0]:
                best = ((run["date"], rid), os.path.join(results_root, rid))
    return best and best[1]


def arm_level(profile, route=""):
    """The cache level an arm asks for its whole run: the vendor's client's own; pi-cache-keeper's `cacheRetention`
    (its default, short, since 0.15.0) where the arm installs it, except through Provimux on a Claude login where the
    gateway writes the hour when the request names no lifetime; else Pi's default, short."""
    if profile.get("client") == "own":
        return CLIENT_LEVEL.get(route, "short")
    ck = (profile.get("settings") or {}).get("cacheKeeper") or {}
    if "pi-cache-keeper" in (profile.get("packages") or []):
        # Provimux writes the hour for a Claude login whose request names no lifetime
        if profile.get("through") == "provimux" and route == "claude-subscription":
            return "long"
        return ck.get("cacheRetention", "short")   # the keeper's default since 0.15.0
    return "short"


def write_lifetime(entry, level):
    """The lifetime in seconds a request of this level writes on this entry."""
    provider = entry["ref"].split("/", 1)[0]
    if provider in PI_LEVEL_S:
        return PI_LEVEL_S[provider][level]
    options = (entry.get("retention") or {}).get("options") or []
    o = next((o for o in options if o["profile"] == level and o["retention_s"]), None)
    if o:
        return o["retention_s"]
    levels = WP.write_lifetimes(entry)
    return (levels[0] if level == "short" else levels[-1]) if levels else None


def keep_warm_minutes(profile):
    """pi-cache-keeper's keep-warm window for the arm, 0 where it does not keep warm."""
    if "pi-cache-keeper" not in (profile.get("packages") or []):
        return 0
    return ((profile.get("settings") or {}).get("cacheKeeper") or {}).get("keepWarmMinutes") or 0


# What pi-cache-keeper also logs on an arm it then keeps warm: the first answer had no cache to read yet, and the
# scratch gateway had not answered yet as Pi started.
KEEP_WARM_NOT_YET = ("the last answer did not use the prompt cache",
                     "the Provimux gateway is rebinding or has not confirmed protocol 3")


def keep_warm_refusal(log):
    """Why pi-cache-keeper will not keep the arm's cache warm, in its own words from its log, or None: an idle period
    it left to Pi (`left`) or declined, for a reason that does not pass by itself."""
    refused = [str(r.get("reason") or "no reason given") for r in read_rows(log)
               if r.get("event") == "warm" and r.get("action") in ("left", "declined")]
    return next((why for why in reversed(refused) if not why.startswith(KEEP_WARM_NOT_YET)), None)


def pi_cache_warming_mode(profile):
    """Pi 1.11.0's built-in cacheWarming mode for an arm ('idle' by default, 'streaming', or 'off')."""
    if profile.get("client") != "pi":
        return "off"
    mode = (profile.get("settings") or {}).get("cacheWarming", "idle")
    return mode if mode in ("idle", "streaming", "off") else "off"


def pi_warmer_ttl_s(profile, entry, level):
    """The promptCache TTL (seconds) Pi 1.11.0's catalog declares for `entry` at `level`, or None where Pi's catalog
    has none (anything other than direct Anthropic/Claude models in Pi 1.11.0) or warming is off."""
    if pi_cache_warming_mode(profile) == "off" or profile.get("through") == "provimux":
        return None
    provider, model = entry["ref"].split("/", 1)
    ttls = PI_WARMER_TTL_S.get(provider)
    if not ttls or not model.startswith("claude-"):
        return None
    return ttls.get(level)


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


def own_words(client, route, scenario, models):
    """Arm C as it would run, in one paragraph: the client, its folders, its command and its credential, by name."""
    settings, _ = WA.own_settings(client, scenario)
    if client == "claude":
        cred = "the plan's setup token" if route == "claude-subscription" else "the key"
        return (f"Claude Code: its own CLAUDE_CONFIG_DIR <work>/C/state (settings.json {{}}), HOME and TMPDIR; "
                f"`claude -p --output-format stream-json --verbose --model <{models['main']} | {models['side']}> "
                f"--effort {scenario['thinking']} --permission-mode bypassPermissions` with --session-id, then --resume, "
                f"per session; {cred} in <work>/C/state/{WA.OWN_LOGIN[route][0]} only (mode 600, deleted when the day "
                "ends); sandbox-exec with the Keychain barrier")
    cred = ("the plan's login copied into <work>/C/state/auth.json (mode 600), copied back if Codex refreshes it"
            if route == "codex-subscription" else "the key in <work>/C/state/auth.json only (mode 600, deleted when "
                                                  "the day ends; attempted: OpenAI refused Codex on this "
                                                  "organisation's keys before)")
    return (f"the Codex CLI: its own CODEX_HOME <work>/C/state (config.toml {json.dumps(settings)}), HOME and "
            f"TMPDIR; `codex exec --json --dangerously-bypass-approvals-and-sandbox -m <{models['main']} | "
            f"{models['side']}> -`, then `codex exec resume <thread>`, per session; {cred}; sandbox-exec; no compact "
            "command in `codex exec`: a compact step is recorded as not sent")


def print_plan(args, scenario, plan, checks, out=print):
    s = plan["schedule"]
    out(f"Scenario {scenario['_name']} (sha256 {scenario['_sha256'][:12]}), route {args.route}, "
        f"main {plan['models']['main']}, side {plan['models']['side']}"
        + ("" if args.side_model else " (the side model by default)"))
    if plan.get("pilot"):
        out(f"Pilot {plan['run_id']}: arm C alone, the scenario's first work block ({len(scenario['steps'])} steps); "
            f"work folder {plan['workdir']}; its raw files stay there (a pilot is not a run); its rate goes to "
            "<client-home>/workday/pilots.jsonl, private")
    else:
        out(f"Run {plan['run_id']}: work folder {plan['workdir']}; raw files into "
            f"{os.path.relpath(plan['results'], ROOT)}")
    out("")
    out("1. The schedule (Europe/Bucharest):")
    if isinstance(s, str):
        out(f"   refused: {s}")
    else:
        for (sid, t), st in zip(s["steps"], scenario["steps"]):
            out(f"   {D.local(t):%H:%M}  {sid:<12} {st['session']:<5} {st['kind']}")
        out(f"   nothing is sent from {D.local(s['end']):%H:%M}")
    out("2. The arms and their pins:")
    for a in plan["arms"]:
        p = profile_of(scenario, a)
        out(f"   {a:<4} {p['label']}; settings {json.dumps(p['settings']) if p['settings'] else 'none changed'}")
        if p["client"] == "own" and args.route in WA.OWN_CLIENT:
            client = WA.OWN_CLIENT[args.route]
            out("        " + own_words(client, args.route, scenario, plan["models"]))
        elif WA.is_direct(p):
            if WA.keeps_codex_warm(p, args.route):
                out(f"        and {json.dumps(WA.CODEX_KEEPER_SETTINGS)}")
            out(f"        its credential in <work>/{a}/agent/auth.json only (mode 600, never a refresh token, deleted "
                "when the day ends)")
    for a, why in plan["not_run"]:
        out(f"   {a:<4} not run: {why}")
    if isinstance(plan["pins"], str):
        out(f"   pins refused: {plan['pins']}")
    else:
        for pin in plan["pins"]:
            out(f"   {pin.name}@{pin.version} ({pin.kind}, {pin.integrity[:22] if pin.integrity else 'no integrity'}…) "
                f"for {', '.join(pin.used_by)}")
    out("3. The entries from providers.dev:")
    pr = plan["prices"]
    if not pr:
        err = plan.get("prices_error")
        out(f"   none read ({err})" if err else "   none read")
    else:
        out(f"   dataset {pr['dataset_version']}, generated {pr['generated_at']}, read {pr['read_at']}")
        for e in pr["entries"]:
            rates = ", ".join(f"{r['meter']}{'/' + str(r['lifetime_s']) + 's' if r['lifetime_s'] else ''} "
                              f"{r['usd_per_million']}" for r in e["rates"])
            tiers = "; ".join(f"above {t['input_tokens_above']:,}: dearer" for t in e["tiers"])
            out(f"   {e['ref']} ({e['billing']}): {rates} $/M; {tiers or 'no tiers'}; safe short "
                f"{e['cache_short_s']} s, long {e['cache_long_s']} s")
    out("4. The price:")
    est = plan["estimate"]
    if not est:
        out("   not known (no reference run or no prices)")
    elif est["refused"]:
        out(f"   refused: {est['refused']}")
    else:
        for a, v in est["per_arm"].items():
            life = ", ".join(f"{k} {'unknown' if s is None else f'{s:g} s'}" for k, s in v["lifetime_s"].items())
            out(f"   {a:<4} expected ${v['expected']:.2f}, ceiling ${v['ceiling']:.2f}  (level {v['level']}, lifetime "
                f"in effect {life}; refreshes {v['refreshes']['expected']}/{v['refreshes']['ceiling']}, cold "
                f"{v['cold']['expected']}/{v['cold']['ceiling']})" + (f"; {v['marked']}" if v["marked"] else ""))
        out(f"   all  expected ${est['expected']:.2f}, ceiling ${est['ceiling']:.2f}  ({est['method']})")
        if est.get("unknown"):
            out(f"   caveat: {est['unknown']} request(s) of the reference have no known cost (a client's own compaction "
                "without usage): they are in neither figure")
        out(f"   recommended --ceiling-usd {est['recommended']:.2f} (the ceiling x {CEILING_HEADROOM:g}). The day stops "
            "the moment its priced spend reaches --ceiling-usd; what can pass it is the requests in flight then, at "
            "most one per arm session")
    out("5. The guards:")
    for name, ok, words in checks:
        out(f"   {'ok     ' if ok else 'REFUSED'} {name}: {words}")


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


# --- the day (from run 1's day.py) ----------------------------------------------------------------------------------

def arm_files_stat(workdir, arm):
    """What the spend of an arm is priced from, as (name, size, mtime) of its records' and its extension's files."""
    out = []
    for sub in ("records", "agent"):
        d = os.path.join(workdir, arm, sub)
        for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if f.endswith(".jsonl"):
                try:
                    st = os.stat(os.path.join(d, f))
                except OSError:
                    continue
                out.append((sub, f, st.st_size, st.st_mtime_ns))
    return tuple(out)


def priced_spend(workdir, arms, scenario, models, route, prices):
    """What the run's requests have cost so far, in dollars: every arm's recorder rows, its client's compactions and
    its extension's refreshes in the work folder, priced from the run's snapshot as the report prices them
    (harness/workday_report.py's requests_of). Raises when a request cannot be priced."""
    import workday_report as WR
    provider = WP.ROUTE_PROVIDER[route]
    total = 0.0
    for a in arms:
        agent = os.path.join(workdir, a, "agent")
        logs = sorted(f for f in os.listdir(agent) if f.endswith(".jsonl")) if os.path.isdir(agent) else []
        arm = {"id": a, "extension_log": os.path.join(agent, logs[0]) if logs else None,
               "sessions": [{"session": s["id"], "model": models[s["role"]],
                             "entry": f"{provider}/{models[s['role']]}"} for s in scenario["sessions"]]}
        rows, _ = WR.requests_of(os.path.join(workdir, a, "records"), prices, arm)
        # a client's own compaction without usage has no known cost (null, in no total, as in the report)
        total += sum(r["usd"] for r in rows if r["usd"] is not None)
    return total


def _accepts_kw(callable_obj, name):
    try:
        params = inspect.signature(callable_obj).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        (p.name == name and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY))
        or p.kind == inspect.Parameter.VAR_KEYWORD
        for p in params
    )


def critical_alert(title, message, run_id=None, popen=None):
    """Fire-and-forget critical macOS alert via /usr/bin/osascript (never blocks, never raises)."""
    if popen is None and sys.platform != "darwin":
        return None
    if run_id:
        message = f"Run {run_id}: {message}"
    argv = [
        "/usr/bin/osascript",
        "-e", "on run argv",
        "-e", "display alert (item 1 of argv) message (item 2 of argv) as critical giving up after 10800",
        "-e", "end run",
        title,
        message,
    ]
    spawn = popen or subprocess.Popen

    def _run():
        try:
            p = spawn(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            wait = getattr(p, "wait", None)
            if callable(wait):
                wait()
        except Exception:  # noqa: BLE001 - alert must never interrupt the run
            pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def alert_unexpected_exit(arm, name, detail, run_id=None, popen=None):
    return critical_alert(f"Workday Pi exited unexpectedly ({arm}/{name})",
                          f"[{arm}/{name}] Pi exited unexpectedly ({detail}). "
                          "No auto-restart — remaining steps on this session will fail.", run_id, popen)


def alert_keep_warm_refused(arm, step, why, run_id=None, popen=None):
    return critical_alert(f"Workday keep-warm refused ({arm})",
                          f"[{arm}] pi-cache-keeper refused keep-warm after {step}: {why}. "
                          "The arm goes on without its refreshes.", run_id, popen)


class Day:
    """One run's day: its schedule, the arms' records, the stop at the end, on a subscription the plan's meter
    (`meter`, a DayMeter), whose reserve stops it too, and on a key the approved ceiling (`ceiling_usd`), held by a
    plain monitor: a step (a message, a recall question, a compaction) is sent only while the priced spend so far is
    below the ceiling, and every request is priced as it is recorded (each session calls `watch_spend`; the spend is
    also read every SPEND_EVERY_S for a refresh an extension sends between the steps). The moment the spend reaches
    the ceiling every session is aborted and the day stops, as a stop. What can pass the ceiling is the requests
    already in flight then: at most one per arm session, as a session sends one request at a time.

    A failure is written to the public steps.jsonl by its category and HTTP status only (workday_schema's
    public_failure); the provider's or the client's own words go to `private` (<client-home>/workday/<run>/
    failures.jsonl), never to a public file."""

    stop_reason = None
    meter = None
    meter_header = None
    meter_arms = ()
    ceiling_usd = None
    on_unexpected_exit = None
    on_keep_warm_refused = None
    swept = False
    done = False

    def __init__(self, scenario, sched, workdir, models, route, tools, credential, gateway, records, day=None,
                 session_class=None, clock=time.time, sleep=None, meter=None, own_session_class=None,
                 ceiling_usd=None, prices=None, spend=None, private=None, meter_header=None, meter_arms=(),
                 on_unexpected_exit=None, on_keep_warm_refused=None):
        self.s, self.sched, self.workdir, self.models, self.route = scenario, sched, workdir, models, route
        self.tools, self.credential, self.gateway, self.records = tools, credential, gateway, records
        self.day = day or D.Day(sched["t0"])
        self.session_class = session_class or WA.PiSession
        self.own_session_class = own_session_class or session_class or WA.own_session_class(route)
        self.on_unexpected_exit = on_unexpected_exit
        self.on_keep_warm_refused = on_keep_warm_refused
        self.clock = clock
        self.wake = threading.Event()
        self.sleep = sleep or (lambda s: self.wake.wait(s))
        self.meter = meter
        self.meter_header = meter_header
        self.meter_arms = tuple(meter_arms) if meter_arms else tuple(records)
        self.meter_scan_lock = threading.Lock()
        self.meter_seen_at = {}     # recorder path: (last_t, seen (reading, reset_at) at last_t)
        self.meter_file_stat = {}   # recorder path: (st_size, st_mtime_ns)
        self.stop_reason = None
        self.meter_done = set()
        self.live = []
        self.swept = False
        self.done = False
        self.lock = threading.Lock()
        why = ceiling_problem(ceiling_usd)
        if why:
            raise SystemExit(why)
        self.ceiling_usd, self.prices = ceiling_usd, prices
        self.spend = spend
        self.private = private
        self.stop_public = None
        self.spend_lock = threading.Lock()
        self.priced = {}        # arm: (the stat of its files, their dollars): an arm whose files did not move
        self.log = os.path.join(workdir, "day.log")
        self.at = dict(sched["steps"])
        self.questions = {q["id"]: q for q in scenario["recall"]["questions"]}
        self.break_before = {b["before_step"]: b for b in scenario["breaks"]}
        self.break_after = {b["after_step"]: b for b in scenario["breaks"]}

    def say(self, *a):
        with self.lock:
            say(*a, log=self.log)

    def private_row(self, row):
        """A provider's or a client's own words, into the run's private failures.jsonl (never a public file)."""
        if self.private:
            private_write_row(os.path.join(self.private, "failures.jsonl"), row)

    def jappend(self, path, obj):
        with self.lock:
            with open(path, "a") as f:
                f.write(json.dumps(obj) + "\n")

    def ended(self):
        return self.done or self.stop_reason is not None or self.clock() >= self.sched["end"] or not self.day.may_send()

    STOPS = {"ceiling": "the day stopped at its dollar ceiling", "unpriced": "the day stopped: its spend could not "
             "be priced", "meter": "the day stopped at the plan's meter"}

    def stop(self, reason, kind="meter"):
        """The run stops (the plan's meter reached the reserve, or could not be read; the ceiling): nothing more is
        sent, every turn still running is aborted, a session opened later is aborted as it opens, and every step left
        is skipped. The log says `reason`; the public files say the stop's fixed sentence (STOPS[kind])."""
        with self.lock:
            if self.stop_reason is not None:
                return
            self.stop_reason = reason
            self.stop_public = self.STOPS[kind]
            self.swept = True
            live = list(self.live)
        self.say(f"the run stops: {reason}; aborting any turn still running")
        for sess in live:
            getattr(sess, "abort", lambda: None)()
        self.wake.set()

    def enlist(self, sess):
        """A session joins the day's live ones, its recorded requests watched by the spend and meter monitors; once
        the end or a stop has swept them, it is aborted at once."""
        if self.ceiling_usd is not None or (self.meter is not None and self.meter_header):
            sess.on_request = self.watch_spend
        with self.lock:
            self.live.append(sess)
            late = self.swept
        if late:
            getattr(sess, "abort", lambda: None)()
        return sess

    # --- the ceiling and meter monitors -----------------------------------------------------------------------------

    def spent(self):
        """The priced spend so far: each arm's files priced again only when they moved."""
        if self.spend is not None:
            return self.spend()
        total = 0.0
        for a in self.records:
            sig = arm_files_stat(self.workdir, a)
            if self.priced.get(a, (None,))[0] != sig:
                self.priced[a] = (sig, priced_spend(self.workdir, [a], self.s, self.models, self.route, self.prices))
            total += self.priced[a][1]
        return total

    def scan_recorder_meters(self, header=None, arms=()):
        """Read new plan-meter header rows from non-C arms' recorder files, deduplicated per file.
        Returns why the run stops, or None."""
        if self.meter is None:
            return None
        header = self.meter_header if header is None else header
        if not header:
            return self.meter.stopped
        arms = tuple(arms) if arms else (self.meter_arms or tuple(self.records))
        stop_why = None
        with self.meter_scan_lock:
            if self.meter.stopped:
                return self.meter.stopped
            for a in arms:
                if a.split(".")[0] == "C":
                    continue
                rec = os.path.join(self.workdir, a, "records")
                for name in (sorted(os.listdir(rec)) if os.path.isdir(rec) else []):
                    if not name.endswith("-recorder.jsonl"):
                        continue
                    path = os.path.join(rec, name)
                    try:
                        st = os.stat(path)
                    except OSError:
                        continue
                    sig = (st.st_size, st.st_mtime_ns)
                    if self.meter_file_stat.get(path) == sig:
                        continue
                    last_t, seen_keys = self.meter_seen_at.get(path, (None, set()))
                    for t, v, reset in WA.meter_readings(path, header):
                        key = (v, reset)
                        if last_t is not None and (t < last_t or (t == last_t and key in seen_keys)):
                            continue
                        if last_t is None or t > last_t:
                            last_t, seen_keys = t, {key}
                        else:
                            seen_keys.add(key)
                        why = self.meter.see(v, reset, f"{a}'s answers", "an answer", t)
                        if why:
                            self.meter_seen_at[path] = (last_t, seen_keys)
                            stop_why = why
                            break
                    if stop_why:
                        break
                    if last_t is not None:
                        self.meter_seen_at[path] = (last_t, seen_keys)
                    self.meter_file_stat[path] = sig
                if stop_why:
                    break
            if stop_why is None:
                return self.meter.stopped
        self.stop(stop_why)
        return stop_why

    def watch_spend(self):
        """The monitor: scans recorder plan-meter headers on a subscription, and when a dollar ceiling is set, prices
        the spend now (a request was just recorded, or the poll); at or past either limit, or when spend cannot be
        priced, the day stops and every session is aborted. Returns why it stopped, or None."""
        if self.stop_reason is not None:
            return self.stop_reason
        if self.meter is not None:
            why = self.scan_recorder_meters()
            if why:
                return why
        if self.ceiling_usd is None:
            return self.stop_reason
        with self.spend_lock:
            if self.stop_reason is not None:
                return self.stop_reason
            try:
                spent = self.spent()
            except (Exception, SystemExit) as e:  # noqa: BLE001 - unpriced spend cannot be held to a ceiling
                why, kind = f"the spend so far could not be priced ({str(e)[:200]}): the ceiling cannot be kept", \
                    "unpriced"
            else:
                if spent < self.ceiling_usd:
                    return None
                why, kind = f"the ceiling: ${spent:.2f} spent reaches --ceiling-usd {self.ceiling_usd:.2f}", "ceiling"
        self.stop(why, kind)
        return why

    def admit(self):
        """Before a step is sent: the priced spend so far must be below the ceiling. Returns why not, or None."""
        return self.watch_spend()

    def spend_poll(self):
        """Every SPEND_EVERY_S until the day ends: the monitor, for what no session reports as it records it (an
        extension's refreshes between the steps, or Pi recorder limit headers without arm C)."""
        while not self.ended():
            self.sleep(SPEND_EVERY_S)
            if self.ended() or self.watch_spend():
                break

    def meter_point(self, where):
        """The meter at a named point (a break's start or end, the poll), once per point across the arms."""
        if self.meter is None:
            return
        with self.lock:
            if where in self.meter_done:
                return
            self.meter_done.add(where)
        why = self.scan_recorder_meters() or self.meter.read(where) or self.meter.stopped
        if why:
            self.stop(why)

    def meter_seen(self, reading, reset_at, source):
        """A reading an answer carried (arm C's client): the private meter, and the stop at the reserve."""
        if self.meter is None:
            return
        why = self.meter.see(reading, reset_at, source)
        if why:
            self.stop(why)

    def meter_poll(self, header=None, arms=()):
        """Every METER_EVERY_S until the day ends: a fresh reading, and any new readings Pi's recorders kept from the
        answers' headers."""
        n = 0
        while not self.ended():
            self.sleep(METER_EVERY_S)
            if self.ended():
                break
            n += 1
            if self.scan_recorder_meters(header, arms):
                break
            self.meter_point(f"poll {n}")

    def settings_check(self, arm, where):
        rec = self.records[arm]
        path = rec.get("settings_path") or os.path.join(self.workdir, arm, "agent", "settings.json")
        now = WA.sha256_file(path) if os.path.exists(path) else None
        row = {"at": iso(self.clock()), "where": where, "sha256": now, "same": now == rec["settings_sha256"]}
        self.jappend(os.path.join(self.workdir, arm, "records", "settings-checks.jsonl"), row)
        if not row["same"]:
            self.say(f"[{arm}] the settings file changed ({where}): the arm is partial from here")

    def keep_warm_check(self, arm, step):
        """After an arm's first answered step: a day.log warning and an alert when pi-cache-keeper refused to keep
        its cache warm, which would otherwise show only in the report, after the day."""
        why = keep_warm_refusal(os.path.join(self.workdir, arm, "agent", "cache-keeper.jsonl"))
        if why is None:
            return
        self.say(f"[{arm}] WARNING: pi-cache-keeper refused keep-warm after {step}: {why}")
        if self.on_keep_warm_refused is not None:
            self.on_keep_warm_refused(arm, step, why)

    def open_session(self, arm, name):
        profile = profile_of(self.s, arm)
        role = next(x["role"] for x in self.s["sessions"] if x["id"] == name)
        arm_dir = os.path.join(self.workdir, arm)
        if profile["client"] == "own":
            client = WA.OWN_CLIENT[self.route]
            env = WA.own_env(arm_dir, self.route, os.path.dirname(self.tools[client]))
            sess = self.own_session_class(arm, name, self.models[role], env, arm_dir, self.workdir,
                                          self.tools[client], self.s["thinking"], say=self.say, day=self.day,
                                          meter=self.meter_seen, clock=self.clock, credential=self.credential)
            return self.enlist(sess)
        env = WA.arm_env(arm_dir, profile, os.path.dirname(self.tools["pi"]), self.gateway)
        model = WA.pi_model(profile, self.route, self.models[role])
        kw = dict(say=self.say, day=self.day)
        if _accepts_kw(self.session_class, "on_unexpected_exit"):
            kw["on_unexpected_exit"] = self.on_unexpected_exit
        if _accepts_kw(self.session_class, "day_ended"):
            kw["day_ended"] = self.ended
        sess = self.session_class(arm, name, model, env, arm_dir, self.workdir, self.tools["pi"], self.s["thinking"],
                                  **kw)
        return self.enlist(sess)

    RUN1_KIND = {"message": "msg", "recall": "msg", "compact": "compact"}

    def skipped(self, arm, st, rec, why=None):
        why = why or self.stop_public or "the day's end (no request after it)"
        self.jappend(rec, {"arm": arm, "id": st["id"], "to": st["session"], "kind": self.RUN1_KIND[st["kind"]],
                           "recall": st["kind"] == "recall", "question": st.get("question"), "skipped": why})

    def send(self, arm, sess, st, rec):
        """One step, and its line of steps.jsonl in run 1's shape: id, to, kind (msg or compact), recall,
        scheduled, t_sent, t_first, t_done (POSIX seconds), ok, context, tokens, cost, answer; plus the question."""
        if self.ended():
            self.skipped(arm, st, rec)
            return None
        if self.admit():
            self.skipped(arm, st, rec)
            return None
        t_sent = self.clock()
        if self.meter is not None:
            self.meter.sent()
        try:
            first, out, ok = sess.step(st["kind"], st.get("text"))
        except WA.NotSent as e:     # the gate just before the client: nothing reached it
            self.skipped(arm, st, rec, self.stop_public or str(e))
            self.say(f"[{arm}] {st['id']} not sent: {e}")
            return None
        except Exception as e:  # noqa: BLE001
            first, out, ok = None, f"ERROR {e}", False
        t_done = self.clock()
        error = None
        if not ok:      # its category in public, its own words in private
            words = getattr(sess, "last_error", None) or (out or "")[:2000] or "no answer"
            error = WS.public_failure(words)
            self.private_row({"arm": arm, "step": st["id"], "at": iso(t_done), "category": error, "words": words})
            self.say(f"[{arm}] step {st['id']} failed: {error}")
            out = ""
        ctx = {}
        try:
            ctx = sess.context()
        except Exception:  # noqa: BLE001
            pass
        planned = self.at.get(st["id"])
        self.jappend(rec, {"arm": arm, "id": st["id"], "to": st["session"], "kind": self.RUN1_KIND[st["kind"]],
                           "recall": st["kind"] == "recall", "question": st.get("question"),
                           "scheduled": round(planned, 1) if planned else None, "t_sent": round(t_sent, 3),
                           "t_first": round(first, 3) if first else None, "t_done": round(t_done, 3), "ok": ok,
                           **ctx, "answer": (out or "")[:20000], **({"error": error} if error else {})})
        self.say(f"[{arm}] {st['id']} {'ok' if ok else 'FAILED'} {t_done - t_sent:.0f}s context={ctx.get('context')}")
        return ok

    def run_arm(self, arm):
        """The arm's day, as run 1's: every step at its time or once the previous one settled; after a step during
        which the main session compacted, the scenario's after-compaction questions at once, as r-cmp-<n>@after-<step>
        (recall), before anything else."""
        rec = os.path.join(self.workdir, arm, "records", "steps.jsonl")
        sessions, seen = {}, {}
        profile = profile_of(self.s, arm)
        own = profile["client"] == "own"
        keep_warm_unchecked = keep_warm_minutes(profile) > 0
        never = None
        try:
            for step in self.s["steps"]:
                name = step["session"]
                if never:
                    self.skipped(arm, step, rec, "the arm never started")
                    continue
                wait = self.at[step["id"]] - self.clock()
                if wait > 0 and not self.ended():
                    self.sleep(min(wait, max(0.0, self.sched["end"] - self.clock())))
                if step["id"] in self.break_before:
                    self.meter_point(f"after the break {self.break_before[step['id']]['id']}")
                    self.settings_check(arm, f"after the break {self.break_before[step['id']]['id']}")
                if self.ended():
                    self.skipped(arm, step, rec)
                    continue
                if name not in sessions:
                    sessions[name] = self.open_session(arm, name)
                    seen[name] = 0
                sess = sessions[name]
                ok = self.send(arm, sess, step, rec)
                if own and ok is False and not any(getattr(s, "answered", 1) for s in sessions.values()):
                    words = getattr(sess, "refusal", lambda: None)()
                    if words:
                        public = WS.public_failure(words)
                        never = {"reason": public.split(" ")[0], "evidence": public}
                        self.private_row({"arm": arm, "step": step["id"], "at": iso(self.clock()),
                                          "category": public, "words": words, "never_started": True})
                        self.records.setdefault(arm, {})["not_run"] = never
                        self.say(f"[{arm}] never started: {never['reason']}")
                        continue
                if ok and name == "main" and keep_warm_unchecked:
                    keep_warm_unchecked = False
                    self.keep_warm_check(arm, step["id"])
                if step["id"] in self.break_after:
                    self.meter_point(f"at the break {self.break_after[step['id']]['id']}")
                n = len(sess.compactions)
                if name == "main" and n > seen[name]:
                    for i, qid in enumerate(self.s["recall"]["after_compaction"], 1):
                        self.send(arm, sess, {"id": f"r-cmp-{i}@after-{step['id']}", "session": "main",
                                              "kind": "recall", "question": qid,
                                              "text": self.questions[qid]["text"]}, rec)
                    n = len(sess.compactions)
                seen[name] = n
        finally:
            for sess in sessions.values():
                sess.close()
            self.settings_check(arm, "the end")
            self.say(f"[{arm}] done")

    def stop_at_end(self):
        """The day-end watchdog: at the end, every turn still running is aborted, and so is any session that opens
        after this sweep (enlist)."""
        while not self.done and self.stop_reason is None and self.clock() < self.sched["end"]:
            self.sleep(max(0.0, self.sched["end"] - self.clock()))
        with self.lock:
            if self.done or self.stop_reason is not None:
                return
            self.swept = True
            live = list(self.live)
        self.say("the day's end: aborting any turn still running")
        for sess in live:
            getattr(sess, "abort", lambda: None)()

    def run(self, arms, meter_header=None):
        if meter_header is not None:
            self.meter_header = meter_header
        self.meter_arms = tuple(arms)
        bg = [threading.Thread(target=self.stop_at_end, daemon=True)]
        if self.ceiling_usd is not None or (self.meter is not None and self.meter_header):
            bg.append(threading.Thread(target=self.spend_poll, daemon=True))
        if self.meter is not None:
            bg.append(threading.Thread(target=self.meter_poll, args=(self.meter_header, arms), daemon=True))
        for t in bg:
            t.start()
        threads = [threading.Thread(target=self.run_arm, args=(a,), daemon=True) for a in arms]
        try:
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        finally:
            with self.lock:
                self.done = True
            self.wake.set()
            for t in bg:
                t.join()


def make_meter(route, reserve, private, g, clock=time.time, say=print, login=None, projected=None, fresh=None):
    """The run's DayMeter: on the Codex plan its fresh reader is the usage endpoint (with the login's access token);
    on the Claude plan it has none (its readings are the answers')."""
    if fresh is None and route == "codex-subscription" and login is not None:
        url = meter_limits(route).get("usage_url")
        if url:
            fresh = lambda: P.codex_usage(url, login)  # noqa: E731
    return DayMeter(route, reserve, private, fresh=fresh, clock=clock, say=say, projected=projected)


def day_projection(args, g, scenario, arms):
    """What the pilot projects the day to move the Codex plan's meter by (DayMeter's `projected`); None on another
    route, for the pilot itself, and with --skip-pilot (the reserve alone guards the day)."""
    if args.route != "codex-subscription" or getattr(args, "pilot", False) or getattr(args, "skip_pilot", False):
        return None
    return project_points(latest_pilot(g, args.route, args.model), scenario, arms)


def own_tokens(arm_dir):
    """The input tokens (uncached, read and written) arm C's requests carried, from its recorder files: a pilot's
    size, which its rate is per."""
    total = 0
    rec = os.path.join(arm_dir, "records")
    for name in (sorted(os.listdir(rec)) if os.path.isdir(rec) else []):
        if name.endswith("-recorder.jsonl"):
            for r in read_rows(os.path.join(rec, name)):
                u = r.get("usage") if r.get("ev") == "answer" else None
                if isinstance(u, dict):
                    total += int(u.get("input_tokens") or 0) + (int(u.get("cache_read_input_tokens") or 0)
                                                                + int(u.get("cache_creation_input_tokens") or 0)
                                                                if "cache_read_input_tokens" in u else 0)
    return total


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
