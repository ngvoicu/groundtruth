"""scripts/build_workday.py: workday.json from the scenarios and the runs' records: the index (newest first, one
`latest` per scenario major, route and model, no pilot), the standing differences (two days, one direction), the
no meter published, the stamps kept when nothing changes, and --check; and the committed workday.json is a fresh build.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import copy
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("build_workday", os.path.join(ROOT, "scripts", "build_workday.py"))
BW = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BW)
WS = BW.WS

RUN1_ID = "2026-12-01-openai-api-gpt-6.2-astra"
RUN1 = WS.read_json(os.path.join(ROOT, "results", "workday", RUN1_ID, "run.json"))


def tree(runs):
    """A repository's inputs in a temporary folder: scenario 1.0 and the given run records."""
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "plan", "workday"))
    shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"), os.path.join(root, "plan", "workday"))
    for r in runs:
        d = os.path.join(root, "results", "workday", r["id"])
        os.makedirs(d)
        with open(os.path.join(d, "run.json"), "w") as f:
            json.dump(r, f)
    return root


def another(run, date, suffix=""):
    r = copy.deepcopy(run)
    r["id"] = date + run["id"][10:] + suffix
    r["date"] = date
    r["raw"]["folder"] = f"results/workday/{r['id']}/"
    return r


class Build(unittest.TestCase):
    def tearDown(self):
        for r in getattr(self, "roots", []):
            shutil.rmtree(r, ignore_errors=True)

    def root(self, runs):
        r = tree(runs)
        self.roots = getattr(self, "roots", []) + [r]
        return r

    def test_run_1_alone(self):
        doc = BW.build(self.root([RUN1]))
        self.assertEqual([s["version"] for s in doc["scenarios"]], ["1.0"])
        self.assertEqual(doc["noise"], [{"scenario_major": 1, "margin_pct": 10.0, "basis": "provisional",
                                         "calibration_runs": [], "spread_pct": None, "arms": None}])
        row = doc["index"][0]
        self.assertTrue(row["latest"] and row["counts"])
        self.assertEqual(row["baseline"], "A")
        self.assertEqual([round(a["usd"], 2) if a["usd"] is not None else None for a in row["arms"]],
                         [12.74, 8.59, 7.39, 8.91, None])
        self.assertEqual([a["verdict"] for a in row["arms"]], [None, "less", "less", "less", None])
        self.assertIs(row["through_provimux_holds"], False)
        self.assertEqual(doc["standing"], [])
        doc["generated_at"] = "2026-12-02T09:00:00Z"
        doc["built_from"] = {"repository": BW.REPOSITORY, "commit": "0" * 40, "dirty": False}
        self.assertEqual(WS.check_published(doc), [])

    def test_newest_first_one_latest_and_a_standing_difference(self):
        second = another(RUN1, "2026-12-09")
        pilot = another(RUN1, "2026-12-10", "-2")
        pilot["kind"], pilot["counts"] = "pilot", False
        doc = BW.build(self.root([RUN1, second, pilot]))
        self.assertEqual([x["run"] for x in doc["index"]], [second["id"], RUN1_ID])
        self.assertEqual([x["latest"] for x in doc["index"]], [True, False])
        self.assertEqual(len(doc["runs"]), 3)
        standing = {(s["arm"], s["against"]): s for s in doc["standing"]}
        self.assertEqual(set(standing), {("N", "A"), ("K", "A"), ("KP", "A")})
        self.assertEqual(standing[("K", "A")]["verdict"], "less")
        self.assertEqual(standing[("K", "A")]["runs"], sorted([RUN1_ID, second["id"]]))
        doc["generated_at"], doc["built_from"] = "2026-12-10T09:00:00Z", {"repository": "r", "commit": "0" * 40, "dirty": False}
        self.assertEqual(WS.check_published(doc), [])

    def test_two_runs_on_one_day_are_no_standing_difference(self):
        same_day = another(RUN1, "2026-12-01", "-2")
        doc = BW.build(self.root([RUN1, same_day]))
        self.assertEqual(doc["standing"], [])

    def test_the_opposite_direction_cancels_it(self):
        second = another(RUN1, "2026-12-09")
        third = another(RUN1, "2026-12-16")
        third["comparisons"][1]["pct"] = 41.95
        third["comparisons"][1]["verdict"] = "more"
        doc = BW.build(self.root([RUN1, second, third]))
        self.assertNotIn(("K", "A"), {(s["arm"], s["against"]) for s in doc["standing"]})

    def test_no_meter_is_published_not_even_null_and_answers_cut(self):
        r = another(RUN1, "2026-12-03")
        r["meter"] = {"unit": "points", "before": 1, "after": 4, "used": 3, "reserve": 90, "foreign_use_suspected": False}
        r["arms"][0]["recall"]["answers"][0]["answer"] = "y" * 1500
        doc = BW.build(self.root([r]))
        self.assertNotIn("meter", doc["runs"][0])
        self.assertEqual(WS.quota_fields(doc), [])
        self.assertEqual(len(doc["runs"][0]["arms"][0]["recall"]["answers"][0]["answer"]), 1000)

    def test_a_smoke_scenarios_runs_are_not_published(self):
        r = another(RUN1, "2026-12-03")
        r["scenario"] = dict(r["scenario"], id="working-day-smoke")
        doc = BW.build(self.root([RUN1, r]))
        self.assertEqual([x["id"] for x in doc["runs"]], [RUN1_ID])

    def test_a_calibration_is_never_latest_and_carries_no_comparison(self):
        cal_dir = os.path.join(ROOT, "results", "workday", "2027-01-02-openai-api-gpt-6.2-sol")
        cal, _ = BW.WR.build(cal_dir, ROOT)
        self.assertEqual(cal["comparisons"], [])
        self.assertIsNone(cal["through_provimux"])
        # Same (major, route, model) benchmark run earlier than the calibration stays latest
        same_cell_bench = another(RUN1, "2026-12-20")
        same_cell_bench["id"] = "2026-12-20-openai-api-gpt-6.2-sol"
        same_cell_bench["models"] = {"main": "gpt-6.2-sol", "side": "gpt-6-luna"}
        same_cell_bench["raw"]["folder"] = f"results/workday/{same_cell_bench['id']}/"
        # Calibration-only cell (no benchmark for gpt-6.2-sol)
        doc_only = BW.build(self.root([RUN1, cal]))
        row_only = next(x for x in doc_only["index"] if x["run"] == cal["id"])
        self.assertFalse(row_only["latest"])
        self.assertIsNone(row_only["baseline"])
        self.assertIsNone(row_only["baseline_usd"])
        self.assertIsNone(row_only["through_provimux_holds"])
        self.assertTrue(all(a["pct"] is None and a["verdict"] is None for a in row_only["arms"]))
        self.assertEqual(doc_only["noise"][0]["basis"], "calibration")
        doc_only["generated_at"] = "2027-01-02T18:00:00Z"
        doc_only["built_from"] = {"repository": BW.REPOSITORY, "commit": "0" * 40, "dirty": False}
        self.assertEqual(WS.check_published(doc_only), [])
        # Same cell: benchmark keeps latest even though calibration is newer
        doc_same = BW.build(self.root([same_cell_bench, cal]))
        by_run = {x["run"]: x for x in doc_same["index"]}
        self.assertTrue(by_run[same_cell_bench["id"]]["latest"])
        self.assertFalse(by_run[cal["id"]]["latest"])
        doc_same["generated_at"] = "2027-01-02T18:00:00Z"
        doc_same["built_from"] = {"repository": BW.REPOSITORY, "commit": "0" * 40, "dirty": False}
        self.assertEqual(WS.check_published(doc_same), [])

    def test_standing_uses_the_current_margin(self):
        # Two benchmark runs whose stored run.json verdicts were computed under the 10% provisional margin:
        # arm N is -15% (stored "less" under 10%), arm K is -8% (stored "not_told_apart" under 10%).
        first = another(RUN1, "2026-12-01")
        second = another(RUN1, "2026-12-09")
        for r in (first, second):
            r["comparisons"] = [
                {"arm": "N", "against": "A", "usd": -1.91, "pct": -15.0, "verdict": "less", "margin_pct": 10.0},
                {"arm": "K", "against": "A", "usd": -1.02, "pct": -8.0, "verdict": "not_told_apart", "margin_pct": 10.0},
            ]
        # Under a wider 20.75% margin (the real calibration run): neither -15% nor -8% stands.
        cal, _ = BW.WR.build(os.path.join(ROOT, "results", "workday", "2027-01-02-openai-api-gpt-6.2-sol"), ROOT)
        doc_wide = BW.build(self.root([first, second, cal]))
        self.assertEqual(doc_wide["noise"][0]["margin_pct"], 20.75)
        self.assertEqual(doc_wide["standing"], [])
        doc_wide["generated_at"] = "2027-01-02T18:00:00Z"
        doc_wide["built_from"] = {"repository": BW.REPOSITORY, "commit": "0" * 40, "dirty": False}
        self.assertEqual(WS.check_published(doc_wide), [])
        # Under a narrower 5% margin: both -15% and -8% stand as "less" despite K's stored "not_told_apart".
        narrow = BW.standing([first, second], {1: 5.0})
        self.assertEqual({(s["arm"], s["against"], s["verdict"]) for s in narrow},
                         {("N", "A", "less"), ("K", "A", "less")})
        doc_narrow = copy.deepcopy(doc_wide)
        doc_narrow["noise"][0]["margin_pct"] = 5.0
        doc_narrow["standing"] = narrow
        self.assertEqual(WS.check_published(doc_narrow), [])

    def test_check_and_the_stamps(self):
        original = BW.stamps
        self.addCleanup(setattr, BW, "stamps", original)
        root = self.root([RUN1])
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit):
                BW.main(["--check", "--root", root])          # runs to publish, and no workday.json
        BW.stamps = lambda root: ("2026-12-02T09:00:00Z", {"repository": "r", "commit": "1" * 40, "dirty": False})
        with redirect_stdout(out):
            BW.main(["--root", root])
            BW.main(["--check", "--root", root])
        with open(os.path.join(root, "workday.json")) as f:
            first = f.read()
        BW.stamps = lambda root: ("2026-12-03T09:00:00Z", {"repository": "r", "commit": "2" * 40, "dirty": False})
        with redirect_stdout(out):
            BW.main(["--root", root])                          # nothing new: the stamps stay
        with open(os.path.join(root, "workday.json")) as f:
            self.assertEqual(f.read(), first)
        second = another(RUN1, "2026-12-09")
        d = os.path.join(root, "results", "workday", second["id"])
        os.makedirs(d)
        with open(os.path.join(d, "run.json"), "w") as f:
            json.dump(second, f)
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as e:
                BW.main(["--check", "--root", root])
        self.assertIn("out of date", str(e.exception))


class Committed(unittest.TestCase):
    def test_the_committed_file_is_a_fresh_build(self):
        current = WS.read_json(os.path.join(ROOT, "workday.json"))
        self.assertEqual(BW._without_stamps(current), BW._without_stamps(BW.build(ROOT)))
        self.assertEqual(WS.check_published(current), [])


if __name__ == "__main__":
    unittest.main()
