"""harness/parity_rule.py: the rule of docs/cache-parity.md, section 4, as table tests. Pure arithmetic: no file read
but the module, no network."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
import parity_rule as R  # noqa: E402

DAY1, DAY2 = "2026-12-03", "2026-12-05"


def rounds(both_warm=0, only_ref=0, only_arm=0, both_cold=0, day=DAY1):
    return ([{"ref": True, "arm": True, "day": day}] * both_warm + [{"ref": True, "arm": False, "day": day}] * only_ref
            + [{"ref": False, "arm": True, "day": day}] * only_arm + [{"ref": False, "arm": False, "day": day}] * both_cold)


class TestThresholds(unittest.TestCase):
    def test_every_threshold_of_section_4_1(self):
        # Same: at most 0 of 12, 2 of 24, 7 of 48 each way; the 97.5% upper bounds 26.5%, 27.0%, 27.8%; one more is not
        for n, k, bound in ((12, 0, 26.5), (24, 2, 27.0), (48, 7, 27.8)):
            self.assertEqual(R.same_max(n), k)
            self.assertEqual(round(R.upper_bound(k, n) * 100, 1), bound)
            self.assertGreaterEqual(R.upper_bound(k + 1, n), 0.30)
        self.assertEqual(R.compare(rounds(both_warm=12))["result"], R.SAME)
        self.assertEqual(R.compare(rounds(both_warm=20, only_ref=2, only_arm=2))["result"], R.SAME)
        self.assertEqual(R.compare(rounds(both_warm=34, only_ref=7, only_arm=7))["result"], R.SAME)
        self.assertEqual(R.compare(rounds(both_warm=11, only_ref=1))["result"], R.UNDECIDED)
        self.assertEqual(R.compare(rounds(both_warm=21, only_ref=3))["result"], R.UNDECIDED)
        self.assertEqual(R.compare(rounds(both_warm=36, only_ref=4, only_arm=8))["result"], R.NOT_TOLD_APART)
        # Different: the exact two-sided sign test at 0.05; the smallest splits 6-0, 8-1, 10-2, 12-3, 13-4
        for b, c in ((6, 0), (8, 1), (10, 2), (12, 3), (13, 4)):
            self.assertTrue(R.is_different(b, c), (b, c))
            self.assertTrue(R.is_different(c, b), (c, b))
        for b, c in ((5, 0), (7, 1), (9, 2), (11, 3), (12, 4)):
            self.assertFalse(R.is_different(b, c), (b, c))
        two_days = rounds(both_warm=3, only_ref=3) + rounds(both_warm=3, only_ref=3, day=DAY2)
        r = R.compare(two_days)
        self.assertEqual((r["result"], r["b"], r["c"], r["direction"]), (R.DIFFERENT, 6, 0, "reference warmer"))
        # The stages: 12, then 24, then 48; not decided once 48 were planned
        self.assertEqual(R.compare(rounds(both_warm=10, only_ref=1, only_arm=1))["next_stage"], 24)
        self.assertEqual(R.compare(rounds(both_warm=20, only_ref=2, only_arm=2), planned=24)["result"], R.SAME)
        self.assertEqual(R.compare(rounds(both_warm=19, only_ref=3, only_arm=2))["next_stage"], 48)
        self.assertEqual(R.compare(rounds(both_warm=19, only_ref=3, only_arm=2), planned=48)["result"], R.NOT_TOLD_APART)
        # Rounds where both were cold say nothing: a burst costs nothing
        burst = R.compare(rounds(both_warm=8, both_cold=4))
        self.assertEqual((burst["result"], burst["b"], burst["c"], burst["n"]), (R.SAME, 0, 0, 12))

    def test_every_threshold_of_section_4_2(self):
        for n, k, chance in ((12, 2, 4.9), (24, 3, 3.4), (48, 5, 1.4)):
            self.assertEqual(R.short_misses(n), k)
            self.assertEqual(round(R.chance_short(n) * 100, 1), chance)
            at = [{"age_s": 3300, "warm": i >= k} for i in range(n)]
            self.assertTrue(R.falls_short(at, 3600)["short"], (n, k))
            at = [{"age_s": 3300, "warm": i >= k - 1} for i in range(n)]
            self.assertFalse(R.falls_short(at, 3600)["short"], (n, k - 1))
        # only ages inside the lifetime: misses at it and past it are what a lifetime does
        past = [{"age_s": 3600, "warm": False}] * 12 + [{"age_s": 3900, "warm": False}] * 12
        self.assertFalse(R.falls_short(past, 3600)["short"])
        # a check that did not count is not a miss
        self.assertFalse(R.falls_short([{"age_s": 300, "warm": None}] * 5 + [{"age_s": 300, "warm": True}] * 7,
                                       1800, planned=12)["short"])
        # no expected lifetime (Devin's own models): the rule does not apply
        self.assertIsNone(R.falls_short([{"age_s": 300, "warm": False}] * 12, None))


class TestTheDesignsTable(unittest.TestCase):
    def test_the_nine_rows_of_4_1_recomputed_to_one_decimal(self):
        # (each round: chance only R warm, chance only X warm) -> same %, different %, not told apart %, mean rounds,
        # computed exactly to one decimal; the design prints some of them to whole numbers, and each agrees with it
        rows = [
            ((0.0, 0.0), (100.0, 0.0, 0.0, 12.0), (100, 0, 0, 12)),
            ((0.05, 0.05), (99.1, 0.6, 0.3, 25.6), (99.1, 0.6, 0.3, 26)),
            ((0.10, 0.10), (81.1, 2.4, 16.5, 39.4), (81, 2.4, 17, 39)),
            ((0.20, 0.20), (3.7, 4.9, 91.3, 47.0), (4, 4.9, 91, 47)),
            ((0.35, 0.05), (0.5, 93.1, 6.4, 32.1), (0.5, 93, 6, 32)),
            ((0.30, 0.0), (2.3, 97.7, 0.0, 27.4), (2.3, 97.7, 0, 27)),
            ((0.25, 0.05), (8.3, 67.7, 24.0, 39.5), (8, 68, 24, 39)),
            # the design prints 21 for "not told apart" here (its row sums to 101): exactly 20.49, so 20
            ((0.15, 0.05), (57.8, 21.7, 20.5, 39.5), (58, 22, 20, 40)),
            ((1.0, 0.0), (0.0, 100.0, 0.0, 12.0), (0, 100, 0, 12)),
        ]
        for (pb, pc), exact, printed in rows:
            o = R.stage_outcomes(pb, pc)
            got = (o["same"] * 100, o["different"] * 100, o["not_told_apart"] * 100, o["rounds"])
            self.assertEqual(tuple(round(x, 1) for x in got), exact, (pb, pc))
            for x, p in zip(got, printed):
                tol = 0.05 if isinstance(p, float) and p != int(p) else 0.5
                self.assertLessEqual(abs(x - p), tol + 1e-9, (pb, pc, x, p))


class TestFixtures(unittest.TestCase):
    def test_gw_against_pi_in_ab1_to_ab3_is_not_decided_and_never_different(self):
        # results/codex-cache-ab-2026-11-29: arm d (Pi + scratch Provimux) against arm b (Pi direct, the reference),
        # round by round at 10 minutes. AB1 5 rounds, AB2 3, AB3 5; they differed in two, once each way.
        ab1 = [(True, True), (True, True), (True, True), (False, False), (True, True)]
        ab2 = [(True, True)] * 3
        ab3 = [(False, True), (False, False), (True, False), (False, False), (True, True)]
        rs = [{"ref": p, "arm": d, "day": "2026-11-29"} for p, d in ab1 + ab2 + ab3]
        for planned in (13, 24, 48):
            r = R.compare(rs, planned=planned)
            self.assertEqual((r["n"], r["b"], r["c"]), (13, 1, 1))
            self.assertNotEqual(r["result"], R.DIFFERENT)
            self.assertNotEqual(r["result"], R.SAME)
        self.assertEqual(R.compare(rs)["result"], R.UNDECIDED)
        pair = {"reference": "pi", "arms": {"pi": {"kind": "reference"}, "gw": {"kind": "ours"}}, "planned": 13,
                "rounds": [{"day": x["day"], "age_s": 600, "warm": {"pi": x["ref"], "gw": x["arm"]}} for x in rs]}
        v = R.verdict(pair)
        self.assertEqual((v["verdict"], v["arms"]["gw"]["result"]), ("open", R.UNDECIDED))

    def test_a_different_on_one_day_stays_a_candidate(self):
        one_day = rounds(both_warm=4, only_ref=8)
        r = R.compare(one_day)
        self.assertEqual((r["result"], r["next_stage"]), (R.CANDIDATE, 24))
        self.assertLessEqual(r["p"], 0.05)
        pair = {"reference": "own", "expected_s": 1800, "planned": 12,
                "arms": {"own": {"kind": "reference"}, "gw": {"kind": "ours"},
                         "x-noimg": {"kind": "explaining", "of": "gw", "field": "tools[image_generation]",
                                     "where": "provimux"}},
                "rounds": [{"day": x["day"], "age_s": 300, "warm": {"own": x["ref"], "gw": x["arm"], "x-noimg": x["ref"]}}
                           for x in one_day]}
        v = R.verdict(pair)
        self.assertEqual((v["verdict"], v["arms"]["gw"]["result"]), ("open", R.CANDIDATE))
        # a second day in the same direction makes it different; one in the other direction does not
        self.assertEqual(R.compare(one_day + rounds(both_warm=10, only_ref=2, day=DAY2), planned=24)["result"],
                         R.DIFFERENT)
        self.assertEqual(R.compare(one_day + rounds(both_warm=11, only_arm=1, day=DAY2), planned=24)["result"],
                         R.CANDIDATE)


if __name__ == "__main__":
    unittest.main()
