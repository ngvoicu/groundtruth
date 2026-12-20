#!/usr/bin/env python3
"""Deterministic unit tests for concurrent check dispatch and locking in harness/parity.py."""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity as W  # noqa: E402
from standin_tools import pi_extension  # noqa: E402


class StepClock(W.Clock):
    """A Clock subclass whose time only advances when tests call advance() or set(), waking waiters immediately."""

    def __init__(self, t0=1796733000.0):  # 2026-12-08 14:30 EET
        super().__init__()
        self._t = float(t0)
        self._t_lock = threading.Lock()

    def time(self):
        with self._t_lock:
            return self._t

    def _wake_waiters(self):
        with self._waiters_lock:
            waiters = list(self._waiters)
        for notify in waiters:
            notify()

    def set(self, t):
        with self._t_lock:
            self._t = float(t)
        self._wake_waiters()

    def advance(self, dt):
        with self._t_lock:
            self._t += float(dt)
        self._wake_waiters()

    def poke(self):
        """Simulate a spurious Condition wakeup without advancing the clock."""
        self._wake_waiters()


def make_pair(arms=("own", "pi", "gw"), ages_s=(3600,), lifetime="1h", rate=None):
    return {
        "route": "claude-subscription",
        "model": "claude-sonnet-5-5",
        "lifetime": lifetime,
        "effort": "low",
        "arms": list(arms),
        "reference": arms[0],
        "small_arms": [],
        "ages_s": list(ages_s),
        "documented_s": [],
        "expected": None,
        "size": "real",
        "real_tokens": 32000,
        "limits": {"header": "x-test-meter"},
        "rate": rate,
    }


def ok_resp(arm, tokens, cache_read=0, headers=None, **extra):
    out = {
        "ok": True,
        "calls": 1,
        "usage": {"input": tokens, "cache_read": cache_read},
        "model_ok": True,
        "transport_ok": True,
        "account": "gw:testacct" if arm in W.GATEWAY_ARMS else "login",
        "handle": "h",
        "limit_headers": dict(headers or {}),
    }
    out.update(extra)
    return out


class FakeDriver(W.Driver):
    def __init__(self, arm, baseline_tokens=1000, on_prime=None, on_check=None):
        self.arm = arm
        self.client = {"own": "claude-code", "pi": "pi", "gw": "pi+cliproxyapi"}[arm]
        self._base = baseline_tokens
        self._on_prime = on_prime
        self._on_check = on_check

    def baseline(self, sid):
        return ok_resp(self.arm, self._base)

    def prime(self, sid, words):
        tokens = self._base + int(round(words * W.TOKENS_PER_WORD))
        if self._on_prime:
            res = self._on_prime(self.arm, sid, words, tokens)
            if res is not None:
                return res
        return ok_resp(self.arm, tokens)

    def check(self, sid, primed):
        tokens = primed["usage"]["input"]
        if self._on_check:
            res = self._on_check(self.arm, sid, primed)
            if res is not None:
                return res
        return ok_resp(self.arm, tokens, cache_read=tokens)


def prepared_window(pair, drivers, write, clock, rounds=1, round_gap=0, meter=None, guards=(), end_by=None):
    w = W.Window(pair, drivers, write, clock=clock, guards=guards, meter=meter, rounds=rounds,
                 round_gap=round_gap, control_age=0, tag="conc", say=lambda *a: None, extend=False, end_by=end_by)
    w.baseline = {a: 1000 for a in pair["arms"]}
    w.tpw = {a: W.TOKENS_PER_WORD for a in pair["arms"]}
    w.observable = {a: True for a in pair["arms"]}
    w.sizes = {"target": 32000, "real": 32000, "vendor_floor": 32000, "floor_window": False, "floor": "real stands for it"}
    return w


class TestParityConcurrent(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-conc-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_intra_round_slow_check_does_not_block_siblings(self):
        """A slow own check blocked on I/O must not delay pi (due +0.0s) or gw (due +0.05s) on real Clock."""
        clock = W.Clock()
        mu = threading.Lock()
        starts = {}
        ends = {}
        dues = {}
        own_entered = threading.Event()
        siblings_entered = threading.Event()
        release_own = threading.Event()
        age_s = 0.06

        def on_prime(arm, sid, words, tokens):
            # Stagger gw prime by +0.05s so own & pi are due together and gw is due ~0.05s later.
            if arm == "gw":
                t_start = time.monotonic()
                while time.monotonic() - t_start < 0.05:
                    threading.Event().wait(0.01)
            return ok_resp(arm, tokens)

        def on_check(arm, sid, primed):
            now = clock.time()
            with mu:
                starts[arm] = now
                dues[arm] = primed["t0"] + age_s
                if "pi" in starts and "gw" in starts:
                    siblings_entered.set()
            if arm == "own":
                own_entered.set()
                # Would hold for 0.35s+ if siblings were blocked behind own.
                self.assertTrue(release_own.wait(timeout=2.0), "own was not released after siblings started")
            with mu:
                ends[arm] = clock.time()
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])

        pair = make_pair(arms=("own", "pi", "gw"), ages_s=(age_s,))
        drivers = {a: FakeDriver(a, on_prime=on_prime, on_check=on_check) for a in pair["arms"]}
        rows = []
        w = prepared_window(pair, drivers, rows.append, clock=clock, rounds=1, round_gap=0)

        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self.assertTrue(own_entered.wait(timeout=2.0), "own check never started")
        self.assertTrue(siblings_entered.wait(timeout=0.75), "pi and gw were blocked behind slow own check")
        # Release own only after both pi and gw have already started concurrently.
        release_own.set()
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])

        for arm in ("own", "pi", "gw"):
            self.assertGreaterEqual(starts[arm], dues[arm], f"{arm} fired early")
            self.assertLess(starts[arm] - dues[arm], 0.18, f"{arm} delayed by {starts[arm] - dues[arm]:.3f}s")
        self.assertLess(starts["pi"], ends["own"], "pi started only after own finished")
        self.assertLess(starts["gw"], ends["own"], "gw started only after own finished")
        self.assertEqual({r["outcome"] for r in w.samples.values()}, {"counted"})

    def test_cross_round_spillover_3300s_does_not_delay_3600s(self):
        """A slow 3300s check from a later round must not delay an earlier round's 3600s check due right after."""
        clock = StepClock(1000.0)
        mu = threading.Lock()
        primed_all = threading.Event()
        entered_3300 = threading.Event()
        entered_3600 = threading.Event()
        release_3300 = threading.Event()
        starts = {}
        ends = {}
        prime_count = 0

        def on_prime(arm, sid, words, tokens):
            nonlocal prime_count
            with mu:
                prime_count += 1
                if prime_count == 4:
                    primed_all.set()
            return ok_resp(arm, tokens)

        def on_check(arm, sid, primed):
            now = clock.time()
            with mu:
                starts[sid] = now
            if sid.endswith("-3300s-r1"):
                entered_3300.set()
                self.assertTrue(release_3300.wait(timeout=2.0), "3300s check never released")
            elif sid.endswith("-3600s-r0"):
                entered_3600.set()
            with mu:
                ends[sid] = clock.time()
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])

        # Round 0 starts at t=1000 (3600s due at 4600); Round 1 starts at t=1299.95 (3300s due at 4599.95, 0.05s before r0-3600s).
        pair = make_pair(arms=("gw",), ages_s=(3300, 3600))
        drivers = {"gw": FakeDriver("gw", on_prime=on_prime, on_check=on_check)}
        rows = []
        w = prepared_window(pair, drivers, rows.append, clock=clock, rounds=2, round_gap=299.95)

        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self._wait_until(lambda: prime_count >= 2, "round 0 primes")
        clock.set(1299.95)
        self.assertTrue(primed_all.wait(timeout=2.0), "round 1 primes")

        # Complete r0-3300s (due 4300.0) first.
        r0_3300 = w.sid("gw", "real", "3300s", "r0")
        r1_3300 = w.sid("gw", "real", "3300s", "r1")
        r0_3600 = w.sid("gw", "real", "3600s", "r0")
        r1_3600 = w.sid("gw", "real", "3600s", "r1")
        clock.set(4300.0)
        self._wait_until(lambda: r0_3300 in ends, "r0-3300s done")

        # Trigger r1-3300s at 4599.95; hold it open while advancing 0.05s to r0-3600s (due 4600.0).
        clock.set(4599.95)
        self.assertTrue(entered_3300.wait(timeout=2.0), "r1-3300s did not start")
        clock.set(4600.0)
        self.assertTrue(entered_3600.wait(timeout=2.0), "r0-3600s was blocked by in-flight r1-3300s")
        self.assertEqual(starts[r0_3600], 4600.0)
        self.assertNotIn(r1_3300, ends, "r1-3300s should still be in flight when r0-3600s launches")

        release_3300.set()
        clock.set(4899.95)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        self.assertIn(r1_3600, ends)
        self.assertEqual({r["outcome"] for r in w.samples.values()}, {"counted"})

    def test_strict_non_early_invariant_across_spurious_wakeups_and_real_clock(self):
        """No check may ever launch with tc < pr['t0'] + age_s, even under spurious wakeups."""
        clock = StepClock(5000.0)
        launched = []
        mu = threading.Lock()
        primed = threading.Event()

        def on_prime(arm, sid, words, tokens):
            primed.set()
            return ok_resp(arm, tokens)

        def on_check(arm, sid, pr):
            with mu:
                launched.append((sid, clock.time(), pr["t0"] + 3600))
            return ok_resp(arm, pr["usage"]["input"], cache_read=pr["usage"]["input"])

        pair = make_pair(arms=("own",), ages_s=(3600,))
        w = prepared_window(pair, {"own": FakeDriver("own", on_prime=on_prime, on_check=on_check)},
                            lambda r: None, clock=clock, rounds=1)
        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self.assertTrue(primed.wait(timeout=2.0))

        # Step close to due (8600.0) and trigger spurious wakeups: check must stay queued.
        for early in (5000.0, 8599.0, 8599.99, 8599.999999):
            clock.set(early)
            clock.poke()
        self.assertEqual(launched, [], "check launched before due time")

        clock.set(8600.0)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        self.assertEqual(len(launched), 1)
        _, tc, due = launched[0]
        self.assertGreaterEqual(tc, due)
        sid = w.sid("own", "real", "3600s", "r0")
        pr, cr, judged_tc = w.answers[sid]
        self.assertGreaterEqual(judged_tc, pr["t0"] + 3600)
        self.assertGreaterEqual(cr["t0"], pr["t0"] + 3600)

        # Also verify exact float >= across 3 arms x 4 rounds on real W.Clock().
        real_clock = W.Clock()
        real_pair = make_pair(arms=("own", "pi", "gw"), ages_s=(0.02,))
        real_drivers = {a: FakeDriver(a) for a in real_pair["arms"]}
        rw = prepared_window(real_pair, real_drivers, lambda r: None, clock=real_clock, rounds=4, round_gap=0)
        rw.run_plan(rw.plan_rounds(), 0)
        self.assertEqual(len(rw.answers), 12)
        for sid, (pr, cr, judged_tc) in rw.answers.items():
            due_t = pr["t0"] + 0.02
            self.assertGreaterEqual(judged_tc, due_t, f"{sid} judged early")
            self.assertGreaterEqual(cr["t0"], due_t, f"{sid} sent early")

    def test_slow_prime_does_not_block_due_check_and_same_sample_never_overlaps(self):
        """A slow prime in round 1 must not delay round 0's due check; a sample is never primed and checked at once."""
        clock = StepClock(2000.0)
        prime_done = {}
        r1_prime_entered = threading.Event()
        release_r1_prime = threading.Event()
        r0_check_done = threading.Event()
        overlap = []
        mu = threading.Lock()

        def on_prime(arm, sid, words, tokens):
            if sid.endswith("-r1"):
                r1_prime_entered.set()
                self.assertTrue(release_r1_prime.wait(timeout=2.0), "r1 prime never released")
            with mu:
                prime_done[sid] = True
            return ok_resp(arm, tokens)

        def on_check(arm, sid, primed):
            with mu:
                if not prime_done.get(sid):
                    overlap.append(sid)
            if sid.endswith("-r0"):
                r0_check_done.set()
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])

        pair = make_pair(arms=("pi",), ages_s=(10,))
        w = prepared_window(pair, {"pi": FakeDriver("pi", on_prime=on_prime, on_check=on_check)},
                            lambda r: None, clock=clock, rounds=2, round_gap=5)
        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self._wait_until(lambda: w.sid("pi", "real", "10s", "r0") in prime_done, "r0 prime finished")

        # Enter r1 prime at t=2005 and hold it open while advancing past r0's check due time (t=2010).
        clock.set(2005.0)
        self.assertTrue(r1_prime_entered.wait(timeout=2.0), "r1 prime did not start")
        clock.set(2010.0)
        self.assertTrue(r0_check_done.wait(timeout=2.0), "r0 check was blocked by slow r1 prime")

        release_r1_prime.set()
        clock.set(2015.0)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        self.assertEqual(overlap, [])
        self.assertEqual({r["outcome"] for r in w.samples.values()}, {"counted"})

    def test_jsonl_and_meter_thread_safety_under_concurrent_completions(self):
        """12 concurrent check completions writing chunked JSONL + meter.jsonl must produce intact lines."""
        clock = StepClock(3000.0)
        n_checks = 12
        barrier = threading.Barrier(n_checks, timeout=2.0)
        counter_lock = threading.Lock()
        seq = [0]
        raw_path = os.path.join(self.tmp, "raw.jsonl")
        meter_path = os.path.join(self.tmp, "meter.jsonl")
        raw_f = open(raw_path, "a", encoding="utf-8")
        self.addCleanup(raw_f.close)

        def chunked_write(rec):
            # Split writes and yield between chunks: any missing lock in Window interleaves lines immediately.
            line = json.dumps(rec) + "\n"
            mid = len(line) // 2
            raw_f.write(line[:mid])
            time.sleep(0)
            raw_f.write(line[mid:])
            raw_f.flush()

        def on_check(arm, sid, primed):
            barrier.wait()
            with counter_lock:
                seq[0] += 1
                reading = seq[0]
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"],
                           headers={"x-test-meter": str(reading)})

        pair = make_pair(arms=("own", "pi", "gw"), ages_s=(60,))
        meter = W.Meter("claude-subscription", {"header": "x-test-meter"}, meter_path, "w-conc",
                        header="x-test-meter", model="claude-sonnet-5-5")
        drivers = {a: FakeDriver(a, on_check=on_check) for a in pair["arms"]}
        w = prepared_window(pair, drivers, chunked_write, clock=clock, rounds=4, round_gap=0, meter=meter)

        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self._wait_until(lambda: sum(w.requests_by_arm.values()) == n_checks, "all 12 primes completed")
        clock.set(3060.0)
        t.join(timeout=3.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        w.end("done")
        meter.close(clock.time(), w.primed_any)
        raw_f.flush()

        with open(raw_path, encoding="utf-8") as f:
            raw_lines = f.read().splitlines()
        parsed_raw = [json.loads(line) for line in raw_lines]
        self.assertEqual(sum(1 for r in parsed_raw if r["kind"] == "request" and r["role"] == "prime"), n_checks)
        self.assertEqual(sum(1 for r in parsed_raw if r["kind"] == "request" and r["role"] == "check"), n_checks)
        self.assertEqual(sum(1 for r in parsed_raw if r["kind"] == "meter-reading"), n_checks)
        self.assertEqual(sum(1 for r in parsed_raw if r["kind"] == "sample" and r["outcome"] == "counted"), n_checks)

        with open(meter_path, encoding="utf-8") as f:
            meter_lines = f.read().splitlines()
        parsed_meter = [json.loads(line) for line in meter_lines]
        req_rows = [r for r in parsed_meter if r.get("kind") == "request"]
        self.assertEqual(len(req_rows), 2 * n_checks)
        self.assertEqual(meter.sent, 2 * n_checks)
        self.assertEqual(meter.requests, 2 * n_checks)
        self.assertEqual(w.requests_by_arm, {"own": 8, "pi": 8, "gw": 8})

    def test_refusal_halts_new_dispatches_and_joins_inflight_before_teardown(self):
        """A fatal refusal on one worker stops new dispatches and joins in-flight threads before teardown."""
        clock = StepClock(4000.0)
        events = []
        ev_lock = threading.Lock()
        pi_entered = threading.Event()
        release_pi = threading.Event()
        own_refused = threading.Event()
        r1_checks = []
        primes_done = 0

        def on_prime(arm, sid, words, tokens):
            nonlocal primes_done
            with ev_lock:
                primes_done += 1
            return ok_resp(arm, tokens)

        def on_check(arm, sid, primed):
            if "-c-" in sid:
                return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])
            if sid.endswith("-r1"):
                with ev_lock:
                    r1_checks.append(sid)
                return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])
            if arm == "pi":
                pi_entered.set()
                self.assertTrue(release_pi.wait(timeout=2.0), "pi in-flight check never released")
                with ev_lock:
                    events.append("pi_finished")
                return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])
            if arm == "own":
                self.assertTrue(pi_entered.wait(timeout=2.0), "pi did not enter before own refused")
                own_refused.set()
                return ok_resp(arm, primed["usage"]["input"], cache_read=0, limit_sign=True)
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])

        pair = make_pair(arms=("own", "pi"), ages_s=(100,))
        drivers = {a: FakeDriver(a, on_prime=on_prime, on_check=on_check) for a in pair["arms"]}
        rows = []
        w = W.Window(pair, drivers, rows.append, clock=clock, rounds=2, round_gap=50, control_age=0,
                     tag="refuse", say=lambda *a: None, extend=False)
        out = {}

        def run_with_teardown():
            try:
                out["summary"] = w.run()
            finally:
                with ev_lock:
                    events.append("window_returned")
                    events.append("gateway_down")

        t = threading.Thread(target=run_with_teardown)
        t.start()
        # 2 control primes + 2 round-0 primes = 4 primes before sleeping to round 1 (t=4050).
        self._wait_until(lambda: primes_done >= 4, "controls and round 0 primed")
        clock.set(4050.0)
        self._wait_until(lambda: primes_done >= 6, "round 1 primed")

        # Fire round 0 checks (due 4100): own returns limit_sign=True while pi stays in flight.
        clock.set(4100.0)
        self.assertTrue(own_refused.wait(timeout=2.0), "own refusal did not fire")
        self._wait_until(lambda: w._stop_exc is not None, "stop recorded")
        # Advance past round 1's due time (4150): no r1 check may dispatch, and window must still wait on pi.
        clock.set(4150.0)
        self.assertTrue(t.is_alive(), "window returned before in-flight pi check joined")
        self.assertEqual(r1_checks, [], f"r1 checks dispatched after refusal: {r1_checks}")

        release_pi.set()
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())

        self.assertEqual(events, ["pi_finished", "window_returned", "gateway_down"])
        self.assertEqual(r1_checks, [])
        summary = out["summary"]
        self.assertTrue(summary["stopped"])
        self.assertIn("limit, quota or wait sign", summary["reason"])
        samples = [r for r in rows if r["kind"] == "sample"]
        self.assertEqual(len(samples), 4)
        self.assertEqual(sum(summary["outcomes"].values()), 4)
        for s in samples:
            if s["sample"].endswith("-r1"):
                self.assertEqual(s["outcome"], "not checked")
                self.assertEqual(s["not_counted_because"], [summary["reason"]])

    def test_worker_exception_propagates_after_joining_inflight(self):
        """An unexpected worker error stops new dispatches, joins in-flight checks, and propagates."""
        clock = StepClock(6000.0)
        pi_entered = threading.Event()
        release_pi = threading.Event()
        pi_done = threading.Event()

        def on_check(arm, sid, primed):
            if arm == "pi":
                pi_entered.set()
                release_pi.wait(timeout=2.0)
                pi_done.set()
                return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])
            self.assertTrue(pi_entered.wait(timeout=2.0))
            raise RuntimeError("synthetic check crash")

        pair = make_pair(arms=("own", "pi"), ages_s=(10,))
        w = prepared_window(pair, {a: FakeDriver(a, on_check=on_check) for a in pair["arms"]},
                            lambda r: None, clock=clock, rounds=1)
        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self._wait_until(lambda: sum(w.requests_by_arm.values()) == 2, "primes done")
        clock.set(6010.0)
        self._wait_until(lambda: w._fatal_exc is not None, "fatal exception recorded")
        self.assertTrue(t.is_alive(), "run_plan exited before joining in-flight pi check")
        release_pi.set()
        t.join(timeout=2.0)
        self.assertTrue(pi_done.is_set())
        self.assertEqual(len(err), 1)
        self.assertIsInstance(err[0], RuntimeError)
        self.assertIn("synthetic check crash", str(err[0]))

    def test_day_end_cutoff_stops_checks_without_sending(self):
        """Checks due at/past 20:30 local stop cleanly with zero requests sent past end_by."""
        start = W.local(1796733000.0).replace(hour=20, minute=28, second=0, microsecond=0).timestamp()
        end_by = W.day_end(start)  # 20:30 local (start + 120s)
        clock = StepClock(start)
        checked = []

        def on_check(arm, sid, primed):
            checked.append(sid)
            return ok_resp(arm, primed["usage"]["input"], cache_read=primed["usage"]["input"])

        pair = make_pair(arms=("own", "pi"), ages_s=(118,))
        w = prepared_window(pair, {a: FakeDriver(a, on_check=on_check) for a in pair["arms"]},
                            lambda r: None, clock=clock, rounds=1, end_by=end_by)
        err = []
        t = threading.Thread(target=lambda: self._run_catch(lambda: w.run_plan(w.plan_rounds(), 0), err))
        t.start()
        self._wait_until(lambda: sum(w.requests_by_arm.values()) == 2, "primes done")
        clock.set(start + 118)  # only 2s left (< MIN_LEFT_S = 5s)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(checked, [])
        self.assertEqual(len(err), 1)
        self.assertIsInstance(err[0], W.Stop)
        self.assertIn("no time left in the day", str(err[0]))

    def test_rate_wait_is_atomic_under_concurrent_threads(self):
        """Concurrent threads sharing Rate never admit more than n requests per window."""
        clock = StepClock(7000.0)
        rate = W.Rate([(2, 60.0)], clock)
        barrier = threading.Barrier(4, timeout=2.0)
        admitted = []
        mu = threading.Lock()
        w = prepared_window(make_pair(arms=("own",)), {"own": FakeDriver("own")}, lambda r: None, clock=clock)

        def worker():
            barrier.wait()
            rate.wait(sleep=w._sleep)
            with mu:
                admitted.append(clock.time())

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        self._wait_until(lambda: len(admitted) == 2, "first two admitted")
        # Still inside the 60s window: third and fourth must stay blocked.
        clock.set(7059.0)
        self.assertEqual(len(admitted), 2)
        clock.set(7061.0)
        for t in threads:
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive())
        self.assertEqual(len(admitted), 4)
        self.assertEqual(sum(1 for x in admitted if x < 7060.0), 2)
        self.assertEqual(sum(1 for x in admitted if x >= 7060.0), 2)

    def test_stop_in_window_call_is_recorded_before_releasing_lock(self):
        """A Stop raised inside either locked block of Window.call must record _stop_exc before releasing _lock,
        so a sibling worker parked on `with self._lock:` after rate.wait() never passes guard() or sends."""
        # Case 1: post-answer Stop (second locked block, limit_sign=True).
        clock = StepClock(8000.0)
        w2_in_rate = threading.Event()
        release_w2 = threading.Event()
        w2_left_rate = threading.Event()
        pi_sent = []
        w1_stop_seen_immediately = []
        w2_err = []

        def hook_write(rec):
            if rec.get("kind") == "request" and rec.get("arm") == "own":
                release_w2.set()
                self.assertTrue(w2_left_rate.wait(timeout=2.0), "worker 2 did not leave rate.wait")
                # Keep _lock held for 5 ms so worker 2 parks directly on Window.call's `with self._lock:`.
                threading.Event().wait(0.005)

        class HookRate:
            def wait(self, sleep=None):
                if threading.current_thread().name == "w2":
                    w2_in_rate.set()
                    release_w2.wait(timeout=2.0)
                    w2_left_rate.set()

        pair = make_pair(arms=("own", "pi"), ages_s=(60,))
        drivers = {a: FakeDriver(a) for a in pair["arms"]}
        w = prepared_window(pair, drivers, hook_write, clock=clock, rounds=1)
        w.rate = HookRate()

        def worker1():
            self.assertTrue(w2_in_rate.wait(timeout=2.0), "worker 2 did not reach rate.wait")
            try:
                w.call("own", "check", "s-own", lambda: ok_resp("own", 32000, limit_sign=True))
            except W.Stop as e:
                # Must already be set inside Window.call before releasing _lock, even before outer _record_stop runs.
                w1_stop_seen_immediately.append(w._stop_exc is e)
                threading.Event().wait(0.02)
                w._record_stop(e)

        def worker2():
            try:
                w.call("pi", "check", "s-pi", lambda: (pi_sent.append("sent"), ok_resp("pi", 32000))[1])
            except BaseException as e:  # noqa: BLE001
                w2_err.append(e)

        t1 = threading.Thread(target=worker1, name="w1")
        t2 = threading.Thread(target=worker2, name="w2")
        t2.start()
        t1.start()
        t1.join(timeout=2.0)
        t2.join(timeout=2.0)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual(w1_stop_seen_immediately, [True])
        self.assertEqual(pi_sent, [], "worker 2 sent a request after worker 1 raised Stop")
        self.assertEqual(len(w2_err), 1)
        self.assertIsInstance(w2_err[0], W.Stop)

        # Case 2: pre-send Stop (first locked block, transient guard trip while holding _lock).
        p2_in_rate = threading.Event()
        release_p2 = threading.Event()
        p2_left_rate = threading.Event()
        pi_sent_pre = []
        pre_seen_immediately = []
        p2_err = []
        p1_guard_calls = [0]

        def one_shot_guard():
            if threading.current_thread().name == "p1":
                p1_guard_calls[0] += 1
                if p1_guard_calls[0] == 2:  # 1st call is outside _lock; 2nd call is inside `with self._lock:`
                    release_p2.set()
                    p2_left_rate.wait(timeout=2.0)
                    threading.Event().wait(0.005)
                    return "transient pre-send stop"
            return None

        class HookRatePre:
            def wait(self, sleep=None):
                if threading.current_thread().name == "p2":
                    p2_in_rate.set()
                    release_p2.wait(timeout=2.0)
                    p2_left_rate.set()

        wp = prepared_window(pair, drivers, lambda r: None, clock=clock, rounds=1, guards=[one_shot_guard])
        wp.rate = HookRatePre()

        def pre_worker1():
            self.assertTrue(p2_in_rate.wait(timeout=2.0), "worker 2 did not reach rate.wait")
            try:
                wp.call("own", "check", "s-own-pre", lambda: ok_resp("own", 32000))
            except W.Stop as e:
                pre_seen_immediately.append(wp._stop_exc is e)
                threading.Event().wait(0.02)
                wp._record_stop(e)

        def pre_worker2():
            try:
                wp.call("pi", "check", "s-pi-pre", lambda: (pi_sent_pre.append("sent"), ok_resp("pi", 32000))[1])
            except BaseException as e:  # noqa: BLE001
                p2_err.append(e)

        p1 = threading.Thread(target=pre_worker1, name="p1")
        p2 = threading.Thread(target=pre_worker2, name="p2")
        p2.start()
        p1.start()
        p1.join(timeout=2.0)
        p2.join(timeout=2.0)
        self.assertFalse(p1.is_alive())
        self.assertFalse(p2.is_alive())
        self.assertEqual(pre_seen_immediately, [True])
        self.assertEqual(pi_sent_pre, [], "worker 2 sent after pre-send Stop on worker 1")
        self.assertEqual(len(p2_err), 1)
        self.assertIsInstance(p2_err[0], W.Stop)

    def test_dry_run_at_wording_describes_concurrent_checks(self):
        import types
        pair = W.pair_plan(W.load_plan(), "anthropic-api", "claude-opus-5-5", "1h")
        args = types.SimpleNamespace(rounds=12, small=False, at="08:30", extension=pi_extension(self))
        lines = []
        W.dry_run(pair, args, say=lines.append)
        text = "\n".join(lines)
        self.assertNotIn("one Pi process at a time", text)
        self.assertIn("primes sequentially", text)
        self.assertIn("due checks concurrently", text)
        self.assertIn(f"at most {W.MAX_CHECK_WORKERS} check workers", text)
        self.assertNotIn("P9", text)

    @staticmethod
    def _run_catch(fn, out):
        try:
            fn()
        except BaseException as e:  # noqa: BLE001
            out.append(e)

    def _wait_until(self, pred, what, timeout=2.0):
        deadline = time.monotonic() + timeout
        while not pred():
            if time.monotonic() > deadline:
                self.fail(f"timed out waiting for {what}")
            threading.Event().wait(0.002)


if __name__ == "__main__":
    unittest.main()
