"""Plan loading, sizing, scheduling, overnight rules, and shared constants for cache-parity windows."""
import datetime as dt
import hashlib
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import documented_ages as DA  # noqa: E402  (the owner's rule of 2026-11-29: each documented lifetime and the next age)
import google_c2 as C2  # noqa: E402
from parity_hours import DAY_END, _hm, allowed_hours, day_end, local  # noqa: E402

PLAN = os.path.join(ROOT, "plan", "parity.json")
REAL_TOKENS = 24000                     # the owner's decision 3; a route may set its own (`real_tokens` in the plan)
                                        # and REAL_TOKENS stays the unit the meter's rate is priced in
SMALL_TOKENS = (2900, 8400)             # Pi's own prompt plus 700 and 3,000 words (S2's and AB1's sizes)
MIN_BLOCK_TOKENS = 1700                 # a 700-word block: the smallest the harness has used
FLOOR_SHARE = 0.75                      # a floor row is measured apart only when F is below 3/4 of real
SIZE_TOLERANCE = 0.03                   # every arm's priming within 3% of its size's target
TOKENS_PER_WORD = 2.3                   # the first guess for the random block (AB2: 2.2 to 2.3); the control corrects it
ROUND_GAP_S = 120                       # rounds start at least this far apart
WATCH_S = 5.0                           # the watcher looks for the Team vs Solo lock this often
MAX_OPEN_SESSIONS = 24                  # long-session processes open at once in a window (the chief, 2026-11-29)
MAX_CHECK_WORKERS = 12                  # bounded concurrency for due checks (prevents serial head-of-line blocking)
CONTROL_AGE_S = 30
ROUNDS = 12
# The age ladders of a Google AI Ultra window, the only ones the reader publishes
# (observed_readers.check_google_window). In its 3 rounds: 27, 63 and 87 requests.
ULTRA_LADDERS = {
    "quick": (150, 300, 450, 600),
    "extended": (150, 300, 450, 600, 900, 1200, 1800, 3600, 4500, 7200),
    "standard": tuple(ms // 1000 for ms in C2.STANDARD_MS),
}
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
LOGIN_CLIENT = {"codex-subscription": "codex", "claude-subscription": "claude", "devin": "devin",
                "meta-subscription": "muse"}
NIGHT_ROUTES = ("codex-subscription", "devin")   # the weekly night's logins
PRIME_ROLES = ("prime", "control-prime", "baseline")   # the upstream rows that answer a window's priming
CHECK_ROLES = ("check", "control")                    # ... and its check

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


class Stop(Exception):
    """Sending stops: the reason is recorded, and every sample still owed is accounted for with it."""


class NotBuilt(SystemExit):
    """An arm or a route whose part is another task's (P3, P4, P5): refused before anything is sent."""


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


# --- overnight schedules --------------------------------------------------------------------------------------------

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
