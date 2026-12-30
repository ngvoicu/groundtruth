"""The working-day runner's scenario, its clock, what each arm's profile asks for, and the guards of a run
(docs/benchmark/working-day.md, sections 2, 3.3 and 3.4), with the dry run's page that shows them. Nothing here sends a
request. harness/workday.py is the command; it holds what its tests replace (`guards`, `claim`, `find_reference`) and
the run's ledger with the two guards that read it."""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import day as D  # noqa: E402
import parity as P  # noqa: E402
import workday_arms as WA  # noqa: E402
import workday_price as WP  # noqa: E402

PLAN_DIR = os.path.join(ROOT, "plan", "workday")
RESULTS = os.path.join(ROOT, "results", "workday")
KEY_ROUTES = ("openai-api", "anthropic-api", "openrouter")
SUBSCRIPTION_ROUTES = {"claude-subscription": "claude", "codex-subscription": "codex"}
LATE_START_S = 120                # the arms must be ready by the start: later than this, the run does not start
OWN_CLIENT_STATE = {"claude-subscription": ("claude-code", "oauth-token"), "codex-subscription": ("codex-cli", "auth.json")}
CEILING_HEADROOM = 1.3            # the --ceiling-usd the dry run recommends: its ceiling times this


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


def guard_day_rule(sched, now, go):
    """The day rule and the scenario's clock; for --go the start must lie ahead (the arms are built first)."""
    if isinstance(sched, str):
        return ("day rule", False, sched)
    words = (f"{sched['date']}: first step {sched['start']}, last {D.local(sched['last']):%H:%M}, nothing sent "
             f"from {D.local(sched['end']):%H:%M}")
    if go and sched["t0"] < now - LATE_START_S:
        return ("day rule", False, f"{words}; the start has passed")
    return ("day rule", True, words)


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


# --- what an arm's profile asks for: its lifetime, its level, Pi's cache warming ----------------------------------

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


# --- the dry run's page -------------------------------------------------------------------------------------------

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
