"""harness/parity.py --max-requests: the hard ceiling on a window's provider requests, calibration included.

A one-arm Pi window of 3 rounds at 4 ages is 27 requests by the plan (a baseline, one control's priming and re-send,
3 rounds of 4 samples). A model whose tokens per word is 2.44 puts the first control, primed at the 2.3 first guess,
about 6% over its size: the window primes a second control and sends 28. These tests replay that shape on stand-in
drivers that count every request they are handed: no network, no child process, no Pi, no login or key read; time is
a stand-in clock (or W.Clock with ages of a fraction of a second)."""
import argparse
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "harness"), HERE]
import parity as W  # noqa: E402
from standin_tools import write_pi_extension  # noqa: E402
import mac_rule  # noqa: E402
from test_parity import VirtualClock  # noqa: E402

WIDE_TPW = 2.44     # the model's tokens per word: the 2.3 first guess puts the first control ~6% over its size
LADDER_AGES = (300, 1200, 1800, 1950)


def setUpModule():
    mac_rule.allow()


def tearDownModule():
    mac_rule.restore()


def pi_pair(ages_s=None):
    """The OpenAI key's Pi direct arm alone; `ages_s` instead of the plan's three."""
    pair = W.pair_plan(W.load_plan(), "openai-api", "gpt-6.2-sol", arms=["pi"])
    if ages_s:
        pair["ages_s"] = list(ages_s)
    return pair


class CountingPi(W.Driver):
    """Pi direct as the window sees it, every request it is handed counted (`sent`): its tokens per word `tpw`, and
    the controls whose session ends in one of `cold` answered from no cache."""

    def __init__(self, tpw=2.3, cold=(), arm="pi"):
        self.arm, self.client = arm, "pi"
        self.tpw, self.cold = tpw, tuple(cold)
        self.sent = []          # (role, session id), in the order sent
        self._lock = threading.Lock()

    def res(self, role, sid, tokens, read):
        with self._lock:
            self.sent.append((role, sid))
        return {"ok": True, "calls": 1, "usage": {"input": tokens, "cache_read": read, "cache_write": 0},
                "model_ok": True, "transport_ok": True, "response_statuses": [200], "efforts": ["low"],
                "account": "login"}

    def baseline(self, sid, timeout=None):
        return self.res("baseline", sid, 1000, 0)

    def prime(self, sid, words, timeout=None):
        return self.res("prime", sid, 1000 + round(self.tpw * words), 0)

    def check(self, sid, primed, timeout=None):
        inp = primed["usage"]["input"]
        return self.res("check", sid, inp, 0 if sid.endswith(self.cold) else inp - 2054)


def sample_pairs(sent):
    """The round samples primed, and those checked."""
    primed = {s for role, s in sent if role == "prime" and "-real-" in s}
    checked = {s for role, s in sent if role == "check" and "-real-" in s}
    return primed, checked


def ledger_requests(path):
    """The requests the meter's ledger booked (its `request` rows)."""
    with open(path) as f:
        return sum(r["requests"] for r in map(json.loads, f) if r.get("kind") == "request")


class Ladder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-cap-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ledger = os.path.join(self.tmp, "meter.jsonl")

    def ladder(self, max_requests=None, tpw=2.3, cold=(), smoke=False):
        """The 27-request ladder (one Pi arm, 3 rounds of 4 ages, never extended) with the meter's ledger."""
        pair = pi_pair(LADDER_AGES)
        self.meter = W.Meter(pair["route"], pair["limits"], self.ledger, "w", model=pair["model"])
        self.pi = CountingPi(tpw, cold)
        self.rows = []
        w = W.Window(pair, {"pi": self.pi}, self.rows.append, clock=VirtualClock(), rounds=3, meter=self.meter,
                     say=lambda *a: None, extend=False, tag="cap", max_requests=max_requests)
        return w.run(smoke=smoke)

    def ledger_requests(self):
        return ledger_requests(self.ledger)

    def next_case(self):
        os.remove(self.ledger)   # the next case starts the ledger again


class TheLadder(Ladder):
    def test_the_plan_counts_27(self):
        self.assertEqual(W.requests_estimate(pi_pair(LADDER_AGES), 3), 27)

    def test_without_a_cap_the_calibration_bump_sends_28(self):
        end = self.ladder(tpw=WIDE_TPW)
        self.assertEqual(end["reason"], "done")
        self.assertEqual(len(self.pi.sent), 28)       # the plan's 27, and the control primed again
        sizing = [r for r in self.rows if r["kind"] == "sizing"]
        self.assertEqual([r["control"] for r in sizing], [1, 2])
        self.assertGreater(sizing[0]["off"], W.SIZE_TOLERANCE)
        self.assertNotIn("request_cap", end)           # no flag, no new key in the end line

    def test_a_cap_of_27_holds_the_ladder_and_checks_every_priming(self):
        end = self.ladder(27, tpw=WIDE_TPW)
        self.assertEqual(len(self.pi.sent), 26)       # 4 before the rounds, then 11 samples: no room for a 12th pair
        self.assertTrue(end["stopped"])
        self.assertTrue(end["reason"].startswith("request cap (--max-requests 27): "), end["reason"])
        self.assertTrue(end["reason"].endswith(", 1 free; a priming needs 2 (its own and its check's)"), end["reason"])
        self.assertEqual(end["request_cap"], {"max_requests": 27, "requests_sent": 26, "requests_refused_by_cap": 1})
        self.assertEqual(end["outcomes"], {"counted": 11, "not primed": 1})
        primed, checked = sample_pairs(self.pi.sent)
        self.assertEqual(primed, checked)              # no priming left without its check
        self.assertEqual(len(primed), 11)
        self.assertEqual(self.ledger_requests(), 26)   # nothing booked on the ledger for the refused one
        self.assertEqual(sum(1 for r in self.rows if r["kind"] == "request"), 26)

    def test_two_or_three_extra_control_requests_still_stop_at_or_below_27(self):
        for name, tpw, cold, before, sent in (
                ("a cold first control: a second control pair", 2.3, ("-c-1",), 5, 27),
                ("off, then cold: three primings and two re-sends", WIDE_TPW, ("-c-2",), 6, 26)):
            with self.subTest(name):
                end = self.ladder(27, tpw=tpw, cold=cold)
                pre = [x for x in self.pi.sent if "-real-" not in x[1]]
                self.assertEqual(len(pre), before)
                self.assertEqual(len(self.pi.sent), sent)
                self.assertLessEqual(len(self.pi.sent), 27)
                self.assertEqual(end["request_cap"]["requests_sent"], sent)
                self.assertTrue(end["stopped"])
                self.assertIn("request cap (--max-requests 27)", end["reason"])
                primed, checked = sample_pairs(self.pi.sent)
                self.assertEqual(primed, checked)
                self.assertEqual(end["outcomes"].get("not primed"), 12 - len(primed))
                self.next_case()

    def test_a_ladder_inside_its_cap_runs_whole(self):
        for cap in (27, 100):
            with self.subTest(cap=cap):
                end = self.ladder(cap)
                self.assertEqual((end["reason"], end["stopped"]), ("done", False))
                self.assertEqual(end["outcomes"], {"counted": 12})
                self.assertEqual(len(self.pi.sent), 27)
                self.assertEqual(end["request_cap"], {"max_requests": cap, "requests_sent": 27,
                                                      "requests_refused_by_cap": 0})
                self.next_case()

    def test_the_end_line_replays(self):
        """A capped window's raw rows read back as any stopped window's: replay_window takes them as they are."""
        self.ladder(27, tpw=WIDE_TPW)
        raw = os.path.join(self.tmp, "raw.jsonl")
        with open(raw, "w") as f:
            for r in self.rows:
                f.write(json.dumps(r) + "\n")
        w, before = W.replay_window(raw)
        end = next(r for r in self.rows if r["kind"] == "end")
        self.assertEqual(before, {"pi": end["outcomes"]})
        self.assertEqual({sid: r["outcome"] for sid, r in w.samples.items()},
                         {r["sample"]: r["outcome"] for r in self.rows if r["kind"] == "sample"})
        self.assertEqual(w.comparisons(), end["comparisons"])


class Calibration(Ladder):
    """A cap that runs out inside the baseline and the controls stops them before it is passed."""

    def test_the_cap_stops_calibration_before_it_is_passed(self):
        for cap, tpw, roles in (
                (1, 2.3, ["baseline"]),                                   # c-1 needs 2, 0 free
                (2, 2.3, ["baseline"]),                                   # c-1 needs 2, 1 free: never primed
                (3, WIDE_TPW, ["baseline", "prime"]),                     # c-1 off its size; c-2 needs 2, 1 free
                (4, WIDE_TPW, ["baseline", "prime", "prime", "check"])):  # c-2 and its control; no sample fits
            with self.subTest(cap=cap):
                end = self.ladder(cap, tpw=tpw)
                self.assertEqual([r for r, _ in self.pi.sent], roles)
                self.assertLessEqual(len(self.pi.sent), cap)
                self.assertTrue(end["stopped"])
                self.assertIn("request cap", end["reason"])
                self.assertEqual(end["request_cap"]["requests_sent"], len(roles))
                self.assertEqual(end["request_cap"]["requests_refused_by_cap"], 1)
                self.assertEqual(self.ledger_requests(), len(roles))
                self.assertEqual(sample_pairs(self.pi.sent), (set(), set()))
                self.assertEqual(set(end["outcomes"]), {"not primed"} if end["samples"] else set())
                self.next_case()

    def test_the_smoke_sends_its_baseline_under_the_cap(self):
        end = self.ladder(1, smoke=True)
        self.assertEqual([r for r, _ in self.pi.sent], ["baseline"])
        self.assertEqual((end["reason"], end["stopped"]), ("smoke: baselines and sizes only", False))
        self.assertEqual(end["request_cap"], {"max_requests": 1, "requests_sent": 1, "requests_refused_by_cap": 0})


class FailedPriming(unittest.TestCase):
    def test_a_round_priming_that_fails_gives_its_check_s_slot_back(self):
        class OneFails(CountingPi):
            def prime(self, sid, words, timeout=None):
                if not sid.endswith("-1950s-r0"):
                    return super().prime(sid, words)
                self.sent.append(("prime", sid))
                return {"ok": False, "calls": 1, "usage": None, "model_ok": False, "transport_ok": True,
                        "response_statuses": [500], "error_kind": "http"}
        pi = OneFails()
        # 3 before the rounds, the failed priming, then 2 samples: 8, with the failed one's check slot given back
        end = W.Window(pi_pair(), {"pi": pi}, lambda r: None, clock=VirtualClock(), rounds=1, say=lambda *a: None,
                       extend=False, max_requests=8).run()
        self.assertEqual((end["reason"], end["stopped"]), ("done", False))
        self.assertEqual(end["outcomes"], {"counted": 2, "not counted": 1})
        self.assertEqual(end["request_cap"], {"max_requests": 8, "requests_sent": 8, "requests_refused_by_cap": 0})


class Racing(unittest.TestCase):
    """The count is one, under one lock: neither the check workers nor any number of threads pass it together."""

    def test_check_workers_cannot_race_past_the_cap(self):
        import test_parity_concurrent as TC

        class SlowChecks(CountingPi):
            """Each check held open 50 ms, so that due checks overlap; the most in flight at once counted."""
            lock, in_flight, most = threading.Lock(), 0, 0

            def check(self, sid, primed, timeout=None):
                with SlowChecks.lock:
                    SlowChecks.in_flight += 1
                    SlowChecks.most = max(SlowChecks.most, SlowChecks.in_flight)
                threading.Event().wait(0.05)
                with SlowChecks.lock:
                    SlowChecks.in_flight -= 1
                return super().check(sid, primed)

        pair = TC.make_pair(arms=("own", "pi", "gw"), ages_s=(0.05,))
        drivers = {a: SlowChecks(arm=a) for a in pair["arms"]}
        w = W.Window(pair, drivers, lambda r: None, clock=W.Clock(), rounds=4, round_gap=0, control_age=0,
                     tag="race", say=lambda *a: None, extend=False, max_requests=15)
        w.baseline = {a: 1000 for a in pair["arms"]}
        w.tpw = {a: 2.3 for a in pair["arms"]}
        w.observable = {a: True for a in pair["arms"]}
        w.sizes = {"target": 32000, "real": 32000}
        with self.assertRaises(W.Stop) as stop:
            w.run_plan(w.plan_rounds(), 0)
        sent = [x for d in drivers.values() for x in d.sent]
        self.assertEqual(len(sent), 14)                # 7 samples of 12: an 8th pair needs 2, 1 free
        self.assertTrue(str(stop.exception).startswith("request cap (--max-requests 15): "), str(stop.exception))
        self.assertIn(", 1 free; a priming needs 2", str(stop.exception))
        self.assertEqual(w.cap.record(), {"max_requests": 15, "requests_sent": 14, "requests_refused_by_cap": 1})
        primed, checked = sample_pairs(sent)
        self.assertEqual((len(primed), primed), (7, checked))
        self.assertGreaterEqual(SlowChecks.most, 2, "the checks did not overlap: the race was not exercised")

    def test_the_dispatch_gate_holds_under_racing_threads(self):
        pi = CountingPi()
        w = W.Window(pi_pair(), {"pi": pi}, lambda r: None, clock=VirtualClock(), say=lambda *a: None, extend=False,
                     max_requests=10)
        start = threading.Barrier(40)

        def send(i):
            start.wait()
            with contextlib.suppress(W.Stop):   # the first refusal stops the window: every later call raises
                w.call("pi", "baseline", f"s{i}", lambda: pi.baseline(f"s{i}"))
        threads = [threading.Thread(target=send, args=(i,)) for i in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(len(pi.sent), 10)
        self.assertEqual(w.cap.sent, 10)
        self.assertIn("request cap (--max-requests 10)", str(w._stop_exc))

    def test_the_last_gate_alone_never_counts_past_the_cap(self):
        class Yielding(set):
            """A check's slot let go slowly: between the gate's comparison and its count, the other threads run."""
            def discard(self, x):
                threading.Event().wait(0.002)
                super().discard(x)
        cap = W.RequestCap(10)
        cap.held = Yielding()
        start = threading.Barrier(64)
        taken = []

        def take(i):
            start.wait()
            with contextlib.suppress(W.Stop):
                cap.take("check", f"s{i}")
                taken.append(i)
        threads = [threading.Thread(target=take, args=(i,)) for i in range(64)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual((len(taken), cap.sent, cap.refused), (10, 10, 54))

    def test_a_check_spends_its_priming_s_slot(self):
        cap = W.RequestCap(3)
        self.assertIsNone(cap.refusal("prime", "a"))
        cap.take("prime", "a")                         # 1 sent, 1 held for a's check: 1 free
        self.assertIn("a priming needs 2", cap.refusal("prime", "b"))
        self.assertIsNone(cap.refusal("check", "a"))
        cap.take("check", "a")                         # a's own slot
        self.assertIsNone(cap.refusal("baseline", "c"))
        cap.take("baseline", "c")
        self.assertIn("a check needs 1", cap.refusal("check", "d"))
        with self.assertRaises(W.Stop):
            cap.take("check", "d")                     # the last gate, even past a skipped refusal
        self.assertEqual(cap.record(), {"max_requests": 3, "requests_sent": 3, "requests_refused_by_cap": 3})


class OnePiCallATurn(unittest.TestCase):
    """GT_MAX_CALLS on Pi direct: the recorder ends Pi before a second provider request of one turn leaves (exit
    PI_BLOCKED_EXIT, a `blocked` row), and the turn stops the window. Pi is a stand-in subprocess result here."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-cap-pi-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def turn(self, max_calls, code, rows):
        drv = W.PiDriver("pi", "openai-api", "gpt-6.2-sol", "low", self.tmp, {"GT_KEY": "planted-" + "key-0123456789"},
                         max_calls=max_calls)
        seen = {}

        def pi(argv, env=None, **kw):
            seen.update(env)
            with open(env["GT_RECORD"], "w") as f:
                for r in rows:
                    f.write(json.dumps(r) + "\n")
            return mock.Mock(returncode=code, stdout="", stderr="")
        with mock.patch.object(W.ports, "sandboxed", side_effect=lambda argv, *a: argv), \
                mock.patch.object(W.subprocess, "run", side_effect=pi):
            return drv._run("gt-cap-pi-real-300s-r0", "prime", "hi"), seen

    ANSWERED = [{"ev": "request"}, {"ev": "response", "status": 200},
                {"ev": "answer", "model": "gpt-6.2-sol", "usage": {"input_tokens": 24000, "output_tokens": 2}}]

    def test_a_second_request_is_blocked_and_stops_the_window(self):
        out, env = self.turn(1, W.PI_BLOCKED_EXIT, self.ANSWERED + [{"ev": "blocked", "call": 2, "max_calls": 1}])
        self.assertEqual(env["GT_MAX_CALLS"], "1")
        self.assertFalse(out["ok"])
        self.assertIsNone(out["usage"])               # the turn is not an answer, even with its first one answered
        self.assertEqual((out["calls"], out["blocked_calls"]), (1, 1))
        self.assertIn("Pi blocked a provider request", out["stop"])

    def test_an_exit_75_with_no_rows_counts_the_allowed_call_unconfirmed(self):
        # the recorder's append failed (block() still ends Pi): the allowed call counted, the count marked unconfirmed
        out, _ = self.turn(1, W.PI_BLOCKED_EXIT, [])
        self.assertFalse(out["ok"])
        self.assertEqual((out["calls"], out["calls_unconfirmed"], out["blocked_calls"]), (1, True, 1))
        self.assertIn("Pi blocked a provider request", out["stop"])

    def test_without_a_cap_nothing_is_blocked(self):
        out, env = self.turn(None, 0, self.ANSWERED)
        self.assertNotIn("GT_MAX_CALLS", env)
        self.assertNotIn("blocked_calls", out)
        self.assertNotIn("stop", out)
        # Pi's own exit 75 is no blocked request when no cap was asked
        out, _ = self.turn(None, W.PI_BLOCKED_EXIT, self.ANSWERED)
        self.assertNotIn("blocked_calls", out)

    def test_the_exit_code_is_the_recorder_s(self):
        with open(os.path.join(ROOT, "harness", "parity_recorder.ts")) as f:
            exit_code = re.search(r"export const BLOCKED_EXIT = (\d+);", f.read())
        self.assertEqual(int(exit_code.group(1)), W.PI_BLOCKED_EXIT)


class GoAndDryRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-parity-cap-go-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.g = os.path.join(self.tmp, "g")
        os.makedirs(self.g, mode=0o700)
        keys = os.path.join(self.g, "keys.env")
        with open(keys, "w") as f:
            f.write("OPENAI_API_KEY=" + "planted-" + "openai-key-0123456789\n")
        os.chmod(keys, 0o600)
        for name in ("pi-provimux", "pi-cache-keeper"):
            write_pi_extension(os.path.join(self.tmp, name), name)

    def args(self, **over):
        a = dict(tvs_lock=os.path.join(self.tmp, "no-round.lock"), rounds=3, small=False, smoke=False, port=18555,
                 live_config=None, extension=os.path.join(self.tmp, "pi-provimux"),
                 cache_keeper=os.path.join(self.tmp, "pi-cache-keeper"), owner_settings=None, no_extend=False,
                 provimux="provimux", max_requests=None)
        a.update(over)
        return argparse.Namespace(**a)

    def go(self, pair, args, drivers):
        """`go` with stand-in Pi drivers (`made`: the max_calls each was given); the window's raw rows and console."""
        made = {}

        def fake_pi(arm, route, model, effort, scratch, cred, gateway=None, extension=None, extra=None,
                    max_calls=None, login=None):
            made[arm] = {"max_calls": max_calls}
            return drivers[arm]
        said = []
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": self.g}), \
                mock.patch.object(W, "PiDriver", side_effect=fake_pi), \
                mock.patch.object(W, "pi_version", return_value="1.9.1"), \
                mock.patch.object(W, "keep_awake"):
            code = W.go(pair, args, say=said.append, clock=VirtualClock())
        parity = os.path.join(self.g, "parity")
        win = next(d for d in os.listdir(parity) if os.path.isdir(os.path.join(parity, d)))
        with open(os.path.join(parity, win, "raw.jsonl")) as f:
            raw = [json.loads(x) for x in f]
        return code, made, raw, said

    def refused(self, pair, args):
        with mock.patch.dict(os.environ, {"GROUNDTRUTH_CLIENT_HOME": self.g}), self.assertRaises(SystemExit) as e, \
                mock.patch.object(W, "PiDriver", side_effect=AssertionError("a driver was made")):
            W.go(pair, args, say=lambda *a: None, clock=VirtualClock())
        self.assertFalse(os.path.exists(os.path.join(self.g, "parity")), "refused before any window folder")
        return str(e.exception)

    def test_go_holds_the_ladder_and_records_the_stop(self):
        pi = CountingPi(WIDE_TPW)
        code, made, raw, said = self.go(pi_pair(LADDER_AGES), self.args(max_requests=27), {"pi": pi})
        self.assertEqual(code, 1, said)                # a stop, as every other stop rule
        self.assertEqual(made["pi"]["max_calls"], 1)
        self.assertEqual(len(pi.sent), 26)
        end = next(r for r in raw if r["kind"] == "end")
        self.assertTrue(end["stopped"])
        self.assertEqual(end["request_cap"], {"max_requests": 27, "requests_sent": 26, "requests_refused_by_cap": 1})
        result = next(r for r in raw if r["kind"] == "result")
        self.assertEqual(result["result"], "stopped")
        self.assertTrue(result["reason"].startswith("request cap (--max-requests 27): "))
        self.assertEqual(ledger_requests(os.path.join(self.g, "parity", "meter.jsonl")), 26)
        self.assertIn("requests: 26 sent of at most 27 (--max-requests); refused by the cap: 1", said)

    def test_the_flag_holds_each_pi_turn_to_one_provider_request(self):
        for cap, calls in ((None, None), (9, 1)):
            with self.subTest(max_requests=cap):
                shutil.rmtree(os.path.join(self.g, "parity"), ignore_errors=True)
                code, made, raw, said = self.go(pi_pair(), self.args(rounds=1, max_requests=cap), {"pi": CountingPi()})
                self.assertEqual(code, 0, said)
                self.assertEqual(made["pi"]["max_calls"], calls)

    def test_pi_s_credential_goes_first_whatever_fails_as_the_window_ends(self):
        for owner, name in ((W.Watcher, "stop"), (W.Meter, "close")):
            with self.subTest(fails=f"{owner.__name__}.{name}"):
                shutil.rmtree(os.path.join(self.g, "parity"), ignore_errors=True)
                pi = CountingPi()
                pi.close = mock.Mock()
                with mock.patch.object(owner, name, side_effect=RuntimeError("a made-up failure")), \
                        self.assertRaisesRegex(RuntimeError, "made-up"):
                    self.go(pi_pair(), self.args(rounds=1), {"pi": pi})
                pi.close.assert_called_once()

    def test_go_refuses_an_arm_the_cap_cannot_hold(self):
        for route, model, arms, arm in (("openai-api", "gpt-6.2-sol", ["pi", "gw"], "gw"),
                                        ("openai-api", "gpt-6.2-sol", ["pi", "session"], "session"),
                                        ("codex-subscription", "gpt-6.2-sol", ["own", "pi"], "own")):
            with self.subTest(arms=arms):
                pair = W.pair_plan(W.load_plan(), route, model, arms=arms)
                with mock.patch.object(W, "not_built", return_value=None):
                    why = self.refused(pair, self.args(max_requests=40))
                self.assertIn(f"--max-requests: arm {arm} cannot be held to one provider request a turn", why)

    def test_the_dry_run_prints_the_hard_cap_apart_from_the_estimate(self):
        def dry(*more):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), \
                    mock.patch.object(W.subprocess, "run", side_effect=AssertionError("a dry run runs nothing")):
                self.assertEqual(W.main(["--route", "openai-api", "--model", "gpt-6.2-sol", "--arms", "pi",
                                         "--rounds", "3", "--dry-run", *more]), 0)
            return out.getvalue()
        text = dry()
        self.assertIn("about 21 requests in the window", text)
        self.assertIn("about 21 is an estimate, not a bound: an arm whose control is primed again sends up to 3 more "
                      "(24 in all)", text)
        self.assertIn("hard request cap: none (--max-requests not given)", text)
        text = dry("--max-requests", "21")
        self.assertIn("hard request cap: 21 requests (--max-requests): request 22 is never sent, and a priming only "
                      "when its check's request is free", text)
        self.assertNotIn("below this command's estimate", text)
        self.assertNotIn("--go refused", text)
        self.assertIn("below this command's estimate of 21", dry("--max-requests", "20"))
        # --smoke sends a baseline an arm: 1 here, so a cap of 1 holds it, and there is no control to estimate
        text = dry("--max-requests", "1", "--smoke")
        self.assertNotIn("below this command's estimate", text)
        self.assertNotIn("is an estimate, not a bound", text)
        for bad in ("0", "-3", "x"):
            with self.subTest(bad=bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                W.main(["--route", "openai-api", "--model", "gpt-6.2-sol", "--dry-run", "--max-requests", bad])

    def test_the_dry_run_names_the_go_refusal(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            W.main(["--route", "openai-api", "--model", "gpt-6.2-sol", "--dry-run", "--max-requests", "40",
                    "--extension", self.args().extension, "--cache-keeper", self.args().cache_keeper])
        self.assertIn("--go refused: --max-requests: arm gw cannot be held to one provider request a turn",
                      out.getvalue())


if __name__ == "__main__":
    unittest.main()
