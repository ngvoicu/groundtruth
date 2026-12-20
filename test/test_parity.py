"""harness/parity.py: one window of a pair, against a stand-in provider on loopback and stand-in clients. No network
but 127.0.0.1, no model, no provider, no Provimux, no login or key read; time is a stand-in clock."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import parity as W  # noqa: E402
from standin_tools import pi_extension  # noqa: E402
import mac_rule  # noqa: E402
import probe as P  # noqa: E402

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


PLAN = W.load_plan(os.path.join(ROOT, "plan", "parity.json"))


class VirtualClock:
    def __init__(self, t=1796028800.0):  # Monday 30 November 2026, 10:53 Bucharest: in the day, far from the weekly night
        self.t = t
        self.lock = threading.Lock()

    def time(self):
        return self.t

    def sleep(self, s):
        if s > 0:
            with self.lock:
                self.t += s


class StandInProvider:
    """A provider on 127.0.0.1: counts the block's words of a priming at the client's tokens per word, keeps each
    session's prompt for `ttl` seconds of the stand-in clock, and reports a weekly meter header."""

    def __init__(self, clock, ttl=1900):
        self.clock, self.ttl = clock, ttl
        self.cache, self.requests, self.meter = {}, [], 30.0
        self.on_request = None
        owner = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                out = owner.answer(body)
                data = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("x-codex-primary-used-percent", f"{owner.meter:.3f}")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1/answer"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, b):
        now = self.clock.time()
        self.requests.append({k: b.get(k) for k in ("arm", "role", "session")})
        self.meter += 0.001
        text = b["text"]
        if "<doc>" in text:
            words = len(text.split("<doc>", 1)[1].split("</doc>")[0].split())
            tokens = b["baseline"] + int(round(words * b["tpw"]))
        else:
            tokens = b["baseline"]
        read = 0
        if b["role"] == "check":
            prefix, t = self.cache.get(b["session"], (0, None))
            tokens = prefix + 8
            read = prefix if t is not None and now - t < self.ttl else 0
        else:
            self.cache[b["session"]] = (tokens, now)
        if self.on_request:
            self.on_request(len(self.requests), b)
        return {"usage": {"input": tokens, "cache_read": read}, "model": b["model"]}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class StandInClient(W.Driver):
    """An arm that posts its prompts to the stand-in provider: its own baseline, its own tokens per word (a list: one
    per priming in turn, the last one repeating), one second of the stand-in clock per request."""

    def __init__(self, arm, provider, clock, baseline, tpw=(2.3,), model="gpt-6.2-sol"):
        self.arm, self.client = arm, {"own": "codex-cli", "pi": "pi", "gw": "pi+cliproxyapi"}[arm]
        self.p, self.clock, self.b, self.tpw, self.model = provider, clock, baseline, list(tpw), model
        self.primes = 0

    def _post(self, sid, role, text, tpw=None):
        body = {"arm": self.arm, "role": role, "session": sid, "text": text, "baseline": self.b, "tpw": tpw or 0,
                "model": self.model}
        req = Request(self.p.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=10) as r:
            ans = json.load(r)
            headers = {k.lower(): v for k, v in r.headers.items()}
        self.clock.sleep(1.0)
        return {"ok": True, "calls": 1, "usage": ans["usage"], "model_ok": ans["model"] == self.model,
                # through the gateway an answer names its account by a marker (a hash of it): "gw:..."
                "account": "gw:standin" if self.arm in W.GATEWAY_ARMS else "standin-login", "transport_ok": True,
                "handle": sid,
                "limit_headers": {k: v for k, v in headers.items() if k.startswith("x-codex-")}}

    def baseline(self, sid):
        return self._post(sid, "baseline", P.baseline_prompt(sid))

    def prime(self, sid, words):
        tpw = self.tpw[min(self.primes, len(self.tpw) - 1)]
        self.primes += 1
        return self._post(sid, "prime", P.prime_prompt(sid, words), tpw)

    def check(self, sid, primed):
        return self._post(sid, "check", W.CHECK)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-test-")
        self.clock = VirtualClock()
        self.provider = StandInProvider(self.clock)
        self.rows = []

    def tearDown(self):
        self.provider.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def window(self, baselines, arms=("own", "pi", "gw"), tpw=None, guards=(), small=False, size="real", meter=True,
               extend=True):
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=list(arms), size=size)
        drivers = {a: StandInClient(a, self.provider, self.clock, baselines[a], (tpw or {}).get(a, (2.3,)))
                   for a in arms}
        m = None
        if meter:
            m = W.Meter("codex-subscription", pair["limits"], os.path.join(self.tmp, "meter.jsonl"), "w1",
                        header=pair["limits"]["header"], prior_points=pair["limits"]["points_per_request"])
        return W.Window(pair, drivers, self.rows.append, clock=self.clock, guards=guards, meter=m, small=small,
                        say=lambda *a: None, extend=extend)

    def samples(self):
        return [r for r in self.rows if r["kind"] == "sample"]


class TestWindow(Base):
    def test_a_window_of_three_arms_by_twelve_rounds_accounts_for_every_sample(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, small=True)
        end = w.run()
        self.assertEqual(end["reason"], "done")
        ages = w.p["ages_s"]
        # 5 and 30 minutes: the Codex plan documents no lifetime, so 30 minutes is a plain age and nothing follows it
        self.assertEqual(ages, [300, 1800])
        self.assertEqual(w.p["documented_s"], [])
        self.assertIsNone(w.p["expected"])
        planned = 3 * len(ages) * 12 + 2 * 2 * 12             # every arm at every age, and Pi's arms at two small sizes
        s = self.samples()
        self.assertEqual(len(s), planned)
        self.assertEqual(len({x["sample"] for x in s}), planned)
        self.assertEqual(end["outcomes"], {"counted": planned})
        # one request per baseline, control priming and check, then two per sample: nothing else was sent
        self.assertEqual(len(self.provider.requests), 3 * 3 + 2 * planned)
        # every priming within 3% of its size; warm inside the stand-in's lifetime, cold past it
        for x in s:
            self.assertLessEqual(W.off_by(x["priming_tokens"], x["target_tokens"]), 0.03, x)
            self.assertEqual(x["warm"], x["age_s"] < 1900, x)
        # every comparison has its 12 rounds, by harness/parity_rule.py
        for key, c in end["comparisons"].items():
            self.assertEqual((c["n"], c["b"], c["c"], c["result"]), (12, 0, 0, "same"), key)
        self.assertIn("gw|real|1800", end["comparisons"])
        self.assertIn("gw|small-2900|1800", end["comparisons"])
        meter = [r for r in self.rows if r["kind"] == "meter"][0]
        self.assertLess(meter["projected_week_points"], 10)

    def test_a_lock_folder_that_appears_mid_window_stops_the_sending(self):
        lock = os.path.join(self.tmp, "team-vs-solo", "runs", "real-run.lock")
        seen = {}

        def appear(n, body):
            if n == 60 and "at" not in seen:
                os.makedirs(lock)
                seen["at"] = n
        self.provider.on_request = appear
        guard = lambda: "a Team vs Solo round took its lock" if os.path.lexists(lock) else None  # noqa: E731
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, guards=[guard])
        end = w.run()
        self.assertEqual(seen["at"], 60)
        self.assertEqual(len(self.provider.requests), 60)    # nothing after the request during which it appeared
        self.assertIn("Team vs Solo", end["reason"])
        s = self.samples()
        self.assertEqual(len(s), 3 * 2 * 12)                  # every sample still accounted for
        self.assertEqual(sum(end["outcomes"].values()), len(s))
        self.assertGreater(end["outcomes"].get("not checked", 0), 0)
        self.assertGreater(end["outcomes"].get("not primed", 0), 0)
        for x in s:
            if x["outcome"] in ("not checked", "not primed"):
                self.assertIn("Team vs Solo", x["not_counted_because"][0])

    def test_an_arm_4_percent_off_its_size_stops_before_priming(self):
        # gw: 3.0 tokens a word at the first control (far off), then 3.1252 at the corrected length: 4.0% over
        w = self.window({"own": 17200, "pi": 1200, "gw": 1000}, tpw={"gw": (3.0, 3.12515)})
        end = w.run()
        self.assertIn("4.0% off the target 24000", end["reason"])
        roles = [(r["arm"], r["role"]) for r in self.provider.requests]
        # two control primings of gw, and no sample's priming (a sample's session ends in -r<round>)
        self.assertEqual([r for r in self.provider.requests if r["role"] == "prime" and "-r" in r["session"]], [])
        self.assertEqual(roles.count(("gw", "prime")), 2)
        self.assertEqual(set(end["outcomes"]), set())          # no sample was planned, none primed
        sizing = [r for r in self.rows if r["kind"] == "sizing" and r["arm"] == "gw"]
        self.assertEqual([round(x["off"], 3) for x in sizing], [0.292, 0.04])

    def test_the_vendor_floor_from_the_baselines(self):
        w = self.window({"own": 17000, "pi": 1200, "gw": 1300})
        end = w.run(smoke=True)
        sizes = [r for r in self.rows if r["kind"] == "sizes"][0]
        self.assertEqual((sizes["vendor_floor"], sizes["real"], sizes["floor_window"], sizes["floor"]),
                         (19000, 24000, False, "real stands for it"))
        self.assertTrue(end["reason"].startswith("smoke"))
        self.rows.clear()
        w = self.window({"own": 9000, "pi": 1200, "gw": 1300})
        w.run(smoke=True)
        sizes = [r for r in self.rows if r["kind"] == "sizes"][0]
        self.assertEqual((sizes["vendor_floor"], sizes["real"], sizes["floor_window"], sizes["floor"]),
                         (11000, 24000, True, 11000))
        # F exactly three quarters of real (Codex CLI's 15,677 with gpt-6.1-terra gives 18,000): no window of its own,
        # real stands for it (the chief's decision of 2026-11-29: only below three quarters)
        self.rows.clear()
        self.window({"own": 15677, "pi": 1200, "gw": 1300}).run(smoke=True)
        sizes = [r for r in self.rows if r["kind"] == "sizes"][0]
        self.assertEqual((sizes["vendor_floor"], sizes["floor_window"], sizes["floor"]), (18000, False, "real stands for it"))
        self.assertEqual(W.sizes_of({"own": 16200}, True)["vendor_floor"], 18000)
        self.assertEqual(W.sizes_of({"own": 16200}, True)["floor_window"], False)
        self.assertEqual(W.sizes_of({"own": 15300}, True)["floor_window"], True)     # F 17,000: below
        # the floor window of a 17k client is refused: real stands for it
        self.rows.clear()
        end = self.window({"own": 17000, "pi": 1200, "gw": 1300}, size="floor").run()
        self.assertIn("no floor window", end["reason"])
        self.assertEqual(sum(1 for r in self.provider.requests if r["role"] != "baseline"), 0)


class LosingClient(StandInClient):
    """A stand-in arm whose priming of rounds 0 and 1 reports two model requests: those rounds never count."""

    def prime(self, sid, words):
        r = super().prime(sid, words)
        if sid.endswith(("-r0", "-r1")):
            r["calls"] = 2
        return r


class TestChiefDecisions(Base):
    """The chief's decisions of 2026-11-29 on P1/P2's open points."""

    def test_fewer_than_11_of_12_counted_rounds_extend_the_window_to_24(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = LosingClient("gw", self.provider, self.clock, 1300)
        end = w.run()
        self.assertEqual(end["reason"], "done")
        ext = [r for r in self.rows if r["kind"] == "extend"]
        self.assertEqual(len(ext), 1)
        self.assertEqual((ext[0]["from"], ext[0]["to"]), (12, 24))
        self.assertEqual(sorted(ext[0]["short"]), sorted(f"gw|real|{a}" for a in w.p["ages_s"]))
        self.assertEqual(end["rounds_planned"], 24)
        self.assertEqual(len(self.samples()), 2 * len(w.p["ages_s"]) * 24)
        for key, c in end["comparisons"].items():
            # 22 of 24 counted (rounds 0 and 1 lost): enough for "same" at the second stage
            self.assertEqual((c["n"], c["planned"], c["result"], c["short_of_counted"]), (22, 24, "same", False), key)

    def test_with_the_meter_s_no_the_window_ends_undecided(self):
        class Tight(W.Meter):
            calls = 0

            def project(self, remaining, t, target=W.REAL_TOKENS):
                # before the controls, then before the first 12 rounds: yes; before the extension: no
                Tight.calls += 1
                self.projection = 9.9
                return None if Tight.calls <= 2 else "meter: the window would bring the week past the owner's 10"
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = LosingClient("gw", self.provider, self.clock, 1300)
        w.meter = Tight("codex-subscription", w.p["limits"], os.path.join(self.tmp, "m.jsonl"), "w2",
                        header=w.p["limits"]["header"])
        end = w.run()
        ext = [r for r in self.rows if r["kind"] == "extend"]
        self.assertIn("past the owner's 10", ext[0]["refused"])
        self.assertEqual(end["rounds_planned"], 12)
        for c in end["comparisons"].values():
            self.assertEqual((c["n"], c["result"], c["short_of_counted"]), (10, "undecided", True))

    def test_window_extend_false_does_not_extend_undecided_comparison(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"), extend=False)
        w.d["gw"] = LosingClient("gw", self.provider, self.clock, 1300)
        end = w.run()
        self.assertEqual(end["reason"], "done")
        start = [r for r in self.rows if r["kind"] == "start"][0]
        self.assertFalse(start["extend"])
        self.assertEqual([r for r in self.rows if r["kind"] == "extend"], [])
        self.assertEqual(end["rounds_planned"], 12)
        self.assertEqual(len(self.samples()), 2 * len(w.p["ages_s"]) * 12)
        for key, c in end["comparisons"].items():
            self.assertEqual((c["n"], c["planned"], c["result"], c["short_of_counted"]), (10, 12, "undecided", True), key)

    def test_cli_no_extend_flag_and_go_wiring(self):
        class _Captured(Exception):
            pass

        lock = os.path.join(self.tmp, "no-round.lock")
        base_argv = ["--route", "anthropic-api", "--model", "claude-opus-5-5", "--lifetime", "5m",
                     "--arms", "pi", "--tvs-lock", lock]
        for idx, (flag, overnight, expect_no_extend, expect_extend) in enumerate((
            ([], False, False, True),
            ([], True, False, False),
            (["--no-extend"], False, True, False),
            (["--no-extend"], True, True, False),
        )):
            with self.subTest(flag=flag, overnight=overnight):
                parsed = {}
                with mock.patch.object(W, "go", side_effect=lambda p, a: parsed.update(pair=p, args=a) or 0):
                    self.assertEqual(W.main([*base_argv, *flag, "--go"]), 0)
                self.assertIs(parsed["args"].no_extend, expect_no_extend)
                pair = {**parsed["pair"], "overnight": overnight}
                seen = {}
                watcher_inst = mock.Mock(reason=None, killed=False)
                watcher_cls = mock.Mock()
                watcher_cls.return_value.start.return_value = watcher_inst

                def fake_window(*a, **kw):
                    seen["extend"] = kw["extend"]
                    raise _Captured()

                g = os.path.join(self.tmp, f"client-{idx}")
                os.makedirs(g, mode=0o700)
                with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": g}), \
                        mock.patch.object(W, "keep_awake"), \
                        mock.patch.object(W, "Watcher", watcher_cls), \
                        mock.patch.object(W, "credential_env", return_value={"GT_KEY": "placeholder"}), \
                        mock.patch.object(W, "PiDriver", return_value=mock.Mock()), \
                        mock.patch.object(W, "Window", side_effect=fake_window):
                    with self.assertRaises(_Captured):
                        W.go(pair, parsed["args"], say=lambda *a: None, clock=VirtualClock())
                self.assertIs(seen["extend"], expect_extend)

        for flag, expected_text in (
            ([], "adds rounds up to the next stage"),
            (["--no-extend"], "automatic extension disabled (--no-extend)"),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(W.main([*base_argv, *flag, "--dry-run"]), 0)
            self.assertIn(expected_text, buf.getvalue())

    def test_the_rule_needs_11_of_12(self):
        import parity_rule as R
        self.assertEqual([R.min_counted(n) for n in (12, 24, 48)], [11, 22, 44])
        rounds = [{"ref": True, "arm": True, "day": "d"}] * 11 + [{"ref": None, "arm": True, "day": "d"}]
        self.assertEqual(R.compare(rounds)["result"], "same")
        rounds = [{"ref": True, "arm": True, "day": "d"}] * 10 + [{"ref": None, "arm": True, "day": "d"}] * 2
        c = R.compare(rounds)
        self.assertEqual((c["result"], c["short_of_counted"], c["next_stage"]), ("undecided", True, 24))
        rounds = [{"ref": True, "arm": True, "day": "d"}] * 21 + [{"ref": None, "arm": True, "day": "d"}] * 3
        self.assertEqual(R.compare(rounds)["result"], "undecided")       # 21 of 24: short of 22

    def test_the_codex_small_rows_once_in_sol_s_window_and_the_meter_in_the_dry_run(self):
        sol = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol")
        terra = W.pair_plan(PLAN, "codex-subscription", "gpt-6.1-terra")
        self.assertIsNone(W.small_allowed(sol))
        self.assertIn("only gpt-6.2-sol", W.small_allowed(terra))
        m = W.Meter("codex-subscription", sol["limits"], os.path.join(self.tmp, "ledger.jsonl"), "w1", model="gpt-6.2-sol")
        self.assertIsNone(W.small_allowed(sol, m))
        m.close(self.clock.time(), primed=True, small=True)
        self.assertIn("measured once already", W.small_allowed(sol, m))
        # the claude plan names no small_models: its first window may carry them
        self.assertIsNone(W.small_allowed(W.pair_plan(PLAN, "claude-subscription", "claude-opus-5-5", "1h")))
        # the window's projected points: 4 arms, 2 ages (5 and 30 minutes), 12 rounds at 24k, and the small rows priced
        # by their size; the Codex plan's one session arm fits every round under the cap of open sessions
        self.assertEqual(W.points_estimate(sol), round((3 * 4 + 4 * 2 * 12 * 2) * 0.018, 2))
        self.assertEqual(W.points_estimate(sol), 3.67)
        self.assertGreater(W.points_estimate(sol, small=True), W.points_estimate(sol))
        self.assertIsNone(W.points_estimate(W.pair_plan(PLAN, "devin", "swe-2-1")))
        for model, want in (("gpt-6.2-sol", "points of the weekly meter projected"),
                            ("gpt-6.1-terra", "small rows: refused: no small rows for gpt-6.1-terra")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                W.main(["--route", "codex-subscription", "--model", model, "--dry-run", "--small",
                        "--extension", pi_extension(self), "--cache-keeper", pi_extension(self, "pi-cache-keeper")])
            self.assertIn(want, out.getvalue())


class NamelessClient(StandInClient):
    """A gateway arm whose answers name no account (the session arm over the WebSocket in the first real window)."""

    def _post(self, sid, role, text, tpw=None):
        r = super()._post(sid, role, text, tpw)
        if "-c-" not in sid:
            r["account"] = None
        return r


class LostAt1800(StandInClient):
    """A stand-in arm whose 30-minute samples never count, and whose 5-minute ones of rounds 0 and 1 do not either."""

    def prime(self, sid, words):
        r = super().prime(sid, words)
        if "-1800s-" in sid or sid.endswith(("-300s-r0", "-300s-r1")):
            r["calls"] = 2
        return r


class TestFirstRealWindow(Base):
    """What the first real window (2026-11-29) showed, in the runner."""

    def test_an_arm_that_counts_nothing_stops_the_extension_and_is_reported_broken(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300})
        w.d["pi"] = LosingClient("pi", self.provider, self.clock, 1200)      # short of counted rounds: would extend
        w.d["gw"] = NamelessClient("gw", self.provider, self.clock, 1300)    # counts nothing
        end = w.run()
        self.assertEqual(end["reason"], "done")
        ext = [r for r in self.rows if r["kind"] == "extend"]
        self.assertEqual(len(ext), 1)
        self.assertEqual(ext[0]["broken"], ["gw"])
        self.assertIn("no counted sample in gw", ext[0]["refused"])
        self.assertNotIn("to", ext[0])
        self.assertEqual(end["rounds_planned"], 12)
        self.assertEqual(len(self.samples()), 3 * 2 * 12)
        self.assertEqual(end["broken"]["gw"]["samples"], 24)
        self.assertIn("no account named on the answer", end["broken"]["gw"]["why"])
        for age in w.p["ages_s"]:
            self.assertEqual(end["comparisons"][f"gw|real|{age}"]["n"], 0)
            self.assertEqual(end["comparisons"][f"pi|real|{age}"]["n"], 10)

    def test_only_comparisons_with_counted_rounds_extend_the_window(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = LostAt1800("gw", self.provider, self.clock, 1300)
        end = w.run()
        ext = [r for r in self.rows if r["kind"] == "extend"]
        # gw counts at 5 minutes (10 of 12: short) and nothing at 30 minutes: only the 5-minute comparison asks
        self.assertEqual((ext[0]["from"], ext[0]["to"], ext[0]["short"]), (12, 24, ["gw|real|300"]))
        self.assertIsNone(end["broken"])
        self.assertEqual(end["comparisons"]["gw|real|300"]["n"], 22)
        self.assertEqual(end["comparisons"]["gw|real|1800"]["n"], 0)

    def test_answers_named_by_the_gateway_s_log_count(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = NamelessClient("gw", self.provider, self.clock, 1300)
        reads = []

        def from_log():
            # the gateway's record: every gw priming and check named, as its request log names them
            reads.append(1)
            return [{"sample": sid, "role": role, "account": "sha12:0123456789ab"}
                    for sid, info in w.sent.items() if info["arm"] == "gw" for role in ("prime", "check")]
        w.accounts_from = from_log
        end = w.run()
        self.assertEqual(end["outcomes"], {"counted": 2 * 2 * 12})
        self.assertIsNone(end["broken"])
        self.assertEqual([r for r in self.rows if r["kind"] == "extend"], [])
        self.assertGreaterEqual(len(reads), 1)
        gw = [x for x in self.samples() if x["arm"] == "gw"]
        self.assertTrue(all(x["account_from"] == "the gateway's log" for x in gw))
        self.assertEqual([r for r in self.rows if r["kind"] == "accounts"][0]["named_from_the_gateway_log"], 24)

    def test_a_check_the_log_names_by_another_account_does_not_count(self):
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300}, arms=("own", "gw"))
        w.d["gw"] = NamelessClient("gw", self.provider, self.clock, 1300)
        w.accounts_from = lambda: [{"sample": sid, "role": role, "account": "sha12:" + ("a" if role == "prime" else "b") * 12}
                                   for sid, info in w.sent.items() if info["arm"] == "gw" for role in ("prime", "check")]
        end = w.run()
        gw = [x for x in self.samples() if x["arm"] == "gw"]
        self.assertTrue(all(x["outcome"] == "not counted" for x in gw))
        self.assertTrue(all("prime and check answered by different accounts" in x["not_counted_because"] for x in gw))
        self.assertIn("gw", end["broken"])

    def test_the_meter_s_last_reading_follows_each_answer(self):
        self.provider.meter = 43.0

        def jump(n, body):
            if n == 40:
                self.provider.meter = 45.0
        self.provider.on_request = jump
        w = self.window({"own": 17200, "pi": 1200, "gw": 1300})
        end = w.run()
        rows = self.rows
        # the first answer that reads 45 (the 41st request) is followed at once by a row with the reading
        i = next(k for k, r in enumerate(rows) if r["kind"] == "request"
                 and float((r.get("limit_headers") or {}).get("x-codex-primary-used-percent", 0)) >= 45)
        self.assertEqual(rows[i + 1]["kind"], "meter-reading")
        self.assertAlmostEqual(rows[i + 1]["reading_last"], 45.0, places=2)
        self.assertEqual(rows[i + 1]["reading_first"], 43.001)
        # every projection after it shows it too, and the window's end has the last one
        for r in rows[i:]:
            if r["kind"] == "meter":
                self.assertGreaterEqual(r["reading_last"], 45.0)
        last = [r for r in rows if r["kind"] == "meter-reading"][-1]["reading_last"]
        self.assertEqual(end["meter"]["reading_last"], last)
        self.assertAlmostEqual(last, self.provider.meter, places=3)


class TestGuards(unittest.TestCase):
    def test_ports_8317_and_8787_are_refused(self):
        for port in (8317, 8787):
            with self.assertRaises(SystemExit) as e:
                W.check_port(port)
            self.assertIn("refused", str(e.exception))
            tmp = tempfile.mkdtemp(prefix="gt-parity-test-")
            try:
                with self.assertRaises(SystemExit):
                    W.Gateway(tmp, port)
                self.assertEqual(os.listdir(tmp), [])          # nothing written for it
            finally:
                shutil.rmtree(tmp)
            with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
                W.main(["--route", "codex-subscription", "--model", "gpt-6.2-sol", "--dry-run", "--port", str(port)])
        # a free port is never one of them, even when the range would hold it (no bind is tried on it)
        old = W.PORT_RANGE
        try:
            W.PORT_RANGE = (8317, 8317)
            with self.assertRaises(SystemExit):
                W.free_port()
            W.PORT_RANGE = (8787, 8787)
            with self.assertRaises(SystemExit):
                W.free_port()
        finally:
            W.PORT_RANGE = old

    def test_the_settings_copier_takes_the_named_keys_only(self):
        planted = ["SECRET-ACCESS-1", "SECRET-UPSTREAM-KEY-2", "SECRET-OAUTH-3", "SECRET-MGMT-4", "SECRET-SERVER-5",
                   "SECRET-PROXY-6", "SECRET-ROUTING-7", "SECRET-COMMENT-8", "SECRET-MULTIMEDIA-9", "SECRET-CLIENT-10"]
        conf = f"""config-version: 8
server:
  host: "0.0.0.0"
  port: 8317
  github-token: "{planted[4]}"
management:
  secret-key: "{planted[3]}"
access:
  api-keys:
    - "{planted[0]}"
routing:
  strategy: "fill-first" # {planted[6]}
  session-affinity: true
  session-affinity-ttl: "2h"
  retry:
    token: "{planted[6]}"
requests:
  proxy-url: "socks5://user:{planted[5]}@10.0.0.1:1080"
  # a comment that names {planted[7]}
  payload:
    default:
      - models:
          - name: "gpt-*"
        params:
          "reasoning.effort": "low"   # {planted[7]}
client:
  codex:
    enable-apply-patch: true
  muse:
    key: "{planted[9]}"
upstream:
  codex:
    upstream-request-compression: true
  claude:
    model-level-cooling: true
  xai:
    api-key: "{planted[1]}"
multimedia:
  disable-image-generation: true
  video-result-auth-cache-ttl: "{planted[8]}"
oauth:
  auth-dir: "{planted[2]}"
api-keys:
  claude:
    - keys:
        - api-key: "{planted[1]}"
"""
        text, names, digest = W.copy_request_settings(conf)
        for s in planted:
            self.assertNotIn(s, text)
        self.assertEqual(sorted(names), sorted(["requests.payload", "upstream.codex", "upstream.claude", "client.codex",
                                                "multimedia.disable-image-generation", "routing.session-affinity",
                                                "routing.session-affinity-ttl"]))
        for want in ('"reasoning.effort": "low"', "upstream-request-compression: true", "model-level-cooling: true",
                     "enable-apply-patch: true", "disable-image-generation: true", "session-affinity: true",
                     'session-affinity-ttl: "2h"'):
            self.assertIn(want, text)
        self.assertEqual(len(digest), 12)
        # what the scratch gateway is given: its own configuration with the copied keys, none of the planted secrets
        tmp = tempfile.mkdtemp(prefix="gt-parity-test-")
        try:
            def popen(argv, **kw):  # a stand-in for provimux: a harmless process in its own group
                return subprocess.Popen(["sleep", "30"], start_new_session=True, stdout=kw.get("stdout"),
                                        stderr=subprocess.STDOUT)
            g = W.Gateway(tmp, 18555, text, popen=popen, ready=lambda: True).up()
            written = open(os.path.join(tmp, "pmx", "config.yaml")).read()
            for s in planted:
                self.assertNotIn(s, written)
            self.assertIn("disable-image-generation: true", written)
            self.assertIn("port: 18555", written)
            self.assertEqual(os.stat(os.path.join(tmp, "pmx", "config.yaml")).st_mode & 0o777, 0o600)
            g.down()
            self.assertFalse(os.path.exists(os.path.join(tmp, "pmx", "config.yaml")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "pmx", "client.key")))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        # a credential key inside a copied block is refused, not copied
        with self.assertRaises(SystemExit):
            W.copy_request_settings('requests:\n  payload:\n    override:\n      - api-key: "x"\n')

    def test_dry_run_sends_nothing(self):
        clock = VirtualClock()
        provider = StandInProvider(clock)
        g = tempfile.mkdtemp(prefix="gt-parity-test-")
        saved = {k: getattr(W, k) for k in ("OwnDriver", "PiDriver", "Gateway", "NightLock", "Meter")}
        saved_sub = (W.subprocess.Popen, W.subprocess.run)

        def refuse(*a, **k):
            raise AssertionError("a dry run started something")
        before = os.environ.get("GROUNDTRUTH_CLIENT_HOME")
        try:
            os.environ["GROUNDTRUTH_CLIENT_HOME"] = g
            for k in saved:
                setattr(W, k, refuse)
            W.subprocess.Popen = W.subprocess.run = refuse
            ext = pi_extension(self)
            keeper = pi_extension(self, "pi-cache-keeper")
            for route, r in PLAN["routes"].items():
                for model in r["models"]:
                    for lt in r["lifetimes"]:
                        out = io.StringIO()
                        with contextlib.redirect_stdout(out):
                            code = W.main(["--route", route, "--model", model, "--lifetime", lt, "--dry-run",
                                           "--small", "--extension", ext, "--cache-keeper", keeper])
                        self.assertEqual(code, 0)
                        self.assertIn("nothing is sent", out.getvalue())
            self.assertEqual(provider.requests, [])
            self.assertEqual(os.listdir(g), [])                # no folder, no lock, no ledger
        finally:
            for k, v in saved.items():
                setattr(W, k, v)
            W.subprocess.Popen, W.subprocess.run = saved_sub
            if before is None:
                os.environ.pop("GROUNDTRUTH_CLIENT_HOME", None)
            else:
                os.environ["GROUNDTRUTH_CLIENT_HOME"] = before
            provider.close()
            shutil.rmtree(g, ignore_errors=True)



class Sizing(Base):
    """A priming is sized by its own request. 2026-12-03, Spark 12:02: the session arm's corrected priming was 35,013
    tokens, then the model answered it with a tool call and Pi sent a second request (36,646 in): the window read the
    last request's input, 4.7% off, and stopped."""

    def test_a_priming_of_two_requests_is_primed_again_not_a_stop(self):
        class ToolCall(StandInClient):   # gw's first corrected priming takes two requests
            def prime(self, sid, words):
                out = super().prime(sid, words)
                if self.primes == 2:
                    first = out["usage"]["input"] + 200
                    out = dict(out, calls=2, first_input=first, usage=dict(out["usage"], input=first + 1600))
                return out
        b = {"own": 17200, "pi": 1200, "gw": 1300}
        drivers = {a: StandInClient(a, self.provider, self.clock, b[a]) for a in ("own", "pi")}
        drivers["gw"] = ToolCall("gw", self.provider, self.clock, b["gw"], (2.44,))
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=["own", "pi", "gw"])
        end = W.Window(pair, drivers, self.rows.append, clock=self.clock, rounds=2, say=lambda *a: None).run()
        self.assertEqual(end["reason"], "done")
        sizing = [r for r in self.rows if r["kind"] == "sizing" and r["arm"] == "gw"]
        self.assertEqual([x.get("calls") for x in sizing], [None, 2, None])
        self.assertEqual(sizing[1]["last_request_tokens"] - sizing[1]["priming_tokens"], 1600)
        self.assertEqual(sizing[1]["tokens_per_word"], sizing[0]["tokens_per_word"])
        self.assertEqual(sizing[2]["words"], sizing[1]["words"])
        self.assertLessEqual(sizing[2]["off"], 0.03)
        self.assertTrue(end["observable"]["gw"])

    def test_the_first_guess_is_the_tokens_per_word_a_pi_arm_measured(self):
        b = {"own": 17200, "pi": 1200, "gw": 1300}
        tpw = {"pi": (2.44,), "gw": (2.44,)}   # Muse's tokenizer: 2.3 puts the first control ~6% over
        drivers = {a: StandInClient(a, self.provider, self.clock, b[a], tpw.get(a, (2.3,))) for a in b}
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=["own", "pi", "gw"])
        W.Window(pair, drivers, self.rows.append, clock=self.clock, rounds=1, say=lambda *a: None).run()
        sizing = {r["arm"]: [] for r in self.rows if r["kind"] == "sizing"}
        for r in self.rows:
            if r["kind"] == "sizing":
                sizing[r["arm"]].append(r)
        self.assertEqual(len(sizing["pi"]), 2)     # 2.3 first: ~6% over, primed again
        self.assertEqual(len(sizing["gw"]), 1)     # pi's 2.44 first: in size at once
        self.assertLessEqual(sizing["gw"][0]["off"], 0.03)



class Overnight(Base):
    """An overnight window (the Muse 24-hour runs, 2026-12-03): one process from Friday's primings to Saturday's checks,
    nothing sent from 20:30 to 08:00."""

    def pair(self, ages):
        pair = W.pair_plan(PLAN, "codex-subscription", "gpt-6.2-sol", arms=["gw"], reference="gw")
        return dict(pair, ages_s=ages, overnight=True, reference="gw")

    def test_checks_on_the_next_morning_are_sent_and_none_in_the_night(self):
        import datetime as dt
        self.clock.t = dt.datetime(2026, 12, 4, 8, 0, tzinfo=W.TZ).timestamp()
        self.provider.ttl = 10 ** 6
        end_by = W.day_end(dt.datetime(2026, 12, 5, 12, 0, tzinfo=W.TZ).timestamp())
        drivers = {"gw": StandInClient("gw", self.provider, self.clock, 1300)}
        w = W.Window(self.pair([3600, 86400]), drivers, self.rows.append, clock=self.clock, rounds=2, extend=False,
                     end_by=end_by, say=lambda *a: None)
        end = w.run()
        self.assertEqual(end["reason"], "done")
        sent = [r for r in self.rows if r["kind"] == "request"]
        for r in sent:
            t = dt.datetime.fromisoformat(r["t"]).astimezone(W.TZ)
            self.assertTrue((8, 0) <= (t.hour, t.minute) < (20, 30), r["t"])
        self.assertEqual({dt.datetime.fromisoformat(r["t"]).astimezone(W.TZ).day for r in sent if r["role"] == "check"},
                         {4, 5})

    def test_a_check_due_in_the_night_stops_the_window_unsent(self):
        import datetime as dt
        self.clock.t = dt.datetime(2026, 12, 4, 19, 0, tzinfo=W.TZ).timestamp()
        drivers = {"gw": StandInClient("gw", self.provider, self.clock, 1300)}
        w = W.Window(self.pair([7200]), drivers, self.rows.append, clock=self.clock, rounds=1, extend=False,
                     end_by=W.day_end(dt.datetime(2026, 12, 5, 12, 0, tzinfo=W.TZ).timestamp()), say=lambda *a: None)
        end = w.run()
        self.assertIn("outside the day's hours", end["reason"])
        checks = [r for r in self.rows if r["kind"] == "request" and r["role"] == "check"]
        self.assertEqual(checks, [])


if __name__ == "__main__":
    unittest.main()
