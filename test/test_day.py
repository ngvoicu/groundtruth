"""The decisions of 2026-12-01 for the runners: the day rule in every runner (harness/day.py: probe.py, limits.py,
codex_cache_ab.py; parity.py's own copy agrees), 4 samples per age and 6 at the edge (probe.py), no port 8317 or 8787
for limits.py, no cap on Devin's windows, and the plan file's models (plan/parity.json).

    python3 -m unittest discover -s test -p "test_*.py"
"""
import argparse
import datetime as dt
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
import day as D  # noqa: E402
import documented_ages as DA  # noqa: E402
import parity as W  # noqa: E402
import probe  # noqa: E402
import codex_cache_ab as AB  # noqa: E402


def at(h, m, s=0):
    """A moment of 2 December 2026, Bucharest time."""
    return dt.datetime(2026, 12, 2, h, m, s, tzinfo=D.TZ).timestamp()


class DayRule(unittest.TestCase):
    def test_parity_and_the_shared_rule_agree(self):
        self.assertEqual((W.DAY_FIRST_START, W.DAY_LAST_START, W.DAY_END, W.MIN_LEFT_S),
                         (D.FIRST_START, D.LAST_START, D.END, D.MIN_LEFT_S))

    def test_start_from_08_00_to_20_00_and_end_by_20_30(self):
        self.assertIsNone(D.refusal(at(8, 0)))
        self.assertIsNone(D.refusal(at(20, 0), at(20, 30)))
        self.assertIn("starts at 07:59", D.refusal(at(7, 59)))
        self.assertIn("starts at 20:01", D.refusal(at(20, 1)))
        self.assertIn("planned to end at 20:31", D.refusal(at(19, 0), at(20, 31)))

    def test_nothing_is_sent_with_less_than_5_s_left_and_timeouts_are_capped(self):
        t = [at(20, 29, 50)]
        day = D.Day(now=lambda: t[0])
        self.assertTrue(day.may_send())
        self.assertEqual(day.timeout(600), 10)
        t[0] = at(20, 29, 56)
        self.assertFalse(day.may_send())
        self.assertEqual(D.Day(t0=at(9, 0), now=lambda: at(9, 0)).timeout(600), 600)


class Clock:
    def __init__(self, t):
        self.t = t

    def now(self):
        return self.t

    def mono(self):
        return self.t

    def sleep(self, s):
        self.t += max(0, s)


class Fake:
    """A client whose every request is answered warm and takes 10 s."""
    def __init__(self, clock):
        self.clock, self.n, self.sent = clock, 0, []

    def start(self, prompt):
        self.sent.append(self.clock.t)
        self.clock.t += 10
        self.n += 1
        return f"s{self.n}", {"total": 24000 if "<doc>" in prompt else 17000, "cached": 0, "calls": 1}

    def resume(self, handle, prompt):
        self.sent.append(self.clock.t)
        self.clock.t += 10
        return {"total": 24100, "cached": 24000, "calls": 1, "model": "m"}


class Probe(unittest.TestCase):
    def args(self, *extra):
        return probe.parser().parse_args(["--harness", "codex", "--model", "gpt-6.2-sol", "--label", "x", "--out", "o",
                                          *extra])

    def test_4_per_age_and_6_at_the_edge(self):
        a = self.args("--ages", "10m,20m,32.5m", "--edge", "2.5m,5m,7.5m")
        ages, labels, lifetimes = probe.planned_ages(a)
        edge = probe.edge_ages(a, ages, labels, lifetimes)
        reps = probe.replicas_of(a, labels, edge)
        self.assertEqual((a.replicas, a.edge_replicas), (4, 6))
        self.assertEqual(reps, {"2.5m": 6, "5m": 6, "7.5m": 6, "10m": 4, "20m": 4, "32.5m": 4})

    def test_the_default_edge_is_each_documented_lifetime_and_the_age_after_it(self):
        a = probe.parser().parse_args(["--harness", "devin", "--model", "claude-opus-5-5", "--label", "x", "--out", "o"])
        ages, labels, lifetimes = probe.planned_ages(a)
        self.assertEqual(lifetimes, [300])
        self.assertEqual(probe.edge_ages(a, ages, labels, lifetimes), ["5m", "7.5m"])

    def test_an_edge_age_must_be_one_of_the_runs(self):
        a = self.args("--edge", "33m")
        ages, labels, lifetimes = probe.planned_ages(a)
        with self.assertRaisesRegex(SystemExit, "not an age of the run"):
            probe.edge_ages(a, ages, labels, lifetimes)

    def test_run_probe_takes_samples_per_age(self):
        clock = Clock(at(9, 0))
        log = []
        probe.run_probe(Fake(clock), ages=[150.0, 300.0], labels=["2.5m", "5m"], replicas={"2.5m": 6, "5m": 4},
                        words=10, salt="s", log=log.append, clock=clock, wave_gap=0)
        checks = [e for e in log if e["event"] == "check" and e["age"] != "control"]
        self.assertEqual(sorted((a, sum(1 for c in checks if c["age"] == a)) for a in ("2.5m", "5m")),
                         [("2.5m", 6), ("5m", 4)])

    def test_the_run_stops_at_the_days_end(self):
        clock = Clock(at(20, 20))
        day = D.Day(now=clock.now)
        log = []
        fake = Fake(clock)
        why = probe.run_probe(fake, ages=[300.0, 600.0], labels=["5m", "10m"], replicas=4, words=10, salt="s",
                              log=log.append, clock=clock, wave_gap=0, may_send=day.may_send)
        self.assertEqual(why, "day-end")
        self.assertTrue(fake.sent)
        self.assertLessEqual(max(fake.sent), at(20, 30) - D.MIN_LEFT_S)   # nothing sent with less than 5 s left
        self.assertEqual(log[-1], {"event": "stop", "reason": "day-end"})

    def test_a_run_planned_past_20_30_is_refused_before_anything_runs(self):
        reps = {x: 4 for x in ("2.5m", "2h")}
        self.assertIsNotNone(D.refusal(at(19, 0), probe.planned_end(at(19, 0), [150.0, 7200.0], reps)))
        self.assertIsNone(D.refusal(at(13, 10), probe.planned_end(at(13, 10), [150.0, 7200.0], reps)))


class Limits(unittest.TestCase):
    def run_limits(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CONSENSFLOW_", "CF_"))}
        return subprocess.run([sys.executable, os.path.join(REPO, "harness", "limits.py"), "--format", "responses",
                               "--model", "m", "--lo", "1", "--hi", "2", "--out", os.devnull, "--dry-run", *args],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)

    def test_the_live_gateways_ports_are_refused_and_a_base_url_is_required(self):
        for url in ("http://127.0.0.1:8317/v1", "http://localhost:8787"):
            r = self.run_limits("--base-url", url)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("is refused", r.stderr)
        self.assertIn("--base-url", self.run_limits().stderr)

    def test_the_dry_run_says_the_day_rule(self):
        r = self.run_limits("--base-url", "http://127.0.0.1:18530/v1", "--at", "20:10")
        self.assertIn("REFUSED", r.stdout)
        r = self.run_limits("--base-url", "http://127.0.0.1:18530/v1", "--at", "08:00", "--check-lo")
        self.assertIn("inside the day", r.stdout)
        self.assertIn("--check-lo", r.stdout)


class CodexScratchGateway(unittest.TestCase):
    def test_only_the_scratch_range(self):
        for port in (8317, 8787, 18499, 18600):
            with self.assertRaises(SystemExit):
                AB.check_port(port)
        AB.check_port(18530)


class PlanOfTheDay(unittest.TestCase):
    def test_devin_has_no_window_cap(self):
        plan = W.load_plan()
        self.assertNotIn("windows", W.limits_of(plan, "devin"))
        self.assertEqual(W.OWNER_LIMITS["devin"], {})

    def test_the_models_the_chief_added(self):
        routes = W.load_plan()["routes"]
        self.assertIn("gpt-6-luna", routes["codex-subscription"]["models"])
        self.assertIn("gpt-6-luna", routes["openai-api"]["models"])
        self.assertTrue({"claude-sonnet-5-5", "claude-haiku-5-5"} <= set(routes["claude-subscription"]["models"]))
        self.assertTrue({"claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5", "claude-haiku-5-5", "gpt-6-1-terra",
                         "gpt-6-luna", "gemini-4-neon", "gemini-4-argon", "swe-2-flash", "swe-2-1-lightning"}
                        <= set(routes["devin"]["models"]))
        self.assertIn("1h", routes["openrouter"]["lifetimes"])
        self.assertFalse(any("cyber" in m for r in routes.values() for m in r["models"]))

    def test_the_claude_plans_meter_bound_windows_have_no_session_arms(self):
        plan = W.load_plan()
        for lt in ("1h", "5m"):
            arms = W.pair_plan(plan, "claude-subscription", "claude-sonnet-5-5", lt)["arms"]
            self.assertFalse([a for a in arms if a.startswith("session")], lt)
        named = W.pair_plan(plan, "claude-subscription", "claude-opus-5-5", "1h",
                            arms=["own", "session", "session-keepwarm"])["arms"]
        self.assertEqual(named, ["own", "session", "session-keepwarm"])   # B5: only where --arms names them

    def test_devins_models_have_their_own_ages_and_reference(self):
        plan = W.load_plan()
        opus = W.pair_plan(plan, "devin", "claude-opus-5-5")
        self.assertEqual((opus["ages_s"], opus["documented_s"], opus["reference"], opus["arms"]),
                         ([240, 300, 390], [300], "own", ["own", "gw"]))
        terra = W.pair_plan(plan, "devin", "gpt-6-1-terra")
        self.assertEqual((terra["ages_s"], terra["reference"]), ([300, 1200, 1800, 2100], "gw"))
        neon = W.pair_plan(plan, "devin", "gemini-4-neon")
        self.assertEqual((neon["ages_s"], neon["reference"]), ([150, 300, 600, 1200], "gw"))
        swe = W.pair_plan(plan, "devin", "swe-2-1")
        self.assertEqual((swe["ages_s"], swe["reference"], swe["arms"]), ([300, 1200], "own", ["own", "gw", "session"]))

    def test_devins_anthropic_models_document_5_minutes(self):
        self.assertEqual(DA.documented_lifetimes("devin", "claude-opus-5-5"), [300])


if __name__ == "__main__":
    unittest.main()
