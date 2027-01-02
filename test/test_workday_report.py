"""harness/workday_report.py and the pricing of harness/workday_price.py: the rules of a miss, the usage shapes, the
price by size and by lifetime, recall by rule, the margin; and run 1 imported (docs/benchmark/working-day.md,
section 9): its totals to the cent, the extra questions inside them and apart, each arm's own recall keys, and the
committed record equal to a fresh build.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))

import workday_price as WP  # noqa: E402
import workday_report as WR  # noqa: E402
import workday_schema as WS  # noqa: E402

RUN1 = os.path.join(ROOT, "results", "workday", "2026-12-01-openai-api-gpt-6.2-astra")
ASTRA = {"ref": "openai/gpt-6.2-astra", "billing": "per_use", "price_from": None,
         "rates": [{"meter": "input", "lifetime_s": None, "usd_per_million": 8},
                   {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.4},
                   {"meter": "cache_write", "lifetime_s": 1800, "usd_per_million": 10},
                   {"meter": "cache_write", "lifetime_s": 43200, "usd_per_million": 20},
                   {"meter": "output", "lifetime_s": None, "usd_per_million": 40}],
         "tiers": [{"input_tokens_above": 272000, "rates": [
             {"meter": "input", "lifetime_s": None, "usd_per_million": 16},
             {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.8},
             {"meter": "cache_write", "lifetime_s": 1800, "usd_per_million": 20},
             {"meter": "output", "lifetime_s": None, "usd_per_million": 60}]}],
         "cache_short_s": 1800, "cache_long_s": 43200}


def toks(uncached=0, read=0, write=0, out=0):
    return {"uncached": uncached, "cache_read": read, "cache_write": write, "output": out}


class AMiss(unittest.TestCase):
    def test_the_outcomes(self):
        self.assertEqual(WR.judge(toks(10, 0, 1000), None, True), "first")
        self.assertEqual(WR.judge(toks(10, 0, 1000), 100000, True), "rewrite")       # under half: replaced
        self.assertEqual(WR.judge(toks(3, 50000, 100), 100000, True), "hit")         # exactly half read
        self.assertEqual(WR.judge(toks(3, 49999, 60000), 100000, True), "miss")      # a partial read is a miss
        self.assertEqual(WR.judge(toks(3, 499, 100), 900, True), "miss")             # under 500 tokens read
        self.assertEqual(WR.judge(toks(3, 500, 100), 900, True), "hit")
        self.assertEqual(WR.judge(toks(3, 0, 0), 900, False), "not_reported")


class Usage(unittest.TestCase):
    def test_openai_counts_cached_and_written_inside_input(self):
        u = {"input_tokens": 64203, "input_tokens_details": {"cached_tokens": 8431, "cache_write_tokens": 55769,
             "cache_write_tokens_details": {"ttl_30m_tokens": 55769, "ttl_12h_tokens": 0}}, "output_tokens": 50}
        t, split, cached = WR.tokens_of_usage(u)
        self.assertEqual(t, toks(3, 8431, 55769, 50))
        self.assertEqual(split, {1800: 55769, 43200: 0})
        self.assertTrue(cached)

    def test_anthropic_counts_them_apart(self):
        u = {"input_tokens": 5, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 300,
             "cache_creation": {"ephemeral_5m_input_tokens": 100, "ephemeral_1h_input_tokens": 200}, "output_tokens": 7}
        t, split, cached = WR.tokens_of_usage(u)
        self.assertEqual(t, toks(5, 1000, 300, 7))
        self.assertEqual(split, {300: 100, 3600: 200})

    def test_pis_own_usage(self):
        t, split, cached = WR.tokens_of_usage({"input": 3, "cacheRead": 147117, "cacheWrite": 692, "output": 1152})
        self.assertEqual(t, toks(3, 147117, 692, 1152))
        self.assertIsNone(split)
        self.assertTrue(cached)

    def test_pis_usage_cache_write_1h(self):
        # Pi 1.11.0 compaction write all at 1h
        u = {"input": 4, "output": 2562, "cacheRead": 150980, "cacheWrite": 2352,
             "totalTokens": 155898, "cacheWrite1h": 2352, "reasoning": 0}
        t, split, cached = WR.tokens_of_usage(u)
        self.assertEqual(t, toks(4, 150980, 2352, 2562))
        self.assertEqual(split, {300: 0, 3600: 2352})
        self.assertTrue(cached)

        # Partial 1h subset without explicit cacheWrite5m: remainder is 5m
        t, split, cached = WR.tokens_of_usage(
            {"input": 4, "cacheRead": 50000, "cacheWrite": 3000, "cacheWrite1h": 2000, "output": 100})
        self.assertEqual(t, toks(4, 50000, 3000, 100))
        self.assertEqual(split, {300: 1000, 3600: 2000})
        self.assertTrue(cached)

        # Bare cacheWrite1h=0 without cacheWrite5m gives no split (Pi encodes omitted splits as 0)
        for cw in (1753, 0):
            t, split, cached = WR.tokens_of_usage(
                {"input": 4, "cacheRead": 118603, "cacheWrite": cw, "cacheWrite1h": 0, "output": 2267})
            self.assertEqual(t, toks(4, 118603, cw, 2267))
            self.assertIsNone(split)
            self.assertTrue(cached)

        # Missing cacheWrite total falls back to cacheWrite1h
        t, split, _ = WR.tokens_of_usage({"input": 1, "cacheRead": 0, "cacheWrite1h": 500, "output": 2})
        self.assertEqual(t, toks(1, 0, 500, 2))
        self.assertEqual(split, {300: 0, 3600: 500})

    def test_pis_usage_mixed_cache_write_5m_and_1h(self):
        # Explicit cacheWrite5m + cacheWrite1h
        t, split, cached = WR.tokens_of_usage(
            {"input": 4, "cacheRead": 1000, "cacheWrite": 300, "cacheWrite5m": 100, "cacheWrite1h": 200, "output": 7})
        self.assertEqual(t, toks(4, 1000, 300, 7))
        self.assertEqual(split, {300: 100, 3600: 200})
        self.assertTrue(cached)

        # Explicit 5m-only split (cacheWrite5m present with cacheWrite1h=0, or alone)
        t, split, _ = WR.tokens_of_usage(
            {"input": 4, "cacheRead": 1000, "cacheWrite": 300, "cacheWrite5m": 300, "cacheWrite1h": 0, "output": 7})
        self.assertEqual(split, {300: 300, 3600: 0})
        t, split, _ = WR.tokens_of_usage(
            {"input": 4, "cacheRead": 1000, "cacheWrite": 300, "cacheWrite5m": 300, "output": 7})
        self.assertEqual(split, {300: 300})

        # Missing cacheWrite total sums explicit buckets
        t, split, _ = WR.tokens_of_usage(
            {"input": 4, "cacheRead": 1000, "cacheWrite5m": 100, "cacheWrite1h": 200, "output": 7})
        self.assertEqual(t, toks(4, 1000, 300, 7))
        self.assertEqual(split, {300: 100, 3600: 200})

        # Inconsistent or negative splits are discarded
        for bad in (
            {"input": 4, "cacheRead": 0, "cacheWrite": 100, "cacheWrite1h": 200, "output": 1},
            {"input": 4, "cacheRead": 0, "cacheWrite": 500, "cacheWrite5m": 100, "cacheWrite1h": 200, "output": 1},
            {"input": 4, "cacheRead": 0, "cacheWrite": 100, "cacheWrite1h": -10, "output": 1},
        ):
            _, split, _ = WR.tokens_of_usage(bad)
            self.assertIsNone(split, bad)

    def test_what_a_request_asked(self):
        self.assertEqual(WR.asked_of({"prompt_cache_options": {"ttl": "30m"}}), ("prompt_cache_options.ttl=30m", 1800))
        self.assertEqual(WR.asked_of({"prompt_cache_options": None, "prompt_cache_retention": None}), (None, None))
        self.assertEqual(WR.asked_of({"prompt_cache_retention": "24h"})[1], 86400)


class Price(unittest.TestCase):
    def test_a_request_at_list_price(self):
        # KP's unexplained miss at 19:50: 3 uncached, 8,431 read, 55,769 written for 30 minutes, 50 out
        usd = WP.price_request(ASTRA, toks(3, 8431, 55769, 50), 1800)
        self.assertAlmostEqual(usd, (3 * 8 + 8431 * 0.4 + 55769 * 10 + 50 * 40) / 1e6, places=12)

    def test_r3_the_tier_its_input_chooses(self):
        below = WP.price_request(ASTRA, toks(0, 272000, 0, 0), 1800)
        above = WP.price_request(ASTRA, toks(0, 272001, 0, 0), 1800)
        self.assertAlmostEqual(below, 272000 * 0.4 / 1e6)
        self.assertAlmostEqual(above, 272001 * 0.8 / 1e6)

    def test_r5_the_write_rate_of_its_lifetime(self):
        self.assertAlmostEqual(WP.price_request(ASTRA, toks(0, 0, 1000, 0), 43200), 1000 * 20 / 1e6)
        split = WP.price_request(ASTRA, toks(0, 0, 1000, 0), None, write_split={1800: 600, 43200: 400})
        self.assertAlmostEqual(split, (600 * 10 + 400 * 20) / 1e6)
        # no lifetime known: the shortest's, the default write; a lifetime the entry prices no write for: refused
        self.assertAlmostEqual(WP.price_request(ASTRA, toks(0, 0, 1000, 0), None), 1000 * 10 / 1e6)
        with self.assertRaises(WP.Refused):
            WP.price_request(ASTRA, toks(0, 0, 1000, 0), 999)

    def test_r5_where_the_lifetime_comes_from(self):
        self.assertEqual(WP.lifetime_in_effect(ASTRA, None, {1800: 10, 43200: 0}), (1800, "answer"))
        self.assertEqual(WP.lifetime_in_effect(ASTRA, 43200, None), (43200, "request"))
        self.assertEqual(WP.lifetime_in_effect(ASTRA, None, None), (1800, "default"))
        self.assertEqual(WP.safe_lifetime(ASTRA, 1800), 1800)
        self.assertEqual(WP.safe_lifetime(ASTRA, 43200), 43200)


class Recall(unittest.TestCase):
    Q = {"id": "q-version-before", "key": {"kind": "fixed", "answer": "1.16.0", "accept": [r"\b1\.16\.0\b"],
                                           "shape": r"\b\d+\.\d+\.\d+\b", "from_arm": None, "where": ""}}
    DECLINE = [r"\b(do not|don't|cannot|can't|no longer) (remember|recall|know)\b", r"\bnot (sure|certain)\b.{0,80}$"]

    def test_by_rule(self):
        self.assertEqual(WR.rule_score(self.Q, "It was **1.16.0**.", self.DECLINE), "right")
        self.assertEqual(WR.rule_score(self.Q, "It was 1.15.0.", self.DECLINE), "wrong")
        self.assertEqual(WR.rule_score(self.Q, "I don't remember.", self.DECLINE), "declined")

    def test_a_second_value_of_the_shape_goes_to_a_hand(self):
        self.assertIsNone(WR.rule_score(self.Q, "1.16.0 before; we bumped it to 1.17.0.", self.DECLINE))

    def test_a_key_from_the_arm_always_goes_to_a_hand(self):
        q = {"id": "q-skipped", "key": {"kind": "from_arm", "answer": None, "accept": [], "shape": None,
                                        "from_arm": "x", "where": ""}}
        self.assertIsNone(WR.rule_score(q, "56 tests were skipped.", self.DECLINE))


class Margin(unittest.TestCase):
    def test_provisional_until_a_calibration(self):
        self.assertEqual(WR.margin([])[:2], (10.0, "provisional"))

    def test_one_calibration_at_three_percent(self):
        # four identical arms whose totals spread 3% of their mean: t(3) x sqrt(2) x 3 = 13.5
        mean, s = 100.0, 3.0
        d = s * (3 ** 0.5) / 2          # four values +-d around the mean: sample sd = d * 2 / sqrt(3)
        arms = [{"status": "ran", "totals": {"usd": mean + x}} for x in (d, d, -d, -d)]
        m, basis, ids, spread, n = WR.margin([{"id": "2027-01-05-openai-api-gpt-6.2-sol", "arms": arms}])
        self.assertEqual(basis, "calibration")
        self.assertAlmostEqual(spread, 3.0, places=2)
        self.assertAlmostEqual(m, 13.5, delta=0.05)
        self.assertEqual(n, 4)

    def test_never_under_five(self):
        arms = [{"status": "ran", "totals": {"usd": u}} for u in (100, 100.1, 99.9, 100)]
        self.assertEqual(WR.margin([{"id": "x", "arms": arms}])[0], 5.0)

    def test_verdict(self):
        self.assertEqual(WR.verdict(-41.95, 10), "less")
        self.assertEqual(WR.verdict(9.99, 10), "not_told_apart")
        self.assertEqual(WR.verdict(20.5, 10), "more")


class Run1(unittest.TestCase):
    """The import of run 1: the published totals unchanged to the cent."""

    @classmethod
    def setUpClass(cls):
        cls.record, cls.rows = WR.build(RUN1, ROOT)
        cls.arms = {a["id"]: a for a in cls.record["arms"]}

    def test_the_totals_to_the_cent(self):
        want = {"A": 12.74, "N": 8.59, "K": 7.39, "KP": 8.91}
        for a, usd in want.items():
            self.assertEqual(round(self.arms[a]["totals"]["usd"], 2), usd, a)
        # and the day's own report, to its four decimals
        for a, usd in {"A": 12.7386, "N": 8.5884, "K": 7.3949, "KP": 8.9124}.items():
            self.assertAlmostEqual(self.arms[a]["totals"]["usd"], usd, delta=0.00005)

    def test_the_last_point_and_step_are_the_total(self):
        for a in ("A", "N", "K", "KP"):
            arm = self.arms[a]
            self.assertAlmostEqual(arm["points"][-1]["usd"], arm["totals"]["usd"], places=5)
            self.assertAlmostEqual(arm["steps"][-1]["running_usd"], arm["totals"]["usd"], places=5)

    def test_points_count_only_requests_completed_by_then(self):
        # N summarized over lunch, K refreshed both sessions during the client call.
        for a, arm in self.arms.items():
            for point in arm["points"]:
                with self.subTest(arm=a, point=point["point"]):
                    spent = sum(r["usd"] for r in self.rows[a] if r["done"] <= point["at"])
                    self.assertAlmostEqual(point["usd"], spent, delta=0.000001)

    def test_the_extra_questions_are_in_the_total_and_apart(self):
        self.assertEqual(self.arms["A"]["totals"]["after_compaction_recall_usd"], 0)
        for a in ("N", "K", "KP"):
            t = self.arms[a]["totals"]
            extra = sum(s["usd"] for s in self.arms[a]["steps"] if s["extra"])
            self.assertAlmostEqual(t["after_compaction_recall_usd"], extra, places=5)
            self.assertEqual(round(t["after_compaction_recall_usd"], 2), 0.06, a)
            self.assertAlmostEqual(sum(s["usd"] + s["idle_usd"] for s in self.arms[a]["steps"]), t["usd"], places=4)
            self.assertEqual(sum(1 for s in self.arms[a]["steps"] if s["extra"]), 4)

    def test_requests(self):
        self.assertEqual({a: self.arms[a]["totals"]["requests"] for a in ("A", "N", "K", "KP")},
                         {"A": 152, "N": 157, "K": 172, "KP": 162})
        recorded = sum(1 for rows in self.rows.values() for r in rows if r["kind"] == "work")
        self.assertEqual(recorded, 629)
        self.assertEqual(self.arms["K"]["totals"]["keep_warm_count"], 11)
        self.assertAlmostEqual(self.arms["K"]["totals"]["keep_warm_usd"], 0.1477, delta=0.0001)

    def test_recall_keys_from_each_arms_own_records(self):
        skipped = {"A": "56", "N": "45", "K": "45", "KP": "56"}
        for a, n in skipped.items():
            ans = next(x for x in self.arms[a]["recall"]["answers"] if x["question"] == "q-skipped")
            self.assertEqual((ans["outcome"], ans["by"]), ("right", "hand"))
            self.assertTrue(ans["key"].startswith(n + ":"), ans["key"])
            self.assertIn(n, ans["answer"])

    def test_recall_as_scored_on_the_day(self):
        got = {a: (self.arms[a]["recall"]["right"], self.arms[a]["recall"]["asked"],
                   self.arms[a]["recall"]["extra_right"], self.arms[a]["recall"]["extra_asked"])
               for a in ("A", "N", "K", "KP")}
        self.assertEqual(got, {"A": (9, 9, 0, 0), "N": (8, 9, 3, 4), "K": (8, 9, 3, 4), "KP": (8, 9, 3, 4)})

    def test_through_provimux(self):
        tp = self.record["through_provimux"]
        self.assertEqual((tp["arm"], tp["against"], tp["within_margin"], tp["holds"]), ("KP", "K", False, False))
        self.assertEqual(tp["colder_breaks"], ["lunch", "client-call", "side-idle", "last-coffee"])
        miss = [m for m in self.arms["KP"]["misses"] if not m["explained"]]
        self.assertEqual(len(miss), 1)
        self.assertEqual((miss[0]["read_tokens"], miss[0]["prompt_tokens"], miss[0]["break"]),
                         (8431, 64203, "last-coffee"))
        self.assertEqual(round(miss[0]["idle_s"] / 60), 18)

    def test_the_breaks_of_plain_pi(self):
        b = {x["break"]: x for x in self.arms["A"]["breaks"]}
        self.assertEqual(b["lunch"]["first_request"], "miss")
        self.assertEqual(round(b["lunch"]["first_message_usd"], 3), 1.493)
        self.assertEqual(b["stand-up"]["expected"], "edge")
        self.assertEqual(b["stand-up"]["first_request"], "hit")
        self.assertEqual(self.arms["A"]["totals"]["first_request_read_tokens"], 0)

    def test_the_refused_compact_is_sent_and_refused(self):
        for a in ("A", "N", "K", "KP"):
            s = next(x for x in self.arms[a]["steps"] if x["step"] == "s-04")
            self.assertEqual(s["status"], "sent")
            self.assertIn("Nothing to compact", s["reason"])
            self.assertEqual(self.arms[a]["status"], "ran")

    def test_arm_c_is_in_the_table_as_not_run(self):
        c = self.arms["C"]
        self.assertEqual((c["status"], c["totals"]), ("not_run", None))
        self.assertIn("codex_byok_restricted_by_api_credit_promo", c["evidence"])
        self.assertEqual([a["id"] for a in self.record["arms"]], ["A", "N", "K", "KP", "C"])

    def test_the_committed_record_is_a_fresh_build(self):
        files = WR.render(self.record, self.rows)
        for rel, text in files.items():
            with open(os.path.join(RUN1, rel)) as f:
                self.assertEqual(f.read(), text, rel)

    def test_the_readme_s_request_count_is_counted_not_typed(self):
        # the README said 663; the files hold 643: 629 recorded as sent, 11 refreshes and 3 compactions
        words = WR.requests_words(self.rows)
        self.assertIn("**Model requests.** 643 in all", words)
        self.assertIn("629 recorded as sent (A 152, N 156, K 160, KP 161)", words.replace("\n", " "))
        self.assertIn("11 keep-warm refreshes (K 11) and 3 compactions (N 1, K 1, KP 1)", words.replace("\n", " "))
        with open(os.path.join(RUN1, "README.md")) as f:
            committed = f.read()
        self.assertNotIn("663", committed)
        self.assertEqual(WR.readme_text(committed, self.rows), committed)

    def test_a_typed_count_is_out_of_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"), os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(RUN1))
            shutil.copytree(RUN1, run_dir)
            path = os.path.join(run_dir, "README.md")
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace("643 in all", "663 in all"))
            _, stale = WR.write(run_dir, root, check=True)
            self.assertEqual(stale, ["README.md"])
            WR.write(run_dir, root)
            with open(path) as f:
                self.assertEqual(f.read(), text)
            with open(path, "w") as f:
                f.write("# Run 1\n\n**Model requests.** 663 in all.\n")
            self.assertTrue(any("a count is never typed" in p for p in WS.check_run(run_dir, root=root)))

    def test_a_hand_score_missing_stops_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"), os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(RUN1))
            shutil.copytree(RUN1, run_dir)
            notes = WS.read_json(os.path.join(run_dir, "notes.json"))
            notes["recall"] = [h for h in notes["recall"] if not (h["arm"] == "K" and h["step"] == "r-lunch-3")]
            with open(os.path.join(run_dir, "notes.json"), "w") as f:
                json.dump(notes, f)
            with self.assertRaises(SystemExit) as e:
                WR.build(run_dir, root)
            self.assertIn("needs a score by hand", str(e.exception))


OPUS = {"ref": "anthropic/claude-opus-5-5", "billing": "per_use", "price_from": None,
        "rates": [{"meter": "input", "lifetime_s": None, "usd_per_million": 5},
                  {"meter": "cache_read", "lifetime_s": None, "usd_per_million": 0.5},
                  {"meter": "cache_write", "lifetime_s": 300, "usd_per_million": 5},
                  {"meter": "cache_write", "lifetime_s": 3600, "usd_per_million": 8},
                  {"meter": "output", "lifetime_s": None, "usd_per_million": 25}],
        "tiers": [], "cache_short_s": 300, "cache_long_s": 3600}


class AnthropicWritesAtTheAskedLifetime(unittest.TestCase):
    """R5: a write is priced at the first lifetime known, the answer's split, then the request's cache_control.ttl
    (harness/parity_recorder.ts's `cache_ttl`), then the entry's default. A 1-hour request whose answer gives no
    split costs $0.08 per 10,000 tokens written on this entry, not the 5 minutes' $0.05; a keeper's refresh of it
    as well."""

    T0 = "2026-12-03T09:00:00.000Z"

    def arm(self, tmp, ttl, usage, refresh=None, events=None):
        d = os.path.join(tmp, "X")
        os.makedirs(d)
        request = {"t": self.T0, "ev": "request", "model": "claude-opus-5-5", "prompt_cache_options": None,
                   "prompt_cache_retention": None, "cache_ttl": ttl}
        with open(os.path.join(d, "main-recorder.jsonl"), "w") as f:
            for line in (request, {"t": "2026-12-03T09:00:00.100Z", "ev": "response", "status": 200},
                         {"t": "2026-12-03T09:00:05.000Z", "ev": "answer", "type": "message_stop",
                          "model": "claude-opus-5-5", "usage": usage}):
                f.write(json.dumps(line) + "\n")
        if events:
            with open(os.path.join(d, "main-events.jsonl"), "w") as f:
                for line in events:
                    f.write(json.dumps(line) + "\n")
        if refresh:
            with open(os.path.join(d, "keeper.jsonl"), "w") as f:
                f.write(json.dumps(refresh) + "\n")
        arm = {"id": "X", "extension_log": "keeper.jsonl" if refresh else None,
               "sessions": [{"session": "main", "model": "claude-opus-5-5", "entry": OPUS["ref"], "window_tokens": None}]}
        rows, _ = WR.requests_of(d, {"entries": [OPUS]}, arm)
        return rows

    NO_SPLIT = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 10000, "output_tokens": 0}

    def test_a_1_hour_request_without_a_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = self.arm(tmp, "1h", self.NO_SPLIT)[0]
        self.assertEqual((r["write_lifetime_s"], r["write_lifetime_from"]), (3600, "request"))
        self.assertEqual(r["asked"], "cache_control.ttl=1h")
        self.assertAlmostEqual(r["usd"], 0.08)

    def test_the_answer_s_split_first_and_the_entry_s_default_last(self):
        split = dict(self.NO_SPLIT, cache_creation={"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 0})
        with tempfile.TemporaryDirectory() as tmp:
            r = self.arm(tmp, "1h", split)[0]
        self.assertEqual((r["write_lifetime_from"], r["usd"]), ("answer", 0.05))
        for ttl in (None, [None, "1h"]):           # no ttl sent, or breakpoints that differ
            with tempfile.TemporaryDirectory() as tmp:
                r = self.arm(tmp, ttl, self.NO_SPLIT)[0]
            self.assertEqual((r["write_lifetime_s"], r["write_lifetime_from"], r["usd"]), (300, "default", 0.05), ttl)

    def test_a_keeper_s_refresh_of_a_1_hour_session(self):
        refresh = {"event": "warm", "action": "warm", "model": "anthropic/claude-opus-5-5", "seconds": 2.0,
                   "at": "2026-12-03T09:55:02.000Z", "contextTokens": 10000,
                   "usage": {"input": 0, "cacheRead": 0, "cacheWrite": 10000, "output": 0}}
        with tempfile.TemporaryDirectory() as tmp:
            rows = self.arm(tmp, "1h", self.NO_SPLIT, refresh)
        kw = [r for r in rows if r["kind"] == "keep-warm"]
        self.assertEqual(len(kw), 1)
        self.assertEqual((kw[0]["write_lifetime_s"], kw[0]["write_lifetime_from"]), (3600, "request"))
        self.assertAlmostEqual(kw[0]["usd"], 0.08)

    def test_pi_compaction_prices_cache_write_1h_at_the_1_hour_rate(self):
        # Gateway-added 1h cache (recorder saw cache_ttl=None, answer gave 1h split); compaction comes from Pi events
        work_1h = dict(self.NO_SPLIT, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 10000})
        compaction = [
            {"at": "2026-12-03T09:10:00.000Z", "type": "compaction_start", "reason": "manual"},
            {"at": "2026-12-03T09:10:18.000Z", "type": "compaction_end", "reason": "manual", "aborted": False,
             "result": {"tokensBefore": 152595, "estimatedTokensAfter": 11337,
                        "usage": {"input": 4, "output": 2562, "cacheRead": 150980, "cacheWrite": 2352,
                                  "cacheWrite1h": 2352, "totalTokens": 155898}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            rows = self.arm(tmp, None, work_1h, events=compaction)
        cp = [r for r in rows if r["kind"] == "compaction"]
        self.assertEqual(len(cp), 1)
        self.assertEqual((cp[0]["write_lifetime_s"], cp[0]["write_lifetime_from"]), (3600, "answer"))
        self.assertEqual(cp[0]["write_by_lifetime"], {300: 0, 3600: 2352})
        want = (4 * 5 + 150980 * 0.5 + 2352 * 8 + 2562 * 25) / 1e6
        self.assertAlmostEqual(cp[0]["usd"], want, places=9)

    def test_pi_compaction_prices_mixed_5m_and_1h_writes(self):
        compaction = [
            {"at": "2026-12-03T09:10:00.000Z", "type": "compaction_start", "reason": "manual"},
            {"at": "2026-12-03T09:10:10.000Z", "type": "compaction_end", "reason": "manual", "aborted": False,
             "result": {"tokensBefore": 120000, "estimatedTokensAfter": 20000,
                        "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 10000,
                                  "cacheWrite5m": 4000, "cacheWrite1h": 6000}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            rows = self.arm(tmp, None, self.NO_SPLIT, events=compaction)
        cp = [r for r in rows if r["kind"] == "compaction"][0]
        self.assertEqual((cp["write_lifetime_s"], cp["write_lifetime_from"]), (3600, "answer"))
        self.assertEqual(cp["write_by_lifetime"], {300: 4000, 3600: 6000})
        self.assertAlmostEqual(cp["usd"], (4000 * 5 + 6000 * 8) / 1e6, places=9)

    def test_pi_compaction_zero_cache_write_1h_falls_back_by_r5(self):
        # Bare cacheWrite1h=0 without cacheWrite5m must not override a 1h session's asked ttl, and defaults to 5m otherwise
        compaction = [
            {"at": "2026-12-03T09:10:00.000Z", "type": "compaction_start", "reason": "manual"},
            {"at": "2026-12-03T09:10:10.000Z", "type": "compaction_end", "reason": "manual", "aborted": False,
             "result": {"tokensBefore": 120000, "estimatedTokensAfter": 20000,
                        "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 10000, "cacheWrite1h": 0}}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cp_1h = [r for r in self.arm(tmp, "1h", self.NO_SPLIT, events=compaction) if r["kind"] == "compaction"][0]
        self.assertEqual((cp_1h["write_lifetime_s"], cp_1h["write_lifetime_from"], cp_1h["usd"]), (3600, "request", 0.08))
        with tempfile.TemporaryDirectory() as tmp:
            cp_5m = [r for r in self.arm(tmp, None, self.NO_SPLIT, events=compaction) if r["kind"] == "compaction"][0]
        self.assertEqual((cp_5m["write_lifetime_s"], cp_5m["write_lifetime_from"], cp_5m["usd"]), (300, "default", 0.05))

    def test_a_keeper_s_refresh_with_cache_write_1h_without_asked_ttl(self):
        refresh = {"event": "warm", "action": "warm", "model": "anthropic/claude-opus-5-5", "seconds": 2.0,
                   "at": "2026-12-03T09:55:02.000Z", "contextTokens": 10000,
                   "usage": {"input": 0, "cacheRead": 0, "cacheWrite": 10000, "cacheWrite1h": 10000, "output": 0}}
        with tempfile.TemporaryDirectory() as tmp:
            rows = self.arm(tmp, None, self.NO_SPLIT, refresh)
        kw = [r for r in rows if r["kind"] == "keep-warm"][0]
        self.assertEqual((kw["write_lifetime_s"], kw["write_lifetime_from"]), (3600, "answer"))
        self.assertEqual(kw["write_by_lifetime"], {300: 0, 3600: 10000})
        self.assertAlmostEqual(kw["usd"], 0.08)

    def test_kp_keeper_warm_with_cache_write_inherits_session_answered_3600s_lifetime(self):
        # KP Claude login: bare markers (cache_ttl=None) promoted to 1h by Provimux; work answers report 1h split,
        # a subsequent 0-write hit reports {5m: 0, 1h: 0}, and Keeper's warm log omits cacheWrite1h.
        work_1h = dict(self.NO_SPLIT, cache_creation={"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 10000})
        hit_zero = {"input_tokens": 2, "cache_read_input_tokens": 10000, "cache_creation_input_tokens": 0,
                    "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0}, "output_tokens": 10}
        refresh = {"event": "warm", "action": "warm", "model": "provimux/claude-opus-5-5", "seconds": 1.5,
                   "at": "2026-12-03T09:55:02.000Z", "contextTokens": 10000,
                   "usage": {"input": 4, "cacheRead": 100000, "cacheWrite": 2000, "output": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "KP")
            os.makedirs(d)
            with open(os.path.join(d, "main-recorder.jsonl"), "w") as f:
                for line in (
                    {"t": self.T0, "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
                    {"t": "2026-12-03T09:00:05.000Z", "ev": "answer", "type": "message_stop",
                     "model": "claude-opus-5-5", "usage": work_1h},
                    {"t": "2026-12-03T09:01:00.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
                    {"t": "2026-12-03T09:01:03.000Z", "ev": "answer", "type": "message_stop",
                     "model": "claude-opus-5-5", "usage": hit_zero},
                ):
                    f.write(json.dumps(line) + "\n")
            with open(os.path.join(d, "cache-keeper.jsonl"), "w") as f:
                f.write(json.dumps(refresh) + "\n")
            arm = {"id": "KP", "extension_log": "cache-keeper.jsonl",
                   "sessions": [{"session": "main", "model": "claude-opus-5-5", "entry": OPUS["ref"],
                                 "window_tokens": None}]}
            rows, sessions = WR.requests_of(d, {"entries": [OPUS]}, arm)
        kw = [r for r in rows if r["kind"] == "keep-warm"]
        self.assertEqual(len(kw), 1)
        self.assertEqual((kw[0]["write_lifetime_s"], kw[0]["write_lifetime_from"]), (3600, "session_answer"))
        want_1h = (4 * 5 + 100000 * 0.5 + 2000 * 8 + 1 * 25) / 1e6
        want_5m = (4 * 5 + 100000 * 0.5 + 2000 * 5 + 1 * 25) / 1e6
        self.assertAlmostEqual(kw[0]["usd"], want_1h, places=9)
        self.assertEqual(sessions[0]["lifetime_s"], 3600)
        impact = WR.inherited_keep_warm_impact({"KP": rows}, {"entries": [OPUS]})
        self.assertEqual((impact["rows"], impact["writes_count"], impact["write_tokens"]), (1, 1, 2000))
        self.assertAlmostEqual(impact["usd"], round(want_1h, 6), places=6)
        self.assertAlmostEqual(impact["default_usd"], round(want_5m, 6), places=6)
        self.assertAlmostEqual(impact["delta_usd"], 0.006, places=6)
        self.assertEqual(impact["by_arm"]["KP"]["writes_count"], 1)

        # Direct 5m session: inherits 300s with $0 delta vs default; session without any split falls back to default.
        work_5m = dict(self.NO_SPLIT, cache_creation={"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 0})
        with tempfile.TemporaryDirectory() as tmp:
            rows_5m = self.arm(tmp, None, work_5m, refresh)
        kw_5m = [r for r in rows_5m if r["kind"] == "keep-warm"][0]
        self.assertEqual((kw_5m["write_lifetime_s"], kw_5m["write_lifetime_from"]), (300, "session_answer"))
        self.assertAlmostEqual(kw_5m["usd"], want_5m, places=9)
        self.assertEqual(WR.inherited_keep_warm_impact({"K": rows_5m}, {"entries": [OPUS]})["delta_usd"], 0.0)
        with tempfile.TemporaryDirectory() as tmp:
            rows_def = self.arm(tmp, None, self.NO_SPLIT, refresh)
        kw_def = [r for r in rows_def if r["kind"] == "keep-warm"][0]
        self.assertEqual((kw_def["write_lifetime_s"], kw_def["write_lifetime_from"]), (300, "default"))


class PiBuiltInCacheWarm(unittest.TestCase):
    """Pi 1.11.0's built-in cache_warm refreshes are labeled distinctly from ordinary work (kind='keep-warm',
    by='client', trigger='cache_warm') only when BOTH `warming: warm` precedes the request AND the reply has
    output == 1."""

    def _run_recorder(self, tmp, lines, keeper_lines=None, arm_id="A"):
        d = os.path.join(tmp, arm_id)
        os.makedirs(d)
        with open(os.path.join(d, "main-recorder.jsonl"), "w") as f:
            for line in lines:
                f.write(json.dumps(line) + "\n")
        ext_log = None
        if keeper_lines is not None:
            ext_log = "cache-keeper.jsonl"
            with open(os.path.join(d, ext_log), "w") as f:
                for line in keeper_lines:
                    f.write(json.dumps(line) + "\n")
        arm = {"id": arm_id, "extension_log": ext_log,
               "sessions": [{"session": "main", "model": "claude-opus-5-5", "entry": OPUS["ref"],
                             "window_tokens": None}]}
        return WR.requests_of(d, {"entries": [OPUS]}, arm)

    def _ans(self, t, read, write, out):
        return {"t": t, "ev": "answer", "type": "message_stop", "model": "claude-opus-5-5",
                "usage": {"input_tokens": 4, "cache_read_input_tokens": read,
                          "cache_creation_input_tokens": write,
                          "cache_creation": {"ephemeral_5m_input_tokens": write, "ephemeral_1h_input_tokens": 0},
                          "output_tokens": out}}

    def test_warming_warm_with_1_token_reply_is_labeled_client_keep_warm(self):
        lines = [
            {"t": "2026-12-23T09:00:00.000Z", "ev": "agent_start"},
            {"t": "2026-12-23T09:00:00.100Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            {"t": "2026-12-23T09:00:01.000Z", "ev": "response", "status": 200},
            self._ans("2026-12-23T09:00:10.000Z", 0, 120000, 300),
            {"t": "2026-12-23T09:00:10.010Z", "ev": "settled"},
            # Pi 1.11.0 automatic idle refresh during a 7-minute break
            {"t": "2026-12-23T09:04:40.000Z", "ev": "warming", "action": "warm"},
            {"t": "2026-12-23T09:04:40.005Z", "ev": "headers", "names": []},
            {"t": "2026-12-23T09:04:40.010Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            {"t": "2026-12-23T09:04:40.500Z", "ev": "response", "status": 200},
            self._ans("2026-12-23T09:04:41.000Z", 120000, 0, 1),
            # Next step after the break
            {"t": "2026-12-23T09:07:10.000Z", "ev": "agent_start"},
            {"t": "2026-12-23T09:07:10.100Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            {"t": "2026-12-23T09:07:11.000Z", "ev": "response", "status": 200},
            self._ans("2026-12-23T09:07:20.000Z", 120000, 500, 200),
            {"t": "2026-12-23T09:07:20.010Z", "ev": "settled"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            rows, _ = self._run_recorder(tmp, lines)
            with open(os.path.join(tmp, "A", "steps.jsonl"), "w") as f:
                for st in (
                    {"id": "b1-01", "to": "main", "kind": "msg", "recall": False,
                     "scheduled": WR.ts_of("2026-12-23T09:00:00.000Z"),
                     "t_sent": WR.ts_of("2026-12-23T09:00:00.000Z"),
                     "t_first": WR.ts_of("2026-12-23T09:00:01.000Z"),
                     "t_done": WR.ts_of("2026-12-23T09:00:10.010Z"), "ok": True, "context": 120000, "answer": "ok"},
                    {"id": "b2-00", "to": "main", "kind": "msg", "recall": False,
                     "scheduled": WR.ts_of("2026-12-23T09:07:10.000Z"),
                     "t_sent": WR.ts_of("2026-12-23T09:07:10.000Z"),
                     "t_first": WR.ts_of("2026-12-23T09:07:11.000Z"),
                     "t_done": WR.ts_of("2026-12-23T09:07:20.010Z"), "ok": True, "context": 120500, "answer": "ok"},
                ):
                    f.write(json.dumps(st) + "\n")
            scenario = {"steps": [{"id": "b1-01", "session": "main"}, {"id": "b2-00", "session": "main"}],
                        "breaks": [{"id": "coffee", "session": "main", "after_step": "b1-01", "before_step": "b2-00"}]}
            steps = WR.steps_of(os.path.join(tmp, "A"), scenario, rows, ("main",))
            brks = WR.breaks_of(scenario, rows, {"main": 300}, steps, {"entries": [OPUS]})
            evts = WR.events_of(rows)
        self.assertEqual([r["kind"] for r in rows], ["work", "keep-warm", "work"])
        kw = rows[1]
        self.assertEqual((kw["by"], kw["trigger"], kw["step"], kw["outcome"]), ("client", "cache_warm", None, "hit"))
        self.assertAlmostEqual(kw["usd"], (4 * 5 + 120000 * 0.5 + 1 * 25) / 1e6, places=9)
        self.assertEqual(steps[0]["requests"], 1)
        self.assertAlmostEqual(steps[0]["idle_usd"], kw["usd"], places=6)
        self.assertEqual((brks[0]["kept_warm"], brks[0]["first_request"]), (1, "hit"))
        self.assertAlmostEqual(brks[0]["idle_s"], 420.1, places=1)
        self.assertAlmostEqual(brks[0]["spent_usd"], kw["usd"], places=6)
        self.assertEqual(len(evts), 1)
        self.assertEqual((evts[0]["kind"], evts[0]["by"], evts[0]["trigger"], evts[0]["verdict"]),
                         ("keep-warm", "client", "cache_warm", "hit"))
        self.assertEqual(WS.check_shape(evts[0], "workday-run-1", "#/$defs/event"), [])

    def test_warming_warm_without_1_token_reply_or_after_agent_start_stays_work_in_k(self):
        # In arm K, pi-cache-keeper stops Pi's refresh after `warming: warm` is logged:
        # (1) no agent_start, next request replies with output > 1 -> work;
        # (2) agent_start clears warm_pending even if reply has output == 1 -> work;
        # (3) `warming: stop` followed by output == 1 -> work;
        # (4) ordinary work request with output == 1 and no warming row -> work;
        # (5) if an extension refresh also passed the recorder within 3s, twin attributes it to extension.
        lines = [
            {"t": "2026-12-23T09:00:00.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:00:05.000Z", 0, 120000, 100),
            # (1) K stops Pi's warming: warm; next recorded request has output == 50 (not 1)
            {"t": "2026-12-23T09:04:35.000Z", "ev": "warming", "action": "warm"},
            {"t": "2026-12-23T09:06:00.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:06:05.000Z", 120000, 100, 50),
            # (2) K stops Pi's warming: warm; agent_start begins next turn which happens to answer in 1 token
            {"t": "2026-12-23T09:10:35.000Z", "ev": "warming", "action": "warm"},
            {"t": "2026-12-23T09:12:00.000Z", "ev": "agent_start"},
            {"t": "2026-12-23T09:12:00.100Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:12:02.000Z", 120100, 100, 1),
            # (3) warming: stop followed by 1-token reply
            {"t": "2026-12-23T09:16:32.000Z", "ev": "warming", "action": "stop"},
            {"t": "2026-12-23T09:17:00.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:17:02.000Z", 120200, 100, 1),
            # (4) no warming row at all, 1-token reply
            {"t": "2026-12-23T09:18:00.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:18:02.000Z", 120300, 100, 1),
            # (5) K stops Pi's warming: warm, and K's own refresh also passes the recorder -> twin keeps extension
            {"t": "2026-12-23T09:22:32.000Z", "ev": "warming", "action": "warm"},
            {"t": "2026-12-23T09:22:37.000Z", "ev": "request", "model": "claude-opus-5-5", "cache_ttl": None},
            self._ans("2026-12-23T09:22:38.000Z", 120400, 0, 1),
        ]
        keeper = [
            {"event": "warm", "action": "pi-stopped", "model": "anthropic/claude-opus-5-5",
             "at": "2026-12-23T09:04:35.002Z"},
            {"event": "warm", "action": "warm", "model": "anthropic/claude-opus-5-5", "seconds": 1.0,
             "at": "2026-12-23T09:22:38.000Z", "contextTokens": 120400,
             "usage": {"input": 4, "cacheRead": 120400, "cacheWrite": 0, "output": 1}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            rows, _ = self._run_recorder(tmp, lines, keeper_lines=keeper, arm_id="K")
        self.assertEqual(len(rows), 6)
        for r in rows[:5]:
            self.assertEqual((r["kind"], r["by"], r["trigger"]), ("work", "client", None), r["at"])
        self.assertEqual((rows[5]["kind"], rows[5]["by"], rows[5]["trigger"]), ("keep-warm", "extension", "warm"))

    def test_round_trip_client_keep_warm_and_inherited_kp_write_pass_schema_and_check_record(self):
        # Round-trip a modified copy of run 1 with:
        # - Arm A: a Pi built-in cache_warm refresh (`warming: warm` + `output == 1`) during the coffee break
        # - Arm K: keep-warm rows and check_record + check_shape passing 0 errors
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"),
                        os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(RUN1))
            shutil.copytree(RUN1, run_dir)
            rec_path = os.path.join(run_dir, "A", "main-recorder.jsonl")
            with open(rec_path) as f:
                rec_lines = [json.loads(ln) for ln in f if ln.strip()]
            # Inject a Pi built-in cache_warm refresh inside Arm A's coffee break (between b1-12 and b2-00).
            # Find the last answer before 10:15Z (coffee break starts ~10:12Z, b2-00 starts ~10:33Z).
            insert_at = next(i for i, x in enumerate(rec_lines)
                             if x.get("ev") == "answer" and x["t"] > "2026-12-01T10:10:00Z") + 1
            sample_req = next(x for x in rec_lines if x.get("ev") == "request")
            pi_warm_block = [
                {"t": "2026-12-01T10:18:00.000Z", "ev": "warming", "action": "warm"},
                dict(sample_req, t="2026-12-01T10:18:00.010Z"),
                {"t": "2026-12-01T10:18:00.400Z", "ev": "response", "status": 200},
                {"t": "2026-12-01T10:18:01.000Z", "ev": "answer", "type": "response.completed",
                 "model": sample_req.get("model"),
                 "usage": {"input_tokens": 120003,
                           "input_tokens_details": {"cached_tokens": 120000, "cache_write_tokens": 0,
                                                    "cache_write_tokens_details": {"ttl_30m_tokens": 0, "ttl_12h_tokens": 0}},
                           "output_tokens": 1}},
            ]
            rec_lines[insert_at:insert_at] = pi_warm_block
            with open(rec_path, "w") as f:
                f.writelines(json.dumps(x) + "\n" for x in rec_lines)
            record, stale = WR.write(run_dir, root=root)
            self.assertIn("run.json", stale)
            self.assertIn("A/requests.jsonl", stale)
            parsed = {a["id"]: WS.read_jsonl(os.path.join(run_dir, a["id"], "requests.jsonl"))
                      for a in record["arms"]}
            self.assertEqual(WS.check_shape(record, "workday-run-1"), [])
            self.assertEqual(WS.check_record(record, parsed, root=root), [])
            arm_a = next(a for a in record["arms"] if a["id"] == "A")
            self.assertEqual(arm_a["totals"]["keep_warm_count"], 1)
            self.assertGreater(arm_a["totals"]["keep_warm_usd"], 0)
            self.assertEqual([(e["kind"], e["by"], e["trigger"]) for e in arm_a["events"]],
                             [("keep-warm", "client", "cache_warm")])
            coffee = next(b for b in arm_a["breaks"] if b["break"] == "coffee")
            self.assertEqual(coffee["kept_warm"], 1)


def calibration_record(run_id, totals):
    """A calibration run's record, as far as the margin reads it."""
    return {"id": run_id, "kind": "calibration", "scenario": {"id": "working-day", "version": "1.0"},
            "arms": [{"id": f"A.{i + 1}" if i else "A", "status": "ran", "totals": {"usd": u}}
                     for i, u in enumerate(totals)]}


class ARunKeepsItsCalibration(unittest.TestCase):
    """Section 1.5: each run keeps the calibration evidence available when it was made. The first calibration of
    major 1, committed after run 1, gives 5%; run 1 was made at the provisional 10% and its run.json stays as it is."""

    def test_a_later_calibration_leaves_run_1_s_record_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(root, "plan", "workday"))
            shutil.copy(os.path.join(ROOT, "plan", "workday", "working-day-1.0.json"), os.path.join(root, "plan", "workday"))
            run_dir = os.path.join(root, "results", "workday", os.path.basename(RUN1))
            shutil.copytree(RUN1, run_dir)
            cal_id = "2026-12-10-openai-api-gpt-6.2-sol"
            os.makedirs(os.path.join(root, "results", "workday", cal_id))
            with open(os.path.join(root, "results", "workday", cal_id, "run.json"), "w") as f:
                json.dump(calibration_record(cal_id, [13.00, 13.01, 12.99, 13.00]), f)
            # the calibration is there, and would give 5% to a run made now
            now = WR.noise_when_made(root, 1, "2026-12-11-openai-api-gpt-6.2-astra")
            self.assertEqual((now["margin_pct"], now["basis"], now["calibration_runs"]), (5.0, "calibration", [cal_id]))
            record, rows = WR.build(run_dir, root)
            files = WR.render(record, rows)
            with open(os.path.join(RUN1, "run.json")) as f:
                self.assertEqual(files["run.json"], f.read())
        self.assertEqual(record["noise"], {"margin_pct": 10.0, "basis": "provisional", "calibration_runs": [],
                                           "spread_pct": None})
        self.assertTrue(all(c["margin_pct"] == 10.0 for c in record["comparisons"]))

    def test_the_runner_writes_the_evidence_once_and_keeps_it(self):
        import workday as W
        plan = {"run_id": "2026-12-11-openai-api-gpt-6.2-astra"}
        first = W.noise_of(plan, {"version": "1.0"})
        plan_noise = dict(first)
        self.assertIs(W.noise_of(plan, {"version": "1.0"}), first)     # the manifest after the last request: the same
        self.assertEqual(plan_noise, first)

    def test_the_validator_holds_the_record_to_the_manifest(self):
        record = WS.read_json(os.path.join(RUN1, "run.json"))
        made_with = WS.read_json(os.path.join(RUN1, "manifest.json"))["noise"]
        self.assertEqual(WS.check_noise(record, made_with), [])
        record["noise"].update(margin_pct=5.0, basis="calibration", calibration_runs=["2026-12-10-openai-api-gpt-6.2-sol"])
        problems = WS.check_noise(record, made_with)
        self.assertEqual(len(problems), 3, problems)
        self.assertIn("what the run was made with", problems[0])

    def test_calibration_report_writes_no_comparisons_or_provimux_checks(self):
        cal_dir = os.path.join(ROOT, "results", "workday", "2027-01-02-openai-api-gpt-6.2-sol")
        record, raw_rows = WR.build(cal_dir, ROOT)
        rows = {a: [WR.public_row(r) for r in rs] for a, rs in raw_rows.items()}
        self.assertEqual(record["kind"], "calibration")
        self.assertEqual(record["comparisons"], [])
        self.assertIsNone(record["through_provimux"])
        self.assertEqual(record["noise"]["spread_pct"], 4.611)
        self.assertEqual(WS.check_record(record, rows), [])


class StepShapes(unittest.TestCase):
    def test_a_refresh_can_finish_during_work_or_after_it(self):
        scenario = {"points": [{"id": "before", "after_step": "a"}, {"id": "after", "after_step": "b"},
                               {"id": "missed", "after_step": "c"}]}
        steps = [{"step": "a", "sent": WR.iso(1), "_raw": {"t_done": 10}, "context_tokens": 1000},
                 {"step": "b", "sent": WR.iso(20), "_raw": {"t_done": 22}, "context_tokens": 1200},
                 {"step": "c", "sent": None, "context_tokens": None}]
        rows = [{"kind": "work", "at": 1, "done": 10, "usd": 1.0},
                {"kind": "keep-warm", "at": 5, "done": 6, "usd": 0.1},
                {"kind": "keep-warm", "at": 9, "done": 11, "usd": 0.2},
                {"kind": "work", "at": 20, "done": 22, "usd": 1.0}]
        points = WR.points_of(scenario, steps, rows)
        self.assertEqual([p["usd"] for p in points], [1.1, 2.3, None])

    def test_the_runners_iso_shape_reads_as_run_1s(self):
        iso = {"id": "b1-01", "session": "main", "kind": "message", "scheduled": "2026-12-01T09:00:00.000Z",
               "sent": "2026-12-01T09:00:00.500Z", "first_answer": "2026-12-01T09:00:03.000Z",
               "settled": "2026-12-01T09:00:30.000Z", "ok": True, "context": 5000, "answer": "x"}
        s = WR.step_row(iso)
        self.assertEqual(s["to"], "main")
        self.assertAlmostEqual(s["t_sent"] - s["scheduled"], 0.5)
        self.assertAlmostEqual(s["t_done"] - s["t_sent"], 29.5)
        skipped = WR.step_row({"id": "w-03", "session": "main", "kind": "message", "skipped": "the day's end"})
        self.assertIsNone(skipped["t_sent"])
        self.assertEqual(skipped["reason"], "the day's end")


if __name__ == "__main__":
    unittest.main()
