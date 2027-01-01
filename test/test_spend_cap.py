"""Offline tests for the atomic pre-request cumulative $50 spend cap on paid `google-api` runs.

Covers:
- exact Gemini API pricing table & fail-closed refusal for unpriced models and invalid caps;
- pre-request conservative reservation and refusal BEFORE HTTP (proving 0 requests sent past cap, ledger untouched);
- settlement from conservative reservation -> exact metered cost (uncached input + cached read discount + output/thoughts);
- fail-safe retention of worst-case reservation on missing usage, HTTP error, exception, or cut-off stream;
- concurrent multi-thread and multi-process safety under `fcntl.flock`;
- post-smoke campaign recalculation matching `.specs/google-gemini4-ultra/cost.py` (500 tok -> $44.47 vs 2000 tok -> $51.35);
- `parity.Window` & `parity.go` integration on `google-api`, and confirmation `google-ai-ultra` stays on its $0 day rule.
"""
import contextlib
import datetime as dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import spend_cap as SC  # noqa: E402

# A UTC day the price table covers, for every ledger that reserves: the real clock passes SC.TARIFF_LAST_DAY.
PRICED_DAY = dt.date(2026, 12, 20)


class PricingAndMath(unittest.TestCase):
    def test_exact_pricing_and_worst_case(self):
        # 24,000 prompt + 500 output worst case (matches .specs/google-gemini4-ultra/cost.py)
        self.assertAlmostEqual(SC.worst_case_request_usd("gemini-4-hydrogen", 24_000, 500), 0.03975, places=8)
        self.assertAlmostEqual(SC.worst_case_request_usd("gemini-4-neon", 24_000, 500), 0.0795, places=8)
        self.assertAlmostEqual(SC.worst_case_request_usd("gemini-4-carbon", 24_000, 500), 0.1060, places=8)
        # Prefix normalization works for google/, models/, provimux/
        self.assertEqual(SC.worst_case_request_usd("google/gemini-4-neon", 24_000, 500),
                         SC.worst_case_request_usd("gemini-4-neon", 24_000, 500))
        self.assertEqual(SC.worst_case_request_usd("models/gemini-4-carbon", 24_000, 500),
                         SC.worst_case_request_usd("gemini-4-carbon", 24_000, 500))

    def test_fail_closed_unpriced_model_and_invalid_cap(self):
        for bad_model in ("gemini-4-unknown", "gemini-4-argon", "gpt-6.2-sol", "", None):
            with self.assertRaises(SC.UnpricedModelError):
                SC.worst_case_request_usd(bad_model, 24_000, 500)
        for bad_cap in (0, 0.0, -5, float("nan"), float("inf"), float("-inf"), "abc", True, False, None):
            with self.assertRaises(ValueError):
                SC.parse_max_spend_usd(bad_cap)

    def test_metered_cost_all_usage_shapes_with_cached_discount_and_thoughts(self):
        # 24,013 total prompt, 21,959 cached => 2,054 uncached; 1 candidate + 37 thoughts = 38 output
        expected_neon = (2054 * 3.00 + 21959 * 0.15 + 38 * 15.00) / 1_000_000
        shapes = [
            {"promptTokenCount": 24013, "cachedContentTokenCount": 21959,
             "candidatesTokenCount": 1, "thoughtsTokenCount": 37},
            {"total_input_tokens": 24013, "total_cached_tokens": 21959,
             "total_output_tokens": 1, "total_thought_tokens": 37},
            {"input": 24013, "cache_read": 21959, "output": 38, "thoughts": 37},
            {"promptTokens": 24013, "cachedTokens": 21959, "outputTokens": 38, "thoughtTokens": 37},
            {"prompt": 24013, "cached": 21959, "output": 38, "thoughts": 37},
        ]
        for u in shapes:
            got = SC.metered_request_usd("gemini-4-neon", u)
            self.assertAlmostEqual(got, expected_neon, places=10, msg=str(u))

    def test_post_smoke_campaign_recalculation_matches_cost_model(self):
        p500 = SC.project_campaign_cost(probe_out_tokens=500, pi_out_tokens=500)
        self.assertEqual(p500["smokes_worst_usd"], 0.90)
        self.assertEqual(p500["ladders_worst_usd"], 19.60)
        self.assertEqual(p500["windows_worst_usd"], 23.97)
        self.assertEqual(p500["worst_case_usd"], 44.47)
        self.assertEqual(p500["expected_usd"], 28.51)
        self.assertTrue(p500["within_cap"])
        self.assertEqual(p500["over_cap_usd"], 0.0)

        p2000 = SC.project_campaign_cost(probe_out_tokens=500, pi_out_tokens=2000)
        self.assertEqual(p2000["windows_worst_usd"], 30.86)
        self.assertEqual(p2000["worst_case_usd"], 51.35)
        self.assertFalse(p2000["within_cap"])
        self.assertEqual(p2000["over_cap_usd"], 1.35)

        # CLI `project` subcommand exits 0 when within cap and 3 when over cap
        out_ok = io.StringIO()
        with contextlib.redirect_stdout(out_ok):
            self.assertEqual(SC.main(["project", "--probe-out", "500", "--pi-out", "500"]), 0)
        self.assertIn("$44.47", out_ok.getvalue())
        self.assertIn("WITHIN CAP", out_ok.getvalue())

        out_over = io.StringIO()
        with contextlib.redirect_stdout(out_over):
            self.assertEqual(SC.main(["project", "--probe-out", "500", "--pi-out", "2000"]), 3)
        self.assertIn("$51.35", out_over.getvalue())
        self.assertIn("OVER CAP by $1.35", out_over.getvalue())


class GeminiHelium(unittest.TestCase):
    """Gemini Helium (gemini-helium, 2026-12-18): Google's Standard paid tier, the same table in both languages, the
    campaign's verification set, and projections only when named."""

    def test_the_tariff_and_its_spellings(self):
        self.assertEqual(SC.gemini_prices("gemini-helium"), {"input": 1.50, "cache_read": 0.075, "output": 7.50})
        for spelling in ("models/gemini-helium", "google/gemini-helium", "provimux/gemini-helium"):
            self.assertEqual(SC.gemini_prices(spelling), SC.gemini_prices("gemini-helium"), spelling)
        for other in ("gemini-4-helium", "google/gemini-4-helium", "gemini-helium-latest",
                      "~google/gemini-helium-latest"):
            with self.subTest(other=other), self.assertRaises(SC.UnpricedModelError):
                SC.gemini_prices(other)

    def test_the_full_hold_covers_any_split_of_the_unified_window(self):
        hold = SC.worst_case_request_usd("gemini-helium", SC.MAX_INPUT_TOKENS, SC.MAX_OUTPUT_TOKENS)
        self.assertEqual(hold, 2.064384)
        for out in (0, 1, 16, 500, SC.MAX_OUTPUT_TOKENS):
            self.assertLessEqual(SC.worst_case_request_usd("gemini-helium", SC.MAX_INPUT_TOKENS - out, out), hold)
        usage = {"promptTokenCount": 24013, "cachedContentTokenCount": 21959, "candidatesTokenCount": 1,
                 "thoughtsTokenCount": 37, "totalTokenCount": 24051}
        self.assertAlmostEqual(SC.metered_request_usd("gemini-helium", usage),
                               (2054 * 1.50 + 21959 * 0.075 + 38 * 7.50) / 1_000_000, places=10)

    def test_preflight_reserve_and_settle_on_a_scratch_ledger(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = SC.SpendLedger(os.path.join(d, "parity", "google-api-budget.jsonl"), max_spend_usd=50.0,
                                    today=PRICED_DAY)
            self.assertEqual(ledger.check_allowed("gemini-helium", SC.MAX_INPUT_TOKENS, SC.MAX_OUTPUT_TOKENS),
                             2.064384)
            self.assertFalse(os.path.exists(ledger.path))  # a check writes nothing
            res = ledger.reserve("gemini-helium", SC.MAX_INPUT_TOKENS, SC.MAX_OUTPUT_TOKENS)
            self.assertEqual(ledger.status()["in_flight_reserved_usd"], 2.064384)
            ledger.settle(res.id, model="gemini-helium", complete=True,
                          usage={"promptTokenCount": 24013, "cachedContentTokenCount": 21959,
                                 "candidatesTokenCount": 1, "thoughtsTokenCount": 37, "totalTokenCount": 24051})
            st = ledger.status()
            self.assertEqual((st["open_reservations"], st["settled_count"]), (0, 1))
            self.assertAlmostEqual(st["committed_usd"], (2054 * 1.50 + 21959 * 0.075 + 38 * 7.50) / 1_000_000,
                                   places=10)
            tight = SC.SpendLedger(ledger.path, max_spend_usd=2.0, today=PRICED_DAY)
            with self.assertRaises(SC.BudgetCapExceeded):
                tight.check_allowed("gemini-helium", SC.MAX_INPUT_TOKENS, SC.MAX_OUTPUT_TOKENS)

    def test_projected_only_when_named(self):
        self.assertEqual(SC.COST_PLAN_MODELS, ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"))
        self.assertEqual(SC.CAMPAIGN_MODELS, SC.COST_PLAN_MODELS + ("gemini-helium",))
        self.assertEqual(SC.project_campaign_cost()["models"], list(SC.COST_PLAN_MODELS))  # cost.py's $44.47 plan
        helium = SC.project_campaign_cost(models=["gemini-helium"])
        self.assertEqual((helium["worst_case_usd"], helium["expected_usd"], helium["within_cap"]), (7.85, 5.03, True))
        pair = SC.project_campaign_cost(models=["gemini-4-hydrogen", "gemini-helium"])
        self.assertEqual((pair["worst_case_usd"], pair["expected_usd"]), (15.69, 10.06))
        every = SC.project_campaign_cost(models=SC.CAMPAIGN_MODELS)
        self.assertEqual((every["worst_case_usd"], every["expected_usd"], every["within_cap"], every["over_cap_usd"]),
                         (52.31, 33.54, False, 2.31))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(SC.main(["project", "--models", "gemini-helium"]), 0)
        self.assertIn("campaign projection (gemini-helium; probe_out=500, pi_out=500, expected_out=150): "
                      "worst $7.85 / expected $5.03", out.getvalue())


class TheTariffsLastDay(unittest.TestCase):
    """From 2027-01-12 Google bills cache writes at 1.25x the input rate: nothing is reserved at the old prices."""

    def test_nothing_is_reserved_after_it(self):
        self.assertIsNone(SC.check_tariff(dt.date(2027, 1, 11)))
        with self.assertRaisesRegex(SC.UnpricedModelError, "1.25x the input rate"):
            SC.check_tariff(dt.date(2027, 1, 12))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "budget.jsonl")
            held = SC.SpendLedger(path, today=dt.date(2027, 1, 11)).reserve("gemini-4-neon", 22_700, 16)
            after = SC.SpendLedger(path, today=dt.date(2027, 1, 12))
            before = Path(path).read_bytes()
            for model in SC.CAMPAIGN_MODELS:
                for call in (after.check_allowed, after.reserve):
                    with self.assertRaisesRegex(SC.UnpricedModelError, "hold through 2027-01-11"):
                        call(model, 1, 1)
            self.assertEqual(Path(path).read_bytes(), before)
            # a request reserved on the last day still settles at what it used
            usage = {"promptTokenCount": 22700, "thoughtsTokenCount": 16, "totalTokenCount": 22716}
            self.assertEqual(after.settle(held.id, usage=usage)["reason"], "metered")

    def test_a_ledger_given_no_day_reads_the_utc_clock(self):
        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return cls.at.astimezone(tz)

        with tempfile.TemporaryDirectory() as d, mock.patch.object(dt, "datetime", Clock):
            ledger = SC.SpendLedger(os.path.join(d, "budget.jsonl"))
            Clock.at = Clock.fromisoformat("2027-01-12T01:59:59+02:00")  # still the 11th in UTC
            ledger.reserve("gemini-4-neon", 1, 1)
            Clock.at = Clock.fromisoformat("2027-01-11T19:00:00-05:00")  # already the 12th in UTC
            with self.assertRaisesRegex(SC.UnpricedModelError, "hold through 2027-01-11"):
                ledger.reserve("gemini-4-neon", 1, 1)


class LedgerAtomicityAndFailSafe(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gt-spend-cap-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.budget = os.path.join(self.tmp, "budget.jsonl")

    def test_reserve_refusal_leaves_ledger_unchanged(self):
        led = SC.SpendLedger(self.budget, max_spend_usd=0.15, today=PRICED_DAY)
        # 1st neon request: worst-case reserve at 24000+500 = $0.0795 <= $0.15
        r1 = led.reserve("gemini-4-neon", 24_000, 500)
        self.assertAlmostEqual(r1.reserve_usd, 0.0795, places=8)
        # 2nd in-flight request: 0.0795 + 0.0795 = $0.1590 > $0.15 -> refused!
        with open(self.budget, "rb") as f:
            before_bytes = f.read()
        with self.assertRaises(SC.BudgetCapExceeded) as ctx:
            led.reserve("gemini-4-neon", 24_000, 500)
        with open(self.budget, "rb") as f:
            self.assertEqual(f.read(), before_bytes)
        msg = str(ctx.exception)
        self.assertIn("committed $0.0000", msg)
        self.assertIn("in-flight reserved $0.0795", msg)
        self.assertIn("cap $0.15", msg)

        # Once r1 settles to cached warm usage ($0.01002585), headroom frees up for r2!
        s1 = led.settle(r1.id, usage={"promptTokenCount": 24013, "cachedContentTokenCount": 21959,
                                      "candidatesTokenCount": 1, "thoughtsTokenCount": 37, "totalTokenCount": 24051},
                        complete=True)
        self.assertFalse(s1["kept_reserve"])
        self.assertEqual(s1["reason"], "metered")
        st = led.status()
        self.assertAlmostEqual(st["committed_usd"], s1["settled_usd"], places=8)
        self.assertEqual(st["in_flight_reserved_usd"], 0.0)
        # Now 0.01002585 + 0.0795 = 0.08952585 <= 0.15 -> allowed!
        r2 = led.reserve("gemini-4-neon", 24_000, 500)
        self.assertAlmostEqual(led.status()["in_flight_reserved_usd"], 0.0795, places=8)
        led.settle(r2.id, usage=None, complete=False)

    def test_fail_safe_retains_worst_case_on_missing_or_cutoff_usage(self):
        led = SC.SpendLedger(self.budget, max_spend_usd=50.0, today=PRICED_DAY)
        # Case A: missing usage (e.g. HTTP 500 / timeout)
        r_miss = led.reserve("gemini-4-carbon", 24_000, 500)
        s_miss = led.settle(r_miss.id, usage=None, complete=False, status=500)
        self.assertTrue(s_miss["kept_reserve"])
        self.assertEqual(s_miss["settled_usd"], r_miss.reserve_usd)
        self.assertAlmostEqual(s_miss["settled_usd"], 0.1060, places=8)

        # Case B: cut-off stream even with partial usageMetadata present (complete=False)
        r_cut = led.reserve("gemini-4-carbon", 24_000, 500)
        s_cut = led.settle(r_cut.id, usage={"promptTokenCount": 24000, "cachedContentTokenCount": 22000},
                           complete=False, status=200)
        self.assertTrue(s_cut["kept_reserve"])
        self.assertEqual(s_cut["reason"], "incomplete_kept_reserve")
        self.assertEqual(s_cut["settled_usd"], r_cut.reserve_usd)

        # A partial or normalized count cannot release any of the hold.
        r_no_out = led.reserve("gemini-4-hydrogen", 24_000, 500)
        s_no_out = led.settle(r_no_out.id, usage={"input": 24000, "cache_read": 21950}, complete=True, status=200)
        self.assertTrue(s_no_out["kept_reserve"])
        self.assertEqual(s_no_out["settled_usd"], r_no_out.reserve_usd)

        # Case D: open crashed reservation remains counted in in_flight_reserved_usd
        r_crash = led.reserve("gemini-4-neon", 24_000, 500)
        st = led.status()
        self.assertEqual(st["open_reservations"], 1)
        self.assertAlmostEqual(st["in_flight_reserved_usd"], r_crash.reserve_usd, places=8)

    def test_corrupted_ledger_fails_closed(self):
        with open(self.budget, "w") as f:
            f.write('{"kind":"reserve","id":"x","reserve_usd":1.0}\n{bad json\n')
        led = SC.SpendLedger(self.budget, max_spend_usd=50.0, today=PRICED_DAY)
        with self.assertRaises(SC.BudgetLedgerError):
            led.reserve("gemini-4-neon", 24_000, 500)

    def test_strict_transition_and_amount_validation_before_admission(self):
        led = SC.SpendLedger(self.budget, 0.11, today=PRICED_DAY)
        rid = led.reserve("gemini-4-carbon", 24000, 500).id
        led.settle(rid, usage={"promptTokenCount": 1000, "candidatesTokenCount": 1, "totalTokenCount": 1001})
        path = Path(self.budget)
        reserve, settle = path.read_text().splitlines(keepends=True)
        def changed(line, **updates):
            return json.dumps(dict(json.loads(line), **updates)) + "\n"
        for label, corruption in {
            "empty": "", "blank": "\n", "no LF": reserve.rstrip(), "orphan": settle,
            "duplicate id": reserve + changed(reserve, prompt_tokens=0, max_output_tokens=0, reserve_usd=0),
            "duplicate member": reserve.replace('"reserve_usd": ', '"reserve_usd": 0, "reserve_usd": '),
            "double": reserve + settle + settle, "reopen": reserve + settle + reserve,
            "negative": changed(reserve, reserve_usd=-1), "discount": changed(reserve, reserve_usd=0),
            "mismatch": reserve + changed(settle, model="gemini-4-hydrogen"),
            "negative settlement": reserve + changed(settle, settled_usd=-1),
            "false refund": reserve + changed(settle, settled_usd=0, actual_usd=0),
            "nonfinite": reserve + changed(settle, settled_usd=float("nan")),
            "invalid tokens": changed(reserve, prompt_tokens=True),
        }.items():
            with self.subTest(label=label):
                path.write_text(corruption)
                with self.assertRaises(SC.BudgetLedgerError):
                    led.reserve("gemini-4-carbon", 24000, 500)
                self.assertEqual(path.read_text(), corruption)

    def test_cannot_weaken_or_change_a_reservation(self):
        led = SC.SpendLedger(self.budget, 0.105, today=PRICED_DAY)
        with self.assertRaises(SC.BudgetCapExceeded):
            led.reserve("gemini-4-carbon", 24000, 500, max_spend_usd=50)
        with self.assertRaises(ValueError):
            SC.SpendLedger(self.budget, 51)
        r = led.reserve("gemini-4-neon", 100, 1)
        for kwargs in ({"reserve_usd": 0}, {"model": "gemini-4-hydrogen"}, {"max_output_tokens": 0}):
            with self.assertRaises(SC.BudgetLedgerError):
                led.settle(r.id, **kwargs)
        self.assertEqual(led.status()["open_reservations"], 1)
        # A provider violation must be visible, never clamped to the hold.
        row = led.settle(r.id, usage={"promptTokenCount": 24000, "candidatesTokenCount": 10,
                                     "thoughtsTokenCount": 2990, "totalTokenCount": 27000})
        self.assertEqual(row["settled_usd"], 0.117)
        self.assertEqual(led.status()["committed_usd"], 0.117)

    def test_normalized_counts_cannot_refund_or_hide_overruns(self):
        ledger = SC.SpendLedger(self.budget, 0.00000015, today=PRICED_DAY)
        for _ in range(2):
            r = ledger.reserve("gemini-4-hydrogen", 0, 0)
            row = ledger.settle(r.id, usage={"input": 1, "cache_read": 1, "output": 0})
            self.assertEqual(row["reason"], "reported_overrun")
        self.assertEqual(ledger.status()["committed_usd"], 0.00000015)
        with self.assertRaises(SC.BudgetCapExceeded):
            ledger.reserve("gemini-4-hydrogen", 1, 0)

    def test_raw_usage_validation_and_interactions_settlement(self):
        ledger = SC.SpendLedger(self.budget, today=PRICED_DAY)
        good = {"total_input_tokens": 24013, "total_cached_tokens": 21959,
                "total_output_tokens": 1, "total_thought_tokens": 37, "total_tokens": 24051}
        for overrides in ({"total_input_tokens": 0}, {"total_output_tokens": None}, {"total_tokens": 24050},
                          {"total_thought_tokens": -1}, {"total_cached_tokens": 24014}, {"total_cached_tokens": True},
                          {"total_tool_use_tokens": 10}, {"total_input_tokens": 24013.5}):
            r = ledger.reserve("gemini-4-neon", 25000, 500)
            self.assertTrue(ledger.settle(r.id, usage=dict(good, **overrides))["kept_reserve"])
        r = ledger.reserve("gemini-4-neon", 25000, 500)
        self.assertEqual(ledger.settle(r.id, usage=good)["settled_usd"], 0.01002585)

    def test_an_answer_that_was_all_thinking_settles_metered(self):
        # GGU-06's first Neon priming: maxOutputTokens 16 spent on thinking (finishReason MAX_TOKENS, no answer text).
        ledger = SC.SpendLedger(self.budget, today=PRICED_DAY)
        gc = {"promptTokenCount": 22700, "thoughtsTokenCount": 16, "totalTokenCount": 22716}
        ia = {"total_input_tokens": 22700, "total_thought_tokens": 16, "total_tokens": 22716}
        for usage in (gc, dict(gc, candidatesTokenCount=0), ia, dict(ia, total_output_tokens=0)):
            self.assertEqual(SC.extract_usage_tokens(usage, final=True)["output"], 16)
            r = ledger.reserve("gemini-4-neon", 1_048_576, 65_536)
            row = ledger.settle(r.id, usage=usage, complete=True, status=200)
            self.assertEqual((row["reason"], row["actual_usd"], row["settled_usd"]), ("metered", 0.06834, 0.06834),
                             usage)
        for usage in (dict(gc, thoughtsTokenCount=0, totalTokenCount=22700),
                      {"promptTokenCount": 22700, "totalTokenCount": 22700},
                      dict(gc, totalTokenCount=22715), dict(gc, totalTokenCount=22717),
                      {k: v for k, v in gc.items() if k != "totalTokenCount"},
                      {k: v for k, v in gc.items() if k != "promptTokenCount"},
                      dict(gc, toolUsePromptTokenCount=3), dict(gc, thoughtsTokenCount=True),
                      dict(ia, total_thought_tokens=0, total_tokens=22700), dict(ia, total_tokens=22715)):
            self.assertIsNone(SC.extract_usage_tokens(usage, final=True), usage)
            r = ledger.reserve("gemini-4-neon", 1_048_576, 65_536)
            row = ledger.settle(r.id, usage=usage, complete=True, status=200)
            self.assertEqual((row["kept_reserve"], row["settled_usd"]), (True, 4.128768), usage)
        r = ledger.reserve("gemini-4-neon", 1_048_576, 65_536)
        self.assertEqual(ledger.settle(r.id, usage=gc, complete=False, status=200)["reason"], "incomplete_kept_reserve")
        # an estimate still tells a missing answer count from a zero one when nothing was spent thinking
        self.assertFalse(SC.extract_usage_tokens({"promptTokenCount": 22700, "totalTokenCount": 22700})["has_output"])
        self.assertEqual(ledger.status()["open_reservations"], 0)

    def test_concurrent_threads_never_exceed_cap(self):
        # Cap = $0.35, carbon worst-case = $0.1060 -> at most 3 of 10 concurrent reservations succeed
        led = SC.SpendLedger(self.budget, max_spend_usd=0.35, today=PRICED_DAY)
        barrier = threading.Barrier(10)
        outcomes = []
        lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                led.reserve("gemini-4-carbon", 24_000, 500)
                with lock:
                    outcomes.append("ok")
            except SC.BudgetCapExceeded:
                with lock:
                    outcomes.append("refused")

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(outcomes.count("ok"), 3)
        self.assertEqual(outcomes.count("refused"), 7)
        self.assertLessEqual(led.status()["total_usd"], 0.35)

    def test_concurrent_processes_under_flock_never_exceed_cap(self):
        # 6 processes race simultaneously against $0.35 cap; each carbon request is $0.1060 -> strictly 3 win
        go_flag = os.path.join(self.tmp, "go")
        script = (
            "import datetime, os, sys, time\n"
            f"sys.path.insert(0, {os.path.join(ROOT, 'harness')!r})\n"
            "import spend_cap as SC\n"
            f"led = SC.SpendLedger({self.budget!r}, max_spend_usd=0.35, today=datetime.date.fromisoformat('{PRICED_DAY}'))\n"
            f"while not os.path.exists({go_flag!r}): time.sleep(0.005)\n"
            "try:\n"
            "    led.reserve('gemini-4-carbon', 24000, 500)\n"
            "    print('ok')\n"
            "except SC.BudgetCapExceeded:\n"
            "    print('refused')\n"
        )
        procs = [subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True) for _ in range(6)]
        open(go_flag, "w").close()
        outs = [p.communicate(timeout=30)[0].strip() for p in procs]
        self.assertEqual(outs.count("ok"), 3)
        self.assertEqual(outs.count("refused"), 3)
        self.assertAlmostEqual(SC.SpendLedger(self.budget, max_spend_usd=0.35).status()["total_usd"], 0.3180, places=6)


if __name__ == "__main__":
    unittest.main()
