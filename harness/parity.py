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
the credential of Pi's direct arm, and the window's own login lock when the process that took it is gone.

The window's raw file (`<G>/parity/<window>/raw.jsonl`) and its console say equal / not equal, counts and hashes,
never a token, a key, a session id or a line of any configuration.
"""
import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import counting_rules as CR  # noqa: E402
import documented_ages as DA  # noqa: E402  (the owner's rule of 2026-11-29: each documented lifetime and the next age)
import parity_gateway as _gateway  # noqa: E402
import parity_preflight as preflight  # noqa: E402
import parity_replay as _replay  # noqa: E402
import parity_rule as R  # noqa: E402
import ports  # noqa: E402  (8317 and 8787: sandbox rules, redirects refused)
from parity_drivers import (Driver, OwnDriver, PI_BLOCKED_EXIT, PiDriver, STDERR_EXCERPT_LIMIT,  # noqa: E402
                            _STDERR_ACCOUNT_ID, _STDERR_AUTH_SCHEME, _STDERR_HEADER_SECRET, _STDERR_HOME,
                            _STDERR_JSON_SECRET, _STDERR_KEY_PREFIX, _STDERR_KV_SECRET, _STDERR_PROVIDER_ID,
                            _accepts_arg, _driver_call, gateway_model, model_answered, norm_usage,
                            sanitize_stderr_excerpt)
from parity_gateway import (COPIED, CREDENTIAL_KEY, FORBIDDEN_PORTS, Gateway, NightLock, PORT_RANGE,  # noqa: E402
                            WINDOW_FILE, Watcher, _env_without_gt_key, _indent, _key, _launcher_alive,
                            _night_alive, _no_comment, _private_write, _zombie, copy_request_settings,
                            descendants, gateway_down, kill_children, launcher_identity, record_window_lock,
                            release_window_lock, sandbox_profile, tvs_lock_path, workspace)
from parity_hours import (DAY_END, DAY_FIRST_START, DAY_LAST_START, NIGHT_END, NIGHT_START, TZ,  # noqa: E402
                          _hm, allowed_hours, crosses_weekly_night, day_end, daytime_refusal, in_weekly_night,
                          local, night_key)
from parity_meter import Meter, codex_usage  # noqa: E402
from parity_plan import (ARMS, CHECK, CHECK_ROLES, CONTROL_AGE_S, CONTROL_EXTRA_REQUESTS, END_SLACK_S,  # noqa: E402
                         FLOOR_SHARE, LOGIN_CLIENT, MAX_CHECK_WORKERS, MAX_OPEN_SESSIONS, MIN_BLOCK_TOKENS,
                         MIN_LEFT_S, NIGHT_ROUTES, NotBuilt, OVERNIGHT_ARMS, OVERNIGHT_NOT_BUILT, OWNER_LIMITS,
                         PI_NO_LEVEL, PLAN, PRIME_ROLES, REAL_TOKENS, REQUEST_TIMEOUT_S, ROUNDS, ROUND_GAP_S,
                         ROUND_SPREAD_S, SETUP_S, SIZE_TOLERANCE, SMALL_TOKENS, Stop, TOKENS_PER_WORD,
                         ULTRA_LADDERS, WATCH_S, apply_pi_thinking, apply_reference, efforts_of, fit_sessions,
                         gateway_add_yaml, h12, in_day_hours, limits_of, load_plan, now_iso, off_by, overnight_refusal,
                         overnight_times, pair_ages, pair_plan, pi_effort, planned_span_s, points_estimate,
                         price, request_cap_refusal, requests_estimate, rounds_that_fit, session_arms, sizes_of,
                         small_allowed, thinking_note, vendor_floor, window_requests, words_for)
from parity_preflight import (GATEWAY_ARMS, INSTALLED_EXTENSION, OWN_VERSION_KEY, PI_AGENT_DIR,  # noqa: E402
                              VERSION_NUMBER, has_bridge_v5_client, has_bridge_v5_host, has_recorder_bridge_v5,
                              has_v3_reader, package_manifest, package_version, pi_version, provimux_version,
                              require_session_keeper, version_number)
from parity_replay import _At, _epoch  # noqa: E402
from parity_window import Clock, Rate, RequestCap, Window, _install_sigterm  # noqa: E402


def check_port(port):
    """The scratch gateway's port: never 8317 or 8787, and only from PORT_RANGE."""
    return _gateway.check_port(port, port_range=PORT_RANGE)


def free_port(bind=None):
    """A free loopback port of PORT_RANGE (never a forbidden one)."""
    return _gateway.free_port(bind=bind, port_range=PORT_RANGE)


def read_request_settings(path, wanted=COPIED):
    """The live configuration's request-shaping settings, read line by line (parity_gateway.read_request_settings)."""
    return _gateway.read_request_settings(path, wanted, opener=open, parser=copy_request_settings)


# --- the command ----------------------------------------------------------------------------------------------------

def client_home():
    g = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
    return os.path.abspath(g) if g else None


def dry_run(pair, args, say=print):
    """What the window would do. Nothing is sent, started, read from a login or a configuration, or written."""
    require_extensions(pair, args)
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


def require_v3_extension(folder):
    return preflight.require_v3_extension(folder, suggested=INSTALLED_EXTENSION)


def require_extensions(pair, args):
    if any(arm in GATEWAY_ARMS for arm in pair["arms"]):
        require_v3_extension(getattr(args, "extension", None))
    if any(arm.startswith("session") for arm in pair["arms"]):
        require_session_keeper(getattr(args, "cache_keeper", None))


def window_versions(arms, drivers, extension, cache_keeper, provimux, scratch, pi=None):
    return preflight.window_versions(arms, drivers, extension, cache_keeper, provimux, scratch, pi or pi_version)


def keep_awake():
    """macOS: the computer stays awake while this process lives (`caffeinate -i -w <pid>`, which ends with it): a
    12-hour window must not lose its checks to sleep."""
    if sys.platform == "darwin" and shutil.which("caffeinate"):
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())], env=_env_without_gt_key(),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)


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
    """The route's credential as the run's GT_KEY: the login's access token (harness/handoff.py), or the route's key
    from <G>/keys.env (mode 600). Never printed, never in a child's environment."""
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
    require_extensions(pair, args)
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
                                        max_calls=1 if max_requests else None, login=login)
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
        for d in drivers.values():      # first: no failure below may leave Pi's credential behind
            d.close()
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


def replay_window(raw_path, rounds=None):
    """A window rebuilt from its `raw.jsonl`, its samples judged again by Window.judge from the answers each driver
    reported (the request rows), as the window wrote them: (the window, the outcomes as the window wrote them, by
    arm). Only the rounds below `rounds` (default: the window's planned rounds). Sends nothing."""
    return _replay.replay_window(raw_path, Window, rounds=rounds, default_rounds=ROUNDS)


def replay(raw_path, logs, rounds=None, pairs=(("session", "gw"),)):
    """A window's records judged again, with what the runner reads today: its `raw.jsonl` (replay_window) and the
    scratch gateway's request logs (`logs`, private; read in memory, never copied), which name the account of a
    gateway arm's answer that reached the window unnamed (Window.name_accounts); then the comparisons made again: each
    arm against the reference, and `pairs` ([(arm, reference)], keyed `arm~reference|size|age`). Sends nothing.
    Returns {"rounds", "named", "before": the outcomes by arm as the window wrote them, "outcomes": as judged again,
    "comparisons", "broken", "upstream": the rows' summary}: counts only, no id."""
    return _replay.replay(raw_path, logs, Window, rounds=rounds, pairs=pairs, default_rounds=ROUNDS)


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
