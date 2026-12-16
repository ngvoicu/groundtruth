#!/usr/bin/env python3
"""Cache parity: one window of one pair, its arms side by side in rounds (docs/cache-parity.md, sections 2 to 5).

A pair is one route, one model and one lifetime setting (plan/parity.json). A window measures it at one size with
its arms interleaved:

    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --dry-run     # sends nothing
    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --go          # the window
    python3 harness/parity.py --route codex-subscription --model gpt-6.2-sol --go --smoke  # the baselines only
    python3 harness/parity.py --route openai-api --model gpt-6.2-sol --arms pi --go --rounds 3 --max-requests 21
    python3 harness/parity.py gateway-down --scratch <G>/parity/<window>                    # after a crash

What one window does, in order:
1. **The guards, before anything is sent** (`Guards`): no port but 18500 to 18599, never 8317 or 8787 (refused in
   code: `check_port`); **only in the day**: a window starts from 08:00 to 20:00 local and is planned to end by 20:30,
   inside the owner's hours for the route where he gives them (`night_hours` in `OWNER_LIMITS`, checked with the day
   in one place: `allowed_hours`, `daytime_refusal`), so that it never meets a Team vs Solo round (they start at
   22:00), and it sends nothing after its end; not while the Team vs Solo round's lock folder exists (`team-vs-solo/runs/real-run.lock`), and
   that folder is looked for again before every request; on the Codex and Devin logins, not across the weekly night
   (Mondays 23:00 to Tuesdays 11:30, Bucharest) and not while a night holds its lock, and the window takes the login's
   night.py lock (`<G>/night-<date>/launch/<client>.json`) for as long as it runs; the meter limits of the owner's
   decision 2 (`OWNER_LIMITS`, which the plan file can only tighten), from a fresh reading of the meter before the
   setup (`Meter.take_fresh`, never a saved one). While the window runs, a **watcher** thread looks for the Team vs
   Solo lock every 5 s whatever the window is doing (a long session sends keep-warm requests while the window
   sleeps); when it appears it kills every child and the window ends as stopped (`Watcher`): a backstop, since the
   daytime rule keeps the two apart. A few bytes already in flight at that moment are accepted.
2. **The scratch gateway** (`Gateway`, for the `gw` arm): Provimux on 127.0.0.1 in its own folder under the window's
   scratch folder, request log on, one credential, the client key made for the window; the seven request-shaping
   settings copied from the live configuration (`copy_request_settings`: those keys only, never printed, recorded by
   name and one hash). Down at the end, always: the process, the credential and the client key. Its request log is
   never deleted by the run: it stays, private, in the window's scratch folder under <G>.
3. **The baselines** (each arm's own prompt, no block), and from them the sizes (`sizes_of`): `F`, the vendor
   client's floor (the largest baseline plus a 700-word block, rounded up to 1,000), `real` (24,000 or `F`), whether a
   `floor` window of its own is owed (F below three quarters of real), and the `small` sizes for Pi's arms.
4. **The controls**, which also size each arm (`size_arm`): primed at the target size, checked at 30 s; a priming
   outside 3% of the target is primed once more in a new session at the corrected length, and an arm still outside
   3% stops the window before any sample is primed; a cold control gets one more in a fresh session; an arm with
   both cold has no observable cache (the reference: the window ends).
5. **The meter** (`Meter`): from the fresh reading and the answers' meter header, the window projects the rest of
   its cost before the controls and before every block of rounds (window_requests and price: the dry run's own
   count) and does not prime past the week's share or up to the ceiling; any limit, quota or wait sign stops it, and
   a 5-minute write in a 1-hour pair (overage). A route whose header is not known has the smoke run only. Each
   request's ledger row is on disk before the request is sent (the client's own count added after it answers), and
   the meter is read again after the window: a window the provider's reset fell inside is charged its projected cost,
   in the new period.
6. **The rounds**: each primes one sample per arm and per age back to back (arm order rotated), at least 120 s
   apart; each sample is checked once at its age. With --small (the pair's first window), Pi's arms add the two small
   sizes at the oldest age. The long-session arms only in the rounds that keep at most 24 of their processes open at
   once (`fit_sessions`).
7. **The end**: every planned sample has one outcome (`counted`, `not counted` with its reasons, `not checked` or
   `not primed` with the reason sending stopped); the window's comparisons by harness/parity_rule.py.

**The request cap** (`--max-requests N`, `RequestCap`): the dry run's count is an estimate (window_requests: one
control priming and one re-send an arm), and a control primed again at its corrected length (step 4) or a second
control after a cold one adds up to 3 an arm. With the flag, every request (baseline, control, sample, check) is
counted in Window.call before anything is booked for it, under the window's lock: request N+1 is never sent. A
priming takes its check's slot with its own, so none is sent that its check cannot follow; at the cap the rounds prime
nothing more, the samples primed are still checked, and the window ends stopped (`request_cap` in its end line:
`max_requests`, `requests_sent`, `requests_refused_by_cap`). It counts one provider request a turn, so only Pi direct
arms are accepted, each Pi process held to one provider request (GT_MAX_CALLS=1). It is one command's ceiling: it
does not carry over to another window.

The arms are drivers (`Driver`): `own` the vendor's client (harness/clients.py's drivers), `pi` and `gw` Pi straight
to the provider and through the scratch gateway (as harness/codex_cache_ab.py), `session` the long session (task P5).
On a login every arm uses the own client's login: its access token only, handed to Pi and to the scratch gateway by
harness/handoff.py (Codex, Claude, Devin), so that only the own client ever refreshes it.

`gateway-down --scratch <window>` after a crash: the gateway's process, its credential, client key and configuration,
and the window's own login lock when the process that took it is gone.

The window's raw file (`<G>/parity/<window>/raw.jsonl`) and its console say equal / not equal, counts and hashes,
never a token, a key, a session id or a line of any configuration.
"""
import argparse
import concurrent.futures
import contextlib
import datetime as dt
import hashlib
import heapq
import inspect
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import ports  # noqa: E402  (8317 and 8787: sandbox rules, redirects refused)
import counting_rules as CR  # noqa: E402
import documented_ages as DA  # noqa: E402  (the owner's rule of 2026-11-29: each documented lifetime and the next age)
import parity_rule as R  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Bucharest")
except Exception:  # noqa: BLE001 - no tz database: the Mac's local time (the owner's Mac is in Bucharest)
    TZ = None

PLAN = os.path.join(ROOT, "plan", "parity.json")
FORBIDDEN_PORTS = (8317, 8787)          # the owner's live gateway, and a reserved one: never
PORT_RANGE = (18500, 18599)             # the scratch gateway's ports
REAL_TOKENS = 24000                     # the owner's decision 3; a route may set its own (`real_tokens` in the plan)
                                        # and REAL_TOKENS stays the unit the meter's rate is priced in
SMALL_TOKENS = (2900, 8400)             # Pi's own prompt plus 700 and 3,000 words (S2's and AB1's sizes)
MIN_BLOCK_TOKENS = 1700                 # a 700-word block: the smallest the harness has used
FLOOR_SHARE = 0.75                      # a floor row is measured apart only when F is below 3/4 of real
SIZE_TOLERANCE = 0.03                   # every arm's priming within 3% of its size's target
TOKENS_PER_WORD = 2.3                   # the first guess for the random block (AB2: 2.2 to 2.3); the control corrects it
ROUND_GAP_S = 120                       # rounds start at least this far apart
WATCH_S = 5.0                           # the watcher looks for the Team vs Solo lock this often
DAY_FIRST_START = (8, 0)                # a window starts from 08:00 ...
DAY_LAST_START = (20, 0)                # ... to 20:00 local ...
DAY_END = (20, 30)                      # ... and is planned to end by 20:30 (Team vs Solo's rounds start at 22:00)
MAX_OPEN_SESSIONS = 24                  # long-session processes open at once in a window (the chief, 2026-11-29)
MAX_CHECK_WORKERS = 12                  # bounded concurrency for due checks (prevents serial head-of-line blocking)
CONTROL_AGE_S = 30
ROUNDS = 12
REQUEST_TIMEOUT_S = 600                 # one client invocation at most; capped by the time left in the day
MIN_LEFT_S = 5                          # less than this before the day's end: nothing more is sent
# The planned end of a window (planned_span_s): its last check, not the lateness bound of a check (age x 1.1 + 90 s,
# which decides whether a check counts). Measured on 2026-11-30's three OpenAI-key windows (3 arms): the baselines and
# controls took 106 to 122 s before the first round, a round's primings 17 to 38 s, and the last check ended 2 to 4 s
# after it was due.
SETUP_S = 180                           # the baselines and the controls, before the first round
ROUND_SPREAD_S = 60                     # a round's primings, back to back
END_SLACK_S = 30                        # the last check's answer
CHECK = "Reply with OK only. Do not use any tools."
ARMS = ("own", "pi", "gw", "session", "session-keepwarm")   # the last: decision 6, Claude models only
GATEWAY_ARMS = ("gw", "session", "session-keepwarm")       # the arms through the scratch gateway
NIGHT_START = (0, 23, 0)                # Monday 23:00 ...
NIGHT_END = (1, 11, 30)                 # ... to Tuesday 11:30, Bucharest: the weekly night
LOGIN_CLIENT = {"codex-subscription": "codex", "claude-subscription": "claude", "devin": "devin",
                "meta-subscription": "muse"}
NIGHT_ROUTES = ("codex-subscription", "devin")   # the weekly night's logins

# The owner's decision 2 (2026-11-29). The plan file may tighten these, never loosen them.
# The owner's word of 2026-11-30 06:10: no measurement budgets any more ("we use everything"): the Codex plan's 10
# points and 60% ceiling and the Claude plan's 5 points a week are dropped. The meters are still read and recorded,
# and any limit, quota or wait sign still stops a window.
OWNER_LIMITS = {
    "codex-subscription": {},
    # The Claude plan has no hours of its own since the owner's word of 2026-11-29 ("measure anytime"): the day's
    # rule alone. A route's hours, should he give them again, are one key here: night_hours [from, to) local,
    # checked with the day's rule (allowed_hours).
    "claude-subscription": {},
    # Devin: no cap on its windows since the chief's decision of 2026-12-01 (D1, the owner's "no budgets"); its rate
    # (the plan's `rate`) and every limit, quota or wait sign still hold.
    "devin": {},
    # The Muse subscription (2026-12-02, the owner's "we have subscription"): no budget given; every limit, quota or
    # wait sign still stops a window.
    "meta-subscription": {},
}


def now_iso(t=None):
    return dt.datetime.fromtimestamp(t if t is not None else time.time(), dt.timezone.utc).isoformat(timespec="seconds")


def h12(s):
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def local(t):
    d = dt.datetime.fromtimestamp(t, dt.timezone.utc)
    return d.astimezone(TZ) if TZ else d.astimezone()


class Stop(Exception):
    """Sending stops: the reason is recorded, and every sample still owed is accounted for with it."""


class NotBuilt(SystemExit):
    """An arm or a route whose part is another task's (P3, P4, P5): refused before anything is sent."""


# --- the guards: ports ----------------------------------------------------------------------------------------------

def check_port(port):
    """The scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE."""
    if port in FORBIDDEN_PORTS:
        raise SystemExit(f"port {port} is refused (the owner's live gateway, or reserved)")
    if not PORT_RANGE[0] <= port <= PORT_RANGE[1]:
        raise SystemExit(f"port {port} is refused: the scratch gateway uses {PORT_RANGE[0]} to {PORT_RANGE[1]}")
    return port


def free_port(bind=None):
    """A free loopback port of PORT_RANGE (never a forbidden one)."""
    for port in range(PORT_RANGE[0], PORT_RANGE[1] + 1):
        if port in FORBIDDEN_PORTS:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            continue
        finally:
            s.close()
        return check_port(port)
    raise SystemExit(f"no free port from {PORT_RANGE[0]} to {PORT_RANGE[1]}")


# --- the plan -------------------------------------------------------------------------------------------------------

def pair_ages(route, model, ages_s, lifetime=None, documented_s=()):
    """The owner's rule (harness/documented_ages.py): the pair's ages, each documented lifetime of its route (or of
    the lifetime it asks) exactly, and the next age after each; the plan file's documented_s count as documented too.
    A result that still misses one is refused (require_documented). Returns (ages, documented lifetimes)."""
    options = {"ttl": lifetime} if lifetime else None
    ages, lifetimes = DA.plan_ages(ages_s, route, model, options=options, site_documented_s=tuple(documented_s))
    DA.require_documented(ages, lifetimes, who=f"parity {route} {model}")
    return ages, lifetimes


def load_plan(path=PLAN):
    with open(path) as f:
        plan = json.load(f)
    for route, r in plan["routes"].items():
        for arm in r["arms"]:
            if arm not in ARMS:
                raise SystemExit(f"plan: {route}: unknown arm {arm}")
        if r["reference"] not in r["arms"]:
            raise SystemExit(f"plan: {route}: the reference {r['reference']} is not one of its arms")
        for model, m in r["models"].items():
            # A model may have its own lifetimes and reference arm (Devin serves Anthropic's, OpenAI's and Google's
            # models; its CLI reports no cached tokens on GPT models, so their reference is the gateway's arm).
            if m.get("reference") and m["reference"] not in r["arms"]:
                raise SystemExit(f"plan: {route} {model}: the reference {m['reference']} is not one of its arms")
            for key, lt in list((m.get("lifetimes") or {}).items()) + list((r.get("lifetimes") or {}).items()):
                if lt.get("reference") and lt["reference"] not in (lt.get("arms") or r["arms"]):
                    raise SystemExit(f"plan: {route} {model} {key}: the reference {lt['reference']} is not one of its arms")
                for arm in lt.get("arms") or ():
                    if arm not in r["arms"]:
                        raise SystemExit(f"plan: {route} {model} {key}: arm {arm} is not one of the route's")
    return plan


def limits_of(plan, route):
    """The owner's limits for a route, tightened (never loosened) by the plan file's."""
    own = dict(OWNER_LIMITS.get(route, {}))
    given = (plan["routes"][route].get("meter") or {})
    out = dict(own)
    for k, v in given.items():
        if k in ("week_points", "start_below", "windows") and k in own:
            out[k] = min(own[k], v)
        elif k == "night_hours" and k in own:
            lo, hi = own[k]
            out[k] = [max(lo, v[0]), min(hi, v[1])]
        elif k not in own:
            out[k] = v
    return out


PI_NO_LEVEL = ("Pi arms: no level asked (no --thinking, no defaultThinkingLevel); Pi's default, effort medium, after "
               "pi-provimux learns the model's levels. The recorder counts each effort in the end line's efforts_sent")


def apply_pi_thinking(pair, pi_thinking):
    """--pi-thinking none: Pi's arms ask no thinking level (pair["pi_effort"] None); the own arm keeps the plan's
    (Muse Code `--reasoning-effort low`). 2026-12-03: through a Meta login pi-provimux registers the Muse models
    with no levels and refuses `pi -p --thinking low` on them before sending anything. Asking no level does not mean
    no reasoning field: Pi then applies its default. The first request goes with none (pi-provimux has no levels for
    the model yet); from its answer pi-provimux learns the levels, and every later request carries Pi's default,
    effort medium (the recorder rows of 2026-12-03). What each request carried is counted (efforts_sent)."""
    if not pi_thinking:
        return pair
    if pi_thinking != "none" or pair["route"] != "meta-subscription":
        raise SystemExit("--pi-thinking: `none` only, and on the Muse subscription only")
    pair["pi_effort"] = None
    return pair


def apply_reference(pair, reference, why):
    """--reference ARM --reference-why TEXT: the window's reference instead of the plan's, with the reason, recorded in
    the start line (`reference_why`). The plan's reference stays a compared arm; an arm whose controls are both cold is
    recorded as `no observable cache` and left out of the rounds (only the reference's stops the window). 2026-12-03,
    Muse Code caches its own system prompt but never the conversation (run H5 of 2026-11-07, and the day's
    controls), so the Muse windows compare against the gateway's arm."""
    if not reference:
        if why:
            raise SystemExit("--reference-why: only with --reference")
        return pair
    if not why or not why.strip():
        raise SystemExit("--reference: say why (--reference-why)")
    if reference not in pair["arms"]:
        raise SystemExit(f"--reference {reference}: not one of the window's arms ({', '.join(pair['arms'])})")
    pair["reference"], pair["reference_why"] = reference, why.strip()
    return pair


def efforts_of(r):
    """The reasoning efforts a driver's result says its requests carried, keep-warm requests included."""
    return list(r.get("efforts") or []) + [e for k in r.get("keep_warm") or [] for e in k.get("efforts") or []]


def pi_effort(pair):
    """The level Pi's arms ask: the plan's, or None under --pi-thinking none."""
    return pair["pi_effort"] if "pi_effort" in pair else pair["effort"]


def thinking_note(pair):
    """The start line's and the dry run's record of what each side asks, under --pi-thinking none (else None)."""
    if "pi_effort" not in pair:
        return None
    return f"own arm --reasoning-effort {pair['effort']}; {PI_NO_LEVEL}" if "own" in pair["arms"] else PI_NO_LEVEL


def pair_plan(plan, route, model, lifetime=None, size="real", arms=None, reference=None):
    """Everything a window of one pair needs, from the plan file and the owner's rule of ages."""
    if route not in plan["routes"]:
        raise SystemExit(f"plan: no route {route}")
    r = plan["routes"][route]
    if model not in r["models"]:
        raise SystemExit(f"plan: {route} has no model {model} ({', '.join(r['models'])})")
    m = r["models"][model]
    lifetimes = m.get("lifetimes") or r.get("lifetimes") or {"default": {}}
    key = lifetime or next(iter(lifetimes))
    if key not in lifetimes:
        raise SystemExit(f"plan: {route} {model} has no lifetime setting {key} ({', '.join(lifetimes)})")
    lt = lifetimes[key]
    asked = None if key == "default" else key
    # a lifetime may have its own reference (the Muse subscription's 24h: Muse Code cannot ask it, so the gateway's
    # arm, which asks it, is the reference)
    # --reference (apply_reference, which also asks why) stands for the plan's here: a window of that arm alone (the
    # account check of 2026-12-03's evening: one gw baseline) need not carry the plan's reference
    reference = reference or m.get("reference") or lt.get("reference") or r["reference"]
    documented = list(lt.get("documented_s", r.get("documented_s", ())))
    ages, documented = pair_ages(route, model, lt.get("ages_s", r.get("ages_s")), asked, documented)
    # The lifetime's arms; without --arms, its default_arms where it has them (the Claude plan's meter-bound windows
    # leave the long-session arms out since 2026-12-01: they run only in a window that names them, --arms)
    lt_arms = lt.get("arms") or r["arms"]
    default = lt.get("default_arms") or r.get("default_arms") or lt_arms
    pair_arms = [a for a in lt_arms if (a in arms if arms else a in default)]
    if reference not in pair_arms:
        raise SystemExit(f"{route}: the reference arm {reference} must be in the window")
    if size not in ("real", "floor"):
        raise SystemExit("--size: real or floor (the small sizes ride in the first window: --small)")
    # The route's realistic size: REAL_TOKENS unless the plan gives one (the Claude plan: 32,000 since 2026-11-30,
    # where Claude Code's 21.8k baseline left a 2.2k block at 24k and its check's constant ~1.8k rewrite made it cold)
    real = int(r.get("real_tokens", REAL_TOKENS))
    return {"real_tokens": real, "route": route, "model": model, "lifetime": asked, "effort": m.get("effort", "low"),
            "arms": pair_arms, "reference": reference, "ages_s": ages, "documented_s": documented,
            "expected": m.get("expected") or lt.get("expected") or r.get("expected"), "size": size,
            "small_arms": [a for a in r.get("small_arms", ["pi", "gw"]) if a in pair_arms],
            "small_models": r.get("small_models"), "small_once": bool(r.get("small_once")),
            "vendor_client": r.get("vendor_client"), "limits": limits_of(plan, route),
            # a route may keep the scratch gateway on Provimux's defaults (`gateway_settings`: the Muse subscription,
            # whose live configuration asks Meta for 24 hours on every request); a lifetime may ask its own (`ask`)
            "rate": r.get("rate"), "settings": r.get("gateway_settings", plan.get("gateway_settings", "default")),
            "gateway_add": r.get("gateway_add"), "ask": lt.get("ask"), "overnight": bool(lt.get("overnight"))}


def gateway_add_yaml(add, copied_names=()):
    """A route's own scratch-gateway settings (the plan's `gateway_add`: nested keys, scalar leaves), as YAML, and
    their dotted names. Refused when a copied setting has the same top-level section (two YAML roots of one name).
    The OpenAI key's: `upstream.codex.disable-codex-cloaking: true` (2026-11-30: with Codex's originator and User-Agent
    OpenAI takes an API-key request for Codex BYOK and refuses it for an organisation with the API-credits benefit)."""
    lines, names = [], []

    def walk(d, depth, path):
        for k, v in d.items():
            if k == "note":
                continue
            if isinstance(v, dict):
                lines.append("  " * depth + f"{k}:")
                walk(v, depth + 1, path + [k])
            else:
                lines.append("  " * depth + f"{k}: {json.dumps(v)}")
                names.append(".".join(path + [k]))
    walk(add or {}, 0, [])
    roots = {n.split(".")[0] for n in names}
    clash = sorted(n for n in copied_names if n.split(".")[0] in roots)
    if clash:
        raise SystemExit(f"--go: the route's own gateway settings and the copied {', '.join(clash)} share a section: "
                         "refused")
    return ("\n".join(lines) + "\n") if lines else "", names


def session_arms(arms):
    return [a for a in arms if a.startswith("session")]


def fit_sessions(rounds, ages_s, n_session_arms, gap=ROUND_GAP_S, cap=MAX_OPEN_SESSIONS, margin=120):
    """Which of `rounds` rounds (indexes from 0) carry the long-session arms' samples, so that no more than `cap`
    session processes are ever open at once (the chief's cap of 24): as many rounds as fit, spread evenly over the
    window. A sample's process is open from its round's start to its check (its age, plus `margin` for the checks
    before it and their wait). The other arms keep every round."""
    if not n_session_arms:
        return list(range(rounds))

    def peak(chosen):
        ev = []
        for i in chosen:
            for age in ages_s:
                ev += [(i * gap, n_session_arms), (i * gap + age + margin, -n_session_arms)]
        n = top = 0
        for _, d in sorted(ev):              # at the same moment a closing (negative) comes first
            n += d
            top = max(top, n)
        return top
    for k in range(rounds, 0, -1):
        chosen = sorted({int(round(j * (rounds - 1) / float(k - 1))) for j in range(k)}) if k > 1 else [0]
        if peak(chosen) <= cap:
            return chosen
    return []


def window_requests(pair, rounds=ROUNDS, small=False, target=None, controls=True, gap=ROUND_GAP_S):
    """The requests of one window by size, {tokens: n}: 3 per arm before the rounds (baseline, control priming and
    check, all priced at the target as a bound), then 2 per sample (a long-session arm only in the rounds that fit
    the cap of open sessions, fit_sessions), and the small sizes for Pi's arms at the oldest age. The one count the
    dry run, the live projection and the meter use."""
    out = {}
    target = target or pair.get("real_tokens", REAL_TOKENS)

    def add(t, n):
        if n:
            out[t] = out.get(t, 0) + n
    arms = pair["arms"]
    if controls:
        add(target, 3 * len(arms))
    sess = session_arms(arms)
    fit = len(fit_sessions(rounds, pair["ages_s"], len(sess), gap))
    for a in arms:
        add(target, (fit if a in sess else rounds) * len(pair["ages_s"]) * 2)
    if small:
        for t in SMALL_TOKENS:
            add(t, len(pair["small_arms"]) * rounds * 2)
    return out


def planned_span_s(ages_s, rounds, gap=ROUND_GAP_S, setup=SETUP_S):
    """Seconds from a window's start to its planned end: the setup, the rounds `gap` apart, the last round's primings,
    its oldest age, and the last answer. The one plan of the dry run, --go's daytime refusal and the extension."""
    return setup + max(rounds - 1, 0) * gap + ROUND_SPREAD_S + max(ages_s) + END_SLACK_S


def rounds_that_fit(ages_s, t0, end_by, gap=ROUND_GAP_S, most=ROUNDS):
    """The most rounds (up to `most`) a window started at t0 can run with its last check by end_by; 0 when none."""
    n = 0
    while n < most and t0 + planned_span_s(ages_s, n + 1, gap) <= end_by:
        n += 1
    return n


def price(requests_by_tokens, per_request):
    """Points of the plan's meter for requests by size, at `per_request` points for a request of REAL_TOKENS (Codex:
    about 0.018, 5.2), each priced by its size against that. The one pricing of the dry run and the live window."""
    return sum(n * per_request * t / float(REAL_TOKENS) for t, n in requests_by_tokens.items())


def requests_estimate(pair, rounds=ROUNDS, small=False):
    """Requests of one window (window_requests, added up)."""
    return sum(window_requests(pair, rounds, small).values())


# Each arm's control may take up to 3 primings and 2 re-sends (Window.size_arm) where the estimate counts 1 and 1.
CONTROL_EXTRA_REQUESTS = 3


def request_cap_refusal(pair):
    """Why `--max-requests` cannot hold this window, or None. The cap counts one provider request a driver turn, and
    only Pi direct can be held to that: the recorder ends Pi before a second request leaves (GT_MAX_CALLS=1). A vendor
    client may send several requests a turn, a long session sends keep-warm requests between turns, and the scratch
    gateway may retry upstream."""
    for arm in pair["arms"]:
        if arm != "pi":
            return f"--max-requests: arm {arm} cannot be held to one provider request a turn (only Pi direct)"
    return None


def points_estimate(pair, rounds=ROUNDS, small=False, target=None):
    """The window's projected points of the plan's weekly meter, where the plan file gives a rate: price() of
    window_requests(). None without a rate."""
    ppr = pair["limits"].get("points_per_request")
    if not ppr:
        return None
    return round(price(window_requests(pair, rounds, small, target), ppr), 2)


def small_allowed(pair, meter=None):
    """Why the small rows may not ride in this window, or None. The chief's decision of 2026-11-29 on the Codex plan:
    the small rows in one window only, Sol's, once (the size effect is shown by AB1 to AB3)."""
    models = pair.get("small_models")
    if models is not None and pair["model"] not in models:
        return (f"no small rows for {pair['model']} on {pair['route']}: only {', '.join(models) or 'none'} "
                "(the chief's decision of 2026-11-29)")
    if pair.get("small_once") and meter is not None and meter.small_done(pair["model"]):
        return f"the small rows of {pair['model']} on {pair['route']} were measured once already"
    return None


# --- the sizes (3.2) ------------------------------------------------------------------------------------------------

def vendor_floor(baselines):
    """F: the largest baseline among the pair's arms plus a 700-word block, rounded up to the next 1,000."""
    return int(math.ceil((max(baselines.values()) + MIN_BLOCK_TOKENS) / 1000.0) * 1000)


def sizes_of(baselines, has_vendor_client, real=REAL_TOKENS):
    """The sizes of a pair from its arms' baselines: F, real, whether a floor window is owed, the small sizes."""
    if not has_vendor_client:
        return {"vendor_floor": None, "real": real, "floor": "the small row (no vendor client)",
                "floor_window": False, "small": list(SMALL_TOKENS)}
    F = vendor_floor(baselines)
    apart = F < FLOOR_SHARE * real   # below three quarters: at three quarters the two sizes are too close (2026-11-29)
    return {"vendor_floor": F, "real": max(real, F), "floor": F if apart else "real stands for it",
            "floor_window": apart, "small": list(SMALL_TOKENS)}


def off_by(tokens, target):
    return abs(tokens - target) / float(target)


def words_for(target, baseline, tpw):
    return max(1, int(round((target - baseline) / tpw)))


# --- the settings copier (3.5, decision 5) --------------------------------------------------------------------------

# (section, child): a child name ending in "*" takes every child that starts with it
COPIED = (("requests", "payload"), ("upstream", "codex"), ("upstream", "claude"), ("client", "codex"),
          ("client", "claude"), ("multimedia", "disable-image-generation"), ("routing", "session-affinity*"))
CREDENTIAL_KEY = re.compile(r"^\s*-?\s*[\"']?(api[-_]?keys?|secret(?:[-_]key)?|password|authorization|access[-_]token|"
                            r"refresh[-_]token|client[-_]secret|bearer)[\"']?\s*:", re.I)


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _key(line):
    m = re.match(r"\s*([A-Za-z0-9_.\-]+)\s*:(?:\s|$)", line)
    return m.group(1) if m else None


def _no_comment(line):
    """A YAML line without its trailing comment (a `#` after a space, outside quotes)."""
    q = None
    for i, ch in enumerate(line):
        if q:
            if ch == q and (q == "'" or line[i - 1] != "\\"):
                q = None
        elif ch in "'\"":
            q = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i].rstrip()
    return line.rstrip()


def copy_request_settings(text, wanted=COPIED):
    """The request-shaping settings of a Provimux configuration, and nothing else: the seven keys of
    docs/cache-parity.md 3.5, each with its own block. Lines of any other section are skipped without being parsed or
    kept (api-keys, access, oauth, management, server, a proxy address). Comments are dropped. A copied block that
    names a credential key, or uses a YAML anchor or alias, is refused. Returns (yaml text, the names copied, sha12 of
    the text); prints nothing."""
    lines = text.splitlines()
    sections = {s for s, _ in wanted}
    out, names, i = {}, [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#") or _indent(line) > 0:
            i += 1
            continue
        sect = _key(line)
        i += 1
        if sect not in sections:
            continue  # not ours: its lines are skipped below without being read for anything but their indent
        children = [c for s, c in wanted if s == sect]
        child_indent = None
        while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#") or _indent(lines[i]) > 0):
            ln = lines[i]
            if not ln.strip() or ln.lstrip().startswith("#"):
                i += 1
                continue
            if child_indent is None:
                child_indent = _indent(ln)
            if _indent(ln) != child_indent:
                i += 1
                continue
            name = _key(ln)
            take = name and any(name == c or (c.endswith("*") and name.startswith(c[:-1])) for c in children)
            block = [ln]
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith("#")
                                      or _indent(lines[i]) > child_indent):
                if lines[i].strip() and not lines[i].lstrip().startswith("#"):
                    block.append(lines[i])
                i += 1
            if take:
                block = [_no_comment(b) for b in block]
                for b in block:
                    if CREDENTIAL_KEY.match(b) or re.search(r"(^|\s)[&*][A-Za-z0-9_]", b.split("#")[0]):
                        raise SystemExit(f"settings: {sect}.{name} holds a credential key or a YAML anchor: not copied")
                out.setdefault(sect, []).extend(" " * 2 + b[child_indent:] if child_indent != 2 else b for b in block)
                names.append(f"{sect}.{name}")
    text_out = "".join(f"{s}:\n" + "\n".join(v) + "\n" for s, v in out.items())
    return text_out, names, h12(text_out)


def read_request_settings(path, wanted=COPIED):
    """The live configuration's request-shaping settings, read line by line so that every other line is dropped as it
    is read, before anything parses or keeps it: the whole of every other section (`api-keys`, `access`, `oauth`,
    `management`, `server`, ...), and inside a copied section every other key with its block (`upstream.xai` and its
    key). A line is looked at for its first character (whether it starts a top-level key); a top-level line for
    whether it starts with the name of a copied section and a colon; a first-level line of a copied section for its
    key's name. Nothing else of a line is looked at, stored or handed on. The lines kept go to copy_request_settings,
    which checks them again (a credential key or a YAML anchor in a copied block is refused)."""
    children = {}
    for s_, c in wanted:
        children.setdefault(s_, []).append(c)
    kept, sect, child_indent, keep_child = [], None, None, False
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line[:1] not in (" ", "\t", "\r", "\n", "#", ""):
                sect = next((s_ for s_ in children if line.startswith(s_ + ":")), None)
                child_indent, keep_child = None, False
                if sect:
                    kept.append(line.rstrip("\r\n"))
                continue
            if sect is None:
                continue                       # a line of a section that is not copied: dropped unread
            body = line.lstrip(" ")
            if not body.strip() or body.startswith("#"):
                continue
            indent = len(line) - len(body)
            if child_indent is None:
                child_indent = indent
            if indent <= child_indent:         # a key of the copied section: kept, with its block, when it is named
                name = body.split(":", 1)[0].strip().strip("'\"")
                keep_child = any(name == c or (c.endswith("*") and name.startswith(c[:-1])) for c in children[sect])
            if keep_child:
                kept.append(line.rstrip("\r\n"))
    return copy_request_settings("\n".join(kept) + "\n", wanted)


# --- what runs beside the window: the Team vs Solo watcher, the children --------------------------------------------


def _env_without_gt_key(*drop_prefixes):
    """Copy os.environ without GT_KEY (or matching prefixes) for helper subprocesses."""
    return {k: v for k, v in os.environ.items() if k != "GT_KEY" and not k.startswith(drop_prefixes)}


def descendants(pid=None):
    """Every process under `pid` (default: this one), children first, from one `ps` listing."""
    me = pid or os.getpid()
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], env=_env_without_gt_key(), capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    kids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, todo = [], [me]
    while todo:
        for c in kids.get(todo.pop(0), []):
            if c not in found:
                found.append(c)
                todo.append(c)
    return found


def kill_children(pid=None, rounds=3):
    """SIGKILL to every process under this one (Pi's sessions and `pi -p` runs, the own clients, the scratch
    gateway: all are its children or theirs), and to the process group each leads (they start in groups of their
    own). Returns how many were signalled."""
    me = pid or os.getpid()
    hit = set()
    for _ in range(rounds):
        found = [d for d in descendants(me) if d != me]
        if not found:
            break
        for d in found:
            for kill in (lambda: os.killpg(d, signal.SIGKILL), lambda: os.kill(d, signal.SIGKILL)):
                try:
                    kill()
                    hit.add(d)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        time.sleep(0.1)
    return len(hit)


class Watcher:
    """The Team vs Solo lock, looked for every `every` seconds by a thread of its own, whatever the window is doing (a
    long session's process can send keep-warm requests while the window sleeps). When the lock appears: each
    `on_trip(reason)` (the clock wakes the window), then every child of this process is killed, and the window ends
    as stopped with `reason`. A backstop: the daytime rule keeps windows and rounds apart, and a few bytes a child
    had in flight at that moment are accepted."""

    def __init__(self, lock, every=WATCH_S, on_trip=(), kill=None, skip_when=None):
        self.lock, self.every = lock, every
        self.on_trip = list(on_trip)
        self.kill = kill or kill_children
        self.skip_when = skip_when
        self.reason = None
        self.killed = None
        self._stop = threading.Event()
        self._thread = None

    def check(self):
        if self.reason is None and self.lock and os.path.lexists(self.lock):
            if self.skip_when and self.skip_when():
                return None
            self.trip()
        return self.reason

    def trip(self):
        self.reason = "a Team vs Solo round took its lock: every child killed by the window's watcher"
        for f in self.on_trip:
            try:
                f(self.reason)
            except Exception:  # noqa: BLE001 - the children go down whatever a hook did
                pass
        self.killed = self.kill()

    def _run(self):
        while not self._stop.is_set():
            if self.check():
                return
            self._stop.wait(self.every)

    def start(self):
        self._thread = threading.Thread(target=self._run, name="tvs-watcher", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.every + 30)


# --- the scratch gateway (3.5) --------------------------------------------------------------------------------------

def sandbox_profile(scratch):
    home = os.path.realpath(os.path.expanduser("~"))
    return ('(version 1)(allow default)(deny file-write* (subpath "%s"))'
            '(allow file-write* (subpath "%s"))' % (home, os.path.realpath(scratch))) + ports.sandbox_rules()


class Gateway:
    """A Provimux of the window's own: 127.0.0.1, a port of PORT_RANGE, its folder under the scratch folder, request
    log on, one credential, a client key made for it. `settings`: the copied request settings (yaml text) or None for
    Provimux's defaults. `credential(folder)` writes the one credential file and returns its path."""

    def __init__(self, scratch, port, settings=None, credential=None, popen=None, binary="provimux", wait_s=60,
                 ready=None, upstream_key=None):
        self.scratch = os.path.abspath(scratch)
        self.port = check_port(port)
        self.dir = os.path.join(self.scratch, "pmx")
        self.settings, self.credential = settings, credential
        # a key route's one credential (P9): (provider group, base url, key), written into the configuration only
        self.upstream_key = upstream_key
        self.popen, self.binary, self.wait_s = popen or subprocess.Popen, binary, wait_s
        self.key = None
        self.proc = None
        self.ready = ready or self._answers

    def _answers(self):
        import urllib.request
        try:
            req = urllib.request.Request(self.base_url + "/v1/models", headers={"Authorization": "Bearer " + self.key})
            ports.open_url(req, timeout=5).read()
            return True
        except Exception:  # noqa: BLE001
            return False

    @property
    def base_url(self):
        return f"http://127.0.0.1:{self.port}"

    def config_text(self):
        parts = ["config-version: 8", "models:", "  live-lists: false", "  published-lists: false",
                 "  answered-by: true", "server:",
                 '  host: "127.0.0.1"', f"  port: {self.port}", "  kv-store:",
                 f'    path: "{os.path.join(self.dir, "kv")}"', "access:", "  api-keys:", f'    - "{self.key}"',
                 "oauth:", f'  auth-dir: "{os.path.join(self.dir, "auths")}"', "observability:", "  logs:",
                 "    request-log: true", "    logging-to-file: true",
                 "management:", "  disable-control-panel: true", ""]
        if self.upstream_key:
            group, base, key = self.upstream_key
            parts[-1:] = ["api-keys:", f"  {group}:", f"    - name: {json.dumps('parity-' + group)}",
                          f"      base-url: {json.dumps(base)}", "      keys:", f"        - api-key: {json.dumps(key)}",
                          ""]
        return "\n".join(parts) + (self.settings or "")

    def up(self):
        check_port(self.port)
        ports.require_mac("parity: the scratch gateway")   # before anything is written
        if os.path.exists(os.path.join(self.dir, "pid")):
            raise SystemExit("gateway: a pid file exists: `gateway-down` first")
        for d in ("", "auths", "writable", "home", "tmp"):
            os.makedirs(os.path.join(self.dir, d), mode=0o700, exist_ok=True)
        self.key = "gt-" + secrets.token_hex(16)
        _private_write(os.path.join(self.dir, "client.key"), self.key)
        conf = os.path.join(self.dir, "config.yaml")
        _private_write(conf, self.config_text())
        if self.credential:
            self.credential(os.path.join(self.dir, "auths"))
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.dir, "home"), TMPDIR=os.path.join(self.dir, "tmp"),
                   WRITABLE_PATH=os.path.join(self.dir, "writable"))
        argv = [self.binary, "-config", conf, "-local-model"]
        argv = ports.sandboxed(argv, sandbox_profile(self.scratch), "parity: the scratch gateway")
        log = open(os.path.join(self.dir, "console.log"), "ab")
        self.proc = self.popen(argv, cwd=self.dir, env=env, stdout=log, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, start_new_session=True)
        _private_write(os.path.join(self.dir, "pid"), str(self.proc.pid))
        for _ in range(self.wait_s):
            if self.proc.poll() is not None:
                raise SystemExit(f"gateway: exited with {self.proc.returncode} (<scratch>/pmx/console.log)")
            if self.ready():
                return self
            time.sleep(1)
        raise SystemExit(f"gateway: no answer in {self.wait_s} s")

    def down(self):
        return gateway_down(self.scratch)


def _private_write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def gateway_down(scratch, release_lock=False):
    """The process (its group, by the pid file), then the credential, the client key and the configuration. The
    request log is never deleted: it stays, private, in the window's scratch folder under <G> (only the public
    projection of harness/parity_upstream.py is ever published). With release_lock (the `gateway-down` command, after
    a crash): the window's own login lock too, when the process that took it is gone."""
    pmx = os.path.join(os.path.abspath(scratch), "pmx")
    pidf = os.path.join(pmx, "pid")
    if os.path.exists(pidf):
        with open(pidf) as f:
            pid = int(f.read().strip())
        try:
            os.killpg(pid, signal.SIGTERM)
            for _ in range(60):
                try:
                    if os.waitpid(pid, os.WNOHANG)[0] == pid:   # our own child: reaped, gone
                        raise ProcessLookupError
                except ChildProcessError:
                    pass
                os.kill(pid, 0)
                if _zombie(pid):                                 # ended, not yet reaped by its parent: gone
                    raise ProcessLookupError
                time.sleep(0.5)
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        os.remove(pidf)
    for d in (os.path.join(pmx, "auths"),):
        if os.path.isdir(d):
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
    for f in (os.path.join(pmx, "client.key"), os.path.join(pmx, "config.yaml")):
        if os.path.exists(f):
            os.remove(f)
    said = "gateway: down; credential, client key and configuration removed; its log kept, private"
    lock_said = release_window_lock(scratch) if release_lock else None
    return said + (f"; {lock_said}" if lock_said else "")


def _zombie(pid):
    p = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], env=_env_without_gt_key(), capture_output=True, text=True)
    return p.stdout.strip().startswith("Z")


WINDOW_FILE = "window.json"


def record_window_lock(scratch, lock):
    """The window's scratch folder (<G>/parity/<window>) names the login lock it took, relative to <G>, and its launch
    id, for `gateway-down`."""
    g = os.path.dirname(os.path.dirname(os.path.abspath(scratch)))
    _private_write(os.path.join(scratch, WINDOW_FILE),
                   json.dumps({"lock": os.path.relpath(lock.path, g), "launch_id": lock.id}))


def release_window_lock(scratch, alive=None):
    """The login lock the window took, removed when it is still the window's own (same launch id, a parity lock) and
    the process that took it is gone. Returns what was done, or None when the window took no lock."""
    try:
        w = json.load(open(os.path.join(os.path.abspath(scratch), WINDOW_FILE)))
    except (OSError, ValueError):
        return None
    rel = w.get("lock")
    path = rel and os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(scratch))), rel)
    if rel and (os.path.isabs(rel) or ".." in rel.split(os.sep)):
        return "the login lock's name is not under <client-home>: left in place"
    if not path or not os.path.lexists(path):
        return "the login lock is gone already"
    try:
        lock = json.load(open(path))
    except (OSError, ValueError):
        return "the login lock cannot be read: left in place"
    if not lock.get("parity") or lock.get("launch_id") != w.get("launch_id"):
        return "the login lock is not this window's: left in place"
    if (alive or _launcher_alive)(lock):
        return "the process that took the login lock is alive: left in place"
    os.remove(path)
    return "the window's login lock removed (the process that took it is gone)"


def _launcher_alive(lock):
    import night as N
    return N.launcher_alive(lock)


def launcher_identity():
    """This process, as night.py records a launcher (pid, start time, command line): what `gateway-down` checks."""
    import night as N
    pid = os.getpid()
    return {"launcher_pid": pid, "launcher_started": N.process_started(pid), "launcher_command": N.process_command(pid)}


# --- the guards: the Team vs Solo lock, the night, the calendar -----------------------------------------------------

def workspace():
    """The folder that holds groundtruth's checkouts and team-vs-solo (a worktree sits one level deeper)."""
    d = ROOT
    for _ in range(4):
        d = os.path.dirname(d)
        if os.path.isdir(os.path.join(d, "team-vs-solo")):
            return d
    return None


def tvs_lock_path():
    w = workspace()
    return os.path.join(w, "team-vs-solo", "runs", "real-run.lock") if w else None


def in_weekly_night(t):
    """Whether moment t (epoch seconds) is inside the weekly night: Monday 23:00 to Tuesday 11:30, Bucharest."""
    d = local(t)
    minutes = d.weekday() * 1440 + d.hour * 60 + d.minute
    lo = NIGHT_START[0] * 1440 + NIGHT_START[1] * 60 + NIGHT_START[2]
    hi = NIGHT_END[0] * 1440 + NIGHT_END[1] * 60 + NIGHT_END[2]
    return lo <= minutes < hi


def _hm(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def allowed_hours(limits=None):
    """The local times a window may use, as minutes of the day (earliest start, latest start, latest end): the day's
    rule (08:00 to 20:00 to start, 20:30 to end), narrowed by the owner's hours for the route where he gives them
    (`night_hours` [from, to) in the route's limits: a window starts from `from` and ends by `to`). None when the two
    do not meet: then no window of the route can start."""
    first = DAY_FIRST_START[0] * 60 + DAY_FIRST_START[1]
    last = DAY_LAST_START[0] * 60 + DAY_LAST_START[1]
    end = DAY_END[0] * 60 + DAY_END[1]
    hours = (limits or {}).get("night_hours")
    if hours:
        lo, hi = hours
        first, last, end = max(first, lo * 60), min(last, hi * 60), min(end, hi * 60)
    return None if first >= last or first >= end else (first, last, end)


def day_end(t0, limits=None):
    """The latest moment a window started at t0 may send: 20:30 local that day, or the owner's earlier end for the
    route (allowed_hours)."""
    end = (allowed_hours(limits) or (0, 0, DAY_END[0] * 60 + DAY_END[1]))[2]
    return local(t0).replace(hour=end // 60, minute=end % 60, second=0, microsecond=0).timestamp()


def daytime_refusal(t0, t1, limits=None):
    """Parity and Team vs Solo apart in time, and the owner's hours for the route, checked together (allowed_hours):
    a window starts from 08:00 to 20:00 local and is planned (t1) to end by 20:30 the same day, inside the owner's
    hours where the route has them; Team vs Solo's rounds start at 22:00. Returns the reason to refuse, or None."""
    win = allowed_hours(limits)
    if win is None:
        lo, hi = limits["night_hours"]
        return (f"the owner's hours for this route ({lo:02d}:00 to {hi:02d}:00) and the day "
                f"({_hm(DAY_FIRST_START[0] * 60 + DAY_FIRST_START[1])} to {_hm(DAY_END[0] * 60 + DAY_END[1])}) "
                "do not meet: no window until the owner's hours move")
    first, last, end = win
    a = local(t0)
    if not first <= a.hour * 60 + a.minute < last:
        return f"a window starts only from {_hm(first)} to {_hm(last)} local (it is {a:%H:%M})"
    if t1 > day_end(t0, limits):
        return (f"the window is planned to end at {local(t1):%H:%M}, after {_hm(end)} local "
                "(fewer rounds, or start earlier)")
    return None


def crosses_weekly_night(t0, t1, step=300):
    t = t0
    while t <= t1:
        if in_weekly_night(t):
            return True
        t += step
    return in_weekly_night(t1)


def night_key(t):
    """The night a moment belongs to, as weekly.py names it (a Monday from noon, the Tuesday before noon), else the
    local date: where the window's login lock goes."""
    d = local(t)
    if d.weekday() == 0 and d.hour >= 12:
        return d.date().isoformat()
    if d.weekday() == 1 and d.hour < 12:
        return (d.date() - dt.timedelta(days=1)).isoformat()
    return d.date().isoformat()


class NightLock:
    """The login's night.py lock (<G>/night-<date>/launch/<client>.json), created exclusively for the window and
    removed at its end; refused while a night holds it, or holds the weekly night's own lock for the date, or any
    night's lock of this login names a launcher or a run that is alive."""

    def __init__(self, g, client, t, alive=None):
        self.g, self.client = g, client
        self.date = night_key(t)
        self.path = os.path.join(g, f"night-{self.date}", "launch", client + ".json")
        self.alive = alive or _night_alive
        self.id = None

    def held_by_a_night(self):
        if os.path.lexists(os.path.join(self.g, f"night-{self.date}", "weekly.json")):
            return f"the weekly night of {self.date} holds its lock"
        if os.path.lexists(self.path):
            return f"a night holds the {self.client} lock of {self.date}"
        try:
            names = sorted(os.listdir(self.g))
        except OSError:
            names = []
        for n in names:
            p = os.path.join(self.g, n, "launch", self.client + ".json")
            if n.startswith("night-") and os.path.exists(p):
                try:
                    lock = json.load(open(p))
                except (OSError, ValueError):
                    lock = {}
                if not lock.get("parity") and self.alive(lock):
                    return f"a {self.client} run of {n} is alive"
        return None

    def take(self, launcher=None):
        why = self.held_by_a_night()
        if why:
            raise SystemExit(f"--go: {why}: refused")
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        self.id = f"parity-{uuid.uuid4().hex[:12]}"
        lock = {"client": self.client, "date": self.date, "launch_id": self.id, "parity": True,
                "launcher_pid": os.getpid(), "started": now_iso(), "runs": {}, **(launcher or {})}
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError:
            raise SystemExit(f"--go: the {self.client} lock of {self.date} is taken: refused") from None
        with os.fdopen(fd, "w") as f:
            json.dump(lock, f)
        return self

    def still_ours(self):
        try:
            return json.load(open(self.path)).get("launch_id") == self.id
        except (OSError, ValueError):
            return False

    def release(self):
        if self.id and self.still_ours():
            os.remove(self.path)


def _night_alive(lock):
    try:
        import night as N
    except Exception:  # noqa: BLE001
        return bool(lock)
    return bool(N.launcher_alive(lock) or N.runs_alive(lock))


# --- the meter (decision 2, 5.2) ------------------------------------------------------------------------------------

class Meter:
    """The plan's meter (decision 2), read from the answers (`header`: the Codex plan's weekly meter,
    x-codex-primary-used-percent; its reset time from the matching -reset-at or -reset-after-seconds header), once
    before the window's setup (`take_fresh`: a fresh reading, never a saved one) and once after the window (`close`).

    Limits (OWNER_LIMITS, tightened by the plan): `week_points`, the points of the weekly meter parity may use in the
    provider's period (the ledger <G>/parity/meter.jsonl adds up the windows of the period); `start_below`, the
    ceiling: no window starts at or above it, and none primes when its projection would reach it; `windows`, how many
    windows the route may have at all (Devin: one, then decide); `night_hours`, the owner's local hours a window must
    lie in where he gives them (none today), checked together with the day's rule (allowed_hours, daytime_refusal).

    **The ledger** has two kinds of rows. A **request** row is written to disk (and synced) before each request is
    sent, so that a kill mid-request never leaves it out; when the client answers, what it reports beyond that one
    (a baseline of 2 model calls, a long session's keep-warm requests) is a second row. A **window** row is written
    at the end: the readings before and after, and what the window is charged (`spent`).

    **A window's charge.** The readings before and after, subtracted, when both are of one period. When the
    provider's reset fell inside the window (the reset time of the reading before has passed by the end, or, with no
    reset time, the local ISO week changed, or the meter reads lower after than before) the two readings are of two
    periods and are not subtracted: the window is charged its projected cost (`planned`, the largest projection it
    made), in the new period. Conservative, and simple. A window that left request rows and no window row (killed) is
    charged its requests at the plan's rate.

    **Saved readings expire** at the provider's reset time (`reset_at`, recorded with each row): a row whose reset
    has passed is the previous period's and counts for nothing. A row without one counts for its local ISO week.

    **The whole window is covered**: the fresh reading is the window's first, so the baselines and the controls are
    in what it spent; the projection (`project`) runs before the controls and before every block of rounds, against
    both the period's share and the ceiling.

    **A route whose meter header is not known** (the Claude plan, until its smoke run): its first window is the smoke
    run (baselines only, `--smoke`); any other window is refused before anything is sent. Its requests are what the
    request rows add up to (`unmetered`)."""

    def __init__(self, route, limits, ledger, window_id, header=None, prior_points=None, at_tokens=REAL_TOKENS,
                 model=None):
        self.route, self.limits, self.ledger, self.window = route, limits, ledger, window_id
        self.model = model
        self.header = header
        self.prior, self.at_tokens = prior_points, at_tokens
        self.first = self.last = None
        self.reset_at = None
        self.first_reset_at = None  # the reset time of the window's first reading: the period it started in
        self.fresh = None           # {"reading", "reset_at", "t"}: the reading taken before setup
        self.requests = 0           # answers seen
        self.sent = 0               # requests sent, as the request rows add them up
        self.projection = None
        self.planned = None         # the window's own projected cost (points), the largest it projected
        self._lock = threading.RLock()

    # the ledger ------------------------------------------------------------------------------------------------------
    def rows(self):
        out = []
        if self.ledger and os.path.exists(self.ledger):
            for line in open(self.ledger):
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
        return [r for r in out if r.get("route") == self.route]

    def window_rows(self):
        return [r for r in self.rows() if r.get("kind") != "request"]

    def request_rows(self):
        return [r for r in self.rows() if r.get("kind") == "request"]

    def _append(self, row):
        """One ledger row, on disk (synced) when this returns."""
        if not self.ledger:
            return
        data = (json.dumps(row) + "\n").encode()
        with self._lock:
            os.makedirs(os.path.dirname(self.ledger), mode=0o700, exist_ok=True)
            fd = os.open(self.ledger, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)

    def _request_row(self, arm, role, n, t, **more):
        with self._lock:
            self.sent += n
            self._append({"kind": "request", "route": self.route, "model": self.model, "window": self.window, "arm": arm,
                          "role": role, "requests": n, "week": self.week(t), "reset_at": self.first_reset_at,
                          "at": now_iso(t), **more})

    def before_send(self, arm, role, t):
        """The request's ledger row, on disk before the request is sent."""
        self._request_row(arm, role, 1, t)

    def after_send(self, arm, role, reported, t):
        """What the client reports it made for the request (model calls and keep-warm requests), beyond the one
        written before it was sent: a baseline that makes 2 model calls is 2."""
        extra = max(0, int(reported or 0) - 1)
        if extra:
            self._request_row(arm, role, extra, t, reported=int(reported))

    @staticmethod
    def week(t):
        y, w, _ = local(t).isocalendar()
        return f"{y}-W{w:02d}"

    def live(self, row, t):
        """Whether a saved row is of the provider's current period: until its reset time (a row without one: its
        local ISO week)."""
        if row.get("reset_at"):
            return float(row["reset_at"]) > t
        return row.get("week") == self.week(t)

    def spent_this_week(self, t):
        """Points charged to the provider's current period by the other windows: each window row's charge (`spent`;
        an older row without one, its last reading less its first), and the request rows of a window that left no
        window row, at the plan's rate."""
        total = 0.0
        closed = set()
        for r in self.window_rows():
            closed.add(r.get("window"))
            if r.get("window") == self.window or not self.live(r, t):
                continue
            if r.get("spent") is not None:
                total += float(r["spent"])
            elif r.get("first") is not None:
                total += max(0.0, (r.get("last") or 0) - (r.get("first") or 0))
        if self.prior:
            total += self.prior * sum(r.get("requests") or 0 for r in self.request_rows()
                                      if r.get("window") not in closed and r.get("window") != self.window
                                      and self.live(r, t))
        return total

    def unmetered(self, t):
        """Requests the other windows of the period sent without a reading (the smoke runs of a route whose header is
        not known, a window killed before its end): their request rows, or an older window row's count."""
        metered = {r.get("window") for r in self.window_rows() if r.get("first") is not None}
        n = {}
        for r in self.request_rows():
            w = r.get("window")
            if w != self.window and w not in metered and self.live(r, t):
                n[w] = n.get(w, 0) + (r.get("requests") or 0)
        for r in self.window_rows():
            w = r.get("window")
            if w != self.window and w not in metered and self.live(r, t):
                n[w] = max(n.get(w, 0), r.get("requests_sent", r.get("requests")) or 0)
        return sum(n.values())

    # readings --------------------------------------------------------------------------------------------------------
    def _reset_names(self):
        """The reset headers of the meter's header: the Codex plan's `<stem>used-percent` has `<stem>reset-at` and
        `<stem>reset-after-seconds`; the Claude plan's `anthropic-ratelimit-unified-7d-utilization` (a fraction, read
        as percent) has `anthropic-ratelimit-unified-7d-reset` (epoch seconds), found in the smoke run of
        2026-11-29."""
        h = (self.header or "").lower()
        if h.endswith("-utilization"):
            return h[: -len("utilization")] + "reset", None
        if not h.endswith("used-percent"):
            return ()
        stem = h[: -len("used-percent")]
        return stem + "reset-at", stem + "reset-after-seconds"

    def _scale(self):
        """Points per unit of the header: a utilization is a fraction of 1, the meter counts percent."""
        return 100.0 if (self.header or "").lower().endswith("-utilization") else 1.0

    def read(self, headers, t):
        """(reading, reset time) of one answer's headers; (None, None) when it has none."""
        v = reset = None
        names = self._reset_names()
        for k, x in (headers or {}).items():
            k = k.lower()
            try:
                if self.header and k == self.header.lower():
                    v = float(x) * self._scale()
                elif names and k == names[0]:
                    reset = float(x)
                elif names and names[1] and k == names[1] and reset is None:
                    reset = t + float(x)
            except (TypeError, ValueError):
                pass
        return v, reset

    def take_fresh(self, reading, reset_at, t):
        """The reading taken before the window's setup: the window's first."""
        with self._lock:
            self.fresh = {"reading": reading, "reset_at": reset_at, "t": t}
            if reading is not None:
                self.first = self.last = float(reading)
                self.reset_at = self.first_reset_at = reset_at

    def before_start(self, t0, t1, smoke=False):
        """Refusals before anything is read or sent: the route's window count, a meter header not known (then only the
        smoke run). The route's hours are checked with the day's rule, in daytime_refusal."""
        lim = self.limits
        if "windows" in lim:
            primed = ({r.get("window") for r in self.window_rows() if r.get("primed")}
                      | {r.get("window") for r in self.request_rows() if r.get("role") == "prime"})
            if len(primed) >= lim["windows"]:
                return f"{self.route}: {len(primed)} window(s) already, the owner's limit is {lim['windows']}: he decides"
        if ("week_points" in lim or "start_below" in lim) and not self.header:
            if not smoke:
                return (f"{self.route}: the plan's meter header is not known: the first window is the smoke run "
                        "(--smoke, the baselines only); read its answers' headers, then name the header in the plan")
        return None

    def after_reading(self, t):
        """Refusals once the fresh reading is taken, before the window's setup: the ceiling and the period's share."""
        lim = self.limits
        if not self.header:
            return None
        if "start_below" in lim:
            v = (self.fresh or {}).get("reading")
            if v is None:
                return f"{self.route}: no fresh reading of the meter before setup: refused (a saved one is not enough)"
            if v >= lim["start_below"]:
                return f"{self.route}: the meter reads {v:g}% now: no window at or above {lim['start_below']:g}%"
        if "week_points" in lim and self.spent_this_week(t) >= lim["week_points"]:
            return f"{self.route}: the period's share of {lim['week_points']:g} points is used"
        return None

    def see(self, headers, t):
        """One answer's headers: the reading, and a stop when it passes a limit."""
        with self._lock:
            self.requests += 1
            v, reset = self.read(headers, t)
            if v is None:
                return None
            if reset is not None:
                self.reset_at = reset
            if self.first is None:
                self.first = v
                self.first_reset_at = reset
            self.last = v
            lim = self.limits
            if "start_below" in lim and v >= lim["start_below"]:
                return f"meter at {v:g}%: the owner's ceiling is {lim['start_below']:g}%"
            if "week_points" in lim and self.spent_this_week(t) + (v - self.first) >= lim["week_points"]:
                return f"meter: the week's share of {lim['week_points']:g} points is used"
            return None

    def project(self, remaining, t, target=REAL_TOKENS):
        """Before the controls and before every block of rounds: what the rest of the window would cost (`remaining`:
        {tokens: requests}, window_requests' shape, priced by price()), against the period's share and the ceiling.
        The rate is the plan's (points a request of REAL_TOKENS) or what the window has seen so far, the larger.
        Returns a reason to stop, or None."""
        with self._lock:
            lim = self.limits
            if "week_points" not in lim and "start_below" not in lim:
                return None
            if self.first is None:
                return f"{self.route}: no meter could be read, so the owner's limits cannot be kept: nothing primed"
            rate = self.prior or 0.0
            if self.requests and self.last > self.first:
                rate = max(rate, (self.last - self.first) / self.requests * REAL_TOKENS / float(target))
            ahead = price(remaining, rate)
            spent = max(0.0, self.last - self.first)
            self.planned = round(max(self.planned or 0.0, spent + ahead), 2)
            self.projection = round(self.spent_this_week(t) + spent + ahead, 2)
            self.projected_reading = round(self.last + ahead, 2)
            if "week_points" in lim and self.projection > lim["week_points"]:
                return (f"meter: the window would bring the week to about {self.projection:.1f} points, past the owner's "
                        f"{lim['week_points']:g}: nothing primed")
            if "start_below" in lim and self.projected_reading >= lim["start_below"]:
                return (f"meter: the window would bring the meter to about {self.projected_reading:.1f}%, at or past the "
                        f"owner's ceiling of {lim['start_below']:g}%: nothing primed")
            return None

    def small_done(self, model):
        """Whether a window of this route and model already primed its small rows (the Codex plan: once, Sol)."""
        return any(r.get("small") and r.get("primed") and r.get("model") == model for r in self.window_rows())

    def reset_inside(self, t_end, after=None):
        """Whether the provider's reset fell inside the window: the reset time of its first reading has passed by its
        end; with no reset time, the local ISO week changed; or the meter reads lower after than before."""
        t0 = (self.fresh or {}).get("t")
        if self.first_reset_at is not None and self.first_reset_at <= t_end:
            return True
        if self.first_reset_at is None and t0 is not None and self.week(t0) != self.week(t_end):
            return True
        return after is not None and self.first is not None and after < self.first

    def charge(self, t_end, after=None, after_reset=None):
        """(points charged to the window, the reset time of the period it is charged to, reset inside)."""
        if self.first is None:
            return None, self.reset_at, False
        if self.reset_inside(t_end, after):
            spent = self.planned if self.planned is not None else self.sent * (self.prior or 0.0)
            return round(spent, 2), after_reset, True
        last = after if after is not None else self.last
        spent = max(0.0, last - self.first)
        if after is None and self.planned is not None:   # no reading after: the larger of the two
            spent = max(spent, self.planned)
        return round(spent, 2), (after_reset if after is not None and after_reset else self.reset_at), False

    def close(self, t, primed, small=False, smoke=False, after=(None, None)):
        """The window's row. `after`: the meter read again after the window, (reading, reset time)."""
        if not self.ledger:
            return
        with self._lock:
            a, a_reset = after if after else (None, None)
            if a is not None:
                self.last = float(a)
            spent, reset_at, inside = self.charge(t, a, a_reset)
            self._append({"route": self.route, "model": self.model, "window": self.window,
                          "week": self.week(t), "first": self.first, "last": self.last, "after": a,
                          "reset_at": reset_at, "reset_inside": inside, "spent": spent, "planned": self.planned,
                          "fresh": (self.fresh or {}).get("reading"), "requests": self.requests,
                          "requests_sent": self.sent, "primed": primed, "small": bool(small),
                          "smoke": bool(smoke), "at": now_iso(t)})


def codex_usage(url, login, timeout=20, now=None):
    """A fresh reading of the Codex plan's meter before a window's setup: the usage endpoint Codex CLI's own status
    reads (`/backend-api/wham/usage`, its `rate_limit.primary_window`, the window x-codex-primary-* names), with the
    login's access token. Not a model request. Returns (used percent, reset time) or (None, None); prints nothing."""
    import urllib.request
    now = time.time() if now is None else now
    headers = {"Authorization": "Bearer " + login.access, "Accept": "application/json", "User-Agent": "groundtruth"}
    if getattr(login, "account", None):
        headers["ChatGPT-Account-Id"] = login.account
    try:
        with ports.open_url(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            body = json.load(r)
    except Exception:  # noqa: BLE001 - no reading: the window is refused, never started on a saved one
        return None, None
    w = ((body or {}).get("rate_limit") or {}).get("primary_window") or {}
    used = w.get("used_percent")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        return None, None
    reset = w.get("reset_at")
    if not isinstance(reset, (int, float)) and isinstance(w.get("reset_after_seconds"), (int, float)):
        reset = now + w["reset_after_seconds"]
    return float(used), (float(reset) if isinstance(reset, (int, float)) else None)


# --- the clock and the rate ------------------------------------------------------------------------------------------

class Clock:
    """The window's clock. A sleep ends early when the window is stopped from outside (`interrupt`: the watcher), and
    then raises Stop, so the window stops sending at once instead of waking for its next request."""

    def __init__(self):
        self.wake = threading.Event()
        self.reason = None
        self._waiters = []
        self._waiters_lock = threading.Lock()

    def time(self):
        return time.time()

    def sleep(self, s):
        if self.reason:
            raise Stop(self.reason)
        if s > 0 and self.wake.wait(s):
            raise Stop(self.reason or "stopped")

    def interrupt(self, reason):
        self.reason = reason
        self.wake.set()
        with self._waiters_lock:
            waiters = list(self._waiters)
        for notify in waiters:
            notify()


class Rate:
    """At most n requests in any `per` seconds, for each (n, per) (Devin: 36 in 60 s, 270 in 15 minutes)."""

    def __init__(self, rules, clock):
        self.rules, self.clock, self.sent = [tuple(r) for r in (rules or [])], clock, []
        self._lock = threading.Lock()

    def wait(self, sleep=None):
        wait_fn = sleep or self.clock.sleep
        while True:
            with self._lock:
                now = self.clock.time()
                need = 0.0
                for n, per in self.rules:
                    recent = [t for t in self.sent if t > now - per]
                    if len(recent) >= n:
                        need = max(need, recent[-n] + per - now)
                if need <= 0:
                    self.sent.append(now)
                    return
            wait_fn(need + 0.01)


# --- the arms -------------------------------------------------------------------------------------------------------

class Driver:
    """One arm. Each call is one invocation of the arm's client and returns a dict: ok, calls (model requests),
    usage {input, cache_read}, model_ok, account (a label or hash), transport_ok, limit_headers, limit_sign,
    error_kind; prime() also a `handle` the check resumes."""
    arm = None
    client = None
    time_left = None        # optional fallback cap; Window.call passes per-call timeout instead of mutating this

    def timeout_s(self, most=None, time_left=None):
        """The request's timeout: REQUEST_TIMEOUT_S, capped at the time left before the day's end (a slow
        last answer must not be in flight after 20:30)."""
        most = REQUEST_TIMEOUT_S if most is None else most
        left = self.time_left if time_left is None else time_left
        return most if left is None else max(0.0, min(most, left))

    def baseline(self, sid, timeout=None):
        raise NotImplementedError

    def prime(self, sid, words, timeout=None):
        raise NotImplementedError

    def check(self, sid, primed, timeout=None):
        raise NotImplementedError

    def close(self):
        pass

    def shown(self):
        return {"arm": self.arm, "client": self.client}


class OwnDriver(Driver):
    """The vendor's own client: harness/clients.py's driver in its state folder under <client-home>, a new session per
    sample, resumed once for the check, confined by sandbox-exec. Codex CLI's resume reports the thread's running total:
    the check's own usage is the difference."""
    arm = "own"

    def __init__(self, harness, model, effort, g, env_extra=None, login_checked=False):
        import clients as C
        import probe as P
        self.C, self.P = C, P
        self.client = {"codex": "codex-cli", "claude": "claude-code", "devin": "devin-cli", "muse": "muse-code"}[harness]
        self.harness, self.model = harness, model
        self.c = C.CLIENTS[harness](model, effort)
        # the window ran the client's status once already (handoff.refresh, with the login's lock held): not again
        self.home = C.state_folder(self.c, g, ROOT, check_login=not login_checked)
        self.env = self.c.environment(self.home)
        self.env.update(env_extra or {})
        self.tmp = tempfile.mkdtemp(prefix="groundtruth-parity-")
        writable = [self.home, self.env.get("HOME"), self.env.get("TMPDIR"), self.tmp]
        self.sess = C.Session(self.c, env=self.env, io=os.path.join(self.tmp, "io"), work=os.path.join(self.tmp, "work"),
                              home=self.home, writable=writable)
        self.cumulative = harness == "codex"
        self.writable = writable

    def version(self):
        """The client's version number alone (`<client> --version`, run as the arm runs it), for the window's
        `versions` line; None when it gives none."""
        return version_number(self.c.version(self.env, writable=self.writable))

    def _call(self, text, resume=None, timeout=None):
        base_to = getattr(self.sess, "timeout", REQUEST_TIMEOUT_S)
        call_timeout = self.timeout_s(base_to, time_left=timeout) if (timeout is not None or self.time_left is not None) else None
        try:
            if resume:
                u = _driver_call(self.sess.resume, resume, text, timeout=call_timeout)
                handle = resume
            else:
                handle, u = _driver_call(self.sess.start, text, timeout=call_timeout)
        except self.C.Refused as e:
            return {"ok": False, "error_kind": e.kind, "limit_sign": True}
        except self.C.ClientError as e:
            return {"ok": False, "error_kind": getattr(e, "kind", None) or "error"}
        r = u.record()
        ok_model = bool(u.model) and not u.model_issue and self.C.same_model(u.model, self.model, exact=True)
        # the writes too, and the 5-minute and 1-hour parts where the client reports them (Claude Code): what tells a
        # 1-hour window that the plan went to 5 minutes (overage)
        return {"ok": True, "handle": handle, "calls": r.get("calls"),
                "usage": {"input": r.get("total") or 0, "cache_read": r.get("cached") or 0,
                          "cache_write": r.get("write"), "cache_write_5m": r.get("write_5m"),
                          "cache_write_1h": r.get("write_1h")},
                "model_ok": ok_model, "account": "own-login", "transport_ok": True, "limit_headers": {}}

    def baseline(self, sid, timeout=None):
        return self._call(self.P.baseline_prompt(sid), timeout=timeout)

    def prime(self, sid, words, timeout=None):
        return self._call(self.P.prime_prompt(sid, words), timeout=timeout)

    def check(self, sid, primed, timeout=None):
        r = self._call(CHECK, resume=primed.get("handle"), timeout=timeout)
        if r.get("ok") and self.cumulative and primed.get("usage"):
            pu = primed["usage"]
            r["usage"] = dict(r["usage"], input=r["usage"]["input"] - pu["input"],
                              cache_read=r["usage"]["cache_read"] - pu["cache_read"])
        return r

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def norm_usage(u):
    """An answer's usage as {input, cache_read, cache_write}: OpenAI's Responses or Anthropic's Messages shape."""
    if not isinstance(u, dict):
        return None
    if "input_tokens_details" in u or "cached_tokens" in str(u.get("input_tokens_details", "")):
        det = u.get("input_tokens_details") or {}
        # an OpenAI key reports its writes (cache_write_tokens, by lifetime); the ChatGPT plan reports none (0)
        wd = det.get("cache_write_tokens_details") or {}
        out = {"input": u.get("input_tokens") or 0, "cache_read": det.get("cached_tokens") or 0,
               "cache_write": det.get("cache_write_tokens") or 0}
        if wd:
            out.update(cache_write_30m=wd.get("ttl_30m_tokens"), cache_write_12h=wd.get("ttl_12h_tokens"))
        if isinstance(u.get("output_tokens"), int):
            out["output"] = u["output_tokens"]
        return out
    if "cache_read_input_tokens" in u or "cache_creation_input_tokens" in u:
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        return {"input": (u.get("input_tokens") or 0) + read + write, "cache_read": read, "cache_write": write,
                "cache_write_5m": cc.get("ephemeral_5m_input_tokens"), "cache_write_1h": cc.get("ephemeral_1h_input_tokens")}
    if "input" in u:  # pi-ai's own usage shape
        return {"input": (u.get("input") or 0) + (u.get("cacheRead") or 0) + (u.get("cacheWrite") or 0),
                "cache_read": u.get("cacheRead") or 0, "cache_write": u.get("cacheWrite") or 0}
    return None


def gateway_model(route, model):
    """The model id the scratch gateway registers for a route's model: Provimux puts Devin's models in the `devin/`
    namespace (`devin/swe-2-1`: sdk/cliproxy/service_models.go, applyModelNamespace); the others keep their id. Pi
    asks for it as `provimux/<that id>`."""
    return f"devin/{model}" if route == "devin" and not model.startswith("devin/") else model


def model_answered(reported, route, model):
    """Whether an answer names the requested model (its own id, or the gateway's id of it)."""
    from agent_gateway import answered_by_model
    return bool(reported) and (answered_by_model(reported, model)
                               or answered_by_model(reported, gateway_model(route, model)))


STDERR_EXCERPT_LIMIT = 500
_STDERR_JSON_SECRET = re.compile(
    r'(?i)"(authorization|proxy-authorization|cookie|set-cookie|x-api-key|x-goog-api-key|x-auth-token'
    r'|api[-_]?key|access_token|refresh_token|id_token|auth_token|token|secret|password)"\s*:\s*"[^"]*"'
)
_STDERR_HEADER_SECRET = re.compile(
    r"(?im)(?<![A-Za-z0-9_\"'-])(authorization|proxy-authorization|cookie|set-cookie|x-api-key"
    r"|x-goog-api-key|x-auth-token|api-key)\s*:\s*[^\r\n]+"
)
_STDERR_AUTH_SCHEME = re.compile(r"(?i)\b(bearer|basic)\s+[^\s\"',;\]}]+")
_STDERR_KV_SECRET = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|api[-_]?key|apikey|auth_token|token|jwt|secret|password"
    r"|cookie|session_id)\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s;,&\"'\]}]+)"
)
_STDERR_KEY_PREFIX = re.compile(
    r"(?<![A-Za-z0-9_+-])(?:(?:sk|pk|xox[baprs])-[A-Za-z0-9_+/=-]{6,}|gt-[0-9a-f]{16,}"
    r"|gt-[0-9a-f]{8}-[A-Za-z0-9_-]+"
    r"|gh[pousr]_[A-Za-z0-9_+/=-]{6,}|(?:AIza|AKIA)[A-Za-z0-9_+/=-]{8,}"
    r"|eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_.-]{6,})"
)
_STDERR_ACCOUNT_ID = re.compile(r"(?<![A-Za-z0-9._-])[as]\.[a-z2-7]{20}(?![A-Za-z0-9._-])")
_STDERR_PROVIDER_ID = re.compile(
    r"(?<![A-Za-z0-9_-])(?:(?:resp|msg|req|wrksp|acct)_[A-Za-z0-9_-]{8,}|(?:chatcmpl|org)-[A-Za-z0-9_-]{8,})"
)
_STDERR_HOME = re.compile(r"(?:/(?:Users|home)/[^\s\"'<>:,;)]+|[A-Za-z]:\\Users\\[^\s\"'<>:,;)]+)")


def sanitize_stderr_excerpt(text, env=None, paths=(), limit=STDERR_EXCERPT_LIMIT):
    """Redact credentials, headers, cookies, identifiers, quota figures, emails and home paths from stderr."""
    import clients as C
    import workday_arms as WA
    raw = text or ""
    if not raw.strip():
        return ""
    # Strip full home paths and quota header values BEFORE C.Redactor, which replaces only /Users/<name>
    # with <folder> and collapses long header names (e.g. anthropic-ratelimit-unified-7d-utilization) to <opaque>.
    s = _STDERR_HOME.sub("<home>", raw)
    s = WA.QUOTA_IN_TEXT.sub(lambda m: m.group(1) + "<quota>", s)
    s = WA.WEEKLY_FIGURE.sub(lambda m: (m.group(1) or "") + "<quota>", s)
    s = C.Redactor(env, paths)(s)
    if not s.strip():
        return ""
    s = _STDERR_JSON_SECRET.sub(r'"\1": "<redacted>"', s)
    s = _STDERR_HEADER_SECRET.sub(r"\1: <redacted>", s)
    s = _STDERR_AUTH_SCHEME.sub(r"\1 <redacted>", s)
    s = _STDERR_KV_SECRET.sub(r"\1=<redacted>", s)
    s = _STDERR_KEY_PREFIX.sub("<redacted>", s)
    s = _STDERR_ACCOUNT_ID.sub("<redacted>", s)
    s = _STDERR_PROVIDER_ID.sub("<redacted>", s)
    s = WA.QUOTA_IN_TEXT.sub(lambda m: m.group(1) + "<quota>", s)
    s = WA.WEEKLY_FIGURE.sub(lambda m: (m.group(1) or "") + "<quota>", s)
    s = _STDERR_HOME.sub("<home>", s)
    s = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        return (s[: limit - 3].rstrip() + "...") if limit >= 3 else s[:limit]
    return s


PI_BLOCKED_EXIT = 75   # harness/parity_recorder.ts BLOCKED_EXIT: Pi ended before a request past GT_MAX_CALLS


class PiDriver(Driver):
    """Pi, `pi -p`, warming off, SSE, its own agent folder, home and temporary folder under the scratch folder,
    confined by sandbox-exec, the recorder extension (harness/codex_cache_ab_recorder.ts). `pi`: Pi's own provider for
    the route; `gw`: pi-provimux to the scratch gateway. As harness/codex_cache_ab.py's arms b and d.

    `max_calls` (--max-requests: 1): the provider requests one `pi -p` may make. The recorder ends Pi before a further
    one is sent (GT_MAX_CALLS, exit PI_BLOCKED_EXIT), and the turn stops the window."""

    PROVIDER = {"codex-subscription": "openai-codex", "claude-subscription": "anthropic", "anthropic-api": "anthropic",
                "openai-api": "openai", "openrouter": "openrouter"}

    def __init__(self, arm, route, model, effort, scratch, credential_env, gateway=None, extension=None, env_extra=None,
                 max_calls=None):
        self.arm, self.route, self.model, self.effort = arm, route, model, effort
        self.client = "pi" if arm == "pi" else "pi+cliproxyapi"
        self.s = scratch
        if arm == "pi" and credential_env:
            var = next(iter(credential_env))
            # single variable referenced by models.json ("$<var>"), injected only into the direct Pi subprocess env
            self.cred = {var: credential_env[var]}
        else:
            self.cred = {}
        self.gateway = gateway
        self.extension = extension
        self.env_extra = dict(env_extra or {})
        self.max_calls = max_calls
        if max_calls is not None:
            self.env_extra["GT_MAX_CALLS"] = str(int(max_calls))
        self.n = 0
        self._lock = threading.Lock()
        self.agent = os.path.join(scratch, f"agent-{arm}")
        for d in ("home", "tmp", "sessions", "work", "records"):
            os.makedirs(os.path.join(scratch, d), mode=0o700, exist_ok=True)
        os.makedirs(self.agent, mode=0o700, exist_ok=True)
        with open(os.path.join(self.agent, "settings.json"), "w") as f:
            # effort None (--pi-thinking none): no thinking level asked: no defaultThinkingLevel, no --thinking
            json.dump({"cacheWarming": "off", "transport": "sse", "quietStartup": True,
                       "retry": {"enabled": False, "provider": {"maxRetries": 0}},
                       **({"defaultThinkingLevel": effort} if effort is not None else {})}, f)
        if arm == "pi":
            var = next(iter(credential_env))
            with open(os.path.join(self.agent, "models.json"), "w") as f:
                json.dump({"providers": {self.PROVIDER[route]: {"apiKey": "$" + var}}}, f)

    def _run(self, sid, role, text, timeout=None):
        import clients as C
        from agent_gateway import LIMIT_WORDS
        with self._lock:
            self.n += 1
            n = self.n
        recf = os.path.join(self.s, "records", f"{sid}-{n:03d}-{role}.jsonl")
        env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
        env.update(HOME=os.path.join(self.s, "home"), TMPDIR=os.path.join(self.s, "tmp"), PI_CODING_AGENT_DIR=self.agent,
                   PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1", GT_RECORD=recf, **self.env_extra)
        exts = []
        if self.arm == "gw":
            env.pop("GT_KEY", None)
            env.update(PROVIMUX_BASE_URL=self.gateway.base_url, PROVIMUX_API_KEY=self.gateway.key, PROVIMUX_FAST="false")
            # pi-provimux 105.0.12 and later register no model offline without a saved list (none in a fresh agent
            # folder): this arm reads the scratch gateway's /v1/models at start, as the session arm does
            env.pop("PI_OFFLINE", None)
            exts += ["-e", self.extension]
            model = f"provimux/{gateway_model(self.route, self.model)}"
        else:
            env.update(self.cred)
            model = f"{self.PROVIDER[self.route]}/{self.model}"
        exts += ["-e", os.path.join(HERE, "parity_recorder.ts")]
        argv = ["pi", "-p", "--no-extensions", *exts, "--no-skills", "--no-prompt-templates", "--no-context-files",
                "--session-dir", os.path.join(self.s, "sessions"), "--session-id", sid, "--model", model,
                *(["--thinking", self.effort] if self.effort is not None else []), text]
        argv = ports.sandboxed(argv, sandbox_profile(self.s), f"parity arm {self.arm}: Pi")
        try:
            p = subprocess.run(argv, env=env, cwd=os.path.join(self.s, "work"), capture_output=True, text=True,
                               timeout=self.timeout_s(time_left=timeout), stdin=subprocess.DEVNULL)
            code, err = p.returncode, p.stderr
        except subprocess.TimeoutExpired as e:
            code = "timeout"
            raw_err = e.stderr or ""
            err = raw_err.decode("utf-8", "replace") if isinstance(raw_err, bytes) else raw_err
        recs = []
        if os.path.exists(recf):
            for line in open(recf):
                try:
                    recs.append(json.loads(line))
                except ValueError:
                    pass
        reqs = [r for r in recs if r.get("ev") == "request"]
        resps = [r for r in recs if r.get("ev") == "response"]
        answers = [r for r in recs if r.get("ev") == "answer"]
        receipts = [r for r in recs if r.get("ev") == "receipt"]
        blocked = [r for r in recs if r.get("ev") == "blocked"]
        # a request past max_calls: the recorder ended Pi before it was sent. The turn is not an answer.
        stopped = self.max_calls is not None and (code == PI_BLOCKED_EXIT or bool(blocked))
        if stopped:
            answers = []
        last = answers[-1] if answers else {}
        usage = norm_usage(last.get("usage"))
        lim = {}
        for r in resps:
            lim.update({k: v for k, v in (r.get("limit_headers") or {}).items()
                        if "turn-state" not in k and len(str(v)) <= 40})
        acc = ({r.get("account") for r in resps}
               | {r.get("provimux_account") for r in answers}
               | {r.get("provimux_account") for r in receipts})
        acc = {a for a in acc if isinstance(a, str) and a}
        if self.arm == "gw":
            if len(reqs) <= 1:
                gw_account = ("gw:" + h12(next(iter(acc)))) if len(acc) == 1 else None
            else:
                gw_account = ("gw:" + ",".join(h12(a) for a in sorted(acc))) if acc else None
        else:
            gw_account = "login" if answers else None
        out = {"ok": code == 0 and usage is not None, "calls": len(reqs), "usage": usage, "handle": sid,
               "model_ok": model_answered(last.get("model"), self.route, self.model),
               "transport_ok": bool(resps), "limit_headers": lim,
               "response_statuses": [r.get("status") for r in resps],
               # the first request's input: a priming's own size when the turn took more requests (Window.size_arm)
               "first_input": (norm_usage(answers[0].get("usage")) or {}).get("input") if answers else None,
               # the reasoning effort each request carried, as Pi built it (the recorder's `effort`; null: no field)
               "efforts": [r.get("effort") for r in reqs],
               # through the gateway: the account marker of a 1-call answer (none on missing or conflicting markers);
               # straight to the provider: the login or key the arm was given
               "account": gw_account,
               "auth_kinds": sorted({r.get("auth_kind") for r in resps if r.get("auth_kind")})}
        redact_paths = [self.s, os.path.expanduser("~")]
        stderr = C.Redactor(env, redact_paths)(err or "")
        out["limit_sign"] = (any(r.get("status") in (402, 429) for r in resps)
                             or (code != 0 and bool(LIMIT_WORDS.search(stderr))))
        if not out["ok"]:
            out["exit_code"] = code
            out["stderr_excerpt"] = sanitize_stderr_excerpt(err or "", env=env, paths=redact_paths)
        if self.arm == "gw" and "apikey" in out["auth_kinds"] and self.route in LOGIN_CLIENT:
            out["stop"] = "an API key answered through the scratch gateway on a login's arm"
        if stopped:
            out["blocked_calls"] = len(blocked) or 1
            if not reqs:
                # the recorder may have lost every row: the allowed calls counted, the count marked unconfirmed
                out.update(calls=self.max_calls, calls_unconfirmed=True)
            out["stop"] = (f"{self.arm}: Pi blocked a provider request (exit {PI_BLOCKED_EXIT} or blocked row), never "
                           "sent, Pi ended")
        return out

    def baseline(self, sid, timeout=None):
        import probe as P
        return self._run(sid, "baseline", P.baseline_prompt(sid), timeout=timeout)

    def prime(self, sid, words, timeout=None):
        import probe as P
        return self._run(sid, "prime", P.prime_prompt(sid, words), timeout=timeout)

    def check(self, sid, primed, timeout=None):
        # `pi -p` with the same --session-id continues the session file: the check is the second turn
        return self._run(sid, "check", CHECK, timeout=timeout)


def _driver_call(method, *args, timeout=None):
    """Invoke a driver method, forwarding per-call `timeout` when the method accepts it."""
    if timeout is not None:
        try:
            sig = inspect.signature(method)
        except (TypeError, ValueError):
            sig = None
        if sig is not None and (
            "timeout" in sig.parameters
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        ):
            return method(*args, timeout=timeout)
    return method(*args)


def _accepts_arg(fn):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return any(
        p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                   inspect.Parameter.VAR_POSITIONAL)
        for p in sig.parameters.values()
    )


def _install_sigterm(clock=None):
    """Install a main-thread SIGTERM handler that wakes sleeping workers on `clock` and raises SystemExit(143)."""
    if threading.current_thread() is not threading.main_thread():
        return None
    def _sigterm_handler(_signum, _frame):
        if clock is not None:
            getattr(clock, "interrupt", lambda _r: None)("SIGTERM")
        raise SystemExit(143)
    return signal.signal(signal.SIGTERM, _sigterm_handler)


# --- the window -----------------------------------------------------------------------------------------------------

class RequestCap:
    """The window's hard ceiling on provider requests (`--max-requests`). Window.call asks it before anything is
    booked for a request (`refusal`) and counts the request as it is sent (`take`), both under the window's lock, so
    concurrent check workers cannot pass it together. One driver turn is one provider request: go() holds every arm
    to that (request_cap_refusal).

    A priming takes its check's slot with its own: a priming is sent only when its check can follow, and the check
    spends the slot its priming took. A priming that is never checked (failed, off its size, abandoned) gives the
    slot back (`release`). Whatever asks (a baseline, a control's priming primed again, a sample, a check), request
    `most + 1` is never sent."""

    def __init__(self, most):
        self.most = most
        self.sent = 0
        self.refused = 0
        self.held = set()       # the primed sessions whose check's slot is taken
        self._lock = threading.Lock()

    def refusal(self, role, sid):
        """Why a `role` request for session `sid` may not be sent (counted as refused), or None."""
        with self._lock:
            if role == "prime":
                need, what = 2, "a priming needs 2 (its own and its check's)"
            elif role in CHECK_ROLES and sid in self.held:
                need, what = 0, None
            else:
                need, what = 1, f"a {role} needs 1"
            left = self.most - self.sent - len(self.held)
            if need <= left:
                return None
            self.refused += 1
            return (f"request cap (--max-requests {self.most}): {self.sent} sent, {len(self.held)} held for checks "
                    f"still due, {left} free; {what}")

    def take(self, role, sid):
        """The request, counted as it is sent. The last gate: never past `most`, whatever was booked before."""
        with self._lock:
            if self.sent >= self.most:
                self.refused += 1
                raise Stop(f"request cap (--max-requests {self.most}): {self.sent} sent; nothing more is sent")
            if role in CHECK_ROLES:
                self.held.discard(sid)
            self.sent += 1
            if role == "prime":
                self.held.add(sid)

    def release(self, sid):
        """A priming that will not be checked: its check's slot is free again."""
        with self._lock:
            self.held.discard(sid)

    def record(self):
        with self._lock:
            return {"max_requests": self.most, "requests_sent": self.sent, "requests_refused_by_cap": self.refused}


class Window:
    """One window of one pair: baselines, sizes, controls, rounds, every sample accounted for. Everything it sends goes
    through a driver, after the guards (`guards`: callables returning a reason to stop, or None) and the rate."""

    def __init__(self, pair, drivers, write, clock=None, guards=(), meter=None, rounds=ROUNDS, small=False,
                 round_gap=ROUND_GAP_S, control_age=CONTROL_AGE_S, tag=None, say=print, extend=True, end_by=None,
                 accounts_from=None, max_requests=None):
        self.p, self.d, self.write = pair, drivers, write
        self.cap = RequestCap(max_requests) if max_requests else None   # --max-requests: the one count, Window.call
        self.clock = clock or Clock()
        self.guards, self.meter = list(guards), meter
        self.rounds, self.small, self.gap, self.control_age = rounds, small, round_gap, control_age
        self.planned = rounds       # grows to the next stage when a comparison is short of counted rounds
        self.extend = extend
        self.end_by = end_by        # the latest the window may send (20:30 local): no extension past it
        self.tag = tag or uuid.uuid4().hex[:8]
        self.say = say
        self.arms = [a for a in pair["arms"] if a in drivers]
        self.rate = Rate(pair.get("rate"), self.clock)
        self.baseline, self.tpw, self.observable = {}, {}, {}
        self.samples = {}           # sample id -> its record (the outcome filled in at the end at the latest)
        self.requests_by_arm = {}   # model requests each arm's driver reported, keep-warm included
        # every session id a request was sent for -> {"arm", "role_hint", "requests", "expected": {"prime", "check"}}:
        # the upstream record (write_upstream) expects a row for each priming and each check a client said it sent
        self.sent = {}
        self.sizes = None
        self.primed_any = False
        self.stopped = None
        self.session_plan = {}      # the rounds that carry the long-session arms (fit_sessions), by block of rounds
        # the gateway's own record of its answers (the upstream rows of harness/parity_upstream.py, private), read when
        # an answer through the gateway reached the window without its account's marker: name_accounts
        self.accounts_from = accounts_from
        self.answers = {}           # sample id -> (its priming's result, its check's result, the check's time)
        self.broken = {}            # arms with samples and not one counted (broken_arms)
        self.efforts_sent = {}      # arm -> {effort or "none": requests}: what Pi's requests carried (the recorder)
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._stop_exc = None
        self._fatal_exc = None
        self.in_flight = 0

    def _emit(self, rec):
        with self._lock:
            self.write(rec)

    def _check_stopped(self):
        with self._lock:
            if self._fatal_exc is not None:
                raise self._fatal_exc
            if self._stop_exc is not None:
                raise self._stop_exc

    def _record_stop(self, exc):
        with self._lock:
            if self._stop_exc is None:
                self._stop_exc = exc
            self._cond.notify_all()

    def _record_fatal(self, exc):
        with self._lock:
            if self._fatal_exc is None:
                self._fatal_exc = exc
            self._cond.notify_all()

    @contextlib.contextmanager
    def _watch_clock(self):
        lock = getattr(self.clock, "_waiters_lock", None)
        if lock is None:
            yield
            return

        def notify():
            with self._lock:
                self._cond.notify_all()

        with lock:
            self.clock._waiters.append(notify)
        try:
            yield
        finally:
            with lock:
                try:
                    self.clock._waiters.remove(notify)
                except ValueError:
                    pass

    def _sleep(self, s):
        if not isinstance(self.clock, Clock):
            self._check_stopped()
            self.clock.sleep(s)
            self._check_stopped()
            return
        scale = getattr(self.clock, "scale", 1.0)
        target = self.clock.time() + max(0.0, s)
        with self._watch_clock():
            with self._lock:
                while True:
                    self._check_stopped()
                    if self.clock.reason or self.clock.wake.is_set():
                        raise Stop(self.clock.reason or "stopped")
                    rem = target - self.clock.time()
                    if rem <= 0:
                        return
                    self._cond.wait(timeout=min(rem * scale, 30.0))

    # every request passes here
    def guard(self):
        self._check_stopped()
        for g in self.guards:
            why = g()
            if why:
                raise Stop(why)

    def call(self, arm, role, sid, fn):
        self.guard()
        self.rate.wait(sleep=self._sleep)
        left = None
        with self._lock:
            try:
                self.guard()
                t0 = self.clock.time()
                if self.end_by is not None:
                    # nothing in flight after the day's end: the driver's timeout is the time left (passed per call,
                    # never mutating shared Driver.time_left across worker threads), and a request with less than
                    # MIN_LEFT_S left is not sent
                    # an overnight window: nothing is sent from 20:30 to 08:00 (a request due then stops the window, never
                    # sent), and the time left is the request's own day's (20:30 that day)
                    if self.p.get("overnight") and not in_day_hours(t0, self.p.get("limits")):
                        raise Stop(f"{local(t0):%H:%M} local: outside the day's hours (overnight window): nothing sent")
                    # an overnight window: the time left in the request's own day (20:30 that day)
                    left = (day_end(t0, self.p.get("limits")) if self.p.get("overnight") else self.end_by) - t0
                    if left < MIN_LEFT_S:
                        raise Stop(f"{local(self.end_by):%H:%M} local: no time left in the day for a request")
                # the request cap before anything is booked for the request (its session's record, a ledger row)
                why = self.cap and self.cap.refusal(role, sid)
                if why:
                    raise Stop(why)
                # a control's session id ends in -c-<n> (self.sid(arm, "c", n))
                s = self.sent.setdefault(sid, {"arm": arm, "role_hint": "baseline" if role == "baseline" else
                                               "control" if re.search(r"-c-\d+$", sid) else None, "requests": 0,
                                               "expected": {"prime": 0, "check": 0}})
                if self.meter:
                    self.meter.before_send(arm, role, t0)   # its ledger row, on disk before it is sent
                if self.cap:
                    self.cap.take(role, sid)
                self.in_flight += 1
            except Stop as e:
                self._record_stop(e)
                raise
        try:
            r = fn(left) if _accepts_arg(fn) else fn()
        finally:
            with self._lock:
                self.in_flight -= 1
        with self._lock:
            try:
                r["t0"] = t0
                if self.cap and role == "prime" and not r.get("ok"):
                    self.cap.release(sid)   # a failed priming is never checked, by any caller: its check's slot back
                made = (r.get("calls") or 0) + len(r.get("keep_warm") or [])
                for e in efforts_of(r):
                    tally = self.efforts_sent.setdefault(arm, {})
                    tally[str(e) if e is not None else "none"] = tally.get(str(e) if e is not None else "none", 0) + 1
                self.requests_by_arm[arm] = self.requests_by_arm.get(arm, 0) + made
                s["requests"] += made
                if r.get("calls"):
                    s["expected"]["check" if role in ("check", "control") else "prime"] += 1
                if self.meter:
                    self.meter.after_send(arm, role, made, self.clock.time())   # what the client reports, beyond the one
                # a long session's requests between its priming and its check (Pi's warmer, pi-cache-keeper's keep-warm):
                # each its own row, before the check's; they count against the meter, never as the check
                for k in r.get("keep_warm") or []:
                    self._emit({"kind": "request", "arm": arm, "client": self.d[arm].client, "role": "keep-warm",
                                "sample": sid, **{x: v for x, v in k.items()}})
                    self.see(arm, k.get("limit_headers"))
                self._emit({"kind": "request", "arm": arm, "client": self.d[arm].client, "role": role, "sample": sid,
                            "t": now_iso(t0), **{k: v for k, v in r.items() if k not in ("handle", "t0", "keep_warm")}})
                self.see(arm, r.get("limit_headers"))
                if r.get("stop"):
                    raise Stop(r["stop"])
                if r.get("limit_sign"):
                    raise Stop(f"{arm}: a limit, quota or wait sign in an answer")
                why = self.tier_changed(r)
                if why:
                    raise Stop(f"{arm}: {why}")
                self.guard()      # stopped from outside while this request ran (the watcher): nothing more is sent
                return r
            except Stop as e:
                self._record_stop(e)
                raise

    def see(self, arm, headers):
        """One answer's headers to the meter. Its last reading is that answer's whenever the answer carries one, and a
        `meter` row records each new reading as it comes (the first real window's rows showed the reading only at
        the projections, before blocks of rounds); a Stop when the reading passes a limit."""
        if not self.meter:
            return
        with self._lock:
            before = self.meter.last
            why = self.meter.see(headers, self.clock.time())
            if self.meter.last is not None and self.meter.last != before:
                self._emit({"kind": "meter-reading", "t": now_iso(self.clock.time()), "reading_first": self.meter.first,
                            "reading_last": self.meter.last, "from": arm})
            if why:
                raise Stop(why)

    def tier_changed(self, r):
        """A 1-hour pair whose answer wrote for 5 minutes and not for 1 hour: the plan's overage (5.3), where the run
        ends, as `tier-changed` does in the lifetime runs."""
        if self.p.get("lifetime") != "1h":
            return None
        for u in [r.get("usage")] + [k.get("usage") for k in r.get("keep_warm") or []]:
            u = u or {}
            if (u.get("cache_write_5m") or 0) > 0 and not (u.get("cache_write_1h") or 0):
                return "a 5-minute cache write where 1 hour was asked (the plan's overage?): stopped"
        return None

    def sid(self, *parts):
        return "gt-" + "-".join([self.tag, *[str(p) for p in parts]])

    # 1. baselines and sizes
    def baselines(self):
        for arm in self.arms:
            sid = self.sid(arm, "base")
            r = self.call(arm, "baseline", sid, lambda to, a=arm, s=sid: _driver_call(self.d[a].baseline, s, timeout=to))
            b = (r.get("usage") or {}).get("input") if r.get("ok") else None
            if not b:
                raise Stop(f"{arm}: no baseline")
            self.baseline[arm] = b
            if len(self.arms) == 1 and r.get("calls") == 1 and r.get("response_statuses") == [200] and r.get("model_ok"):
                self.say("account check: one model request, HTTP 200")
        own = [a for a in self.arms if a == "own"]
        self.sizes = sizes_of({a: self.baseline[a] for a in self.arms}, bool(own),
                              real=self.p.get("real_tokens", REAL_TOKENS))
        if self.p["size"] == "floor":
            if not self.sizes["floor_window"]:
                raise Stop(f"no floor window: F is {self.sizes['vendor_floor']}, not below three quarters of real "
                           "(real stands for it)")
            self.sizes["target"] = self.sizes["vendor_floor"]
        else:
            self.sizes["target"] = self.sizes["real"]
        self.write({"kind": "sizes", "baselines": dict(self.baseline), **self.sizes})

    # 2. controls, which size each arm
    def size_arm(self, arm):
        target = self.sizes["target"]
        b = self.baseline[arm]
        # the first guess: the tokens per word a Pi arm of this window measured already (the same model's tokenizer
        # and the same random block; 2026-12-03, Muse: 2.44, so 2.3 put every first control ~6% over), else 2.3
        prior = [v for a, v in self.tpw.items() if a != "own" and a != arm]
        tpw = prior[-1] if prior and arm != "own" else TOKENS_PER_WORD
        checked, primes, cold, sized = 0, 0, 0, 0
        while True:
            primes += 1
            if primes > 3:
                raise Stop(f"{arm}: no control could be primed")
            words = words_for(target, b, tpw)
            sid = self.sid(arm, "c", primes)
            pr = self.call(arm, "prime", sid, lambda to, a=arm, s=sid, w=words: _driver_call(self.d[a].prime, s, w, timeout=to))
            if not pr.get("ok") or not pr.get("usage"):
                self.unchecked(arm, sid)
                continue
            got = pr["usage"]["input"]
            rec = {"kind": "sizing", "arm": arm, "control": primes, "words": words, "target": target}
            if (calls := pr.get("calls") or 1) > 1:
                # The tool follow-up grew the input at 12:02 (35,013 to 36,646). Record the prime's own size
                # and retry without learning a new tokens-per-word estimate from a multi-request turn.
                self.write({**rec, "calls": calls, "priming_tokens": pr.get("first_input"),
                            "last_request_tokens": got, "tokens_per_word": round(tpw, 4)})
                self.unchecked(arm, sid)
                continue
            tpw = max((got - b) / float(words), 0.01)
            self.tpw[arm] = tpw
            off = off_by(got, target)
            self.write({**rec, "priming_tokens": got, "off": round(off, 4), "tokens_per_word": round(tpw, 4)})
            sized += 1
            if off > SIZE_TOLERANCE:
                self.unchecked(arm, sid)
                if sized >= 2:
                    raise Stop(f"{arm}: its priming is {got} tokens, {off * 100:.1f}% off the target {target} after "
                               "the corrected length: stopped before any sample is primed")
                continue
            self.clock.sleep(max(0, pr["t0"] + self.control_age - self.clock.time()))
            cr = self.call(arm, "control", sid, lambda to, a=arm, s=sid, p=pr: _driver_call(self.d[a].check, s, p, timeout=to))
            age = cr["t0"] - pr["t0"]
            warm = self.warm(arm, pr, cr)
            late = CR.late(age, self.control_age)
            attributed = arm not in GATEWAY_ARMS or str(cr.get("account") or "").startswith("gw:")
            valid_control = bool(warm) and not late and cr.get("calls") == 1 and bool(cr.get("model_ok")) and attributed
            checked += 1
            self.write({"kind": "control", "arm": arm, "control": checked, "warm": warm, "age_s": round(age, 1),
                        **({"late": True} if late else {})})
            if valid_control:
                self.observable[arm] = True
                return
            if not warm:
                cold += 1
            if checked >= 2:
                self.observable[arm] = False
                return

    def unchecked(self, arm, sid):
        """A control's priming that is never checked: its check's slot back to the request cap, and a long session's
        process ended now."""
        if self.cap:
            self.cap.release(sid)
        if hasattr(self.d[arm], "abandon"):
            self.d[arm].abandon(sid)

    def warm(self, arm, pr, cr):
        """Warm: the cache read covers the arm's baseline and at least half of the block (probe.py, codex_cache_ab.py)."""
        if not (pr.get("usage") and cr.get("usage")):
            return None
        b = self.baseline[arm]
        blk = max(pr["usage"]["input"] - b, 1)
        return cr["usage"]["cache_read"] >= b + blk / 2.0

    # 3. the rounds
    def plan_rounds(self, start=0, count=None, arms=None):
        """The rounds start .. start + count, as lists of (arm, size, target, age). The long-session arms are only in
        the rounds fit_sessions gives (no more than MAX_OPEN_SESSIONS of their processes open at once); the others in
        every round."""
        ages = sorted(self.p["ages_s"], reverse=True)   # the longer age first: its wait covers the others' priming
        arms = arms if arms is not None else [a for a in self.arms if self.observable.get(a)]
        count = self.rounds if count is None else count
        sess = session_arms(arms)
        fit = set(fit_sessions(count, ages, len(sess), self.gap))
        self.session_plan[start] = {"rounds": count, "session_rounds": sorted(start + i for i in fit),
                                    "session_arms": sess} if sess else {}
        out = []
        for r in range(start, start + count):
            k = r % len(arms)
            order = arms[k:] + arms[:k]
            if r - start not in fit:
                order = [a for a in order if a not in sess]
            items = [(a, self.p["size"], self.sizes["target"], age) for age in ages for a in order]
            if self.small and self.p["size"] == "real":
                items += [(a, f"small-{t}", t, ages[0]) for t in self.sizes["small"] for a in order
                          if a in self.p["small_arms"]]
            out.append(items)
        return out

    def new_sample(self, rnd, arm, size, target, age):
        sid = self.sid(arm, size, f"{age}s", f"r{rnd}")
        rec = {"kind": "sample", "sample": sid, "arm": arm, "round": rnd, "size": size, "target_tokens": target,
               "age_s": age, "outcome": None}
        self.samples[sid] = rec
        return rec

    def judge(self, rec, pr, cr, t_check):
        with self._lock:
            self.answers[rec["sample"]] = (pr, cr, t_check)
            why = []
            for name, x in (("prime", pr), ("check", cr)):
                if x.get("calls") != 1:
                    why.append(f"{name}: {x.get('calls')} model requests")
                if not x.get("usage"):
                    why.append(f"{name}: no answer")
                if not x.get("model_ok"):
                    why.append(f"{name}: the answer is not shown to be {self.p['model']}")
                if not x.get("transport_ok", True):
                    why.append(f"{name}: not over the arm's transport")
                if rec["arm"] in GATEWAY_ARMS and not str(x.get("account") or "").startswith("gw:"):
                    why.append(f"{name}: no account named on the answer")
            if pr.get("account") != cr.get("account"):
                why.append("prime and check answered by different accounts")
            age = round(t_check - pr["t0"], 1)
            late = age > rec["age_s"] * 1.1 + 90
            if late:
                why.append("late")
            tokens = (pr.get("usage") or {}).get("input")
            if tokens and off_by(tokens, rec["target_tokens"]) > SIZE_TOLERANCE:
                why.append(f"priming {tokens} tokens, outside 3% of {rec['target_tokens']}")
            rec.update(real_age_s=age, priming_tokens=tokens, warm=self.warm(rec["arm"], pr, cr),
                       check_cache_read=(cr.get("usage") or {}).get("cache_read"))
            if "keep_warm" in cr:   # the long session: what kept it warm between priming and check, apart from the check
                rec["keep_warm"] = {"requests": len(cr["keep_warm"]),
                                    "hit": sum(1 for k in cr["keep_warm"] if (k.get("usage") or {}).get("cache_read")),
                                    **(cr.get("warmer") or {})}
            rec["outcome"] = "counted" if not why else "not counted"
            rec["not_counted_because"] = why

    def run_rounds(self):
        """The window's rounds; then, when a comparison is short of counted rounds (fewer than 11 of 12: the chief's
        rule of 2026-11-29), the rounds up to the next stage in the same window, when the meter allows them."""
        self.run_plan(self.plan_rounds(), 0)
        self.take_accounts()
        broken = self.broken_arms()
        short = self.short_comparisons()
        if broken and self.extend:
            # extra rounds cannot make an arm that counts nothing count: the window is not extended, for any
            # comparison, and the arm is reported broken (the first real window ran 12 rounds more for a session arm
            # that counted none of its samples, 2026-11-29)
            why = "no counted sample in " + ", ".join(f"{a} ({b['samples']} samples: {b['why']})"
                                                      for a, b in sorted(broken.items()))
            self.write({"kind": "extend", "refused": why, "broken": sorted(broken), "short": short})
            self.say(f"rounds: not extended: {why}")
            return
        if not short or not self.extend:
            return
        nxt = next((x for x in R.STAGES if x > self.planned), None)
        if nxt is None:
            return
        plan = self.plan_rounds(start=self.planned, count=nxt - self.planned)
        ends = self.clock.time() + planned_span_s(self.p["ages_s"], nxt - self.planned, self.gap, setup=self.gap)
        if self.end_by is not None and ends > self.end_by:
            why = f"the rounds would end at {local(ends):%H:%M}, after {local(self.end_by):%H:%M} local"
            self.write({"kind": "extend", "refused": why, "short": short})
            self.say(f"rounds: {', '.join(short)} short of counted rounds; not extended: {why}")
            return
        if self.meter:
            why = self.meter.project(self.plan_requests(plan), self.clock.time(), self.sizes["target"])
            if why:
                self.write({"kind": "extend", "refused": why, "short": short})
                self.say(f"rounds: {', '.join(short)} short of counted rounds; not extended: {why}")
                return
        self.write({"kind": "extend", "from": self.planned, "to": nxt, "short": short})
        self.say(f"rounds: {', '.join(short)} short of counted rounds: {nxt - self.planned} more rounds")
        first = self.planned
        self.planned = nxt
        self.run_plan(plan, first)

    def short_comparisons(self):
        """The comparisons undecided for want of counted rounds (fewer than parity_rule.min_counted of the planned).
        A long-session arm held to fewer rounds by the cap of open sessions never asks for more rounds: its rounds
        are added up over windows."""
        return sorted(k for k, c in self.comparisons().items()
                      if c.get("short_of_counted") and c["result"] == R.UNDECIDED and c["planned"] == self.planned
                      and c["n"] > 0)

    def broken_arms(self):
        """The arms with samples in the window and not one counted: {arm: {"samples", "why"}} (`why`: the reason
        most of its samples were not counted). Such an arm stops the window's extension and is reported broken."""
        out = {}
        for arm in self.arms:
            mine = [r for r in self.samples.values() if r["arm"] == arm and r.get("outcome") is not None]
            if not mine or any(r["outcome"] == "counted" for r in mine):
                continue
            reasons = {}
            for r in mine:
                for x in r.get("not_counted_because") or [r["outcome"]]:
                    reasons[x] = reasons.get(x, 0) + 1
            out[arm] = {"samples": len(mine), "why": max(sorted(reasons), key=reasons.get) if reasons else None}
        self.broken = out
        return out

    def take_accounts(self):
        """The gateway's record of the answers through it (`accounts_from`), read when one of them reached the window
        without its account's marker: name_accounts. Never stops the window: a log that cannot be read names nothing."""
        if not self.accounts_from or not any(
                not (pr.get("account") and cr.get("account")) for sid, (pr, cr, _) in self.answers.items()
                if self.samples.get(sid, {}).get("arm") in GATEWAY_ARMS):
            return 0
        try:
            rows = self.accounts_from()
        except Exception as e:  # noqa: BLE001 - the window goes on; its samples stay as judged
            self.say(f"accounts from the gateway's log: not read ({type(e).__name__})")
            return 0
        n = self.name_accounts(rows or [])
        if n:
            self.write({"kind": "accounts", "named_from_the_gateway_log": n})
        return n

    def name_accounts(self, rows):
        """A gateway arm's priming or check whose answer reached the client without the account's marker (the
        session arm over the WebSocket in the first real window) is named by the gateway's own record of that answer:
        the upstream row of its sample and role (harness/parity_upstream.py, read from the request log: the marker on
        the turn's `response.created` frame). The sample is then judged again, with every other condition as before:
        a priming and a check named by two accounts still do not count. Returns how many samples were named."""
        by = {}
        for r in rows:
            if r.get("websocket_unsplit") or not r.get("account"):
                continue
            kind = "prime" if r.get("role") in PRIME_ROLES else "check" if r.get("role") in CHECK_ROLES else None
            if kind:
                by.setdefault((r["sample"], kind), set()).add(str(r["account"]).replace("sha12:", ""))
        named = 0
        for sid, (pr, cr, tc) in list(self.answers.items()):
            rec = self.samples.get(sid)
            if not rec or rec["arm"] not in GATEWAY_ARMS:
                continue
            changed = False
            for kind, x in (("prime", pr), ("check", cr)):
                accts = by.get((sid, kind))
                if not x.get("account") and accts:
                    x["account"] = "gw:" + ",".join(sorted(accts))
                    changed = True
            if changed:
                self.judge(rec, pr, cr, tc)
                rec["account_from"] = "the gateway's log"
                named += 1
        return named

    @staticmethod
    def plan_requests(plan):
        """The requests of planned rounds by size, {tokens: n} (2 a sample): what Meter.project prices."""
        out = {}
        for items in plan:
            for _, _, target, _ in items:
                out[target] = out.get(target, 0) + 2
        return out

    def project(self, remaining, rounds_from):
        """The meter's projection of what is still to be sent; a Stop when it passes a limit."""
        if not self.meter:
            return
        why = self.meter.project(remaining, self.clock.time(), self.sizes["target"])
        self.write({"kind": "meter", "reading_fresh": (self.meter.fresh or {}).get("reading"),
                    "reading_first": self.meter.first, "reading_last": self.meter.last,
                    "projected_week_points": self.meter.projection,
                    "projected_reading": getattr(self.meter, "projected_reading", None),
                    "limits": self.meter.limits, "rounds_from": rounds_from})
        if why:
            raise Stop(why)

    def _execute_check(self, t, sid, pr):
        try:
            # Never launch a check early: wait until clock.time() >= due (t = pr["t0"] + age_s).
            while True:
                self._check_stopped()
                tc = self.clock.time()
                if tc >= t:
                    break
                self._sleep(t - tc)
            with self._lock:
                rec = self.samples[sid]
            arm = rec["arm"]
            cr = self.call(arm, "check", sid, lambda to, a=arm, s=sid, p=pr: _driver_call(self.d[a].check, s, p, timeout=to))
            self.judge(rec, pr, cr, cr["t0"])
        except Stop as e:
            self._record_stop(e)
        except BaseException as e:
            self._record_fatal(e)

    def _run_plan_concurrent(self, plan, first):
        """Dispatch due checks concurrently at their exact due time on a bounded worker pool while primes run in
        sequence on the calling thread. A check is queued only after its own prime returns; on stop, no new checks or
        primes are dispatched and all in-flight worker threads join before returning. At the request cap
        (room_for_sample) no sample is primed any more, the due checks still run, and the cap's Stop is raised once
        they have."""
        due = []          # (due time, seq, sample id, prime result)
        seq = 0
        primes_done = False
        capped = None     # the request cap's reason to prime no more: the primed samples are still checked
        scale = getattr(self.clock, "scale", 1.0)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CHECK_WORKERS,
                                                     thread_name_prefix="parity-check")

        def dispatch():
            try:
                while True:
                    ready = []
                    with self._lock:
                        if self._stop_exc is not None or self._fatal_exc is not None:
                            return
                        if self.clock.reason or self.clock.wake.is_set():
                            self._record_stop(Stop(self.clock.reason or "stopped"))
                            return
                        now = self.clock.time()
                        while due and due[0][0] <= now:
                            ready.append(heapq.heappop(due))
                        if not ready:
                            if not due:
                                if primes_done:
                                    return
                                self._cond.wait()
                            else:
                                wait_s = due[0][0] - now
                                self._cond.wait(timeout=min(max(0.0, wait_s * scale), 30.0))
                            continue
                    for t, _, sid, pr in ready:
                        with self._lock:
                            if self._stop_exc is not None or self._fatal_exc is not None:
                                return
                        pool.submit(self._execute_check, t, sid, pr)
            except BaseException as e:
                self._record_fatal(e)

        with self._watch_clock():
            dispatcher = threading.Thread(target=dispatch, name="parity-dispatch", daemon=True)
            dispatcher.start()
            try:
                start = self.clock.time()
                for i, items in enumerate(plan):
                    rnd = first + i
                    begin = start + i * self.gap
                    self._sleep(max(0.0, begin - self.clock.time()))
                    for arm, size, target, age in items:
                        with self._lock:
                            self._check_stopped()
                            capped = self.room_for_sample()
                            if capped:
                                break
                            rec = self.samples[self.sid(arm, size, f"{age}s", f"r{rnd}")]
                            words = words_for(target, self.baseline[arm], self.tpw[arm])
                            rec["words"] = words
                            rec["prime_sent"] = True   # from here on, the sample was primed or its priming was tried
                        sid = rec["sample"]
                        pr = self.call(arm, "prime", sid, lambda to, a=arm, s=sid, w=words: _driver_call(self.d[a].prime, s, w, timeout=to))
                        with self._lock:
                            self.primed_any = True
                            if not pr.get("ok"):
                                rec.update(outcome="not counted",
                                           not_counted_because=[f"prime failed ({pr.get('error_kind')})"])
                                continue
                            rec["primed"] = now_iso(pr["t0"])
                            seq += 1
                            heapq.heappush(due, (pr["t0"] + age, seq, sid, pr))
                            self._cond.notify_all()
                    if capped:
                        break
            except Stop as e:
                self._record_stop(e)
            except BaseException as e:
                self._record_fatal(e)
            finally:
                with self._lock:
                    primes_done = True
                    self._cond.notify_all()
                dispatcher.join()
                pool.shutdown(wait=True)
        self._check_stopped()
        if capped:
            raise Stop(capped)

    def room_for_sample(self):
        """The request cap's reason to prime no more samples (no room for one more priming and its check), or None.
        The samples primed already are still checked: each priming took its check's slot."""
        return self.cap.refusal("prime", None) if self.cap else None

    def run_plan(self, plan, first):
        self.project(self.plan_requests(plan), first)
        with self._lock:
            for i, items in enumerate(plan):
                for arm, size, target, age in items:
                    self.new_sample(first + i, arm, size, target, age)
        if isinstance(self.clock, Clock):
            self._run_plan_concurrent(plan, first)
            return
        due = []          # (due time, sample id, prime result)
        capped = None
        start = self.clock.time()
        for i, items in enumerate(plan):
            rnd = first + i
            begin = start + i * self.gap
            while due and due[0][0] <= begin:
                self.check_due(due)
            self.clock.sleep(max(0, begin - self.clock.time()))
            for arm, size, target, age in items:
                while due and due[0][0] <= self.clock.time():
                    self.check_due(due)
                capped = self.room_for_sample()
                if capped:
                    break
                rec = self.samples[self.sid(arm, size, f"{age}s", f"r{rnd}")]
                words = words_for(target, self.baseline[arm], self.tpw[arm])
                rec["words"] = words
                rec["prime_sent"] = True   # from here on, the sample was primed or its priming was tried
                pr = self.call(arm, "prime", rec["sample"], lambda to, a=arm, s=rec["sample"], w=words: _driver_call(self.d[a].prime, s, w, timeout=to))
                self.primed_any = True
                if not pr.get("ok"):
                    rec.update(outcome="not counted", not_counted_because=[f"prime failed ({pr.get('error_kind')})"])
                    continue
                rec["primed"] = now_iso(pr["t0"])
                heapq.heappush(due, (pr["t0"] + age, rec["sample"], id(pr), pr))
            if capped:
                break
        while due:
            self.check_due(due)
        if capped:
            raise Stop(capped)

    def check_due(self, due):
        t, sid, _, pr = heapq.heappop(due)
        self.clock.sleep(max(0, t - self.clock.time()))
        rec = self.samples[sid]
        tc = self.clock.time()
        try:
            cr = self.call(rec["arm"], "check", sid, lambda to, a=rec["arm"], s=sid, p=pr: _driver_call(self.d[a].check, s, p, timeout=to))
        except Stop:
            heapq.heappush(due, (t, sid, id(pr), pr))
            raise
        self.judge(rec, pr, cr, cr["t0"])

    # the whole window
    def run(self, smoke=False):
        self.write({"kind": "start", "t": now_iso(self.clock.time()), "tool": "parity", "tag": self.tag,
                    **{k: self.p[k] for k in ("route", "model", "lifetime", "effort", "arms", "reference", "ages_s",
                                              "documented_s", "expected", "size")},
                    "real_tokens": self.p.get("real_tokens", REAL_TOKENS),
                    **({"thinking": thinking_note(self.p)} if thinking_note(self.p) else {}),
                    **({"reference_why": self.p["reference_why"]} if self.p.get("reference_why") else {}),
                    "rounds": self.rounds, "small": self.small, "round_gap_s": self.gap, "extend": self.extend,
                    "drivers": {a: self.d[a].shown() for a in self.arms}})
        reason = "done"
        try:
            self.baselines()
            if smoke:
                reason = "smoke: baselines and sizes only"
                return self.end(reason)
            # the whole rest of the window, before any control is primed: the controls (2 requests an arm, at the
            # target) and every round as planned with every arm
            ahead = self.plan_requests(self.plan_rounds(arms=list(self.arms)))
            ahead[self.sizes["target"]] = ahead.get(self.sizes["target"], 0) + 2 * len(self.arms)
            self.project(ahead, "controls")
            for arm in self.arms:
                self.size_arm(arm)
            ref = self.p["reference"]
            if not self.observable.get(ref):
                raise Stop(f"the reference arm {ref} has no observable cache (both controls cold)")
            # a window of one arm (the Muse 24-hour pair's default: gw alone, Muse Code cannot ask 24 hours) measures
            # that arm's lifetime and compares nothing; a window of more needs two to compare
            if len(self.arms) > 1 and sum(1 for a in self.arms if self.observable.get(a)) < 2:
                raise Stop("fewer than two arms with an observable cache")
            self.run_rounds()
        except Stop as e:
            reason = str(e)
            self.stopped = reason
        self.take_accounts()
        return self.end(reason)

    def end(self, reason):
        for rec in self.samples.values():
            if rec["outcome"] is None:
                rec["outcome"] = "not checked" if rec.get("prime_sent") else "not primed"
                rec["not_counted_because"] = [reason]
            self.write(rec)
        counts = {}
        for rec in self.samples.values():
            counts[rec["outcome"]] = counts.get(rec["outcome"], 0) + 1
        comparisons = self.comparisons()
        summary = {"kind": "end", "t": now_iso(self.clock.time()), "reason": reason, "samples": len(self.samples),
                   "rounds_planned": self.planned, "outcomes": counts, "observable": dict(self.observable), "sizes": self.sizes,
                   "comparisons": comparisons, "stopped": self.stopped is not None,
                   "broken": self.broken_arms() or None,
                   "meter": None if not self.meter else {"reading_first": self.meter.first,
                                                         "reading_last": self.meter.last},
                   "session_rounds": self.session_rounds_planned() or None,
                   "efforts_sent": self.efforts_sent or None,
                   **({"request_cap": self.cap.record()} if self.cap else {})}
        self.write(summary)
        self.say(f"end: {reason}; {len(self.samples)} samples: {counts}")
        if self.cap:
            cap = summary["request_cap"]
            self.say(f"requests: {cap['requests_sent']} sent of at most {cap['max_requests']} (--max-requests); "
                     f"refused by the cap: {cap['requests_refused_by_cap']}")
        if self.efforts_sent:
            self.say(f"efforts sent (Pi's requests, by the recorder): {json.dumps(self.efforts_sent, sort_keys=True)}")
        return summary

    def comparisons(self, pairs=None, rounds=None):
        """Each arm against the reference, per size and age, by harness/parity_rule.py (one window: one day).
        `pairs`: [(arm, reference)] to compare instead (the replay's `session` against `gw`), keyed `arm~ref|size|age`;
        `rounds`: only the rounds below it."""
        if pairs is not None:
            return self._pairs(pairs, rounds)
        day = local(self.clock.time()).date().isoformat()
        out = {}
        by = {}
        for rec in self.samples.values():
            w = rec.get("warm") if rec["outcome"] == "counted" else None
            by.setdefault((rec["size"], rec["age_s"], rec["round"]), {})[rec["arm"]] = w
        for (size, age, rnd), warm in sorted(by.items()):
            # a small size has no vendor client: Pi direct is its reference
            ref = "pi" if size.startswith("small") else self.p["reference"]
            if ref not in warm:
                continue
            for arm in warm:
                if arm == ref:
                    continue
                key = f"{arm}|{size}|{age}"
                out.setdefault(key, []).append({"ref": warm.get(ref), "arm": warm.get(arm), "day": day})
        planned = self.session_rounds_planned()
        return {k: {x: v for x, v in R.compare(rs, planned=planned.get(k.split("|")[0], {}).get("rounds", self.planned)
                                               ).items() if x != "by_day"}
                for k, rs in out.items()}

    def _pairs(self, pairs, rounds=None):
        day = local(self.clock.time()).date().isoformat()
        by = {}
        for rec in self.samples.values():
            if rounds is not None and rec["round"] >= rounds:
                continue
            w = rec.get("warm") if rec["outcome"] == "counted" else None
            by.setdefault((rec["size"], rec["age_s"], rec["round"]), {})[rec["arm"]] = w
        out = {}
        for (size, age, rnd), warm in sorted(by.items()):
            for arm, ref in pairs:
                if arm in warm and ref in warm:
                    out.setdefault(f"{arm}~{ref}|{size}|{age}", []).append(
                        {"ref": warm.get(ref), "arm": warm.get(arm), "day": day})
        n = rounds if rounds is not None else self.planned
        return {k: {x: v for x, v in R.compare(rs, planned=n).items() if x != "by_day"} for k, rs in out.items()}

    def session_rounds_planned(self):
        """Per long-session arm held to fewer rounds than the others: {arm: {"rounds", "of", "why"}}."""
        out = {}
        for blk in self.session_plan.values():
            for a in blk.get("session_arms") or []:
                o = out.setdefault(a, {"rounds": 0, "of": 0})
                o["rounds"] += len(blk["session_rounds"])
                o["of"] += blk["rounds"]
        return {a: dict(o, why=f"no more than {MAX_OPEN_SESSIONS} long-session processes open at once")
                for a, o in out.items() if o["rounds"] < o["of"]}


# --- the command ----------------------------------------------------------------------------------------------------

def client_home():
    g = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    return os.path.abspath(g) if g else None


def dry_run(pair, args, say=print):
    """What the window would do. Nothing is sent, started, read from a login or a configuration, or written."""
    est = requests_estimate(pair, args.rounds, args.small)
    say(f"parity, dry run: {pair['route']} {pair['model']} lifetime {pair['lifetime'] or 'default'} at the {pair['size']} "
        f"size; nothing is sent")
    say(f"  thinking level: {thinking_note(pair) or pair['effort']}")
    if pair.get("reference_why"):
        say(f"  reference: {pair['reference']}, instead of the plan's: {pair['reference_why']}")
    say(f"  arms: {', '.join(pair['arms'])} (reference {pair['reference']}); small sizes for "
        f"{', '.join(pair['small_arms']) or 'none'}{'' if args.small else ' (not in this window: --small)'}")
    say(f"  ages: {', '.join(f'{a}s' for a in pair['ages_s'])} (documented lifetimes "
        f"{', '.join(f'{a}s' for a in pair['documented_s']) or 'none'}: each checked exactly, and the next age)")
    say(f"  sizes: real {pair.get('real_tokens', REAL_TOKENS)} tokens or the vendor client's floor F (its largest baseline + {MIN_BLOCK_TOKENS}, "
        f"to 1,000), whichever is larger; a floor window of its own when F is below {int(FLOOR_SHARE * 100)}% of real; "
        f"small {', '.join(map(str, SMALL_TOKENS))}; every priming within {int(SIZE_TOLERANCE * 100)}%")
    if getattr(args, "no_extend", False):
        ext_note = "automatic extension disabled (--no-extend)"
    elif pair.get("overnight"):
        ext_note = "automatic extension disabled (overnight window)"
    else:
        ext_note = (f"a comparison with fewer than {R.min_counted(args.rounds)} of {args.rounds} counted rounds "
                    "adds rounds up to the next stage, within the meter's limits")
    say(f"  rounds: {args.rounds}, at least {ROUND_GAP_S} s apart; about {est} requests in the window; {ext_note}")
    smoke = getattr(args, "smoke", False)
    if not smoke:
        say(f"  requests: about {est} is an estimate, not a bound: an arm whose control is primed again sends up to "
            f"{CONTROL_EXTRA_REQUESTS} more ({est + CONTROL_EXTRA_REQUESTS * len(pair['arms'])} in all)")
    cap = getattr(args, "max_requests", None)
    n = len(pair["arms"]) if smoke else est   # this command's own count: --smoke sends a baseline an arm
    if cap is None:
        say("  hard request cap: none (--max-requests not given)")
    else:
        why = request_cap_refusal(pair)
        say(f"  hard request cap: {cap} requests (--max-requests): request {cap + 1} is never sent, and a priming only "
            "when its check's request is free; the command then stops"
            + (f"; --go refused: {why}" if why else "")
            + (f"; below this command's estimate of {n}: its last samples would not be primed" if cap < n else ""))
    sess = session_arms(pair["arms"])
    if sess:
        fit = fit_sessions(args.rounds, pair["ages_s"], len(sess))
        per = len(sess) * len(pair["ages_s"])
        if len(fit) < args.rounds:
            windows = math.ceil(ROUNDS / float(len(fit))) if fit else None
            say(f"  long sessions: {', '.join(sess)} in {len(fit)} of {args.rounds} rounds ({per} session processes a "
                f"round, never more than {MAX_OPEN_SESSIONS} open at once); "
                + (f"their {ROUNDS} rounds take {windows} windows" if windows else "none fits: drop an age or an arm"))
        else:
            say(f"  long sessions: {', '.join(sess)} in every round (never more than {MAX_OPEN_SESSIONS} session "
                "processes open at once)")
    if args.small:
        why = small_allowed(pair)
        if why:
            say(f"  small rows: refused: {why}")
    pts = points_estimate(pair, args.rounds, args.small and not small_allowed(pair))
    if pts is not None:
        say(f"  meter: about {pts:g} points of the weekly meter projected for this window (at "
            f"{pair['limits']['points_per_request']:g} a request of {REAL_TOKENS} tokens); the owner's limits "
            f"{json.dumps({k: v for k, v in pair['limits'].items() if k in ('week_points', 'start_below')})}")
    say(f"  meter limits: {json.dumps(pair['limits'])}")
    say(f"  scratch gateway: {'yes, on a port from 18500 to 18599 (never 8317 or 8787)' if 'gw' in pair['arms'] else 'none'};"
        f" settings: {'the seven request-shaping keys of the live configuration' if pair['settings'] == 'copy' else 'defaults'}")
    lock = tvs_lock_path()
    say(f"  Team vs Solo lock: {'held now: --go would be refused' if lock and os.path.lexists(lock) else ('free' if lock else 'not found: --go would be refused')}"
        f"; looked for every {WATCH_S:g} s during the window, which then kills every child and ends")
    plan_s = planned_span_s(pair["ages_s"], args.rounds)
    win = allowed_hours(pair["limits"])
    if getattr(args, "at", None):
        # a plan for a start at --at (today's date; only the time of day matters to the day's rule)
        hh, mm = (int(x) for x in args.at.split(":"))
        t0 = local(time.time()).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        end_by = day_end(t0, pair["limits"])
        fit = rounds_that_fit(pair["ages_s"], t0, end_by)
        first_check = t0 + SETUP_S + min(pair["ages_s"])
        why = overnight_refusal(pair, t0, args.rounds) if pair.get("overnight") else \
            daytime_refusal(t0, t0 + plan_s, pair["limits"])
        if pair.get("overnight"):
            fit = args.rounds if not why else 0
        say(f"  at {args.at}: {args.rounds} rounds, the first round primed from about "
            f"{local(t0 + SETUP_S):%H:%M:%S}, the last round's from {local(t0 + plan_s - END_SLACK_S - max(pair['ages_s']) - ROUND_SPREAD_S):%H:%M:%S}; "
            f"first check about {local(first_check):%H:%M:%S}, last check due by {local(t0 + plan_s - END_SLACK_S):%H:%M:%S}, "
            f"planned end {local(t0 + plan_s):%H:%M:%S}; the day ends {local(end_by):%H:%M}; "
            f"rounds that fit: {fit}; --go {'refused: ' + why if why else 'accepted'}")
        say(f"  processes: the runner, {'one scratch gateway, ' if any(a in GATEWAY_ARMS for a in pair['arms']) else ''}"
            f"primes sequentially and due checks concurrently (at most {MAX_CHECK_WORKERS} check workers; "
            f"`pi -p`, ended after each request); long-session processes: "
            f"{len(session_arms(pair['arms']))} arm(s), at most {MAX_OPEN_SESSIONS} open")
    if win is None:
        lo, hi = pair["limits"]["night_hours"]
        say(f"  the day: the owner's hours for this route ({lo:02d}:00 to {hi:02d}:00) and the day (08:00 to 20:30) "
            "do not meet: --go is refused until the owner's hours move")
    else:
        say(f"  the day: a window starts from {_hm(win[0])} to {_hm(win[1])} local and is planned to end by "
            f"{_hm(win[2])} (this one takes about {plan_s / 60:.0f} minutes); Team vs Solo's rounds start at 22:00")
    lim = pair["limits"]
    if ("week_points" in lim or "start_below" in lim) and not lim.get("header"):
        say("  meter: its header is not known on this route: the first window is the smoke run (--smoke), its "
            "requests recorded as spent")
    elif "start_below" in lim:
        say("  meter: a fresh reading before the setup (never a saved one); no window at or above "
            f"{lim['start_below']:g}%, and none primes when its projection would reach it")
    if pair["route"] in NIGHT_ROUTES:
        say("  the weekly night: not across Monday 23:00 to Tuesday 11:30 (Bucharest); the login's night lock is taken")
    if LOGIN_CLIENT.get(pair["route"]) == "muse":
        # looked at, never opened: whether the owner's step has left its one login file
        g = client_home()
        folder = os.path.join(g, "muse-code", "meta-login") if g else None
        n = len([x for x in os.listdir(folder) if x.startswith("meta-") and x.endswith(".json")]) \
            if folder and os.path.isdir(folder) else None
        say("  credential: the measuring setup's own Muse login (<client-home>/muse-code/meta-login, the owner's step, "
            "plan/muse-login.md): " + ("present (one file; not opened by a dry run)" if n == 1 else
                                       "not there yet: --go would be refused" if not n else
                                       f"{n} files, not one: --go would be refused")
            + "; Muse Code gets its key as META_API_KEY, the scratch gateway one Meta credential with no device token")
        if pair["settings"] != "copy":
            say("  gateway rules: Provimux's defaults; nothing of the live configuration is copied (its Meta rule asks "
                "24 hours on every request)" + (f"; Pi's arms ask prompt_cache_retention={pair['ask']}"
                                                if pair.get("ask") else "; no arm asks a lifetime"))
    if pair.get("overnight") and getattr(args, "at", None):
        hh, mm = (int(x) for x in args.at.split(":"))
        t0 = local(time.time()).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        def day_of(x):
            n = (x.date() - local(t0).date()).days
            return "" if n == 0 else ("the next day " if n == 1 else f"day +{n} ")
        for a, lo, hi, inside in overnight_times(pair, t0, args.rounds):
            say(f"  overnight: age {DA.label(a)}: checks from {day_of(lo)}{lo:%H:%M} to {day_of(hi)}{hi:%H:%M}"
                f"{'' if inside else ' (outside 08:00 to 20:30: refused)'}")
    if pair.get("overnight") and getattr(args, "at", None):
        hh, mm = (int(x) for x in args.at.split(":"))
        t0 = local(time.time()).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        why = overnight_refusal(pair, t0, args.rounds)
        say(f"  overnight window: one process from the start to the last check, nothing sent from 20:30 to 08:00; "
            f"--go {'refused: ' + why if why else 'accepted'}")
    blocked = [a for a in pair["arms"] if not_built(pair["route"], a)]
    for a in blocked:
        say(f"  arm {a}: {not_built(pair['route'], a)}")
    return 0


# A key route's scratch gateway (P9): the key as one group of Provimux's `api-keys` (the provider group and its base
# url). Built for the OpenAI and Anthropic keys; OpenRouter still waits for its own.
KEY_UPSTREAM = {
    "openai-api": ("codex", "https://api.openai.com/v1"),
    "anthropic-api": ("claude", "https://api.anthropic.com"),
}

# The window's `versions` line (docs/cache-parity.md, "The versions of a window"): the version number of every client
# its arms run, never empty, so that the builder can say what sent each arm's requests (scripts/build_observed.py,
# PARITY_NEEDS). The vendor's client by the key below; Pi, pi-provimux, pi-cache-keeper and Provimux by theirs.
OWN_VERSION_KEY = {"claude-code": "claude_code", "codex-cli": "codex_cli", "devin-cli": "devin_cli",
                   "muse-code": "muse_code"}
VERSION_NUMBER = re.compile(r"\d+(?:\.\d+)+(?:-[A-Za-z]+\.\d+|-R\d+(?:\.\d+)*)?")


def version_number(text):
    """The first version number in a client's own text (`1.7.0`, `0.172.0 (Codex CLI)`, `8.1.8-pmx.4`): the number
    alone, never the text; None when it holds none."""
    m = VERSION_NUMBER.search(text or "")
    return m.group(0) if m else None


def package_version(folder):
    """An extension's version, from its package.json; None when it has none."""
    try:
        with open(os.path.join(folder, "package.json")) as f:
            return version_number(str(json.load(f).get("version") or ""))
    except (OSError, ValueError, TypeError):
        return None


def pi_version(scratch, run=None):
    """Pi's version (`pi --version`), run as the Pi arms run it: offline, its home and agent folder in the scratch
    folder."""
    run = run or subprocess.run
    agent = os.path.join(scratch, "agent-version")
    for d in (agent, os.path.join(scratch, "home"), os.path.join(scratch, "tmp")):
        os.makedirs(d, mode=0o700, exist_ok=True)
    env = {k: os.environ[k] for k in ("PATH", "USER", "LANG", "TERM") if k in os.environ}
    env.update(HOME=os.path.join(scratch, "home"), TMPDIR=os.path.join(scratch, "tmp"), PI_CODING_AGENT_DIR=agent,
               PI_SKIP_VERSION_CHECK="1", PI_OFFLINE="1")
    argv = ports.sandboxed(["pi", "--version"], sandbox_profile(scratch), "pi --version")
    try:
        p = run(argv, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return version_number((p.stdout or "") + "\n" + (p.stderr or "")) if p.returncode == 0 else None


def window_versions(arms, drivers, extension, cache_keeper, provimux, scratch, pi=None):
    """{key: version number} of every client the window's arms run: `pi` (Pi's arms and the long session), the
    vendor's client (`own`), `pi_provimux` and `provimux` (the arms through the scratch gateway), `pi_cache_keeper`
    (the long session). Refused (SystemExit) when any of them is empty: a window that cannot say what sent its
    requests sends nothing. `provimux`: the scratch gateway's {"version", "commit"} (provimux_version). `pi`: a
    stand-in for pi_version (the tests)."""
    out = {}
    if any(a in ("pi", "gw") or a.startswith("session") for a in arms):
        out["pi"] = (pi or pi_version)(scratch)
    if "own" in arms:
        d = drivers["own"]
        out[OWN_VERSION_KEY[d.client]] = d.version()
    if any(a in GATEWAY_ARMS for a in arms):
        out["pi_provimux"] = package_version(extension)
        out["provimux"] = version_number((provimux or {}).get("version"))
    if any(a.startswith("session") for a in arms):
        out["pi_cache_keeper"] = package_version(cache_keeper)
    empty = sorted(k for k, v in out.items() if not v)
    if empty:
        raise SystemExit(f"--go: no version of {', '.join(empty)}: a window records every client's version "
                         "(its `versions` line) or sends nothing")
    return out


def provimux_version(binary):
    """The scratch gateway's Provimux, as its binary names itself (`-version` prints the version line, then refuses
    the flag): {"version", "commit"}, or None when it says neither."""
    try:
        p = subprocess.run([binary, "-version"], env=_env_without_gt_key(), capture_output=True, text=True, timeout=20,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"Provimux Version: (\S+).*?Commit: ([0-9a-f]+)", p.stdout + p.stderr)
    return {"version": m.group(1), "commit": m.group(2)} if m else None


def keep_awake():
    """macOS: the computer stays awake while this process lives (`caffeinate -i -w <pid>`, which ends with it): a
    12-hour window must not lose its checks to sleep."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], env=_env_without_gt_key(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


OVERNIGHT_NOT_BUILT = ("a lifetime whose ages pass the day's end (its checks fall on the next morning, from 08:00) "
                       "needs a window that sends nothing from 20:30 to 08:00 and keeps its sessions overnight: not "
                       "built; refused")
# Built 2026-12-03 for the Muse 24-hour runs (L24): one process holds the window overnight (`pi -p` arms only: a
# session is its file, nothing stays open), sends only from 08:00 to 20:30 local on any day, and stops rather than
# send outside it; every age's checks must fall inside one day's hours (overnight_refusal).
OVERNIGHT_ARMS = ("own", "pi", "gw")


def in_day_hours(t, limits=None):
    """Whether local time t is inside a day's sending hours (from the first start, 08:00, to the end, 20:30)."""
    win = allowed_hours(limits)
    if win is None:
        return False
    x = local(t)
    m = x.hour * 60 + x.minute
    return win[0] <= m < win[2]


def overnight_refusal(pair, t0, rounds=ROUNDS):
    """An overnight window from t0: it starts in the day's start hours, its primings end that day, and each age's
    checks fall inside one day's hours (overnight_times); only arms that keep nothing open overnight. The reason to
    refuse, or None."""
    win = allowed_hours(pair["limits"])
    if win is None:
        return "the route has no hours"
    a = local(t0)
    if not win[0] <= a.hour * 60 + a.minute < win[1]:
        return f"a window starts only from {_hm(win[0])} to {_hm(win[1])} local (it is {a:%H:%M})"
    held = [x for x in pair["arms"] if x not in OVERNIGHT_ARMS]
    if held:
        return f"arm(s) {', '.join(held)} keep a process open between priming and check: not overnight"
    last_prime = t0 + SETUP_S + (rounds - 1) * ROUND_GAP_S + ROUND_SPREAD_S
    if last_prime > day_end(t0, pair["limits"]):
        return f"the primings would end at {local(last_prime):%H:%M}, after the day's end"
    out = [f"{DA.label(x)} ({lo:%a %H:%M} to {hi:%a %H:%M})"
           for x, lo, hi, inside in overnight_times(pair, t0, rounds) if not inside]
    if out:
        return "checks outside 08:00 to 20:30: " + ", ".join(out)
    return None


def overnight_times(pair, t0, rounds=ROUNDS):
    """An overnight lifetime's planned times from a start t0 (dry run only): each age's first and last check, and
    whether it falls in a day's window (08:00 to 20:30, any day)."""
    first, last = t0 + SETUP_S, t0 + SETUP_S + (rounds - 1) * ROUND_GAP_S + ROUND_SPREAD_S
    out = []
    for a in pair["ages_s"]:
        lo, hi = local(first + a), local(last + a)
        inside = all((8, 0) <= (x.hour, x.minute) and (x.hour, x.minute) <= DAY_END for x in (lo, hi)) \
            and lo.date() == hi.date()
        out.append((a, lo, hi, inside))
    return out


def not_built(route, arm):
    if route in KEY_UPSTREAM:
        return None
    if arm.startswith("session") and route not in LOGIN_CLIENT:
        return "the long session goes through the scratch gateway, whose key configuration comes with P9: refused by --go"
    if arm == "pi" and route == "devin":
        return "Pi has no Devin provider"
    if arm == "pi" and route == "meta-subscription":
        return "Pi has no Meta provider of its own here: the Muse key reaches Meta through the scratch gateway"
    if arm == "gw" and route not in LOGIN_CLIENT:
        return "the scratch gateway's key configuration is not built (with the key routes' windows, P9): refused by --go"
    return None


def credential_env(route, g, login=None):
    """Pi direct's credential, for the child's environment only: the login's access token (harness/handoff.py), or
    the route's key from <G>/keys.env (mode 600). Never printed."""
    if route in LOGIN_CLIENT:
        import handoff as H
        return H.pi_env(login or H.read_login(route, g))
    var = {"openrouter": "OPENROUTER_API_KEY", "openai-api": "OPENAI_API_KEY", "anthropic-api": "ANTHROPIC_API_KEY"}[route]
    path = os.path.join(g, "keys.env")
    if os.stat(path).st_mode & 0o077:
        raise SystemExit("--go: <client-home>/keys.env is readable by others: refused")
    with open(path) as f:
        for line in f:
            k, _, v = line.strip().partition("=")
            if k == var and v.strip().strip('"'):
                return {"GT_KEY": v.strip().strip('"')}
    raise SystemExit(f"--go: no {var} in <client-home>/keys.env")


def workday_day_refusal(route, date, g, results_root=None):
    """Symmetric same-day exclusion with harness/workday.py's guard_account_day: refuse starting a parity window
    when a working-day run already claimed this route on `date`."""
    if g:
        ledger = os.path.join(g, "workday", "runs.jsonl")
        try:
            with open(ledger) as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("date") == date and row.get("route") == route:
                        return f"{route} has a working-day run on {date} already ({row.get('run')})"
        except OSError:
            pass
    rroot = os.path.join(ROOT, "results", "workday") if results_root is None else results_root
    if rroot and os.path.isdir(rroot) and any(n.startswith(f"{date}-{route}-") for n in os.listdir(rroot)):
        return f"{route} has a working-day run on {date} in {os.path.relpath(rroot, ROOT)}"
    return None


def go(pair, args, say=print, clock=None, status_run=None, watch_s=WATCH_S, read_meter=None):
    """One window. `clock`, `status_run` (the own client's status command), `watch_s` (how often the watcher looks
    for the Team vs Solo lock) and `read_meter` (the fresh reading before setup: (reading, reset time)) are the
    tests' stand-ins."""
    import handoff as H
    ports.require_mac("parity --go")   # every arm and the scratch gateway run under sandbox-exec
    os.environ.pop("GT_KEY", None)     # never carry an ambient GT_KEY in parent state or helper children
    g = client_home()
    if not g:
        raise SystemExit("--go: GROUNDTRUTH_CLIENT_HOME is not set")
    for arm in pair["arms"]:
        why = not_built(pair["route"], arm)
        if why:
            raise NotBuilt(f"--go: arm {arm}: {why}")
    max_requests = getattr(args, "max_requests", None)
    why = max_requests and request_cap_refusal(pair)
    if why:
        raise SystemExit(f"--go: {why}: refused")
    overnight = bool(pair.get("overnight"))
    lock = args.tvs_lock or tvs_lock_path()
    if not lock:
        raise SystemExit("--go: the Team vs Solo lock's folder cannot be found (--tvs-lock): refused")
    if os.path.lexists(lock):
        raise SystemExit("--go: a Team vs Solo round holds its lock: refused")
    clock = clock or Clock()
    t0 = clock.time()
    why_wd = workday_day_refusal(pair["route"], local(t0).date().isoformat(), g)
    if why_wd:
        raise SystemExit(f"--go: {why_wd}: refused")
    if args.smoke:
        t1 = t0 + 300 + 600     # the smoke run: setup and the baselines only, then it ends (run(smoke=True))
    else:
        t1 = t0 + planned_span_s(pair["ages_s"], args.rounds)
    if overnight and not args.smoke:
        why = overnight_refusal(pair, t0, args.rounds)
        end_by = day_end(t1, pair["limits"])   # the last check's day; each request: its own day (Window.call)
    else:
        why = daytime_refusal(t0, t1, pair["limits"])
        end_by = day_end(t0, pair["limits"])
    if why:
        raise SystemExit(f"--go: {why}: refused")
    if pair["route"] in NIGHT_ROUTES and crosses_weekly_night(t0, t1):
        raise SystemExit("--go: the window would meet the weekly night (Monday 23:00 to Tuesday 11:30): refused")
    wid = f"{local(t0).strftime('%Y-%m-%dT%H%M')}-{pair['route']}-{pair['model']}"
    scratch = os.path.join(g, "parity", wid)
    meter = Meter(pair["route"], pair["limits"], os.path.join(g, "parity", "meter.jsonl"), wid,
                  header=(pair["limits"].get("header")), prior_points=pair["limits"].get("points_per_request"),
                  model=pair["model"])
    smoke = bool(args.smoke)
    why = meter.before_start(t0, t1, smoke) or (small_allowed(pair, meter) if args.small else None)
    if why:
        raise SystemExit(f"--go: {why}: refused")
    night = None
    if pair["route"] in LOGIN_CLIENT:
        night = NightLock(g, LOGIN_CLIENT[pair["route"]], t0).take(launcher_identity())
    prev_sigterm = _install_sigterm(clock)
    gateway = watcher = upstream = reader = raw = None
    drivers = {}
    w = None
    login = None
    try:
        if pair["route"] in LOGIN_CLIENT:
            # with the login's lock held: the own client's status in its folder, once for the whole window (it shows
            # the subscription login, and refreshes where it does; the own arm's driver does not run it again), then
            # the access token, which must outlive the window
            H.refresh(pair["route"], g, ROOT, status_run=status_run)
            if any(a != "own" for a in pair["arms"]) or pair["limits"].get("usage_url") \
                    or LOGIN_CLIENT[pair["route"]] == "muse":
                login = H.read_login(pair["route"], g)
                H.check_fresh(login, time.time() + (t1 - t0))
        # a fresh reading of the meter before the setup, never a saved one: the ceiling and the period's share
        if meter.header and ("start_below" in pair["limits"] or "week_points" in pair["limits"]):
            reader = read_meter or (lambda: codex_usage(pair["limits"]["usage_url"], login)
                                    if pair["limits"].get("usage_url") and login else (None, None))
            reading, reset = reader()
            meter.take_fresh(reading, reset, clock.time())
            why = meter.after_reading(clock.time())
            if why:
                raise SystemExit(f"--go: {why}: refused")
        os.makedirs(scratch, mode=0o700, exist_ok=False)
        keep_awake()
        if night:
            record_window_lock(scratch, night)
        # the watcher, before any child exists: it looks for the Team vs Solo lock every watch_s seconds, whatever
        # the window is doing, and when it appears wakes the window and kills every child (a backstop: the daytime
        # rule keeps the two apart). For overnight windows outside daytime hours with no request in flight, skip
        # tripping while sleeping (Window.call still checks the lock before every request).
        skip_watcher = (
            (lambda: not in_day_hours(clock.time(), pair.get("limits")) and not (w is not None and w.in_flight > 0))
            if overnight else None
        )
        watcher = Watcher(lock, every=watch_s,
                          on_trip=[lambda why: getattr(clock, "interrupt", lambda r: None)(why)],
                          skip_when=skip_watcher).start()
        settings, settings_rec = None, "default settings"
        if any(a in GATEWAY_ARMS for a in pair["arms"]):
            if pair["settings"] == "copy":
                settings, names, digest = read_request_settings(args.live_config)
                settings_rec = {"copied": names, "sha12": digest}
            if pair.get("gateway_add"):
                more, added = gateway_add_yaml(pair["gateway_add"], (settings_rec or {}).get("copied", ())
                                               if isinstance(settings_rec, dict) else ())
                settings = (settings or "") + more
                settings_rec = {**(settings_rec if isinstance(settings_rec, dict) else {"copied": None}),
                                "added": added}
            # assigned before it starts: whatever happens in up(), the finally below takes it down
            key_up = None
            if pair["route"] in KEY_UPSTREAM:
                key_up = KEY_UPSTREAM[pair["route"]] + (credential_env(pair["route"], g)["GT_KEY"],)
            gateway = Gateway(scratch, args.port or free_port(), settings,
                              credential=None if key_up else (lambda folder: H.gateway_credential(login, folder)),
                              upstream_key=key_up, binary=getattr(args, "provimux", None) or "provimux")
            settings_rec = {**(settings_rec if isinstance(settings_rec, dict) else {"copied": None}),
                            "provimux": provimux_version(gateway.binary)}
            key_up = None
            gateway.up()
        token = credential_env(pair["route"], g, login) if "pi" in pair["arms"] else {}
        lt = pair["lifetime"]
        # a lifetime asked with prompt_cache_options.ttl (the OpenAI key's `12h`): the recorder adds the field to
        # every request of Pi's arms (GT_CACHE_TTL); Provimux passes a caller's ttl on an API key (its 1554d56)
        ttl_env = {"GT_CACHE_TTL": lt} if pair["route"] == "openai-api" and lt else {}
        # a lifetime Pi's arms ask with `prompt_cache_retention` (Meta's `24h`, on Responses): the recorder adds the
        # field (GT_CACHE_RETENTION), and Provimux keeps a caller's own value (its meta executor)
        if pair.get("ask"):
            ttl_env = {"GT_CACHE_RETENTION": pair["ask"]}
        owner = None
        slots = None
        for arm in pair["arms"]:
            if arm.startswith("session"):
                import parity_session as S
                if owner is None:
                    owner = S.owner_settings(args.owner_settings)   # three keys, by name; the file is only read
                    slots = S.Slots(MAX_OPEN_SESSIONS)                # shared by the window's session arms
                settings, changes = S.session_settings(owner, pi_effort(pair), lt, keep_warm=arm == "session-keepwarm",
                                                       longest_age_s=max(pair["ages_s"]))
                drivers[arm] = S.SessionDriver(arm, pair["route"], pair["model"], pi_effort(pair), scratch, gateway,
                                               settings, changes, [args.extension, args.cache_keeper], slots=slots)
            elif arm == "own":
                extra = {"CLAUDE_CODE_PROMPT_CACHE_TTL": lt} if pair["route"] == "claude-subscription" and lt else {}
                extra.update(H.own_env(login) if login else {})   # Muse Code: the measuring key, META_API_KEY
                drivers[arm] = OwnDriver(LOGIN_CLIENT[pair["route"]], pair["model"], pair["effort"], g, extra,
                                         login_checked=True)
            else:
                # Pi asks for 1 hour on Anthropic's formats with PI_CACHE_RETENTION=long; 5 minutes is its default
                extra = {"PI_CACHE_RETENTION": "long"} if lt == "1h" else dict(ttl_env)
                drivers[arm] = PiDriver(arm, pair["route"], pair["model"], pi_effort(pair), scratch,
                                        token if arm == "pi" else {}, gateway, args.extension, extra,
                                        # a request cap: one provider call a Pi turn, the one the cap counted
                                        max_calls=1 if max_requests else None)
        raw = open(os.path.join(scratch, "raw.jsonl"), "a", buffering=1)
        os.chmod(raw.name, 0o600)
        raw_lock = threading.Lock()

        def write_raw(rec):
            line = json.dumps(rec) + "\n"
            with raw_lock:
                raw.write(line)
                raw.flush()
        guards = [lambda: watcher.reason,
                  lambda: "a Team vs Solo round took its lock" if os.path.lexists(lock) else None,
                  lambda: None if night is None or night.still_ours() else "the login's night lock is no longer ours",
                  lambda: "the window's stop mark" if os.path.lexists(os.path.join(scratch, "stop")) else None,
                  lambda: f"{local(end_by):%H:%M} local: the window's day is over" if clock.time() >= end_by
                  else None]
        def accounts_from():
            # the gateway's own record of its answers, read in memory (the log stays private, in the scratch folder)
            import parity_upstream as U
            return U.window_rows(os.path.join(gateway.dir, "writable"), w.sent)[0]
        w = Window(pair, drivers, write_raw, clock=clock, guards=guards,
                   meter=meter, rounds=args.rounds, small=args.small, say=say, end_by=end_by,
                   extend=(not overnight and not getattr(args, "no_extend", False)),
                   accounts_from=accounts_from if gateway else None, max_requests=max_requests)
        write_raw({"kind": "gateway", "settings": settings_rec})
        versions = window_versions(pair["arms"], drivers, args.extension, args.cache_keeper,
                                   settings_rec.get("provimux") if isinstance(settings_rec, dict) else None, scratch)
        write_raw({"kind": "versions", "versions": versions})
        say("versions: " + ", ".join(f"{k} {v}" for k, v in sorted(versions.items())))
        summary = w.run(smoke=smoke)
        result = "stopped" if watcher.reason else ("done" if summary["reason"] in ("done",)
                                                   or summary["reason"].startswith("smoke") else "stopped")
        upstream = None
        if gateway:
            # the upstream record (3.6) from the gateway's log, before the gateway goes down
            try:
                upstream = write_upstream(scratch, gateway, w, say)
            except Exception as e:  # noqa: BLE001 - the gateway still goes down; the log stays, private
                say(f"upstream record: not written ({type(e).__name__}); the gateway's log stays in the scratch folder")
                upstream = {"complete": False, "why": f"not written ({type(e).__name__})"}
            if not upstream["complete"]:
                result += ", upstream incomplete"
        write_raw({"kind": "result", "result": result, "reason": summary["reason"],
                   "upstream": None if upstream is None else
                   {k: v for k, v in upstream.items() if k in ("complete", "why", "not_split")},
                   "watcher": {"tripped": bool(watcher.reason), "killed": watcher.killed}})
        say(f"window: {result}")
        return 0 if result == "done" else 1
    finally:
        if watcher:
            watcher.stop()
        if w is not None:   # the period's ledger, also after a crash: the meter read again, and the window's charge
            after = (None, None)
            if reader:
                try:
                    after = reader()
                except Exception:  # noqa: BLE001 - no reading after: the window is charged the larger of the two
                    after = (None, None)
            meter.close(clock.time(), w.primed_any, small=bool(args.small), smoke=smoke, after=after)
        for d in drivers.values():
            d.close()
        if gateway:
            if w is not None and upstream is None:   # a crash before the record: it is still taken from the log
                try:
                    write_upstream(scratch, gateway, w, say)
                except Exception as e:  # noqa: BLE001
                    say(f"upstream record: not written ({type(e).__name__}); the gateway's log stays private")
            # the request log is never deleted: it stays, private, in the scratch folder under <G>
            say(gateway.down())
        if raw is not None:
            raw.close()
        if night:
            night.release()
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)


PRIME_ROLES = ("prime", "control-prime", "baseline")   # the upstream rows that answer a window's priming
CHECK_ROLES = ("check", "control")                    # ... and its check


def write_upstream(scratch, gateway, w, say=print):
    """The window's upstream rows (harness/parity_upstream.py): private rows (<scratch>/upstream.jsonl, hashes and
    flags only), their public projection (<scratch>/upstream-public.jsonl) and a summary line in raw.jsonl.

    **Complete** when every priming and every check the window sent through the gateway (a client that reported a
    model call for it) has its row, sample by sample. Keep-warm rows and any other extra rows are recorded and
    counted, and decide nothing. A retried request is one row: its final status and its number of attempts. A long
    session's WebSocket connection that cannot be split into its requests marks the session arm's upstream \"not
    split\" without making the window incomplete. The gateway's log is never deleted, whatever this says. Returns
    {"complete", "why", "not_split"}."""
    import parity_upstream as U
    logs = os.path.join(gateway.dir, "writable")
    rows, unmatched = U.window_rows(logs, w.sent)
    public = [U.project(r) for r in rows]
    for name, items in (("upstream.jsonl", rows), ("upstream-public.jsonl", public)):
        _private_write(os.path.join(scratch, name), "".join(json.dumps(x) + "\n" for x in items))
    through = [a for a in w.arms if a in GATEWAY_ARMS]
    made = {a: w.requests_by_arm.get(a, 0) for a in through}
    summ = U.summary(rows)
    unsplit = sorted({r["sample"] for r in rows if r.get("websocket_unsplit")})
    not_split = sorted({w.sent[s]["arm"] for s in unsplit if s in w.sent})
    missing = []
    for sid, info in sorted(w.sent.items()):
        if info["arm"] not in through or sid in unsplit:
            continue
        mine = [r for r in rows if r["sample"] == sid and not r.get("websocket_unsplit")]
        for kind, roles in (("prime", PRIME_ROLES), ("check", CHECK_ROLES)):
            sent = (info.get("expected") or {}).get(kind, 0)
            have = sum(1 for r in mine if r.get("role") in roles)
            if have < sent:
                missing.append({"sample": U.sample_label(sid), "role": kind, "sent": sent, "rows": have})
    extra = sum(1 for r in rows if r.get("role") not in PRIME_ROLES + CHECK_ROLES and not r.get("websocket_unsplit"))
    complete = not missing
    why = None if complete else f"{len(missing)} priming(s) or check(s) without an upstream row"
    w.write({"kind": "upstream", "rows": len(rows), "logs_without_a_sample": unmatched, "requests_made": made,
             "by_arm": summ, "every_prime_and_check_has_its_row": complete, "missing": missing[:50],
             "other_rows": extra, "not_split": not_split or None})
    say(f"upstream record: {len(rows)} rows for {sum(made.values())} gateway requests ({extra} keep-warm or other)"
        + ("" if complete else " (UPSTREAM INCOMPLETE)")
        + (f"; not split: {', '.join(not_split)}" if not_split else "") + "; the gateway's log stays, private")
    return {"complete": complete, "why": why, "not_split": not_split or None}


class _At:
    """A clock that stands at one time (a replay sends nothing and waits for nothing)."""

    def __init__(self, t):
        self.t = t

    def time(self):
        return self.t

    def sleep(self, s):
        pass


def _epoch(iso):
    import datetime as dt
    return dt.datetime.fromisoformat(iso).timestamp()


def replay_window(raw_path, rounds=None):
    """A window rebuilt from its `raw.jsonl`, its samples judged again by Window.judge from the answers each driver
    reported (the request rows), as the window wrote them: (the window, the outcomes as the window wrote them, by
    arm). Only the rounds below `rounds` (default: the window's planned rounds). Sends nothing."""
    rows = [json.loads(x) for x in open(raw_path) if x.strip()]
    start = next(r for r in rows if r.get("kind") == "start")
    sizes = next(r for r in rows if r.get("kind") == "sizes")
    pair = {k: start.get(k) for k in ("route", "model", "lifetime", "effort", "arms", "reference", "ages_s",
                                      "documented_s", "expected", "size")}
    rounds = rounds or start.get("rounds") or ROUNDS
    w = Window(pair, {a: None for a in pair["arms"]}, lambda rec: None, clock=_At(_epoch(start["t"])), rounds=rounds,
               tag=start.get("tag"), say=lambda *a: None, extend=False)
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


def replay(raw_path, logs, rounds=None, pairs=(("session", "gw"),)):
    """A window's records judged again, with what the runner reads today: its `raw.jsonl` (replay_window) and the
    scratch gateway's request logs (`logs`, private; read in memory, never copied), which name the account of a
    gateway arm's answer that reached the window unnamed (Window.name_accounts); then the comparisons made again: each
    arm against the reference, and `pairs` ([(arm, reference)], keyed `arm~reference|size|age`). Sends nothing.
    Returns {"rounds", "named", "before": the outcomes by arm as the window wrote them, "outcomes": as judged again,
    "comparisons", "broken", "upstream": the rows' summary}: counts only, no id."""
    import parity_upstream as U
    w, before = replay_window(raw_path, rounds)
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


# --- limits through a scratch gateway (`parity.py limits`) -----------------------------------------------------------

LIMITS_PY = os.path.join(HERE, "limits.py")
LIMITS_KEY_ENV = "GT_SCRATCH_KEY"


def limits_argv(route, model, base_url, a, provimux, out):
    """harness/limits.py's command for one model's walk through the window's scratch gateway: its client key in
    LIMITS_KEY_ENV only, the first row tagged with the route, the client (cliproxyapi: plain requests through
    Provimux), the gateway's version and the login. `base_url` must be the scratch gateway's (check_port)."""
    import urllib.parse
    u = urllib.parse.urlsplit(base_url)
    if u.hostname != "127.0.0.1" or u.port is None:
        raise SystemExit(f"limits: {base_url} is not a scratch gateway on 127.0.0.1")
    check_port(u.port)
    argv = [sys.executable, LIMITS_PY, "--base-url", base_url.rstrip("/") + "/v1", "--format", a.format,
            "--model", gateway_model(route, model), "--lo", str(a.lo), "--hi", str(a.hi), "--tol", str(a.tol),
            "--key-env", LIMITS_KEY_ENV, "--out", out,
            "--tag", f"route={route}", "--tag", "client=cliproxyapi", "--tag", f"provimux={provimux}",
            "--tag", f"login={LOGIN_CLIENT[route]}"]
    if a.check_lo:
        argv.append("--check-lo")
    if a.no_output:
        argv.append("--no-output")
    return argv


def limits_file(folder, model):
    """The raw file of one model's walk, directly in `folder`: the model id with each `/` written `--` and any other
    character a file name should not hold written `-` (`devin/swe-2-1` -> devin--swe-2-1.jsonl), so that an id with a
    provider prefix names a file, never a folder that is not there."""
    name = re.sub(r"[^A-Za-z0-9._-]", "-", model.replace("/", "--")).lstrip(".")
    if not name:
        raise SystemExit(f"limits: {model!r} names no file")
    return os.path.join(folder, name + ".jsonl")


def limits_parser():
    ap = argparse.ArgumentParser(prog="parity.py limits", description="A login's input window and output limit, "
                                 "walked by harness/limits.py through a scratch Provimux of the window's own (ports "
                                 "18500 to 18599, never 8317 or 8787), on the login's access token.")
    ap.add_argument("--route", required=True, choices=sorted(LOGIN_CLIENT))
    ap.add_argument("--model", required=True, action="append", help="repeatable: walked one after another")
    ap.add_argument("--format", required=True, choices=("messages", "responses", "chat"))
    ap.add_argument("--lo", type=int, required=True)
    ap.add_argument("--hi", type=int, required=True)
    ap.add_argument("--tol", type=int, default=2000)
    ap.add_argument("--check-lo", action="store_true", help="limits.py --check-lo: N = --lo first")
    ap.add_argument("--wide-lo", type=int, help="when --lo is refused (exit 3): search again from this N to --lo")
    ap.add_argument("--no-output", action="store_true")
    ap.add_argument("--out", required=True,
                    help="the results folder: one <model>.jsonl per model, its / written -- (limits_file)")
    ap.add_argument("--port", type=int, default=0, help="the scratch gateway's port (default: a free one of "
                    "18500 to 18599)")
    ap.add_argument("--provimux", default="provimux", help="the scratch gateway's Provimux binary; its version is "
                    "tagged on every walk")
    ap.add_argument("--tvs-lock")
    ap.add_argument("--at", help="dry run: the local start time (HH:MM)")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--go", action="store_true")
    return ap


def limits_mode(argv, say=print, run=None, status_run=None, clock=None):
    """`parity.py limits`: the scratch gateway up on the login's access token (harness/handoff.py, as a window's gw
    arm), harness/limits.py once per model against it, the gateway down whatever happens. The day rule, the Team vs
    Solo lock and the login's lock as a window. `run`, `status_run` and `clock`: the tests' stand-ins."""
    a = limits_parser().parse_args(argv)
    if a.port:
        check_port(a.port)
    run = run or subprocess.run
    clock = clock or Clock()
    t0 = clock.time()
    if a.at:
        if not a.dry_run:
            raise SystemExit("--at is for --dry-run only")
        hh, mm = (int(x) for x in a.at.split(":"))
        t0 = local(t0).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
    why = daytime_refusal(t0, t0)
    port = a.port or PORT_RANGE[0] + 40
    if a.dry_run:
        say(f"limits {a.route}: {', '.join(a.model)}, from {local(t0):%H:%M}: " + (f"REFUSED: {why}" if why else
            "inside the day; harness/limits.py sends nothing after 20:30"))
        say(f"  scratch gateway: Provimux ({a.provimux}) on 127.0.0.1:{a.port or 'a free port of 18500 to 18599'} "
            f"(never 8317 or 8787), on the {LOGIN_CLIENT[a.route]} login's access token, down at the end")
        for m in a.model:
            argv_ = limits_argv(a.route, m, f"http://127.0.0.1:{port}", a, "<its version>",
                                limits_file(a.out, m))
            say("  " + " ".join(argv_[1:]))
            if a.wide_lo:
                say(f"  if N = {a.lo:,} is refused: again from {a.wide_lo:,} to {a.lo:,} (--check-lo, --no-output)")
        return 0
    if why:
        raise SystemExit(f"limits: {why}: refused")
    ports.require_mac("parity limits --go")   # the scratch gateway runs under sandbox-exec
    os.environ.pop("GT_KEY", None)            # never carry an ambient GT_KEY in parent state or limits subprocess
    import handoff as H
    g = client_home()
    if not g:
        raise SystemExit("limits: GROUNDTRUTH_CLIENT_HOME is not set")
    lock = a.tvs_lock or tvs_lock_path()
    if not lock or os.path.lexists(lock):
        raise SystemExit("limits: the Team vs Solo lock is held, or its folder cannot be found: refused")
    night = NightLock(g, LOGIN_CLIENT[a.route], t0).take(launcher_identity())
    scratch = os.path.join(g, "parity", f"{local(t0).strftime('%Y-%m-%dT%H%M')}-{a.route}-limits")
    gateway = None
    try:
        H.refresh(a.route, g, ROOT, status_run=status_run)
        login = H.read_login(a.route, g)
        H.check_fresh(login, time.time() + 3600)
        os.makedirs(scratch, mode=0o700, exist_ok=False)
        record_window_lock(scratch, night)
        version = (provimux_version(a.provimux) or {}).get("version")
        if not version:
            raise SystemExit(f"limits: {a.provimux} names no Provimux version: refused")
        gateway = Gateway(scratch, a.port or free_port(), None,
                          credential=lambda folder: H.gateway_credential(login, folder), binary=a.provimux)
        gateway.up()
        os.makedirs(a.out, exist_ok=True)
        env = _env_without_gt_key("CONSENSFLOW_", "CF_")
        env[LIMITS_KEY_ENV] = gateway.key
        codes = {}
        for m in a.model:
            out = limits_file(a.out, m)
            code = run(limits_argv(a.route, m, gateway.base_url, a, version, out), env=env).returncode
            if code == 3 and a.wide_lo:
                wide = argparse.Namespace(**{**vars(a), "lo": a.wide_lo, "hi": a.lo, "no_output": True})
                code = run(limits_argv(a.route, m, gateway.base_url, wide, version, out), env=env).returncode
            codes[m] = code
            say(f"limits {m}: limits.py ended with {code}")
            if code in (4, 5):   # the day's end, or an answer that is no size (401, 429, 5xx): no more walks
                break
        return 0 if all(c == 0 for c in codes.values()) and len(codes) == len(a.model) else 1
    finally:
        if gateway:
            say(gateway.down())
        night.release()


def max_requests_arg(text):
    try:
        n = int(text)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError("must be a positive whole number of requests")
    return n


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["limits"]:
        return limits_mode(argv[1:])
    if argv[:1] == ["replay"]:
        ap = argparse.ArgumentParser(prog="parity.py replay", description=replay.__doc__.split("\n")[0])
        ap.add_argument("--scratch", required=True, help="the window's scratch folder under <G>/parity")
        ap.add_argument("--rounds", type=int, default=None)
        a = ap.parse_args(argv[1:])
        out = replay(os.path.join(a.scratch, "raw.jsonl"), os.path.join(a.scratch, "pmx", "writable"), a.rounds)
        print(json.dumps({k: v for k, v in out.items() if k != "upstream"}, indent=1))
        return 0
    if argv[:1] == ["gateway-down"]:
        ap = argparse.ArgumentParser(prog="parity.py gateway-down")
        ap.add_argument("--scratch", required=True)
        a = ap.parse_args(argv[1:])
        print(gateway_down(a.scratch, release_lock=True))
        return 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--plan", default=PLAN)
    ap.add_argument("--route", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--lifetime", help="the pair's lifetime setting (1h, 5m, ...); default: the route's first")
    ap.add_argument("--size", default="real", choices=("real", "floor"))
    ap.add_argument("--arms", help="a subset of the route's arms, comma-separated (the reference always in)")
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--no-extend", action="store_true",
                    help="disable automatic 12 -> 24 round extension on undecided comparisons "
                         "(e.g. for paid API-key windows without a USD ceiling)")
    ap.add_argument("--small", action="store_true", help="the pair's first window: Pi's arms add the small sizes")
    ap.add_argument("--smoke", action="store_true", help="the baselines and the sizes only")
    ap.add_argument("--max-requests", type=max_requests_arg, metavar="N",
                    help="hard ceiling on the provider requests this command sends, calibration included: request "
                         "N+1 is never sent, and a priming only when its check's request is free; the window then "
                         "stops (`request_cap` in its end line). Pi direct arms only. Not given: no ceiling of its own "
                         "(the dry run's count is an estimate)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--tvs-lock", help="the Team vs Solo round's lock folder (found next to groundtruth by default)")
    ap.add_argument("--live-config", default="/opt/homebrew/etc/provimux.conf")
    ap.add_argument("--provimux", default="provimux", help="the scratch gateway's Provimux binary (default: the one on "
                    "PATH); its version is recorded")
    ap.add_argument("--at", help="dry run: plan the window for a start at HH:MM local (the rounds that fit the day)")
    ap.add_argument("--extension", default=os.path.join(workspace() or os.path.dirname(ROOT), "pi-provimux"))
    ap.add_argument("--cache-keeper", default=os.path.join(workspace() or os.path.dirname(ROOT), "pi-cache-keeper"))
    ap.add_argument("--owner-settings", default=os.path.join(os.path.expanduser("~"), ".pi", "agent", "settings.json"),
                    help="Pi's settings, read for three keys only (cacheWarming, transport, cacheKeeper); never written")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--go", action="store_true")
    ap.add_argument("--pi-thinking", choices=("none",), help="`none`: Pi's arms ask no thinking level (no "
                    "--thinking, no defaultThinkingLevel). Pi applies its default, effort medium, once pi-provimux "
                    "learns the model's levels. The own arm keeps the plan's level. The Muse subscription only")
    ap.add_argument("--reference", help="the window's reference arm instead of the plan's (with --reference-why)")
    ap.add_argument("--reference-why", help="why the reference is not the plan's: recorded in the start line")
    a = ap.parse_args(argv)
    if a.port:
        check_port(a.port)
    pair = pair_plan(load_plan(a.plan), a.route, a.model, a.lifetime, a.size,
                     a.arms.split(",") if a.arms else None, reference=a.reference)
    apply_pi_thinking(pair, a.pi_thinking)
    apply_reference(pair, a.reference, a.reference_why)
    if a.dry_run:
        return dry_run(pair, a)
    return go(pair, a)


if __name__ == "__main__":
    sys.exit(main())
