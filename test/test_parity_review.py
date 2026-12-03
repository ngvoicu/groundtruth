"""Cache parity: the review's blockers of 2026-11-29 (docs/cache-parity.md, R1), each with the chief's decision.

1. The Team vs Solo guard reaches idle sessions: the window's watcher (a backstop since the second review: the gate is
   gone, and windows keep to the day, test/test_parity_cut.py), the stand-in's own warm timer; and the cap of 24 open
   session processes.
2. The meter covers the whole window: the ceiling in the projection, a fresh reading before setup, saved readings that
   expire at the reset, the Claude smoke run recorded as spent, the own client's 5-minute and 1-hour writes.
3. The upstream record: complete only when every priming and check has its row (else the window says so; the logs
   always stay), a retry as one row with its attempts, the control ids, the WebSocket split.
4. Routes and accounts: the account marker on each WebSocket answer, the Devin gateway's model id.
5. The rule ends at 48 rounds.
7. The live configuration read so that the API-key section is never parsed or kept.
And: one cost calculation for the dry run and the window; one status call of the own client.

No network but 127.0.0.1, no model, no provider; stand-in `pi` and `provimux` (test/standin_tools.py), a stand-in
provider (test/standin_upstream.py).
"""
import argparse
import builtins
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
sys.path.insert(0, HERE)
import parity as W  # noqa: E402
import mac_rule  # noqa: E402
import parity_rule as R  # noqa: E402
import parity_session as S  # noqa: E402
import parity_upstream as U  # noqa: E402
import standin_tools as T  # noqa: E402
from standin_upstream import StandInUpstream  # noqa: E402
from test_parity import PLAN, StandInClient, StandInProvider, VirtualClock  # noqa: E402
from test_parity_handoff import make_client_home  # noqa: E402

# The owner dropped the measuring budgets on 2026-11-30 (OWNER_LIMITS is empty for the Codex and Claude plans). The
# budget machinery stays for a budget given again; these tests run it with the budgets as they were.
OWNER_LIMITS_NOW = {k: dict(v) for k, v in W.OWNER_LIMITS.items()}
FORMER_BUDGETS = {"codex-subscription": {"week_points": 10.0, "start_below": 60.0},
                  "claude-subscription": {"week_points": 5.0}}


def setUpModule():
    W.OWNER_LIMITS.update({k: dict(v) for k, v in FORMER_BUDGETS.items()})
    mac_rule.allow()  # off macOS, ports.require_mac passes: these tests are not about it (test/mac_rule.py)


def tearDownModule():
    W.OWNER_LIMITS.clear()
    W.OWNER_LIMITS.update(OWNER_LIMITS_NOW)
    mac_rule.restore()


OWNER = {"cacheWarming": "idle", "transport": "websocket-cached",
         "cacheKeeper": {"cacheRetention": "short", "keepWarmMinutes": 0}}


def gone(pid):
    """Whether a process is gone (or a zombie: killed, not yet reaped by its parent)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return W._zombie(pid)


def pids_in(folder):
    return [int(open(os.path.join(folder, f)).read()) for f in os.listdir(folder)] if os.path.isdir(folder) else []


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-review-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def plan_file(self, route="codex-subscription", **changes):
        plan = json.load(open(os.path.join(ROOT, "plan", "parity.json")))
        r = plan["routes"][route]
        meter = changes.pop("meter", None)
        r.update(changes)
        if meter:
            r["meter"].update(meter)
        path = os.path.join(self.tmp, "plan.json")
        with open(path, "w") as f:
            json.dump(plan, f)
        return W.load_plan(path)


# --- 1. the Team vs Solo guard reaches idle sessions ---------------------------------------------------------------

class Sessions(Tmp):
    """Long sessions through a scratch gateway; the stand-in warms on its own timer, in real time, while nothing in the
    test sends anything."""

    def start(self, warm_every=0.1, n=3, **conf):
        self.lock = os.path.join(self.tmp, "team-vs-solo", "runs", "real-run.lock")
        self.up = StandInUpstream()
        self.addCleanup(self.up.close)
        self.pids = os.path.join(self.tmp, "pids")
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), self.up.url, warm_every=warm_every, warms=0,
                          pids=self.pids, **conf)
        p = mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"]})
        p.start()
        self.addCleanup(p.stop)
        self.scratch = os.path.join(self.tmp, "w")
        os.makedirs(self.scratch, mode=0o700)

        def cred(folder):
            W._private_write(os.path.join(folder, "codex-parity.json"),
                             json.dumps({"type": "codex", "access_token": "standin-access-0123456789", "refresh_token": ""}))
        self.g = W.Gateway(self.scratch, W.free_port(), credential=cred, wait_s=30).up()
        self.addCleanup(self.g.down)
        settings, changes = S.session_settings(OWNER, "low")
        self.d = S.SessionDriver("session", "codex-subscription", "gpt-6.2-sol", "low", self.scratch, self.g, settings,
                                 changes, [])
        self.addCleanup(self.d.close)
        for i in range(n):
            pr = self.d.prime(f"gt-tw-session-real-1800s-r{i}", 100)
            self.assertTrue(pr["ok"], pr)
        # the sessions idle, and their warmers send on their own timers through the gateway
        t = time.time()
        while len(self.up.seen) < n + 3 * n and time.time() - t < 10:
            time.sleep(0.05)
        self.assertGreaterEqual(len(self.up.seen), n + 3 * n, "the stand-in warms on its own timer")
        return self


class TestWatcher(Sessions):
    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_the_watcher_kills_every_child_when_the_lock_appears_while_the_window_sleeps(self):
        self.start()
        w = W.Watcher(self.lock, every=0.1).start()
        self.addCleanup(w.stop)
        children = pids_in(self.pids)
        self.assertEqual(len(children), 3 + 1)                 # three Pi sessions and the scratch gateway
        os.makedirs(self.lock)                                  # a round starts; the test (the parent) only waits
        t = time.time()
        while w.killed is None and time.time() - t < 5:
            time.sleep(0.02)
        self.assertIn("Team vs Solo", w.reason)
        self.assertGreaterEqual(w.killed, 4)
        for _ in range(50):
            if all(gone(p) for p in children):
                break
            time.sleep(0.05)
        self.assertTrue(all(gone(p) for p in children), "a Pi session or the gateway is still alive")
        # what was in flight at that moment may land (accepted); then nothing more reaches the provider
        time.sleep(0.2)
        n = len(self.up.seen)
        time.sleep(0.5)                                         # five warm ticks later
        self.assertEqual(len(self.up.seen), n)


class ScaledClock(W.Clock):
    """The window's own clock, faster: a virtual second is `scale` real seconds; its sleeps wake on interrupt."""

    def __init__(self, t0=1796028800.0, scale=0.002):
        super().__init__()
        self.t0, self.r0, self.scale = t0, time.time(), scale

    def time(self):
        return self.t0 + (time.time() - self.r0) / self.scale

    def sleep(self, s):
        if self.reason:
            raise W.Stop(self.reason)
        if s > 0 and self.wake.wait(s * self.scale):
            raise W.Stop(self.reason or "stopped")


class TestWholeWindowStopped(Tmp):
    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_a_round_that_starts_mid_window_ends_it_as_stopped_and_nothing_more_reaches_the_provider(self):
        g, _ = make_client_home(self.tmp)
        clock = ScaledClock()
        up = StandInUpstream(clock=clock)
        self.addCleanup(up.close)
        stamps = []
        orig = up.responses

        def stamped(h, b):
            stamps.append(time.time())
            return orig(h, b)
        up.responses = stamped
        pids = os.path.join(self.tmp, "pids")
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), up.url, warm_every=0.05, warms=0, pids=pids)
        plan = self.plan_file(arms=["gw", "session"], reference="gw", small_arms=[],
                              meter={"usage_url": up.url + "/backend-api/wham/usage"})
        lock = os.path.join(self.tmp, "tvs", "real-run.lock")
        owner = os.path.join(self.tmp, "owner.json")
        with open(owner, "w") as f:
            json.dump(OWNER, f)
        args = argparse.Namespace(tvs_lock=lock, rounds=4, small=False, smoke=False, port=0,
                                  live_config=os.path.join(self.tmp, "absent.conf"),
                                  extension=os.path.join(self.tmp, "pi-provimux"),
                                  cache_keeper=os.path.join(self.tmp, "pi-cache-keeper"), owner_settings=owner)
        pair = W.pair_plan(plan, "codex-subscription", "gpt-6.2-sol")
        pair["settings"] = "default"
        made = {}

        def round_starts():
            # the round takes its lock once the window's first rounds are primed and their sessions idle
            t = time.time()
            while time.time() - t < 60:
                if any("-r1" in (s["headers"].get("session-id") or "") for s in up.seen):
                    time.sleep(0.3)
                    os.makedirs(lock)
                    made["t"] = time.time()
                    return
                time.sleep(0.02)
        threading.Thread(target=round_starts, daemon=True).start()
        said = []
        env = {"PATH": bin_ + os.pathsep + os.environ["PATH"], "GROUNDTRUTH_CLIENT_HOME": g}
        with mock.patch.dict(os.environ, env):
            code = W.go(pair, args, say=said.append, clock=clock, status_run=lambda *a, **k: (0, "Logged in using ChatGPT", ""),
                        watch_s=0.05)
        self.assertIn("t", made, said)
        self.assertEqual(code, 1)
        scratch = os.path.join(g, "parity", [d for d in os.listdir(os.path.join(g, "parity")) if d != "meter.jsonl"][0])
        raw = [json.loads(x) for x in open(os.path.join(scratch, "raw.jsonl"))]
        end = [x for x in raw if x["kind"] == "end"][0]
        result = [x for x in raw if x["kind"] == "result"][0]
        self.assertIn("Team vs Solo", end["reason"])
        self.assertTrue(end["stopped"])
        self.assertTrue(result["result"].startswith("stopped"), result)
        self.assertTrue(result["watcher"]["tripped"])
        self.assertNotIn("gate", result)
        self.assertEqual(sum(end["outcomes"].values()), end["samples"])  # every sample accounted for
        alive = [(f, os.popen(f"ps -o stat=,command= -p {p}").read()) for f, p in
                 ((f, int(open(os.path.join(pids, f)).read())) for f in os.listdir(pids)) if not gone(p)]
        self.assertEqual(alive, [])
        # nothing reached the provider once the watcher had killed the children (what was in flight is accepted)
        self.assertEqual([t for t in stamps if t > made["t"] + 1.0], [])
        self.assertTrue(up.usage_reads)                                    # the fresh reading, before setup


class TestSessionCap(unittest.TestCase):
    def test_what_fits_under_24_open_sessions_and_what_it_costs(self):
        claude = W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h")
        self.assertEqual(claude["ages_s"], [3300, 3600, 3900])
        # the Claude window with both session arms: 6 processes a round, all open at 55 minutes: 4 rounds of 12
        self.assertEqual(W.fit_sessions(12, claude["ages_s"], 2), [0, 4, 7, 11])
        self.assertEqual(len(W.fit_sessions(12, claude["ages_s"], 1)), 8)
        codex = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        self.assertEqual(W.fit_sessions(12, codex["ages_s"], 1), list(range(12)))
        devin = W.pair_plan(PLAN, "devin", "swe-2-1")
        self.assertEqual(W.fit_sessions(12, devin["ages_s"], 1), list(range(12)))
        self.assertEqual(W.fit_sessions(12, [300] * 30, 1), [])          # a round of 30: none fits
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            W.main(["--route", "claude-subscription", "--model", "claude-opus-5-5", "--lifetime", "1h", "--dry-run",
                    "--arms", "own,pi,gw,session,session-keepwarm"])   # B5: the session arms named (2026-12-01)
        self.assertIn("session, session-keepwarm in 4 of 12 rounds", out.getvalue())
        self.assertIn("their 12 rounds take 3 windows", out.getvalue())

    def test_a_window_never_has_more_than_24_open_and_the_capped_arms_ask_no_extension(self):
        clock = VirtualClock()
        provider = StandInProvider(clock)
        self.addCleanup(provider.close)
        pair = W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h", arms=["own", "session",
                                                                                         "session-keepwarm"])
        state = {"open": 0, "most": 0}

        class Session(StandInClient):
            def prime(self, sid, words):
                r = super().prime(sid, words)
                state["open"] += 1
                state["most"] = max(state["most"], state["open"])
                return r

            def check(self, sid, primed):
                state["open"] -= 1
                return super().check(sid, primed)
        drivers = {"own": StandInClient("own", provider, clock, 17000, model="claude-opus-5-5")}
        for a in ("session", "session-keepwarm"):
            d = Session("gw", provider, clock, 1300, model="claude-opus-5-5")
            d.arm, d.client = a, "pi+cliproxyapi+session"
            drivers[a] = d
        rows = []
        w = W.Window(pair, drivers, rows.append, clock=clock, say=lambda *a: None)
        end = w.run()
        self.assertEqual(end["reason"], "done")
        self.assertLessEqual(state["most"], W.MAX_OPEN_SESSIONS)
        self.assertEqual(state["most"], 24)
        self.assertEqual(end["session_rounds"]["session"]["rounds"], 4)
        self.assertEqual(end["rounds_planned"], 12)                       # no extension asked by the capped arms
        self.assertEqual(sum(1 for r in rows if r["kind"] == "sample" and r["arm"] == "session"), 4 * 3)
        c = end["comparisons"]["session|real|3600"]
        self.assertEqual((c["n"], c["planned"]), (4, 4))

    def test_the_slots_guard_refuses_the_25th(self):
        slots = S.Slots(24)
        self.assertTrue(all(slots.take() for _ in range(24)))
        self.assertFalse(slots.take())
        slots.give()
        self.assertTrue(slots.take())


# --- 2. the meter covers the whole window -------------------------------------------------------------------------

class TestMeter(Tmp):
    def meter(self, **limits):
        lim = {"week_points": 10.0, "start_below": 60.0}
        lim.update(limits)
        return W.Meter("codex-subscription", lim, os.path.join(self.tmp, "meter.jsonl"), "w-now",
                       header="x-codex-primary-used-percent", prior_points=0.018)

    def test_the_projection_includes_the_ceiling(self):
        m = self.meter()
        m.take_fresh(57.0, None, 1796000000.0)
        sol = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        whole = W.window_requests(sol)                    # 3.67 points: inside the week's 10
        why = m.project(whole, 1796000000.0)
        self.assertIn("ceiling of 60%", why)
        self.assertLess(m.projection, 10)
        m = self.meter()
        m.take_fresh(50.0, None, 1796000000.0)
        self.assertIsNone(m.project(whole, 1796000000.0))

    def test_a_saved_reading_expires_at_the_provider_s_reset(self):
        t = 1796000000.0
        rows = [{"route": "codex-subscription", "window": "old", "first": 30.0, "last": 39.0, "reset_at": t - 60,
                 "week": W.Meter.week(t)},                     # this week by the calendar, but its period has reset
                {"route": "codex-subscription", "window": "live", "first": 40.0, "last": 43.0, "reset_at": t + 3600}]
        with open(os.path.join(self.tmp, "meter.jsonl"), "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        m = self.meter()
        self.assertEqual(m.spent_this_week(t), 3.0)
        # a saved last reading of 65% does not refuse a window the fresh reading says is at 41%; the reverse does
        with open(os.path.join(self.tmp, "meter.jsonl"), "a") as f:
            f.write(json.dumps({"route": "codex-subscription", "window": "x", "first": 64.0, "last": 65.0,
                                "reset_at": t - 1}) + "\n")
        m.take_fresh(41.0, t + 3600, t)
        self.assertIsNone(m.after_reading(t))
        m.take_fresh(61.0, t + 3600, t)
        self.assertIn("reads 61% now", m.after_reading(t))
        m.take_fresh(None, None, t)
        self.assertIn("no fresh reading", m.after_reading(t))
        # the reset time comes with the answers' headers too, and goes into the ledger
        m = self.meter()
        m.see({"x-codex-primary-used-percent": "42", "x-codex-primary-reset-after-seconds": "100"}, t)
        self.assertEqual(m.reset_at, t + 100)

    def test_the_claude_plan_s_utilization_is_read_as_percent_with_its_reset(self):
        t = 1796000000.0
        m = W.Meter("claude-subscription", {"week_points": 5.0}, os.path.join(self.tmp, "meter.jsonl"), "w-c",
                    header="anthropic-ratelimit-unified-7d-utilization")
        self.assertEqual(m.read({"anthropic-ratelimit-unified-7d-utilization": "0.48",
                                 "anthropic-ratelimit-unified-7d-reset": str(t + 3600),
                                 "anthropic-ratelimit-unified-reset": "1"}, t), (48.0, t + 3600))
        self.assertIsNone(m.see({"anthropic-ratelimit-unified-7d-utilization": "0.48"}, t))
        self.assertIn("share of 5 points", m.see({"anthropic-ratelimit-unified-7d-utilization": "0.53"}, t))
        # the Codex header keeps its units
        c = W.Meter("codex-subscription", {}, None, "w", header="x-codex-primary-used-percent")
        self.assertEqual(c.read({"x-codex-primary-used-percent": "42"}, t)[0], 42.0)

    def test_go_takes_a_fresh_reading_before_setup(self):
        g, _ = make_client_home(self.tmp)
        plan = self.plan_file(arms=["own", "pi"], reference="own", small_arms=[])
        pair = W.pair_plan(plan, "codex-subscription", "gpt-6.2-sol")
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=12, small=False, smoke=False,
                                  port=0, live_config=None, extension=None, cache_keeper=None, owner_settings=None)
        with open(os.path.join(g, "parity-ledger-seed"), "w"):
            pass
        os.makedirs(os.path.join(g, "parity"), mode=0o700)
        with open(os.path.join(g, "parity", "meter.jsonl"), "w") as f:   # a saved reading well below the ceiling
            f.write(json.dumps({"route": "codex-subscription", "window": "earlier", "first": 20, "last": 21,
                                "reset_at": 1796000000.0 + 86400}) + "\n")
        reads = []
        for reading, want in ((61.0, "reads 61% now"), (None, "no fresh reading")):
            with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                    self.assertRaisesRegex(SystemExit, want):
                W.go(pair, args, say=lambda *a: None, clock=VirtualClock(),
                     status_run=lambda *a, **k: (0, "Logged in using ChatGPT", ""),
                     read_meter=lambda: reads.append(1) or (reading, None))
            # refused before the setup: no scratch folder, no lock left
            self.assertEqual(sorted(os.listdir(os.path.join(g, "parity"))), ["meter.jsonl"])
        self.assertEqual(len(reads), 2)

    def test_claude_s_first_window_is_the_smoke_run_and_its_requests_are_recorded(self):
        pair = W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h")
        pair["limits"]["header"] = None   # the plan names it since the smoke run of 2026-11-29; before it, none
        m = W.Meter("claude-subscription", pair["limits"], os.path.join(self.tmp, "meter.jsonl"), "w-smoke",
                    header=pair["limits"].get("header"))
        t0 = 1796000000.0 - 14 * 3600   # a night hour, Bucharest
        while not 0 <= W.local(t0).hour < 2:
            t0 += 600
        self.assertIn("the first window is the smoke run", m.before_start(t0, t0 + 3600))
        self.assertIsNone(m.before_start(t0, t0 + 3600, smoke=True))
        # in the day, go refuses the Claude window that is not the smoke run (the Claude plan has no night hours of
        # its own since 2026-11-29: the day's rule alone)
        self.assertNotIn("night_hours", pair["limits"])
        with self.assertRaisesRegex(SystemExit, "smoke run"), \
                mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": self.tmp}):
            W.go(pair, argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=12, small=False,
                                          smoke=False), say=lambda *a: None, clock=VirtualClock())
        clock = VirtualClock(t0)
        provider = StandInProvider(clock)
        self.addCleanup(provider.close)

        class Crash(StandInClient):
            def baseline(self, sid):
                raise RuntimeError("the client died mid-request")
        drivers = {"own": StandInClient("own", provider, clock, 17000, model="claude-opus-5-5"),
                   "pi": Crash("pi", provider, clock, 1200, model="claude-opus-5-5")}
        pair["arms"] = ["own", "pi"]
        w = W.Window(pair, drivers, lambda r: None, clock=clock, meter=m, say=lambda *a: None)
        with self.assertRaises(RuntimeError):
            w.run(smoke=True)
        m.close(clock.time(), w.primed_any, smoke=True)
        row = json.loads(open(os.path.join(self.tmp, "meter.jsonl")).read().splitlines()[-1])
        # two requests went out (the second's answer never came): both recorded as spent, unmetered
        self.assertEqual((row["requests_sent"], row["smoke"], row["first"]), (2, True, None))
        m2 = W.Meter("claude-subscription", pair["limits"], m.ledger, "w-retry", header=None)
        self.assertEqual(m2.unmetered(clock.time()), 2)

    def test_the_own_client_keeps_its_5_minute_and_1_hour_writes(self):
        import clients as C
        d = W.OwnDriver.__new__(W.OwnDriver)
        d.C, d.model, d.cumulative = C, "claude-opus-5-5", False
        u = C.Usage(total=24000, cached=0, write=23990, calls=1, model="claude-opus-5-5", write_5m=23990, write_1h=0)
        d.sess = types.SimpleNamespace(start=lambda text: ("h", u))
        r = d._call("x")
        self.assertEqual((r["usage"]["cache_write_5m"], r["usage"]["cache_write_1h"]), (23990, 0))
        # and a 1-hour window ends at it: the plan wrote for 5 minutes where 1 hour was asked
        clock = VirtualClock()
        provider = StandInProvider(clock)
        self.addCleanup(provider.close)
        pair = W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h", arms=["own", "pi"])

        class FiveMinutes(StandInClient):
            def baseline(self, sid):
                r = super().baseline(sid)
                r["usage"] = dict(r["usage"], cache_write=r["usage"]["input"], cache_write_5m=r["usage"]["input"],
                                  cache_write_1h=0)
                return r
        drivers = {"own": FiveMinutes("own", provider, clock, 17000, model="claude-opus-5-5"),
                   "pi": StandInClient("pi", provider, clock, 1200, model="claude-opus-5-5")}
        end = W.Window(pair, drivers, lambda r: None, clock=clock, say=lambda *a: None).run()
        self.assertIn("5-minute cache write where 1 hour was asked", end["reason"])
        self.assertEqual(len(provider.requests), 1)


class TestOneCost(unittest.TestCase):
    def test_the_dry_run_and_the_window_price_alike(self):
        sol = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        whole = W.window_requests(sol, small=True)
        self.assertEqual(sum(whole.values()), W.requests_estimate(sol, small=True))
        self.assertEqual(W.points_estimate(sol, small=True), round(W.price(whole, 0.018), 2))
        m = W.Meter("codex-subscription", sol["limits"], None, "w", header="x", prior_points=0.018)
        m.take_fresh(10.0, None, 0)
        m.project(whole, 0)
        self.assertEqual(m.projection, round(W.points_estimate(sol, small=True), 2))


class TestStatusOnce(Tmp):
    def test_the_own_client_s_status_runs_once_a_window(self):
        g, _ = make_client_home(self.tmp)
        plan = self.plan_file(arms=["own"], reference="own", small_arms=[], meter={"usage_url": None})
        pair = W.pair_plan(plan, "codex-subscription", "gpt-6.2-sol")
        pair["limits"] = {}                                   # no meter in this test: only the status calls count
        statuses = []
        made = {}

        class Enough(Exception):
            pass

        def own(*a, **k):
            made.update(k)
            raise Enough
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=12, small=False, smoke=False,
                                  port=0, live_config=None, extension=None, cache_keeper=None, owner_settings=None)
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), mock.patch.object(W, "OwnDriver", own), \
                self.assertRaises(Enough):
            W.go(pair, args, say=lambda *a: None, clock=VirtualClock(),
                 status_run=lambda *a, **k: statuses.append(a) or (0, "Logged in using ChatGPT", ""))
        self.assertEqual(len(statuses), 1)
        self.assertTrue(made["login_checked"])
        import clients as C
        calls = []
        with mock.patch.object(C, "state_folder", lambda *a, **k: calls.append(k) or self.tmp), \
                mock.patch.object(C, "Session", lambda *a, **k: None):
            W.OwnDriver("codex", "gpt-6.2-sol", "low", g, login_checked=True).close()
        self.assertEqual(calls, [{"check_login": False}])


# --- 3. the upstream record -----------------------------------------------------------------------------------------

def http_log(sid, attempts, text=None, t="2026-11-29T16:00:00+02:00"):
    """A Provimux request log of one client request whose upstream was tried `attempts` times, in pinned Provimux's
    order (request_logger_format.go): every attempt's request, then the errors, then every attempt's answer."""
    body = {"model": "gpt-6.2-sol", "input": [{"role": "user", "content": [{"type": "input_text",
                                                                           "text": text or f"probe {sid}"}]}],
            "prompt_cache_key": sid}
    out = (f"=== REQUEST INFO ===\nURL: /v1/responses\nUpstream Transport: http\nTimestamp: {t}\n\n"
           f"=== HEADERS ===\nSession-Id: {sid}\n\n=== REQUEST BODY ===\n{json.dumps(body)}\n\n")
    for n in range(1, attempts + 1):
        out += (f"=== API REQUEST {n} ===\nUpstream URL: https://chatgpt.com/backend-api/codex/responses\n\nHeaders:\n"
                f"Session-Id: {sid}\n\nBody:\n{json.dumps(body)}\n\n")
    for n in range(1, attempts):
        out += "=== API ERROR RESPONSE ===\nHTTP Status: 502\nupstream reset\n\n"
    for n in range(1, attempts + 1):
        if n < attempts:
            out += f"=== API RESPONSE {n} ===\nStatus: 502\nHeaders:\n\nBody:\n{{\"error\": \"reset\"}}\n\n"
        else:
            done = {"type": "response.completed", "response": {"id": "resp_x", "model": "gpt-6.2-sol", "usage": {
                "input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}}}}
            out += f"=== API RESPONSE {n} ===\nStatus: 200\nHeaders:\n\nBody:\ndata: {json.dumps(done)}\n\n"
    return out + "=== RESPONSE ===\nStatus: 200\n\nHeaders:\nX-Provimux-Account: a.standin1\n"


class TestUpstream(Tmp):
    def test_a_retry_in_pinned_provimux_s_order_is_one_row_final_200_and_2_attempts(self):
        sid = "gt-rt01-gw-real-300s-r0"
        log = http_log(sid, 2)
        # the order Provimux writes (the parser once paired each request with the next section after it)
        order = [x for x in ("=== API REQUEST 1", "=== API REQUEST 2", "=== API ERROR RESPONSE", "=== API RESPONSE 1",
                             "=== API RESPONSE 2")]
        self.assertEqual(sorted(order, key=log.index), order)
        with open(os.path.join(self.tmp, "a.log"), "w") as f:
            f.write(log)
        rows, _ = U.window_rows(self.tmp, {sid: {"arm": "gw"}})
        self.assertEqual([(r["role"], r["upstream"]["status"], r["upstream"]["attempts"]) for r in rows],
                         [("prime", 200, 2)])
        self.assertEqual(rows[0]["usage"]["input"], 100)                # the final attempt's answer
        self.assertNotIn("attempt", rows[0]["upstream"])               # no per-attempt status
        s = U.summary(rows)["gw"]
        self.assertEqual((s["requests"], s["attempts"], s["retried"]), (1, 2, 1))
        pub = U.project(rows[0])
        self.assertEqual((pub["upstream"]["status"], pub["upstream"]["attempts"]), (200, 2))
        self.assertNotIn("answered", pub)
        # one attempt: status 200, 1 attempt
        with open(os.path.join(self.tmp, "a.log"), "w") as f:
            f.write(http_log(sid, 1))
        rows, _ = U.window_rows(self.tmp, {sid: {"arm": "gw"}})
        self.assertEqual([(r["upstream"]["status"], r["upstream"]["attempts"]) for r in rows], [(200, 1)])

    def fake_window(self, sent):
        for info in sent.values():
            info.setdefault("expected", {"prime": 1, "check": 0})
        w = types.SimpleNamespace(sent=sent, arms=["gw", "session"], requests_by_arm={}, written=[])
        w.write = w.written.append
        for info in sent.values():
            w.requests_by_arm[info["arm"]] = w.requests_by_arm.get(info["arm"], 0) + info["requests"]
        gw = types.SimpleNamespace(dir=self.tmp)
        os.makedirs(os.path.join(self.tmp, "writable", "logs"), exist_ok=True)
        return w, gw

    def test_complete_only_when_every_priming_and_check_has_its_row(self):
        a, b = "gt-in01-gw-real-300s-r0", "gt-in01-gw-real-300s-r1"
        w, gw = self.fake_window({a: {"arm": "gw", "requests": 1}, b: {"arm": "gw", "requests": 1}})
        with open(os.path.join(self.tmp, "writable", "logs", "a.log"), "w") as f:
            f.write(http_log(a, 2))                     # b's request was never logged; a's was retried once
        out = W.write_upstream(self.tmp, gw, w, say=lambda *x: None)
        self.assertFalse(out["complete"])
        line = w.written[-1]
        self.assertEqual(line["missing"], [{"sample": "gw-real-300s-r1", "role": "prime", "sent": 1, "rows": 0}])
        with open(os.path.join(self.tmp, "writable", "logs", "b.log"), "w") as f:
            f.write(http_log(b, 1))
        self.assertTrue(W.write_upstream(self.tmp, gw, w, say=lambda *x: None)["complete"])

    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_a_window_whose_log_lost_a_request_says_upstream_incomplete_and_keeps_its_logs(self):
        g, _ = make_client_home(self.tmp)
        clock = VirtualClock()
        up = StandInUpstream(clock=clock)
        self.addCleanup(up.close)
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), up.url, unlogged=["-gw-real-300s-r1"],
                          retry=["-gw-real-300s-r0"])
        plan = self.plan_file(arms=["pi", "gw"], reference="pi", small_arms=[],
                              meter={"usage_url": up.url + "/backend-api/wham/usage"})
        pair = W.pair_plan(plan, "codex-subscription", "gpt-6.2-sol")
        pair["settings"] = "default"
        args = argparse.Namespace(tvs_lock=os.path.join(self.tmp, "no.lock"), rounds=2, small=False, smoke=False,
                                  port=0, live_config=None, extension=os.path.join(self.tmp, "pi-provimux"),
                                  cache_keeper=None, owner_settings=None)
        said = []
        with mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"], "GROUNDTRUTH_CLIENT_HOME": g}):
            code = W.go(pair, args, say=said.append, clock=clock,
                        status_run=lambda *a, **k: (0, "Logged in using ChatGPT", ""))
        self.assertEqual(code, 1)
        scratch = os.path.join(g, "parity", [d for d in os.listdir(os.path.join(g, "parity")) if d != "meter.jsonl"][0])
        raw = [json.loads(x) for x in open(os.path.join(scratch, "raw.jsonl"))]
        result = [x for x in raw if x["kind"] == "result"][0]
        self.assertEqual(result["result"], "done, upstream incomplete")
        self.assertFalse(result["upstream"]["complete"])
        upline = [x for x in raw if x["kind"] == "upstream"][0]
        self.assertEqual({m["sample"] for m in upline["missing"]}, {"gw-real-300s-r1"})
        self.assertEqual(upline["by_arm"]["gw"]["retried"], 1)         # the retried priming: one row, 2 attempts
        self.assertTrue(os.listdir(os.path.join(scratch, "pmx", "writable", "logs")))   # the logs stay, private
        self.assertFalse(os.path.exists(os.path.join(scratch, "pmx", "config.yaml")))
        # the control's rows carry their role (its id ends in -c-<n>): the control that was checked has both
        rows = [json.loads(x) for x in open(os.path.join(scratch, "upstream.jsonl"))]
        controls = {}
        for r in rows:
            if "-gw-c-" in r["sample"]:
                controls.setdefault(r["sample"], []).append(r["role"])
        self.assertTrue(controls)
        self.assertIn(["control-prime", "control"], list(controls.values()))
        self.assertTrue(all(set(v) <= {"control-prime", "control"} for v in controls.values()))

    def test_the_control_id(self):
        w = W.Window(W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=["own", "gw"]), {}, lambda r: None,
                     clock=VirtualClock(), say=lambda *a: None)
        w.d = {"gw": types.SimpleNamespace(client="pi+cliproxyapi")}
        w.call("gw", "prime", w.sid("gw", "c", 1), lambda: {"calls": 1})
        self.assertEqual(w.sent[w.sid("gw", "c", 1)]["role_hint"], "control")

    def test_a_websocket_connection_is_split_into_its_requests(self):
        sid = "gt-fx05-session-real-1800s-r0"
        rows, unmatched = U.window_rows(os.path.join(HERE, "fixtures", "parity_upstream", "websocket"),
                                        {sid: {"arm": "session"}})
        self.assertEqual(unmatched, 0)
        self.assertEqual([(r["role"], r["upstream"]["attempts"]) for r in rows],
                         [("prime", 1), ("keep-warm", 1), ("check", 2)])
        for r in rows:
            self.assertEqual((r["upstream"]["transport"], r["upstream"]["path"]),
                             ("websocket", "/backend-api/codex/responses"))
            self.assertTrue(r["affinity"]["equals_client_session"] and r["cache_key"]["same_as_priming"])
            self.assertIn("tools[image_generation]", r["changed_by_gateway"]["added"])
        self.assertEqual([(r["usage"] or {}).get("cache_read") for r in rows], [0, 24064, 24064])
        self.assertTrue(rows[2]["previous_response_id"])
        self.assertIsNone(rows[2]["fingerprints"]["prefix_same_as_priming"])   # the server's prefix, not the request's
        self.assertTrue(rows[1]["fingerprints"]["prefix_same_as_priming"])
        # each answer keeps its account: the check was answered by another account than the priming
        self.assertEqual(rows[0]["account"], rows[1]["account"])
        self.assertNotEqual(rows[0]["account"], rows[2]["account"])
        for r in rows:
            U.project(r)
        # and a window's record of it is complete: its priming and its check have their rows (four attempts, three
        # requests, one of them keep-warm)
        w, gw = self.fake_window({sid: {"arm": "session", "requests": 3, "expected": {"prime": 1, "check": 1}}})
        shutil.copy(os.path.join(HERE, "fixtures", "parity_upstream", "websocket", "01.log"),
                    os.path.join(self.tmp, "writable", "logs", "01.log"))
        out = W.write_upstream(self.tmp, gw, w, say=lambda *x: None)
        self.assertEqual((out["complete"], out["not_split"]), (True, None))
        self.assertEqual(w.written[-1]["by_arm"]["session"]["websocket"], 3)
        self.assertEqual(w.written[-1]["other_rows"], 1)

    def test_a_connection_that_cannot_be_split_is_not_split_and_fails_nothing(self):
        sid = "gt-ws01-session-real-300s-r0"
        w, gw = self.fake_window({sid: {"arm": "session", "requests": 3}})
        with open(os.path.join(self.tmp, "writable", "logs", "ws.log"), "w") as f:
            f.write("=== REQUEST INFO ===\nURL: /v1/responses\nTimestamp: 2026-11-29T00:00:00Z\n\n=== HEADERS ===\n"
                    f"Upgrade: websocket\n\n=== REQUEST BODY ===\n{{\"input\": \"{sid}\"}}\n\n"
                    "=== API WEBSOCKET TIMELINE ===\n{\"type\": \"response.create\"}\n")
        out = W.write_upstream(self.tmp, gw, w, say=lambda *x: None)
        self.assertEqual((out["complete"], out["not_split"]), (True, ["session"]))


# --- 4. routes and accounts ---------------------------------------------------------------------------------------

class TestAccounts(Sessions):
    def window(self, **conf):
        self.lock = os.path.join(self.tmp, "no.lock")
        up = StandInUpstream()
        self.addCleanup(up.close)
        bin_ = T.make_bin(os.path.join(self.tmp, "bin"), up.url, transport="websocket", **conf)
        p = mock.patch.dict(os.environ, {"PATH": bin_ + os.pathsep + os.environ["PATH"]})
        p.start()
        self.addCleanup(p.stop)
        scratch = os.path.join(self.tmp, "w")
        os.makedirs(scratch, mode=0o700)

        def cred(folder):
            W._private_write(os.path.join(folder, "codex-parity.json"),
                             json.dumps({"type": "codex", "access_token": "standin-access-0123456789", "refresh_token": ""}))
        g = W.Gateway(scratch, W.free_port(), credential=cred, wait_s=30).up()
        self.addCleanup(g.down)
        settings, changes = S.session_settings(dict(OWNER, cacheWarming="off"), "low")
        d = S.SessionDriver("session", "codex-subscription", "gpt-6.2-sol", "low", scratch, g, settings, changes, [])
        self.addCleanup(d.close)
        clock = VirtualClock()
        provider = StandInProvider(clock)
        self.addCleanup(provider.close)
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=["own", "session"])
        rows = []
        w = W.Window(pair, {"own": StandInClient("own", provider, clock, 17000), "session": d}, rows.append,
                     clock=clock, rounds=1, say=lambda *a: None, extend=False)
        w.baseline = {"own": 17000, "session": 0}
        w.sizes = {"target": 24000}
        sid = "gt-acct-session-real-300s-r0"
        rec = w.new_sample(0, "session", "real", 24000, 300)
        pr = w.call("session", "prime", sid, lambda: d.prime(sid, 100))
        cr = w.call("session", "check", sid, lambda: d.check(sid, pr))
        rec["target_tokens"] = pr["usage"]["input"]
        w.judge(rec, pr, cr, pr["t0"] + 300)
        return pr, cr, rec

    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_a_check_answered_by_another_account_does_not_count(self):
        pr, cr, rec = self.window(marker="a.aaaaaaaaaaaaaaaaaaaa", check_marker="a.bbbbbbbbbbbbbbbbbbbb")
        self.assertEqual((pr["transport"], cr["transport"]), ("websocket", "websocket"))
        self.assertTrue(pr["account"].startswith("gw:") and cr["account"].startswith("gw:"))
        self.assertNotEqual(pr["account"], cr["account"])
        self.assertEqual(rec["outcome"], "not counted")
        self.assertIn("prime and check answered by different accounts", rec["not_counted_because"])

    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_one_account_counts_over_the_websocket(self):
        pr, cr, rec = self.window(marker="a.aaaaaaaaaaaaaaaaaaaa")
        self.assertEqual(pr["account"], cr["account"])
        self.assertEqual(rec["outcome"], "counted", rec)

    @unittest.skipUnless(mac_rule.ON_MAC, "its stand-ins run under sandbox-exec, which is macOS's")
    def test_an_answer_with_no_marker_does_not_count(self):
        pr, cr, rec = self.window(marker="")
        self.assertIsNone(cr["account"])
        self.assertIn("check: no account named on the answer", rec["not_counted_because"])


class TestDevinModelId(Tmp):
    def test_the_gateway_arms_ask_for_the_id_the_gateway_registers(self):
        self.assertEqual(W.gateway_model("devin", "swe-2-1"), "devin/swe-2-1")
        self.assertEqual(W.gateway_model("devin", "devin/swe-2-1"), "devin/swe-2-1")
        self.assertEqual(W.gateway_model("codex-subscription", "gpt-6.2-sol"), "gpt-6.2-sol")
        self.assertTrue(W.model_answered("devin/swe-2-1", "devin", "swe-2-1"))
        self.assertTrue(W.model_answered("swe-2-1", "devin", "swe-2-1"))
        self.assertFalse(W.model_answered("swe-2", "devin", "swe-2-1"))
        argvs = []

        class Done(Exception):
            pass

        def run(argv, **k):
            argvs.append(argv)
            raise Done
        scratch = os.path.join(self.tmp, "w")
        os.makedirs(scratch)
        gw = types.SimpleNamespace(base_url="http://127.0.0.1:18599", key="k")
        d = W.PiDriver("gw", "devin", "swe-2-1", "low", scratch, {}, gw, "ext")
        with mock.patch.object(W.subprocess, "run", run), self.assertRaises(Done):
            d.baseline("gt-dv-gw-base")
        self.assertEqual(argvs[0][argvs[0].index("--model") + 1], "provimux/devin/swe-2-1")
        sd = S.SessionDriver("session", "devin", "swe-2-1", "low", scratch, gw, {}, [], [], sandbox=False)
        with mock.patch.object(S.subprocess, "Popen", lambda argv, **k: argvs.append(argv) or (_ for _ in ()).throw(Done())), \
                self.assertRaises(Done):
            sd.baseline("gt-dv-session-base")
        self.assertEqual(argvs[1][argvs[1].index("--model") + 1], "provimux/devin/swe-2-1")
        self.assertEqual(sd.slots.open, 0)                     # the refused start gave its slot back


# --- 5. the rule ends at 48 rounds ---------------------------------------------------------------------------------

class TestFortyEight(unittest.TestCase):
    def test_the_four_day_case(self):
        # 48 rounds over four days of 12: overall 10 to 0, a sign test's "different", but the fourth day has no
        # discordant round: the direction is not shown on every day, so it is never confirmed
        days = []
        for day, b in (("2026-12-01", 4), ("2026-12-02", 3), ("2026-12-03", 3), ("2026-12-04", 0)):
            days += [{"ref": True, "arm": False, "day": day}] * b + [{"ref": True, "arm": True, "day": day}] * (12 - b)
        at24 = R.compare(days[:24], planned=24)
        self.assertEqual(at24["result"], R.DIFFERENT)            # two days, both one way: confirmed at 24
        c = R.compare(days, planned=48)
        self.assertEqual((c["b"], c["c"], c["n"]), (10, 0, 48))
        self.assertLessEqual(c["p"], 0.05)
        self.assertEqual(c["result"], R.NOT_TOLD_APART)
        self.assertEqual(c["unconfirmed"], "not the same direction every day")
        self.assertNotIn("next_stage", c)
        # one day only, at the last stage: not told apart, never left a candidate
        one = [{"ref": True, "arm": False, "day": "2026-12-01"}] * 8 + [{"ref": True, "arm": True, "day": "2026-12-01"}] * 40
        self.assertEqual(R.compare(one, planned=48)["result"], R.NOT_TOLD_APART)
        self.assertEqual(R.compare(one[:12], planned=12)["result"], R.CANDIDATE)    # earlier: a candidate still
        pair = {"reference": "own", "arms": {"own": {"kind": "reference"}, "gw": {"kind": "ours"}}, "planned": 48,
                "rounds": [{"day": r["day"], "age_s": 300, "warm": {"own": r["ref"], "gw": r["arm"]}} for r in days]}
        v = R.verdict(pair)
        self.assertEqual((v["verdict"], v["arms"]["gw"]["result"]), ("open", R.NOT_TOLD_APART))


# --- 7. the live configuration, read without its API-key section -------------------------------------------------

class TestLiveConfig(Tmp):
    FIXTURE = os.path.join(HERE, "fixtures", "parity_settings", "provimux.conf")
    PLANTED = ("PLANTED-API-KEY-1", "PLANTED-API-KEY-2", "PLANTED-FLOW-KEY-3", "PLANTED-BLOCK-KEY-4",
               "PLANTED-ACCESS-5", "PLANTED-OAUTH-6", "PLANTED-SERVER-7", "PLANTED-COMMENT-8")

    def test_the_api_key_section_is_skipped_before_it_is_parsed_or_kept(self):
        text = open(self.FIXTURE).read()
        for p in self.PLANTED:
            self.assertIn(p, text)                              # the fixture holds them all
        handed = []
        real = W.copy_request_settings

        def spy(t, *a, **k):
            handed.append(t)
            return real(t, *a, **k)
        opened = []
        real_open = builtins.open

        class NoRead:
            def __init__(self, f):
                self.f = f

            def read(self, *a):
                raise AssertionError("the whole file was read")

            def __iter__(self):
                return iter(self.f)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

        def guarded_open(path, *a, **k):
            opened.append(path)
            return NoRead(real_open(path, *a, **k))
        with mock.patch.object(W, "copy_request_settings", spy), mock.patch.object(W, "open", guarded_open,
                                                                                    create=True):
            out, names, digest = W.read_request_settings(self.FIXTURE)
        self.assertEqual(opened, [self.FIXTURE])
        self.assertEqual(len(handed), 1)
        for p in self.PLANTED:
            self.assertNotIn(p, handed[0])                      # never handed on to the parser
            self.assertNotIn(p, out)
        for section in ("api-keys:", "access:", "oauth:", "server:", "management:"):
            self.assertNotIn(section, handed[0])
        self.assertEqual(sorted(names), ["multimedia.disable-image-generation", "requests.payload",
                                         "routing.session-affinity", "upstream.codex"])
        self.assertIn('"reasoning.effort": "low"', out)
        self.assertEqual(len(digest), 12)

    def test_go_reads_the_live_configuration_this_way(self):
        import inspect
        src = inspect.getsource(W.go)
        self.assertIn("read_request_settings(args.live_config)", src)
        self.assertNotIn(".read()", src)


if __name__ == "__main__":
    unittest.main()
