"""The four findings the second proof review left open, each through the normal build path (build_cache,
build_limits, as build() calls them); the review's own fixtures, rebuilt here. The direct-arm URL (the third) is in
test/test_ports.py (CodexRunTrustsNothingSaved, and the static guard's spellings). The limits proof (the fourth) is
not in this piece: limits rows carry no proof (test/test_proof.py, LimitsCarryNoProof). Nothing is sent.

    python3 -m unittest discover -s test -p "test_proof_round3.py"
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_proof_fixes as F  # noqa: E402  (its helpers and the build_observed module it loaded)

bo, ROOT, RUNS, MANIFEST = F.bo, F.ROOT, F.RUNS, F.MANIFEST
codes, read_rows, write_rows, at_root = F.codes, F.read_rows, F.write_rows, F.at_root

# the 23 runs of the TypeScript probe that ended at a cold control (status no-observable-cache, no check)
STOPPED = ["cpa-8.0.53/D3", "cpa-8.0.53/D6", "cpa-8.0.53/O1", "cpa-8.0.53/O5", "logins-long-2026-11-17/CL4",
           "openrouter-2026-11-18/perceptron--perceptron-mk1.5", "openrouter-2026-11-18/perceptron--perceptron-mk1.5-8k",
           "openrouter-2026-11-18/scaledown--summarize", "openrouter-2026-11-18/scaledown--summarize-8k",
           "openrouter-2026-12-21/alias-google--gemini-helium-latest",
           "openrouter-2026-12-21/amazon--ergo-1.0-tee",
           "openrouter-2026-12-21/deepseek--deepseek-v4.1-flash-1214-tee",
           "openrouter-2026-12-21/juice--juice-1",
           "openrouter-2026-12-21/mistralai--mistral-5-nano",
           "openrouter-2026-12-21/nex-agi--nex-ic",
           "openrouter-2026-12-21/qwen--qwen4-35b-a3b-tee",
           "openrouter-2026-12-21/stepfun--step-5",
           "openrouter-2026-12-21/thinkingmachines--inkling-2-mini-tee",
           "openrouter-2026-12-23/deepseek--deepseek-v4-flash-vision-exp",
           "openrouter-2026-12-23/deepseek--deepseek-v4-flash-vision-exp-2",
           "openrouter-2026-12-23/google--gemini-3.8-flash-8k",
           "openrouter-2026-12-23/qwen--qwen3.8-max-0902", "openrouter-2026-12-23/qwen--qwen3.8-max-0902-2"]


def published():
    with open(os.path.join(ROOT, bo.OUT)) as f:
        return json.load(f)


class R1ARunStoppedAtItsColdControl(unittest.TestCase):
    def test_the_nine_say_they_stopped_not_that_a_size_is_missing(self):
        cache = {e["id"]: e for e in published()["cache"]}
        for rid in STOPPED:
            e = cache[rid]
            with open(os.path.join(ROOT, e["source"])) as f:
                raw = json.load(f)
            self.assertEqual((raw["status"], raw["checks"], bool(raw["control"]["warm"])),
                             ("no-observable-cache", [], False), rid)
            self.assertIn("stopped_at_cold_control", codes(e["proof"]), rid)
            self.assertFalse([c for c in codes(e["proof"]) if c.startswith("size_")], rid)
            self.assertFalse(e["proof"]["met"], rid)
        # CL4 continues LC4: the checks it publishes are LC4's, which carries its own size reason
        cl4 = next(r for r in cache["logins-long-2026-11-17/CL4"]["proof"]["reasons"]
                   if r.startswith("stopped_at_cold_control"))
        self.assertIn("logins-2026-11-17/LC4, which it continues", cl4)
        self.assertIn("size_not_established", codes(cache["logins-2026-11-17/LC4"]["proof"]))

    def test_the_words_say_the_control_missed_the_threshold_not_that_it_read_nothing(self):
        """D3's control read 448 of its 3,032 tokens from the cache, below the warm threshold: "read nothing" was
        wrong. Every run that stopped at its cold control (the 23 and A1) says its control did not meet the warm
        threshold."""
        cache = {e["id"]: e for e in published()["cache"]}
        with open(os.path.join(ROOT, cache["cpa-8.0.53/D3"]["source"])) as f:
            control = json.load(f)["control"]
        self.assertEqual((control["check"]["cachedTokens"], control["check"]["promptTokens"], control["warm"]),
                         (448, 3032, False))
        stopped = [e for e in cache.values() if "stopped_at_cold_control" in codes(e["proof"])]
        self.assertEqual(sorted(e["id"] for e in stopped), sorted(STOPPED + ["agent-gateway-2026-11-27/A1"]))
        for e in stopped:
            reason = next(r for r in e["proof"]["reasons"] if r.startswith("stopped_at_cold_control"))
            self.assertTrue(reason.startswith("stopped_at_cold_control: its control did not meet the warm threshold, "
                                              "so it ended there and primed no sample"), reason)
            self.assertNotIn("read nothing", reason)

    def test_every_other_typescript_run_still_lacks_its_samples_size(self):
        typescript = [e for e in published()["cache"] if e["source"].endswith(".json") and not e.get("parity_arm")]
        c2_expected = {
            "google-api-2026-12-20/gemini-4-hydrogen": 22680,
            "google-api-2026-12-21/gemini-helium": 22699,
        }
        self.assertEqual(len(typescript), 229)
        # the 0.3.7 Google C2 ladders record their priming medians; the 227 other runs still lack theirs
        older = [e for e in typescript if e["id"] not in c2_expected]
        self.assertEqual(len(older), 227)
        stopped = sorted(e["id"] for e in older if "stopped_at_cold_control" in codes(e["proof"]))
        self.assertEqual(stopped, sorted(STOPPED))
        for e in older:
            if e["id"] not in STOPPED:
                self.assertIn("size_not_established", codes(e["proof"]), e["id"])
        self.assertEqual({e["id"]: e["prompt_tokens"] for e in typescript if e["id"] in c2_expected}, c2_expected)

    def test_a_run_that_stopped_keeps_a_size_it_did_record(self):
        # agent-gateway-2026-11-27/A1: a harness run whose control missed, primed at 2,880 tokens: the stop is said,
        # and its size is still judged (below the bar)
        a1 = next(e for e in published()["cache"] if e["id"] == "agent-gateway-2026-11-27/A1")
        self.assertEqual((a1["control"], a1["checks"], a1["prompt_tokens"]), ({"warm": 0, "total": 1}, [], 2880))
        self.assertIn("stopped_at_cold_control", codes(a1["proof"]))
        self.assertIn("size_below_realistic", codes(a1["proof"]))

    def typescript(self, control_warm, checks):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            os.makedirs(os.path.join(root, "results"))
            with open(os.path.join(root, "results", "n.json"), "w") as f:
                json.dump({"probeVersion": "0.3.4", "startedAt": "2026-11-17T10:00:00Z",
                           "status": "completed" if checks else "no-observable-cache",
                           "control": {"warm": control_warm, "prime": {"promptTokens": 3000}}, "request": {},
                           "checks": [{"targetAgeMs": a * 1000, "actualAgeMs": a * 1000, "warm": True,
                                       "promptTokens": 3010} for a in checks]}, f)
            return bo.build_cache({"runs": [{"id": "n", "file": "results/n.json", "route": "openai-api",
                                             "client": "direct", "model": "m"}]})[0]["proof"]

    def test_through_the_build(self):
        stopped = self.typescript(False, [])
        self.assertIn("stopped_at_cold_control", codes(stopped))
        self.assertFalse([c for c in codes(stopped) if c.startswith("size_")])
        ran = self.typescript(True, [150, 150, 300, 300])
        self.assertNotIn("stopped_at_cold_control", codes(ran))
        self.assertIn("size_not_established", codes(ran))


class R2AnOwnArmsClientVersion(unittest.TestCase):
    def test_the_real_version_forms_are_accepted(self):
        run = {"id": "x", "client_version": None}
        for version in ("0.173.0", "2.1.332", "1.4.25-R9361.1", "8.1.8-pmx.4"):
            got = bo.tools_of({**run, "client_version": version}, "muse-code", {"date": "2026-12-03"})
            self.assertEqual(got["client"], version)
        for bad in ("Muse Code 1.4.25 (1.4.25-R9361.1)", "1.4.25 (1.4.25-R9361.1)", "unknown", "", "1", "v1.4.25",
                    "2.1.330 (Claude Code)"):
            with self.assertRaisesRegex(SystemExit, "the number alone"):
                bo.tools_of({**run, "client_version": bad}, "muse-code", {"date": "2026-12-03"})
        with self.assertRaisesRegex(SystemExit, "only for an own client"):
            bo.tools_of({**run, "client_version": "1.7.0"}, "pi", {"date": "2026-12-03"})

    def muse_window(self, root):
        """The review's fixture: the Codex Luna window of 2026-12-02 as a complete Muse window of 2026-12-03 (arms own,
        gw, session), its versions in the backfill as for the Muse day."""
        base = RUNS["parity-2026-12-02-codex/luna-own"]
        rows = [json.loads(x.replace("2026-12-02", "2026-12-03").replace("gpt-6-luna", "muse-wonder-1.0"))
                for x in open(os.path.join(ROOT, base["file"])) if x.strip()]
        for row in rows:
            if row.get("kind") == "start":
                row.update(route="meta-subscription", model="muse-wonder-1.0", arms=["own", "gw", "session"])
                del row["drivers"]["pi"]
                row["drivers"]["own"]["client"] = "muse-code"
                row["drivers"]["session"]["extensions"]["pi-provimux"] = "105.0.13"
            if row.get("kind") == "end":
                row["observable"].pop("pi", None)
                row["comparisons"] = {k: v for k, v in row["comparisons"].items() if not k.startswith("pi|")}
                total = sum(x.get("kind") == "sample" and x.get("arm") != "pi" for x in rows)
                row["samples"], row["outcomes"] = total, {"counted": total}
            if row.get("arm") == "own" and "client" in row:
                row["client"] = "muse-code"
        rows = [r for r in rows if r.get("arm") != "pi"]
        path = "results/muse-fixture/m1.jsonl"
        write_rows(root, path, rows)
        versions = {"muse_code": "1.4.25-R9361.1", "pi": "1.7.0", "provimux": "8.1.8-pmx.4", "pi_provimux": "105.0.13",
                    "pi_cache_keeper": "0.12.1"}
        os.makedirs(os.path.join(root, "observed"), exist_ok=True)
        with open(os.path.join(root, bo.PARITY_BACKFILL), "w") as f:
            json.dump({"windows": {path: {"versions": versions, "from": {k: "fixture record" for k in versions}}}}, f)
        return {"id": "fixture-muse-own", "file": path, "route": "meta-subscription", "model": "muse-wonder-1.0",
                "client": "muse-code", "arm": "own"}

    def test_the_review_s_muse_window_builds_with_its_version_in_the_manifest(self):
        with tempfile.TemporaryDirectory() as root, at_root(root):
            item = self.muse_window(root)
            self.assertEqual(bo.build_cache({"runs": [item]})[0]["tools"]["client"], "1.4.25-R9361.1")
            got = bo.build_cache({"runs": [dict(item, client_version="1.4.25-R9361.1")]})[0]
            self.assertEqual(got["tools"]["client"], "1.4.25-R9361.1")
            # a manifest version that is not the one the window records is refused, not published over it
            with self.assertRaisesRegex(SystemExit, "differs from the 1.4.25-R9361.1 the run records"):
                bo.build_cache({"runs": [dict(item, client_version="1.4.26-R9400.1")]})


if __name__ == "__main__":
    unittest.main()
