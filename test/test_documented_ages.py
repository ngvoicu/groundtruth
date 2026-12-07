"""harness/documented_ages.py: every kind of cache run checks each documented lifetime of its route (or of the
lifetime it asks) exactly, and the age after it; a run warm below a documented lifetime it never checked is flagged.
No network: nothing here sends a request.

    python3 -m unittest discover -s test -p "test_*.py"
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "harness"))
import agent_gateway as ag  # noqa: E402
import documented_ages as DA  # noqa: E402
import plan as P  # noqa: E402
import probe  # noqa: E402
import weekly as W  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gaps = load("documented_age_gaps", "scripts/documented_age_gaps.py")
with open(os.path.join(HERE, "fixtures", "documented-ages.json")) as _f:
    FIXTURE = json.load(_f)
F1_CHECKS = [{"age": "4m", "age_s": 240, "warm": 3, "total": 3}, {"age": "6m", "age_s": 360, "warm": 3, "total": 3},
             {"age": "30m", "age_s": 1800, "warm": 3, "total": 3}, {"age": "55m", "age_s": 3300, "warm": 3, "total": 3},
             {"age": "65m", "age_s": 3900, "warm": 0, "total": 3}]


class TheRule(unittest.TestCase):
    def test_the_shared_cases(self):
        for L, want in FIXTURE["next"]:
            self.assertEqual(DA.next_age_s(L), want, L)
        for case in FIXTURE["cases"]:
            with self.subTest(case["name"]):
                self.assertEqual(DA.with_documented(case["ages"], case["documented"]), case["want"])
                self.assertEqual(DA.missing_from_plan(case["want"], case["documented"]), [])

    def test_a_1_hour_route_checks_60_minutes_and_the_next_age(self):
        ages, lifetimes = DA.plan_ages([240, 360, 1800, 3300, 3900], "claude-subscription", "claude-fable-5-2")
        self.assertEqual(lifetimes, [300, 3600])
        self.assertIn(3600, ages)
        self.assertIn(DA.next_age_s(3600), ages)
        self.assertEqual(DA.next_age_s(3600), 3900)
        # an explicit 1 hour on an API key: the lifetime asked, in place of the route's 5 minutes
        ages, lifetimes = DA.plan_ages([150, 300, 450, 1800], "anthropic-api", "claude-opus-5-5", {"ttl": "1h"})
        self.assertEqual(lifetimes, [3600])
        self.assertEqual(ages, [150, 300, 450, 1800, 3600, 3900])

    def test_the_lifetime_asked_and_the_route_s(self):
        self.assertEqual(DA.documented_lifetimes("openai-api", "gpt-6.2-sol"), [1800])
        self.assertEqual(DA.documented_lifetimes("openai-api", "gpt-6.2-sol", {"prompt_cache_options": {"ttl": "12h"}}),
                         [43200])
        self.assertEqual(DA.documented_lifetimes("meta-subscription", "muse-spark-1.3",
                                                 {"prompt_cache_retention": "24h"}), [86400])
        self.assertEqual(DA.documented_lifetimes("claude-subscription", "claude-haiku-5-5",
                                                 client_env={"CLAUDE_CODE_PROMPT_CACHE_TTL": "5m"}), [300])
        self.assertEqual(DA.documented_lifetimes("claude-subscription", "claude-fable-5-2", written_ttl="1h"), [3600])
        self.assertEqual(DA.documented_lifetimes("openrouter", "anthropic/claude-opus-5.5"), [300])
        self.assertEqual(DA.documented_lifetimes("openrouter", "x-ai/grok-5", site_documented_s=[600]), [600])
        self.assertEqual(DA.documented_lifetimes("antigravity", "gemini-4-neon"), [])
        # a retention that is no duration asks for no lifetime: the route's defaults
        self.assertEqual(DA.documented_lifetimes("openai-api", "gpt-6", {"prompt_cache_retention": "in_memory"}), [1800])
        for row in DA.DOCUMENTED:
            self.assertTrue(row["source"] and row["basis"] and row["lifetimes_s"], row)

    def test_a_plan_without_the_documented_age_is_refused(self):
        with self.assertRaisesRegex(SystemExit, "miss 1h"):
            DA.require_documented([240, 360, 1800, 3300, 3900], [3600], "F1")
        with self.assertRaisesRegex(SystemExit, "miss 65m"):
            DA.require_documented([3300, 3600, 4500], [3600], "x")
        DA.require_documented([3300, 3600, 3900], [3600], "x")


class EveryKindOfRun(unittest.TestCase):
    def test_own_clients_harness_probe(self):
        a = probe.parser().parse_args(["--harness", "claude", "--model", "claude-fable-5-2", "--label", "C1", "--out", "-"])
        ages, labels, lifetimes = probe.planned_ages(a)
        self.assertEqual(lifetimes, [300, 3600])
        self.assertIn(3600.0, ages)
        self.assertIn(3900.0, ages)
        self.assertEqual(labels[ages.index(3900.0)], "65m")
        self.assertEqual(labels[ages.index(3600.0)], "60m")  # the schedule's own label kept
        a = probe.parser().parse_args(["--harness", "claude", "--model", "claude-haiku-5-5", "--label", "C2", "--out", "-",
                                       "--ages", "4m", "--client-env", "CLAUDE_CODE_PROMPT_CACHE_TTL=5m"])
        self.assertEqual(probe.planned_ages(a)[0], [150.0, 240.0, 300.0, 450.0])
        a = probe.parser().parse_args(["--harness", "codex", "--model", "gpt-6.2-sol", "--label", "X", "--out", "-",
                                       "--schedule", "long"])
        ages, labels, _ = probe.planned_ages(a)
        # the ChatGPT plan documents no lifetime of its own (the chief, 2026-11-29): its long schedule keeps its own
        # 30 minutes as a plain age, and no 32.5 minutes is added after it
        self.assertEqual([x for x in labels if x in ("30m", "32.5m")], ["30m"])
        self.assertEqual(DA.documented_lifetimes("codex-subscription", "gpt-6.2-sol"), [])

    def test_agent_gateway(self):
        ages, lifetimes = ag.gateway_ages([4, 6, 15, 30, 55, 65], "claude", "claude-fable-5-2")
        self.assertEqual(ages, [4, 5, 6, 15, 30, 55, 60, 65])
        self.assertEqual(lifetimes, [300, 3600])
        # F1's own plan jumps from 6 to 30 minutes: refused since the counting rules (harness/counting_rules.py)
        with self.assertRaisesRegex(SystemExit, "jump from 6m to 30m"):
            ag.gateway_ages([4, 6, 30, 55, 65], "claude", "claude-fable-5-2")
        ages, lifetimes = ag.gateway_ages([25, 35, 55, 65, 120], "codex", "gpt-6.2-astra")
        self.assertEqual((ages, lifetimes), ([25, 35, 55, 65, 120], []))      # no documented age on the Codex plan
        # Devin's GPT models neither; OpenAI's 30 minutes stays for the API and for OpenRouter's openai/*, which
        # pass OpenAI's cache
        self.assertEqual(DA.documented_lifetimes("devin", "gpt-6.2-sol"), [])
        self.assertEqual(DA.documented_lifetimes("openai-api", "gpt-6.2-sol"), [1800])
        self.assertEqual(DA.documented_lifetimes("openrouter", "openai/gpt-6.2-sol"), [1800])
        self.assertEqual(DA.documented_lifetimes("devin", "claude-fable-5-2"), [300])  # 5 minutes, served (2026-12-01)

    def test_agent_gateway_says_a_run_is_not_finished(self):
        rows = [{"target_age_s": 3300, "age_s": 3300, "counted": True, "warm": True}] * 3 + \
               [{"target_age_s": 3600, "age_s": 3600, "counted": False, "warm": True}] * 3 + \
               [{"target_age_s": 3900, "age_s": 3900, "counted": True, "warm": False}] * 3
        self.assertEqual(ag.unfinished(rows, [3600]), [3600])
        rows[3] = {"target_age_s": 3600, "age_s": 3600, "counted": True, "warm": True}
        self.assertEqual(ag.unfinished(rows, [3600]), [])

    def test_weekly_night(self):
        key = {"part": "keys", "route": "anthropic-api", "model": "claude-fable-5-3", "documented_s": None}
        self.assertEqual(W.documented_args(key), ["--documented", "5m"])
        key = {"part": "keys", "route": "openai-api", "model": "gpt-6.3", "documented_s": None}
        self.assertEqual(W.documented_args(key), ["--documented", "30m"])
        login = {"part": "devin", "route": "devin", "model": "swe-2-2", "documented_s": 1200}
        self.assertEqual(W.documented_args(login), ["--documented", "20m"])
        self.assertEqual(W.documented_args({"part": "codex", "route": "codex-subscription", "model": "gpt-7"}), [])
        ages, _ = P.cache_ages("std", "claude-subscription", "claude-fable-5-3")
        self.assertIn(3600.0, ages)
        self.assertIn(3900, ages)
        e = {"price_in": 1.0, "price_out": 0, "cache": {"documented": None}}
        self.assertEqual(P.estimate_usd(e, "std"), P.estimate_usd(e, "std", "anthropic-api", "claude-x"))  # 5m: none
        self.assertGreater(P.estimate_usd(e, "std", "openai-api", "gpt-6.3"), P.estimate_usd(e, "std"))  # 32.5m


class TheGap(unittest.TestCase):
    def test_warm_at_55_cold_at_65_with_60_unchecked_is_flagged(self):
        self.assertEqual(DA.unchecked_documented_ages(F1_CHECKS, [300, 3600]), [3600])
        self.assertEqual(DA.unchecked_documented_ages({3300: (3, 3), 3900: (0, 3)}, [3600]), [3600])
        self.assertEqual(DA.unchecked_documented_ages({3300: (3, 3), 3900: (1, 3)}, [3600]), [3600])  # a miss is enough

    def test_what_is_not_flagged(self):
        self.assertEqual(DA.unchecked_documented_ages({3300: (3, 3), 3600: (3, 3), 3900: (0, 3)}, [3600]), [])  # checked
        self.assertEqual(DA.unchecked_documented_ages({3300: (2, 3), 3900: (0, 3)}, [3600]), [])  # not warm below
        self.assertEqual(DA.unchecked_documented_ages({1800: (3, 3), 3300: (3, 3)}, [3600]), [])  # no age above
        self.assertEqual(DA.unchecked_documented_ages({3900: (3, 3), 4500: (0, 3)}, [3600]), [])  # no age below
        self.assertEqual(DA.unchecked_documented_ages({3300: (3, 3), 3900: (3, 3)}, [3600]), [])  # warm past it
        self.assertEqual(DA.unchecked_documented_ages({240: (3, 3), 360: (3, 3), 3300: (3, 3), 3900: (0, 3)}, [300]),
                         [])  # the safe value is past 5 minutes

    def test_the_list_comes_from_observed_json_by_the_script(self):
        observed = {"cache": [
            {"id": "x/F1", "route": "claude-subscription", "client": "pi+cliproxyapi", "model": "claude-fable-5-2",
             "options": {"reasoning": "low"}, "written_ttl": "1h", "checks": F1_CHECKS, "latest": True,
             "unchecked_documented_age_s": 3600},
            {"id": "x/ok", "route": "claude-subscription", "client": "claude-code", "model": "claude-fable-5-2",
             "options": {}, "checks": F1_CHECKS[:3] + [{"age": "60m", "age_s": 3600, "warm": 3, "total": 3}] +
             F1_CHECKS[4:], "latest": True}]}
        rows = gaps.gaps(observed)
        self.assertEqual([(r["id"], r["last_warm_s"], r["first_miss_s"], r["documented_s"]) for r in rows],
                         [("x/F1", 3300, 3900, 3600)])
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(observed, f)
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                gaps.main(["--observed", f.name, "--check"])
            self.assertIn("marks the 1 runs", out.getvalue())
            observed["cache"][0].pop("unchecked_documented_age_s")
            with open(f.name, "w") as g:
                json.dump(observed, g)
            with self.assertRaisesRegex(SystemExit, "rebuild"):
                gaps.main(["--observed", f.name, "--check"])
        finally:
            os.unlink(f.name)

    def test_the_published_file_marks_exactly_the_runs_with_the_gap(self):
        out = io.StringIO()
        with redirect_stdout(out):
            gaps.main(["--check"])
        with open(os.path.join(ROOT, "observed.json")) as f:
            observed = json.load(f)
        marked = sorted(c["id"] for c in observed["cache"] if c.get("unchecked_documented_age_s"))
        # four runs, A2 no longer among them: its 30 minutes were OpenAI's for the API, not the Codex plan's
        self.assertEqual(marked, ["agent-gateway-2026-11-27/F1", "cpa-8.0.53-or/P2", "cpa-8.0.53/K1-nobeta",
                                  "openrouter-direct/R1h"])
        f1 = next(c for c in observed["cache"] if c["id"] == "agent-gateway-2026-11-27/F1")
        self.assertEqual(f1["unchecked_documented_age_s"], 3600)
        self.assertEqual((f1["all_warm_through_s"], f1["first_all_cold_s"]), (3300, 3900))  # its numbers unchanged

    def test_site_data_reads_v2_cache_selections(self):
        with tempfile.TemporaryDirectory() as folder:
            ev_dir = os.path.join(folder, "v2", "evaluations", "claude-subscription")
            os.makedirs(ev_dir)
            with open(os.path.join(ev_dir, "0.json"), "w") as f:
                json.dump({
                    "claude-fable-5-2": {"cache": [], "limits": [], "cache_selections": [
                        {"retention_profile": "long", "evaluation_ids": ["x/F1"], "chosen": False,
                         "lifetime_s": 3300, "safe_s": 3600, "basis": "measured"}]},
                    "claude-other": {"cache": [], "limits": [], "cache_selections": []},
                }, f)
            obs_path = os.path.join(folder, "observed.json")
            with open(obs_path, "w") as f:
                json.dump({"cache": [
                    {"id": "x/F1", "route": "claude-subscription", "client": "pi+cliproxyapi",
                     "model": "claude-fable-5-2", "options": {}, "written_ttl": "1h", "checks": F1_CHECKS,
                     "latest": True, "unchecked_documented_age_s": 3600},
                ]}, f)
            loaded = gaps.load_site_evaluations(folder, {"claude-subscription"})
            self.assertEqual(
                gaps.site_view(loaded, {"id": "x/F1", "route": "claude-subscription", "model": "claude-fable-5-2"}),
                "long: this client 55m (not chosen); the entry's safe value 1h (measured)",
            )
            self.assertEqual(
                gaps.site_view(loaded, {"id": "x/F1", "route": "claude-subscription", "model": "claude-other"}),
                "the run is not among the entry's evaluations",
            )
            self.assertEqual(
                gaps.site_view(loaded, {"id": "x/F1", "route": "claude-subscription", "model": "missing"}),
                "not on providers.dev",
            )
            out = io.StringIO()
            with redirect_stdout(out):
                gaps.main(["--observed", obs_path, "--site-data", folder, "--json"])
            data = json.loads(out.getvalue())
            self.assertEqual(data["documented"][0]["providers_dev"],
                             "long: this client 55m (not chosen); the entry's safe value 1h (measured)")
            # Also accepts a single /api/v2/entries/{p}/{m}?expand=evaluations envelope
            env = {"meta": {"contract_version": 2}, "data": {"evaluations": loaded[("claude-subscription",
                                                                                    "claude-fable-5-2")]}}
            self.assertEqual(
                gaps.site_view(env, {"id": "x/F1", "route": "claude-subscription", "model": "claude-fable-5-2"}),
                "long: this client 55m (not chosen); the entry's safe value 1h (measured)",
            )


if __name__ == "__main__":
    unittest.main()
