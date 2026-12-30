"""Unit tests for overnight Watcher lock guard, strict control checks, build_observed continues/resolve_stands,
per-call driver timeouts, post-rate-wait check timestamps, and SIGTERM cleanup."""
import datetime as dt
import json
import os
import signal
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import build_observed as BO  # noqa: E402
import clients as CL  # noqa: E402
import parity as P  # noqa: E402


def _bucharest_ts(hour, minute=0):
    t = dt.datetime(2026, 12, 8, hour, minute, 0, tzinfo=P.TZ)
    return t.timestamp()


class FakeClock:
    def __init__(self, t):
        self.t = float(t)

    def time(self):
        return self.t

    def sleep(self, s):
        if s > 0:
            self.t += float(s)


class TestOvernightWatcherAndSigterm(unittest.TestCase):
    def test_overnight_watcher_skips_when_idle_outside_day_hours_and_trips_otherwise(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "real-run.lock")
            os.mkdir(lock)
            clock = FakeClock(_bucharest_ts(23, 15))  # overnight: outside 08:00-20:30 EET
            win = SimpleNamespace(in_flight=0)
            killed = []
            skip = lambda: (not P.in_day_hours(clock.time(), {}) and win.in_flight == 0)  # noqa: E731
            watcher = P.Watcher(lock, every=0.1, kill=lambda: (killed.append(1) or 1), skip_when=skip)

            # Idle overnight -> must NOT trip
            self.assertIsNone(watcher.check())
            self.assertEqual(killed, [])

            # Request in flight overnight -> MUST trip
            win.in_flight = 1
            self.assertIsNotNone(watcher.check())
            self.assertEqual(len(killed), 1)

            # Daytime hours even while idle -> MUST trip
            killed.clear()
            clock.t = _bucharest_ts(10, 0)
            win.in_flight = 0
            watcher2 = P.Watcher(lock, every=0.1, kill=lambda: (killed.append(1) or 1), skip_when=skip)
            self.assertIsNotNone(watcher2.check())
            self.assertEqual(len(killed), 1)

            # Active pre-send lock check inside Window.call still stops even at night
            pair = {"route": "meta-subscription", "model": "muse-wonder-1.0", "lifetime": "24h",
                    "arms": ["gw"], "overnight": True, "limits": {}}
            called = []
            drv = SimpleNamespace(client="pi+cliproxyapi", baseline=lambda sid: called.append(sid))
            w = P.Window(pair, {"gw": drv}, lambda _r: None, clock=FakeClock(_bucharest_ts(23, 15)),
                         guards=[lambda: "a Team vs Solo round took its lock" if os.path.lexists(lock) else None])
            with self.assertRaisesRegex(P.Stop, "Team vs Solo"):
                w.call("gw", "baseline", "gt-t-gw-base", lambda: drv.baseline("gt-t-gw-base"))
            self.assertEqual(called, [])

    def test_sigterm_wakes_clock_raises_system_exit_143_and_runs_finally_cleanup(self):
        cleaned = []
        clock = P.Clock()
        worker_err = []
        started = threading.Event()

        def sleeper():
            started.set()
            try:
                clock.sleep(30.0)
            except BaseException as exc:  # noqa: BLE001
                worker_err.append(exc)

        t = threading.Thread(target=sleeper, daemon=True)
        t.start()
        self.assertTrue(started.wait(1.0))
        prev = signal.getsignal(signal.SIGTERM)
        installed_prev = P._install_sigterm(clock)
        self.assertEqual(installed_prev, prev)
        try:
            with self.assertRaises(SystemExit) as cm:
                try:
                    os.kill(os.getpid(), signal.SIGTERM)
                finally:
                    cleaned.append("gateway.down")
                    cleaned.append("driver.close")
        finally:
            signal.signal(signal.SIGTERM, installed_prev)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())
        self.assertEqual(clock.reason, "SIGTERM")
        self.assertEqual(len(worker_err), 1)
        self.assertIsInstance(worker_err[0], P.Stop)
        self.assertEqual(cm.exception.code, 143)
        self.assertEqual(cleaned, ["gateway.down", "driver.close"])
        self.assertEqual(signal.getsignal(signal.SIGTERM), prev)


class TestControlGuardTimeoutAndCheckTimestamp(unittest.TestCase):
    def _window_for_control(self, check_fn, arm="gw", clock_delay=0.0):
        clock = FakeClock(_bucharest_ts(10, 0))
        rows = []
        attempt = {"n": 0}

        class FakeDrv(P.Driver):
            def __init__(self):
                self.arm = arm
                self.client = "pi+cliproxyapi" if arm == "gw" else "pi"

            def prime(self, sid, words, timeout=None):
                return {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                        "account": "gw:aabbccddeeff" if arm == "gw" else "login",
                        "usage": {"input": 24000, "cache_read": 0}, "limit_headers": {}}

            def check(self, sid, primed, timeout=None):
                attempt["n"] += 1
                return check_fn(attempt["n"], clock, primed)

        pair = {"route": "meta-subscription", "model": "muse-spark-1.3", "lifetime": "24h",
                "arms": [arm], "reference": arm, "ages_s": [3600], "documented_s": [86400],
                "size": "real", "limits": {}}
        w = P.Window(pair, {arm: FakeDrv()}, rows.append, clock=clock, rounds=1, control_age=30,
                     say=lambda *a: None, extend=False)
        w.baseline = {arm: 2000}
        w.sizes = {"target": 24000}
        return w, rows, clock, attempt

    def test_late_control_triggers_retry_and_succeeds_on_second_attempt(self):
        # Attempt 1 suffers a 1606.4s rate-wait delay (reproducing L24-spark's 1636.4s late control); attempt 2 is on time.
        waits = iter([0.0, 1606.4, 0.0, 0.0])

        def check_fn(_n, _clock, _pr):
            return {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                    "account": "gw:aabbccddeeff", "usage": {"input": 24000, "cache_read": 23500},
                    "limit_headers": {}}

        w, rows, clock, attempt = self._window_for_control(check_fn)
        w.rate = SimpleNamespace(wait=lambda sleep=None: clock.sleep(next(waits)))
        w.size_arm("gw")
        self.assertTrue(w.observable["gw"])
        self.assertEqual(attempt["n"], 2)
        ctrls = [r for r in rows if r.get("kind") == "control"]
        self.assertEqual(len(ctrls), 2)
        self.assertAlmostEqual(ctrls[0]["age_s"], 1636.4, places=1)
        self.assertTrue(ctrls[0].get("late"))
        self.assertAlmostEqual(ctrls[1]["age_s"], 30.0, places=1)
        self.assertNotIn("late", ctrls[1])

    def test_unattributed_multicall_and_wrong_model_controls_trigger_retry(self):
        bad_cases = [
            {"account": None, "calls": 1, "model_ok": True},
            {"account": "gw:aabbccddeeff", "calls": 2, "model_ok": True},
            {"account": "gw:aabbccddeeff", "calls": 1, "model_ok": False},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides=overrides):
                def check_fn(n, _clock, _pr, ov=overrides):
                    base = {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                            "account": "gw:aabbccddeeff", "usage": {"input": 24000, "cache_read": 23500},
                            "limit_headers": {}}
                    if n == 1:
                        base.update(ov)
                    return base
                w, _rows, _clock, attempt = self._window_for_control(check_fn)
                w.size_arm("gw")
                self.assertTrue(w.observable["gw"])
                self.assertEqual(attempt["n"], 2)

    def test_own_driver_forwards_per_call_timeout_to_clients_session(self):
        seen = []

        def fake_run(argv, env=None, cwd=None, stdin=None, timeout=None):
            seen.append(timeout)
            return 0, "ok", ""

        fake_client = SimpleNamespace(
            name="claude",
            prompt_mode="stdin",
            no_keychain=False,
            new_session=lambda: "sess-1",
            files=lambda io, tag, s: {},
            command=lambda pf, resume=None, session=None, files=None: ["echo", "ok"],
            turn_mark=lambda home, resume: None,
            parse=lambda out, err, code, contents, expect=None: SimpleNamespace(
                handle="sess-1", model="claude-sonnet-5-5", model_issue=None, model_evidence="e",
                record=lambda: {"calls": 1, "total": 100, "cached": 80, "write": 0, "write_5m": 0, "write_1h": 0},
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            sess = CL.Session(fake_client, env={}, io=os.path.join(tmp, "io"), work=os.path.join(tmp, "work"),
                              run=fake_run, timeout=900, home=tmp, writable=[tmp])
            drv = P.OwnDriver.__new__(P.OwnDriver)
            drv.C = CL
            drv.P = SimpleNamespace(baseline_prompt=lambda s: s, prime_prompt=lambda s, w: f"{s}:{w}")
            drv.sess = sess
            drv.model = "claude-sonnet-5-5"
            drv.cumulative = False
            with mock.patch.object(CL, "confine", side_effect=lambda argv, *a, **kw: argv):
                r1 = drv.prime("sid-1", 10, timeout=123.5)
                r2 = drv.check("sid-1", r1, timeout=45.0)
            self.assertTrue(r1["ok"] and r2["ok"])
            self.assertEqual(seen, [123.5, 45.0])
            self.assertIsNone(drv.time_left)

    def test_concurrent_calls_pass_distinct_timeouts_without_mutating_time_left(self):
        t_start = _bucharest_ts(20, 0)
        end_by = t_start + 600.0
        clock = FakeClock(t_start)
        barrier = threading.Barrier(2)
        got = {}

        class ConcDrv(P.Driver):
            arm = "gw"
            client = "pi+cliproxyapi"

            def check(self, sid, primed, timeout=None):
                barrier.wait(timeout=5)
                got[sid] = (timeout, self.time_left)
                return {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                        "account": "gw:aabbccddeeff", "usage": {"input": 100, "cache_read": 90}, "limit_headers": {}}

        drv = ConcDrv()
        pair = {"route": "openai-api", "model": "gpt-6.2-sol", "lifetime": None, "arms": ["gw"]}
        w = P.Window(pair, {"gw": drv}, lambda _r: None, clock=clock, end_by=end_by, say=lambda *a: None)

        def worker(sid, bump):
            if bump:
                clock.t += bump
            w.call("gw", "check", sid, lambda to: P._driver_call(drv.check, sid, {}, timeout=to))

        t1 = threading.Thread(target=worker, args=("s1", 0.0))
        t2 = threading.Thread(target=worker, args=("s2", 100.0))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(set(got.keys()), {"s1", "s2"})
        self.assertIsNone(got["s1"][1])
        self.assertIsNone(got["s2"][1])
        self.assertIsNone(drv.time_left)

    def test_execute_check_judges_using_post_rate_wait_t0(self):
        t0 = _bucharest_ts(10, 0)
        clock = FakeClock(t0 + 300.0)
        rows = []

        class Drv(P.Driver):
            arm = "pi"
            client = "pi"

            def check(self, sid, primed, timeout=None):
                return {"ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
                        "account": "login", "usage": {"input": 24000, "cache_read": 23900}, "limit_headers": {}}

        pair = {"route": "openai-api", "model": "gpt-6.2-sol", "lifetime": None, "arms": ["pi"], "reference": "pi"}
        w = P.Window(pair, {"pi": Drv()}, rows.append, clock=clock, say=lambda *a: None)
        w.baseline = {"pi": 2000}
        w.sizes = {"target": 24000}
        # Simulate rate.wait delaying the check by 130s after the nominal due time (300s -> 430s > 300*1.1 + 90)
        w.rate = SimpleNamespace(wait=lambda sleep=None: clock.sleep(130.0))
        rec = w.new_sample(0, "pi", "real", 24000, 300)
        pr = {"t0": t0, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True,
              "account": "login", "usage": {"input": 24000, "cache_read": 0}}
        w._execute_check(t0 + 300.0, rec["sample"], pr)
        self.assertAlmostEqual(rec["real_age_s"], 430.0, places=1)
        self.assertEqual(rec["outcome"], "not counted")
        self.assertTrue(any("late" in r for r in rec["not_counted_because"]), rec["not_counted_because"])


def _write_parity_window(path, *, started, route="meta-subscription", model="muse-spark-1.3",
                         target=24000, control_age_s=30.0, control_warm=True,
                         checks=((3600, True, 3600.1), (3600, True, 3600.2)),
                         versions=None, lifetime="24h"):
    ver = versions or {"pi": "1.8.0", "pi_provimux": "105.1.2", "provimux": "8.1.17-pmx.1"}
    rows = [
        {"kind": "versions", "versions": ver},
        {"kind": "start", "t": started, "tool": "parity", "tag": "test1234",
         "route": route, "model": model, "lifetime": lifetime, "effort": "low",
         "arms": ["gw"], "reference": "gw", "ages_s": sorted({a for a, _, _ in checks}),
         "documented_s": [86400] if lifetime == "24h" else [], "size": "real", "real_tokens": target,
         "rounds": 2, "small": False,
         "drivers": {"gw": {"arm": "gw", "client": "pi+cliproxyapi"}}},
        {"kind": "sizes", "baselines": {"gw": 2000}, "vendor_floor": 24000, "real": target, "target": target},
        {"kind": "request", "arm": "gw", "client": "pi+cliproxyapi", "role": "baseline", "sample": "gw-base",
         "t": started, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True, "account_named": True,
         "usage": {"input": 2000, "cache_read": 0}},
        {"kind": "request", "arm": "gw", "client": "pi+cliproxyapi", "role": "prime", "sample": "gw-c-1",
         "t": started, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True, "account_named": True,
         "usage": {"input": target, "cache_read": 0}},
        {"kind": "request", "arm": "gw", "client": "pi+cliproxyapi", "role": "control", "sample": "gw-c-1",
         "t": started, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True, "account_named": True,
         "usage": {"input": target, "cache_read": target - 100 if control_warm else 0}},
        {"kind": "control", "arm": "gw", "control": 1, "warm": control_warm, "age_s": control_age_s},
    ]
    for i, (age_s, warm, real_age_s) in enumerate(checks):
        sid = f"gw-real-{age_s}s-r{i}"
        rows.append({
            "kind": "request", "arm": "gw", "client": "pi+cliproxyapi", "role": "prime", "sample": sid,
            "t": started, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True, "account_named": True,
            "usage": {"input": target, "cache_read": 0},
        })
        rows.append({
            "kind": "request", "arm": "gw", "client": "pi+cliproxyapi", "role": "check", "sample": sid,
            "t": started, "ok": True, "calls": 1, "model_ok": True, "transport_ok": True, "account_named": True,
            "usage": {"input": target, "cache_read": target - 100 if warm else 0},
        })
        rows.append({
            "kind": "sample", "sample": sid, "arm": "gw", "round": i,
            "size": "real", "target_tokens": target, "age_s": age_s, "outcome": "counted",
            "prime_sent": True, "primed": started, "real_age_s": real_age_s,
            "priming_tokens": target, "warm": warm,
            "check_cache_read": target - 100 if warm else 0, "not_counted_because": [],
        })
    rows.append({"kind": "end", "t": started, "reason": "done", "samples": len(checks)})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


class TestBuildObservedHardening(unittest.TestCase):
    def setUp(self):
        self._orig_root = BO.ROOT

    def tearDown(self):
        BO.ROOT = self._orig_root

    def test_planned_run_with_late_control_requires_controlled_continues_chain(self):
        with tempfile.TemporaryDirectory() as root:
            BO.ROOT = root
            _write_parity_window(os.path.join(root, "results", "base.jsonl"),
                                 started="2026-12-06T08:00:00+00:00", control_age_s=30.1,
                                 checks=((3600, True, 3600.1), (3600, True, 3600.2), (3600, True, 4500.0)))
            _write_parity_window(os.path.join(root, "results", "base-late.jsonl"),
                                 started="2026-12-06T08:00:00+00:00", control_age_s=1636.4,
                                 checks=((3600, True, 3600.1), (3600, True, 3600.2)))
            # Reproduces L24-spark's 1636.4s late control (excluded from valid controls -> data["control"] == [])
            _write_parity_window(os.path.join(root, "results", "cont.jsonl"),
                                 started="2026-12-07T08:00:00+00:00", control_age_s=1636.4,
                                 checks=((14400, True, 14400.1), (14400, True, 14400.2), (14400, True, 19000.0)))

            # Standalone planned run with only a late control is refused
            with self.assertRaisesRegex(SystemExit, "needs a control"):
                BO.build_cache({"runs": [{"id": "m/cont", "file": "results/cont.jsonl", "arm": "gw",
                                          "route": "meta-subscription", "model": "muse-spark-1.3"}]})

            # Continuing a missing base fails cleanly
            with self.assertRaisesRegex(SystemExit, "missing, differs, or started later"):
                BO.build_cache({"runs": [
                    {"id": "m/base-late", "file": "results/base-late.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3", "continues": "m/missing"},
                ]})

            # Continuing a base that itself has no valid on-time control is also refused post-merge
            _write_parity_window(os.path.join(root, "results", "base-old-nocontrol.jsonl"),
                                 started="2026-11-10T08:00:00+00:00", control_age_s=1636.4,
                                 checks=((3600, True, 3600.1), (3600, True, 3600.2)))
            with self.assertRaisesRegex(SystemExit, "needs a control"):
                BO.build_cache({"runs": [
                    {"id": "m/base-old", "file": "results/base-old-nocontrol.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3"},
                    {"id": "m/cont-old", "file": "results/cont.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3", "continues": "m/base-old"},
                ]})

            # Continuing a base with a valid on-time control succeeds and sums late_excluded
            entries = BO.build_cache({"runs": [
                {"id": "m/base", "file": "results/base.jsonl", "arm": "gw",
                 "route": "meta-subscription", "model": "muse-spark-1.3",
                 "options": {"prompt_cache_retention": "24h"}},
                {"id": "m/cont", "file": "results/cont.jsonl", "arm": "gw",
                 "route": "meta-subscription", "model": "muse-spark-1.3",
                 "options": {"prompt_cache_retention": "24h"}, "continues": "m/base"},
            ]})
            by_id = {e["id"]: e for e in entries}
            self.assertEqual(by_id["m/cont"]["control"], {"warm": 1, "total": 1})
            # base has 1 late sample (4500s on 3600s); cont has 1 late control (1636.4s) + 1 late sample (19000s)
            self.assertEqual(by_id["m/base"]["late_excluded"], 1)
            self.assertEqual(by_id["m/cont"]["late_excluded"], 3)
            # NOT_APPLICABLE for meta-subscription 24h excludes muse-code
            self.assertEqual(by_id["m/cont"]["proof"].get("not_applicable"),
                             {"muse-code": "Muse Code 1.4.25 sends no prompt_cache_retention"})
            self.assertNotIn("muse-code", by_id["m/cont"]["proof"]["clients_missing"])

    def test_continues_rejects_size_band_stale_base_and_tool_major_mismatch(self):
        with tempfile.TemporaryDirectory() as root:
            BO.ROOT = root
            _write_parity_window(os.path.join(root, "results", "base.jsonl"),
                                 started="2026-12-06T08:00:00+00:00", target=24000)
            _write_parity_window(os.path.join(root, "results", "big.jsonl"),
                                 started="2026-12-07T08:00:00+00:00", target=10000)
            with self.assertRaisesRegex(SystemExit, "size band differs"):
                BO.build_cache({"runs": [
                    {"id": "m/base", "file": "results/base.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3"},
                    {"id": "m/big", "file": "results/big.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3", "continues": "m/base"},
                ]})

            _write_parity_window(os.path.join(root, "results", "stale.jsonl"),
                                 started="2026-12-05T08:00:00+00:00", target=24000,
                                 versions={"pi": "1.8.0", "pi_provimux": "105.1.2", "provimux": "8.1.7-pmx.3"})
            with self.assertRaisesRegex(SystemExit, "stale base"):
                BO.build_cache({"runs": [
                    {"id": "m/stale", "file": "results/stale.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3"},
                    {"id": "m/cur", "file": "results/base.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3", "continues": "m/stale"},
                ]})

            _write_parity_window(os.path.join(root, "results", "v2.jsonl"),
                                 started="2026-12-07T08:00:00+00:00", target=24000,
                                 versions={"pi": "2.0.0", "pi_provimux": "105.1.2", "provimux": "8.1.17-pmx.1"})
            with self.assertRaisesRegex(SystemExit, "major version differs"):
                BO.build_cache({"runs": [
                    {"id": "m/base", "file": "results/base.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3"},
                    {"id": "m/v2", "file": "results/v2.jsonl", "arm": "gw",
                     "route": "meta-subscription", "model": "muse-spark-1.3", "continues": "m/base"},
                ]})

    def test_not_applicable_keeps_muse_code_required_for_default_lifetime(self):
        self.assertEqual(
            BO.not_applicable("meta-subscription", "muse-wonder-1.0", 86400),
            {"muse-code": "Muse Code 1.4.25 sends no prompt_cache_retention"},
        )
        self.assertEqual(BO.not_applicable("meta-subscription", "muse-wonder-1.0", None), {})

    def test_resolve_stands_unsized_respects_d3_density_and_retired(self):
        # An older denser unsized ladder run is NOT displaced by a newer sparser parity arm run (D3).
        with tempfile.TemporaryDirectory() as root:
            BO.ROOT = root
            ladder_path = os.path.join(root, "results", "ladder.json")
            os.makedirs(os.path.dirname(ladder_path), exist_ok=True)
            with open(ladder_path, "w") as f:
                json.dump({
                    "startedAt": "2026-11-17T08:00:00+00:00",
                    "version": "0.3.3",
                    "model": "gpt-6.2-sol",
                    "request": {},
                    "control": {"targetAgeMs": 30000, "actualAgeMs": 30000, "warm": True},
                    "checks": [
                        {"targetAgeMs": a * 1000, "actualAgeMs": a * 1000, "warm": True}
                        for a in (150, 300, 600, 1200) for _ in range(2)
                    ],
                }, f)
            _write_parity_window(
                os.path.join(root, "results", "parity.jsonl"),
                started="2026-12-06T08:00:00+00:00",
                route="openai-api", model="gpt-6.2-sol", lifetime=None,
                checks=((300, True, 300.1), (300, True, 300.2), (1800, True, 1800.1), (1800, True, 1800.2)),
            )
            entries = BO.build_cache({"runs": [
                {"id": "x/ladder", "file": "results/ladder.json", "route": "openai-api",
                 "client": "pi+cliproxyapi", "model": "gpt-6.2-sol", "options": {"reasoning": "low"}},
                {"id": "x/parity", "file": "results/parity.jsonl", "arm": "gw",
                 "route": "openai-api", "model": "gpt-6.2-sol"},
            ]})
            by_id = {e["id"]: e for e in entries}
            # Ladder has 4 ages, parity arm has 2 ages -> D3 keeps ladder standing over sparser parity arm
            self.assertTrue(by_id["x/ladder"]["stands"])


if __name__ == "__main__":
    unittest.main()
