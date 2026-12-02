"""harness/counting_rules.py: when a cache run counts (docs/counting-rules.md). Every case of
test/fixtures/counting-rules.json, and the other way of each owner's choice on the runs section 7 names. Nothing here
sends a request.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import counting_rules as R  # noqa: E402

with open(os.path.join(HERE, "fixtures", "counting-rules.json")) as f:
    FIXTURE = json.load(f)
CASES = {c.get("run") or c["name"]: c for c in FIXTURE["cases"]}


def read(run, **kw):
    c = CASES[run]
    return R.read_run(tuple(c["control"]), c["checks"], **kw)


class Constants(unittest.TestCase):
    def test_the_owners_defaults_and_the_fixtures_rules(self):
        self.assertEqual((R.CONTROL, R.MIN_SAMPLES, R.SPARSE_RATIO, R.REVIVE), ("walk", 2, 3, True))
        self.assertEqual(FIXTURE["rules"], {"control": R.CONTROL, "min_samples": R.MIN_SAMPLES,
                                            "sparse_ratio": R.SPARSE_RATIO})


class ReadRun(unittest.TestCase):
    def test_every_case(self):
        self.assertEqual(len(FIXTURE["cases"]), 23)
        for c in FIXTURE["cases"]:
            with self.subTest(c["name"]):
                self.assertEqual(R.read_run(tuple(c["control"]), c["checks"]), c["want"])

    def test_every_form_of_checks_gives_the_same(self):
        for c in FIXTURE["cases"]:
            as_dict = {a: (w, t) for a, w, t in c["checks"]}
            as_observed = [{"age_s": a, "warm": w, "total": t} for a, w, t in c["checks"]]
            with self.subTest(c["name"]):
                self.assertEqual(R.read_run(tuple(c["control"]), as_dict), c["want"])
                self.assertEqual(R.read_run(tuple(c["control"]), as_observed), c["want"])

    def test_a_value_exactly_when_it_counts(self):
        for c in FIXTURE["cases"]:
            got = R.read_run(tuple(c["control"]), c["checks"])
            self.assertEqual(got["counts"], got["all_warm_through_s"] is not None, c["name"])
            self.assertEqual(got["counts"], got["why_not"] is None, c["name"])
            if got["counts"] and got["first_miss_s"] is not None:
                self.assertLess(got["all_warm_through_s"], got["first_miss_s"] or 1, c["name"])


class TheOtherWay(unittest.TestCase):
    """Section 7: the gate (O1) and three samples an age (O2), on the runs it names."""

    def test_gate(self):
        got = {r: read(r, control_rule="gate") for r in (
            "agent-gateway-2026-11-27/A2", "own-clients-2026-11-24/DV13", "logins-long-2026-11-17/CL4",
            "own-clients-2026-11-24/DV16", "devin-cache-investigation-2026-11-09/N1c")}
        self.assertEqual((got["agent-gateway-2026-11-27/A2"]["all_warm_through_s"],
                          got["agent-gateway-2026-11-27/A2"]["first_miss_s"]), (1500, 2100))  # 25 min, 1/3 at 35
        self.assertEqual((got["own-clients-2026-11-24/DV13"]["all_warm_through_s"],
                          got["own-clients-2026-11-24/DV13"]["first_miss_s"]), (300, 450))
        for run in ("logins-long-2026-11-17/CL4", "own-clients-2026-11-24/DV16"):  # 0, the first miss at 2.5 min
            self.assertEqual((got[run]["all_warm_through_s"], got[run]["first_miss_s"]), (0, 150), run)
        # A control that never hit ends the run under either rule.
        self.assertEqual((got["devin-cache-investigation-2026-11-09/N1c"]["all_warm_through_s"],
                          got["devin-cache-investigation-2026-11-09/N1c"]["first_miss_s"]), (0, 0))

    def test_three_samples(self):
        cx3 = read("own-clients-2026-11-24/CX3", min_samples=3)
        self.assertEqual((cx3["counts"], cx3["why_not"], cx3["first_miss_s"]), (False, "thin", 600))
        d4p = read("devin-harness-2026-11-08/D4p", min_samples=3)
        self.assertEqual((d4p["counts"], d4p["thin_ages_s"], d4p["first_miss_s"]), (False, [300, 900, 1800], 3600))
        e1 = read("ember-2026-11-10/E1", min_samples=3)
        self.assertEqual((e1["counts"], e1["thin_ages_s"]), (False, [300]))
        # Three checks an age: as with 2.
        self.assertEqual(read("harness-2026-11-07/H1", min_samples=3), CASES["harness-2026-11-07/H1"]["want"])
        self.assertEqual(read("logins-2026-11-17/LM2", min_samples=3), CASES["logins-2026-11-17/LM2"]["want"])


class Settings(unittest.TestCase):
    def test_every_case(self):
        for c in FIXTURE["settings"]:
            with self.subTest(c["about"]):
                self.assertEqual(R.setting_id(c["options"], c["added_by_proxy"]), c["want"])

    def test_no_added_by_proxy_is_an_empty_one(self):
        self.assertEqual(R.setting_id({"reasoning": "low"}), R.setting_id({"reasoning": "low"}, {}))


class Standing(unittest.TestCase):
    def test_every_case(self):
        for c in FIXTURE["stands"]:
            with self.subTest(c["name"]):
                self.assertEqual(R.standing(c["runs"]), c["stands"])
                self.assertEqual(max(c["runs"], key=lambda r: r["started"])["id"], c["latest"])

    def test_without_revive_nothing_older_stands(self):
        cx3 = FIXTURE["stands"][0]
        self.assertIsNone(R.standing(cx3["runs"], revive=False))
        self.assertEqual(R.standing(FIXTURE["stands"][1]["runs"], revive=False), "b")


class Dense(unittest.TestCase):
    def test_every_case(self):
        for c in FIXTURE["dense"]:
            with self.subTest(c["name"]):
                self.assertEqual(R.jumps(c["ages"]), c["jumps"])
                if c["jumps"]:
                    with self.assertRaisesRegex(SystemExit, "jump"):
                        R.require_dense(c["ages"], "x")
                else:
                    R.require_dense(c["ages"], "x")

    def test_the_refusal_names_each_pair(self):
        with self.assertRaises(SystemExit) as e:
            R.require_dense([300, 3600, 14400, 86400], "M3")
        self.assertIn("M3: its ages jump from 5m to 1h, 1h to 4h, 4h to 24h", str(e.exception))

    def test_the_runners_ladders_are_dense(self):
        self.assertEqual(R.jumps(R.LADDER_S), [])


class Unfinished(unittest.TestCase):
    def test_cx3_needs_its_thin_ages_again(self):
        self.assertEqual(R.unfinished(*self.args("own-clients-2026-11-24/CX3")), {150: 1, 300: 1, 450: 1})

    def test_a_jump_needs_the_ladder_between(self):
        need = R.unfinished(*self.args("meta-24h-2026-11-10/M3"))
        self.assertEqual(need, {a: 2 for a in (450, 600, 900, 1200, 1500, 1800, 2400, 3000)})
        self.assertEqual(R.jumps([300, *need, 3600]), [])

    def test_a_documented_lifetime_not_finished(self):
        # F1 (harness/documented_ages.py): warm to 55 minutes, cold at 65, 1 hour never checked.
        checks = {240: (3, 3), 360: (3, 3), 1800: (3, 3), 3300: (3, 3), 3900: (0, 3)}
        self.assertEqual(R.unfinished((1, 1), checks, documented_s=[300, 3600]), {3600: 2})

    def test_nothing_to_finish(self):
        for run in ("agent-gateway-2026-11-27/A2", "cpa-8.0.53/D6", "harness-2026-11-07/H1",
                    "own-clients-2026-11-23/DV11", "logins-2026-11-17/LM2"):
            self.assertEqual(R.unfinished(*self.args(run)), {}, run)
        self.assertEqual(R.unfinished((1, 1), []), {})  # a warm control and no age
        self.assertEqual(R.unfinished((1, 1), [[150, 2, 3]]), {})  # the youngest age missed

    def test_thin_ages_after_the_value(self):
        self.assertEqual(R.unfinished((1, 1), [[150, 3, 3], [300, 1, 1], [450, 1, 1], [600, 0, 3]]), {300: 1, 450: 1})

    def test_beyond_the_ladder(self):
        self.assertEqual(R.dense_between(86400, 604800), [172800, 345600])

    @staticmethod
    def args(run):
        c = CASES[run]
        return tuple(c["control"]), c["checks"]


class Late(unittest.TestCase):
    def test_the_gateways_rule(self):
        self.assertFalse(R.late(60.0, 30))  # 30 seconds late: the limit
        self.assertTrue(R.late(61.0, 30))
        self.assertFalse(R.late(180.0, 150))
        self.assertTrue(R.late(181.0, 150))
        self.assertFalse(R.late(3960.0, 3600))  # 10 % of an hour
        self.assertTrue(R.late(3961.0, 3600))

    def test_the_builder_loads_without_fcntl(self):
        # fcntl is Unix-only (harness/agent_gateway.py imports it): the builder must not need it.
        import subprocess
        code = ("import sys; sys.modules['fcntl'] = None; import importlib.util as u; "
                "s = u.spec_from_file_location('bo', sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m); "
                "print(m.gateway_late(61.0, 30), 'agent_gateway' in sys.modules)")
        out = subprocess.run([sys.executable, "-c", code, os.path.join(ROOT, "scripts", "build_observed.py")],
                             capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout.strip()), (0, "True False"), out.stderr)


class Runners(unittest.TestCase):
    """Every runner that plans a cache run refuses a plan with a jump before it sends anything: 5m, 1h, 4h, 24h."""

    def test_harness_probe_dry_run(self):
        import probe
        with self.assertRaisesRegex(SystemExit, "jump from 7.5m to 1h, 1h to 4h, 4h to 24h"):
            probe.main(["--harness", "codex", "--model", "gpt-6.1-sol", "--label", "X", "--out", "-",
                        "--ages", "5m,1h,4h,24h", "--dry-run"])
        a = probe.parser().parse_args(["--harness", "codex", "--model", "gpt-6.1-sol", "--label", "X", "--out", "-",
                                       "--schedule", "long"])
        self.assertEqual(R.jumps(probe.planned_ages(a)[0]), [])

    def test_agent_gateway(self):
        import agent_gateway as ag
        base = ["--model", "m", "--login", "codex", "--scratch", "s", "--gateway-port", "18520", "--extension", "e", "--outfile", "o",
                "--budget", "1", "--price-in", "1", "--price-cached", "1", "--price-write", "1", "--price-out", "1"]
        with self.assertRaisesRegex(SystemExit, "jump from 5m to 1h, 1h to 4h, 4h to 24h"):
            ag.parse_args(base + ["--ages", "5,60,240,1440"])
        self.assertEqual(ag.parse_args(base + ["--ages", "25,35,55,65,120"]).ages, [25, 35, 55, 65, 120])  # A2's

    def test_agent_gateway_names_what_a_run_still_needs(self):
        import agent_gateway as ag
        rows = [{"target_age_s": 150, "age_s": 150, "counted": True, "warm": True}, {"target_age_s": 150, "age_s": 150, "counted": True, "warm": True},
                {"target_age_s": 300, "age_s": 300, "counted": True, "warm": True}, {"target_age_s": 300, "age_s": 300, "counted": False, "warm": True},
                {"target_age_s": 450, "age_s": 450, "counted": True, "warm": True},
                {"target_age_s": 600, "age_s": 600, "counted": True, "warm": False}]
        # 2.5 min holds; 5 and 7.5 min have one counted check each (the uncounted one is no check): thin
        self.assertEqual(ag.still_needs(rows, []), {300: 1, 450: 1})
        self.assertEqual(ag.still_needs(rows, [], control=(1, 2)), {})  # ended at its control

    def test_the_typescript_probe_has_the_same_ratio(self):
        with open(os.path.join(ROOT, "src", "schedule.ts")) as f:
            self.assertIn(f"export const SPARSE_RATIO = {R.SPARSE_RATIO};", f.read())


if __name__ == "__main__":
    unittest.main()
