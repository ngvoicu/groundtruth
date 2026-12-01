"""A side-by-side window never replaces a denser ladder, and the prompt's size is part of the setting (the chief's
decision of 2026-12-01, D3; docs/counting-rules.md, I5).

The case it reproduces: a Codex-plan parity window's own arm (Codex CLI, gpt-6.2-sol, reasoning low, 24k, ages 5 and
30 minutes) and CX1, the Codex CLI's 17-age ladder of 2026-11-24 at 24k, are one route, client, model and setting.
By "the newest run that counts stands" alone, the window's two ages would replace CX1's ladder. Likewise its gw arm
at 24k would have replaced S2, Pi through Provimux at 2.9k.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, "harness"))
import counting_rules as R  # noqa: E402

spec = importlib.util.spec_from_file_location("build_observed", os.path.join(REPO, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)

with open(os.path.join(REPO, "observed", "manifest.json")) as _f:
    _RUNS = {r["id"]: r for r in json.load(_f)["runs"]}
CX1 = _RUNS["own-clients-2026-11-24/CX1"]   # the published manifest entries, as they are
S1 = _RUNS["agent-gateway-2026-11-27/S1"]
S2 = _RUNS["agent-gateway-2026-11-27/S2"]
WINDOW = "results/parity-2026-12-02-codex/codex-sol-24k.jsonl"
DRIVERS = {"own": {"client": "codex-cli"}, "pi": {"client": "pi"}, "gw": {"client": "pi+cliproxyapi"}}


def codex_window(real=24000, ages=(300, 1800), rounds=12):
    """A made Codex-plan window of harness/parity.py (the public projection's shape), every sample warm."""
    start = {"kind": "start", "t": "2026-12-02T06:45:00+00:00", "tool": "parity", "route": "codex-subscription",
             "model": "gpt-6.2-sol", "lifetime": None, "effort": "low", "arms": ["own", "pi", "gw"],
             "size": "real", "real_tokens": real, "drivers": DRIVERS}
    rows = [{"kind": "gateway"}, start]
    usage = {"input": real, "cache_read": real - 500, "cache_write": 0}

    def request(arm, role, sample):
        return {"kind": "request", "arm": arm, "client": DRIVERS[arm]["client"], "role": role, "sample": sample,
                "ok": True, "calls": 1, "usage": usage, "model_ok": True, "transport_ok": True,
                "account_named": True}
    for arm in DRIVERS:
        rows.append(request(arm, "control", f"{arm}-c"))
        rows.append({"kind": "control", "arm": arm, "warm": True, "age_s": 30.0})
        for r in range(rounds):
            for age in ages:
                name = f"{arm}-real-{age}s-r{r}"
                rows += [request(arm, "prime", name), request(arm, "check", name),
                         {"kind": "sample", "sample": name, "arm": arm, "size": "real", "age_s": age,
                          "outcome": "counted", "real_age_s": age, "priming_tokens": real, "warm": True,
                          "not_counted_because": []}]
    rows.append({"kind": "end", "reason": "done"})
    return rows


def arm(name, **over):
    return {"id": f"parity-2026-12-02-codex/sol-{name}", "file": WINDOW, "arm": name, "route": "codex-subscription",
            "client": DRIVERS[name]["client"], "model": "gpt-6.2-sol", **over}


class DenserLadderStands(unittest.TestCase):
    def build(self, runs, window=None):
        saved = bo.ROOT
        with tempfile.TemporaryDirectory() as root:
            for folder in ("results/own-clients-2026-11-24", "results/agent-gateway-2026-11-27"):
                os.makedirs(os.path.join(root, folder))
            for f in ("results/own-clients-2026-11-24/AUDIT.md", CX1["file"], S1["file"], S2["file"]):
                shutil.copy(os.path.join(REPO, f), os.path.join(root, f))
            os.makedirs(os.path.join(root, os.path.dirname(WINDOW)))
            with open(os.path.join(root, WINDOW), "w") as f:
                f.write("".join(json.dumps(r) + "\n" for r in (window or codex_window())))
            try:
                bo.ROOT = root
                return {e["id"]: e for e in bo.build_cache({"runs": runs})}
            finally:
                bo.ROOT = saved

    def test_the_replacement_it_guards_against(self):
        # Same route, client, model and setting: by the newest run that counts alone, the window's arm stood.
        e = self.build([CX1, arm("own")])
        cx1, own = e[CX1["id"]], e[arm("own")["id"]]
        self.assertEqual(cx1["setting_id"], own["setting_id"])
        self.assertEqual((cx1["prompt_tokens"], own["prompt_tokens"]), (24314, 24000))
        runs = [{"id": x["id"], "started": s, "counts": x["counts"]}
                for x, s in ((cx1, "2026-11-24T07:00:49+00:00"), (own, "2026-12-02T06:45:00+00:00"))]
        self.assertEqual(R.standing(runs), own["id"])  # without the kind of run: the 2-age arm replaces the ladder

    def test_a_parity_arm_never_stands_over_a_denser_ladder(self):
        e = self.build([CX1, arm("own")])
        cx1, own = e[CX1["id"]], e[arm("own")["id"]]
        self.assertTrue(cx1["stands"])
        self.assertFalse(own["stands"])
        self.assertTrue(own["latest"])          # still the newest run of its setting, and published as a run
        self.assertTrue(own["counts"])
        self.assertEqual(len(cx1["checks"]), 17)
        self.assertEqual([c["age_s"] for c in own["checks"]], [300, 1800])

    def test_the_arm_stands_where_no_ladder_counts(self):
        e = self.build([arm("own")])
        self.assertTrue(e[arm("own")["id"]]["stands"])

    def test_a_window_as_dense_as_the_ladder_replaces_it(self):
        # Not a parity rule any more where the window checked more ages than the ladder: the newest stands.
        ages = tuple(range(150, 150 * 19, 150))
        e = self.build([CX1, arm("own")], window=codex_window(ages=ages, rounds=2))
        self.assertTrue(e[arm("own")["id"]]["stands"])
        self.assertFalse(e[CX1["id"]]["stands"])

    def test_the_size_band_keeps_a_2_9k_run_and_a_24k_arm_apart(self):
        e = self.build([S1, S2, arm("gw")])
        s2, gw = e[S2["id"]], e[arm("gw")["id"]]
        self.assertEqual((R.size_band(s2["prompt_tokens"]), R.size_band(gw["prompt_tokens"])), ("<6k", "16k-48k"))
        self.assertNotEqual(s2["setting_id"], gw["setting_id"])
        self.assertTrue(s2["stands"] and gw["stands"])
        self.assertTrue(s2["latest"] and gw["latest"])


class SmallRows(unittest.TestCase):
    def test_a_windows_small_rows_are_not_its_realistic_size_run(self):
        rows = codex_window()
        start = next(r for r in rows if r.get("kind") == "start")
        start["small"] = True
        for size, tokens in (("small-2900", 2900), ("small-8400", 8400)):
            for r in range(12):
                name = f"gw-{size}-1800s-r{r}"
                rows.insert(-1, {"kind": "sample", "sample": name, "arm": "gw", "size": size, "age_s": 1950,
                                 "outcome": "counted" if r else "not counted", "real_age_s": 1950,
                                 "priming_tokens": tokens, "warm": False,
                                 "not_counted_because": [] if r else ["priming outside 3%"]})
        e = DenserLadderStands().build([arm("gw")], window=rows)[arm("gw")["id"]]
        self.assertEqual((e["prompt_tokens"], e["not_counted"]), (24000, 0))
        self.assertEqual([(c["age_s"], c["warm"], c["total"]) for c in e["checks"]], [(300, 12, 12), (1800, 12, 12)])


class PublishedOpenAIKey(unittest.TestCase):
    """The OpenAI key's windows of 2026-11-30, published arm by arm: 30 minutes, cold at 32.5, at 24k."""

    def test_the_six_arms(self):
        with open(os.path.join(REPO, "observed.json")) as f:
            cache = {e["id"]: e for e in json.load(f)["cache"]}
        for model in ("sol", "astra", "terra"):
            for a, client in (("pi", "pi"), ("gw", "pi+cliproxyapi")):
                e = cache[f"parity-2026-11-30-openai-key/{model}-{a}"]
                self.assertEqual((e["client"], e["route"], e["prompt_tokens"], e["all_warm_through_s"],
                                  e["first_miss_s"], e["stands"], e["not_counted"], e["parity_arm"]),
                                 (client, "openai-api", 24000, 1800, 1950, True, 0, a), e["id"])
                self.assertEqual([c["total"] for c in e["checks"]], [12, 12, 12])


class SettingId(unittest.TestCase):
    def test_an_unknown_size_keeps_the_old_id(self):
        self.assertEqual(R.setting_id({"reasoning": "low"}), "0addadbd356d")
        self.assertEqual(R.setting_id({"reasoning": "low"}, None, None), "0addadbd356d")

    def test_each_band_is_its_own_setting(self):
        ids = {R.setting_id({"reasoning": "low"}, None, R.size_band(n)) for n in (2900, 8400, 24000, 32000, 60000)}
        self.assertEqual(len(ids), 4)  # 24k and 32k share a band
        self.assertNotIn("0addadbd356d", ids)

    def test_bands(self):
        self.assertEqual([R.size_band(n) for n in (None, 0, 2879, 5999, 6000, 15999, 16000, 47999, 48000)],
                         [None, None, "<6k", "<6k", "6k-16k", "6k-16k", "16k-48k", "16k-48k", "48k+"])


if __name__ == "__main__":
    unittest.main()
