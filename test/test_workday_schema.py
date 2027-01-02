"""harness/workday_schema.py: the standard-library checker of the working-day schemas (every keyword it accepts, and
the refusal of one it does not), the scenario's own checks, and the run's checks (section 3.6 of
docs/benchmark/working-day.md) on run 1's record with one thing changed at a time.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import copy
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))

import workday_schema as WS  # noqa: E402

RUN1 = os.path.join(ROOT, "results", "workday", "2026-12-01-openai-api-gpt-6.2-astra")
SCENARIO = os.path.join(ROOT, "plan", "workday", "working-day-1.0.json")


def _check(value, schema):
    out = []
    WS._check(value, schema, "workday-run.schema.json", "$", out)
    return out


class TheChecker(unittest.TestCase):
    def test_every_schema_file_uses_only_what_is_enforced(self):
        for name in WS.SCHEMAS.values():
            WS._loaded.pop(name, None)
            self.assertIsInstance(WS.load_schema(name), dict, name)

    def test_a_keyword_outside_the_part_is_refused(self):
        for schema in ({"type": "string", "format": "date-time"}, {"if": {}}, {"additionalProperties": True},
                       {"type": "date"}, {"$ref": "https://example.org/x.json"}, {"properties": {"a": {"oneOf": []}}}):
            problems = []
            WS._vet(schema, "#", problems)
            self.assertTrue(problems, schema)

    def test_type(self):
        self.assertEqual(_check(1, {"type": "integer"}), [])
        self.assertEqual(_check(2.0, {"type": "integer"}), [])
        self.assertTrue(_check(2.5, {"type": "integer"}))
        self.assertTrue(_check(True, {"type": "integer"}))
        self.assertTrue(_check(True, {"type": "number"}))
        self.assertTrue(_check(float("nan"), {"type": "number"}))
        self.assertEqual(_check(None, {"type": ["string", "null"]}), [])
        self.assertTrue(_check(3, {"type": ["string", "null"]}))
        self.assertEqual(_check({}, {"type": "object"}), [])
        self.assertTrue(_check([], {"type": "object"}))

    def test_required_properties_and_additional(self):
        s = {"type": "object", "additionalProperties": False, "required": ["a"],
             "properties": {"a": {"type": "integer"}, "b": {"type": "string"}}}
        self.assertEqual(_check({"a": 1, "b": "x"}, s), [])
        self.assertIn("$: 'a' is missing", _check({"b": "x"}, s))
        self.assertIn("$: 'c' is not in the schema", _check({"a": 1, "c": 0}, s))
        self.assertTrue(any(p.startswith("$.b:") for p in _check({"a": 1, "b": 2}, s)))
        self.assertEqual(_check({"anything": 1}, {"type": "object"}), [])

    def test_enum_const_pattern_minimum(self):
        self.assertTrue(_check("x", {"enum": ["a", "b"]}))
        self.assertEqual(_check(None, {"enum": ["a", None]}), [])
        self.assertTrue(_check("workday-2", {"const": "workday-1"}))
        self.assertTrue(_check("2026-1-01", {"type": "string", "pattern": r"^20\d\d-\d\d-\d\d$"}))
        self.assertEqual(_check(None, {"type": ["string", "null"], "pattern": "^a$"}), [])
        self.assertTrue(_check(-1, {"type": "number", "minimum": 0}))
        self.assertEqual(_check(0, {"type": "number", "minimum": 0}), [])

    def test_items_min_items_any_of(self):
        s = {"type": "array", "minItems": 1, "items": {"type": "integer"}}
        self.assertTrue(_check([], s))
        self.assertIn("$[1]: string where integer is required", _check([1, "x"], s))
        any_of = {"anyOf": [{"enum": ["hit", "miss"]}, {"type": "null"}]}
        self.assertEqual(_check(None, any_of), [])
        self.assertEqual(_check("hit", any_of), [])
        self.assertTrue(_check("cold", any_of))

    def test_refs_inside_a_file_across_files_and_by_pointer(self):
        tokens = {"uncached": 1, "cache_read": 2, "cache_write": 3, "output": 4}
        self.assertEqual(_check(tokens, {"$ref": "#/$defs/tokens"}), [])
        self.assertTrue(_check(dict(tokens, output=-1), {"$ref": "#/$defs/tokens"}))
        self.assertTrue(_check(tokens, {"$ref": "workday-scenario.schema.json"}))
        self.assertEqual(_check("2026-12-01", {"$ref": "workday-run.schema.json#/properties/date"}), [])
        self.assertTrue(_check("12/01/2026", {"$ref": "workday-run.schema.json#/properties/date"}))

    def test_check_shape_by_pointer(self):
        prices = WS.read_json(os.path.join(RUN1, "prices.json"))
        self.assertEqual(WS.check_shape(prices, "workday-run-1", "#/properties/prices"), [])
        self.assertTrue(WS.check_shape(dict(prices, entries=[]), "workday-run-1", "#/properties/prices"))


class TheScenario(unittest.TestCase):
    def setUp(self):
        self.s = WS.read_json(SCENARIO)

    def test_scenario_1_0_is_valid(self):
        self.assertEqual(WS.check_scenario(self.s), [])
        self.assertEqual(len(self.s["steps"]), 56)

    def test_what_the_scenario_checks_refuse(self):
        cases = []
        s = copy.deepcopy(self.s); s["steps"][1]["id"] = s["steps"][0]["id"]; cases.append((s, "more than once"))
        s = copy.deepcopy(self.s); s["breaks"][0]["planned_min"] += 1; cases.append((s, "planned_min"))
        s = copy.deepcopy(self.s); s["arms"][1]["baseline"] = True; cases.append((s, "baseline"))
        s = copy.deepcopy(self.s)
        r = next(x for x in s["steps"] if x["kind"] == "recall"); r["question"] = "q-nothing"
        cases.append((s, "is not in recall"))
        s = copy.deepcopy(self.s); s["points"][0]["after_step"] = "z-99"; cases.append((s, "is not a step"))
        s = copy.deepcopy(self.s); s["steps"][5]["at_min"] = 1; cases.append((s, "before the session's previous"))
        s = copy.deepcopy(self.s); s["recall"]["after_compaction"].append("q-x"); cases.append((s, "is not a question"))
        s = copy.deepcopy(self.s); s["steps"][0]["kind"] = "teleport"; cases.append((s, "is not one of"))
        for s, words in cases:
            problems = WS.check_scenario(s)
            self.assertTrue(any(words in p for p in problems), (words, problems[:3]))


class TheRunChecks(unittest.TestCase):
    """check_record over run 1's record and request rows, each case changing one thing."""

    @classmethod
    def setUpClass(cls):
        cls.record = WS.read_json(os.path.join(RUN1, "run.json"))
        cls.rows = {a["id"]: WS.read_jsonl(os.path.join(RUN1, a["id"], "requests.jsonl")) for a in cls.record["arms"]}

    def fresh(self):
        return copy.deepcopy(self.record), copy.deepcopy(self.rows)

    def assertRefused(self, run, rows, words):
        problems = WS.check_record(run, rows)
        self.assertTrue(any(words in p for p in problems), (words, problems[:5]))

    def test_run_1_passes(self):
        self.assertEqual(WS.check_shape(self.record, "workday-run-1"), [])
        self.assertEqual(WS.check_record(self.record, self.rows), [])

    def test_the_whole_folder_passes(self):
        self.assertEqual(WS.check_run(RUN1), [])

    def test_a_request_priced_otherwise(self):
        run, rows = self.fresh()
        rows["K"][10]["usd"] += 0.01
        self.assertRefused(run, rows, "the snapshot gives")

    def test_a_total_that_is_not_its_requests(self):
        run, rows = self.fresh()
        run["arms"][2]["totals"]["usd"] += 0.01
        self.assertRefused(run, rows, "is not the sum of its requests")

    def test_a_price_changed_in_the_snapshot(self):
        run, rows = self.fresh()
        run["prices"]["entries"][0]["rates"][0]["usd_per_million"] = 9
        self.assertRefused(run, rows, "the snapshot gives")

    def test_an_outcome_that_does_not_follow(self):
        run, rows = self.fresh()
        row = next(r for r in rows["A"] if r["outcome"] == "miss")
        row["outcome"] = "hit"
        self.assertRefused(run, rows, "worked out miss")

    def test_a_missing_step(self):
        run, rows = self.fresh()
        run["arms"][0]["steps"] = [s for s in run["arms"][0]["steps"] if s["step"] != "b3-02"]
        self.assertRefused(run, rows, "step b3-02 is missing")

    def test_extra_questions_with_no_compaction(self):
        run, rows = self.fresh()
        a = run["arms"][1]
        rows["N"] = [r for r in rows["N"] if r["kind"] != "compaction"]
        self.assertRefused(run, rows, "follow no compaction")

    def test_a_request_after_20_30(self):
        run, rows = self.fresh()
        rows["A"][-1]["at"] = "2026-12-01T18:31:00.000Z"
        self.assertRefused(run, rows, "outside 08:00 to 20:30")

    def test_a_pin_that_is_not_exact(self):
        run, rows = self.fresh()
        run["pins"][1]["version"] = "^0.2.0"
        self.assertRefused(run, rows, "not an exact released npm version")
        run, rows = self.fresh()
        run["pins"][1]["integrity"] = None
        self.assertRefused(run, rows, "no npm integrity")

    def test_holds_must_follow_its_checks(self):
        run, rows = self.fresh()
        run["through_provimux"]["holds"] = True
        self.assertRefused(run, rows, "holds does not follow")

    def test_a_verdict_that_does_not_follow(self):
        run, rows = self.fresh()
        run["comparisons"][0]["verdict"] = "not_told_apart"
        self.assertRefused(run, rows, "worked out less")

    def test_one_level_must_be_the_requests(self):
        run, rows = self.fresh()
        rows["N"][5]["asked"] = "prompt_cache_options.ttl=12h"
        self.assertRefused(run, rows, "one_level is True")

    def test_a_settings_change_keeps_ran_only_before_the_rule(self):
        run, rows = self.fresh()
        self.assertEqual(WS.check_record(run, rows), [])     # run 1: K and KP changed a setting, dated before
        later = copy.deepcopy(run)
        later["date"] = "2026-12-05"
        later["id"] = "2026-12-05" + later["id"][10:]
        later["raw"]["folder"] = f"results/workday/{later['id']}/"
        problems = WS.check_record(later, rows)
        self.assertTrue(any("ran, with more than one cache level or a settings change" in p for p in problems))

    def test_an_answer_longer_than_the_cut(self):
        run, rows = self.fresh()
        run["arms"][0]["recall"]["answers"][0]["answer"] = "x" * 1001
        self.assertRefused(run, rows, "longer than 1000")

    def test_a_meter_in_a_run_s_record_is_refused_even_null(self):
        for meter in ({"unit": "points", "before": 1, "after": 2, "used": 1, "reserve": None,
                       "foreign_use_suspected": False}, None):
            run, rows = self.fresh()
            run["meter"] = meter
            self.assertRefused(run, rows, "meter")

    def test_a_quota_field_anywhere_is_found_and_a_price_s_meter_is_not(self):
        doc = {"runs": [{"prices": {"entries": [{"rates": [{"meter": "input"}]}]}, "plan_quota": 3,
                         "arms": [{"meter": None}]}]}
        self.assertEqual(WS.quota_fields(doc), ["runs[0].plan_quota", "runs[0].arms[0].meter"])


class NoQuotaByAnyName(unittest.TestCase):
    """A plan's quota is never published, by any name: the review's case, a weekly rate_limit_info with a numeric
    utilization inside an arm's settings, passed the published validator."""

    REVIEW = {"rate_limit_info": {"rateLimitType": "seven_day", "utilization": 0.42, "resetsAt": 1797000000}}

    def setUp(self):
        self.run = WS.read_json(os.path.join(RUN1, "run.json"))
        self.rows = {a["id"]: WS.read_jsonl(os.path.join(RUN1, a["id"], "requests.jsonl")) for a in self.run["arms"]}

    def test_the_review_s_case_in_an_arm_s_settings_is_refused_in_the_record_and_published(self):
        self.run["arms"][2]["settings"]["pi-cache-keeper"] = dict(self.REVIEW)
        problems = WS.check_record(self.run, self.rows)
        self.assertTrue(any("settings.pi-cache-keeper.rate_limit_info" in p and "quota" in p for p in problems), problems)
        doc = WS.read_json(os.path.join(ROOT, "workday.json"))
        doc["runs"][0]["arms"][2]["settings"]["x"] = dict(self.REVIEW)
        self.assertTrue(any("rate_limit_info" in p for p in WS.check_published(doc)))

    def test_every_name_of_a_quota(self):
        for key in ("rate_limit", "rate_limits", "rateLimitType", "x-ratelimit-remaining-tokens", "anthropic-ratelimit-unified-status",
                    "utilization", "utilisation", "quota", "quotaLeft", "plan_quota", "weekly", "weekly_usage", "seven_day",
                    "five_hour", "fiveHour", "usage_5h", "7d", "used_percent", "usagePercent"):
            self.assertEqual(WS.quota_fields({"settings": {key: 1}}), [f"settings.{key}"], key)

    def test_a_run_s_own_words_are_not_a_quota(self):
        self.assertEqual(WS.quota_fields(self.run), [])
        for key in ("cache_write", "write_by_lifetime", "lifetime_s", "limit", "keepWarmMinutes", "ttl_5m", "compaction"):
            self.assertEqual(WS.quota_fields({key: 1}), [], key)

    def test_in_the_run_s_files_too(self):
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, os.path.basename(RUN1))
            shutil.copytree(RUN1, d)
            self.assertEqual(WS.check_quota_files(d, self.run), [])
            with open(os.path.join(d, "K", "settings.json")) as f:
                settings = json.load(f)
            settings["rate_limit_info"] = self.REVIEW["rate_limit_info"]
            with open(os.path.join(d, "K", "settings.json"), "w") as f:
                json.dump(settings, f)
            problems = WS.check_quota_files(d, self.run)
        self.assertEqual(problems[0], "K/settings.json: rate_limit_info: a plan's quota is never in a run's files")


class TheMain(unittest.TestCase):
    def test_absent_workday_json_is_valid(self):
        self.assertEqual(WS.validate(os.path.join(HERE, "no-such-workday.json")), [])

    def test_calibration_record_and_published_rules(self):
        import importlib.util
        import workday_report as WR
        cal_dir = os.path.join(ROOT, "results", "workday", "2027-01-02-openai-api-gpt-6.2-sol")
        cal, raw_rows = WR.build(cal_dir, ROOT)
        rows = {a: [WR.public_row(r) for r in rs] for a, rs in raw_rows.items()}
        self.assertEqual(cal["comparisons"], [])
        self.assertIsNone(cal["through_provimux"])
        self.assertEqual(WS.check_record(cal, rows), [])

        # check_record refuses comparisons or through_provimux on a calibration run
        bad_comp = copy.deepcopy(cal)
        bad_comp["comparisons"] = [{"arm": "A.2", "against": "A", "usd": -0.30, "pct": -7.55,
                                    "verdict": "not_told_apart", "margin_pct": 10.0}]
        self.assertTrue(any("calibration" in p and "comparisons" in p for p in WS.check_record(bad_comp, rows)))
        bad_tp = copy.deepcopy(cal)
        bad_tp["through_provimux"] = {"arm": "A.2", "against": "A", "usd": -0.30, "pct": -7.55,
                                      "within_margin": True, "colder_breaks": [], "unexplained_misses": 0, "holds": True}
        self.assertTrue(any("calibration" in p and "through_provimux" in p for p in WS.check_record(bad_tp, rows)))

        # Build published workday.json via build_workday.py with the real calibration run
        spec = importlib.util.spec_from_file_location("build_workday", os.path.join(ROOT, "scripts", "build_workday.py"))
        bw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bw)
        doc = bw.build(ROOT)
        doc["generated_at"] = "2027-01-02T18:00:00Z"
        doc["built_from"] = {"repository": bw.REPOSITORY, "commit": "0" * 40, "dirty": False}
        # Replace stored calibration run with freshly built one from WR.build above
        doc["runs"] = [cal if r["id"] == cal["id"] else r for r in doc["runs"]]
        cal_idx = next(i for i, x in enumerate(doc["index"]) if x["run"] == cal["id"])
        self.assertEqual(WS.check_published(doc), [])

        for mut, expected in (
            (lambda d: d["index"][cal_idx].__setitem__("latest", True), "latest, and is a calibration"),
            (lambda d: d["index"][cal_idx].__setitem__("baseline", "A"), "calibration carries a baseline"),
            (lambda d: d["index"][cal_idx].__setitem__("baseline_usd", 4.03), "calibration carries a baseline"),
            (lambda d: d["index"][cal_idx].__setitem__("through_provimux_holds", True), "calibration carries through_provimux_holds"),
            (lambda d: d["index"][cal_idx]["arms"][1].__setitem__("pct", -7.55), "carries pct or verdict"),
            (lambda d: d["index"][cal_idx]["arms"][1].__setitem__("verdict", "not_told_apart"), "carries pct or verdict"),
        ):
            bad = copy.deepcopy(doc)
            mut(bad)
            problems = WS.check_published(bad)
            self.assertTrue(any(expected in p for p in problems), (expected, problems))


if __name__ == "__main__":
    unittest.main()
