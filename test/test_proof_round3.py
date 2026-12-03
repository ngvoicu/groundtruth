"""The four findings the second proof review left open, each through the normal build path (build_cache,
build_limits, as build() calls them); the review's own fixtures, rebuilt here. The direct-arm URL (the third) is in
test/test_ports.py (CodexRunTrustsNothingSaved, and the static guard's spellings). Nothing is sent.

    python3 -m unittest discover -s test -p "test_proof_round3.py"
"""
import copy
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

# the nine runs of the TypeScript probe that ended at a cold control (status no-observable-cache, no check)
STOPPED = ["cpa-8.0.53/D3", "cpa-8.0.53/D6", "cpa-8.0.53/O1", "cpa-8.0.53/O5", "logins-long-2026-11-17/CL4",
           "openrouter-2026-11-18/perceptron--perceptron-mk1.5", "openrouter-2026-11-18/perceptron--perceptron-mk1.5-8k",
           "openrouter-2026-11-18/scaledown--summarize", "openrouter-2026-11-18/scaledown--summarize-8k"]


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

    def test_every_other_typescript_run_still_lacks_its_samples_size(self):
        typescript = [e for e in published()["cache"] if e["source"].endswith(".json")]
        self.assertEqual(len(typescript), 173)
        stopped = sorted(e["id"] for e in typescript if "stopped_at_cold_control" in codes(e["proof"]))
        self.assertEqual(stopped, sorted(STOPPED))
        for e in typescript:
            if e["id"] not in STOPPED:
                self.assertIn("size_not_established", codes(e["proof"]), e["id"])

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


class R4LimitsRestOnTheRefusalAtTheirBound(unittest.TestCase):
    LUNA = F.F7LimitsProof.LUNA

    def item(self):
        return copy.deepcopy(next(x for x in MANIFEST["limits"] if x.get("file") == self.LUNA))

    def build(self, status, message, extra=None):
        """The review's fixtures: the request at the published bound answered (status, message); `extra`: another
        piece of evidence added to the row."""
        item = self.item()
        bound = next(ev for ev in item["evidence"] if "refused_tokens" in ev)
        self.assertEqual(bound["refused_tokens"], item["input_refused"])
        rows = read_rows(self.LUNA)
        for r in rows:
            if r.get("n") == bound["refused_n"]:
                r.update(status=status, message=message)
        if extra:
            item["evidence"].append(dict(extra, row_model=item["model"]))
        with tempfile.TemporaryDirectory() as root, at_root(root):
            write_rows(root, self.LUNA, rows)
            return bo.build_limits({"limits": [item]})[0]

    def test_a_larger_request_s_refusal_proves_nothing_about_the_bound(self):
        larger = [r for r in read_rows(self.LUNA) if bo.refused(r) and r.get("n", 0) > 921875
                  and r.get("model") == self.item()["model"]]
        self.assertTrue(larger and all(bo.window_refusal(r["status"], r["message"]) for r in larger))
        for extra in ({"refused_n": larger[0]["n"]}, {"refused_kind": larger[0]["kind"]}):
            e = self.build(429, "Too many requests", extra)
            self.assertEqual(e["input_refused"], 921886)   # the value is as it was; only its proof changes
            self.assertFalse(e["proof"]["met"], extra)
            self.assertIn("no_window_refusal", codes(e["proof"]))
            self.assertIn("HTTP 429", " ".join(e["proof"]["reasons"]))

    def test_a_400_about_a_context_window_parameter_is_no_refusal_of_the_input(self):
        for message in ("Unsupported parameter: context window cannot be configured for this model.",
                        "Unknown parameter: 'context_window'.",
                        "Invalid parameter: context length must be an integer"):
            e = self.build(400, message)
            self.assertFalse(e["proof"]["met"], message)
            self.assertIn("no_window_refusal", codes(e["proof"]))

    def test_the_sole_quota_answer_and_the_real_refusal(self):
        self.assertFalse(self.build(429, "Too many requests")["proof"]["met"])
        real = self.build(400, "Your input exceeds the context window of this model. Please adjust your input and try "
                               "again.")
        self.assertTrue(real["proof"]["met"])

    def test_the_words_of_a_window_refusal(self):
        yes = ["Your input exceeds the context window of this model. Please adjust your input and try again.",
               "The input (1050182 tokens) exceeds the model's context window of 1048576 tokens. Reduce the length.",
               "prompt is too long: 1010190 tokens > 1000000 maximum",
               "This endpoint's maximum context length is 1050000 tokens. However, you requested about 1650021 tokens",
               "input is too long for requested model", "too many input tokens", "context length exceeded"]
        no = ["Unsupported parameter: context window cannot be configured for this model.",
              "context window", "the context length parameter is not supported: unknown parameter",
              "devin upstream error (invalid_argument): There is an issue with this request, please try a different "
              "model.", "Too many requests", "max_tokens: 10000000 > 128000"]
        for m in yes:
            self.assertTrue(bo.window_refusal(400, m), m)
            self.assertFalse(bo.window_refusal(429, m), m)
        for m in no:
            self.assertFalse(bo.window_refusal(400, m), m)

    def test_the_published_limits(self):
        limits = published()["limits"]
        self.assertEqual(sorted(r["model"] for r in limits if r["proof"]["met"]),
                         ["gpt-6-luna", "gpt-6-sol", "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6.2-sol"])


if __name__ == "__main__":
    unittest.main()
