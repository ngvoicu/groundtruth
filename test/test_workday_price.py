"""harness/workday_price.py held to providers.dev's API v2 readings contract:
- every one of the 346 worked examples (585 expected fields) in test/fixtures/reading-examples.json
  (`/api/v2/examples.json`), pinned by SHA-256 in harness/reading-examples.pin.json, with zero skips;
- `price_entry` projection across conditional pricing regimes (size tiers >200K/>272K, service tiers,
  date_range, utc_window peak/off-peak, tiered cache-write prices, subscription API-equivalent reference prices,
  listing-only refusal, open-ended promotional condition refusal);
- requirement G0 refusals: active introductory price, open-ended promotional price, dated price change inside
  the run's day or replay window (both key and subscription routes), peak/off-peak utc_window transition inside
  the run's day, stale snapshot past next_change.at, and unknown rates;
- snapshot client (`/api/v2/meta` + `/api/v2/readings/{provider}`, zero `?fresh=` query parameters, single
  no-cache retry on mismatch or HTTP 503, local snapshot folder loading);
- Run 1 (`2026-12-01`) replay to the exact cent from both its stored snapshot and projected API v2 readings.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import copy
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))

import plan as PL  # noqa: E402
import workday as W  # noqa: E402
import workday_price as WP  # noqa: E402
import workday_report as WR  # noqa: E402
import workday_schema as WS  # noqa: E402

PIN = WS.read_json(os.path.join(ROOT, "harness", "reading-examples.pin.json"))
EXAMPLES_PATH = os.path.join(ROOT, PIN["file"])
RUN1 = os.path.join(ROOT, "results", "workday", "2026-12-01-openai-api-gpt-6.2-astra")
DAY1 = W.load_scenario("working-day-1.0")

EVAL_KEYS = {
    "access", "billing", "reference", "reference_ref", "price",
    "input", "output", "cache_read", "cache_write",
    "retention_s", "rely_on_s", "recommended_api", "registration",
    "limits", "output_kinds", "withheld", "conditions",
}
SETTLED_KEYS = {"settled_mode", "billing", "block_ttls", "write_tokens", "write_usd"}
PRICE_INDEX = {"input": 0, "output": 1, "cache_read": 2, "cache_write": 3}


def toks(uncached=0, read=0, write=0, out=0):
    return {"uncached": uncached, "cache_read": read, "cache_write": write, "output": out}


def assert_matches(tc, actual, expected, path):
    """Exact match on primitives and lists; subset match on nested dicts (matching providers.dev's v2 oracle)."""
    if isinstance(expected, dict):
        tc.assertIsInstance(actual, dict, f"{path}: expected dict, got {actual!r}")
        for k, v in expected.items():
            tc.assertIn(k, actual, f"{path}.{k}: missing key")
            assert_matches(tc, actual[k], v, f"{path}.{k}")
    elif isinstance(expected, list):
        tc.assertIsInstance(actual, list, f"{path}: expected list, got {actual!r}")
        tc.assertEqual(len(actual), len(expected), f"{path}: length mismatch {actual!r} != {expected!r}")
        for i, (a, e) in enumerate(zip(actual, expected)):
            assert_matches(tc, a, e, f"{path}[{i}]")
    elif isinstance(expected, bool) or expected is None or isinstance(expected, str):
        tc.assertIs(type(actual), type(expected), f"{path}: type mismatch {actual!r} != {expected!r}")
        tc.assertEqual(actual, expected, f"{path}: {actual!r} != {expected!r}")
    elif isinstance(expected, (int, float)):
        tc.assertIsInstance(actual, (int, float), f"{path}: expected number, got {actual!r}")
        tc.assertNotIsInstance(actual, bool, f"{path}: got bool instead of number")
        tc.assertAlmostEqual(actual, expected, places=12, msg=f"{path}: {actual!r} != {expected!r}")
    else:
        tc.assertEqual(actual, expected, f"{path}: {actual!r} != {expected!r}")


def load_examples_fixture():
    with open(EXAMPLES_PATH, "rb") as f:
        raw = f.read()
    doc = json.loads(raw)
    lookup = {}
    for prov in doc["providers"]:
        for r in prov["readings"]:
            lookup[(prov["provider"], r["model"])] = r
    by_id = {c["id"]: c for c in doc["cases"]}
    return raw, doc, lookup, by_id


class TheExamples(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.doc, cls.lookup, cls.by_id = load_examples_fixture()

    def resolve_case(self, case):
        prov = case["route"]["provider"]
        mod = case["route"]["model"]
        alt = case.get("snapshot")
        if alt is None and case.get("snapshot_case"):
            alt = self.by_id[case["snapshot_case"]]["snapshot"]
        if alt is not None:
            meta = alt["meta"]
            self.assertEqual(meta["contract_version"], 2, case["id"])
            data = alt["data"]
            reading = next(r for r in data["readings"] if r["model"] == mod)
            return reading, meta["generated_at"]
        return self.lookup[(prov, mod)], self.doc["generated_at"]

    def test_the_copy_is_the_pinned_v2_examples(self):
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(), PIN["sha256"],
                         "test/fixtures/reading-examples.json changed: verify the rules, then pin the new copy")
        self.assertEqual(len(self.raw), PIN["bytes"])
        self.assertEqual(self.doc["contract_version"], PIN["contract_version"])
        self.assertEqual(self.doc["dataset_version"], PIN["dataset_version"])
        self.assertEqual(self.doc["generated_at"], PIN["generated_at"])
        self.assertEqual(len(self.doc["cases"]), PIN["cases"])
        self.assertEqual([p["provider"] for p in self.doc["providers"]], self.doc["directory"]["providers"])
        self.assertEqual(len(self.doc["providers"]), 45)

    def test_all_346_v2_worked_examples_with_zero_skips(self):
        evaluated = 0
        asserted_fields = 0
        for case in self.doc["cases"]:
            cid = case["id"]
            with self.subTest(cid):
                reading, generated_at = self.resolve_case(case)
                facts = WP.normalize_facts(case["facts"])
                for k, v in case["facts"].items():
                    self.assertIn(k, PL._FACT_KEYS, f"{cid}: unknown fact {k}")
                    if v is not None:
                        self.assertEqual(facts[k], v, f"{cid}: fact {k}")
                if "body" in case:
                    observed = WP.observe_cache_body(reading, facts, case["body"], case.get("block"))
                    assert_matches(self, facts, observed, f"{cid}.observe_cache_body")
                if "observation" in case and "observed_attempt" in case and "answer" in case:
                    attempt = WP.observe_claude_answer(case["observed_attempt"], case["observation"])
                    settled = WP.settle_claude_write(
                        reading, facts, generated_at, case["answer"], attempt, case.get("total"))
                    for k, want in case["expect"].items():
                        self.assertIn(k, SETTLED_KEYS, f"{cid}: unsupported settled key {k}")
                        assert_matches(self, settled[k], want, f"{cid}.{k}")
                        asserted_fields += 1
                else:
                    eval_facts = dict(facts)
                    unknown_rewrite = False
                    if "forecast" in case and "forecast_block" in case:
                        fc = WP.forecast_claude_block(case["forecast"], case["forecast_block"])
                        unknown_rewrite = bool(fc.get("unknown_rewrite"))
                        if "cache_hint" in fc:
                            eval_facts["cache_hint"] = fc["cache_hint"]
                    got = WP.evaluate_reading(reading, eval_facts, generated_at,
                                              client=case.get("client"), unknown_rewrite=unknown_rewrite)
                    for k, want in case["expect"].items():
                        self.assertIn(k, EVAL_KEYS, f"{cid}: unsupported expect key {k}")
                        actual = got["price"][PRICE_INDEX[k]] if k in PRICE_INDEX else got[k]
                        assert_matches(self, actual, want, f"{cid}.{k}")
                        asserted_fields += 1
                evaluated += 1
        self.assertEqual(evaluated, 346)
        self.assertEqual(asserted_fields, 585)

    def test_price_entry_projects_v2_conditional_regimes(self):
        gen = self.doc["generated_at"]
        # >272K tier + service tiers + ultrafast dated change (2027-03-01)
        astra = WP.price_entry(self.lookup[("openai", "gpt-6.2-astra")], generated_at=gen)
        self.assertEqual(WS.check_shape(astra, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(astra["billing"], "per_use")
        self.assertIsNone(astra["introductory"])
        self.assertIsNone(astra["next_change"])
        self.assertEqual(WP.in_effect(astra, {"input_tokens": 272000, "lifetime": "30m", "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 8, "output": 40, "cache_read": 0.4, "cache_write": 10}, 1800))
        self.assertEqual(WP.in_effect(astra, {"input_tokens": 272001, "lifetime": "12h", "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 16, "output": 60, "cache_read": 0.8, "cache_write": 40}, 43200))
        self.assertEqual(WP.in_effect(astra, {"input_tokens": 1000, "lifetime": "30m", "service_tier": "priority",
                                              "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 16, "output": 80, "cache_read": 0.8, "cache_write": 20}, 1800))
        self.assertEqual(WP.in_effect(astra, {"input_tokens": 1000, "lifetime": "30m", "service_tier": "ultrafast",
                                              "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 24, "output": 120, "cache_read": 1.2, "cache_write": 30}, 1800))
        self.assertEqual(WP.in_effect(astra, {"input_tokens": 1000, "lifetime": "30m", "service_tier": "ultrafast",
                                              "at": "2027-03-01T00:00:00Z"}),
                         ({"input": 48, "output": 240, "cache_read": 2.4, "cache_write": 60}, 1800))

        # >200K input size tier
        gem = WP.price_entry(self.lookup[("google", "gemini-3.1-pro-preview")], generated_at=gen)
        self.assertEqual(WS.check_shape(gem, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(WP.in_effect(gem, {"input_tokens": 200000, "lifetime": None, "at": "2026-12-13T10:00:00Z"})[0],
                         {"input": 2, "output": 12, "cache_read": 0.2, "cache_write": None})
        self.assertEqual(WP.in_effect(gem, {"input_tokens": 200001, "lifetime": None, "at": "2026-12-13T10:00:00Z"})[0],
                         {"input": 4, "output": 18, "cache_read": 0.4, "cache_write": None})

        # Anthropic tiered cache-write prices (5m vs 1h) + >100K Haiku tier
        haiku = WP.price_entry(self.lookup[("anthropic", "claude-haiku-5-5")], generated_at=gen)
        self.assertEqual(WS.check_shape(haiku, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(WP.in_effect(haiku, {"input_tokens": 50000, "lifetime": "5m", "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 0.1, "output": 0.5, "cache_read": 0.01, "cache_write": 0.125}, 300))
        self.assertEqual(WP.in_effect(haiku, {"input_tokens": 100001, "lifetime": "1h", "at": "2026-12-13T10:00:00Z"}),
                         ({"input": 0.5, "output": 2.5, "cache_read": 0.05, "cache_write": 1}, 3600))

        # Subscription API-equivalent reference prices (Claude subscription & Codex)
        csub = WP.price_entry(self.lookup[("claude-subscription", "claude-opus-5-5")], generated_at=gen)
        self.assertEqual(WS.check_shape(csub, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual((csub["billing"], csub["price_from"]), ("reference", "anthropic/claude-opus-5-5"))
        codex = WP.price_entry(self.lookup[("openai-codex", "gpt-6.2-sol")], generated_at=gen)
        self.assertEqual(WS.check_shape(codex, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual((codex["billing"], codex["price_from"]), ("reference", "openai/gpt-6.2-sol"))
        # Unkeyed implicit write rate works with any default lifetime
        self.assertAlmostEqual(WP.price_request(codex, toks(0, 0, 1000, 0), None, "2026-12-13T10:00:00Z"), 0.0025)

        # Active introductory price (Vertex Gemini 3.8 Flash: intro until 2027-01-01)
        flash = WP.price_entry(self.lookup[("google-vertex", "gemini-3.8-flash")], generated_at=gen)
        self.assertEqual(WS.check_shape(flash, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(flash["introductory"], {"list_from": "2027-01-01", "price_in": 0.75, "price_out": 3.75})
        self.assertEqual(WP.in_effect(flash, {"input_tokens": 1000, "lifetime": None, "at": "2026-12-13T10:00:00Z"})[0],
                         {"input": 0.75, "output": 3.75, "cache_read": None, "cache_write": None})
        self.assertEqual(WP.in_effect(flash, {"input_tokens": 1000, "lifetime": None, "at": "2027-01-01T00:00:00Z"})[0],
                         {"input": 1.5, "output": 7.5, "cache_read": 0.15, "cache_write": None})

        # Future dated cache-write addition (Vertex Gemini 4 Neon: 2027-01-12)
        neon = WP.price_entry(self.lookup[("google-vertex", "gemini-4-neon")], generated_at=gen)
        self.assertEqual(WS.check_shape(neon, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(neon["next_change"]["at"], "2027-01-12T00:00:00Z")

        # Open-ended promotional pricing condition refused by G0
        with self.assertRaises(SystemExit) as ctx:
            WP.price_entry(self.lookup[("openai", "gpt-6-astra-healthcare")], generated_at=gen)
        self.assertIn("promotional", str(ctx.exception))

        # Subscription without known reference price refused
        with self.assertRaises(SystemExit):
            WP.price_entry(self.lookup[("alibaba-coding-plan", "kimi-k2.5")], generated_at=gen)

        # Listing-only row (`entry: false`) refused
        listing_only = copy.deepcopy(self.lookup[("openai", "gpt-6.2-astra")])
        listing_only["entry"] = False
        with self.assertRaises(SystemExit):
            WP.price_entry(listing_only, generated_at=gen)


def entry_of(ref, **change):
    e = {"ref": ref, "billing": "per_use", "price_from": None,
         "rates": [{"meter": "input", "lifetime_s": None, "usd_per_million": 2},
                   {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.1},
                   {"meter": "cache_write", "lifetime_s": 1800, "usd_per_million": 2.5},
                   {"meter": "output", "lifetime_s": None, "usd_per_million": 10}],
         "tiers": [], "next_change": None, "introductory": None, "service_tiers": [], "retention": None,
         "cache_short_s": 1800, "cache_long_s": 43200}
    e.update(change)
    return e


DAY = WR.day_bounds("2026-12-01", "Europe/Bucharest")
AT = "2026-12-01T10:00:00.000Z"


class Refusals(unittest.TestCase):
    """Requirement G0: introductory prices, dated changes, and peak-window transitions inside a run."""

    @classmethod
    def setUpClass(cls):
        _, cls.doc, cls.lookup, _ = load_examples_fixture()
        cls.ref = WP.read_reference(RUN1)

    def test_an_introductory_price_in_effect(self):
        e = entry_of("x/intro", introductory={"list_from": "2027-01-01", "price_in": 1, "price_out": 5})
        self.assertIn("introductory", WP.day_refusal(e, *DAY))
        with self.assertRaises(WP.Refused):
            WP.price_request(e, toks(10, 0, 0, 10), 1800, AT)
        # Replay and runner estimate refuse too (both API key and subscription routes)
        arms = [{"id": "A", "as": "A", "write_lifetime_s": {"main": 1800, "side": 1800}, "keep_warm_minutes": 0}]
        with self.assertRaises(WP.Refused):
            WP.replay(self.ref, arms, {"main": e, "side": e}, at=AT)
        prices = {"entries": [e]}
        est = W.estimate(DAY1, prices, {"main": "intro", "side": "intro"}, ["A"], "openai-api", WP._ts(AT))
        self.assertIn("introductory", est["refused"])
        self.assertFalse(W.guard_ceiling("openai-api", 500.0, est, go=True)[1])
        self.assertFalse(W.guard_ceiling("claude-subscription", None, est, go=True)[1])
        # Over before the day: the list price holds all day
        past = entry_of("x/intro", introductory={"list_from": "2026-11-01", "price_in": 1, "price_out": 5})
        self.assertIsNone(WP.day_refusal(past, *DAY))

    def test_v2_introductory_and_promotional_readings_refused(self):
        flash_r = self.lookup[("google-vertex", "gemini-3.8-flash")]
        dec13 = WR.day_bounds("2026-12-13", "Europe/Bucharest")
        jan02 = WR.day_bounds("2027-01-02", "Europe/Bucharest")
        self.assertIn("introductory", WP.reading_day_refusal(flash_r, *dec13, generated_at=self.doc["generated_at"]))
        self.assertIsNone(WP.reading_day_refusal(flash_r, *jan02, generated_at="2027-01-02T00:00:00Z"))
        hc_r = self.lookup[("openai", "gpt-6-astra-healthcare")]
        self.assertIn("promotional", WP.reading_day_refusal(hc_r, *dec13, generated_at=self.doc["generated_at"]))

    def test_a_dated_change_inside_the_day_or_replay_window(self):
        change = {"at": "2026-12-01T15:00:00Z", "rates": entry_of("x")["rates"], "tiers": None}
        changing = entry_of("x/change", next_change=change)
        self.assertIn("inside the run's day", WP.day_refusal(changing, *DAY))
        # Replay starts at 09:00Z (6h BEFORE the 15:00Z change) and spans ~9h -> MUST refuse under G0!
        arms = [{"id": "A", "as": "A", "write_lifetime_s": {"main": 1800, "side": 1800}, "keep_warm_minutes": 0}]
        with self.assertRaises(WP.Refused) as ctx:
            WP.replay(self.ref, arms, {"main": changing, "side": changing}, at="2026-12-01T09:00:00Z")
        self.assertIn("inside the run's day", str(ctx.exception))
        # W.estimate catches changes anywhere on the run's local day even for a short window
        est = W.estimate(DAY1, {"entries": [changing]}, {"main": "change", "side": "change"},
                         ["A"], "openai-api", WP._ts("2026-12-01T06:00:00Z"))
        self.assertIn("inside the run's day", est["refused"])
        self.assertFalse(W.guard_ceiling("openai-api", 500.0, est, go=True)[1])
        # After the change took effect: price_request refuses stale snapshot
        with self.assertRaises(WP.Refused):
            WP.price_request(changing, toks(1000, 0, 0, 0), 1800, "2026-12-01T16:00:00Z")
        # Future change outside the run day is allowed
        later = dict(change, at="2026-12-20T00:00:00Z")
        e = entry_of("x/later", next_change=later)
        self.assertIsNone(WP.day_refusal(e, *DAY))
        self.assertAlmostEqual(WP.price_request(e, toks(1000, 0, 0, 0), 1800, AT), 1000 * 2 / 1e6)
        # Service-tier dated change inside the run day is also refused
        tier_change = entry_of("x/tier", service_tiers=[{"value": "priority", "rates": [], "tiers": [],
                                                          "next_change": change}])
        self.assertIsNotNone(WP.day_refusal(tier_change, *DAY))
        # Real v2 reading: openai/gpt-6.2-astra ultrafast changes on 2027-03-01T00:00:00Z (02:00 EET)
        astra_r = self.lookup[("openai", "gpt-6.2-astra")]
        self.assertIsNone(WP.reading_day_refusal(astra_r, *WR.day_bounds("2026-12-13", "Europe/Bucharest"),
                                                 generated_at=self.doc["generated_at"]))
        self.assertIn("2027-03-01T00:00:00Z",
                      WP.reading_day_refusal(astra_r, *WR.day_bounds("2027-03-01", "Europe/Bucharest"),
                                             generated_at=self.doc["generated_at"]))

    def test_utc_window_peak_transition_inside_weekday_run_refused(self):
        ds_r = self.lookup[("deepseek", "deepseek-v4-pro")]
        # Verify Monday 2026-12-14 has a peak transition (01:00Z) inside the day -> refused
        mon = WR.day_bounds("2026-12-14", "Europe/Bucharest")
        self.assertIn("inside the run's day", WP.reading_day_refusal(ds_r, *mon, generated_at="2026-12-14T00:00:00Z"))
        ds_mon = WP.price_entry(ds_r, generated_at="2026-12-14T00:00:00Z")
        self.assertEqual(ds_mon["next_change"]["at"], "2026-12-14T01:00:00Z")
        self.assertIn("inside the run's day", WP.day_refusal(ds_mon, *mon))
        # Sunday 2026-12-13 is off-peak all day (2026-12-12T22:00Z .. 2026-12-13T22:00Z) -> accepted on Sunday
        sun = WR.day_bounds("2026-12-13", "Europe/Bucharest")
        self.assertIsNone(WP.reading_day_refusal(ds_r, *sun, generated_at="2026-12-13T00:00:00Z"))
        ds_sun = WP.price_entry(ds_r, generated_at="2026-12-13T00:00:00Z")
        self.assertEqual(ds_sun["next_change"]["at"], "2026-12-14T01:00:00Z")
        self.assertIsNone(WP.day_refusal(ds_sun, *sun))

    def test_a_price_a_rule_leaves_unknown(self):
        e = entry_of("x/nowrite", rates=[r for r in entry_of("x")["rates"] if r["meter"] != "cache_read"])
        self.assertAlmostEqual(WP.price_request(e, toks(10, 0, 0, 0), 1800, AT), 10 * 2 / 1e6)
        with self.assertRaises(WP.Refused):
            WP.price_request(e, toks(10, 500, 0, 0), 1800, AT)
        with self.assertRaises(WP.Refused):
            WP.price_request(entry_of("x"), toks(0, 0, 100, 0), 43200, AT)   # no 12-hour write priced
        with self.assertRaises(WP.Refused):
            WP.price_request(entry_of("x"), toks(10, 0, 0, 0), 1800, AT, service_tier="flex")

    def test_the_report_refuses_a_run_whose_price_changes_that_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"),
                        os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(RUN1))
            shutil.copytree(RUN1, run_dir)
            prices = WS.read_json(os.path.join(run_dir, "prices.json"))
            prices["entries"][0]["next_change"] = {"at": "2026-12-01T16:00:00Z", "rates": prices["entries"][0]["rates"],
                                                   "tiers": None}
            with open(os.path.join(run_dir, "prices.json"), "w") as f:
                json.dump(prices, f)
            with self.assertRaises(SystemExit) as e:
                WR.build(run_dir, root)
            self.assertIn("inside the run's day", str(e.exception))
            record = copy.deepcopy(WS.read_json(os.path.join(RUN1, "run.json")))
            record["prices"] = prices
            rows = {a["id"]: WS.read_jsonl(os.path.join(RUN1, a["id"], "requests.jsonl")) for a in record["arms"]}
            self.assertTrue(any("inside the run's day" in p for p in WS.check_record(record, rows)))


class TheSnapshot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.doc, cls.lookup, _ = load_examples_fixture()

    def test_fetch_reading_retries_once_without_query_params_on_skew_and_503(self):
        astra = self.lookup[("openai", "gpt-6.2-astra")]
        calls = []

        def fake_get(path, fresh):
            calls.append((path, fresh))
            self.assertNotIn("?fresh=", path)
            self.assertNotIn("&fresh=", path)
            if path == "/api/v2/meta":
                ver = "v1" if not fresh else "v2"
                gen = "2026-12-07T10:00:00Z" if not fresh else "2026-12-07T11:00:00Z"
                return {"contract_version": 2, "dataset_version": ver, "generated_at": gen,
                        "directory": {"providers": ["openai"]}}, ver
            if path == "/api/v2/readings/openai":
                if not fresh:
                    # Simulate publication rollover mismatch
                    return {"meta": {"contract_version": 2, "dataset_version": "v2",
                                     "generated_at": "2026-12-07T11:00:00Z"},
                            "data": {"provider": "openai", "readings": [astra]}}, "v2"
                return {"meta": {"contract_version": 2, "dataset_version": "v2",
                                 "generated_at": "2026-12-07T11:00:00Z"},
                        "data": {"provider": "openai", "readings": [astra]}}, "v2"
            raise AssertionError(f"unexpected path {path}")

        meta, readings = WP.fetch_reading("openai", get=fake_get)
        self.assertEqual(meta["dataset_version"], "v2")
        self.assertEqual(len(readings), 1)
        self.assertEqual(calls, [
            ("/api/v2/meta", False),
            ("/api/v2/readings/openai", False),
            ("/api/v2/meta", True),
            ("/api/v2/readings/openai", True),
        ])

        # HTTP 503 also triggers a single fresh retry
        seen_503 = []

        def fake_503(path, fresh):
            seen_503.append((path, fresh))
            if not fresh and path.startswith("/api/v2/readings/"):
                raise urllib.error.HTTPError(path, 503, "Unavailable", {}, io.BytesIO(b""))
            if path == "/api/v2/meta":
                return {"contract_version": 2, "dataset_version": "v2", "generated_at": "2026-12-07T11:00:00Z",
                        "directory": {"providers": ["openai"]}}, "v2"
            return {"meta": {"contract_version": 2, "dataset_version": "v2", "generated_at": "2026-12-07T11:00:00Z"},
                    "data": {"provider": "openai", "readings": [astra]}}, "v2"

        meta2, _ = WP.fetch_reading("openai", get=fake_503)
        self.assertEqual(meta2["dataset_version"], "v2")
        self.assertEqual(len(seen_503), 4)

    def test_fetch_reading_rejects_bad_contract_version_and_persistent_skew(self):
        with self.assertRaises(PL.SiteDataError):
            WP.fetch_reading("openai", get=lambda p, f: ({"contract_version": 1, "dataset_version": "x"}, "x"))

        def always_skewed(path, fresh):
            if path == "/api/v2/meta":
                return {"contract_version": 2, "dataset_version": "v1", "generated_at": "2026-12-07T10:00:00Z",
                        "directory": {"providers": ["openai"]}}, "v1"
            return {"meta": {"contract_version": 2, "dataset_version": "v1", "generated_at": "2026-12-07T11:00:00Z"},
                    "data": {"provider": "openai", "readings": []}}, "v1"

        with self.assertRaises(PL.SiteDataError):
            WP.fetch_reading("openai", get=always_skewed)

    def test_load_reading_and_offline_snapshot(self):
        opus = self.lookup[("anthropic", "claude-opus-5-5")]
        haiku = self.lookup[("anthropic", "claude-haiku-5-5")]
        with tempfile.TemporaryDirectory() as tmp:
            v2 = os.path.join(tmp, "v2")
            os.makedirs(os.path.join(v2, "readings"))
            snap_meta = {"contract_version": 2, "dataset_version": "snap1", "generated_at": "2026-12-07T11:32:03.430Z"}
            with open(os.path.join(v2, "meta.json"), "w") as f:
                json.dump({**snap_meta, "directory": {"providers": ["anthropic"], "pi_routes": []}}, f)
            with open(os.path.join(v2, "readings", "anthropic.json"), "w") as f:
                json.dump({"meta": snap_meta, "data": {"provider": "anthropic", "readings": [opus, haiku]}}, f)
            out = WP.snapshot("anthropic-api", ["claude-opus-5-5", "claude-haiku-5-5"], site_data=tmp)
            self.assertEqual(out["source"], "https://providers.dev/api/v2/readings/anthropic")
            self.assertEqual(out["dataset_version"], "snap1")
            self.assertEqual(out["generated_at"], "2026-12-07T11:32:03Z")
            self.assertEqual([e["ref"] for e in out["entries"]],
                             ["anthropic/claude-opus-5-5", "anthropic/claude-haiku-5-5"])
            for e in out["entries"]:
                self.assertEqual(WS.check_shape(e, "workday-run-1", "#/$defs/price_entry"), [])
            # Skewed local reading stops immediately
            with open(os.path.join(v2, "readings", "anthropic.json"), "w") as f:
                json.dump({"meta": {**snap_meta, "dataset_version": "other"},
                           "data": {"provider": "anthropic", "readings": [opus]}}, f)
            with self.assertRaises(PL.SiteDataError):
                WP.snapshot("anthropic-api", ["claude-opus-5-5"], site_data=v2)

    def test_a_v2_reading_as_the_api_answers_it(self):
        astra_r = self.lookup[("openai", "gpt-6.2-astra")]
        e = WP.price_entry(astra_r, generated_at=self.doc["generated_at"])
        self.assertEqual(WS.check_shape(e, "workday-run-1", "#/$defs/price_entry"), [])
        self.assertEqual(len(e["rates"]), 5)                       # web_search is in rates.other, not text
        self.assertEqual(WP.in_effect(e, {"input_tokens": 300000, "lifetime": "12h", "service_tier": None, "at": AT}),
                         ({"input": 16, "output": 60, "cache_read": 0.8, "cache_write": 40}, 43200))
        self.assertEqual(WP.lifetime_in_effect(e, None, None), (1800, "default"))
        self.assertEqual(WP.safe_lifetime(e, 43200), 43200)


# --- the dry run's price: the reference replayed (section 3.4) ------------------------------------------------------

def row(at_s, step, tokens, kind="work", outcome="hit", trigger=None, took=5, session="main"):
    return {"at": at_s, "done": at_s + took, "session": session, "step": step, "kind": kind, "trigger": trigger,
            "tokens": tokens, "outcome": outcome, "entry": "openai/gpt-6.2-astra", "write_lifetime_s": 1800}


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ref = WP.read_reference(RUN1)
        cls.entries = {x["ref"]: x for x in cls.ref["prices"]["entries"]}
        cls.astra = cls.entries["openai/gpt-6.2-astra"]
        cls.run1_at = "2026-12-01T09:00:00Z"
        _, cls.doc, cls.lookup, _ = load_examples_fixture()

    def arms(self, lifetime_s=1800, kw=240):
        return [{"id": a, "as": a, "write_lifetime_s": {"main": lifetime_s, "side": lifetime_s},
                 "keep_warm_minutes": kw if a in ("K", "KP") else 0} for a in ("A", "N", "K", "KP")]

    def target(self, short_s=1800):
        t = {r: copy.deepcopy(self.entries[f"openai/{m}"]) for r, m in (("main", "gpt-6.2-astra"), ("side", "gpt-6.2-sol"))}
        for e in t.values():
            e["cache_short_s"] = short_s
        return t

    def test_run_1_replayed_at_its_own_prices_is_run_1(self):
        out = WP.replay(self.ref, self.arms(), self.target(), at=self.run1_at)
        record = WS.read_json(os.path.join(RUN1, "run.json"))
        for a in record["arms"]:
            if a["totals"] is None:
                continue
            with self.subTest(a["id"]):
                self.assertAlmostEqual(out[a["id"]]["expected"], a["totals"]["usd"], places=5)
        self.assertEqual([round(out[a]["expected"], 2) for a in ("A", "N", "K", "KP")], [12.74, 8.59, 7.39, 8.91])
        # K's own rule, on run 1's lifetime and prices, sends as many refreshes as K sent that day
        self.assertEqual(out["K"]["refreshes"], {"expected": 11, "ceiling": 11})
        self.assertEqual(out["A"]["cold"], {"expected": 3, "ceiling": 3})

    def test_run_1_replayed_from_v2_readings_matches_exact_cent(self):
        gen = self.doc["generated_at"]
        v2_target = {
            "main": WP.price_entry(self.lookup[("openai", "gpt-6.2-astra")], generated_at=gen),
            "side": WP.price_entry(self.lookup[("openai", "gpt-6.2-sol")], generated_at=gen),
        }
        out = WP.replay(self.ref, self.arms(), v2_target, at=self.run1_at)
        record = WS.read_json(os.path.join(RUN1, "run.json"))
        for a in record["arms"]:
            if a["totals"] is None:
                continue
            with self.subTest(a["id"]):
                self.assertAlmostEqual(out[a["id"]]["expected"], a["totals"]["usd"], places=5)
        self.assertEqual([round(out[a]["expected"], 2) for a in ("A", "N", "K", "KP")], [12.74, 8.59, 7.39, 8.91])

    def test_the_ceiling_is_never_below_the_expected(self):
        for short in (150, 300, 1200, 1800, 3600):
            out = WP.replay(self.ref, self.arms(), self.target(short), at=self.run1_at)
            for a, v in out.items():
                with self.subTest(short=short, arm=a):
                    self.assertGreaterEqual(v["ceiling"] + 1e-9, v["expected"])

    def test_a_lifetime_shorter_than_the_reference_cools_the_gaps_longer_than_it(self):
        out = WP.replay(self.ref, self.arms(), self.target(300), at=self.run1_at)
        self.assertGreater(out["A"]["cold"]["expected"], 30)
        self.assertGreater(out["A"]["expected"], 4 * 12.74 * 0.9)
        # the keeper's refreshes by its rule: far more than run 1's 11, and only the gaps its limits leave go cold
        self.assertGreater(out["K"]["refreshes"]["expected"], 100)
        self.assertLess(out["K"]["cold"]["ceiling"], 6)
        self.assertLess(out["K"]["ceiling"], out["A"]["expected"] / 3)

    def test_an_unknown_lifetime_cools_every_request_in_the_ceiling(self):
        t = self.target()
        for e in t.values():
            e["cache_short_s"] = None
        out = WP.replay(self.ref, self.arms(), t, at=self.run1_at)
        self.assertAlmostEqual(out["A"]["expected"], 12.738581, places=5)
        self.assertGreater(out["A"]["ceiling"], 100)
        self.assertEqual(out["K"]["refreshes"]["ceiling"], 0)

    def test_an_arm_the_reference_lacks_is_refused_unless_mapped(self):
        with self.assertRaises(SystemExit):
            WP.replay(self.ref, [{"id": "C", "as": "C", "write_lifetime_s": {"main": 1800, "side": 1800}}],
                      self.target(), at=self.run1_at)


class TheKeepersRule(unittest.TestCase):
    """pi-cache-keeper 0.12's keep-warm, as the replay models it (keep-warm.ts: warmLeadMs, warmBudget, wantsWarm)."""

    @classmethod
    def setUpClass(cls):
        ref = WP.read_reference(RUN1)
        cls.astra = next(x for x in ref["prices"]["entries"] if x["ref"] == "openai/gpt-6.2-astra")

    def test_the_lead_before_expiry(self):
        self.assertEqual([WP.warm_lead_s(s) for s in (150, 300, 1800, 3600)], [25, 25, 90, 180])

    def test_as_many_refreshes_as_one_miss_pays_for(self):
        # K's log of 2026-12-01: a miss of 127,794 tokens is $1.2268; a refresh $0.0512 with its one output token
        self.assertEqual(WP.refresh_limit(self.astra, 127794, 1800, "2026-12-01T09:00:00Z"), 23)
        # whatever the context's size, about the write price over the read price, less one
        for n in (20000, 60000, 200000):
            self.assertIn(WP.refresh_limit(self.astra, n, 1800, "2026-12-01T09:00:00Z"), (23, 24))
        # above 272,000 tokens the dearer tier's rates
        self.assertIn(WP.refresh_limit(self.astra, 300000, 1800, "2026-12-01T09:00:00Z"), (23, 24))

    def test_run_1_s_lunch(self):
        # 136 minutes on a 30-minute cache: K refreshed four times (13:12, 13:41, 14:09, 14:38 UTC), each 28.5 min apart
        t = WP.refresh_times(0, 136 * 60, 1800, 240, 23)
        self.assertEqual(t, [1710, 3420, 5130, 6840])

    def test_the_limit_and_the_window_end_warming(self):
        self.assertEqual(len(WP.refresh_times(0, 10 * 3600, 300, 240, 5)), 5)
        t = WP.refresh_times(0, 10 * 3600, 1800, 240, 99)
        self.assertGreaterEqual(t[-1] + 1800, 240 * 60)
        self.assertLess(t[-2] + 1800, 240 * 60)
        self.assertEqual(WP.refresh_times(0, 3600, 1800, 0, 23), [])
        self.assertEqual(WP.refresh_times(0, 3600, None, 240, 23), [])
        self.assertEqual(WP.refresh_times(0, 1700, 1800, 240, 23), [])

    def target(self, short_s):
        e = copy.deepcopy(self.astra)
        e["cache_short_s"] = short_s
        return {"entry": e, "write_lifetime_s": 1800, "lifetime_s": short_s}

    def test_no_refresh_while_a_step_runs_nor_after_a_compaction(self):
        tok = {"uncached": 0, "cache_read": 50000, "cache_write": 500, "output": 100}
        life = lambda r: 1800  # noqa: E731
        # one step whose tool ran 20 minutes, on a 5-minute cache: Pi was busy, nothing refreshed it
        rows = [row(0, "s1", tok, outcome="first"), row(1205, "s1", tok)]
        _, _, n = WP._session(rows, self.target(300), life, 240, "2026-12-01T09:00:00Z")
        self.assertEqual((n["ceiling"]["refreshes"], n["ceiling"]["cold"]), (0, 1))
        # the same 20 minutes between two steps: refreshed, warm
        rows = [row(0, "s1", tok, outcome="first"), row(1205, "s2", tok)]
        _, _, n = WP._session(rows, self.target(300), life, 240, "2026-12-01T09:00:00Z")
        self.assertEqual((n["ceiling"]["refreshes"], n["ceiling"]["cold"]), (4, 0))
        # after a compaction the extension holds no request to re-send
        rows = [row(0, "s1", tok, outcome="first"), row(10, None, tok, kind="compaction", trigger="full"),
                row(1215, "s2", tok, outcome="rewrite")]
        _, _, n = WP._session(rows, self.target(300), life, 240, "2026-12-01T09:00:00Z")
        self.assertEqual((n["ceiling"]["refreshes"], n["ceiling"]["cold"]), (0, 1))

    def test_a_compaction_before_expiry_stays_warm(self):
        tok = {"uncached": 0, "cache_read": 150000, "cache_write": 500, "output": 1000}
        rows = [row(0, "s1", tok, outcome="first"), row(1780, None, tok, kind="compaction", trigger="expiry")]
        _, _, n = WP._session(rows, self.target(300), lambda r: 1800, 0, "2026-12-01T09:00:00Z")
        self.assertEqual(n["ceiling"]["cold"], 0)

    def test_the_session_s_last_idle_time_is_kept_warm_to_the_day_s_end(self):
        tok = {"uncached": 0, "cache_read": 50000, "cache_write": 500, "output": 100}
        rows = [row(0, "s1", tok, outcome="first")]
        _, c, n = WP._session(rows, self.target(1800), lambda r: 1800, 240, "2026-12-01T09:00:00Z", end_ts=3 * 3600)
        self.assertEqual(n["ceiling"]["refreshes"], 6)


if __name__ == "__main__":
    unittest.main()
