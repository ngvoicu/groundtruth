"""Clock, rate limiting, request accounting (`RequestCap`), and window state machine (`Window`) for cache parity."""
import concurrent.futures
import contextlib
import heapq
import json
import os
import re
import signal
import sys
import threading
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import counting_rules as CR  # noqa: E402
import parity_rule as R  # noqa: E402
from parity_drivers import _accepts_arg, _driver_call  # noqa: E402
from parity_hours import day_end, local  # noqa: E402
from parity_plan import (CHECK_ROLES, CONTROL_AGE_S, MAX_CHECK_WORKERS, MAX_OPEN_SESSIONS, MIN_LEFT_S,  # noqa: E402
                         PRIME_ROLES, REAL_TOKENS, ROUNDS, ROUND_GAP_S, SIZE_TOLERANCE, Stop, TOKENS_PER_WORD,
                         efforts_of, fit_sessions, in_day_hours, now_iso, off_by, planned_span_s, session_arms,
                         sizes_of, thinking_note, words_for)
from parity_preflight import GATEWAY_ARMS  # noqa: E402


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
