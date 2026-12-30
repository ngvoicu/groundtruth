"""Cache parity after the second review (docs/cache-parity.md, section 10): the runner does less.

1. No gate. Parity and Team vs Solo apart in time: a window starts from 08:00 to 20:00 local, is planned to end by
   20:30, sends nothing after 20:30 and never extends past it. The watcher stays as the backstop
   (test/test_parity_window_guards.py).
2. The meter: each request's ledger row on disk before it is sent, counting what the client reports (a baseline of 2
   model calls is 2; a kill mid-baseline leaves its row); the meter read before and after each window, and a window
   the provider's reset fell inside charged its projected cost in the new period.
3. The upstream record: the gateway's log is never deleted; complete means every priming and every check has its row
   (an idle session's keep-warm rows are recorded and decide nothing); a retry is one row, its final status and its
   number of attempts (test/test_parity_window_guards.py: the 502-then-200 retry in pinned Provimux's order).

No network but 127.0.0.1, no model, no provider.
"""
import argparse
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, HERE)
import parity as W  # noqa: E402
from standin_tools import pi_extension  # noqa: E402
import mac_rule  # noqa: E402
from test_parity import PLAN, Base, LosingClient, StandInClient, StandInProvider, VirtualClock  # noqa: E402
from parity_fakes import http_log  # noqa: E402

# The owner dropped the measuring budgets on 2026-11-30 (OWNER_LIMITS is empty for the Codex and Claude plans). The
# budget machinery stays for a budget given again; these tests run it with the budgets as they were.
OWNER_LIMITS_NOW = {k: dict(v) for k, v in W.OWNER_LIMITS.items()}
FORMER_BUDGETS = {"codex-subscription": {"week_points": 10.0, "start_below": 60.0},
                  "claude-subscription": {"week_points": 5.0}}


def setUpModule():
    W.OWNER_LIMITS.update({k: dict(v) for k, v in FORMER_BUDGETS.items()})
    mac_rule.allow()  # off macOS the rule passes, commands unwrapped: not about it (test/mac_rule.py)


def tearDownModule():
    W.OWNER_LIMITS.clear()
    W.OWNER_LIMITS.update(OWNER_LIMITS_NOW)
    mac_rule.restore()



def at(h, m=0, day=2):
    """An epoch moment at local h:m on Wednesday 2 December 2026 (Bucharest): far from the weekly night."""
    tz = W.TZ or dt.datetime.now().astimezone().tzinfo
    return dt.datetime(2026, 12, day, h, m, tzinfo=tz).timestamp()


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-cut-")
        self.addCleanup(shutil.rmtree, self.tmp, True)


# --- 1. no gate; the day ------------------------------------------------------------------------------------------

class TestNoGate(unittest.TestCase):
    def test_the_gate_is_gone(self):
        for name in ("Gate", "with_proxy"):
            self.assertFalse(hasattr(W, name), name)
        g = W.Gateway(tempfile.gettempdir(), 18555, settings="requests:\n  payload: {}\n")
        g.key = "k"
        self.assertNotIn("proxy-url", g.config_text())
        import inspect
        self.assertNotIn("proxy", inspect.signature(W.Gateway).parameters)
        self.assertNotIn("Gate(", inspect.getsource(W.go))


class TestTheDay(Tmp):
    def test_a_window_starts_from_8_to_20_and_is_planned_to_end_by_20_30(self):
        hour = 3600
        self.assertIn("from 08:00 to 20:00", W.daytime_refusal(at(7, 59), at(8, 30)))
        self.assertIsNone(W.daytime_refusal(at(8, 0), at(9, 0)))
        self.assertIsNone(W.daytime_refusal(at(19, 59), at(20, 30)))
        self.assertIn("from 08:00 to 20:00", W.daytime_refusal(at(20, 0), at(20, 10)))
        self.assertIn("planned to end at 20:31", W.daytime_refusal(at(19, 0), at(20, 31)))
        self.assertIn("planned to end", W.daytime_refusal(at(10, 0), at(10, 0) + 24 * hour))   # the next day
        self.assertIn("from 08:00 to 20:00", W.daytime_refusal(at(22, 0), at(23, 0)))           # a round's hour
        self.assertEqual(W.day_end(at(9, 0)), at(20, 30))

    def go_at(self, t0):
        g = os.path.join(self.tmp, "g")
        os.makedirs(g, exist_ok=True)
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=12, small=False, smoke=False,
                                  port=0, live_config=None, extension=pi_extension(self),
                                  cache_keeper=pi_extension(self, "pi-cache-keeper"),
                                  owner_settings=None)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), self.assertRaises(SystemExit) as e:
            W.go(pair, args, say=lambda *a: None, clock=VirtualClock(t0),
                 status_run=lambda *a, **k: self.fail("the window went on past the day's refusal"))
        self.assertEqual(os.listdir(g), [])                     # refused before anything: no folder, lock or ledger
        return str(e.exception)

    def test_go_refuses_outside_the_day_before_anything(self):
        self.assertIn("from 08:00 to 20:00", self.go_at(at(21, 0)))
        self.assertIn("from 08:00 to 20:00", self.go_at(at(6, 30)))
        # the Codex plan's window of 12 rounds at 5 and 30 minutes is planned to its last check, about 57 minutes
        # (planned_span_s; it was 72 with the oldest age x 1.1): not from 19:40
        self.assertIn("after 20:30", self.go_at(at(19, 40)))

    def test_the_dry_run_says_so(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            W.main(["--route", "codex-subscription", "--model", "gpt-6.2-sol", "--dry-run",
                    "--extension", pi_extension(self), "--cache-keeper", pi_extension(self, "pi-cache-keeper")])
        self.assertIn("starts from 08:00 to 20:00 local and is planned to end by 20:30", out.getvalue())
        self.assertNotIn(" gate ", out.getvalue())
        self.assertNotIn("owner's hours", out.getvalue())
        # the Claude plan has no night hours since the owner's word of 2026-11-29: the day's rule, said as for Codex
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            W.main(["--route", "claude-subscription", "--model", "claude-opus-5-5", "--lifetime", "1h",
                    "--dry-run", "--extension", pi_extension(self), "--cache-keeper", pi_extension(self, "pi-cache-keeper")])
        self.assertIn("starts from 08:00 to 20:00 local and is planned to end by 20:30", out.getvalue())
        self.assertNotIn("owner's hours", out.getvalue())
        self.assertNotIn("do not meet", out.getvalue())


class TestTheOwnersHours(Tmp):
    """The owner lifted the Claude plan's night hours (00:00 to 07:00) on 2026-11-29 ("measure anytime"): a Claude
    window keeps the day's rule alone and its 5-point weekly share. Hours for a route, should he give them again, are
    one key in OWNER_LIMITS (night_hours), checked together with the day's rule."""

    def claude(self):
        return W.pair_plan(W.load_plan(), "claude-subscription", "claude-opus-5-5", "1h")

    def test_no_hours_of_its_own_and_its_share_kept(self):
        self.assertEqual(OWNER_LIMITS_NOW["claude-subscription"], {})   # no budget since 2026-11-30
        plan = json.load(open(os.path.join(ROOT, "plan", "parity.json")))
        self.assertNotIn("night_hours", json.dumps(plan))
        lim = self.claude()["limits"]
        self.assertNotIn("night_hours", lim)
        self.assertEqual(lim["week_points"], 5.0)
        self.assertNotIn("night_hours", json.dumps(W.OWNER_LIMITS))      # no route has hours of its own today
        self.assertEqual(W.allowed_hours(None), (8 * 60, 20 * 60, 20 * 60 + 30))
        self.assertEqual(W.allowed_hours(lim), W.allowed_hours(None))
        import inspect
        self.assertNotIn("night_hours", inspect.getsource(W.Meter.before_start))   # one check, not two

    def test_a_claude_window_now_starts_in_the_day(self):
        lim = self.claude()["limits"]
        for t in (at(8, 0), at(10, 0), at(15, 30), at(19, 0)):
            self.assertIsNone(W.daytime_refusal(t, t + 3600, lim))
        self.assertEqual(W.day_end(at(10, 0), lim), at(20, 30))
        # the day's rule still holds: not at night, not before 08:00, not past 20:30 (Team vs Solo starts at 22:00)
        for t in (at(1, 0), at(6, 30), at(21, 0)):
            self.assertIn("from 08:00 to 20:00", W.daytime_refusal(t, t + 3600, lim))
        self.assertIn("after 20:30", W.daytime_refusal(at(19, 45), at(20, 45), lim))
        # go at 10:00 passes the hours and reaches the meter: the first Claude window is the smoke run
        g = os.path.join(self.tmp, "g")
        os.makedirs(g)
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=12, small=False, smoke=False,
                                  port=0, live_config=None, extension=pi_extension(self),
                                  cache_keeper=pi_extension(self, "pi-cache-keeper"),
                                  owner_settings=None)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                self.assertRaisesRegex(SystemExit, "smoke run") as e:
            unknown = self.claude()          # before the smoke run named the header (2026-11-29)
            unknown["limits"]["header"] = None
            W.go(unknown, args, say=lambda *a: None, clock=VirtualClock(at(10, 0)))
        self.assertNotIn("08:00", str(e.exception))
        self.assertNotIn("do not meet", str(e.exception))

    def test_giving_a_route_hours_again_is_one_line(self):
        hours = dict(W.OWNER_LIMITS["claude-subscription"], night_hours=[9, 18])
        with mock.patch.dict(W.OWNER_LIMITS, {"claude-subscription": hours}):
            lim = self.claude()["limits"]
            self.assertEqual(W.allowed_hours(lim), (9 * 60, 18 * 60, 18 * 60))
            self.assertIsNone(W.daytime_refusal(at(9, 30), at(11, 20), lim))
            self.assertIn("from 09:00 to 18:00", W.daytime_refusal(at(8, 30), at(10, 0), lim))
            self.assertIn("after 18:00", W.daytime_refusal(at(16, 30), at(18, 10), lim))
            self.assertEqual(W.day_end(at(10, 0), lim), at(18, 0))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                W.main(["--route", "claude-subscription", "--model", "claude-opus-5-5", "--lifetime", "1h",
                        "--dry-run", "--extension", pi_extension(self), "--cache-keeper", pi_extension(self, "pi-cache-keeper")])
            self.assertIn("starts from 09:00 to 18:00 local and is planned to end by 18:00", out.getvalue())
        # hours wider than the day: the day decides
        with mock.patch.dict(W.OWNER_LIMITS, {"claude-subscription": dict(hours, night_hours=[6, 23])}):
            self.assertEqual(W.allowed_hours(self.claude()["limits"]), W.allowed_hours(None))
        # hours that miss the day (the old 00:00 to 07:00): said, and no window starts
        with mock.patch.dict(W.OWNER_LIMITS, {"claude-subscription": dict(hours, night_hours=[0, 7])}):
            lim = self.claude()["limits"]
            self.assertIsNone(W.allowed_hours(lim))
            for t in (at(1, 0), at(10, 0), at(21, 0)):
                self.assertIn("(00:00 to 07:00) and the day (08:00 to 20:30) do not meet",
                              W.daytime_refusal(t, t + 3600, lim))


class TestNotPastTheDay(Base):
    def test_no_extension_past_20_30(self):
        self.clock.t = at(16, 0)
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = LosingClient("gw", self.provider, self.clock, 1300)
        w.end_by = W.day_end(self.clock.t)
        self.clock.t = at(19, 0)                                  # the 12 rounds end about 19:55: 12 more would not fit
        end = w.run()
        ext = [r for r in self.rows if r["kind"] == "extend"]
        self.assertEqual(len(ext), 1)
        self.assertIn("after 20:30", ext[0]["refused"])
        self.assertEqual(end["rounds_planned"], 12)

    def test_nothing_is_sent_after_20_30(self):
        self.clock.t = at(20, 20)
        end_by = W.day_end(self.clock.t)
        passed = []

        def day():
            if self.clock.time() >= end_by:
                return "20:30 local: the window's day is over"
            passed.append(self.clock.time())
            return None
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"), guards=[day])
        end = w.run()
        self.assertIn("20:30", end["reason"])
        self.assertTrue(passed and max(passed) < end_by)
        self.assertEqual(sum(end["outcomes"].values()), end["samples"])   # every sample accounted for
        import inspect
        src = inspect.getsource(W.go)
        self.assertIn("local: the window's day is over\" if clock.time() >= end_by", src)
        self.assertIn('end_by = day_end(t0, pair["limits"])', src)


# --- 2. the meter -------------------------------------------------------------------------------------------------

def ledger(path):
    return [json.loads(x) for x in open(path)] if os.path.exists(path) else []


class TwoCalls(StandInClient):
    """Claude Code's baseline that made 2 model calls (its own retry, or a title request)."""

    def baseline(self, sid):
        r = super().baseline(sid)
        r["calls"] = 2
        return r


class TestLedger(Tmp):
    def test_a_baseline_of_2_model_calls_is_2_in_the_ledger(self):
        clock = VirtualClock(at(1, 0, day=3))
        provider = StandInProvider(clock)
        self.addCleanup(provider.close)
        pair = W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h", arms=["own", "pi"])
        path = os.path.join(self.tmp, "meter.jsonl")
        m = W.Meter("claude-subscription", pair["limits"], path, "w-smoke", header=None, model="claude-opus-5-5")
        drivers = {"own": TwoCalls("own", provider, clock, 17000, model="claude-opus-5-5"),
                   "pi": StandInClient("pi", provider, clock, 1200, model="claude-opus-5-5")}
        w = W.Window(pair, drivers, lambda r: None, clock=clock, meter=m, say=lambda *a: None)
        w.run(smoke=True)
        rows = [r for r in ledger(path) if r.get("kind") == "request"]
        by_arm = {}
        for r in rows:
            by_arm[r["arm"]] = by_arm.get(r["arm"], 0) + r["requests"]
        self.assertEqual(by_arm, {"own": 2, "pi": 1})
        self.assertEqual(m.sent, 3)
        m.close(clock.time(), w.primed_any, smoke=True)
        self.assertEqual(ledger(path)[-1]["requests_sent"], 3)
        later = W.Meter("claude-subscription", pair["limits"], path, "w-next", header=None)
        self.assertEqual(later.unmetered(clock.time()), 3)

    def test_a_kill_mid_baseline_leaves_the_request_s_row_on_disk(self):
        path = os.path.join(self.tmp, "meter.jsonl")
        started = os.path.join(self.tmp, "started")
        script = os.path.join(self.tmp, "window.py")
        with open(script, "w") as f:
            f.write(f"""
import sys, time
sys.path.insert(0, {os.path.join(ROOT, "harness")!r})
import parity as W
pair = W.pair_plan(W.load_plan(), "claude-subscription", "claude-opus-5-5", "1h", arms=["own", "pi"])
m = W.Meter("claude-subscription", pair["limits"], {path!r}, "w-killed", header=None)

class Hangs(W.Driver):
    arm, client = "own", "claude-code"
    def baseline(self, sid):
        open({started!r}, "w").close()     # the request is out: the client waits for its answer
        time.sleep(120)

w = W.Window(pair, {{"own": Hangs(), "pi": Hangs()}}, lambda r: None, meter=m, say=lambda *a: None)
w.run(smoke=True)
""")
        p = subprocess.Popen([sys.executable, "-B", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        t = time.time()
        while not os.path.exists(started) and time.time() - t < 30:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(started))
        os.kill(p.pid, signal.SIGKILL)                     # no finally, no close: the process is gone
        p.wait()
        rows = ledger(path)
        self.assertEqual([(r["kind"], r["window"], r["arm"], r["role"], r["requests"]) for r in rows],
                         [("request", "w-killed", "own", "baseline", 1)])
        later = W.Meter("claude-subscription", {"week_points": 5.0}, path, "w-next", header=None)
        self.assertEqual(later.unmetered(time.time()), 1)
        # on a metered route, a killed window's requests are charged at the plan's rate
        codex = W.Meter("codex-subscription", {"week_points": 10.0}, path, "w-next", header="x", prior_points=0.02)
        with open(path, "a") as f:
            f.write(json.dumps(dict(rows[0], route="codex-subscription", requests=50)) + "\n")
        self.assertAlmostEqual(codex.spent_this_week(time.time()), 1.0)


class TestResetInsideAWindow(Tmp):
    def meter(self, window="w1"):
        return W.Meter("codex-subscription", {"week_points": 10.0, "start_below": 60.0},
                       os.path.join(self.tmp, "meter.jsonl"), window, header="x-codex-primary-used-percent",
                       prior_points=0.018)

    def test_a_reset_inside_the_window_charges_its_projected_cost_to_the_new_period(self):
        t0 = at(10, 0)
        reset, next_reset = t0 + 1200, t0 + 1200 + 7 * 86400
        m = self.meter()
        m.take_fresh(40.0, reset, t0)
        sol = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        self.assertIsNone(m.project(W.window_requests(sol), t0))
        planned = m.planned
        self.assertGreater(planned, 3)
        # the meter during the window: 41% before the reset, 2% after it (the old code charged max(0, 2 - 40) = 0)
        m.see({"x-codex-primary-used-percent": "41", "x-codex-primary-reset-at": str(reset)}, t0 + 600)
        m.see({"x-codex-primary-used-percent": "2", "x-codex-primary-reset-at": str(next_reset)}, t0 + 1800)
        t1 = t0 + 4000
        m.close(t1, True, after=(3.0, next_reset))
        row = ledger(m.ledger)[-1]
        self.assertEqual((row["reset_inside"], row["spent"], row["reset_at"]), (True, planned, next_reset))
        # charged to the new period: the next window sees it; the old period's would not
        nxt = self.meter("w2")
        self.assertAlmostEqual(nxt.spent_this_week(t1 + 60), planned)
        self.assertEqual(nxt.spent_this_week(next_reset + 1), 0.0)

    def test_without_a_reset_the_two_readings(self):
        t0 = at(10, 0)
        m = self.meter()
        m.take_fresh(40.0, t0 + 5 * 86400, t0)
        m.project({24000: 10}, t0)
        m.close(t0 + 3000, True, after=(43.5, t0 + 5 * 86400))
        row = ledger(m.ledger)[-1]
        self.assertEqual((row["reset_inside"], row["spent"], row["after"]), (False, 3.5, 43.5))
        # no reading after: the larger of the readings and the projection
        m = self.meter("w3")
        m.take_fresh(40.0, t0 + 5 * 86400, t0)
        m.project({24000: 200}, t0)
        m.close(t0 + 3000, True, after=(None, None))
        self.assertEqual(ledger(m.ledger)[-1]["spent"], m.planned)

    def test_no_reset_time_the_week_decides_and_a_lower_reading_is_a_reset(self):
        sunday, monday = at(19, 0, day=6), at(9, 0, day=7)
        m = self.meter()
        m.take_fresh(40.0, None, sunday)
        m.project({24000: 10}, sunday)
        self.assertTrue(m.reset_inside(monday))
        self.assertFalse(m.reset_inside(sunday + 600))
        self.assertTrue(m.reset_inside(sunday + 600, after=12.0))

    def test_go_reads_the_meter_before_and_after(self):
        import inspect
        src = inspect.getsource(W.go)
        self.assertIn("after = reader()", src)
        self.assertIn("meter.close(clock.time(), w.primed_any, small=bool(args.small), smoke=smoke, after=after)", src)


# --- 3. the upstream record ---------------------------------------------------------------------------------------

class TestUpstreamKept(Tmp):
    def window(self, sent):
        w = types.SimpleNamespace(sent=sent, arms=["gw", "session"], requests_by_arm={}, written=[])
        w.write = w.written.append
        for info in sent.values():
            w.requests_by_arm[info["arm"]] = w.requests_by_arm.get(info["arm"], 0) + info["requests"]
        gw = types.SimpleNamespace(dir=self.tmp)
        os.makedirs(os.path.join(self.tmp, "writable", "logs"), exist_ok=True)
        return w, gw

    def test_an_idle_session_s_keep_warm_rows_do_not_make_it_complete(self):
        # the second review's case: a session primed, then idle; its warmer sent 9 keep-warm requests; its check was
        # sent and never logged. 10 rows of 11 requests read "complete" before, and authorized deleting the logs.
        sid = "gt-idle-session-real-1800s-r0"
        w, gw = self.window({sid: {"arm": "session", "requests": 11, "expected": {"prime": 1, "check": 1}}})
        for i in range(10):
            with open(os.path.join(self.tmp, "writable", "logs", f"{i:02d}.log"), "w") as f:
                f.write(http_log(sid, 1, t=f"2026-11-29T16:{i:02d}:00+02:00"))
        out = W.write_upstream(self.tmp, gw, w, say=lambda *x: None)
        line = w.written[-1]
        self.assertFalse(out["complete"])
        self.assertEqual(line["missing"], [{"sample": "session-real-1800s-r0", "role": "check", "sent": 1, "rows": 0}])
        self.assertEqual((line["rows"], line["other_rows"]), (10, 9))          # recorded, and decide nothing
        rows = [json.loads(x) for x in open(os.path.join(self.tmp, "upstream.jsonl"))]
        self.assertEqual([r["role"] for r in rows], ["prime"] + ["keep-warm"] * 9)
        # its check logged: complete, the 9 keep-warm rows as they were
        check = http_log(sid, 1, t="2026-11-29T16:30:00+02:00").replace(
            '"text": "probe ' + sid + '"}]}]',
            '"text": "probe ' + sid + '"}]}, {"role": "assistant", "content": "OK"}, '
            '{"role": "user", "content": [{"type": "input_text", "text": "' + W.CHECK + '"}]}]')
        self.assertIn(W.CHECK, check)
        with open(os.path.join(self.tmp, "writable", "logs", "99.log"), "w") as f:
            f.write(check)
        self.assertTrue(W.write_upstream(self.tmp, gw, w, say=lambda *x: None)["complete"])
        self.assertEqual(w.written[-1]["other_rows"], 9)
        # and a session that never sent its check (the window stopped first) owes no check row
        w2, _ = self.window({sid: {"arm": "session", "requests": 10, "expected": {"prime": 1, "check": 0}}})
        os.remove(os.path.join(self.tmp, "writable", "logs", "99.log"))
        self.assertTrue(W.write_upstream(self.tmp, gw, w2, say=lambda *x: None)["complete"])

    def test_the_gateway_s_log_is_never_deleted(self):
        scratch = os.path.join(self.tmp, "w")
        logs = os.path.join(scratch, "pmx", "writable", "logs")
        os.makedirs(logs)
        os.makedirs(os.path.join(scratch, "pmx", "auths"))
        for name in ("client.key", "config.yaml"):
            W._private_write(os.path.join(scratch, "pmx", name), "x")
        W._private_write(os.path.join(logs, "a.log"), "=== REQUEST INFO ===\n")
        said = W.gateway_down(scratch)
        self.assertIn("its log kept", said)
        self.assertTrue(os.path.exists(os.path.join(logs, "a.log")))
        self.assertFalse(os.path.exists(os.path.join(scratch, "pmx", "client.key")))
        import inspect
        self.assertNotIn("keep_logs", inspect.signature(W.gateway_down).parameters)
        self.assertNotIn("rmtree", inspect.getsource(W.gateway_down))


if __name__ == "__main__":
    unittest.main()


class TestRealSizePerRoute(unittest.TestCase):
    """The realistic size is the plan's per route (the chief, 2026-11-30): the Claude plan at 32k, every other at 24k."""

    def test_the_claude_plan_is_measured_at_32k_and_the_others_at_24k(self):
        plan = W.load_plan()
        claude = W.pair_plan(plan, "claude-subscription", "claude-opus-5-5", "1h")
        self.assertEqual(claude["real_tokens"], 32000)
        for route, model in (("codex-subscription", "gpt-6.2-sol"), ("devin", "swe-2-1")):
            if route in plan["routes"] and model in plan["routes"][route]["models"]:
                self.assertEqual(W.pair_plan(plan, route, model)["real_tokens"], W.REAL_TOKENS)
        self.assertEqual(W.REAL_TOKENS, 24000)

    def test_the_sizes_and_the_window_s_requests_follow_the_route_s_size(self):
        plan = W.load_plan()
        claude = W.pair_plan(plan, "claude-subscription", "claude-opus-5-5", "1h")
        # Claude Code's baseline of 2026-11-30: F 24,000 is not below 75% of 32,000, so no floor window
        s = W.sizes_of({"own": 21768, "pi": 2491}, True, real=claude["real_tokens"])
        self.assertEqual((s["vendor_floor"], s["real"], s["floor_window"]), (24000, 32000, False))
        self.assertEqual(set(W.window_requests(claude)), {32000})
        sol = W.pair_plan(plan, "codex-subscription", "gpt-6.2-sol")
        self.assertEqual(set(W.window_requests(sol)), {24000})
        # the meter's rate stays priced per request of REAL_TOKENS: a 32k request costs 4/3 of one
        self.assertAlmostEqual(W.price({32000: 3}, 0.03), 0.12)

    def test_the_dry_run_names_the_route_s_size(self):
        plan = W.load_plan()
        claude = W.pair_plan(plan, "claude-subscription", "claude-opus-5-5", "1h")
        lines = []
        W.dry_run(claude, argparse.Namespace(rounds=12, small=False, extension=pi_extension(self),
                                             tvs_lock="/nonexistent/real-run.lock"),
                  say=lines.append)
        self.assertTrue(any("real 32000 tokens" in l for l in lines), lines)
