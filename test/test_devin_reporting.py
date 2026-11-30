"""scripts/build_observed.py: an own-client run whose replies reported no cached token (client-parity decision 1,
2026-11-22) stays out of `cache` and is marked in `excluded`; `served` states the one cache lifetime a provider serves a
model with, from its published runs (spec cache-devin-reporting: the Devin CLI on Devin's GPT models, Devin's
5-minute cache on Claude).

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import json
import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
spec = importlib.util.spec_from_file_location("build_observed", os.path.join(REPO, "scripts", "build_observed.py"))
bo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bo)


def harness_rows(cached=0, harness="devin", model="gpt-6-1-sol-low", replies=True):
    rows = [{"event": "start", "harness": harness, "model": model, "at": "2026-11-07T12:00:00+00:00", "effort": "low"}]
    if replies:
        usage = {"total": 15000, "cached": cached, "write": 15000 - cached}
        rows += [{"event": "baseline", "usage": dict(usage, cached=0)},
                 {"event": "prime", "age": "control", "usage": dict(usage, cached=0)},
                 {"event": "check", "age": "control", "warm": cached > 0, "usage": usage}]
    return rows + [{"event": "stop", "reason": "no-observable-cache"}]


class Root(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        os.makedirs(os.path.join(self.root, "results", "x"))
        self.saved = bo.ROOT
        bo.ROOT = self.root

    def tearDown(self):
        bo.ROOT = self.saved
        self.tmp.cleanup()

    def write(self, rows, name="DV4.jsonl"):
        with open(os.path.join(self.root, "results", "x", name), "w") as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        return f"results/x/{name}"


class DecisionOne(Root):
    """The builder applies decision 1: such a run is never in `cache`."""

    def test_a_run_of_the_devin_cli_with_no_cached_token_is_refused_in_runs(self):
        path = self.write(harness_rows(cached=0))
        run = {"id": "x/DV4", "file": path, "route": "devin", "client": "devin-cli", "model": "gpt-6-1-sol",
               "options": {"reasoning": "low"}}
        with self.assertRaisesRegex(SystemExit, "no reply of this own-client run reported a cached token"):
            bo.build_cache({"runs": [run]})

    def test_a_proxy_run_with_no_cached_token_is_not_refused_for_it(self):
        path = self.write(harness_rows(cached=0, harness="pi"))
        run = {"id": "x/D4p", "file": path, "route": "devin", "model": "gpt-6-1-sol", "options": {"reasoning": "low"}}
        self.assertEqual(bo.build_cache({"runs": [run]})[0]["client"], "pi+cliproxyapi")


class Marked(Root):
    def entry(self, path, **kw):
        return {"id": "x/DV4", "route": "devin", "client": "devin-cli", "model": "gpt-6-1-sol", "file": path,
                "no_cached_tokens": True, "reason": "every read was zero", **kw}

    def test_a_marked_run_is_published_with_route_client_model_date_source_and_mark(self):
        path = self.write(harness_rows(cached=0))
        out = bo.build_excluded({"excluded": [self.entry(path), {"id": "x/other", "reason": "r"}]})
        self.assertEqual(out[0], {"id": "x/DV4", "route": "devin", "client": "devin-cli", "model": "gpt-6-1-sol",
                                  "no_cached_tokens": True, "reason": "every read was zero", "date": "2026-11-07",
                                  "source": path, "mark": "the Devin CLI reported no cached tokens"})
        self.assertEqual(out[1], {"id": "x/other", "reason": "r"})

    def test_a_reply_with_a_cached_token_refuses_the_mark(self):
        path = self.write(harness_rows(cached=9000))
        with self.assertRaisesRegex(SystemExit, "reported a cached token: it is not marked"):
            bo.build_excluded({"excluded": [self.entry(path)]})

    def test_a_file_with_no_reply_refuses_the_mark(self):
        path = self.write(harness_rows(replies=False))
        with self.assertRaisesRegex(SystemExit, "records no reply"):
            bo.build_excluded({"excluded": [self.entry(path)]})

    def test_another_model_or_client_or_route_refuses_the_mark(self):
        path = self.write(harness_rows(cached=0))
        with self.assertRaisesRegex(SystemExit, "asked for gpt-6-1-sol-low, not gpt-6-astra"):
            bo.build_excluded({"excluded": [self.entry(path, model="gpt-6-astra")]})
        with self.assertRaisesRegex(SystemExit, "not a run of codex-cli"):
            bo.build_excluded({"excluded": [self.entry(path, client="codex-cli", route="codex-subscription")]})
        with self.assertRaisesRegex(SystemExit, "for an own client's run"):
            bo.build_excluded({"excluded": [self.entry(path, client="pi+cliproxyapi")]})
        with self.assertRaisesRegex(SystemExit, "own client of devin, not of openrouter"):
            bo.build_excluded({"excluded": [self.entry(path, route="openrouter")]})

    def test_the_mark_is_true_or_absent(self):
        with self.assertRaisesRegex(SystemExit, "true or absent"):
            bo.build_excluded({"excluded": [{"id": "x/DV4", "reason": "r", "no_cached_tokens": "yes"}]})


def cache_run(rid, checks, control=1, written=None, model="claude-opus-5-5"):
    run = {"id": rid, "route": "devin", "model": model, "control": {"warm": control, "total": 1},
           "checks": [{"age": bo.age_label(a), "age_s": a, "warm": w, "total": 3} for a, w in checks]}
    # served reads the raw counts (last_warm_s, first_all_cold_s); the safe value is the counting rules' (bo.counted)
    run.update(bo.raw_counts({a: [True] * w + [False] * (3 - w) for a, w in checks}))
    run.update(bo.counted(run))
    if written:
        run["written_ttl"] = written
    return run


class Served(unittest.TestCase):
    RUNS = [cache_run("a/H7", [(300, 3), (1800, 0)]), cache_run("b/DV1", [(150, 3), (300, 2), (450, 0)])]

    def served(self, runs, **kw):
        item = {"route": "devin", "model": "claude-opus-5-5", "ttl_s": 300, "runs": [r["id"] for r in runs], **kw}
        return bo.build_served({"served": [item]}, runs)

    def test_devin_serves_the_5_minute_cache_from_its_runs(self):
        self.assertEqual(self.served(self.RUNS), [{"route": "devin", "model": "claude-opus-5-5", "ttl_s": 300,
                                                   "text": "Devin serves the 5-minute cache",
                                                   "runs": ["a/H7", "b/DV1"]}])

    def test_a_hit_after_the_lifetime_refuses_it(self):
        with self.assertRaisesRegex(SystemExit, "hit at 7.5m, after 300 s"):
            self.served([cache_run("c/X", [(300, 3), (450, 1), (900, 0)])])

    def test_a_run_never_cold_or_never_warm_or_writing_1h_refuses_it(self):
        with self.assertRaisesRegex(SystemExit, "no age at which every check missed"):
            self.served([cache_run("c/X", [(150, 3), (300, 3)])])
        with self.assertRaisesRegex(SystemExit, "never hit"):
            self.served([cache_run("c/X", [(300, 0)], control=0)])
        with self.assertRaisesRegex(SystemExit, "wrote the 1h cache"):
            self.served([cache_run("c/X", [(300, 3), (900, 0)], written="1h")])

    def test_a_run_of_another_model_or_not_published_refuses_it(self):
        other = cache_run("c/X", [(300, 3), (900, 0)], model="claude-sonnet-5-5")
        with self.assertRaisesRegex(SystemExit, "no published run of devin / claude-opus-5-5"):
            self.served([other])
        with self.assertRaisesRegex(SystemExit, "no published run"):
            bo.build_served({"served": [{"route": "devin", "model": "claude-opus-5-5", "ttl_s": 300,
                                         "runs": ["z/none"]}]}, self.RUNS)

    def test_no_words_for_another_route_or_lifetime_and_no_other_keys(self):
        with self.assertRaisesRegex(SystemExit, "no words"):
            self.served(self.RUNS, ttl_s=600)
        with self.assertRaisesRegex(SystemExit, "nothing else"):
            self.served(self.RUNS, text="Devin serves an hour")


class ThePublishedFile(unittest.TestCase):
    """observed.json as committed: the Devin CLI's runs on Devin's GPT models are marked, none is in `cache`, and Devin's
    Claude models are said to get the 5-minute cache."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(REPO, "observed.json")) as f:
            cls.data = json.load(f)

    def test_the_devin_cli_gpt_runs_are_marked_and_not_counted(self):
        marked = {e["id"]: e["model"] for e in self.data["excluded"] if e.get("no_cached_tokens")}
        self.assertEqual(marked, {
            "harness-2026-11-07/H9": "gpt-6-1-terra", "own-clients-2026-11-23/DV4": "gpt-6-1-sol",
            "own-clients-2026-11-23/DV5": "gpt-6-1-terra", "own-clients-2026-11-23/DV6": "gpt-6-astra",
            "own-clients-2026-11-23/DV7": "gpt-6-luna", "own-clients-2026-11-24/DV7": "gpt-6-luna",
            "own-clients-2026-11-23/smoke/S3b": "gpt-6-1-terra", "own-clients-2026-11-24/smoke/S3b": "gpt-6-1-terra"})
        for e in self.data["excluded"]:
            if e.get("no_cached_tokens"):
                self.assertEqual(e["mark"], "the Devin CLI reported no cached tokens")
        own_gpt = [r["id"] for r in self.data["cache"]
                   if r["route"] == "devin" and r["client"] == "devin-cli" and r["model"].startswith("gpt-")]
        self.assertEqual(own_gpt, [])

    def test_devin_claude_models_get_the_5_minute_cache(self):
        served = {s["model"]: (s["text"], len(s["runs"])) for s in self.data["served"]}
        for model in ("claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5"):
            self.assertEqual(served[model], ("Devin serves the 5-minute cache", 3))


if __name__ == "__main__":
    unittest.main()
